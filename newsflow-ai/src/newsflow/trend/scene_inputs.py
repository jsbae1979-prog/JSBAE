"""Resolve the approved local starting frame for a single scene.

No upload or video submission is performed here; the existing video adapter
must independently check its scope, cost and model capabilities.
"""
import hashlib
from pathlib import Path
import re

from .continuity_frame import extract_final_frame
from .keyframe_journal import _plan_hash


def _image(studio, receipt):
    if not isinstance(receipt, dict):
        raise ValueError('장면 이미지 기록을 확인하세요.')
    name, digest = receipt.get('asset'), receipt.get('sha256')
    if (not isinstance(digest, str) or not re.fullmatch(r'[a-f0-9]{64}', digest)
            or name != 'studio-' + digest + '.png'):
        raise ValueError('장면 이미지 기록을 확인하세요.')
    path = studio.asset(name)
    if path.is_symlink() or not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        raise ValueError('장면 이미지 파일이 변경되었습니다.')
    return path, digest


def start_frame(plan, position, *, studio, image_receipt=None, previous_clip=None,
                output_dir=None, frame_receipt=None, ffmpeg=None):
    _plan_hash(plan)
    scenes = plan.get('scenes') if isinstance(plan, dict) else None
    if (not isinstance(scenes, list) or type(position) is not int or not 0 <= position < len(scenes)
            or scenes[position].get('position') != position):
        raise ValueError('장면 순서를 확인하세요.')
    scene = scenes[position]
    if scene.get('connection') == 'cut' or (image_receipt or {}).get('repair_prompt'):
        if previous_clip is not None or not isinstance(image_receipt, dict):
            raise ValueError('새 장면의 이미지 기록을 확인하세요.')
        path, digest = _image(studio, image_receipt)
        return {'path': path, 'sha256': digest, 'source': 'scene_image'}
    if (scene.get('connection') != 'continue' or position == 0
            or scene.get('previous_scene') != position - 1
            or (scene.get('image_role') == 'previous_frame' and image_receipt is not None)
            or scene.get('image_role') not in {'previous_frame', 'destination'}
            or not isinstance(previous_clip, dict) or previous_clip.get('position') != position - 1
            or not isinstance(previous_clip.get('path'), (str, Path))
            or output_dir is None):
        raise ValueError('앞 장면 영상 기록을 확인하세요.')
    destination = _image(studio, image_receipt) if scene['image_role'] == 'destination' else None
    if frame_receipt is not None and (not isinstance(frame_receipt, dict)
            or frame_receipt.get('clip_sha256') != previous_clip.get('sha256')):
        raise ValueError('이전 장면 프레임 기록을 확인하세요.')
    receipt = extract_final_frame(previous_clip.get('path'), previous_clip.get('sha256'), output_dir,
                                 existing_sha256=frame_receipt.get('sha256') if frame_receipt else None,
                                 ffmpeg=ffmpeg)
    result = {'path': Path(output_dir) / receipt['filename'], 'sha256': receipt['sha256'],
              'source': 'previous_clip', 'clip_sha256': receipt['clip_sha256']}
    if destination:
        result.update(end_path=destination[0], end_sha256=destination[1])
    return result
