"""Bridge the existing image studio to a separately scoped scene-image request.

The caller supplies the authorized submission function and the internal-only
draft factory. This module does not create provider credentials or grant access.
"""
import hashlib
import re

from newsflow.creation.catalog import check_snapshot


class StudioSceneImages:
    def __init__(self, studio, *, create_internal_draft, submit_scoped, validate_reference=None):
        self.studio = studio
        self.create_internal_draft = create_internal_draft
        self.submit_scoped = submit_scoped
        self.validate_reference = validate_reference

    def create_draft(self, prompt, selection, *, request_id):
        if not re.fullmatch(r'[a-f0-9]{32}', str(request_id)):
            raise ValueError('장면 요청을 확인하세요.')
        # The factory is required to perform only local storage and tag the
        # draft as an internal scene rather than a finished library image.
        identifier = self.create_internal_draft(prompt, selection)
        if type(identifier) is not int or identifier < 1:
            raise ValueError('장면 이미지 초안을 확인하세요.')
        row = self.studio.get(identifier)
        reference_ok = (self.validate_reference(row) if self.validate_reference is not None
                        else not row.options.get('reference') and not row.options.get('references'))
        if (row.result.get('prompt') != prompt or row.options.get('purpose') != 'trend_scene'
                or not reference_ok
                or check_snapshot(row.options.get('selection'), 'image') != selection):
            raise ValueError('장면 이미지 초안이 요청과 다릅니다.')
        return identifier

    def execute(self, identifier, *, request_id):
        if not re.fullmatch(r'[a-f0-9]{32}', str(request_id)):
            raise ValueError('장면 요청을 확인하세요.')
        run_id = self.submit_scoped(identifier, request_id)
        return {'state': 'success', **self._receipt(identifier, run_id)}

    def saved_result(self, identifier, prompt, selection):
        draft = self.studio.get(identifier)
        if (draft.options.get('purpose') != 'trend_scene' or draft.result.get('prompt') != prompt
                or check_snapshot(draft.options.get('selection'), 'image') != selection
                or (self.validate_reference and not self.validate_reference(draft))):
            raise ValueError('저장된 장면 이미지가 요청과 다릅니다.')
        output = self.studio.output(identifier)
        return self._receipt(identifier, output.id if output else None)

    def _receipt(self, identifier, run_id):
        output = self.studio.output(identifier)
        if (type(run_id) is not int or run_id < 1 or not output or output.id != run_id
                or output.status != 'success' or output.options.get('draft_id') != identifier):
            # A request may already have reached the provider: the caller must
            # preserve an unknown result and never infer it was not sent.
            raise ValueError('이미지 생성 결과를 확인하지 못했습니다.')
        path = self.studio.generation.path(run_id)
        raw = path.read_bytes()
        asset = self.studio.asset_bytes(raw)
        digest = hashlib.sha256(self.studio.asset(asset).read_bytes()).hexdigest()
        if asset != 'studio-' + digest + '.png':
            raise ValueError('이미지 파일을 확인하지 못했습니다.')
        return {'asset': asset, 'sha256': digest, 'run_id': run_id}
