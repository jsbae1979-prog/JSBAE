"""Explicit same-user local operation, with external execution still disabled.

This is independent of the old read-only and synthetic policies. It never adopts
an arbitrary profile, opens a key, starts a schedule, or grants paid execution.
"""
import hashlib
import json
import re
from pathlib import Path
from urllib.parse import parse_qs
from .lifecycle import Blocked, ordinary_absolute, fixed_port, separated
from .restored_install import restored_paths
from .local_work import LocalWorkRequests


def load_operating(root, layout):
    from .windows_live import ValidationConfig
    if (layout.get('localOperationConnected') is not True
            or layout.get('validationOnly') is not False
            or layout.get('operatingProfile') != 'restored-local-operation'
            or layout.get('updatesEnabled') is not False):
        raise Blocked('local-operation-not-provisioned')
    base, profile = restored_paths()
    source = ordinary_absolute(base / 'launch.json')
    if source.stat().st_size > 4096:
        raise Blocked('operating-config-size')
    content = source.read_bytes()
    if hashlib.sha256(content).hexdigest() != layout.get('validationConfigSha256'):
        raise Blocked('operating-config-integrity')
    raw = json.loads(content)
    if (raw.get('schemaVersion') != 2
            or raw.get('profileKind') != 'restored-local-operation'
            or raw.get('readOnly') is not False
            or raw.get('decryptCredentials') is not False
            or raw.get('automaticJobsEnabled') is not True
            or raw.get('externalExecutionEnabled') is not False
            or type(raw.get('openBrowser')) is not bool
            or not re.fullmatch('[a-f0-9]{32}', raw.get('installationId', ''))):
        raise Blocked('local-operation-boundaries-required')
    if ordinary_absolute(Path(raw['programRoot'])) != root:
        raise Blocked('operating-program-identity')
    if 'dataDirectory' in raw:
        _, profile = separated(root, ordinary_absolute(Path(raw['dataDirectory'])))
    return ValidationConfig(root, profile, fixed_port(raw['port']), raw['installationId'],
                            raw['openBrowser'], 'restored-local-operation')


class OperatingRequests(LocalWorkRequests):
    """Local drafts/settings only; preserve inner authentication and CSRF.

    No fake transport is injected into real data. Collection, live providers,
    credential writes, OAuth, scheduler activation and SNS remain unavailable
    until separately authorized. Offline script edits retain revision checks.
    """
    # Exact free previews only: installed Korean SAPI fixed sentence or a cached/public ElevenLabs sample.
    # Explicit account metadata GET and local voice selection only; no arbitrary text, paid synthesis or broader provider authority.
    # Explicit public RSS collection; its route still requires permission, auth and CSRF.
    POSTS = LocalWorkRequests.POSTS - {'/collection'} | {'/schedules', '/video-ai-settings', '/api/schedules/news-images', '/api/schedules/news-shorts', '/api/schedules/character-shorts', '/api/schedules/trend-shorts', '/news/curation/refresh', '/ai-settings/prices', '/voices/preview', '/video/tts/voices/preview', '/video/tts/voices/load', '/video/tts/voices/select', '/video/ai/plans', '/api/feed-batches'}

    # Only cached capability data and local settings writes are enabled here.
    # Provider story/quote/submit routes remain outside the operation boundary.
    READS = (LocalWorkRequests.READS - {'/api/samples'}) | {'/api/studio/video-models','/api/studio/publishing/copy','/api/curation/analysis-status','/api/youtube/status'}
    FEED_CHANGE = re.compile(r'/api/feed-batches/[0-9]+/change\Z')
    FEED_COST = re.compile(r'/api/feed-batches/[0-9]+/cost-review\Z')
    FEED_REVIEW = re.compile(r'/api/feed-batches/[0-9]+/items/[1-3]/review\Z')
    FEED_DESIGN_WRITE = re.compile(r'/api/feed-batches/[0-9]+/items/[1-3]/design(?:-upload|-review|-performance)?\Z')
    FEED_DESIGN_READ = re.compile(r'/api/feed-batches/[0-9]+/items/[1-3]/design(?:-performance|-file/[1-9][0-9]*|-preview/[a-f0-9]{64})?\Z')
    FEED_MEDIA = re.compile(r'/api/feed-batches/[0-9]+/items/[1-3]/file\Z')
    CHARACTER_CLIP_REVIEW = re.compile(r'/character/[a-f0-9]{32}/review-clip\Z')
    CHARACTER_SETTINGS = re.compile(r'/api/studio/characters/[a-f0-9]{32}/settings\Z')
    CHARACTER_VISIBILITY = re.compile(r'/api/studio/characters/[a-f0-9]{32}/visibility\Z')
    CHARACTER_REUSE = re.compile(r'/api/studio/characters/[a-f0-9]{32}/reuse-story\Z')
    CHARACTER_RENDER = re.compile(r'/character/[a-f0-9]{32}/render\Z')
    CHARACTER_RECOVER = re.compile(r'/api/studio/characters/[a-f0-9]{32}/recover-story\Z')
    CHARACTER_STORY_RESPONSE = re.compile(r'/api/studio/characters/[a-f0-9]{32}/story-response\Z')
    CHARACTER_STORY_REVIEW = re.compile(r'/api/studio/characters/[a-f0-9]{32}/story-review\Z')
    CHARACTER_STORY_COST = re.compile(r'/api/studio/characters/[a-f0-9]{32}/story-cost\Z')
    COPIED_MEDIA = re.compile(r'/api/samples/[a-z0-9-]{1,48}/copy-file\Z')
    CHARACTER_CLIP = re.compile(r'/character/[a-f0-9]{32}/clips/(?:[1-9]|[1-5][0-9]|60)\Z')
    PUBLICATION_POSTER = re.compile(r'/api/studio/publications/[a-f0-9]{32}/thumbnail\Z')
    NEWS_PREVIEW = re.compile(r'/news/[1-9][0-9]*/thumbnail\Z')
    IMAGE_MOTION = re.compile(r'/api/image-studio/[1-9][0-9]*/motion\Z')
    IMAGE_COST = re.compile(r'/api/image-studio/[1-9][0-9]*/cost\Z')
    IMAGE_MOTION_FILE = re.compile(r'/image-studio/motion/[1-9][0-9]*/file\Z')
    IMAGE_VIDEO_CREATE = re.compile(r'/api/image-studio/[1-9][0-9]*/video-ai\Z')
    IMAGE_VIDEO_READ = re.compile(r'/api/image-studio/[1-9][0-9]*/video-ai(?:/[a-f0-9]{32})?\Z')
    FEED_VIDEO_LOCAL = re.compile(r'/api/feed-batches/[1-9][0-9]*/items/[1-3]/video-source/(?:attempt|design)/[1-9][0-9]*/(?:motion|video-ai)\Z')
    FEED_VIDEO_READ = re.compile(r'/api/feed-batches/[1-9][0-9]*/items/[1-3]/video-source/(?:attempt|design)/[1-9][0-9]*/(?:motion|video-ai(?:/[a-f0-9]{32})?)\Z')
    CURATION_REVIEW = re.compile(r'/news/curation/[1-9][0-9]*/review\Z')
    NEWS_VIDEO_ESTIMATE = re.compile(r'/api/video/ai/plans/[1-9][0-9]*/estimate\Z')
    NEWS_VIDEO_SCENES = re.compile(r'/video/ai/plans/[1-9][0-9]*/scenes\Z')
    SCHEDULE_COMMAND = re.compile(r'/schedules/(?:[a-f0-9]{32}/state|runs/[a-f0-9]{32}/(?:cancel|retry))\Z')
    SCHEDULE_CHARACTER_RECOVERY = re.compile(r'/api/schedules/runs/[a-f0-9]{32}/(?:recover-character-script|hide-history)\Z')

    CHARACTER_LOCAL_READ = re.compile(r'/api/studio/characters/(?:profiles(?:/char_[a-f0-9]{32}/topics)?|queues(?:/[a-f0-9]{32})?)\Z')
    CHARACTER_LOCAL_WRITE = re.compile(r'/api/studio/characters/(?:profiles/save|profiles/char_[a-f0-9]{32}/(?:delete|topics/(?:manual|import|[a-f0-9]{32}/status))|queues/(?:create|[a-f0-9]{32}/delete)|[a-f0-9]{32}/script)\Z')

    # Only local precision work is exposed. Paid adapters need their own scoped
    # connection; passing this boundary never grants credential/provider access.
    PRECISION_READ = re.compile(r'/api/studio/character-precision(?:/[a-f0-9]{32})?\Z')
    PRECISION_LOCAL_WRITE = re.compile(r'/api/studio/character-precision/(?:create|[a-f0-9]{32}/(?:edit|quote|reconcile|confirm|handoff|revise-connection))\Z')

    async def __call__(self, scope, receive, send):
        if scope['type'] == 'http':
            method, path = scope['method'], scope['path']
            if path.startswith('/api/character-studio'):
                from .character_studio_access import local_only
                if local_only(method,path):
                    return await self.app(scope,receive,send)
            # Studio uses the existing reviewed-video handlers. LocalAccess and the
            # original CSRF, account, revision and one-shot approval checks still apply.
            if method == 'POST' and (path in {'/publishing/unified/local-draft',
                    '/publishing/unified/review', '/publishing/calendar'}
                    or re.fullmatch(r'/publishing/unified/[1-9][0-9]*/execute', path)):
                return await self.app(scope, receive, send)
            if method in {'GET', 'POST'} and re.fullmatch(r'/api/trend/runs/[a-f0-9]{32}/remaining-scenes', path):
                return await self.app(scope, receive, send)
            if method == 'GET' and path == '/api/trend/art-styles':
                return await self.app(scope, receive, send)
            if ((method == 'GET' and self.PRECISION_READ.fullmatch(path))
                    or (method == 'POST' and self.PRECISION_LOCAL_WRITE.fullmatch(path))):
                # LocalAccess remains inside: session, Origin, CSRF and ownership
                # are checked normally. No headers can enable paid availability.
                local_scope = {**scope, 'newsflow.precision_paid_available': False}
                return await self.app(local_scope, receive, send)
            if method == 'POST' and (path == '/video-ai-settings/models' or self.FEED_CHANGE.fullmatch(path)):
                # Local model registration only. Official pricing can make an
                # external request and retains its separate execution boundary.
                headers = {k.lower(): v for k, v in scope.get('headers', [])}
                body = b''
                valid = headers.get(b'content-type', b'').split(b';')[0] == b'application/x-www-form-urlencoded'
                while valid:
                    message = await receive()
                    if message['type'] != 'http.request':
                        valid = False
                        break
                    body += message.get('body', b'')
                    if len(body) > 65536:
                        valid = False
                        break
                    if not message.get('more_body'):
                        break
                try:
                    fields = parse_qs(body.decode('utf8'), keep_blank_values=True)
                    valid = valid and (fields.get('pricing_mode', ['manual']) == ['manual'] if path == '/video-ai-settings/models' else fields.get('action') in ([a] for a in ('edit','design_edit','retitle','pause','resume','recover','regenerate')))
                except UnicodeError:
                    valid = False
                if not valid:
                    await send({'type': 'http.response.start', 'status': 403, 'headers': []})
                    return await send({'type': 'http.response.body', 'body': b'Local settings only.'})
                delivered = False
                async def replay():
                    nonlocal delivered
                    if delivered:
                        return await receive()
                    delivered = True
                    return {'type': 'http.request', 'body': body, 'more_body': False}
                return await self.app(scope, replay, send)
            if method == "POST" and re.fullmatch(r"/news/script-repair/[1-9][0-9]*/proof", path):
                return await self.app(scope, receive, send)
            if method == "GET" and re.fullmatch(r"/news/script-repair/(?:list|[1-9][0-9]*)", path):
                return await self.app(scope, receive, send)
            if path == '/news/curation/request-review' and method in {'GET','POST'}:
                return await self.app(scope, receive, send)
            cover = r"/api/studio/video-covers/(?:news-[1-9][0-9]{0,17}|(?:character|studio)-[0-9a-f]{32})"
            if ((method in {"GET","POST"} and re.fullmatch(cover, path))
                    or (method == "GET" and re.fullmatch(cover+r"/cover-[0-9a-f]{64}\.jpg",path))):
                return await self.app(scope,receive,send)
            local_settings = method == 'POST' and (self.CHARACTER_SETTINGS.fullmatch(path)
                                                  or self.SCHEDULE_CHARACTER_RECOVERY.fullmatch(path)
                                                  or self.SCHEDULE_COMMAND.fullmatch(path)
                                                  or self.IMAGE_MOTION.fullmatch(path)
                                                  or self.IMAGE_VIDEO_CREATE.fullmatch(path)
                                                  or self.FEED_VIDEO_LOCAL.fullmatch(path)
                                                  or self.CURATION_REVIEW.fullmatch(path)
                                                  or self.CHARACTER_VISIBILITY.fullmatch(path)
                                                  or self.CHARACTER_REUSE.fullmatch(path)
                                                  or self.CHARACTER_RENDER.fullmatch(path)
                                                  or self.CHARACTER_RECOVER.fullmatch(path)
                                                  or path in {'/api/studio/characters/library','/api/studio/data-location','/api/feed-image-budget','/api/trend/promotion-review'}
                                                  or path in {'/api/studio/library/remove', '/api/studio/library/restore', '/api/studio/library/purge','/api/studio/publishing/copy/save','/api/studio/publishing/copy/apply','/api/studio/publishing/copy/validate','/api/studio/publishing/copy/prepare'}
                                                  or self.CHARACTER_LOCAL_WRITE.fullmatch(path)
                                                  or self.CHARACTER_CLIP_REVIEW.fullmatch(path)
                                                  or self.FEED_REVIEW.fullmatch(path)
                                                  or self.FEED_COST.fullmatch(path) or self.FEED_DESIGN_WRITE.fullmatch(path))
            copied_media = method in {'GET', 'HEAD'} and (self.COPIED_MEDIA.fullmatch(path) or self.CHARACTER_CLIP.fullmatch(path)
                                                       or self.PUBLICATION_POSTER.fullmatch(path)
                                                       or path == '/api/studio/active-production-ids' 
                                                       or self.IMAGE_MOTION.fullmatch(path) or self.IMAGE_MOTION_FILE.fullmatch(path) or self.IMAGE_COST.fullmatch(path)
                                                       or self.IMAGE_VIDEO_READ.fullmatch(path)
                                                       or self.FEED_VIDEO_READ.fullmatch(path)
                                                       or self.CURATION_REVIEW.fullmatch(path)
                                                       or self.CHARACTER_LOCAL_READ.fullmatch(path) or self.FEED_DESIGN_READ.fullmatch(path))
            # Existing authenticated endpoint resolves only a stored source URL.
            # Its public-image TLS/DNS/robots/raster rules remain authoritative;
            # no arbitrary URL, collection, paid provider, or validation grant.
            source_preview = method == 'GET' and self.NEWS_PREVIEW.fullmatch(path)
            story_review = method == 'GET' and (self.CHARACTER_STORY_REVIEW.fullmatch(path) or self.CHARACTER_STORY_RESPONSE.fullmatch(path) or self.CHARACTER_STORY_COST.fullmatch(path))
            feed_media = method in {'GET','HEAD'} and (self.FEED_MEDIA.fullmatch(path) or self.FEED_COST.fullmatch(path))
            estimate_read = method in {'GET', 'HEAD'} and self.NEWS_VIDEO_ESTIMATE.fullmatch(path)
            scene_edit = method == 'POST' and self.NEWS_VIDEO_SCENES.fullmatch(path)
            if local_settings or copied_media or source_preview or story_review or feed_media or estimate_read or scene_edit:
                # self.app remains LocalAccess(original_app, session); inner
                # signed CSRF, Origin, ownership and file checks are unchanged.
                return await self.app(scope, receive, send)
        return await super().__call__(scope, receive, send)
