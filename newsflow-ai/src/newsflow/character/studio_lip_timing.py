"""Coarse lower-face movement vs. VAD timing, advisory only. No phoneme verification."""
import math
from pathlib import Path
import subprocess
from statistics import mean
from tempfile import TemporaryDirectory

from PIL import Image, ImageChops, ImageStat
from newsflow.video.tts import local_process_env
from .studio_caption_layout import _boxes


FPS = 8


def _correlation(values, activity):
    midpoint, duty = mean(values), mean(activity)
    a = [x-midpoint for x in values]
    b = [x-duty for x in activity]
    scale = math.sqrt(sum(x*x for x in a) * sum(x*x for x in b))
    return sum(x*y for x,y in zip(a,b)) / scale if scale > 0 else 0


def _lag_estimate(motion, activity):
    # Use the same inner observations at every candidate lag, so edge effects
    # alone cannot make an offset appear better than zero.
    center = motion[4:-4]
    if len(center) < 16 or max(center, default=0) < .027 or sum(x > .012 for x in center) < 4:
        return {'status':'unverified','reason':'little_visible_mouth_motion'}
    scores = {}
    for lag in range(-4,5):
        mask = activity[4-lag:len(activity)-4-lag]
        if sum(mask) < 5 or len(mask)-sum(mask) < 5 or sum(x!=y for x,y in zip(mask,mask[1:])) < 3:
            return {'status':'unverified','reason':'insufficient_voice_onsets_and_pauses'}
        scores[lag] = _correlation(center,mask)
    best = max(scores, key=lambda lag:(scores[lag],-abs(lag)))
    evidence = {'observations':len(center), 'zero_lag_correlation':round(scores[0],3),
                'best_correlation':round(scores[best],3), 'observed_lag_seconds':best/FPS}
    if scores[best] < .50:
        return {'status':'unverified','reason':'weak_activity_relationship',**evidence}
    if abs(best) >= 3 and scores[best]-scores[0] > .30:
        return {'status':'possible_timing_discrepancy',**evidence}
    return {'status':'observed',**evidence}


def _measure(images, detections, start, intervals):
    previous = None
    motion, active = [], []
    for i, image in enumerate(images):
        found = detections.get(f'face-{i+1}', [])
        if len(found) != 1:
            return {'status':'unverified','reason':'ambiguous_face_count'}
        x,y,w,h = found[0]
        if min(w,h) < 36 or x < 1 or y < 1 or x+w >= image.width or y+h >= image.height:
            return {'status':'unverified','reason':'small_or_partial_face'}
        face = image.crop((x,y,x+w,y+h)).convert('L').resize((64,64), Image.Resampling.BILINEAR)
        mouth = face.crop((16,38,48,56))
        upper = face.crop((8,11,56,35))
        if ImageStat.Stat(mouth).stddev[0] < 7:
            return {'status':'unverified','reason':'mouth_region_has_insufficient_detail'}
        if previous:
            ox,oy,ow,oh,lower_before,upper_before = previous
            if abs(w/ow-1)>.12 or abs(h/oh-1)>.12 or abs((x+w/2)-(ox+ow/2))>.14*w or abs((y+h/2)-(oy+oh/2))>.14*h:
                return {'status':'unverified','reason':'unstable_face_track'}
            lower_change = ImageStat.Stat(ImageChops.difference(mouth,lower_before)).mean[0]/255
            upper_change = ImageStat.Stat(ImageChops.difference(upper,upper_before)).mean[0]/255
            if upper_change > .12:
                return {'status':'unverified','reason':'head_or_camera_motion'}
            motion.append(max(0,lower_change-1.25*upper_change))
            when = start+(i-.5)/FPS
            active.append(int(any(a <= when < b for a,b in intervals)))
        previous = x,y,w,h,mouth,upper
    return _lag_estimate(motion,active)


def screen_lip_timing(clip, speech_report, visual_review, *, ffmpeg):
    report = {'basis':'single_face_lower_region_and_voice_activity', 'phoneme_sync_verified':False,
              'status':'unverified','reason':'insufficient_observations'}
    if (not speech_report or speech_report.get('status') != 'pass' or not visual_review
            or visual_review.get('speaking_mouth_visibility') != 'single_unobstructed'):
        return report
    cues = speech_report.get('cues') or []
    evidence = speech_report.get('evidence') or {}
    intervals = evidence.get('speech_activity') or []
    segments = evidence.get('segments') or []
    if (not ffmpeg or len({cue['speaker'] for cue in cues}) != 1 or not intervals
            or len(segments) != len(cues)
            or any(row.get('confidence',0) is None or row.get('confidence',0)<.65
                   for row in segments)):
        return report
    # Check up to six seconds around the first confirmed turn, without attributing
    # another speaker's silence or a reaction in a distant cut to this speaker.
    start = max(0,cues[0]['start']-.65)
    stop = min(start+6.0,cues[-1]['end']+.65)
    if stop-start < 3:
        return report
    try:
        with TemporaryDirectory(prefix='newsflow-character-lips-') as temp:
            folder = Path(temp)
            subprocess.run([str(ffmpeg),'-nostdin','-v','error','-protocol_whitelist','file','-ss',f'{start:.3f}',
                '-i',str(Path(clip).resolve()),'-t',f'{stop-start:.3f}','-map','0:v:0','-an',
                '-vf',f'fps={FPS},scale=360:-2','-frames:v','48',str(folder/'face-%d.png')],
                capture_output=True,check=True,timeout=40,env=local_process_env(),
                creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            count = len(list(folder.glob('face-*.png')))
            detections = _boxes(folder,count)
            images = []
            for i in range(1,count+1):
                with Image.open(folder/f'face-{i}.png') as image:
                    images.append(image.convert('L'))
            result = _measure(images,detections,start,intervals)
            return {'basis':report['basis'], 'phoneme_sync_verified':False, 'sample_fps':FPS,
                    'start_seconds':round(start,3), **result}
    except (OSError,ValueError,TypeError,subprocess.SubprocessError):
        return {**report,'reason':'local_detector_or_media_unavailable'}
