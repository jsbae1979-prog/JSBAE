"""Report measurable final-media checks without claiming visual or factual review."""
import math


def summarize(metadata):
    if not isinstance(metadata, dict):
        return {'status': 'unavailable', 'issues': ['검수 정보가 없습니다.']}
    issues = []
    if metadata.get('playable') is not True:
        issues.append('영상 파일 검증 결과를 확인할 수 없습니다.')
    duration, target = metadata.get('duration'), (metadata.get('expected_duration') if metadata.get('timing_mode') == 'news_narration' else metadata.get('target_duration'))
    if (type(duration) in (int, float) and type(target) in (int, float)
            and math.isfinite(duration) and math.isfinite(target) and target > 0
            and abs(duration - target) > max(2.0, target * .1)):
        issues.append('완성 영상 길이가 기획 길이와 다릅니다.')
    if metadata.get('audio') not in ('voice', 'native_scene_audio'):
        issues.append('내레이션 확인이 필요합니다.')
    checks = metadata.get('scene_sound_checks', [])
    if isinstance(checks, list):
        quiet = [row['position'] + 1 for row in checks if isinstance(row, dict)
                 and type(row.get('position')) is int and row.get('status') == 'quiet']
        unavailable = [row['position'] + 1 for row in checks if isinstance(row, dict)
                       and type(row.get('position')) is int and row.get('status') == 'unavailable']
        dialogue = [row['position'] + 1 for row in checks if isinstance(row, dict)
                    and type(row.get('position')) is int and row.get('dialogue_caption') is True]
        if quiet:
            issues.append('소리가 매우 작은 장면: ' + ', '.join(map(str, quiet)) + '번.')
        if unavailable:
            issues.append('소리 검사 미완료 장면: ' + ', '.join(map(str, unavailable)) + '번.')
        if dialogue:
            issues.append('대사와 자막 일치 여부 미확인: ' + ', '.join(map(str, dialogue)) + '번.')
    visual = metadata.get("news_visual_review")
    if isinstance(visual, dict):
        issues.extend(visual.get("unresolved", []))
    shortform = metadata.get('shortform') or {}
    timings = metadata.get('scene_timings')
    for i,row in enumerate(timings or [],1):
        review = row.get("name_review") if isinstance(row, dict) else None
        if review and review.get("status") in ("unavailable","review"):
            names = ", ".join(review.get("unconfirmed") or review["names"])
            issues.append(f"{i}번 고유명사 발음 확인 필요 · {names}")
    if isinstance(shortform, dict) and shortform.get('captions'):
        if not isinstance(timings, list) or not timings:
            issues.append('자막 타이밍 기록을 확인할 수 없습니다.')
        else:
            for row in timings:
                if not isinstance(row, dict):
                    issues.append('장면별 자막 타이밍을 확인할 수 없습니다.')
                    break
                cues, seconds = row.get('sentence_cues'), row.get('seconds')
                if not row.get('narration') and not cues:
                    # A deliberate unspoken beat may still carry scene audio and an on-screen caption.
                    continue
                if not isinstance(cues, list) or not cues:
                    issues.append('일부 장면의 자막 타이밍을 확인할 수 없습니다.')
                    break
                try:
                    if any(type(cue.get('start_ms')) is not int or type(cue.get('end_ms')) is not int
                           or not 0 <= cue['start_ms'] < cue['end_ms'] <= seconds * 1000 + 50
                           for cue in cues):
                        issues.append('일부 자막이 장면 시간 범위를 벗어납니다.')
                        break
                except (AttributeError, TypeError):
                    issues.append('장면별 자막 타이밍을 확인할 수 없습니다.')
                    break
    return {'status': 'check' if issues else 'passed', 'issues': issues,
            'scope': 'file_timing_news_title_and_clock_samples' if visual else 'file_duration_audio_signal_caption_timing_only'}
