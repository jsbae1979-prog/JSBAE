"""Editable posting text derived from the selected news article and its finished script."""
import re


def article_copy(title, story, sources):
    if not isinstance(story, dict) or not isinstance(sources, dict) or sources.get("origin") == "original_trend_story":
        return None
    articles = sources.get("articles")
    if not isinstance(articles, list) or not articles or not isinstance(articles[0], dict):
        return None
    article = articles[0]
    headline = article.get("title")
    if not isinstance(headline, str) or not headline.strip():
        return None
    def clean(value):
        return " ".join(value.split()) if isinstance(value, str) else ""

    summary = clean(story.get("summary"))
    description = summary or clean(article.get("summary"))
    if not description:
        description = " ".join(clean(s.get("narration")) for s in (story.get("scenes") or [])
                               if isinstance(s, dict)).strip() or headline
    analysis = story.get("analysis") or {}
    evidence = " ".join([headline, clean(article.get("summary")), title, summary])
    def compact(text):
        return "".join(re.findall(r"[가-힣a-zA-Z0-9]+", text)).casefold()
    corpus = compact(evidence)
    tags = []
    def add(word):
        tag = "#" + word
        if 2 <= len(word) <= 20 and word.casefold() in corpus and tag.casefold() not in {t.casefold() for t in tags}:
            tags.append(tag)
    if isinstance(analysis, dict) and isinstance(analysis.get("topic_terms"), list):
        for term in analysis["topic_terms"][:5]:
            if isinstance(term, str) and re.fullmatch(r"[가-힣A-Za-z0-9 ]{2,30}", term):
                add(term.replace(" ", ""))
    scores = {}
    stop = set("너무 국내 대폭 통해 이번 위해 크게 관련 어떤 어떻게 무엇 직접 없는 있는 높은 확인 대한 대해 소개 이유 앞두고 하면 전망입니다 실제 새로 처음 한다 했다 연다 준비하는 외부 이용 잘못 요구 체험 계획 목표 전망 새해 비상".split())
    for name in re.findall(r"""['‘“]([가-힣A-Za-z0-9]{2,16})['’”]""", headline):
        if name not in stop:
            scores[name] = 8
    for text, weight in [(headline, 4), (title, 3), (summary, 2), (clean(article.get("summary"))[:500], 1)]:
        words = set()
        for raw in re.findall(r"[가-힣a-zA-Z0-9]+", text):
            word = re.sub(r"(?:에서는|에서도|에서|에게|으로|에는|에도|부터|까지|처럼|보다|엔|와|과|은|는|이|가|을|를|의|로)$", "", raw)
            if len(word) < 2:
                word = raw
            if (word not in words and word not in stop and 2 <= len(word) <= 20 and not word.isdigit()
                    and not re.search(r"(니다|어요|에요|해야|인데|지만|거나|으며|했고|했고요|하는|하면|까|했다|한다)$", raw)):
                specific = (len(word) >= 3 and re.search(r"[A-Z]|(?:규정|선물|안경|은행|시장|금리|정책|팝업|[가-힣]동)$",word))
                scores[word] = scores.get(word, 0) + weight + (3 if specific else 0)
                words.add(word)
    for word in sorted(scores, key=scores.get, reverse=True):
        if len(tags) >= 5:
            break
        add(word)
    return {"title": title[:100], "description": description[:1500], "hashtags": tags}
