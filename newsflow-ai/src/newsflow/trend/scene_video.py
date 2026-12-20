"""Translate a verified trend scene into the existing image-video contract.

Uploading a frame, quoting, submitting and polling remain the caller's scoped
responsibility. This module makes no network or paid API calls.
"""
from .keyframe_journal import _plan_hash
from .keyframe_plan import verified_model_capabilities
from .scene_inputs import start_frame


def scene_payload(plan, position, *, model, client, reference_url):
    _plan_hash(plan)
    rows = plan.get('scenes')
    if (not isinstance(rows, list) or type(position) is not int or not 0 <= position < len(rows)
            or rows[position].get('position') != position):
        raise ValueError('장면 순서를 확인하세요.')
    if not isinstance(model, dict) or client.model != model.get('id'):
        raise ValueError('선택한 영상 모델을 확인하세요.')
    capabilities = verified_model_capabilities(model)
    scene = rows[position]
    if (scene.get('seconds') not in capabilities['model_durations']
            or (scene.get('connection') == 'continue' and not capabilities['continuation_supported'])
            or scene.get('image_role') == 'destination'):
        raise ValueError('영상 모델의 장면 입력 기능을 확인하세요.')
    # KlingClient.payload validates the model-specific duration, prompt and URL
    # and constructs the already-used Higgsfield request shape.
    payload = client.payload(scene['motion_prompt'], scene['seconds'], reference_url)
    # The production adapter already directed and signed its payload. Only
    # decorate plain adapter requests, before the request hash is calculated.
    if payload.get('prompt') == scene['motion_prompt']:
        from .scene_continuity import reaction_sound
        return reaction_sound(payload, scene)
    return payload


def prepare_scene(plan, position, *, model, client, studio, upload_scoped,
                  image_receipt=None, previous_clip=None, output_dir=None,
                  frame_receipt=None, on_frame=None, ffmpeg=None, inspect_opening=None):
    """Resolve a verified local frame and hand it to the existing scoped uploader.

    upload_scoped must authorize this run, provider and image before uploading.
    No submit or estimate occurs here; the caller owns their durable ledger.
    """
    if not callable(upload_scoped):
        raise ValueError('이미지 전송 설정을 확인하세요.')
    _plan_hash(plan)
    capabilities = verified_model_capabilities(model)
    rows = plan['scenes']
    if (type(position) is not int or not 0 <= position < len(rows)
            or rows[position].get('position') != position
            or rows[position].get('image_role') == 'destination'
            or rows[position].get('seconds') not in capabilities['model_durations']
            or (rows[position].get('connection') == 'continue' and not capabilities['continuation_supported'])
            or client.model != model.get('id')):
        raise ValueError('영상 모델의 장면 입력 기능을 확인하세요.')
    from newsflow.character.kling import validate_video_prompt
    validate_video_prompt(rows[position].get('motion_prompt'))
    frame = start_frame(plan, position, studio=studio, image_receipt=image_receipt,
                        previous_clip=previous_clip, output_dir=output_dir,
                        frame_receipt=frame_receipt, ffmpeg=ffmpeg)
    if frame.get('clip_sha256'):
        if not callable(on_frame):
            raise ValueError('이어지는 장면의 프레임 기록이 필요합니다.')
        on_frame(frame['clip_sha256'], frame['sha256'])
    # The caller can persist this hash and bind its scoped upload to it.
    if inspect_opening:
        inspect_opening(frame)
    reference_url = upload_scoped(frame['path'], frame['sha256'])
    return {'payload': scene_payload(plan, position, model=model, client=client,
                                     reference_url=reference_url),
            'frame_sha256': frame['sha256'], 'source': frame['source'],
            **({'clip_sha256': frame['clip_sha256']} if frame.get('clip_sha256') else {})}


def submit_scene(journal, identifier, plan, position, *, model, payload, submit_scoped):
    """Submit exactly once after the verified quote has been durably recorded.

    The scoped callback owns the existing provider authorization and must not
    retry. A timeout or malformed response remains unknown, consuming its quote.
    """
    if not callable(submit_scoped):
        raise ValueError('영상 요청 설정을 확인하세요.')
    from copy import deepcopy
    plan, payload = deepcopy(plan), deepcopy(payload)
    claimed = journal.begin_submit(identifier, plan, position, model=model, payload=payload)
    try:
        response = submit_scoped(payload, claimed['idempotency_key'])
        if not isinstance(response, dict):
            raise ValueError
        return journal.finish_submit(identifier, position, state='submitted',
                                     provider_request_id=response.get('request_id'))
    except Exception:
        journal.finish_submit(identifier, position, state='unknown')
        raise ValueError('영상 요청 결과를 확인하지 못했습니다. 자동 재전송하지 않습니다.') from None


def observe_scene(journal, identifier, plan, position, *, model, output_dir,
                  check_scoped, fetch_scoped, ffprobe=None, verify_partial=False):
    """Observe one accepted request and validate its local clip; never submit.

    The supplied callbacks reuse the authorized provider's check and fetch.
    Already-existing files are only reused with a saved, matching receipt.
    """
    from pathlib import Path
    from newsflow.video.ai.clips import probe_clip
    from .continuity_frame import _digest
    if not callable(check_scoped) or not callable(fetch_scoped):
        raise ValueError('영상 결과 확인 설정을 확인하세요.')
    directory = Path(output_dir)
    if directory.is_symlink() or directory.is_junction() or not directory.is_dir():
        raise ValueError('영상 저장 위치를 확인하세요.')
    scene = journal.read_scene(identifier, plan, position, model=model)
    target = directory / f'trend-{identifier}-scene-{position:03}.mp4'
    if scene['state'] == 'downloaded':
        if (scene.get('filename') != target.name or target.is_symlink() or target.is_junction()
                or not target.is_file() or _digest(target) != scene.get('sha256')):
            raise ValueError('저장된 영상 장면을 확인하세요.')
        return {'state': 'downloaded', 'path': target, 'sha256': scene['sha256'], 'position': position}
    if scene['state'] != 'submitted':
        raise ValueError('접수된 영상 요청을 확인하세요.')
    request_id = scene['provider_request_id']
    handle = {'request_id': request_id, 'status_url': f'https://api.higgsfield.ai/requests/{request_id}/status'}
    status = check_scoped(handle)
    if status.state in {'queued', 'in_progress'}:
        return {'state': 'running', 'position': position}
    if status.state in {'failed', 'nsfw', 'canceled'}:
        journal.finish_observe(identifier, plan, position, model=model, state=status.state)
        return {'state': status.state, 'position': position}
    if (status.state != 'completed' or target.is_symlink() or target.is_junction()
            or (target.exists() and not verify_partial)):
        raise ValueError('완성 장면 또는 기존 파일을 확인하세요. 덮어쓰지 않습니다.')
    result = fetch_scoped(status, target)
    if (target.is_symlink() or target.is_junction() or not target.is_file()
            or result.path != target or target.stat().st_size != result.bytes
            or not 0 < result.bytes <= 200_000_000):
        raise ValueError('내려받은 영상 파일을 확인하세요.')
    actual = _digest(target)
    if result.sha256 != actual:
        raise ValueError('내려받은 영상 해시를 확인하세요.')
    info = probe_clip(target, ffprobe)
    if info['duration'] < plan['scenes'][position]['seconds'] - .2:
        raise ValueError('내려받은 영상 길이를 확인하세요.')
    journal.finish_observe(identifier, plan, position, model=model, state='downloaded',
                           filename=target.name, sha256=actual)
    return {'state': 'downloaded', 'path': target, 'sha256': actual, 'position': position}
