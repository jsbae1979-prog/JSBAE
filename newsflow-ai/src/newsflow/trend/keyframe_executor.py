"""Execute one image scene through an injected, already-scoped image adapter."""
from copy import deepcopy
from .keyframe_journal import KeyframeJournal


class KeyframeExecutor:
    def __init__(self, journal: KeyframeJournal, images):
        self.journal, self.images = journal, images

    def generate(self, identifier, plan, position, *, selection, authorized):
        """Journal before every irreversible operation; never resubmit unknown outcomes.

        The injected adapter must use the app's existing image engine, enforce the
        current user/provider scope, and return a local asset receipt. No provider
        credential, URL or image bytes are stored in the journal. create_draft
        must be local-only; execute is the sole operation that may contact a provider.
        """
        if authorized is not True or type(position) is not int:
            raise ValueError('장면 제작 설정을 확인하세요.')
        plan, selection = deepcopy(plan), deepcopy(selection)
        journal = self.journal.verify_plan(identifier, plan, selection)
        rows = plan['scenes']
        if not 0 <= position < len(rows) or rows[position].get('position') != position:
            raise ValueError('장면 번호를 확인하세요.')
        if rows[position].get('image_role') == 'previous_frame' and not journal['scenes'][position].get('repair_prompt'):
            raise ValueError('이어지는 장면은 앞 영상의 마지막 프레임이 필요합니다.')
        claimed = journal['scenes'][position]
        from .opening_layout import still_prompt
        prompt = still_prompt(claimed,rows[position]['image_prompt'])
        if claimed['state'] == 'pending':
            claimed = self.journal.transition(identifier, position, expected='pending', state='claimed')
        if claimed['state'] == 'claimed':
            try:
                draft = claimed.get('deferred_draft_id') or self.images.create_draft(
                    prompt, selection, request_id=claimed['request_id'])
                claimed = self.journal.transition(identifier, position, expected='claimed', state='prepared',
                                                  fields={'draft_id': draft})
            except Exception:
                self.journal.transition(identifier, position, expected='claimed', state='failed')
                raise ValueError('장면 이미지 준비에 실패했습니다. 유료 요청은 보내지 않았습니다.') from None
        if claimed['state'] in {'requesting', 'unknown'}:
            saved_result = getattr(self.images, 'saved_result', None)
            if not callable(saved_result):
                raise ValueError('장면 이미지 요청 결과를 확인하세요.')
            receipt = saved_result(claimed['draft_id'], prompt, selection)
            return self.journal.transition(identifier, position, expected=claimed['state'], state='success', fields=receipt)
        if claimed['state'] != 'prepared':
            raise ValueError('장면 이미지 요청 기록을 확인하세요.')
        draft = claimed['draft_id']
        self.journal.transition(identifier, position, expected='prepared', state='requesting')
        try:
            result = self.images.execute(draft, request_id=claimed['request_id'])
            if not isinstance(result, dict) or result.get('state') not in {'success', 'failed', 'unknown'}:
                raise ValueError
            state = result['state']
            receipt = {key: result[key] for key in ('asset', 'sha256', 'run_id')} if state == 'success' else None
            return self.journal.transition(identifier, position, expected='requesting', state=state, fields=receipt)
        except Exception:
            self.journal.transition(identifier, position, expected='requesting', state='unknown')
            raise ValueError('장면 이미지 요청 결과를 확인하지 못했습니다. 자동 재전송하지 않습니다.') from None
