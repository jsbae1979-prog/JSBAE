"""Choose a previous, verified scene for identity reference; never infer image content."""
import re

_NAME_TOKEN = r'(?<![가-힣A-Za-z0-9])([가-힣]{1,5}|[A-Z][a-z]{0,20})'
_NAME = re.compile(_NAME_TOKEN + r'(?=\s*[（(])')
_PROFILE = re.compile(_NAME_TOKEN + r'\s*[（(]([^()（）]{1,120})[)）]')


def _mentions(name, visual):
    """Match whole names, accepting common Korean postpositions without substring collisions."""
    return bool(re.search(r'(?<![가-힣A-Za-z0-9])' + re.escape(name)
        + r'(?=(?:이가|이랑|하고|에게|에서|부터|까지|처럼|와|과|가|은|는|을|를|이|의|도|만|로|랑|한테)?(?:[^가-힣A-Za-z0-9]|$))', visual))


def cast_profiles(visuals, position):
    """Bind first explicit name/description to the people in this scene only."""
    if (not isinstance(visuals,list) or type(position) is not int or not 0 <= position < len(visuals)
            or any(not isinstance(v,str) for v in visuals)):
        raise ValueError('등장인물 설명을 확인하세요.')
    profiles={}
    for visual in visuals:
        for match in _PROFILE.finditer(visual):
            name, description = match.group(1), ' '.join(match.group(2).split())
            if description and name not in profiles:
                profiles[name]=description
    return {name:description for name,description in profiles.items() if _mentions(name,visuals[position])}


def choose_anchors(plan, journal, position):
    try:
        story = plan['story']['scenes']
        rows = journal['scenes']
        if (type(position) is not int or not 0 < position < len(story)
                or len(rows) != len(story)):
            raise ValueError
        visuals = [row['visual'] for row in story]
        if any(not isinstance(value, str) for value in visuals):
            raise ValueError
        planned = plan.get('scenes', [])
        explicit = len(planned) == len(story) and all('visible_cast' in s for s in planned)
        if explicit:
            cast_by_scene = [set(s['visible_cast']) for s in planned]
            if not cast_by_scene[position]:
                return []
        else:
            names = {m.group(1) for visual in visuals for m in _NAME.finditer(visual)}
            cast_by_scene = [{name for name in names if _mentions(name, visual)} for visual in visuals]
        wanted = cast_by_scene[position]
        available = [index for index in range(position) if isinstance(rows[index], dict)
                     and rows[index].get('state') == 'success' and rows[index].get('asset')]
        if not available:
            raise ValueError
        selected, remaining = [], set(wanted)
        # Cover named subjects with at most two scenes, preferring each
        # subject's earliest appearance when coverage is equal.
        while remaining and len(selected) < 2:
            scored = [(len(remaining & cast_by_scene[index]), -index, index)
                      for index in available if index not in selected]
            if not scored: break
            best = max(scored)
            if not best[0]: break
            selected.append(best[2])
            remaining -= cast_by_scene[best[2]]
        # A newly introduced named character must not inherit a different
        # person's face just because an earlier frame exists.
        if wanted:
            return selected
        # When known cast members are absent, do not inject a face into a scenery/prop shot.
        return [] if explicit or names else [available[0]]
    except (KeyError, TypeError, IndexError, ValueError):
        raise ValueError('이전 장면의 참조 이미지를 확인하세요.') from None


def choose_anchor(plan, journal, position):
    anchors = choose_anchors(plan, journal, position)
    return anchors[0] if anchors else None
