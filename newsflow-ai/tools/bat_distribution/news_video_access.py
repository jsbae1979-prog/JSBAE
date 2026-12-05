"""Manual news-video access, limited to an authenticated, explicitly approved plan."""
from contextvars import ContextVar
from threading import current_thread, Lock
import asyncio
import hashlib
import re

from newsflow.intelligence.credentials import CredentialError
from newsflow.video.ai.keys import VideoAIKeyStore
from newsflow.video.elevenlabs_tts import ElevenLabsKeys, ElevenLabsTTS, settings as voice_settings
from newsflow.video.tts import TTSError
from .character_authoring import _Store, _unlinked

_REQUEST = ContextVar('newsflow_manual_news_video', default=None)
_PLAN = re.compile(r'/video/ai/plans/([1-9][0-9]*)/(confirm|review|approve|rebase)\Z')
_STATUS = re.compile(r'/api/video/ai/plans/[1-9][0-9]*\Z')
_CLIP = re.compile(r'/video/ai/scenes/[1-9][0-9]*/clip\Z')
_DETAIL = re.compile(r'/video/ai/plans/[1-9][0-9]*\Z')
_REFETCH = re.compile(r'/video/ai/plans/([1-9][0-9]*)/scenes/[0-7]/refetch\Z')


class Access:
    def __init__(self, app, profile, nativefactory):
        import newsflow.video.service as video_service
        self.app, self.profile = app, _unlinked(profile)
        if self.profile != _unlinked(app.state.config.data_dir):
            raise CredentialError('사용자 데이터 경로를 확인하세요.')
        self.video = app.state.video_ai
        self.video.manual_scope_plan_id = None
        self.original_wake = self.video.wake
        self.video.wake = lambda: None  # only the authenticated confirmation starts the scoped worker
        self.video.keys = _Store(self, 'higgsfield', VideoAIKeyStore, nativefactory())
        self.video.model_pricing.keys = self.video.keys
        self.voice_store = _Store(self, 'elevenlabs', ElevenLabsKeys, nativefactory())
        self.compose_plan = None
        self.guard = asyncio.Lock()
        self.scope_guard = Lock()
        original = video_service.provider_for
        owner = self

        def scoped_provider(voice, sessions, root, *, external_consent=False, elevenlabs_config=None):
            request = _REQUEST.get()
            plan_id = None
            if request and request[0] is owner and request[2] == 'approve':
                plan_id = request[1]
            elif current_thread() is owner.video.thread and owner.video.manual_scope_plan_id is not None:
                # Only the authenticated plan's worker may use the one-time
                # automatic preview authorization. A status-only request never
                # gains voice credentials and cannot cause a synthesis.
                from newsflow.video.ai.production import read_contract
                candidate = owner.video.manual_scope_plan_id
                with sessions() as session:
                    contract = read_contract(session, candidate)
                if (contract or {}).get('auto_preview', {}).get('state') == 'claimed':
                    plan_id = candidate
            if voice not in {'elevenlabs', 'offline-silence'} or plan_id is None:
                return original(voice, sessions, root, external_consent=external_consent, elevenlabs_config=elevenlabs_config)
            # An audio-first plan must render the exact previously measured
            # WAVs; never fall through to an external synthesis on cache loss.
            from newsflow.video.ai.production import read_contract
            with sessions() as session:
                contract = read_contract(session, plan_id)
            if (contract or {}).get('audio_first') is not None:
                from .scheduled_trend_narration import cached_narration
                cached = cached_narration(owner.app, plan_id)
                if cached is None:
                    raise TTSError('저장된 내레이션을 확인하세요. 새 음성 요청은 보내지 않습니다.')
                return cached
            if voice == 'offline-silence':
                return original(voice, sessions, root, external_consent=external_consent, elevenlabs_config=elevenlabs_config)
            if not external_consent or not voice_settings(sessions)['enabled']:
                raise TTSError('ElevenLabs 음성 사용 설정과 이번 작업 동의를 확인하세요.')
            if not request:
                owner.compose_plan = plan_id
            config = elevenlabs_config or voice_settings(sessions)
            expected = config.get('credential_fingerprint')
            class BoundVoice:
                path = owner.voice_store.path
                def key(self):
                    active = _REQUEST.get()
                    worker = current_thread().name.startswith('newsflow-render') and owner.compose_plan == plan_id
                    if not (active == (owner, plan_id, 'approve') or worker):
                        raise CredentialError('이 영상의 음성 생성 권한이 없습니다.')
                    value = owner.voice_store.key()
                    if expected and hashlib.sha256(value.encode()).hexdigest() != expected:
                        raise TTSError('음성 계정이 바뀌었습니다. 새 작업을 확인하세요.')
                    return value
            return ElevenLabsTTS(root, config, consent=True, keys=BoundVoice())
        video_service.provider_for = scoped_provider

    def active_key(self, provider):
        request = _REQUEST.get()
        if provider == 'higgsfield':
            in_request = bool(request and request[0] is self and request[2] == 'confirm')
            in_worker = (self.video.manual_scope_plan_id is not None and self.video.thread is current_thread())
            if in_request or in_worker:
                return
        if provider == 'elevenlabs':
            in_request = bool(request and request[0] is self and request[2] == 'approve')
            in_worker = self.compose_plan is not None and current_thread().name.startswith('newsflow-render')
            if in_request or in_worker:
                return
        raise CredentialError('승인된 영상 작업에서만 키를 사용할 수 있습니다.')

    def wrap(self, normal, authenticated):
        owner = self
        async def call(scope, receive, send):
            if scope.get('type') != 'http':
                return await normal(scope, receive, send)
            method, path = scope.get('method'), scope.get('path', '')
            if method in {'GET', 'HEAD'} and (_STATUS.fullmatch(path) or _CLIP.fullmatch(path) or _DETAIL.fullmatch(path)):
                return await authenticated(scope, receive, send)
            match = _PLAN.fullmatch(path) if method == 'POST' else None
            refetch = _REFETCH.fullmatch(path) if method == 'POST' else None
            if refetch:
                match = refetch
            if not match:
                return await normal(scope, receive, send)
            plan, action = int(match.group(1)), ('refetch' if refetch else match.group(2))
            async with owner.guard:
                if not owner.scope_guard.acquire(blocking=False):
                    await send({'type':'http.response.start','status':409,'headers':[]})
                    return await send({'type':'http.response.body','body':b'Another video operation is active.'})
                try:
                    if (action in {'confirm', 'refetch'} and owner.video.thread is not None and owner.video.thread.is_alive()
                            and (action == 'confirm' or owner.video.manual_scope_plan_id != plan)):
                        await send({'type':'http.response.start','status':409,'headers':[]})
                        return await send({'type':'http.response.body','body':b'Another video generation is active.'})
                    previous_compose = owner.compose_plan
                    if action == 'approve':
                        owner.compose_plan = plan
                    token = _REQUEST.set((owner, plan, action))
                    result = {'status': None}
                    async def capture(message):
                        if message['type'] == 'http.response.start': result['status'] = message['status']
                        await send(message)
                    try:
                        await authenticated(scope, receive, capture)
                        if action in {'confirm', 'refetch'} and result['status'] in (302, 303):
                            owner.video.manual_scope_plan_id = plan
                            owner.original_wake()
                        if action == 'approve' and result['status'] not in (302, 303):
                            owner.compose_plan = previous_compose
                    except BaseException:
                        if action == 'approve': owner.compose_plan = previous_compose
                        raise
                    finally:
                        _REQUEST.reset(token)
                finally:
                    owner.scope_guard.release()
        return call


def install(app, profile, nativefactory):
    return Access(app, profile, nativefactory)
