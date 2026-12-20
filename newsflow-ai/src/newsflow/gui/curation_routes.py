"""Google News + Trends selection inside the existing news screen and AI review flow."""
from __future__ import annotations

import hashlib
import json
from copy import deepcopy

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import JSONResponse
from filelock import FileLock, Timeout

from newsflow.db.models import AppSetting, ContentDraft, IntelligenceRun
from newsflow.intelligence.curation import (
    CURATION_TIMEOUT_SECONDS,
    WORKSPACE_TOP_K,
    curation_output_tokens,
    ranking_json,
    script_json,
)
from newsflow.intelligence.provider import Options
from newsflow.intelligence.service import IntelligenceError
from newsflow.intelligence.settings import read_studio_settings
from newsflow.news.curator import Curator
from newsflow.news.rss_adapter import FeedError
from newsflow.news.service import CollectionBusy

from .intelligence_routes import service
from .routes import go, page

router = APIRouter()


def _review_run(session, analysis_id):
    run = session.get(IntelligenceRun, analysis_id)
    if (not run or run.kind != 'analysis' or run.status != 'failed'
            or not any(isinstance((run.result or {}).get(k), dict) for k in ('review_candidate', 'wire_candidate'))):
        raise HTTPException(404, '검토 가능한 분석 응답이 없습니다.')
    return run


@router.get('/news/curation/{analysis_id}/review')
def review_analysis(request: Request, analysis_id: int):
    with request.app.state.sessions() as session:
        run = _review_run(session, analysis_id)
        if 'wire_candidate' in run.result and 'review_candidate' not in run.result:
            from newsflow.intelligence.curation_wire_corpus import VERSION as CORPUS_VERSION
            if run.evidence['curation_contract'].get('wire_source_binding') == CORPUS_VERSION:
                return page(request, 'curation_corpus_review.html', run_id=run.id,
                            rows=run.result['wire_candidate'].get('ranking', []),
                            articles=run.evidence['articles'], diagnostic=run.result['analysis_failure'])
            return page(request, 'curation_wire_review.html', run_id=run.id,
                        wire=json.dumps(run.result['wire_candidate'], ensure_ascii=False, indent=2),
                        articles=run.evidence['articles'], diagnostic=run.result['analysis_failure'])
        candidate = run.result['review_candidate']
        articles = {a['id']: a for a in run.evidence['articles']}
        rows = [{'item': item, 'sources': [articles[i] for i in item['article_ids'] if i in articles]}
                for item in candidate.get('ranking', [])]
        return page(request, 'curation_review.html', rows=rows, run_id=run.id, recommended_angle=candidate.get('recommended_angle', ''),
                    diagnostic=run.result['analysis_failure'])


@router.post('/news/curation/{analysis_id}/review')
def save_analysis_review(request: Request, analysis_id: int, summary: list[str] = Form([]),
                         reason: list[str] = Form([]), title: list[str] = Form([]),
                         description: list[str] = Form([]), wire_json: str = Form('', max_length=2000000),
                         selected_ids: list[int] = Form([]),
                         confirmed: bool = Form(False), recommended_angle: str | None = Form(None, max_length=300)):
    if not confirmed:
        raise HTTPException(422, '기사별 출처와 수정 내용을 확인해 주세요.')
    from sqlalchemy import select
    from newsflow.intelligence.curation import validate_ranking
    from newsflow.intelligence.news_usage import validate_explainer_analysis
    from newsflow.db.models import utcnow
    try:
        with FileLock(str(request.app.state.config.data_dir / 'curation.lock')).acquire(timeout=0):
            with request.app.state.sessions.begin() as session:
                run = _review_run(session, analysis_id)
                try:
                    if 'wire_candidate' in run.result and 'review_candidate' not in run.result:
                        from newsflow.intelligence.curation_wire_corpus import VERSION as CORPUS_VERSION
                        if run.evidence['curation_contract'].get('wire_source_binding') == CORPUS_VERSION:
                            from newsflow.intelligence.curation_wire_corpus import decode
                            wire = deepcopy(run.result['wire_candidate'])
                            rows = wire.get('ranking', [])
                            if not rows or any(len(v) != len(rows) for v in (summary,reason,title,description,selected_ids)):
                                raise ValueError('missing fields')
                            articles = {a['id']:a for a in run.evidence['articles']}
                            for i,row in enumerate(rows):
                                selected=selected_ids[i]
                                if selected not in articles:raise ValueError('unknown article')
                                row['selected_article_id']=selected;row['source_title']=articles[selected]['title']
                                row['summary']=summary[i];row['reason']=reason[i]
                                row['feed_copy']={'title':title[i],'description':description[i]}
                        else:
                            from newsflow.intelligence.curation_wire import decode
                            wire = json.loads(wire_json)
                        candidate = decode(wire, run.evidence)
                    else:
                        candidate = deepcopy(run.result['review_candidate'])
                        items = candidate.get('ranking', [])
                        if not items or any(len(values) != len(items) for values in (summary, reason, title, description)):
                            raise ValueError('missing reviewed fields')
                        for i, item in enumerate(items):
                            item['summary'], item['reason'] = summary[i], reason[i]
                            item['feed_copy'] = {'title': title[i], 'description': description[i]}
                    if recommended_angle is not None:
                        candidate['recommended_angle'] = recommended_angle.strip()
                    result = validate_ranking(candidate, run.evidence)
                    if any(item.get('feed_copy_adjustment') for item in result['ranking']):
                        raise ValueError('manual description needs source support')
                    validate_explainer_analysis(result, run.evidence)
                    svc = (request.app.state.news_analysis_access.service(request, run.provider)
                           if hasattr(request.app.state, 'news_analysis_access') else service(request))
                    svc._check_stored_secret(result)
                    svc.check_copy(result, run.evidence)
                except Exception:
                    raise HTTPException(422, '기사별 근거와 문구를 다시 확인해 주세요. 저장하지 않았습니다.') from None
                expected = {a['id'] for a in run.evidence['articles']}
                if {i for c in result['comparisons'] for i in c['article_ids']} != expected:
                    raise HTTPException(422, '기사 출처 연결이 일치하지 않습니다.')
                claims = []
                for claim in session.scalars(select(AppSetting).where(AppSetting.key.like('curation_once:%'))):
                    try:
                        value = json.loads(claim.value)
                    except (TypeError, ValueError):
                        continue
                    if value.get('run_id') == analysis_id and value.get('status') == 'failed':
                        claims.append((claim, value))
                if len(claims) != 1:
                    raise HTTPException(409, '현재 수집 회차의 분석 기록을 확인해 주세요.')
                result['manual_review'] = {'edited': True, 'prior_failure': run.result['analysis_failure']}
                run.result, run.status, run.message, run.finished_at = result, 'success', '사용자가 출처와 문구를 검토했습니다.', utcnow()
                claim, value = claims[0]
                claim.value = json.dumps({**value, 'status': 'success', 'run_id': analysis_id})
    except Timeout:
        raise HTTPException(409, '다른 분석 작업이 진행 중입니다.') from None
    if request.headers.get("accept") == "application/json":
        return JSONResponse({"saved": True, "runId": analysis_id}, headers={"Cache-Control":"no-store"})
    return go(f'/news?curation_id={analysis_id}#curation-results')


def context(request: Request) -> dict:
    """Stored local data only. No network/authentication/AI on a GET."""
    from .serpapi_routes import connection_context

    result = Curator(request.app.state.coordinator).context()
    result["serpapi"] = connection_context(request)
    result["ai"] = read_studio_settings(request.app.state.sessions)
    result["api_selected"] = result["ai"]["provider"] in {"openai", "claude_api"}
    result["selection_limit"] = WORKSPACE_TOP_K
    from newsflow.news.analysis_candidates import shortlist
    result['analysis_candidates'], result['candidate_selection'] = shortlist(result['articles'])
    return result


@router.post("/news/curation/refresh")
def refresh(request: Request, permission: bool = Form(False), hours: int = Form(24),
            categories: list[str] = Form([])):
    try:
        Curator(request.app.state.coordinator).refresh(permission, hours, categories)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    except CollectionBusy:
        raise HTTPException(409, "다른 수집 작업이 진행 중입니다.") from None
    return go("/news#curation")


@router.post("/news/curation/import")
def import_rss(request: Request, rss_xml: str = Form(max_length=20000), permission: bool = Form(False)):
    try:
        Curator(request.app.state.coordinator).import_feed(rss_xml.encode("utf-8"), permission)
    except (ValueError, FeedError):
        raise HTTPException(422, "제공 RSS의 이용 권한·형식·공개 URL과 기사 1~5개 조건을 확인해 주세요.") from None
    except CollectionBusy:
        raise HTTPException(409, "다른 수집 작업이 진행 중입니다.") from None
    return go("/news#curation")


def _script_unsent_retry(run, session):
    """A fresh user click may retry only a finished, proven pre-reservation block."""
    from sqlalchemy import select
    from newsflow.db.models import APIRequestReservation
    if not run or run.kind != 'script' or run.status != 'failed' or not run.finished_at:
        return False
    reservation = session.scalar(select(APIRequestReservation).where(
        APIRequestReservation.request_id == f'intelligence:{run.id}'))
    if run.message == '진행 중이거나 결과 불명인 API 요청이 있어 새 호출을 차단합니다.':
        return reservation is None
    return (isinstance(run.result, dict) and run.result.get('dispatch_state') == 'not_sent'
            and (reservation is None or (reservation.status == 'failed'
                 and reservation.usage == {'prompt_tokens':0,'completion_tokens':0,'search_calls':0})))


def _once(request: Request, identity: list, callback, *, retry_preflight=False, retry_failed_run_id=None,
          retry_known_script_failure=False) -> dict:
    """Durable claim before calling. Repeated submits/restarts reuse the record, never the request."""
    sessions = request.app.state.sessions
    digest = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:36]
    key = "curation_once:" + digest
    try:
        with FileLock(str(request.app.state.config.data_dir / "curation.lock")).acquire(timeout=0):
            with sessions.begin() as session:
                existing = session.get(AppSetting, key)
                if existing:
                    record = json.loads(existing.value)
                    old_script = False
                    if record.get("status") == "success":
                        if identity[0] == "script" and record.get("draft_id"):
                            draft = session.get(ContentDraft, record["draft_id"])
                            old_script = bool(draft and draft.sources.get("curation_contract")
                                              and not draft.sources.get("original_source_version"))
                        if not old_script:
                            return record
                    run = session.get(IntelligenceRun, record['run_id']) if record.get('run_id') else None
                    not_sent = record.get('status') == 'failed' and (
                        not record.get('run_id') or (run is not None and run.status == 'failed'
                            and run.result.get('dispatch_state') == 'not_sent'))
                    from .analysis_progress import retryable_run
                    confirmed_retry = (retry_failed_run_id is not None and identity[0] == 'analysis'
                        and record.get('status') == 'failed' and record.get('run_id') == retry_failed_run_id
                        and retryable_run(run, session))
                    if retry_failed_run_id is not None and not confirmed_retry:
                        raise HTTPException(409, "요청 상태가 바뀌었습니다. 현재 작업을 확인한 뒤 다시 선택하세요.")
                    script_retry = (identity[0] == 'script' and record.get('status') == 'failed'
                                    and _script_unsent_retry(run, session))
                    from newsflow.db.models import APIRequestReservation
                    from sqlalchemy import select
                    reservation = session.scalar(select(APIRequestReservation).where(
                        APIRequestReservation.request_id == f'intelligence:{run.id}')) if run else None
                    known_script_failure = (retry_known_script_failure and identity[0] == 'script'
                        and record.get('status') == 'failed' and run is not None
                        and run.kind == 'script' and run.status == 'failed' and run.finished_at is not None
                        and reservation is not None and reservation.status == 'failed'
                        and isinstance(reservation.usage, dict)
                        and all(type(reservation.usage.get(k)) is int for k in ('prompt_tokens', 'completion_tokens', 'search_calls')))
                    pre_dispatch_script = (identity[0] == 'script' and record.get('status') == 'failed'
                                           and not record.get('run_id'))
                    if not old_script and not pre_dispatch_script and not confirmed_retry and not (retry_preflight and identity[0] == 'analysis' and not_sent) and not script_retry and not known_script_failure:
                        raise HTTPException(409, "이전 요청이 진행 중이거나 전송 결과를 확인해야 합니다. 중복 과금 방지를 위해 다시 전송하지 않았습니다.")
                    history = [*record.get('history', []), {k:v for k,v in record.items() if k != 'history'}]
                    existing.value = json.dumps({'status':'running', 'kind':identity[0], 'history':history,
                        **({'retry_of_run_id':retry_failed_run_id} if confirmed_retry else {})})
                else:
                    if retry_failed_run_id is not None:
                        raise HTTPException(409, "다시 분석할 실패 기록이 현재 수집 회차와 일치하지 않습니다.")
                    session.add(AppSetting(key=key, value=json.dumps({"status": "running", "kind": identity[0]})))

            def remember(run_id):
                with sessions.begin() as session:
                    row = session.get(AppSetting, key)
                    row.value = json.dumps({**json.loads(row.value), "status": "running", "run_id": run_id})

            try:
                record = {"status": "success", **callback(remember)}
            except (IntelligenceError, ValueError) as exc:
                with sessions.begin() as session:
                    row = session.get(AppSetting, key)
                    record = json.loads(row.value)
                    if identity[0] == "script" and not record.get("run_id") and getattr(exc, "code", "") == "original_unavailable":
                        record.update(stage="original_article", dispatch_state="not_sent", message=str(exc)[:500])
                    row.value = json.dumps({**record, "status": "failed"})
                raise
            with sessions.begin() as session:
                row = session.get(AppSetting, key)
                record = {**json.loads(row.value), **record}
                row.value = json.dumps(record)
            return record
    except Timeout:
        raise HTTPException(409, "다른 뉴스 평가·대본 요청이 진행 중입니다.") from None



@router.get("/news/curation/request-review")
def review_request_risks(request: Request):
    from sqlalchemy import select
    from newsflow.db.models import APIRequestReservation as R
    from newsflow.intelligence.api_settings import _read, _unknown_analysis_reviews, _confirmed_rejections
    from newsflow.intelligence.news_request_review import risk_reviews
    sessions = request.app.state.sessions
    ai = read_studio_settings(sessions)
    if ai["provider"] not in {"openai", "claude_api"}:
        raise HTTPException(422, "기사 분석 API를 선택하세요.")
    with sessions() as session:
        settings = _read(session, ai["provider"])
        rows = list(session.scalars(select(R).where(R.provider == settings.provider, R.status == "unknown")))
        amounts = {r.id:r.reserved_usd for r in rows}
        rejected = _confirmed_rejections(session, rows)
        same = [dict(r, upper=amounts[r["id"]], other=False) for r in _unknown_analysis_reviews(session, settings, rows)]
        other = [dict(r, other=True) for r in risk_reviews(session, settings, rows)[1]]
        reviews = [r for r in same + other if not r["acknowledged"] and r["id"] not in rejected]
        return page(request, "curation_request_review.html", reviews=reviews, provider=settings.provider, model=settings.model)


@router.post("/news/curation/request-review")
def save_request_risk(request: Request, provider: str = Form(...), model: str = Form(...),
                      reservation_id: str = Form(...), fingerprint: str = Form(...),
                      other: bool = Form(False), consent: bool = Form(False)):
    from newsflow.intelligence.api_settings import APISettingsError, acknowledge_unknown_analysis
    from newsflow.intelligence.news_request_review import acknowledge
    sessions = request.app.state.sessions
    ai = read_studio_settings(sessions)
    if provider not in {"openai", "claude_api"} or (provider, model) != (ai["provider"], ai["model"]):
        raise HTTPException(409, "분석 설정이 변경됐습니다. 요청을 다시 확인하세요.")
    try:
        review = acknowledge if other else acknowledge_unknown_analysis
        review(sessions, provider, reservation_id=reservation_id, fingerprint=fingerprint, consent=consent)
    except APISettingsError as exc:
        raise HTTPException(422, str(exc)) from None
    return go("/news/curation/request-review")


@router.get("/api/curation/analysis-status")
def analysis_status(request: Request, collection_context_id: int):
    from .analysis_progress import status
    return JSONResponse(status(request.app.state.sessions, context(request), collection_context_id),
                        headers={"Cache-Control": "no-store"})


@router.post("/news/curation/analyze")
def analyze(request: Request, collection_context_id: int = Form(ge=1), consent: bool = Form(False),
            retry_failed_run_id: int | None = Form(None, ge=1)):
    ctx = context(request)
    if not consent or not ctx["api_selected"]:
        raise HTTPException(422, "선택한 API의 뉴스 자료 전송·사용량 발생 동의가 필요합니다.")
    if collection_context_id != ctx["run_id"]:
        raise HTTPException(409, "수집 회차가 변경됐습니다. 전체 평가 대상과 전송 동의를 다시 확인해 주세요.")
    article_ids = sorted(a.id for a in ctx["articles"])
    if not ctx["ready"] or not article_ids:
        raise HTTPException(422, "24시간 이내 뉴스·Trends 자료를 준비해 주세요.")
    from newsflow.news.analysis_candidates import shortlist
    candidates, selection = shortlist(ctx['articles'])
    candidate_ids = sorted(a.id for a in candidates)
    if not candidate_ids:
        raise HTTPException(422, "제목과 출처 주소가 있는 기사가 없습니다. 뉴스를 다시 수집하세요.")
    ai = ctx["ai"]
    try:
        result = _once(request, ["analysis", ctx["run_id"], sorted(article_ids), ai["provider"], ai["model"], WORKSPACE_TOP_K],
                       lambda remember: {"run_id": (request.app.state.news_analysis_access.service(request)
                           if hasattr(request.app.state, 'news_analysis_access') else service(request)).analyze(
                           candidate_ids, ai["provider"], True,
                           Options(ai["model"], timeout=CURATION_TIMEOUT_SECONDS,
                                   max_tokens=curation_output_tokens(ai["provider"], ai["model"])),
                           on_run=remember, curate=True,
                           trend_snapshot={**ctx["snapshot"], "collection_context_id": ctx["run_id"]},
                           curation_top_k=WORKSPACE_TOP_K), 'candidate_selection': selection}, retry_preflight=True, retry_failed_run_id=retry_failed_run_id)
    except (IntelligenceError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from None
    return go(f"/news?curation_id={result['run_id']}#curation-results")


@router.post("/news/curation/generate")
def generate(request: Request, analysis_id: int = Form(ge=1), rank: int = Form(ge=1, le=10),
             duration: int | None = Form(None), consent: bool = Form(False), automatic_result: bool = Form(False),
             retry_known_script_failure: bool = Form(False)):
    from dataclasses import asdict, replace
    from newsflow.intelligence.news_running_time import coverage
    from newsflow.shortform import allowed_duration, read as read_shortform

    if not consent or duration is not None and not allowed_duration(duration, True):
        raise HTTPException(422, "대본 전송·과금 동의와 영상 길이를 확인하세요.")
    with request.app.state.sessions() as session:
        analysis = session.get(IntelligenceRun, analysis_id)
        if (not analysis or analysis.status != "success" or not analysis.evidence.get("curation_contract")
                or analysis.provider not in {"openai", "claude_api"}):
            raise HTTPException(422, "성공한 화제성 평가를 선택하세요.")
        item = next((r for r in analysis.result["ranking"] if r["rank"] == rank), None)
        if item is None:
            raise HTTPException(422, "뉴스 순위를 확인하세요.")
        ids, provider, model = item["article_ids"], analysis.provider, analysis.options["model"]
        if duration is None:
            duration = coverage(item, analysis.evidence.get("articles", []))["seconds"]
    profile = read_shortform(request.app.state.sessions)
    short_profile = asdict(replace(profile, enabled=True, target_seconds=duration)) if duration not in (30,45,60) else None
    current = read_studio_settings(request.app.state.sessions)
    if current["provider"] != provider or current["model"] != model:
        raise HTTPException(422, "평가 이후 AI 선택이 변경됐습니다. 같은 API·모델을 선택해 주세요.")
    try:
        result = _once(request, ["script", analysis_id, rank, duration, provider, model],
                       lambda remember: {"draft_id": (request.app.state.news_analysis_access.service(request)
                           if hasattr(request.app.state, 'news_analysis_access') else service(request)).generate(
                           analysis_id, duration, provider, True, Options(model, timeout=60, max_tokens=2200),
                           article_ids=ids, on_run=remember, shortform_profile=short_profile)},
                       retry_known_script_failure=retry_known_script_failure and automatic_result)
        from newsflow.intelligence.news_source_review import verify_saved
        access = getattr(request.app.state, "news_analysis_access", None)
        verify_saved(access.service(request) if access else service(request), result["draft_id"])
    except (IntelligenceError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from None
    if automatic_result:
        return JSONResponse({"draft_id": result["draft_id"]})
    return go(f"/ai?draft_id={result['draft_id']}")


@router.get("/news/curation/{analysis_id}/ranking.json")
def export_ranking(request: Request, analysis_id: int):
    with request.app.state.sessions() as session:
        run = session.get(IntelligenceRun, analysis_id)
        if not run or run.status != "success" or not run.evidence.get("curation_contract"):
            raise HTTPException(404, "화제성 평가를 찾지 못했습니다.")
        return JSONResponse(ranking_json(run.result))


@router.get("/news/curation/drafts/{draft_id}/script.json")
def export_script(request: Request, draft_id: int):
    with request.app.state.sessions() as session:
        draft = session.get(ContentDraft, draft_id)
        if not draft or not draft.sources.get("curation_contract"):
            raise HTTPException(404, "화제성 대본을 찾지 못했습니다.")
        run = session.get(IntelligenceRun, draft.run_id)
        analysis = session.get(IntelligenceRun, run.options["analysis_run_id"])
        selected = set(run.options["selected_article_ids"])
        item = next(r for r in analysis.result["ranking"] if set(r["article_ids"]) == selected)
        return JSONResponse(script_json(draft.content, item["score"]))


@router.get("/news/script-repair/list")
def script_repairs(request: Request, analysis_id: int, rank: int):
    from sqlalchemy import select
    from newsflow.intelligence.script_repair import eligible
    with request.app.state.sessions() as session:
        analysis = session.get(IntelligenceRun, analysis_id)
        item = next((r for r in (analysis.result.get("ranking", []) if analysis else []) if r["rank"] == rank), None)
        if not item:
            raise HTTPException(404, "선택한 기사가 없습니다.")
        matches = [r for r in session.scalars(select(IntelligenceRun).where(
            IntelligenceRun.kind == "script", IntelligenceRun.status == "failed",
            IntelligenceRun.options["analysis_run_id"].as_integer() == analysis_id
        ).order_by(IntelligenceRun.id.desc())) if eligible(r) and r.options.get("selected_article_ids") == item["article_ids"]]
        return page(request, "news_script_repair.html", runs=matches, title=item["title"])


def _repair_form(request, run_id, *, value=None, error=None):
    from newsflow.intelligence.script_repair import eligible
    with request.app.state.sessions() as session:
        run = session.get(IntelligenceRun, run_id)
        if not eligible(run):
            raise HTTPException(404, "복구할 응답이 없습니다.")
        saved = run.result.get("editable_response")
        if value is None:
            value = saved if isinstance(saved, str) else json.dumps(saved, ensure_ascii=False, indent=2) if saved is not None else ""
        draft = session.query(ContentDraft).filter_by(run_id=run_id).first()
        try:
            parsed = json.loads(value)
        except (ValueError, RecursionError):
            parsed = None
        structured = parsed if (isinstance(parsed, dict) and isinstance(parsed.get("scenes"), list)
                    and 0 < len(parsed["scenes"]) <= 8 and all(isinstance(v, dict) for v in parsed["scenes"])) else None
        verification_failure, wire, signature = None, {}, None
        if draft:
            from newsflow.intelligence.news_source_review import digest, review_input, sentence_evidence
            payload = review_input(draft.content, draft.sources)
            signature = digest(payload)
            ticket = session.get(AppSetting, f"news.source-check:{draft.id}:{signature}")
            check = session.get(IntelligenceRun, int(ticket.value)) if ticket else None
            correction = session.get(AppSetting, f"news.source-check:{draft.id}:{signature}:correction")
            if correction:
                check = session.get(IntelligenceRun, int(correction.value)) or check
            if check and check.status == "failed" and (draft.sources.get("original_review") or {}).get("digest") != signature:
                verification_failure = check.message
                wire, _ = sentence_evidence(payload)
        return page(request, "news_script_repair.html", run=run, value=value, error=error, draft=draft,
                    structured=structured, verification_failure=verification_failure, wire=wire, signature=signature)


@router.get("/news/script-repair/{run_id}")
def script_repair_form(request: Request, run_id: int):
    return _repair_form(request, run_id)


@router.post("/news/script-repair/{run_id}")
def save_script_repair(request: Request, run_id: int, script: str = Form(max_length=200000),
                       form_edit: bool = Form(False), title: str = Form(""), hook: str = Form(""),
                       closing: str = Form(""), summary: str = Form(""), seconds: list[int] = Form([]),
                       narration: list[str] = Form([]), caption: list[str] = Form([])):
    from newsflow.intelligence.script_repair import save_repair
    try:
        payload = json.loads(script)
    except (ValueError, RecursionError):
        raise HTTPException(422, "대본의 JSON 형식을 확인하세요.") from None
    access = getattr(request.app.state, "news_analysis_access", None)
    if form_edit:
        scenes = payload.get("scenes") if isinstance(payload, dict) else None
        if not isinstance(scenes, list) or not len(scenes) == len(seconds) == len(narration) == len(caption) or not all(isinstance(v, dict) for v in scenes):
            raise HTTPException(422, "장면 입력을 확인하세요.")
        payload.update(title=title, hook=hook, summary=summary, closing=closing)
        for i, scene in enumerate(scenes):
            scene.update(seconds=seconds[i], narration=narration[i], caption=caption[i])
        script = json.dumps(payload, ensure_ascii=False, indent=2)
    with request.app.state.sessions() as session:
        run = session.get(IntelligenceRun, run_id)
        if not run:
            raise HTTPException(404, "작업을 찾을 수 없습니다.")
        provider = run.provider
    svc = access.service(request, provider) if access else service(request)
    try:
        save_repair(svc, run_id, payload)
    except (ValueError, IntelligenceError) as exc:
        raise HTTPException(422, str(exc)) from None
    return go(f"/news/script-repair/{run_id}")


@router.post("/news/script-repair/{run_id}/verify")
def verify_script_repair(request: Request, run_id: int, consent: bool = Form(False)):
    from newsflow.intelligence.news_source_review import verify_saved
    with request.app.state.sessions() as session:
        draft = session.query(ContentDraft).filter_by(run_id=run_id).first()
        if not draft or draft.sources.get("editorial_recovery", {}).get("failed_run_id") != run_id:
            raise HTTPException(404, "수정한 대본을 먼저 저장하세요.")
        draft_id = draft.id
        provider = session.get(IntelligenceRun, run_id).provider
    if not consent:
        raise HTTPException(422, "원문 검사 동의가 필요합니다.")
    access = getattr(request.app.state, "news_analysis_access", None)
    try:
        verify_saved(access.service(request, provider) if access else service(request), draft_id)
    except IntelligenceError as exc:
        return go(f"/news/script-repair/{run_id}")
    return go(f"/studio/shorts?draft_id={draft_id}")



@router.post("/news/script-repair/{run_id}/proof")
def save_script_proof(request: Request, run_id: int, signature: str = Form(max_length=64),
                      passage: list[str] = Form([]), confirmed: bool = Form(False)):
    from newsflow.intelligence.news_source_review import digest, review_input, sentence_evidence, verified_checks
    if not confirmed:
        raise HTTPException(422, "각 문구의 원문 근거를 확인하세요.")
    with request.app.state.sessions.begin() as session:
        session.connection().exec_driver_sql("BEGIN IMMEDIATE")
        draft = session.query(ContentDraft).filter_by(run_id=run_id).first()
        if not draft or draft.sources.get("editorial_recovery", {}).get("failed_run_id") != run_id:
            raise HTTPException(404, "복구한 대본이 없습니다.")
        payload = review_input(draft.content, draft.sources)
        if signature != digest(payload):
            raise HTTPException(409, "대본이 바뀌었습니다. 현재 문구와 다시 대조하세요.")
        draft_id = draft.id
        if (draft.sources.get("original_review") or {}).get("digest") != signature:
            ticket = session.get(AppSetting, f"news.source-check:{draft.id}:{signature}")
            run = session.get(IntelligenceRun, int(ticket.value)) if ticket else None
            if not run or run.status != "failed":
                raise HTTPException(409, "완료된 실패 기록을 확인할 수 없습니다.")
            wire, offsets = sentence_evidence(payload)
            if len(passage) != len(wire["fields"]):
                raise HTTPException(422, "모든 문구에 원문 근거가 필요합니다.")
            checks = []
            for key, refs in zip(wire["fields"], passage):
                ids = refs.upper().replace(",", " ").split()
                if not ids or any(i not in offsets for i in ids):
                    raise HTTPException(422, f"{key}의 근거 문장 번호를 확인하세요.")
                checks.append({"key":key, "supported":True, "sentence_ids":ids})
            proof = verified_checks({"checks":checks}, payload)
            from newsflow.db.models import utcnow
            draft.sources = {**draft.sources, "original_review":{
                "digest":signature, "method":"editorial_passage_review", "reviewed_at":utcnow().isoformat(),
                "prior_failed_review":run.id, "checks":proof}}
    return go(f"/studio/shorts?draft_id={draft_id}")

