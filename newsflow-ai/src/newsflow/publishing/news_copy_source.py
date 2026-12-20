"""Editorial input for posting copy when an enriched production snapshot exceeds its limit."""

def news_copy_source(content):
    story = content.get("story") or {}
    sources = content.get("sources") or {}
    def excerpt(row, key, limit):
        value = row.get(key)
        return value[:limit] if isinstance(value, str) else ""

    scenes = [{"caption": excerpt(s, "caption", 150), "narration": excerpt(s, "narration", 240)}
              for s in (story.get("scenes") or [])[:10] if isinstance(s, dict)]
    articles = []
    for article in (sources.get("articles") or [])[:3]:
        if isinstance(article, dict):
            articles.append({"title": excerpt(article, "title", 160), "summary": excerpt(article, "summary", 400),
                             "original_url": excerpt(article, "original_url", 500)})
    analysis = story.get("analysis")
    terms = analysis.get("topic_terms") if isinstance(analysis, dict) else None
    terms = [term[:30] for term in terms[:5] if isinstance(term, str)] if isinstance(terms, list) else []
    return {"title": content["title"],
            "story": {**({"analysis": {"topic_terms": terms}} if terms else {}),
                      "summary": excerpt(story, "summary", 500), "scenes": scenes},
            "sources": {"articles": articles}}
