"""Project display information derived exclusively from confirmed publication receipts."""
from datetime import UTC, datetime


def _time(value):
    try:
        at = datetime.fromisoformat(str(value))
        return (at if at.tzinfo else at.replace(tzinfo=UTC)).timestamp()
    except (ValueError, TypeError, OverflowError):
        return 0


def visible_projects(projects, receipts, removed, include_exports):
    from newsflow.meta.permalinks import instagram_permalink

    by_id = {row["id"]: dict(row) for row in projects}
    for receipt in sorted(receipts, key=lambda item: _time(item.get("at")), reverse=True):
        key = receipt["projectId"]
        row = by_id.get(key)
        if row is None:
            if (not include_exports or not key.startswith("export:") or receipt.get("mediaKind") != "video"
                    or "library:" + key in removed):
                continue
            row = by_id[key] = {
                "id": key, "title": receipt["title"], "kind": "published_video",
                "sourceLabel": "게시한 영상", "technicalStatus": "published",
                "href": "/studio/publishing?section=published", "publicationOnly": True,
                "thumbnailUrl": receipt.get("thumbnailUrl"), "mediaUrl": None, "updatedAt": receipt["at"],
                "publishApprovalStatus": "approved", "contentReviewStatus": "reviewed",
            }
        platforms = row.setdefault("publishedPlatforms", [])
        if receipt["platform"] not in platforms:
            platforms.append(receipt["platform"])
        row.setdefault("publishedAt", receipt["at"])
        if "publishedUrl" not in row and receipt["platform"] == "instagram":
            link = instagram_permalink(receipt.get("permalink"))
            if link:
                row["publishedUrl"] = link
    for row in by_id.values():
        row["activityAt"] = max((row.get("publishedAt"), row["updatedAt"]), key=_time)
    return sorted(by_id.values(), key=lambda row: _time(row["activityAt"]), reverse=True)
