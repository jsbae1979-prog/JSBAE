"""Advisory comparison of voiced pitch in accepted Korean speaking turns."""
from array import array
import math
from pathlib import Path
from statistics import median
import subprocess
import sys

from newsflow.video.tts import local_process_env


RATE = 4000


def _fundamental(frame):
    # Subtract DC, reject quiet or clipped frames, then test for periodicity.
    mean = sum(frame) / len(frame)
    values = [x - mean for x in frame]
    if sum(x*x for x in values) < len(values)*180**2 or sum(abs(x) >= 32760 for x in frame) > 3:
        return None
    scores = {}
    for lag in range(8, 59):
        left, right = values[:-lag], values[lag:]
        power = math.sqrt(sum(x*x for x in left) * sum(x*x for x in right))
        scores[lag] = sum(x*y for x,y in zip(left,right))/power if power else 0
    cutoff = max(.83, max(scores.values())-.045)
    for lag in range(9, 58):
        if scores[lag] >= cutoff and scores[lag-1] <= scores[lag] >= scores[lag+1]:
            return RATE / lag
    return None


def _screen(samples, ranges, baseline):
    # Limit work per character and discard expanded VAD edges where two sounds can overlap.
    windows = [pos for start,end in ranges
               for pos in range(round((start+.035)*RATE), min(len(samples), round((end-.035)*RATE))-200, 240)]
    if len(windows) > 64:
        windows = [windows[round(i*(len(windows)-1)/63)] for i in range(64)]
    estimates = [pitch for pos in windows if (pitch := _fundamental(samples[pos:pos+200]))]
    result = {'status':'insufficient', 'voiced_windows':len(estimates), 'sampled_windows':len(windows)}
    if len(estimates) < 5 or len(estimates) < len(windows)*.22:
        return result
    current = median(estimates)
    result.update(median_f0_hz=round(current,1), status='baseline')
    if baseline:
        reference = median(baseline)
        delta = 12 * math.log2(current/reference)
        # A deliberately coarse screening threshold. Emotion and mixed music can also shift F0.
        result.update(status='pitch_shift' if abs(delta) >= 5 else 'within_range',
                      reference_f0_hz=round(reference,1), difference_semitones=round(delta,1),
                      reference_scenes=len(baseline))
    return result


def screen_voice_continuity(clip, speech_report, prior_reports, *, scene_id, ffmpeg):
    report = {'scene_id':scene_id, 'status':'insufficient', 'speakers':{},
              'basis':'mixed_audio_pitch_at_text_aligned_speaker_cues'}
    if not speech_report or speech_report.get('status') != 'pass':
        return report
    cues = speech_report.get('cues', [])
    segments = speech_report.get('evidence', {}).get('segments', [])
    if not cues or len(cues) != len(segments):
        return report
    by_speaker = {}
    for cue, segment in zip(cues, segments, strict=True):
        start, end = cue['start'], cue['end']
        if (not segment.get('confidence') or segment['confidence'] < .65
                or segment.get('speech_activity') is False or cue['text'] != segment['text']
                or start != segment['start'] or end != segment['end'] or end-start < .35):
            continue
        if any(other is not cue and other['start'] < end and other['end'] > start for other in cues):
            continue
        by_speaker.setdefault(cue['speaker'], []).append((start,end))
    if not by_speaker or not ffmpeg:
        return report
    try:
        decoded = subprocess.run([str(ffmpeg), '-nostdin', '-v', 'error', '-protocol_whitelist', 'file',
            '-i', str(Path(clip).resolve()), '-map','0:a:0','-t','180','-ac','1','-ar',str(RATE),
            '-f','s16le','pipe:1'], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True,
            timeout=60, env=local_process_env(), creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        samples = array('h')
        samples.frombytes(decoded.stdout)
        if sys.byteorder == 'big':
            samples.byteswap()
    except (OSError, ValueError, subprocess.SubprocessError):
        return report
    for speaker, ranges in by_speaker.items():
        baselines = {}
        for prior in prior_reports:
            if not prior or prior.get('scene_id') in (None,scene_id):
                continue
            observation = prior.get('speakers', {}).get(speaker, {})
            if observation.get('status') in ('baseline','within_range') and observation.get('median_f0_hz',0) > 0:
                baselines[prior['scene_id']] = observation['median_f0_hz']
        report['speakers'][speaker] = _screen(samples, ranges, list(baselines.values()))
    statuses = [s['status'] for s in report['speakers'].values()]
    if 'pitch_shift' in statuses:
        report['status'] = 'pitch_shift'
    elif any(s != 'insufficient' for s in statuses):
        report['status'] = 'observed'
    return report
