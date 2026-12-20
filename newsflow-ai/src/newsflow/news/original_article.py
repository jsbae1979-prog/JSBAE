"""Read only the selected publisher article, via the public, robots-aware transport."""

import hashlib
import json
import re
from difflib import SequenceMatcher
from html import unescape
from html.parser import HTMLParser

from .rss_adapter import FeedError, PublicRSSAdapter


class ArticleUnavailable(ValueError):
    pass


def clean(text):
    return " ".join(unescape(text).split())


def same_headline(selected, published):
    def key(value):
        return re.sub(r"[^가-힣a-z0-9]", "", value.casefold())

    a, b = key(selected), key(published)
    return bool(
        a and b and (a == b or len(a) >= 10 and a in b or SequenceMatcher(None, a, b).ratio() >= 0.74)
    )


class ArticleHTML(HTMLParser):
    void = set("area base br col embed hr img input link meta param source track wbr".split())
    containers = {
        "articlebody",
        "article-body",
        "article_body",
        "articlebodycontents",
        "article-view-content-div",
        "articletext",
        "art_body",
        "art-body",
        "dic_area",
        "view-article",
        "article_txt",
        "article-body-content",
        "articlebodycontent",
        "amp_content",
    }

    def __init__(self):
        super().__init__()
        self.stack = []
        self.parts = []
        self.article_parts = []
        self.article_count = 0
        self.body_count = 0
        self.structured = []
        self.headline = ""
        self.heading_text = []
        self.page_title = []
        self.restricted = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "meta" and a.get("property") == "og:title":
            self.headline = a.get("content") or ""
        if tag in self.void:
            if tag == "br" and self.stack:
                self.append_text(self.stack[-1][1], "\n")
            return
        state = self.stack[-1][1] if self.stack else ""
        identifiers = {s.lower() for k in ("id", "class", "itemprop") for s in (a.get(k) or "").split()}
        if state not in {"skip", "json"}:
            if tag == "script" and (a.get("type") or "").lower() == "application/ld+json":
                state = "json"
            elif tag in {
                "script",
                "style",
                "aside",
                "nav",
                "footer",
                "header",
                "figure",
                "form",
                "noscript",
            } or identifiers.intersection({"related", "advertisement", "content_banner", "comments", "byline", "copyright"}):
                state = "skip"
            elif tag == "div" and a.get("id") == "body_wrap" and "body-wrap" in identifiers:
                state = "body_wrapper"
            elif identifiers & self.containers or (state == "body_wrapper" and tag == "div" and "content" in identifiers):
                if state != "body":
                    self.body_count += 1
                state = "body"
            elif tag == "article" and state != "body":
                self.article_count += 1
                state = "article"
            elif tag == "title":
                state = "title"
            elif tag == "h1":
                state = "heading"
        self.stack.append((tag, state))
        if tag in {"p", "div", "section"}:
            self.append_text(state, "\n")

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                if tag in {"p", "div", "section"}:
                    self.append_text(self.stack[i][1], "\n")
                del self.stack[i:]
                break

    def append_text(self, state, text):
        if state == "body":
            self.parts.append(text)
        elif state == "article":
            self.article_parts.append(text)

    def handle_data(self, data):
        state = self.stack[-1][1] if self.stack else ""
        if state in {"body", "article"}:
            self.append_text(state, data)
        elif state == "heading":
            self.heading_text.append(data)
        elif state == "title":
            self.page_title.append(data)
        elif state == "json":
            try:
                self.read_schema(json.loads(data))
            except (ValueError, RecursionError):
                pass

    def read_schema(self, obj):
        if isinstance(obj, list):
            for child in obj:
                self.read_schema(child)
        elif isinstance(obj, dict):
            types = obj.get("@type")
            types = types if isinstance(types, list) else [types]
            if any(
                t in ("Article", "NewsArticle", "ReportageNewsArticle", "AnalysisNewsArticle") for t in types
            ):
                if str(obj.get("isAccessibleForFree", "")).lower() == "false":
                    self.restricted = True
                if isinstance(obj.get("headline"), str) and isinstance(obj.get("articleBody"), str):
                    self.structured.append((obj["headline"], obj["articleBody"]))
            self.read_schema(obj.get("@graph"))


def read_body(raw, title):
    try:
        html = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        html = raw.decode("cp949")
    doc = ArticleHTML()
    doc.feed(html)
    doc.close()
    if doc.restricted:
        raise ArticleUnavailable("구독 제한 기사입니다.")
    candidates = list(doc.structured)
    heading = doc.headline or "".join(doc.heading_text) or "".join(doc.page_title)
    if doc.body_count == 1:
        candidates.append((heading, "".join(doc.parts)))
    elif not doc.body_count and doc.article_count == 1:
        candidates.append((heading, "".join(doc.article_parts)))
    for heading, body in candidates:
        if not same_headline(title, heading):
            continue
        body = clean(re.sub(r"<[^>]{1,200}>", " ", body))
        if re.search(r"구독자 전용|로그인 후 (?:기사|본문)|subscribe to (?:continue|read)", body, re.I):
            continue
        if (
            len(body) >= 100
            and len(body.split()) >= 15
            and len(re.split(r"[.!?。](?:\s|$)", body)) >= 3
            and clean(title) != body
        ):
            return body
    raise ArticleUnavailable("선택한 제목과 일치하는 기사 본문을 확인하지 못했습니다.")


def load_originals(articles, fetch=None):
    fetch = fetch or PublicRSSAdapter(article=True).fetch
    result = []
    if not articles:
        raise ArticleUnavailable("선택한 기사 출처가 없습니다.")
    for article in articles:
        message = "본문을 확인할 공개 출처가 없습니다."
        for source in article.get("sources", []):
            url = source.get("url") or ""
            try:
                body = read_body(fetch(url, 7), article["title"])
            except ArticleUnavailable as exc:
                message = str(exc)
                continue
            except FeedError as exc:
                message = str(exc) if exc.kind.value == "robots" else "원문 서버 응답을 확인하지 못했습니다."
                continue
            except (UnicodeError, ValueError, OSError, RecursionError):
                message = "원문 서버가 응답하지 않거나 자동 열람을 허용하지 않습니다."
                continue
            # Preserve the full source fingerprint; only send bounded, whole sentences.
            limit = min(4500, 5500 // len(articles))
            if len(body) > limit:
                sentences = re.split(r"(?<=[.!?。])\s+", body)
                pieces = []
                for part in range(3):
                    group = sentences[len(sentences) * part // 3 : len(sentences) * (part + 1) // 3]
                    if part == 2:
                        group = list(reversed(group))
                    chosen = []
                    for sentence in group:
                        if sum(map(len, chosen)) + len(sentence) + len(chosen) > limit // 3:
                            break
                        chosen.append(sentence)
                    pieces.extend(reversed(chosen) if part == 2 else chosen)
                excerpt = " ".join(pieces)
            else:
                excerpt = body
            if len(excerpt) < 100:
                message = "검증할 수 있는 본문 문장이 부족합니다."
                continue
            result.append(
                {
                    **article,
                    "summary": excerpt,
                    "original_url": url,
                    "original_sha256": hashlib.sha256(body.encode()).hexdigest(),
                }
            )
            break
        else:
            raise ArticleUnavailable(
                f"〈{article['title'][:65]}〉 {message} 원문을 확인한 뒤 다시 시도하거나 다른 기사를 선택하세요."
            )
    return result
