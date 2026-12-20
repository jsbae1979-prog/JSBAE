"""Timing evidence from decoded pictures and mixed sound, never a verdict or a cut count."""

import math
from statistics import median

_FPS = 12
_WINDOWS_PER_SECOND = 20


def _peak_time(changes, first_frame, end_frame):
    # changes[i] compares frames i and i+1. Exclude the incoming boundary.
    peak = max(range(first_frame, min(end_frame - 1, len(changes))), key=changes.__getitem__, default=None)
    return round((peak + 1) / _FPS, 3) if peak is not None and changes[peak] >= .0015 else None


def _strong_changes(changes):
    """Report isolated large changes. A flash or a pan can also produce one."""
    threshold = max(.12, median(changes) * 3) if changes else .12
    candidates = [i for i, value in enumerate(changes) if value >= threshold]
    peaks = []
    for i in sorted(candidates, key=changes.__getitem__, reverse=True):
        if all(abs(i - prev) >= 3 for prev in peaks):
            peaks.append(i)
            if len(peaks) == 24:
                break
    return [round((i + 1) / _FPS, 3) for i in sorted(peaks)]


def _effect_windows(scene, power):
    # At least 6 dB over the preceding 50 ms, above a -42 dBFS floor.
    rises = [i / _WINDOWS_PER_SECOND for i in range(1, len(power))
             if power[i] >= 4 * power[i - 1] and power[i] >= (32768**2) * 10**-4.2]
    origins = {}
    for shot in scene["shot_timeline"]:
        origins.setdefault(shot["scene_id"], shot["start"])
    for part in scene.get("timed_sections", []):
        cue = part.get("directed_effect")
        if not cue or part["id"] not in origins:
            continue
        target = origins[part["id"]] + cue["start_seconds"]
        nearest = min(rises, key=lambda t: abs(t-target), default=None)
        if nearest is not None and abs(nearest - target) > .5:
            nearest = None
        offset = round(1000 * (nearest - target)) if nearest is not None else None
        yield [part["id"], round(target, 3), nearest, offset]


def rhythm_evidence(scene, changes, power):
    """Summarize existing 12 fps preview deltas and 50 ms PCM energy measurements."""
    rows = []
    for shot in scene["shot_timeline"]:
        a, b = shot["start"], shot["end"]
        start, stop = math.ceil(a * _FPS), math.ceil(b * _FPS)
        motion = changes[start:stop - 1]
        mean = round(sum(motion) / len(motion), 5) if motion else None
        peak = _peak_time(changes, start, stop)
        mix = power[math.ceil(a * _WINDOWS_PER_SECOND):math.ceil(b * _WINDOWS_PER_SECOND)]
        loudest = max(mix, default=0)
        dbfs = round(10 * math.log10(loudest / (32768**2)), 1) if loudest else None
        rows.append([shot["id"], mean, peak, dbfs])
    return {
        "basis": "12 fps RGB differences and 50 ms mixed audio. No semantic action, cut count or effect verified.",
        "early_change_seconds": _peak_time(changes, 0, 2 * _FPS),
        "strong_changes_seconds": _strong_changes(changes),
        "shot_fields": ["id", "mean_rgb_delta", "peak_change_seconds", "peak_mix_rms_dbfs"],
        "shot_windows": rows,
        "effect_fields": ["scene_id", "target_seconds", "nearest_mix_rise_seconds", "offset_ms"],
        "planned_effects": list(_effect_windows(scene, power)),
    }
