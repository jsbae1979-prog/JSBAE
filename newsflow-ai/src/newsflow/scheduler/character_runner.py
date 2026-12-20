"""Run a saved character reservation until it needs another status check."""
from .character_run import CharacterRun
from .content_workflow import WorkflowError
from .content_runner import _set_status


def run_character(sessions, run_id, adapter):
    flow = CharacterRun(sessions, adapter)
    state = flow.read(run_id).get('state')
    if state in {'inflight', 'unknown'}:
        _set_status(sessions,run_id,'interrupted','이전 요청의 결과를 확인하세요. 자동 재요청하지 않습니다.')
        return 'interrupted'
    if state == 'completed':
        _set_status(sessions,run_id,'completed','캐릭터 영상과 게시 초안이 완성되었습니다.')
        return 'completed'
    if state != 'ready':
        _set_status(sessions,run_id,'failed','캐릭터 예약 설정을 확인하세요.')
        return 'failed'
    _set_status(sessions,run_id,'running','예약한 캐릭터 쇼츠를 제작하고 있습니다.')
    while True:
        try:
            status = flow.advance(run_id)
        except WorkflowError:
            _set_status(sessions,run_id,'failed','캐릭터 제작 설정이나 작업 한도를 확인하세요.')
            return 'failed'
        except Exception:
            _set_status(sessions,run_id,'interrupted','요청 결과를 확인하세요. 자동 재요청하지 않습니다.')
            return 'interrupted'
        if status == 'waiting':
            _set_status(sessions,run_id,'running','캐릭터 장면을 생성하고 있습니다.')
            return 'waiting'
        if status == 'completed':
            _set_status(sessions,run_id,'completed','캐릭터 영상과 게시 초안이 완성되었습니다.')
            return 'completed'
        if status != 'ready':
            _set_status(sessions,run_id,'interrupted','요청 결과를 확인하세요. 자동 재요청하지 않습니다.')
            return 'interrupted'
