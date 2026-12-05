"""Fetch only a public YouTube thumbnail; never fetch caller-supplied URLs."""
import re
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener

from newsflow.intelligence.provider import NoRedirect

MAX_THUMBNAIL_BYTES = 1_000_000


def fetch_thumbnail(video_id):
    if not isinstance(video_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{11}', video_id):
        raise ValueError('영상 식별자를 확인하세요.')
    request = Request(f'https://i.ytimg.com/vi/{video_id}/mqdefault.jpg',
                      headers={'Accept': 'image/jpeg', 'User-Agent': 'NewsFlowAI/1.0'})
    try:
        with build_opener(NoRedirect()).open(request, timeout=8) as response:
            if response.headers.get_content_type() != 'image/jpeg':
                raise ValueError
            data = response.read(MAX_THUMBNAIL_BYTES + 1)
            if not 4 <= len(data) <= MAX_THUMBNAIL_BYTES or not data.startswith(b'\xff\xd8\xff'):
                raise ValueError
            return data
    except (HTTPError, URLError, OSError, ValueError):
        raise ValueError('썸네일을 불러오지 못했습니다.') from None
