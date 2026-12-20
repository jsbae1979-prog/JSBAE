"""Explicit-profile portable BAT Start/Stop; no operating profile adoption.

The old candidates remain inert. A newly assembled validation layout must opt in
explicitly. Stop retains a query/synchronize-only process handle and asks the
matching private loopback session to shut down; no signal, kill, shell or retry.
"""
from __future__ import annotations

import hmac
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import secrets
import sys
import threading
import time
import urllib.request
from dataclasses import dataclass

from .lifecycle import (Blocked, ProcessIdentity, fixed_port, ordinary_absolute,
                        prepare_start, start_plan, stop_owned)

_DLL_HANDLES = []


@dataclass(frozen=True)
class ValidationConfig:
    program: Path
    profile: Path
    port: int
    installation_id: str
    open_browser: bool
    profile_kind: str = "synthetic"


def load_config(root):
    root = ordinary_absolute(root)
    layout = json.loads((root / 'app/layout.json').read_bytes())
    if layout.get('liveStartStopConnected') is not True:
        raise Blocked('live-start-stop-not-provisioned')
    if layout.get('operatingProfile') == 'restored-local-operation':
        from .operation import load_operating
        return load_operating(root, layout)
    if layout.get('validationOnly') is not True:
        raise Blocked('live-validation-not-provisioned')
    if layout.get('validationProfile') == 'restored-private-validation':
        from .restored_install import load_restored
        return load_restored(root, layout)
    # Test harness metadata lives outside the immutable distributable program.
    source = ordinary_absolute(root.parent / 'validation-launch.json')
    if source.stat().st_size > 4096:
        raise Blocked('invalid-validation-configuration')
    content = source.read_bytes()
    if hashlib.sha256(content).hexdigest() != layout.get('validationConfigSha256'):
        raise Blocked('validation-configuration-integrity')
    raw = json.loads(content)
    if (raw.get('schemaVersion') != 1 or raw.get('syntheticOnly') is not True
            or raw.get('profileName') != 'SyntheticProfile' or type(raw.get('openBrowser')) is not bool):
        raise Blocked('synthetic-validation-only')
    import re
    if not re.fullmatch('[0-9a-f]{32}', raw.get('installationId', '')):
        raise Blocked('invalid-installation-identity')
    profile = ordinary_absolute(root.parent / 'SyntheticProfile')
    kind = 'synthetic-local-work' if layout.get('validationProfile') == 'synthetic-local-work' else 'synthetic'
    return ValidationConfig(root, profile, fixed_port(raw['port']), raw['installationId'], raw['openBrowser'], kind)


def bootstrap(config):
    if (sys.platform != 'win32' or sys.version_info[:3] != (3, 14, 7)
            or platform.machine().upper() not in {'AMD64', 'X86_64'}
            or ordinary_absolute(Path(sys.executable)) != config.program / 'app/runtime/python.exe'):
        raise Blocked('bundled-python-3147-required')
    # Explicit package DLL directory; never broaden PATH or load vendor .pth hooks.
    folder = ordinary_absolute(config.program / 'app/site-packages/pywin32_system32')
    _DLL_HANDLES.append(os.add_dll_directory(str(folder)))
    for key in list(os.environ):
        upper = key.upper()
        if (upper.startswith('NEWSFLOW_') or any(x in upper for x in (
                'OPENAI', 'ANTHROPIC', 'ELEVENLABS', 'HIGGSFIELD', 'SERPAPI',
                'OAUTH', 'YOUTUBE', 'INSTAGRAM', 'TIKTOK', 'FACEBOOK',
                'API_KEY', 'ACCESS_TOKEN', 'REFRESH_TOKEN'))):
            os.environ.pop(key, None)


def _atomic(path, data):
    temporary = path.with_name(path.name + '.' + secrets.token_hex(12) + '.new')
    try:
        with temporary.open('x', encoding='utf-8') as stream:
            json.dump(data, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _read_session(profile):
    p = ordinary_absolute(profile / 'bat-session.private.json')
    if not p.is_file() or p.stat().st_size > 8192:
        raise Blocked('no-owned-session')
    data = json.loads(p.read_bytes())
    return ProcessIdentity(data['pid'], data['creation_id'], data['owner_sid'],
                           Path(data['executable']), data['installation_id'], data['session_nonce'])


def _profile(config, create):
    from newsflow.distribution.windows_profile import current_sid, private_directory
    import win32security
    if not config.profile.exists() and not create:
        raise Blocked('no-owned-session')
    fresh = not config.profile.exists()
    if config.profile_kind in {'restored-private-validation', 'restored-local-operation'}:
        if fresh:
            raise Blocked('restored-profile-must-be-migrated-first')
        private_directory(config.profile)
        from .restored_install import check_restored_profile
        sid = win32security.ConvertSidToStringSid(current_sid())
        check_restored_profile(config, sid)
        return sid
    private_directory(config.profile)
    marker = config.profile / 'synthetic-install.json'
    if fresh:
        _atomic(marker, {'installationId': config.installation_id, 'syntheticOnly': True})
    if not marker.is_file() or json.loads(marker.read_bytes()) != {
            'installationId': config.installation_id, 'syntheticOnly': True}:
        raise Blocked('existing-user-profile-refused')
    if any(config.profile.rglob('*.dpapi')):
        raise Blocked('real-credentials-refused')
    for folder in config.profile.iterdir():
        if folder.is_dir() and 'oauth' in folder.name.lower() and any(p.is_file() for p in folder.rglob('*')):
            raise Blocked('oauth-material-refused')
    return win32security.ConvertSidToStringSid(current_sid())


def _image_name(handle):
    import ctypes
    from ctypes import wintypes as w
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    query = kernel.QueryFullProcessImageNameW
    query.argtypes = [w.HANDLE, w.DWORD, w.LPWSTR, ctypes.POINTER(w.DWORD)]
    query.restype = w.BOOL
    count = w.DWORD(32768)
    buffer = ctypes.create_unicode_buffer(count.value)
    if not query(int(handle), 0, buffer, ctypes.byref(count)):
        raise OSError('process-image-query-failed')
    return ordinary_absolute(Path(buffer.value))


def _identity(handle, pid, installation, nonce):
    import win32con
    import win32process
    import win32security
    token = win32security.OpenProcessToken(handle, win32con.TOKEN_QUERY)
    try:
        sid = win32security.ConvertSidToStringSid(win32security.GetTokenInformation(
            token, win32security.TokenUser)[0])
    finally:
        token.Close()
    created = win32process.GetProcessTimes(handle)['CreationTime'].isoformat()
    return ProcessIdentity(pid, created, sid, _image_name(handle), installation, nonce)


class WindowsStart:
    def check_private_profile(self, path, owner_sid):
        from newsflow.distribution.windows_profile import private_directory
        private_directory(path)

    def reserve_exclusive(self, host, port):
        from newsflow.runtime import PortInUseError, reserve_socket
        class Lease:
            def __init__(self):
                self.host, self.port = host, port
                try:
                    self.socket = reserve_socket(host, port)
                except PortInUseError as error:
                    raise OSError('fixed-loopback-port-in-use') from error
            def close(self):
                self.socket.close()
        return Lease()


def _recorded_process(plan):
    """Return this installation's live identity, or None for a demonstrably old PID."""
    from datetime import datetime
    import pywintypes
    import win32api
    import win32process
    record = _read_session(plan.profile)
    if (record.owner_sid != plan.owner_sid or record.installation_id != plan.installation_id
            or ordinary_absolute(record.executable) != plan.program / 'app/runtime/python.exe'
            or type(record.pid) is not int or record.pid <= 0
            or not isinstance(record.creation_id, str) or not record.creation_id
            or not re.fullmatch('[0-9a-f]{64}', record.session_nonce)):
        raise Blocked('not-owned-session')
    recorded_time = datetime.fromisoformat(record.creation_id)
    if recorded_time.tzinfo is None:
        raise Blocked('invalid-process-creation-time')
    try:
        handle = win32api.OpenProcess(0x1000, False, record.pid)
    except pywintypes.error as error:
        if error.winerror == 87:  # ERROR_INVALID_PARAMETER: this PID no longer exists.
            return None
        raise
    try:
        created = win32process.GetProcessTimes(handle)['CreationTime']
        if created != recorded_time:
            return None
        if _identity(handle, record.pid, record.installation_id, record.session_nonce) != record:
            raise Blocked('process-identity-changed')
        return record
    finally:
        handle.Close()


def _archive_ended_session(plan, marker):
    # Called only while holding the exclusive port and the private profile lock.
    if _recorded_process(plan) is not None:
        raise Blocked('owned-session-still-running')
    backup = ordinary_absolute(plan.profile / 'bat-session.previous.private.json')
    os.replace(marker, backup)


def _window_event_name(identity):
    return 'Local\\NewsFlow.Window.' + identity.installation_id + '.' + identity.session_nonce


def _request_existing_window(plan):
    import win32con
    import win32event
    record = _recorded_process(plan)
    if record is None:
        raise Blocked('port-unavailable-no-fallback')
    # Only the running launcher owns this per-session native event.
    event = win32event.OpenEvent(win32con.EVENT_MODIFY_STATE, False, _window_event_name(record))
    try:
        win32event.SetEvent(event)
    finally:
        event.Close()


class SyntheticRequests:
    """Validation allows local reads and one defaults save; no generation/posting."""
    def __init__(self, app):
        self.app = app
    async def __call__(self, scope, receive, send):
        if (scope['type'] == 'http' and scope['method'] not in {'GET', 'HEAD', 'OPTIONS'}
                and (scope['method'], scope['path']) not in {
                    ('POST', '/__local/claim'), ('POST', '/api/feed-batches/defaults')}):
            await send({'type': 'http.response.start', 'status': 403,
                        'headers': [(b'content-type', b'text/plain'), (b'cache-control', b'no-store')]})
            return await send({'type': 'http.response.body', 'body': b'Synthetic validation: execution disabled.'})
        return await self.app(scope, receive, send)


class Control:
    """Private session control in front of the unchanged LocalAccess wrapper."""
    def __init__(self, app, identity, origin, stop, stop_notice=None):
        self.app, self.identity, self.origin, self.stop = app, identity, origin, stop
        self.stop_notice = stop_notice
        self.requested = False

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http' or not scope['path'].startswith('/__bat/'):
            return await self.app(scope, receive, send)
        raw = scope.get('headers', [])
        headers = {k.lower(): v.decode('latin1') for k, v in raw}
        allowed = (scope.get('client', ('',))[0] == '127.0.0.1'
                   and headers.get(b'host') == self.origin.removeprefix('http://')
                   and headers.get(b'origin') == self.origin
                   and not scope.get('query_string')
                   and headers.get(b'content-length', '0') == '0'
                   and b'transfer-encoding' not in headers
                   and all(sum(k.lower() == n for k, _ in raw) <= 1 for n in
                           (b'host', b'origin', b'x-newsflow-stop', b'content-length'))
                   and hmac.compare_digest(headers.get(b'x-newsflow-stop', '').encode('latin1'),
                                           self.identity.session_nonce.encode('ascii')))
        status = 403
        accepted = False
        if allowed and scope['path'] == '/__bat/stop' and scope['method'] == 'POST':
            status = 409 if self.requested else 202
            accepted = status == 202
            if accepted:
                self.requested = True
        body = json.dumps({'accepted': accepted}).encode()
        await send({'type': 'http.response.start', 'status': status, 'headers': [
            (b'content-type', b'application/json'), (b'cache-control', b'no-store')]})
        await send({'type': 'http.response.body', 'body': body})
        if accepted:
            if self.stop_notice is not None:
                try:
                    await self.stop_notice()
                except Exception:
                    pass  # Browser notification cannot block the authenticated Stop.
            self.stop()


class WindowsStop:
    exit_code = None
    def __init__(self, config):
        self.config = config

    def open_owned_session(self, expected):
        import win32api
        if _read_session(self.config.profile) != expected:
            raise Blocked('session-changed')
        handle = win32api.OpenProcess(0x1000 | 0x00100000, False, expected.pid)
        try:
            identity = _identity(handle, expected.pid, expected.installation_id, expected.session_nonce)
            if identity != expected:
                raise Blocked('process-identity-changed')
        except BaseException:
            handle.Close()
            raise
        backend = self
        class Lease:
            def __init__(self):
                self.identity = identity
            def request_graceful_stop(self):
                req = urllib.request.Request(f'http://127.0.0.1:{backend.config.port}/__bat/stop',
                    data=b'', method='POST', headers={'Origin': f'http://127.0.0.1:{backend.config.port}',
                                                       'X-NewsFlow-Stop': expected.session_nonce})
                class NoRedirect(urllib.request.HTTPRedirectHandler):
                    def redirect_request(self, *args, **kwargs):
                        return None
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
                with opener.open(req, timeout=5) as response:
                    if response.status != 202:
                        raise OSError('graceful-stop-not-accepted')
            def wait_stopped(self, timeout):
                import win32event
                import win32process
                if win32event.WaitForSingleObject(handle, int(timeout * 1000)) != win32event.WAIT_OBJECT_0:
                    return False
                backend.exit_code = win32process.GetExitCodeProcess(handle)
                return True
            def close(self):
                handle.Close()
        return Lease()


def open_chrome_session(url):
    """Open only the per-launch loopback URL in installed Chrome; no shell/logging.

    This is a normal browser launch, not an extension navigation. The existing
    LocalAccess one-time claim, 120-second lifetime and cookie policy are unchanged.
    Never fall back to another browser that could consume the one-time claim.
    """
    import re
    import subprocess
    from urllib.parse import urlsplit
    try:
        parsed = urlsplit(url)
        if (parsed.scheme != 'http' or parsed.hostname != '127.0.0.1'
                or parsed.netloc != f'127.0.0.1:{fixed_port(parsed.port)}'
                or parsed.path != '/__local/connect' or parsed.query
                or not re.fullmatch(r'[A-Za-z0-9_-]{43}', parsed.fragment)):
            return False
        candidates = (
            Path('C:/Program Files/Google/Chrome/Application/chrome.exe'),
            Path('C:/Program Files (x86)/Google/Chrome/Application/chrome.exe'),
            Path.home() / 'AppData/Local/Google/Chrome/Application/chrome.exe',
        )
        for candidate in candidates:
            candidate = ordinary_absolute(candidate)
            if candidate.is_file():
                process = subprocess.Popen(
                    [str(candidate), '--new-window', url], shell=False,
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL, close_fds=True)
                return process.poll() in (None, 0)
    except (OSError, TypeError, ValueError):
        # Native/subprocess exception messages can contain the URL: never echo.
        return False
    return False


def character_trial_policy(config):
    """Optional, hash-pinned single-character approval; never a global live flag."""
    if config.profile_kind != 'restored-local-operation':
        return None
    layout = json.loads((config.program / 'app/layout.json').read_bytes())
    expected = layout.get('characterTrialPolicySha256')
    if expected is None:
        return None
    import re
    if not isinstance(expected, str) or not re.fullmatch('[a-f0-9]{64}', expected):
        raise Blocked('character-approval-integrity')
    source = ordinary_absolute(config.profile / 'character-api-policy.private.json')
    content = source.read_bytes()
    if len(content) > 8192 or hashlib.sha256(content).hexdigest() != expected:
        raise Blocked('character-approval-integrity')
    policy = json.loads(content)
    from datetime import UTC, datetime
    try:
        expires = datetime.fromisoformat(policy['expires_at'])
        if expires.tzinfo is None:
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise Blocked('character-approval-expiry') from None
    # Expired approval disables only the trial; normal local editing still works.
    return policy if datetime.now(UTC) < expires else None


def character_trial_unknowns(config):
    """An exact reviewed snapshot for recoverable archival, never auto-archived."""
    if config.profile_kind != 'restored-local-operation':
        return None
    layout = json.loads((config.program / 'app/layout.json').read_bytes())
    expected = layout.get('characterTrialUnknownReviewSha256')
    if expected is None:
        return None
    source = ordinary_absolute(config.profile / 'character-api-unknowns.private.json')
    content = source.read_bytes()
    if len(content) > 4096 or hashlib.sha256(content).hexdigest() != expected:
        raise Blocked('character-unknown-review-integrity')
    value = json.loads(content)
    import re
    if (not isinstance(value, dict) or not 1 <= len(value) <= 7 or any(
            not isinstance(k, str) or not re.fullmatch('[a-f0-9]{32}', k)
            or not isinstance(v, str) or not re.fullmatch('[a-f0-9]{64}', v)
            for k, v in value.items())):
        raise Blocked('character-unknown-review-scope')
    return value


def active_character_trial_policy(config, policy):
    """Closed reuse approvals remain archival data, not a local-operation gate."""
    if (config.profile_kind in {'restored-local-operation', 'portable-local-operation'}
            and isinstance(policy, dict) and 'reuse_source_job_id' in policy
            and policy.get('allow_submit') is False):
        return None
    return policy


def character_story_policy(config):
    """Optional separate story-only approval; never revive a prior paid trial."""
    if config.profile_kind != 'restored-local-operation':
        return None
    layout = json.loads((config.program / 'app/layout.json').read_bytes())
    expected = layout.get('characterStoryOnlyPolicySha256')
    if expected is None:
        return None
    import re
    if not isinstance(expected, str) or not re.fullmatch('[a-f0-9]{64}', expected):
        raise Blocked('character-story-approval-integrity')
    source = ordinary_absolute(config.profile / 'character-story-only-policy.private.json')
    content = source.read_bytes()
    if len(content) > 65536 or hashlib.sha256(content).hexdigest() != expected:
        raise Blocked('character-story-approval-integrity')
    policy = json.loads(content)
    from datetime import UTC, datetime
    try:
        expiry = datetime.fromisoformat(policy['expires_at'])
        if expiry.tzinfo is None:
            raise ValueError
        if datetime.now(UTC) >= expiry:
            return None
        from .character_story_only import validate_policy
        return validate_policy(policy)
    except (KeyError, TypeError, ValueError):
        raise Blocked('character-story-approval-scope') from None


def start(config, plan):
    from filelock import FileLock
    from newsflow.config import Settings
    from newsflow.distribution.local_access import LaunchSession, LocalAccess
    import win32api
    import win32event
    operating = config.profile_kind in {'restored-local-operation', 'portable-local-operation'}
    try:
        lease = prepare_start(plan, WindowsStart())
    except Blocked as error:
        if str(error) != 'port-unavailable-no-fallback' or not (operating and config.open_browser):
            raise
        _request_existing_window(plan)
        print('Existing NewsFlow session requested to reopen its window.', flush=True)
        return 0
    marker = config.profile / 'bat-session.private.json'
    bootstrap_file = config.profile / 'browser-launch.private.json'
    clean = False
    phase = 'initialize'
    try:
        with FileLock(str(config.profile / 'desktop.lock')).acquire(timeout=0):
            if marker.exists():
                if not operating:
                    raise Blocked('owned-session-unresolved-no-retry')
                _archive_ended_session(plan, marker)
            trial_policy = active_character_trial_policy(config, character_trial_policy(config))
            trial_unknowns = character_trial_unknowns(config) if trial_policy is not None else None
            story_policy = character_story_policy(config)
            from .character_manual_execution import enabled as manual_character_enabled
            manual_enabled = manual_character_enabled(config)
            if trial_policy is not None and (story_policy is not None or manual_enabled):
                raise Blocked('character-overlapping-approvals')
            character_native_factory = None
            if config.profile_kind in {'restored-local-operation', 'portable-local-operation'}:
                # Normal key registration may protect only its own credential.
                from newsflow.oauth.vault import _DPAPI
                character_native_factory = _DPAPI
            credential_boundary = None
            if config.profile_kind in {'restored-private-validation', 'restored-local-operation'}:
                from .restored_install import disable_credential_decryption
                credential_boundary = disable_credential_decryption()
            from newsflow.main import create_app
            adapter = None
            if config.profile_kind == 'synthetic-local-work':
                from .local_work import offline_adapter
                adapter = offline_adapter()
            app = create_app(Settings(data_dir=config.profile, host='127.0.0.1', port=config.port), adapter=adapter, automatic_start=True,
                             character_ffmpeg=config.program/'tools/ffmpeg.exe',
                             character_ffprobe=config.program/'tools/ffprobe.exe')
            app.state.video.engine.ffmpeg = config.program / 'tools/ffmpeg.exe'
            app.state.video.engine.ffprobe = config.program / 'tools/ffprobe.exe'
            from .data_location import install as install_data_location
            install_data_location(app,config)
            # The explicit operating profile can run enabled local reservations.
            # Validation and synthetic profiles never acquire a live scheduler.
            if config.profile_kind not in {'restored-local-operation', 'portable-local-operation'}:
                app.state.scheduler.start = lambda: None
            app.state.publishing_calendar.start = lambda: None
            character_trial = None
            if trial_policy is not None:
                from .character_trial import install
                character_trial = install(app, config.profile, trial_policy, character_native_factory,
                                          unknown_review=trial_unknowns,
                                          policy_loader=lambda: character_trial_policy(config))
            character_story_only = None
            if story_policy is not None:
                from .character_story_only import install as install_character_story_only
                character_story_only = install_character_story_only(
                    app, config.profile, story_policy, character_native_factory)
            key_registration = None
            openai_key_registration = None
            claude_connection_check = None
            provider_connection_check = None
            voice_catalog_access = None
            if config.profile_kind in {'restored-local-operation', 'portable-local-operation'}:
                from .higgsfield_key_registration import install as install_key_registration
                key_registration = install_key_registration(app, config.profile, character_native_factory)
                from .openai_key_registration import install as install_openai_key_registration
                openai_key_registration = install_openai_key_registration(app, config.profile, character_native_factory)
                from .claude_connection_check import install as install_claude_connection_check
                claude_connection_check = install_claude_connection_check(app, config.profile, character_native_factory)
                from .provider_connection_check import install as install_provider_connection_check
                provider_connection_check = install_provider_connection_check(app, config.profile, character_native_factory)
                from .voice_catalog_access import install as install_voice_catalog_access
                voice_catalog_access = install_voice_catalog_access(app, config.profile, character_native_factory)
            serpapi_registration = None
            serpapi_collection = None
            if config.profile_kind in {'restored-local-operation', 'portable-local-operation'}:
                from .serpapi_key_registration import install as install_serpapi_registration
                serpapi_registration = install_serpapi_registration(app, config.profile, character_native_factory)
                from .serpapi_collection import install as install_serpapi_collection
                serpapi_collection = install_serpapi_collection(app, config.profile, character_native_factory)
            character_quote_only = None
            if config.profile_kind in {'restored-local-operation', 'portable-local-operation'}:
                from .character_quote_only import install as install_character_quote_only
                character_quote_only = install_character_quote_only(app, config.profile, character_native_factory)
            character_manual = None
            if manual_enabled:
                from .character_manual_execution import install as install_character_manual
                character_manual = install_character_manual(app, config.profile, character_native_factory)
            posting_copy_access = None
            news_analysis_access = None
            feed_image_access = None
            studio_image_access = None
            precision_access = None
            character_authoring = None
            if manual_enabled and trial_policy is None:
                from .character_authoring import install as install_character_authoring
                character_authoring = install_character_authoring(app, config.profile, character_native_factory)
                from .posting_copy_access import install as install_posting_copy_access
                posting_copy_access = install_posting_copy_access(app, config.profile, character_native_factory)
                from .news_analysis_access import install as install_news_analysis_access
                news_analysis_access = install_news_analysis_access(app, config.profile, character_native_factory)
                from .feed_image_access import install as install_feed_image_access
                feed_image_access = install_feed_image_access(app, config.profile, character_native_factory)
                from .studio_image_access import install as install_studio_image_access
                studio_image_access = install_studio_image_access(app, config.profile, character_native_factory)
                from .scheduled_trend_video_authority import ScheduledTrendVideo
                app.state.trend_image_video_access = ScheduledTrendVideo(app, config.profile, character_native_factory)
                from .precision_access import install as install_precision_access
                precision_access = install_precision_access(app, config.profile, character_native_factory)
                from .scheduled_news_image_adapter import NewsImageAdapter
                from .scheduled_news_shorts_adapter import NewsShortsAdapter
                from .scheduled_character_adapter import CharacterAdapter
                from .scheduled_trend_adapter import create_trend_adapter
                from .scheduled_youtube_discovery import ScheduledYouTubeDiscovery
                def scheduled_content_factory(run_id):
                    from newsflow.db.models import ScheduledRun
                    with app.state.sessions() as session:
                        row = session.get(ScheduledRun, run_id)
                        if isinstance(row.options.get('character_authorization'), dict):
                            policy = dict(row.options['character_authorization'])
                            return CharacterAdapter(app, run_id, policy)
                        policy = dict(row.options['content_authorization'])
                    if policy.get('mode') == 'news_shorts':
                        return NewsShortsAdapter(app, news_analysis_access, app.state.news_video_access, run_id, policy)
                    if policy.get('mode') == 'trend_shorts':
                        owner = getattr(app.state, 'trend_youtube_access', None)
                        if owner is None:
                            raise ValueError('유튜브 검색 연결을 확인하세요.')
                        return create_trend_adapter(app, app.state.news_video_access, run_id, policy,
                                                    ScheduledYouTubeDiscovery(app, run_id, owner))
                    return NewsImageAdapter(app, news_analysis_access, feed_image_access, run_id, policy)
                app.state.scheduler.content_factory = scheduled_content_factory
            import uvicorn
            session = LaunchSession(config.port)
            nonce = secrets.token_hex(32)
            handle = win32api.OpenProcess(0x1000 | 0x00100000, False, os.getpid())
            try:
                identity = _identity(handle, os.getpid(), plan.installation_id, nonce)
            finally:
                handle.Close()
            server = uvicorn.Server(uvicorn.Config(None, host='127.0.0.1', port=config.port,
                log_level='warning', access_log=False, loop='newsflow.runtime:windows_server_loop'))
            if config.profile_kind == 'restored-private-validation':
                from .restored_install import RestoredRequests
                request_boundary = RestoredRequests(LocalAccess(app, session))
            elif config.profile_kind == 'restored-local-operation':
                from .operation import OperatingRequests
                authenticated_app = LocalAccess(app, session)
                request_boundary = OperatingRequests(authenticated_app)
                from .youtube_access import install as install_youtube_connection
                youtube_connection = install_youtube_connection(app, config.profile, character_native_factory)
                app.state.trend_youtube_access = youtube_connection
                request_boundary = youtube_connection.wrap(request_boundary, authenticated_app)
                from .meta_access import MetaRequests
                meta_enabled = json.loads((config.program / 'app/layout.json').read_bytes()).get('metaPublishingConnected') is True
                app.state.meta_native_factory = character_native_factory
                app.state.meta_execution_enabled = meta_enabled
                from newsflow.meta.local_image_tunnel import QuickTunnel
                local_bridge_sha = json.loads((config.program / 'app/layout.json').read_bytes()).get('localImageTunnelSha256')
                app.state.meta_local_bridge_factory = lambda: QuickTunnel(
                    config.program / 'tools/cloudflared.exe', local_bridge_sha)
                request_boundary = MetaRequests(request_boundary, authenticated_app, enabled=meta_enabled)
                from . import tiktok_studio
                tiktok_studio.install(app, character_native_factory)
                request_boundary = tiktok_studio.wrap(request_boundary, authenticated_app)
                from . import image_video_delivery
                image_video_delivery.install(app, youtube_connection)
                request_boundary = image_video_delivery.wrap(request_boundary, authenticated_app)
                from .registered_rss import install as install_registered_rss
                registered_rss = install_registered_rss(app)
                request_boundary = registered_rss.wrap(request_boundary, authenticated_app)
                if serpapi_registration is not None:
                    request_boundary = serpapi_registration.wrap(request_boundary, authenticated_app)
                if serpapi_collection is not None:
                    request_boundary = serpapi_collection.wrap(request_boundary, authenticated_app)
                if character_trial is not None:
                    request_boundary = character_trial.wrap(request_boundary, authenticated_app)
                if character_story_only is not None:
                    request_boundary = character_story_only.wrap(request_boundary, authenticated_app)
                if key_registration is not None:
                    request_boundary = key_registration.wrap(request_boundary, authenticated_app)
                if openai_key_registration is not None:
                    request_boundary = openai_key_registration.wrap(request_boundary, authenticated_app)
                if character_quote_only is not None:
                    request_boundary = character_quote_only.wrap(request_boundary, authenticated_app)
                if character_manual is not None:
                    request_boundary = character_manual.wrap(request_boundary, authenticated_app)
                if character_authoring is not None:
                    request_boundary = character_authoring.wrap(request_boundary, authenticated_app)
                if posting_copy_access is not None:
                    request_boundary = posting_copy_access.wrap(request_boundary, authenticated_app)
                if news_analysis_access is not None:
                    request_boundary = news_analysis_access.wrap(request_boundary, authenticated_app)
                if feed_image_access is not None:
                    request_boundary = feed_image_access.wrap(request_boundary, authenticated_app)
                if studio_image_access is not None:
                    request_boundary = studio_image_access.wrap(request_boundary, authenticated_app)
                    from .character_studio_access import Access as CharacterStudioAccess
                    character_studio = CharacterStudioAccess(app,config.profile,character_native_factory,studio_image_access)
                    character_studio.bind()
                    request_boundary = character_studio.wrap(request_boundary,authenticated_app)
                if precision_access is not None:
                    request_boundary = precision_access.wrap(request_boundary, authenticated_app)
                if claude_connection_check is not None:
                    request_boundary = claude_connection_check.wrap(request_boundary, authenticated_app)
                if provider_connection_check is not None:
                    request_boundary = provider_connection_check.wrap(request_boundary, authenticated_app)
                if voice_catalog_access is not None:
                    request_boundary = voice_catalog_access.wrap(request_boundary, authenticated_app)
                from .news_video_access import install as install_news_video_access
                news_video_access = install_news_video_access(app, config.profile, character_native_factory)
                app.state.news_video_access = news_video_access
                request_boundary = news_video_access.wrap(request_boundary, authenticated_app)
            elif config.profile_kind == 'synthetic-local-work':
                from .local_work import LocalWorkRequests
                request_boundary = LocalWorkRequests(LocalAccess(app, session))
            else:
                request_boundary = SyntheticRequests(LocalAccess(app, session))
            from .browser_stop_notice import BrowserStopNotice
            browser_stop_notice = BrowserStopNotice(request_boundary, session)
            protected = Control(browser_stop_notice, identity, session.origin,
                                lambda: setattr(server, 'should_exit', True),
                                stop_notice=browser_stop_notice.stop_accepted)
            server.config.app = protected
            window_event = (win32event.CreateEvent(None, False, False, _window_event_name(identity))
                            if operating and config.open_browser else None)
            _atomic(marker, {'pid': identity.pid, 'creation_id': identity.creation_id,
                'owner_sid': identity.owner_sid, 'executable': str(identity.executable),
                'installation_id': identity.installation_id, 'session_nonce': identity.session_nonce})
            _atomic(bootstrap_file, {'url': session.launch_url()})
            def ready():
                while not server.started and not server.should_exit:
                    time.sleep(.05)
                if server.started:
                    print(f'READY: http://127.0.0.1:{config.port}/studio/dashboard (local authentication required)', flush=True)
                    if config.open_browser:
                        opened = open_chrome_session(session.launch_url())
                        _atomic(config.profile / 'browser-open-result.json',
                                {'requested': True, 'accepted': opened, 'browser': 'chrome'})
                    while window_event is not None and not server.should_exit:
                        if win32event.WaitForSingleObject(window_event, 500) == win32event.WAIT_OBJECT_0:
                            if not server.should_exit:
                                opened = open_chrome_session(session.reopen_url())
                                _atomic(config.profile / 'browser-open-result.json',
                                        {'requested': True, 'accepted': opened, 'browser': 'chrome'})
            thread = threading.Thread(target=ready, daemon=True)
            thread.start()
            phase = 'serve'
            try:
                server.run(sockets=[lease.socket])
                clean = server.started and protected.requested
            finally:
                server.should_exit = True
                thread.join(timeout=2)
                meta_publisher = getattr(app.state, 'meta_publishing', None)
                local_delivery = getattr(getattr(meta_publisher, 'delivery', None), 'local', None)
                if local_delivery:
                    local_delivery.close()
            if not clean:
                raise Blocked('shutdown-result-not-confirmed')
            _atomic(config.profile / 'last-exit.json', {'result': 'STOPPED', 'exitCode': 0,
                                                     'installationId': plan.installation_id,
                                                     'credentialBoundary': credential_boundary})
            marker.unlink()
            bootstrap_file.unlink(missing_ok=True)
            print('STOPPED: owned session closed normally; exit=0.', flush=True)
            return 0
    except BaseException as error:
        # Cancellation/failure is not converted into a successful stop.
        _atomic(config.profile / 'last-exit.json', {'result': 'FAILED_OR_UNKNOWN', 'exitCode': 1,
            'phase': phase, 'errorType': type(error).__name__, 'installationId': plan.installation_id})
        if isinstance(error, (KeyboardInterrupt, SystemExit)):
            return 1
        raise
    finally:
        lease.close()


def dispatch(action, root):
    config = load_config(root)
    bootstrap(config)
    sid = _profile(config, create=action == 'start')
    if action == 'start' and config.profile_kind == 'restored-local-operation':
        from .data_location import apply_pending
        if apply_pending(config,sid):
            config=load_config(root)
            sid=_profile(config,create=False)
    plan = start_plan(config.program, config.profile, config.port, sid, config.installation_id)
    if action == 'start':
        return start(config, plan)
    expected = _read_session(config.profile)
    backend = WindowsStop(config)
    result = stop_owned(plan, expected, backend, timeout=20)
    if result == 'STOPPED' and backend.exit_code == 0:
        print('STOPPED: owned process exited with code 0.', flush=True)
        return 0
    print('UNKNOWN_OR_FAILED: no force termination or automatic retry.', file=sys.stderr)
    return 3
