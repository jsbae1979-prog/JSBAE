"""Provider-independent reference metadata for a future trend shorts studio.

No media is downloaded and no provider request is made by this module.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
import math
import re
from urllib.parse import parse_qs, urlsplit


_VIDEO_ID = re.compile(r'^[A-Za-z0-9_-]{11}$')
_DURATION = re.compile(r'^P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+(?:\.\d+)?)S)?)?$')


def youtube_video_id(url: str) -> str:
    """Accept normal YouTube share, watch and shorts URLs without fetching them."""
    if not isinstance(url, str) or len(url) > 2048:
        raise ValueError('유튜브 영상 링크를 확인하세요.')
    try:
        parsed = urlsplit(url.strip())
        host = (parsed.hostname or '').lower()
        if parsed.scheme != 'https' or parsed.username or parsed.password or parsed.port not in (None, 443):
            raise ValueError
        parts = [p for p in parsed.path.split('/') if p]
        if host in {'youtu.be', 'www.youtu.be'} and len(parts) == 1:
            video_id = parts[0]
        elif host in {'youtube.com', 'www.youtube.com', 'm.youtube.com'}:
            if parts == ['watch']:
                values = parse_qs(parsed.query).get('v', [])
                if len(values) != 1:
                    raise ValueError
                video_id = values[0]
            elif len(parts) == 2 and parts[0] == 'shorts':
                video_id = parts[1]
            else:
                raise ValueError
        else:
            raise ValueError
        if not _VIDEO_ID.fullmatch(video_id):
            raise ValueError
        return video_id
    except (TypeError, ValueError):
        raise ValueError('유튜브 영상 링크를 확인하세요.') from None


def duration_seconds(value: str) -> float | None:
    """Return seconds for YouTube's ISO 8601 duration, or None if unavailable."""
    if not isinstance(value, str):
        return None
    match = _DURATION.fullmatch(value)
    if not match or not any(part is not None for part in match.groups()):
        return None
    days, hours, minutes, seconds = (float(x or 0) for x in match.groups())
    result = days * 86400 + hours * 3600 + minutes * 60 + seconds
    return result if result > 0 else None


@dataclass(frozen=True)
class Reference:
    video_id: str
    title: str
    channel: str
    published_at: str
    duration: float | None
    views: int | None
    views_per_day: float | None
    description: str = ''

    def __post_init__(self):
        if (not isinstance(self.video_id, str) or not _VIDEO_ID.fullmatch(self.video_id)
                or not isinstance(self.title, str) or len(self.title) > 300
                or not isinstance(self.channel, str) or len(self.channel) > 200
                or not isinstance(self.description, str) or len(self.description) > 2000
                or not isinstance(self.published_at, str) or len(self.published_at) > 50
                or (self.views is not None and (type(self.views) is not int or not 0 <= self.views <= 10**20))):
            raise ValueError('영상 정보를 확인하세요.')
        for value in (self.duration, self.views_per_day):
            if value is not None and (type(value) not in (int, float) or not math.isfinite(value) or value < 0):
                raise ValueError('영상 정보를 확인하세요.')


def reference_from_video(item: dict, *, now: datetime | None = None) -> Reference:
    """Keep unknown metrics unknown; short duration does not prove Shorts format."""
    if not isinstance(item, dict) or not _VIDEO_ID.fullmatch(str(item.get('id', ''))):
        raise ValueError('영상 정보를 확인하세요.')
    snippet = item.get('snippet') or {}
    details = item.get('contentDetails') or {}
    statistics = item.get('statistics') or {}
    if not all(isinstance(x, dict) for x in (snippet, details, statistics)):
        raise ValueError('영상 정보를 확인하세요.')
    published = snippet.get('publishedAt') or ''
    try:
        dt = datetime.fromisoformat(published.replace('Z', '+00:00'))
        if dt.tzinfo is None:
            raise ValueError
    except (AttributeError, TypeError, ValueError):
        dt = None
    raw = statistics.get('viewCount')
    views = int(raw) if isinstance(raw, str) and re.fullmatch(r'\d{1,20}', raw) else None
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise ValueError('시간대를 확인하세요.')
    age = (now - dt).total_seconds() if dt else None
    # Do not invent a value for future/unknown publication dates or unavailable views.
    daily = round(views / max(age / 86400, 1), 1) if views is not None and age is not None and age >= 0 else None
    return Reference(item['id'], str(snippet.get('title') or '')[:300],
                     str(snippet.get('channelTitle') or '')[:200], published if dt else '',
                     duration_seconds(details.get('duration')), views, daily,
                     str(snippet.get('description') or '')[:2000])
