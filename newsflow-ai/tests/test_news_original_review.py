from copy import deepcopy
import json
import pytest
from sqlalchemy import select
from conftest import csrf
from test_google_news_trends import prepared, no_external_calls
from newsflow.news.curator import Curator
from newsflow.news.original_article import ArticleUnavailable, read_body
from newsflow.intelligence.news_source_review import require_verified, verified_checks
from newsflow.intelligence.service import IntelligenceError
from newsflow.db.models import ContentDraft, IntelligenceRun


def test_timed_article_reader_waits_for_publisher_before_each_read(monkeypatch):
    from types import SimpleNamespace
    from newsflow.news import rss_adapter as rss
    clock = [0.0]
    monkeypatch.setattr(rss, "time", SimpleNamespace(monotonic=lambda: clock[0],
        sleep=lambda seconds: clock.__setitem__(0, clock[0] + seconds)))
    monkeypatch.setattr(rss, "_article_next_request", {})
    calls = []
    class Transport:
        def get(self, url, timeout):
            calls.append((url, clock[0]))
            robots = b"User-agent: *\nCrawl-delay: 5\nDisallow: /private"
            return rss.Response(200, robots if url.endswith("/robots.txt") else b"story", None)
    url = "https://example.com/news"
    for _ in range(2):
        assert rss.PublicRSSAdapter(Transport(), article=True).fetch(url, 7) == b"story"
    assert [stamp for _, stamp in calls] == [0,5,10,15]
    with pytest.raises(rss.FeedError):
        rss.PublicRSSAdapter(Transport(), article=True).fetch("https://example.com/private", 7)
    assert all(not path.endswith("/private") for path, _ in calls)


def test_wrapper_extracts_only_story_even_with_related_article_cards():
    story = ("시의회는 다음 회의에서 주민들이 제출한 안건을 논의합니다. 아직 결정을 내리지 않았으며 "
             "이번 논의를 거친 뒤 구체적인 일정을 정할 계획입니다. 결론이 나면 주민들에게 새 안내문을 보낼 예정입니다.")
    raw = ('<title>시의회 회의</title><div class="body-wrap" id="body_wrap"><div class="content">'
           + story + '<div class="content_banner">광고</div></div></div>'
           + '<article>관련 기사</article>' * 3)
    assert read_body(raw.encode(), "시의회 회의") == story


def test_uncertain_caption_blocks_render_even_with_good_voice():
    payload = {
        "sources": [{"article_id": 1, "text": "위원회는 아직 허용 여부를 결정하지 않았다."}],
        "fields": {"1.narration": "결정 전입니다.", "1.caption": "이미 허용"},
    }
    ok = {"key": "1.narration", "supported": True, "article_id": 1, "quote": "허용 여부를 결정하지 않았다"}
    for change in [
        {"supported": False},
        {"article_id": 2},
        {"quote": "이미 허용됐다"},
        {"key": "1.narration"},
    ]:
        with pytest.raises(IntelligenceError):
            verified_checks({"checks": [ok, {**ok, "key": "1.caption", **change}]}, payload)
    with pytest.raises(IntelligenceError):
        verified_checks({"checks": [ok]}, payload)


def test_unknown_body_paywall_wrong_page_and_teaser_list():
    paragraph = "시의회는 다음 회의에서 주민들이 제출한 안건을 논의합니다. 아직 결정을 내리지 않았으며 이번 논의를 거친 뒤 구체적인 일정을 정할 계획입니다. 결론이 나면 주민들에게 새 안내문을 보낼 예정입니다."
    for html in [
        '<meta property="og:title" content="시의회 회의"><meta name="description" content="'
        + paragraph
        + '">',
        '<meta property="og:title" content="다른 사건"><article>' + paragraph + "</article>",
        "<title>시의회 회의</title><article>" + paragraph + "</article><article>" + paragraph + "</article>",
        "<title>시의회 회의</title><article>"
        + paragraph
        + '</article><script type="application/ld+json">'
        + json.dumps({"@type": "NewsArticle", "isAccessibleForFree": False})
        + "</script>",
    ]:
        with pytest.raises(ArticleUnavailable):
            read_body(html.encode(), "시의회 회의")


def test_original_failure_before_writer_then_resume_and_recheck_edit(client, app, prepared, monkeypatch):
    service, adapter, _, _, _ = prepared
    response = client.post(
        "/news/curation/analyze",
        data={
            "csrf_token": csrf(client),
            "consent": "true",
            "collection_context_id": Curator(app.state.coordinator).context()["run_id"],
        },
    )
    assert response.status_code == 200
    with app.state.sessions() as s:
        aid = s.scalar(select(IntelligenceRun.id).where(IntelligenceRun.kind == "analysis"))
    args = {"csrf_token": csrf(client), "consent": "true", "analysis_id": aid, "rank": 1, "duration": 30}
    with monkeypatch.context() as m:
        m.setattr(
            "newsflow.news.original_article.PublicRSSAdapter.fetch",
            lambda *args: b"<title>Only headline</title>",
        )
        assert client.post("/news/curation/generate", data=args).status_code == 422
        assert adapter.calls == ["analysis"]
    assert client.post("/news/curation/generate", data=args).status_code == 200
    with app.state.sessions() as s:
        draft = s.scalar(select(ContentDraft))
        brief = draft.sources["news_running_time"]["instruction"]
        assert "시청자가 궁금해할 질문" in brief and "누구에게 왜 중요한지" in brief
        assert draft.sources["original_source_version"] == 1
        content = deepcopy(draft.content)
        require_verified(content, draft.sources)
        content["scenes"][0]["caption"] = "근거가 없는 다른 결론"
        with pytest.raises(IntelligenceError):
            require_verified(content, draft.sources)
        with pytest.raises(IntelligenceError):
            require_verified(content, {"curation_contract": {"top_k": 3}, "articles": []})
        draft_id, revision = draft.id, draft.revision
    service.edit(draft_id, revision, content)
    original_review = adapter.review_article

    def mismatch(payload, options):
        reply = original_review(payload, options)
        next(c for c in reply["checks"] if c["key"] == "1.caption")["supported"] = False
        return reply

    monkeypatch.setattr(adapter, "review_article", mismatch)
    for _ in range(2):
        response = client.post("/news/curation/generate", data=args)
        assert response.status_code == 422 and "1번 장면 자막" in response.text
    assert adapter.calls.count("script") == 1 and adapter.calls.count("source_review") == 2


def test_review_persists_polished_voice_and_caption_before_video(app, client, prepared, monkeypatch):
    service, adapter, *_ = prepared
    generate = adapter.complete
    review = adapter.review_article
    aside = "새해엔 운동 좀 해야지. 뭐부터 할까요?"
    polished = "배터리 연구에서 새로 확인된 건 뭘까요?"
    def writer(*args):
        script = generate(*args)
        script["hook"] = script["scenes"][0]["narration"] = aside
        script["scenes"][0]["caption"] = "뭐부터 할까?"
        return script
    def editor(payload, options):
        reply = review(payload, options)
        for check in reply["checks"]:
            if check["key"] in ("hook", "1.narration"):
                check["replacement"] = polished
            if check["key"] == "1.caption":
                check["replacement"] = "배터리 연구 결과"
        return reply
    monkeypatch.setattr(adapter,"complete",writer)
    monkeypatch.setattr(adapter,"review_article",editor)
    context = Curator(app.state.coordinator).context()["run_id"]
    assert client.post("/news/curation/analyze",data={"csrf_token":csrf(client),"consent":"true",
                       "collection_context_id":context}).status_code == 200
    with app.state.sessions() as session:
        aid=session.scalar(select(IntelligenceRun.id).where(IntelligenceRun.kind=="analysis"))
    data={"csrf_token":csrf(client),"consent":"true","analysis_id":aid,"rank":1,"duration":30}
    for _ in range(2):
        response = client.post("/news/curation/generate",data=data)
        assert response.status_code == 200, response.text
    with app.state.sessions() as session:
        draft=session.scalar(select(ContentDraft))
        require_verified(draft.content,draft.sources)
        assert draft.revision == 2
        assert draft.content["scenes"][0]["narration"] == draft.content["hook"] == polished
        assert draft.content["scenes"][0]["caption"] == "배터리 연구 결과"
    assert adapter.calls.count("source_review") == adapter.calls.count("script") == 1


def test_news_ending_guidance_reaches_writer_and_editor(client, app, prepared, monkeypatch):
    from newsflow.intelligence.presentation import NEWS_ENDING_GUIDE
    adapter = prepared[1]
    generate, review = adapter.complete, adapter.review_article
    weak = "앞으로 발표되는 연구 결과를 확인해 보세요."
    improved = "아직 실험 결과가 없어, 목표한 효율이 실제로 나오는지는 다음 시험에서 확인해야 합니다."

    def writer(evidence, duration, options):
        assert evidence["presentation"]["ending_guidance"] == NEWS_ENDING_GUIDE
        script = generate(evidence, duration, options)
        script["closing"] = script["scenes"][-1]["narration"] = weak
        return script

    def editor(payload, options):
        assert payload["ending_guidance"] == NEWS_ENDING_GUIDE
        assert payload["fields"]["closing"] == weak
        assert any("실험 결과" in text for text in payload["sentences"].values())
        reply = review(payload, options)
        for check in reply["checks"]:
            if check["key"] in ("closing", "3.narration"):
                check["replacement"] = improved
        return reply

    monkeypatch.setattr(adapter, "complete", writer)
    monkeypatch.setattr(adapter, "review_article", editor)
    ctx = Curator(app.state.coordinator).context()["run_id"]
    assert client.post("/news/curation/analyze", data={"csrf_token":csrf(client), "consent":"true",
                       "collection_context_id":ctx}).status_code == 200
    with app.state.sessions() as session:
        aid = session.scalar(select(IntelligenceRun.id).where(IntelligenceRun.kind=="analysis"))
    response = client.post("/news/curation/generate", data={"csrf_token":csrf(client),"consent":"true",
                           "analysis_id":aid,"rank":1,"duration":30})
    assert response.status_code == 200, response.text
    with app.state.sessions() as session:
        draft = session.scalar(select(ContentDraft))
        require_verified(draft.content, draft.sources)
        assert draft.content["closing"] == draft.content["scenes"][-1]["narration"] == improved
    assert adapter.calls.count("script") == adapter.calls.count("source_review") == 1


def test_unfixed_aside_and_missing_style_verdict_cannot_be_approved():
    from newsflow.intelligence.news_source_review import reviewed_script, fields
    source = {"articles":[dict(id=1, original_sha256="abc", original_url="https://example.com",
                               summary="서울 성수동에 체험 공간이 열려요.")]}
    line = "새해엔 운동 좀 해야지. 뭐부터 할까요?"
    draft = dict(title="새해 계획", hook=line, summary="새해 계획 체험", closing="",
                 scenes=[dict(narration=line,caption="새해 계획 체험")])
    checks = [dict(key=k,supported=True,sentence_ids=["S1"],replacement="") for k in fields(draft)]
    with pytest.raises(IntelligenceError,match="혼잣말"):
        reviewed_script(None,draft,source,5,{"checks":checks})
    del checks[0]["replacement"]
    with pytest.raises(IntelligenceError,match="누락"):
        reviewed_script(None,draft,source,5,{"checks":checks})


@pytest.mark.parametrize("second_pass_ok", [True, False])
def test_correct_rejected_caption_once(app, client, prepared, monkeypatch, second_pass_ok):
    adapter = prepared[1]
    review = adapter.review_article
    revised = "배터리 연구 결과"
    def check(payload, options):
        result = review(payload, options)
        line = next(c for c in result["checks"] if c["key"] == "1.caption")
        if payload["fields"]["1.caption"] != revised or not second_pass_ok:
            line.update(supported=False, replacement=revised)
        return result
    monkeypatch.setattr(adapter, "review_article", check)
    context = Curator(app.state.coordinator).context()["run_id"]
    assert client.post("/news/curation/analyze", data={"csrf_token":csrf(client),"consent":"true",
                       "collection_context_id":context}).status_code == 200
    with app.state.sessions() as session:
        aid=session.scalar(select(IntelligenceRun.id).where(IntelligenceRun.kind=="analysis"))
    form = {"csrf_token":csrf(client), "consent":"true", "analysis_id":aid, "rank":1, "duration":30}
    for _ in range(2):
        response = client.post("/news/curation/generate", data=form)
        assert response.status_code == (200 if second_pass_ok else 422), response.text
    assert adapter.calls.count("script") == 1 and adapter.calls.count("source_review") == 2
    with app.state.sessions() as session:
        draft = session.scalars(select(ContentDraft)).one()
        if second_pass_ok:
            assert draft.content["scenes"][0]["caption"] == revised
            require_verified(draft.content, draft.sources)
        else:
            assert not draft.sources.get("original_review")

@pytest.mark.parametrize("review_fails",[False,True])
def test_paid_script_failure_keeps_original_and_repairs_locally(client, app, prepared, monkeypatch, review_fails):
    adapter = prepared[1]
    writer = adapter.complete
    def oversized_opening(*args):
        response = writer(*args)
        response["hook"] = response["scenes"][0]["narration"] = "배터리 연구 결과를 살펴봅니다. " * 3
        return response
    monkeypatch.setattr(adapter, "complete", oversized_opening)
    context_id = Curator(app.state.coordinator).context()["run_id"]
    assert client.post("/news/curation/analyze", data={"csrf_token":csrf(client),"consent":"true",
                       "collection_context_id":context_id}).status_code == 200
    with app.state.sessions() as session:
        aid=session.scalar(select(IntelligenceRun.id).where(IntelligenceRun.kind=="analysis"))
    response=client.post("/news/curation/generate",data={"csrf_token":csrf(client),"consent":"true",
                            "analysis_id":aid,"duration":15,"rank":1})
    assert response.status_code == 422
    with app.state.sessions() as session:
        run=session.scalar(select(IntelligenceRun).where(IntelligenceRun.kind=="script"))
        rid=run.id
        raw=deepcopy(run.result["editable_response"])
        assert "15~45자" in run.message and len(raw["hook"].strip()) > 45
    listing = client.get(f"/news/script-repair/list?analysis_id={aid}&rank=1")
    assert listing.status_code == 200 and f"작업 #{rid}" in listing.text
    path=f"/news/script-repair/{rid}"
    assert "15~45자" in client.get(path).text
    edited=deepcopy(raw)
    edited["hook"]=edited["scenes"][0]["narration"]="배터리 연구에서 확인할 점은 무엇일까요?"
    edited["scenes"][0]["seconds"]=3
    edited["scenes"][1]["seconds"]+=2
    data={"csrf_token":csrf(client),"script":json.dumps(edited,ensure_ascii=False)}
    for _ in range(2):
        result=client.post(path,data=data)
        assert "저장 완료" in result.text, result.text[-1800:]
    with app.state.sessions() as session:
        draft=session.scalars(select(ContentDraft)).one()
        assert draft.content["hook"]==edited["hook"]
        assert session.get(IntelligenceRun,rid).result["editable_response"]==raw
        assert "original_review" not in draft.sources
    assert adapter.calls == ["analysis","script"]
    if review_fails:
        original=adapter.review_article
        def change_figure(*args):
            result=original(*args)
            next(c for c in result["checks"] if c["key"]=="1.narration")["replacement"]="새로 추가한 수치 999입니다."
            return result
        monkeypatch.setattr(adapter, "review_article", change_figure)
    result=client.post(path+"/verify",data={"csrf_token":csrf(client),"consent":"true"},follow_redirects=False)
    assert result.status_code == 303, result.text
    assert adapter.calls == ["analysis","script","source_review"]


    if review_fails:
        from newsflow.intelligence.news_source_review import digest, review_input, fields
        with app.state.sessions() as session:
            draft=session.scalars(select(ContentDraft)).one()
            signature=digest(review_input(draft.content,draft.sources))
            refs=["S1"]*len(fields(draft.content))
            failed=session.scalars(select(IntelligenceRun).order_by(IntelligenceRun.id.desc())).first()
            assert "1.narration" in failed.message and "review_response" in failed.result
        assert "원문 문장별 대조" in client.get(path).text
        form={"csrf_token":csrf(client),"signature":signature,"passage":refs,"confirmed":"true"}
        assert client.post(path+"/proof",data={**form,"passage":["S999"]*len(refs)}).status_code==422
        assert client.post(path+"/proof",data={**form,"signature":"stale"}).status_code==409
        assert client.post(path+"/proof",data=form,follow_redirects=False).status_code==303
        with app.state.sessions() as session:
            draft=session.scalars(select(ContentDraft)).one()
            require_verified(draft.content,draft.sources)
            assert draft.sources["original_review"]["method"]=="editorial_passage_review"
        assert adapter.calls == ["analysis","script","source_review"]
