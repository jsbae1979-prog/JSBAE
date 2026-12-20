"""Drive a scheduled content run using the existing durable run record.

The scheduler must invoke this under its existing cross-process lock. Actual
collection, provider and draft adapters are injected and separately scoped.
"""
from newsflow.db.models import ScheduledRun, utcnow
from .content_workflow import ContentWorkflow, WorkflowError


def _video_failure(sessions, run_id, flow):
    from newsflow.db.models import AppSetting
    import json
    if flow.get('mode') != 'trend_shorts' or flow.get('artifacts', {}).get('video', {}).get('image_first_run_id') != run_id:
        return None
    with sessions() as session:
        row = session.get(AppSetting, 'trend.videos:' + run_id)
        scenes = json.loads(row.value)['scenes'] if row else []
    first = next((i for i, scene in enumerate(scenes) if scene['state'] != 'downloaded'), len(scenes))
    if first < len(scenes) and scenes[first]['state'] == 'failed':
        return f'{first+1}/{len(scenes)}번 장면 생성 실패 · 완료 영상 {first}개 보관. 제작실에서 남은 장면 비용을 확인하세요.'
    return None


def _stage(state):
    names = {'discover':'참고 영상 검색', 'reference_audio':'참고 영상 음성 전사', 'reference_analysis':'참고 영상 대본 분석', 'collect':'뉴스 수집', 'analyze':'TOP 3 분석', 'prepare_images':'이미지 제작 준비',
             'image_1':'TOP 1 이미지', 'image_2':'TOP 2 이미지', 'image_3':'TOP 3 이미지',
             'creative_ideas':'참고 영상 분석·새 주제 기획', 'candidate_drafts':'대본 후보 생성',
             'candidate_review':'대본 후보 독립 평가', 'script':'대본 생성', 'scene_directions':'장면 구성', 'prepare_video':'영상 제작 준비',
             'narration_audio':'내레이션 생성', 'timed_review':'실측 음성·장면 연출 API 검사', 'video':'영상 제작',
             'wait_video':'영상·음성 합성', 'drafts':'게시 초안 보관'}
    from .content_workflow import STAGES, stages_for
    stages = stages_for(state) if state.get('mode') in STAGES else ()
    index = state.get('stage')
    return names.get(stages[index], '제작') if type(index) is int and 0 <= index < len(stages) else '제작'


def accepted_scene(session, row, flow):
    """A durable submitted handle may be observed without a new generation request."""
    import json
    import re
    from newsflow.db.models import AppSetting
    from .content_workflow import stages_for
    try:
        if (flow.get('mode') != 'trend_shorts' or flow.get('state') != 'ready'
                or stages_for(flow)[flow['stage']] != 'wait_video'
                or flow['artifacts']['video']['image_first_run_id'] != row.id):
            return None
        record = session.get(AppSetting, 'trend.videos:' + row.id)
        ledger = json.loads(record.value)
        source = flow['artifacts'].get('narration_audio') or flow['artifacts']['scene_directions']
        if ledger['plan_hash'] != source['plan_hash']:
            return None
        remaining = list(ledger['scenes'])
        while remaining and remaining[0]['state'] == 'downloaded':
            remaining.pop(0)
        if (remaining and remaining[0]['state'] == 'submitted'
                and all(scene['state'] == 'pending' for scene in remaining[1:])
                and re.fullmatch(r'[a-zA-Z0-9-]{8,100}', remaining[0].get('provider_request_id', ''))):
            return remaining[0]['provider_request_id']
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        pass
    return None


def _set_status(sessions, run_id, status, message):
    with sessions.begin() as session:
        session.connection().exec_driver_sql('BEGIN IMMEDIATE')
        row = session.get(ScheduledRun, run_id)
        if not row:
            raise WorkflowError('예약 실행 기록을 확인하세요.')
        row.status, row.message, row.updated_at = status, message, utcnow()
        row.revision += 1


def restart_scene_checkpoint(session, row, directory):
    """Inspect a single authorized run under the scheduler lock, before dispatch."""
    import json
    import re
    from newsflow.db.models import AppSetting
    from newsflow.trend.continuity_frame import _digest
    from .content_workflow import stages_for

    flow = (row.options or {}).get('content_workflow') or {}
    stage = flow.get('stage')
    if (flow.get('mode') != 'trend_shorts' or not flow.get('image_first_enabled')
            or flow.get('state') != 'ready' or type(stage) is not int
            or not 0 <= stage < len(stages_for(flow)) or stages_for(flow)[stage] != 'wait_video'):
        return None
    artifacts = flow['artifacts']
    plan = artifacts.get('narration_audio') or artifacts['scene_directions']
    if (artifacts['video']['image_first_run_id'] != row.id or not re.fullmatch('[a-f0-9]{32}', row.id)):
        raise ValueError
    ledger = json.loads(session.get(AppSetting, 'trend.videos:' + row.id).value)
    images = json.loads(session.get(AppSetting, 'trend.keyframes:' + row.id).value)
    scenes = ledger['scenes']
    if (not 2 <= len(scenes) <= 8 or len(images['scenes']) != len(scenes)
            or not ledger['plan_hash'] == plan['plan_hash'] == images['plan_hash']):
        raise ValueError
    folder = directory / row.id
    for parent in (directory, folder):
        if parent.is_symlink() or parent.is_junction():
            raise ValueError
    done = 0
    for i, scene in enumerate(scenes):
        if scene['position'] != i or images['scenes'][i]['position'] != i:
            raise ValueError
        if scene['state'] != 'downloaded':
            if i > done and scene['state'] != 'pending':
                raise ValueError
            continue
        path = folder / f'trend-{row.id}-scene-{i:03}.mp4'
        if (i != done or scene.get('filename') != path.name or path.is_symlink() or path.is_junction()
                or not path.is_file() or not 0 < path.stat().st_size <= 200_000_000 or _digest(path) != scene['sha256']):
            raise ValueError
        done += 1
    if done < len(scenes):
        scene = scenes[done]
        if scene['state'] == 'submitted':
            if not accepted_scene(session, row, flow):
                raise ValueError
        elif scene['state'] not in {'pending', 'quoted'}:
            raise ValueError
    return {'restored': done, 'total': len(scenes), 'plan_hash': ledger['plan_hash']}


def run_content(sessions, run_id, adapter):
    """Run prepared stages once. Unknown or interrupted submissions never replay."""
    flow = ContentWorkflow(sessions, adapter)
    state = flow._read(run_id)
    if state.get('state') == 'inflight':
        try:
            recovered = flow.recover_local_video_initialization(run_id)
        except Exception:
            recovered = False
        if not recovered:
            _set_status(sessions, run_id, 'interrupted', '이전 요청의 결과를 확인해 주세요. 자동 재요청하지 않습니다.')
            return 'interrupted'
        state = flow._read(run_id)
    if state.get('state') == 'unknown':
        _set_status(sessions, run_id, 'interrupted', '요청 결과를 확인하지 못했습니다. 자동 재요청하지 않습니다.')
        return 'interrupted'
    if state.get('state') == 'completed':
        _set_status(sessions, run_id, 'completed', '제작 결과와 게시 초안을 확인하세요.')
        return 'completed'
    if state.get('state') != 'ready':
        _set_status(sessions, run_id, 'failed', '예약 제작 설정을 확인해 주세요.')
        return 'failed'
    _set_status(sessions, run_id, 'running', '예약한 콘텐츠를 제작하고 있습니다.')
    while True:
        try:
            status = flow.advance(run_id)
        except WorkflowError as exc:
            from newsflow.trend.scene_inspection import InspectionRequired
            if isinstance(exc, InspectionRequired):
                _set_status(sessions, run_id, 'interrupted', '장면 검수 · '+str(exc))
                return 'interrupted'
            if flow._read(run_id).get('state') != 'ready':
                _set_status(sessions, run_id, 'interrupted', '요청 결과를 확인해 주세요. 자동 재요청하지 않습니다.')
                return 'interrupted'
            current = flow._read(run_id)
            _set_status(sessions, run_id, 'failed', _video_failure(sessions, run_id, current)
                        or f"{_stage(current)} 단계: 설정이나 작업 한도를 확인해 주세요.")
            return 'failed'
        except Exception:
            # The adapter may have been reached. No automatic resend on uncertainty.
            _set_status(sessions, run_id, 'interrupted', f"{_stage(flow._read(run_id))} 단계: 요청 결과를 확인해 주세요. 자동 재요청하지 않습니다.")
            return 'interrupted'
        if status == 'completed':
            _set_status(sessions, run_id, 'completed', '제작 결과와 게시 초안을 확인하세요.')
            return 'completed'
        if status == 'waiting_author':
            _set_status(sessions, run_id, 'running', f"{_stage(flow._read(run_id))} 전송 대기 · 기존 API 요청 상태를 확인한 뒤 자동으로 이어갑니다.")
            return 'waiting'
        if status == 'author_receipt_unresolved':
            _set_status(sessions, run_id, 'interrupted', f"{_stage(flow._read(run_id))} 전송 전 중단 · "
                        "AI 사용 내역에서 결과 미확정 요청을 확인하세요. 완료된 제작 단계는 저장했습니다.")
            return 'interrupted'
        if status == 'authoring_not_sent':
            saved = flow._read(run_id)
            reason = saved.get('failure', {}).get('failure_reason')
            detail = {'authentication_required':'인증을 확인하세요.', 'unresolved_requests':'기존 API 요청 기록을 확인하세요.',
                      'settings':'모델 설정과 요청 한도를 확인하세요.'}.get(reason, '입력과 모델 설정을 확인하세요.')
            _set_status(sessions, run_id, 'failed', f"{_stage(saved)} 요청 전 중단 · {detail}")
            return 'failed'
        if status == 'waiting':
            _set_status(sessions, run_id, 'running', '영상 생성과 음성·자막 합성이 진행 중입니다.')
            return 'waiting'
        if status == 'captions_unavailable':
            _set_status(sessions, run_id, 'failed', '선택 영상의 음성 또는 자막을 가져오지 못해 분석을 중단했습니다. 다른 영상을 선택하세요.')
            return 'failed'
        if status == 'captions_rate_limited':
            _set_status(sessions, run_id, 'failed', '유튜브가 참고 영상 요청을 일시 제한했습니다. 잠시 후 다시 시도하세요.')
            return 'failed'
        if status == 'authoring_failed':
            saved = flow._read(run_id)
            detail = ('AI 응답이 공급사 출력 최대치에서 끝나 완성되지 않았습니다.'
                      if (saved.get('failure') or {}).get('failure_reason') == 'output_limit'
                      else 'AI 응답을 받았지만 결과를 사용할 수 없습니다.')
            repair = saved.get('pending_repair')
            if repair and saved.get('request_id') != repair.get('original'):
                detail = 'AI가 한 차례 교정한 응답도 검증을 통과하지 못했습니다.'
            elif (saved.get('failure') or {}).get('repair_blocked') == 'limit':
                detail = '남은 작업 한도로 AI 교정 비용을 충당할 수 없습니다.'
            _set_status(sessions, run_id, 'failed', f"{_stage(saved)} 단계: {detail} 기존 작업과 사용 내역은 보관했습니다.")
            return 'failed'
        if status == 'script_review_failed':
            _set_status(sessions, run_id, 'failed', '대본 후보의 유사성 또는 출처 없는 사실 주장을 확인하세요. 새 요청은 보내지 않았습니다.')
            return 'failed'
        if status == 'script_save_failed':
            _set_status(sessions, run_id, 'failed', '선택된 대본의 저장 기록을 확인하세요. 새 요청은 보내지 않았습니다.')
            return 'failed'
        if status != 'ready':
            saved = flow._read(run_id)
            reason = (saved.get('failure') or {}).get('failure_reason')
            detail = {
                'visual_unavailable': '참고 음성과 원본 화면을 모두 확보하지 못했습니다. 다른 참고 영상을 선택하세요.',
                'authentication': 'OpenAI 인증이 거절되었습니다. 설정에서 연결을 확인하세요.',
                'rate_limit': 'OpenAI 전사 요청이 제한되었습니다. 계정 사용량과 요청 제한을 확인하세요.',
                'request': 'OpenAI가 음성 전사 요청을 거절했습니다. 전사 모델과 음성 형식을 확인하세요.',
            }.get(reason) if _stage(saved) == '참고 영상 음성 전사' else None
            _set_status(sessions, run_id, 'interrupted', detail or f"{_stage(saved)} 단계: 요청 결과를 확인해 주세요. 자동 재요청하지 않습니다.")
            return 'interrupted'
