"""Compare a generated scene's observed speech with its intended caption.

This module does not transcribe, perform I/O, or claim exact word timing. Its
caller must supply the actual scene transcript, not a prompt or script.
"""
from difflib import SequenceMatcher
import unicodedata


def _normalize(value):
    if not isinstance(value, str) or len(value) > 20000:
        raise ValueError('대사 또는 자막 정보를 확인하세요.')
    value = unicodedata.normalize('NFKC', value).casefold()
    return ''.join(char for char in value if char.isalnum())


def compare_caption(expected, observed):
    """Return a conservative editorial signal; not a claim of perfect recognition."""
    planned, heard = _normalize(expected), _normalize(observed)
    if not planned:
        return {'status': 'not_requested', 'similarity': None}
    if not heard:
        return {'status': 'unverified', 'similarity': None}
    if len(planned) < 3 or len(heard) < 3:
        return {'status': 'unverified', 'similarity': None}
    # A selected excerpt may be surrounded by other words in the same scene.
    if planned in heard:
        return {'status': 'likely_match', 'similarity': 1.0}
    similarity = SequenceMatcher(None, planned, heard, autojunk=False).ratio()
    if similarity >= .86:
        status = 'likely_match'
    elif similarity < .55:
        status = 'likely_mismatch'
    else:
        status = 'unverified'
    return {'status': status, 'similarity': round(similarity, 3)}


def review_scenes(scenes, transcripts):
    """Bind each result to its scene position; never infer missing transcripts."""
    if not isinstance(scenes, list) or not isinstance(transcripts, dict) or len(scenes) > 8:
        raise ValueError('장면 음성 기록을 확인하세요.')
    if any(type(index) is not int or not 0 <= index < len(scenes) for index in transcripts):
        raise ValueError('장면 음성 순서를 확인하세요.')
    rows = []
    for index, scene in enumerate(scenes):
        if not isinstance(scene, dict) or not isinstance(scene.get('caption'), str):
            raise ValueError('장면 자막을 확인하세요.')
        observed = transcripts.get(index)
        if observed is None:
            result = {'status': 'not_requested' if not _normalize(scene['caption']) else 'unverified',
                      'similarity': None}
        else:
            result = compare_caption(scene['caption'], observed)
        rows.append({'position': index, **result})
    return rows
