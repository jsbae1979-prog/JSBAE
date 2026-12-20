import pytest

from newsflow.trend.promotion_filter import explicit_promotion
from newsflow.trend.youtube_metadata import YouTubeMetadata


@pytest.mark.parametrize(('channel', 'title'), [
    ('NH농협카드', '[𝐍𝐇 𝐩𝐚𝐲x박지훈] 찍을 때마다 돈이 되는 페이, NH pay ACTION! (30s)'),
    ('삼성전자 Samsung Electronics', '[갤럭시 Z 폴드8] 이유는 수없이 그래서 갤럭시 | 삼성전자'),
    ('현대자동차그룹(HYUNDAI)', '기프트카 PLAY ON, 아이들은 스포츠에서 배웁니다 | 현대자동차그룹'),
    ('신한금융그룹', '이뤄질 거야, 네 모든 꿈 (Full) | 신한금융그룹'),
    ('banco BV', 'Investindo no amor - EP 1 | banco BV'),
    ('미래은행', '새 서비스, 지금 가입하세요'),
])
def test_company_campaign_without_paid_ai(channel, title):
    assert explicit_promotion(channel=channel, title=title) == 'company_campaign'


@pytest.mark.parametrize(('channel', 'title'), [
    ('테크노트', '[갤럭시 Z 폴드8] 기능 비교 | 삼성전자'),
    ('독립 취재실', '은행 캠페인에 왜 연예인이 나올까? | 미래은행'),
    ('미래은행', '[보안] 보이스피싱 피해 예방 | 미래은행'),
    ('NH농협카드', '카드 분실 신고 방법'),
    ('소소한 일상', '휴대폰으로 찍은 하루 (30s)'),
    ('테크리뷰', '갤럭시 직접 구매 사용 후기, 광고 아님'),
])
def test_editorial_independent_and_ambiguous_videos_stay_eligible(channel, title):
    assert explicit_promotion(channel=channel, title=title) is None


def test_discovery_filters_before_ranking_and_ai_shortlist():
    rows = [
        ('aaaaaaaaaaa', '삼성전자 Samsung Electronics', '[갤럭시] 새 카메라 | 삼성전자', '10000'),
        ('bbbbbbbbbbb', '테크노트', '[갤럭시] 새 카메라 | 삼성전자', '5000'),
        ('ccccccccccc', '일상', '우리집 고양이', '1000'),
    ]

    def transport(url, params, headers):
        if url.endswith('/search'):
            return {'items': [{'id': {'videoId': vid}} for vid, *_ in rows]}
        if url.endswith('/channels'):
            return {'items': [{'id': vid, 'statistics': {'subscriberCount': '100'}} for vid, *_ in rows]}
        assert url.endswith('/videos')
        return {'items': [
            {'id': vid, 'snippet': {'channelId': vid, 'channelTitle': channel, 'title': title},
             'contentDetails': {'duration': 'PT30S'}, 'statistics': {'viewCount': views}}
            for vid, channel, title, views in rows
        ]}

    search = YouTubeMetadata(transport, api_key='fixture')
    expected = ['bbbbbbbbbbb', 'ccccccccccc']
    assert [r['video_id'] for r in search.popular_candidates(limit=2)] == expected
    assert [r['video_id'] for r in search.last_review_candidates] == expected
