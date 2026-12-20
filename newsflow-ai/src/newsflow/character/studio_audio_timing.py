"""Final mix observations. Energy cannot identify a sound or prove audiovisual synchrony."""
import math
import wave
from pathlib import Path
from tempfile import TemporaryDirectory

from newsflow.video.engine import FFmpegAdapter, RenderError


def _events(plan, timeline):
    if plan.get('single_video') and plan.get('source_scenes') and len(timeline) == 1:
        groups = [(plan['source_scenes'], timeline[0])]
    else:
        scenes = {s['id']: s for s in plan['scenes']}
        groups = [([scenes[row['id']]], row) for row in timeline]
    for group, row in groups:
        origin, seconds = float(row['start']), float(row['seconds'])
        trim = float(row.get('trim_start', 0))
        duration = float(row.get('info', {}).get('duration') or sum(s['seconds'] for s in group))
        if not (duration > trim >= 0 and seconds > 0 and origin >= 0):
            raise ValueError
        def stamp(t):
            return origin + seconds * min(1, max(0, (t-trim)/(duration-trim)))
        offset = 0
        for index, scene in enumerate(group):
            effect = scene.get('directed_effect') or {}
            target = stamp(offset + effect['start_seconds']) if 'start_seconds' in effect else None
            start = stamp(offset)
            offset += scene['seconds']
            end = stamp(offset) if index < len(group)-1 else origin + seconds
            if end > start:
                yield scene, start, end, target


def _db(power):
    return round(10 * math.log10(power / 32768**2), 2) if power > 0 else None


def _summarize(plan, timeline, power):
    if not power:
        raise ValueError
    events, warnings = [], []
    targets = matches = 0
    for scene, a, b, target in _events(plan, timeline):
        first, last = round(a*20), round(b*20)
        chunk = power[first:last]
        peak = max(chunk, default=0)
        warning = None
        accent = None
        if target is not None:
            targets += 1
            # Same 50 ms / 6 dB rise and -42 dBFS floor as raw clip rhythm checks.
            rises = (i/20 for i in range(max(1, first), min(last, len(power)))
                     if abs(i/20-target) <= .5 and power[i] >= 4*power[i-1]
                     and power[i] >= (32768**2) * 10**-4.2)
            accent = min(rises, key=lambda t: abs(t-target), default=None)
            if accent is None:
                warning = f'{target:.2f}초 효과음 예정 시각 전후 0.5초에 뚜렷한 음량 상승 없음'
            else:
                matches += 1
        if not chunk or last > len(power)+2:
            warning = '해당 구간의 음향 데이터 부족'
        elif peak < 65**2 and (scene.get('audio_cue') or target is not None):
            warning = '음향 연출 예정 구간이 거의 무음'
        if warning:
            warnings.append(f"{scene['id']} · {warning}")
        events.append(dict(id=scene['id'], start=round(a, 3), end=round(b, 3),
                           cue=scene.get('audio_cue') or scene.get('sound') or '',
                           music=scene.get('music') if plan.get('music_enabled', True) else None,
                           rms_dbfs=_db(sum(chunk)/len(chunk)) if chunk else None,
                           peak_dbfs=_db(peak), peak_at=(first+chunk.index(peak))/20 if peak else None,
                           effect_target=round(target, 3) if target is not None else None,
                           accent_at=accent, offset_ms=round((accent-target)*1000) if accent is not None else None,
                           warning=warning))
    if not events:
        raise ValueError
    summary = f'최종 혼합음 {len(events)}구간 측정'
    if targets:
        summary += f' · 효과음 예정 시각 근처 음량 상승 {matches}/{targets}건'
    return dict(status='measured', summary=summary + ' · 음악·효과음 종류와 동작 일치는 청취 필요',
                source='mix', events=events, warnings=warnings, window_ms=50, peak_basis='window_rms',
                type_of_sound_verified=False, sync_verified=False)


def measure_mix(movie, plan, timeline, *, ffmpeg=None, power=None):
    """Advisory only. Reuse an in-progress decode when available."""
    try:
        if power is None:
            from .studio_film_edit import _audio_levels
            duration = max(row['start'] + row['seconds'] for row in timeline)
            binary = str(FFmpegAdapter.executable('ffmpeg', ffmpeg))
            power = []
            with TemporaryDirectory() as work:
                _audio_levels(binary, Path(movie), Path(work), dict(has_audio=True, duration=duration),
                              windows=power)
        return _summarize(plan, timeline, power)
    except (OSError, ValueError, TypeError, AttributeError, KeyError, OverflowError, EOFError, wave.Error, RenderError):
        return dict(status='unavailable', summary='최종 혼합음 구간 측정 불가 · 직접 들어 주세요.',
                    source='mix', events=[], warnings=[], type_of_sound_verified=False, sync_verified=False)
