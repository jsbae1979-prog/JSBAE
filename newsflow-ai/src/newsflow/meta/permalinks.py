"""Persist only canonical Instagram media links returned by the provider."""
import re
from sqlalchemy import select
from newsflow.db.models import AppSetting

PREFIX = "meta.pub.link."


def instagram_permalink(value):
    if isinstance(value, str) and re.fullmatch(
        r"https://(?:www\.)?instagram\.com/(?:[A-Za-z0-9_.]{1,30}/)?(?:p|reel|reels)/[A-Za-z0-9_-]+/?", value
    ):
        return value
    return None


def save_link(session, receipt_id, url):
    url = instagram_permalink(url)
    if url:
        session.merge(AppSetting(key=PREFIX + receipt_id, value=url))


def receipt_links(session, ids):
    keys = [PREFIX + key for key in ids]
    return {key[len(PREFIX):]: instagram_permalink(value) for key, value in session.execute(
        select(AppSetting.key, AppSetting.value).where(AppSetting.key.in_(keys))
    )} if keys else {}
