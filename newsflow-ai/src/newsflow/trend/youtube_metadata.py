"""YouTube public metadata lookup. Transport and credentials are injected.

This component does not download media or transmit transcripts.  Search results
are candidates, since the API's short-duration filter is not a Shorts flag.
"""
from datetime import datetime, timedelta, timezone
import json
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .reference import reference_from_video
from .promotion_filter import explicit_promotion

_BASE = 'https://www.googleapis.com/youtube/v3/'
_ID = re.compile(r'^[A-Za-z0-9_-]{11}$')
MAX_SUBSCRIBERS = 10_000_000


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def public_metadata_transport(url, params, headers):
    """Bounded read-only request; keys go in headers and failures do not echo them."""
    if url not in {_BASE + 'search', _BASE + 'videos', _BASE + 'channels'}:
        raise ValueError('유튜브 검색 주소를 확인하세요.')
    request = Request(url + '?' + urlencode(params), headers=headers, method='GET')
    try:
        with build_opener(_NoRedirect()).open(request, timeout=15) as response:
            raw = response.read(2_000_001)
        if len(raw) > 2_000_000:
            raise ValueError
        return json.loads(raw)
    except (HTTPError, URLError, TimeoutError, OSError, ValueError, UnicodeError):
        raise ValueError('유튜브 공개 영상 정보를 가져오지 못했습니다. 연결과 사용량을 확인하세요.') from None


class YouTubeMetadata:
    def __init__(self, transport, api_key=None, *, access_token=None):
        if (not callable(transport) or bool(api_key) == bool(access_token) or
                not isinstance(api_key or access_token, str) or not (api_key or access_token).strip() or
                any(c in (api_key or access_token) for c in '\r\n')):
            raise ValueError('유튜브 검색 연결을 확인하세요.')
        self._transport = transport
        self._headers = {'X-Goog-Api-Key': api_key} if api_key else {'Authorization': 'Bearer ' + access_token}

    def popular_candidates(self, topic='', *, limit=10, days=30, now=None):
        """Rank bounded search candidates by views per subscriber, unknown last."""
        if not isinstance(topic, str) or len(topic) > 120 or type(limit) is not int or not 1 <= limit <= 50:
            raise ValueError('검색 조건을 확인하세요.')
        if type(days) is not int or not 1 <= days <= 365:
            raise ValueError('검색 기간을 확인하세요.')
        now = now or datetime.now(timezone.utc)
        self.last_review_candidates = []
        if now.tzinfo is None:
            raise ValueError('시간대를 확인하세요.')
        params = {'part': 'snippet', 'type': 'video', 'videoDuration': 'short',
                  'maxResults': 50, 'order': 'viewCount',
                  'publishedAfter': (now - timedelta(days=days)).astimezone(timezone.utc).isoformat().replace('+00:00', 'Z')}
        if topic.strip():
            params['q'] = topic.strip()
        ids = []
        self.last_search_partial = False
        for order in ('viewCount', 'date', 'relevance'):
            try:
                data = self._transport(_BASE + 'search', {**params, 'order': order}, dict(self._headers))
                if not isinstance(data, dict) or not isinstance(data.get('items'), list):
                    raise ValueError('유튜브 검색 결과를 확인하세요.')
            except (ValueError, OSError, TimeoutError):
                if order == 'viewCount':
                    raise
                self.last_search_partial = True
                continue
            for item in data['items'][:50]:
                value = item.get('id', {}).get('videoId') if isinstance(item, dict) and isinstance(item.get('id'), dict) else None
                if isinstance(value, str) and _ID.fullmatch(value) and value not in ids:
                    ids.append(value)
        if not ids:
            return []
        self.last_candidate_count = len(ids)
        entries = {}
        channel_ids = []
        video_items = []
        for offset in range(0, len(ids), 50):
            data = self._transport(_BASE + 'videos', {'part': 'snippet,contentDetails,statistics',
                'id': ','.join(ids[offset:offset+50])}, dict(self._headers))
            if not isinstance(data, dict) or not isinstance(data.get('items'), list):
                raise ValueError('유튜브 영상 정보를 확인하세요.')
            video_items.extend(data['items'])
        for item in video_items:
            try:
                row = reference_from_video(item, now=now)
                # YouTube's `short` search includes videos up to four minutes;
                # use the measured duration to narrow the candidate list to 3 min.
                if row.duration is None or not 0 < row.duration <= 180:
                    continue
                snippet = item.get('snippet') or {}
                channel_id = snippet.get('channelId')
                if row.video_id not in ids or not isinstance(channel_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', channel_id):
                    continue
                entries[row.video_id] = (row, channel_id)
                if channel_id not in channel_ids:
                    channel_ids.append(channel_id)
            except (TypeError, ValueError):
                continue
        counts, channel_descriptions = {}, {}
        if channel_ids:
            # Subscriber counts are supplemental: channel statistics can be
            # unavailable while the actual video search still succeeded.
            items = []
            for offset in range(0, len(channel_ids), 50):
                try:
                    channels = self._transport(_BASE + 'channels', {'part': 'snippet,statistics',
                        'id': ','.join(channel_ids[offset:offset+50])}, dict(self._headers))
                except (ValueError, OSError, TimeoutError):
                    channels = None
                    self.last_search_partial = True
                batch = channels.get('items') if isinstance(channels, dict) else None
                if not isinstance(batch, list):
                    self.last_search_partial = True
                else:
                    items.extend(batch)
            for item in items:
                if not isinstance(item, dict) or item.get('id') not in channel_ids:
                    continue
                channel_snippet = item.get('snippet')
                if isinstance(channel_snippet, dict) and isinstance(channel_snippet.get('description'), str):
                    channel_descriptions[item['id']] = channel_snippet['description'][:2000]
                stats = item.get('statistics')
                if not isinstance(stats, dict) or stats.get('hiddenSubscriberCount') is True:
                    continue
                value = stats.get('subscriberCount')
                if isinstance(value, str) and re.fullmatch(r'\d{1,20}', value) and int(value) > 0:
                    counts[item['id']] = int(value)
        result = []
        for video_id in ids:
            if video_id not in entries:
                continue
            row, channel_id = entries[video_id]
            if explicit_promotion(title=row.title, description=row.description, channel=row.channel,
                                  channel_description=channel_descriptions.get(channel_id, '')):
                continue
            subscribers = counts.get(channel_id)
            # Unknown counts stay visible as unknown; only a confirmed count
            # over the threshold is excluded. Exactly ten million is allowed.
            if subscribers is not None and subscribers > MAX_SUBSCRIBERS:
                continue
            result.append({'video_id': row.video_id, 'title': row.title, 'channel': row.channel,
                           'published_at': row.published_at, 'duration': row.duration, 'views': row.views,
                           'subscribers': subscribers,
                           'views_per_subscriber': round(row.views / subscribers, 2) if row.views is not None and subscribers else None})
        result.sort(key=lambda row: (row['views_per_subscriber'] is None,
                                     -(row['views'] / row['subscribers'] if row['views_per_subscriber'] is not None else 0),
                                     row['views'] is None, -(row['views'] or 0)))
        selected = result[:limit]
        self.last_review_candidates = [{'video_id': row['video_id'], 'title': row['title'],
            'description': entries[row['video_id']][0].description, 'channel': row['channel'],
            'channel_description': channel_descriptions.get(entries[row['video_id']][1], '')}
            for row in selected]
        return selected

    def reference_by_id(self, video_id, *, now=None):
        if not isinstance(video_id, str) or not _ID.fullmatch(video_id):
            raise ValueError('선택한 영상 주소를 확인하세요.')
        data = self._transport(_BASE + 'videos', {'part': 'snippet,contentDetails,statistics', 'id': video_id}, dict(self._headers))
        if not isinstance(data, dict) or not isinstance(data.get('items'), list):
            raise ValueError('선택한 영상 정보를 확인하세요.')
        rows = [item for item in data['items'] if isinstance(item, dict) and item.get('id') == video_id]
        if len(rows) != 1:
            raise ValueError('선택한 영상을 더 이상 확인할 수 없습니다.')
        return reference_from_video(rows[0], now=now)

    def search(self, topic, *, limit=10, days=30, now=None):
        if not isinstance(topic, str) or not topic.strip() or len(topic) > 120:
            raise ValueError('검색 주제를 확인하세요.')
        if type(limit) is not int or not 1 <= limit <= 25 or type(days) is not int or not 1 <= days <= 365:
            raise ValueError('검색 범위를 확인하세요.')
        now = now or datetime.now(timezone.utc)
        if now.tzinfo is None:
            raise ValueError('시간대를 확인하세요.')
        headers = dict(self._headers)
        params = {'part': 'snippet', 'type': 'video', 'videoDuration': 'short',
                  'q': topic.strip(), 'maxResults': limit, 'order': 'viewCount',
                  'publishedAfter': (now - timedelta(days=days)).astimezone(timezone.utc).isoformat().replace('+00:00', 'Z')}
        data = self._transport(_BASE + 'search', params, headers)
        if not isinstance(data, dict) or not isinstance(data.get('items'), list):
            raise ValueError('유튜브 검색 결과를 확인하세요.')
        ids = []
        for item in data['items']:
            if isinstance(item, dict) and isinstance(item.get('id'), dict):
                value = item['id'].get('videoId')
                if isinstance(value, str) and _ID.fullmatch(value) and value not in ids:
                    ids.append(value)
                    if len(ids) == limit:
                        break
        if not ids:
            return []
        details = self._transport(_BASE + 'videos', {'part': 'snippet,contentDetails,statistics', 'id': ','.join(ids)}, headers)
        if not isinstance(details, dict) or not isinstance(details.get('items'), list):
            raise ValueError('유튜브 영상 정보를 확인하세요.')
        found = {}
        for item in details['items']:
            try:
                candidate = reference_from_video(item, now=now)
                if candidate.video_id in ids:
                    found[candidate.video_id] = candidate
            except (TypeError, ValueError):
                continue
        return [found[video_id] for video_id in ids if video_id in found]
