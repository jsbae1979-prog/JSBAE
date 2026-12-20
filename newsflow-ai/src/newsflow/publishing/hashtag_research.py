"""Find recurring public hashtags in topic-specific, high-performing posts."""
from collections import Counter
from datetime import datetime, timedelta, timezone
import re

from sqlalchemy import select
from newsflow.db.models import PlatformAccount
from newsflow.meta.graph import MetaGraph
from newsflow.trend.youtube_metadata import public_metadata_transport

TAG = re.compile(r"(?<!\w)#(\w{1,30})(?!\w)")
GENERIC = {"shorts","reels","fyp","viral","trending","explore","follow","followme","쇼츠","릴스","맞팔","선팔","좋아요","팔로우","추천","인기","추천떠라"}


def _youtube(state, topic):
    with state.sessions() as db:
        account = db.scalar(select(PlatformAccount.id).where(PlatformAccount.platform=="youtube",
            PlatformAccount.status=="connected", PlatformAccount.api_ready.is_(True)).order_by(PlatformAccount.id))
    if not account:
        return []
    bundle,_ = state.youtube.access_for_upload(account, consent=True)
    headers = {"Authorization":"Bearer "+bundle.access_token.get_secret_value()}
    url = "https://www.googleapis.com/youtube/v3/"
    cutoff = datetime.now(timezone.utc)-timedelta(days=30)
    data = public_metadata_transport(url+"search", dict(part="snippet",type="video",videoDuration="short",
        order="viewCount",relevanceLanguage="ko",q=topic,maxResults=25,publishedAfter=cutoff.strftime("%Y-%m-%dT%H:%M:%SZ")),headers)
    ids = [row["id"]["videoId"] for row in data.get("items",[]) if row.get("id",{}).get("videoId")]
    if not ids:
        return []
    videos = public_metadata_transport(url+"videos",dict(part="snippet",id=",".join(ids),
        fields="items(id,snippet(title,description))"),headers)
    return [(r["id"],r["snippet"]["title"]+" "+r["snippet"]["description"]) for r in videos.get("items",[])]


def _instagram(state, topic):
    from newsflow.meta.service import MetaConnections
    accounts = getattr(state,"meta_connections",None) or MetaConnections(state.sessions,state.config.data_dir)
    account = next((a for a in accounts.accounts() if a["instagramReady"]), None)
    if not account:
        return []
    token, user, _ = accounts.credential(account["id"], "instagram", account["revision"])
    api = MetaGraph(accounts.config()["graphVersion"],timeout=8)
    found = api.call("GET","ig_hashtag_search",token,{"user_id":user,"q":topic}).get("data",[])
    if not found:
        return []
    media = api.call("GET",str(found[0]["id"])+"/top_media",token,{"user_id":user,"fields":"id,caption","limit":25})
    return [(r["id"],r.get("caption","")) for r in media.get("data",[]) if r.get("id")]


def candidates(state, copy, platform):
    seeds = [t.lstrip("#") for t in copy["hashtags"]] + re.findall(r"[가-힣A-Za-z0-9]{2,30}",copy["title"])
    topic = next((s for s in seeds if s.casefold() not in GENERIC and re.fullmatch(r"\w{2,30}",s)), None)
    if not topic or platform not in ("youtube","instagram"):
        return []
    try:
        posts = (_youtube if platform=="youtube" else _instagram)(state,topic)
    except Exception:
        return []  # Optional evidence; credentials and provider errors never enter the AI payload.
    frequency = Counter()
    for caption in dict(posts).values():
        if not isinstance(caption,str):
            continue
        tags = {t.casefold() for t in TAG.findall(caption)}
        frequency.update(sorted(tags-GENERIC))
    return ["#"+tag for tag,count in frequency.most_common(12) if count>=2]
