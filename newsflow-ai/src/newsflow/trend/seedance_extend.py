"""Higgsfield Video Extend for a reviewed, continuous trend shot."""
from dataclasses import replace
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
from threading import Event

from newsflow.character.higgsfield_client import HiggsfieldVideoClient, amount
from newsflow.character.kling import QuoteFormatError
from newsflow.video.ai.clips import FORMAT_WHITELIST, probe_clip
from newsflow.video.engine import FFmpegAdapter
from newsflow.video.tts import local_process_env
from .continuity_frame import _digest
from .scene_inspection import InspectionRequired

MODEL = 'bytedance/seedance-2.5/video-extend'
# Official 720p self-serve price checked 2026-12-06. Submission always uses a fresh provider quote.
PREVIEW_RATE_720P = Decimal('0.3264')


def candidate(ctx):
    pos = ctx['position']
    if not pos or ctx['policy'].get('continuation_video_model') != MODEL:
        return None
    plan = ctx['plan']
    shot, direction = plan['scenes'][pos], plan['directions']['scenes'][pos]
    image = ctx['images']['scenes'][pos]
    body = ctx['preview_settings']['body']
    resolution = ctx['settings']['native_resolution']
    if resolution == 'model_default':
        resolution = '720p'
    if (shot['connection'] != 'continue' or shot['previous_scene'] != pos-1 or shot['image_role'] != 'previous_frame'
            or direction['set_id'] != plan['directions']['scenes'][pos-1]['set_id']
            or direction.get('requires_new_view') or direction.get('cut_reason','').strip()
            or plan['story']['scenes'][pos].get('location_link') in ('new_place','time_jump')
            or image.get('repair_prompt') or not 4 <= shot['seconds'] <= 30
            or body.get('multi_shots') or not body.get('prompt') or resolution != '720p'):
        return None
    return {'model':MODEL,'body':{'prompt':'Continue the input video from its final instant without replaying the previous action. '+body['prompt'],'duration':shot['seconds'],'resolution':resolution,
            'generate_audio':ctx['settings']['sound']=='on','output_format':'mp4'}}


class SeedanceExtendClient(HiggsfieldVideoClient):
    model = MODEL

    @classmethod
    def from_base(cls, base):
        return cls(base.credential,host=base.host,requester=base.requester,
                   timeout=base.timeout,downloader=base.downloader)

    def upload_clip(self, clip, digest):
        if clip.is_symlink() or clip.is_junction() or not 0 < clip.stat().st_size <= 200_000_000:
            raise InspectionRequired('앞 장면의 영상 원본을 확인하세요.')
        raw = clip.read_bytes()
        if sha256(raw).hexdigest() != digest:
            raise InspectionRequired('검사한 앞 장면의 영상이 변경됐습니다.')
        return self._upload_media(raw,'video/mp4')

    def estimate(self, payload):
        result = self._safe_call('POST','/estimate/'+MODEL,payload)
        if result.get('usd') is not None:
            return str(amount(result['usd']))
        # Only use the provider's explicit per-resolution *extension* formula.
        rate = r'\$([0-9]+(?:\.[0-9]{1,8})?)'
        expression = (r'Standard self-serve rates in USD per video second: 480p: '+rate
                      +r'; 720p: '+rate+r'; 1080p: '+rate
                      +r'\. Total price = selected rate × requested extension duration in seconds\.'
                       r'(?: The duration of the existing input video is not added to the billed duration\.)?')
        match = re.fullmatch(expression,str(result.get('pricing_description','')).strip())
        if result.get('type')!='description' or not match:
            raise QuoteFormatError(result)
        unit = dict(zip(('480p','720p','1080p'),match.groups(),strict=True))[payload['resolution']]
        return str(amount(Decimal(unit)*payload['duration']))


def fetch_extension(client, status, target, previous, seconds, *, ffmpeg=None, ffprobe=None):
    """Publish only the new segment; safe to repeat observation after a restart."""
    with TemporaryDirectory(dir=target.parent) as folder:
        raw = Path(folder)/'provider.mp4'
        received = client.fetch(status,raw,Event())
        if received.path != raw or received.sha256 != _digest(raw):
            raise InspectionRequired('연장 영상 원본을 확인하세요.')
        length = probe_clip(raw,ffprobe)['duration']
        segment = raw
        if abs(length-seconds) > .2:
            previous_seconds = probe_clip(previous,ffprobe)['duration']
            if abs(length-previous_seconds-seconds) > .2:
                raise InspectionRequired('공급사 연장 결과에서 새 구간의 길이를 확인할 수 없습니다.')
            segment = Path(folder)/'extension.mp4'
            binary = FFmpegAdapter.executable('ffmpeg',ffmpeg)
            subprocess.run([str(binary),'-nostdin','-v','error','-protocol_whitelist','file',
                '-format_whitelist',FORMAT_WHITELIST,'-i',str(raw),'-ss',str(previous_seconds),
                '-t',str(seconds),'-map','0:v:0','-map','0:a:0?','-c:v','libx264','-c:a','aac',
                '-movflags','+faststart',str(segment)],check=True,capture_output=True,timeout=120,env=local_process_env())
            if abs(probe_clip(segment,ffprobe)['duration']-seconds) > .2:
                raise InspectionRequired('잘라낸 연장 구간의 길이를 확인하세요.')
        digest = _digest(segment)
        if target.exists():
            if target.is_symlink() or target.is_junction() or _digest(target)!=digest:
                raise InspectionRequired('저장된 장면과 연장 결과가 다릅니다.')
        else:
            segment.rename(target)
        return replace(received,path=target,bytes=target.stat().st_size,sha256=digest)
