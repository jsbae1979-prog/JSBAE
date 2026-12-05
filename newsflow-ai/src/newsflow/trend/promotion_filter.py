"""Conservative public-metadata screening for explicit promotional videos.

This is a local rule, not an AI classification or a guarantee. Missing or
ambiguous metadata must remain eligible. It makes no network requests.
"""
import re
import unicodedata

_TITLE_AD = re.compile(
    r'(?:^|[\s\[\(【])(?:공식\s*광고|광고\s*영상|브랜드\s*캠페인|브랜드\s*이미지\s*편|'
    r'official\s+(?:ad|advertisement)|brand\s+(?:campaign|film))(?=$|[\s\]\)】:：|·.!?_(])', re.I)
_DISCLOSURE = re.compile(
    r'(?:^|[\s\[\(【])(?:#광고|#협찬|#ad|#sponsored)(?=$|[\s\]\)】:：|·.!?])|'
    r'(?:본|이)\s*(?:영상|콘텐츠|컨텐츠)[^\n.]{0,70}'
    r'(?:유료\s*광고|유료\s*협찬|제작비를?\s*지원|광고비를?\s*지원)|'
    r'(?:유료\s*광고\s*(?:포함|제공)|paid\s+(?:promotion|partnership))', re.I)
_OFFICIAL = re.compile(r'(?:공식\s*(?:유튜브|youtube)\s*채널|official\s+(?:youtube\s+)?channel)', re.I)
_PROMOTE = re.compile(r'(?:신제품\s*(?:출시|공개)|지금\s*(?:구매|예약|가입)|'
                      r'공식\s*(?:출시|런칭|론칭)|지금\s*만나보세요|감사제|'
                      r'new\s+product\s+launch|shop\s+now|pre[- ]?order\s+now)', re.I)
_NEGATION = re.compile(r'(?:광고|협찬|sponsored)\s*(?:아님|아닙니다|아니에요|아니며|아니고|없음|없이|not\s+included)', re.I)


def explicit_promotion(*, title='', description='', channel_description=''):
    """Return a reason only when metadata clearly signals promotional intent."""
    if not all(isinstance(value, str) for value in (title, description, channel_description)):
        return None
    title, description, channel_description = (
        unicodedata.normalize('NFKC', value) for value in (title[:300], description[:2000], channel_description[:2000]))
    if _TITLE_AD.search(title):
        return 'explicit_ad_title'
    if not _NEGATION.search(title + '\n' + description) and _DISCLOSURE.search(title + '\n' + description):
        return 'explicit_paid_promotion'
    if _OFFICIAL.search(channel_description) and _PROMOTE.search(title):
        return 'official_channel_promotion'
    return None
