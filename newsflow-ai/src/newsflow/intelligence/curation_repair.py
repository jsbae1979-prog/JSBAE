"""Recover a received TOP 3 response locally. The strict review validator stays authoritative."""
from copy import deepcopy
import re

from .curation import COMPONENTS, GLOBAL_COMPONENTS, CurationValidationError, validate_ranking


def _text(value):
    return " ".join((value or "").split())


def _source_copy(group):
    # Prefer an entire supplied sentence; never cut through a condition, date or negation.
    # For title-only groups pick the fuller headline (often the follow-up with the date).
    sources = sorted(group, key=lambda a: (len(_text(a["summary"])), len(_text(a["title"])), -a["id"]), reverse=True)
    for article in sources:
        title = re.sub(r"^\[(속보|단독|종합|영상|사진)\]\s*", "", _text(article["title"]))
        if not re.search(r"[가-힣A-Za-z]{2}", title) or title.endswith(("...", "…")):
            continue
        summary = _text(article["summary"])
        sentence = re.split(r"(?<=[.!?])\s+", summary, maxsplit=1)[0]
        if not (8 <= len(sentence) <= 96 and sentence.endswith((".", "?", "!"))):
            sentence = title
        if not 5 <= len(sentence) <= 96:
            continue
        return article, title, sentence
    return None


def _topic(title, feed_title):
    # A short literal subject shared with the proposed headline. Never splice separated
    # words into a new assertion. A neutral publisher headline is used if no subject fits.
    words = re.findall(r"[가-힣A-Za-z]+", feed_title)
    for width in (3, 2, 1):
        for start in range(len(words) - width + 1):
            phrase = " ".join(words[start:start + width])
            if (2 <= len(phrase) <= 24 and phrase in title and
                    not re.search(r"(?:한다|했다|됐다|하는|되는|어떻게|확실시|전망|확인|보고|되나|핵심)$", phrase)
                    and (width > 1 or len(phrase) >= 3 or phrase.isupper())):
                return phrase
    return ""


def _rebuild(candidate, index, articles):
    item = candidate["ranking"][index]
    group = [articles[i] for i in item["article_ids"]]
    source = _source_copy(group)
    if source is None:
        return None
    article, title, excerpt = source
    topic = _topic(title, item["feed_copy"]["title"])
    publisher = next((_text(s.get("publisher")) for s in article.get("sources", [])
                      if 1 < len(_text(s.get("publisher"))) <= 30), "")
    if not topic and not publisher:
        return None
    if not topic:
        heading = f"{publisher} 보도의 핵심은?"
    elif re.search(r"표결|투표일|접수 기간|개막일", title):
        heading = f"{topic}\n어떤 일정이 거론됐나?"
    elif re.search(r"감사원|조사 결과|감사 결과", title):
        heading = f"{topic}\n무엇이 조사됐나?"
    elif re.search(r"하락|상승|반등|급락|급등", title):
        heading = f"{topic}\n어떤 흐름이 나타났나?"
    else:
        heading = f"이번 보도의 초점\n{topic}"
    fields = {**COMPONENTS, **GLOBAL_COMPONENTS}
    scores = [(v, k) for k, v in item["components"].items() if v is not None and v > 0]
    if scores:
        _, key = max(scores, key=lambda pair: pair[0])
        reason = f"이 기사 묶음에서 가장 높게 평가한 선정 항목은 ‘{fields[key].split(' ·')[0]}’입니다."
    else:
        reason = "이번 수집 기사를 비교해 선정한 주제입니다. 판단 근거는 연결된 기사에서 확인할 수 있습니다."
    angle = f"‘{topic}’에 관해 보도가 확인한 내용과 추가 확인이 필요한 점을 구분해 설명합니다." if topic else "연결된 기사의 핵심 내용과 아직 확인되지 않은 점을 구분해 설명합니다."
    item.update(summary=excerpt, reason=reason, feed_copy={"title": heading, "description": excerpt})
    comparison = next(c for c in candidate["comparisons"] if set(c["article_ids"]) == set(item["article_ids"]))
    comparison.update(reason=reason, uncertainties="수집된 기사 제목·요약 범위에서 확인했습니다. 세부 내용은 원문 확인이 필요합니다.")
    if comparison.get("viewer_angle"):
        comparison["viewer_angle"] = angle
    if index == 0:
        candidate["recommended_angle"] = angle
    return article["id"]


def validate_received_ranking(output, evidence):
    """One bounded local repair per affected rank; never dispatch, guess IDs or alter scores."""
    try:
        return validate_ranking(output, evidence)
    except CurationValidationError as error:
        if (error.failure_reason != "curation_numbers" or not error.number_check
                or evidence["curation_contract"].get("top_k") != 3
                or evidence["curation_contract"].get("feed_copy_version") != 1):
            raise
        first = error
    candidate = deepcopy(output)
    articles = {a["id"]: a for a in evidence["articles"]}
    repairs = {}
    diagnostic = first
    while True:
        position = diagnostic.number_check["position"]
        pending = [position]
        if diagnostic.number_check["origin_hint"] == "other_article_only":
            # A mixed response can also import qualitative claims into title-only
            # siblings. Reground those too, but only after their bindings are checked.
            pending += [i for i, row in enumerate(candidate["ranking"], 1)
                        if i != position and i not in repairs and all(
                            a in articles and not _text(articles[a]["summary"]) for a in row["article_ids"])]
        for rank in pending:
            row = candidate["ranking"][rank-1]
            ids = row["article_ids"]
            if (rank in repairs or not ids or any(i not in articles for i in ids)
                    or not any(set(c["article_ids"]) == set(ids) for c in candidate["comparisons"])):
                raise first
            source_id = _rebuild(candidate, rank-1, articles)
            if source_id is None:
                raise first
            repairs[rank] = {"rank": rank, "source_id": source_id}
        try:
            result = validate_ranking(candidate, evidence)
            break
        except CurationValidationError as error:
            if error.failure_reason != "curation_numbers" or not error.number_check:
                raise
            diagnostic = error
    result["source_repair"] = {"mode": "local", "initial_failure": first.diagnostics(),
                               "ranking": [repairs[k] for k in sorted(repairs)]}
    return result
