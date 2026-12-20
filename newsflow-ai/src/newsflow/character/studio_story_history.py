"""Bounded narrative references from completed works in the current Studio library."""
from __future__ import annotations

import json
import re
import unicodedata
from heapq import nlargest
from pathlib import Path

from .registry import safe_path
from .studio_delete import RECEIPT
from .studio_genres import GENRE_DIRECTION

MAX_WORKS = 3
MAX_CONTEXT_BYTES = 5000
_PRIVATE = re.compile(
    r'https?://|file:/{1,3}|[A-Za-z]:[\\/]|\\\\|(?:^|\s)/(?:home|Users|tmp|var)/|'
    r'\b[\w.+-]+@[\w.-]+\.\w+|\b(?:sk-|hf_|gh[pousr]_)\S+|'
    r'\b(?:bearer\s+|(?:[\w-]*(?:key|token|password|secret)|authorization|cookie)\s*[:=])|'
    r'\b(?:\+82[-. ]?|0)1[016789][-. ]?\d{3,4}[-. ]?\d{4}\b|\b\d{6}-[1-8]\d{6}\b|'
    r'\b[A-Za-z0-9_+/=-]{32,}\b', re.IGNORECASE,
)
_STOP = {'the', 'and', 'into', 'from', 'with', 'their', 'then', 'this', 'that', 'they', 'after', 'before',
         'scene', 'character', '그는', '그녀는', '그리고', '장면에서', '캐릭터가', '주인공이'}
_LABELS = {'summary': '전체 줄거리', 'events': '사건 전개', 'actions': '행동 순서', 'conflict': '갈등',
           'emotions': '감정 변화', 'climax': '절정', 'twist': '반전', 'ending': '해결·결말'}


def _text(value, limit):
    if not isinstance(value, str):
        return ''
    value = unicodedata.normalize('NFKC', value)
    # Exclude the whole affected field before truncation. Never include dialogue,
    # receipt data, paths, profile details or production/diagnostic envelopes.
    if _PRIVATE.search(value) or any(unicodedata.category(c) == 'Cs' for c in value):
        return ''
    cleaned = ''.join(' ' if unicodedata.category(c).startswith('C') else c for c in value)
    return ' '.join(cleaned.split())[:limit]


def _rows(value):
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _sequence(values, limit, *, count=4):
    values = [clean for value in values if (clean := _text(value, limit))]
    if len(values) <= count:
        return values
    return [values[round(i * (len(values) - 1) / (count - 1))] for i in range(count)]


def _stage_event(beats, stage_pattern):
    return next((row.get('event') for row in beats
                 if re.search(stage_pattern, _text(row.get('stage'), 80), re.IGNORECASE)), '')


def _sketch(plan, brief):
    story = plan.get('story')
    story = story if isinstance(story, dict) else {}
    beats, clips = _rows(story.get('scenes')), _rows(plan.get('source_scenes') or plan.get('scenes'))
    actions = _sequence((row.get('essential_action') or row.get('action') for row in clips), 74)
    emotions = _sequence((row.get('emotion') for row in beats), 44)
    if not emotions:
        emotions = _sequence((line.get('emotion') for clip in clips
                              for line in _rows(clip.get('dialogue'))), 44)
    closing = clips[-1] if clips else {}
    resolve = closing.get('required_end_relation') or closing.get('end')
    genre = plan.get('genre') or brief.get('genre')
    result = {
        'title': _text(plan.get('title'), 60),
        'original': _text(brief.get('synopsis'), 150),
        'summary': _text(story.get('summary') or plan.get('story_summary'), 190),
        'genre': genre if isinstance(genre, str) and genre in GENRE_DIRECTION else '',
        'cast': _sequence((row.get('name') for row in _rows(plan.get('cast'))), 28, count=3),
        'places': list(dict.fromkeys(_sequence((row.get('place') for row in clips), 32, count=3))),
        'events': _sequence((row.get('event') for row in beats), 80) if beats else _sequence(plan.get('key_events', []),80),
        'actions': actions,
        'emotions': emotions,
        'conflict': _text(story.get('conflict') or _stage_event(beats, r'갈등|장애|난관|위기|conflict|obstacle'), 96),
        'climax': _text(story.get('climax'), 96),
        'twist': _text(story.get('twist') or _stage_event(beats, r'반전|twist'), 96),
        'ending': _text(story.get('ending') or resolve, 120),
    }
    return {key: value for key, value in result.items() if value}


def _terms(text, names=()):
    text = text.casefold()
    for name in names:
        text = text.replace(name.casefold(), ' ')
    result = set()
    for word in re.findall(r'[^\W_]+', text):
        if len(word) < 2 or word in _STOP:
            continue
        result.add(word)
        if re.fullmatch('[가-힣]+', word):
            result.update(word[i:i+2] for i in range(len(word) - 1))
    return result


def _similarity(left, right):
    if not left or not right:
        return 0.0
    return len(left & right) / (len(left) * len(right)) ** 0.5


def _intent(brief):
    synopsis = brief.get('synopsis', '').casefold()
    if re.search(r'리메이크|재제작|(?:작품|영상|이야기|에피소드)(?:을|를)?\s*다시\s*(?:만들|제작)|\bremak(?:e|ing)\b', synopsis):
        return 'remake'
    if re.search(r'후속(?:작|편|\s*이야기)|속편|시리즈|다음\s*(?:편|에피소드)|\b(?:sequel|series|continuation)\b', synopsis):
        return 'series'
    return 'original'


def _ranking_text(plan, brief, sketch):
    for key, value in sketch.items():
        if key not in {'genre', 'emotions'}:
            yield from value if isinstance(value, list) else [value]
    # Search the entire narrative locally, including the middle of longer works.
    # The fixed-size outbound sketch can omit some of these scenes.
    yield _text(brief.get('synopsis'), 3000)
    story = plan.get('story')
    if isinstance(story, dict):
        yield _text(story.get('summary'), 600)
        for beat in _rows(story.get('scenes')):
            yield _text(beat.get('event'), 220)
    for clip in _rows(plan.get('source_scenes') or plan.get('scenes')):
        yield _text(clip.get('essential_action') or clip.get('action'), 1000)


def select_story_history(folder, brief, *, sessions=None):
    """Rank all accessible completed projects locally; memory and outbound context stay bounded."""
    folder = Path(folder).absolute()
    root = folder.parent
    words = _terms(brief.get('synopsis', ''))
    selected = {row.get('character_id') for row in _rows(brief.get('cast')) if row.get('character_id')}
    intended_series = _intent(brief) != 'original'

    def candidates():
        for candidate in root.iterdir():
            if candidate == folder or not re.fullmatch('[a-f0-9]{32}', candidate.name):
                continue
            try:
                path = safe_path(candidate / 'project.json', root)
                marker = safe_path(candidate / RECEIPT, root)
                if marker.exists():
                    continue
                with path.open('rb') as handle:
                    record = json.load(handle)
                if (not isinstance(record, dict) or record.get('id') != candidate.name
                        or record.get('status') != 'complete' or marker.exists()):
                    continue
                plan, previous = record.get('plan'), record.get('brief')
                if not isinstance(plan, dict) or not isinstance(previous, dict):
                    continue
                sketch = _sketch(plan, previous)
                relevance, detail = max(((_similarity(words, _terms(v)), v) for v in
                                         _ranking_text(plan, previous, sketch)), default=(0.0, ''))
                same_cast = any(isinstance(row.get('library_id'), str) and row['library_id'] in selected
                                for row in _rows(plan.get('cast')))
                series = brief.get("series_name")
                shared = bool(series and series.casefold() == str(previous.get("series_name","")).casefold())
                selected_work = brief.get("reference_project") == record["id"]
                if relevance < 0.28 and not (same_cast and intended_series or shared or selected_work):
                    continue
                if detail and not any(detail in value if isinstance(value, list) else detail == value
                                      for value in sketch.values()):
                    sketch['related_detail'] = detail[:120]
                genre_match = 'genre' in sketch and sketch['genre'] == brief.get('genre')
                if shared or selected_work:
                    world = plan.get("world") or {}
                    sketch["series_continuity"] = "배역·세계관은 이어가고 사건과 결말은 새롭게. " + _text(world.get("setting"),72)
                    sketch["recurring_traits"] = [_text(str(c.get("name",""))+" "+str(c.get("personality","")),52)
                                                  for c in _rows(plan.get("cast"))][:3]
                if selected_work and brief.get("use_performance"):
                    from .studio_steps import audience, feedback
                    results = audience(sessions,record.get("output_sha256"))
                    values = dict(results[0]["values"]) if len(results)==1 else {}
                    for label,key in (("평균 시청(초)","watch_seconds"),("평균 시청률(%)","retention"),("이탈(초)","dropoff_seconds")):
                        if brief.get(key) is not None:
                            values[label] = brief[key]
                    if hint := feedback(values):
                        sketch["editing_hint"] = hint
                score = 5 * selected_work + 2 * shared + relevance + 0.12 * same_cast + 0.04 * genre_match
                yield score, candidate.name, sketch
            except (OSError, ValueError, RecursionError):
                continue

    result = []
    try:
        ranked = nlargest(MAX_WORKS, candidates(), key=lambda row: row[:2])
    except OSError:
        return result
    for _, _, sketch in ranked:
        proposed = [*result, sketch]
        if not result and len(json.dumps(proposed, ensure_ascii=False).encode('utf-8')) > MAX_CONTEXT_BYTES:
            # Preserve each dimension and both ends of long multilingual episodes.
            sketch = {key: [v[:40] for v in value] if isinstance(value, list) else value[:72]
                      for key, value in sketch.items()}
            proposed = [sketch]
        if len(json.dumps(proposed, ensure_ascii=False).encode('utf-8')) <= MAX_CONTEXT_BYTES:
            result = proposed
    return result


def _overlap(key, current, previous):
    left, right = current.get(key), previous.get(key)
    if not left or not right:
        return False
    # Suppress cast/place names in structural comparisons. They are positive
    # retrieval signals for a series but do not establish an original plot.
    def terms(value, sketch):
        return _terms(value, [*sketch.get('cast', []), *sketch.get('places', [])])
    if isinstance(left, list) and isinstance(right, list):
        if key == 'emotions' and (len(set(left)) < 2 or len(set(right)) < 2):
            return False
        # Compare in story order, including both endpoints when clip counts differ.
        size = min(len(left), len(right))
        if size == 1:
            return len(left) == len(right) and _similarity(terms(left[0], current), terms(right[0], previous)) >= .75
        pairs = [(left[round(i*(len(left)-1)/(size-1))], right[round(i*(len(right)-1)/(size-1))])
                 for i in range(size)]
        return sum(_similarity(terms(a, current), terms(b, previous)) for a, b in pairs) / size >= .65
    return isinstance(left, str) and isinstance(right, str) and _similarity(
        terms(left, current), terms(right, previous)) >= .72


def originality_review(plan, history, brief):
    """Return finite advisory evidence; repeated cast, setting and genre alone never count."""
    current = _sketch(plan, brief)
    intent = _intent(brief)
    overlaps, warnings = [], []
    for previous in history[:MAX_WORKS]:
        dimensions = [key for key in _LABELS if _overlap(key, current, previous)]
        if not dimensions:
            continue
        title = previous.get('title', '이전 작품')
        overlaps.append({'title': title, 'dimensions': dimensions})
        if intent == 'original':
            labels = ', '.join(_LABELS[key] for key in dimensions)
            warnings.append(f'「{title}」와 {labels} 표현이 유사합니다. 필수 사건을 유지하며 다른 선택이나 연출을 검토하세요.')
    return {'intent': intent, 'compared': min(len(history), MAX_WORKS),
            'overlaps': overlaps, 'warnings': warnings}
