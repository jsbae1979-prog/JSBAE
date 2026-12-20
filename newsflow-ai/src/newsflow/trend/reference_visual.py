"""Bounded sampled-frame observations for an explicitly selected public video.

The numeric observations describe sample-to-sample pixel differences only; they
do not identify a scene, infer actions, or establish the number of actual cuts.
"""
from contextlib import contextmanager
import math
from pathlib import Path
import re
import subprocess
from io import BytesIO
from tempfile import TemporaryDirectory

from PIL import Image, ImageChops, ImageStat, ImageDraw
from newsflow.video.tts import local_process_env
from .reference_audio import MAX_DURATION_SECONDS, _filter
from .transcript import TranscriptUnavailable, TranscriptRateLimited, load_youtube_dl

MAX_VIDEO_BYTES = 50_000_000
PROBE_FPS = 4
MAX_SAMPLES = 20


def sample_positions(scores):
    """Cover the full timeline, then add both sides of the strongest separated changes."""
    count = len(scores)
    if count < 2:
        return list(range(count))
    base = min(count, max(8, min(16, math.ceil(count / (PROBE_FPS * 7)))))
    selected = {round(i * (count - 1) / (base - 1)) for i in range(base)}
    peaks = []
    for index in sorted(range(1, count), key=scores.__getitem__, reverse=True):
        if scores[index] < .12:
            break
        if any(abs(index - other) < PROBE_FPS for other in peaks):
            continue
        peaks.append(index)
    # Allocate pairs across the timeline so an equally busy opening cannot use all extra frames.
    groups = min(len(peaks), (MAX_SAMPLES - len(selected)) // 2)
    peaks.sort()
    for group in range(groups):
        start = group * len(peaks) // groups
        end = (group + 1) * len(peaks) // groups
        best = max(peaks[start:end], key=scores.__getitem__)
        selected.update((best - 1, best))
    return sorted(selected)


@contextmanager
def reference_video(video_id, *, work_dir, youtube_dl_factory=None):
    if not isinstance(video_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{11}', video_id):
        raise ValueError('선택한 영상을 확인하세요.')
    factory = youtube_dl_factory or load_youtube_dl()
    with TemporaryDirectory(prefix='trend-visual-', dir=Path(work_dir)) as temp:
        root = Path(temp)
        options = {'quiet':True, 'no_warnings':True, 'ignoreconfig':True, 'noplaylist':True,
                   # The bundled Windows FFmpeg may lack AV1 software decode.
                   # Choose AVC explicitly instead of accepting an undecodable MP4.
                   'format':'bestvideo[height<=480][ext=mp4][vcodec^=avc1]/best[height<=480][ext=mp4][vcodec^=avc1]',
                   'outtmpl':str(root/'%(id)s.%(ext)s'), 'match_filter':_filter,
                   'max_filesize':MAX_VIDEO_BYTES, 'socket_timeout':20, 'retries':0,
                   'extractor_retries':0, 'file_access_retries':0}
        try:
            with factory(options) as client:
                info=client.extract_info('https://www.youtube.com/watch?v='+video_id,download=True)
        except Exception as exc:
            if 'HTTP Error 429' in str(exc):
                raise TranscriptRateLimited('유튜브가 영상 요청을 일시 제한했습니다.') from None
            raise TranscriptUnavailable('참고 영상의 화면을 가져오지 못했습니다.') from None
        if not isinstance(info,dict) or info.get('id') != video_id or _filter(info) or info.get('ext') != 'mp4':
            raise TranscriptUnavailable('참고 영상의 화면과 길이를 확인하세요.')
        path=root/(video_id+'.mp4')
        if path.is_symlink() or path.is_junction() or not path.is_file() or not 0 < path.stat().st_size <= MAX_VIDEO_BYTES:
            raise TranscriptUnavailable('참고 영상 파일을 확인하세요.')
        yield path, float(info['duration'])


def sample_visual(path, duration, *, ffmpeg, work_dir):
    """Decode once, then select chronological samples using coverage and visual change."""
    path, ffmpeg, work_dir=Path(path),Path(ffmpeg),Path(work_dir)
    if (path.is_symlink() or path.is_junction() or not path.is_file() or not ffmpeg.is_file()
            or type(duration) not in (int,float) or not math.isfinite(duration)
            or not 1 <= duration <= MAX_DURATION_SECONDS or not work_dir.is_dir()):
        raise ValueError('참고 영상 분석 입력을 확인하세요.')
    thumbnails = []
    with TemporaryDirectory(prefix='trend-frames-',dir=work_dir) as temp:
        root=Path(temp)
        result = subprocess.run([str(ffmpeg), '-nostdin', '-hide_banner', '-loglevel', 'error',
            '-protocol_whitelist','file,pipe','-i',str(path),'-map','0:v:0','-an','-sn','-dn',
            '-t',str(duration),'-vf',f'fps={PROBE_FPS}:start_time=0,scale=240:240:force_original_aspect_ratio=decrease:force_divisible_by=2',
            '-frames:v',str(math.ceil(duration * PROBE_FPS)),'-q:v','4','-n',str(root/'%04d.jpg')],
            shell=False,env=local_process_env(),capture_output=True,timeout=60,check=False)
        paths = sorted(root.glob('*.jpg'))
        if result.returncode or not paths:
            raise ValueError('참고 영상 화면을 읽지 못했습니다.')
        scores = []
        previous = None
        for frame in paths:
            with Image.open(frame) as image:
                proxy = image.convert('RGB').resize((24, 24))
            score = 0 if previous is None else sum(ImageStat.Stat(ImageChops.difference(previous,proxy)).mean)/(3*255)
            scores.append(score)
            previous = proxy
        positions = sample_positions(scores)
        for index in positions:
            with Image.open(paths[index]) as image:
                thumbnails.append(image.convert('RGB'))
    frames = [image.resize((64,64)) for image in thumbnails]
    changes=[]
    for before,after in zip(frames,frames[1:]):
        mean=ImageStat.Stat(ImageChops.difference(before,after)).mean
        changes.append(round(sum(mean)/(3*255),4))
    times = [i / PROBE_FPS for i in positions]
    summary={'sample_count':len(times),'duration_seconds':duration,'relative_changes':changes,'timestamps_seconds':times,
             'limitation':'표본 화면의 색 변화만 측정했으며 실제 장면 전환 수나 내용은 확인하지 못했습니다.'}
    width = max(48, max(im.width for im in thumbnails))
    height = max(im.height for im in thumbnails) + 18
    columns = min(len(times), max(1,round(math.sqrt(len(times)*height/width))))
    sheet=Image.new('RGB',(max(128, columns*width),max(128, math.ceil(len(times)/columns)*height)),'#111111')
    draw=ImageDraw.Draw(sheet)
    for index,frame in enumerate(thumbnails):
        x=(index%columns)*width;y=(index//columns)*height
        sheet.paste(frame,(x+(width-frame.width)//2,y+18))
        draw.text((x+2,y+2),str(index+1),fill='white')
    output=BytesIO();sheet.save(output,'JPEG',quality=80,optimize=True)
    return summary,output.getvalue()


def sample_visual_changes(path, duration, *, ffmpeg, work_dir):
    return sample_visual(path,duration,ffmpeg=ffmpeg,work_dir=work_dir)[0]
