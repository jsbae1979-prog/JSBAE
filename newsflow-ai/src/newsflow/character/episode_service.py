"""Profile-backed episode orchestration. External work is explicit and journaled."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from contextvars import copy_context
from copy import deepcopy
from datetime import datetime, timedelta
from decimal import Decimal
from threading import Event
from uuid import uuid4
import hashlib
import json
import re

from .schema import CharacterError, clean_topic
from .precision_causal import POLICY as CAUSAL_POLICY, reviewed as clip_reviewed
from .compose import digest, run
from .episode_story import EpisodeScript, script_instruction, script_input, prompts, validate_episode
from .episode_policy import job_story_format, load_story_format
from .higgsfield_client import amount, reference_bytes, SceneNotSent
from newsflow.video.ai.higgsfield import _NotSent
from .kling import check, snapshot, normalize_reference, generation_reference
from newsflow.intelligence.provider import Options
from newsflow.video.ai.clips import probe_clip, FORMAT_WHITELIST
from newsflow.video.engine import FFmpegAdapter
from newsflow.video_models.catalog import CATALOG


def fp(value):
    from .service import fingerprint
    return fingerprint(value)


def now():
    from .service import now as current
    return current()


def dump(story):
    return story.model_dump(by_alias=True)


def script_provider(model):
    from newsflow.intelligence.api_providers import API_MODELS
    found = [p for p in ('claude_api', 'openai') if model in API_MODELS.get(p, ())]
    if len(found) != 1:
        raise CharacterError('provider')
    return found[0]


class EpisodeFlow:
    def __init__(self, owner):
        self.owner = owner

    def create(self, topic, episode_limit, *, reference, settings, request_id, profile=None, reference_asset='', direct_video=False, direct_extension=False, image_draft_id=None, background_music=False, music_prompt=''):
        reference_only = profile is None
        if image_draft_id is not None and (not ((type(image_draft_id) is int and image_draft_id > 0) or (isinstance(image_draft_id, str) and re.fullmatch(r'feed:[1-9][0-9]*:[1-3]:(?:attempt|design):[1-9][0-9]*', image_draft_id))) or not direct_video or not reference_only):
            raise CharacterError('reference')
        if reference_only:
            from .reference_character import reference_snapshot
            profile = reference_snapshot(reference, reference_asset, generic_image=image_draft_id is not None)
        elif not isinstance(profile, dict) or not profile.get('id') or reference_asset:
            raise CharacterError('reference')
        image_topic = clean_topic(topic, 2000) if type(image_draft_id) is int else None
        topic = image_topic[:60].strip() if image_topic else clean_topic(topic, 150)
        if not re.fullmatch(r'[a-f0-9]{32}', request_id or ''):
            raise CharacterError('blocked')
        frozen = snapshot(settings)
        chosen = check(frozen)
        model = CATALOG.model(chosen['video_model'])
        if not model or not model['reference_image'] or '9:16' not in model['aspect_ratios']:
            raise CharacterError('provider')
        if chosen['output_quality'] != '1080p':
            raise CharacterError('media')
        per = amount(episode_limit)
        raw = normalize_reference(reference)
        reference_hash = hashlib.sha256(raw).hexdigest()
        from .registry import CharacterProfile, PROFILE_ID, ASSET_ID
        if ((not reference_only and not PROFILE_ID.fullmatch(profile['id'])) or not ASSET_ID.fullmatch(profile.get('asset', ''))
                or profile['asset'][7:-4] != hashlib.sha256(reference).hexdigest()):
            raise CharacterError('reference')
        validated = CharacterProfile.model_validate({k: profile[k] for k in CharacterProfile.model_fields if k in profile})
        profile = {**validated.model_dump(), **{k: deepcopy(profile[k]) for k in
                   ('id', 'revision', 'asset', 'reference_image') if k in profile},
                   **({'snapshot_kind': 'image_generic'} if image_draft_id is not None else {})}
        if background_music:
            if not image_topic or chosen['sound'] != 'on' or not model['audio']['native']:
                raise CharacterError('media')
            profile['background_music'] = True
            if music_prompt:
                profile['image_music_prompt'] = clean_topic(music_prompt, 300)
        if image_topic:
            profile['image_motion_topic'] = image_topic
        identity = fp([topic, reference_hash, frozen, str(per), profile]+
                      (['direct_topic_v1',bool(direct_extension)] if direct_video else [])+
                      (['image_draft', image_draft_id] if image_draft_id is not None else []))
        plan = planned_direct = None
        if not image_topic and chosen['sound'] == 'on':
            from .reaction_audio import wants_quiet
            if not wants_quiet(topic):
                profile['audible_reactions'] = True
        if direct_video:
            if image_topic:
                # Freeze the direction for new work without changing replay identity for older requests.
                profile['image_motion_version'] = 8
                # Old V8 jobs have a quoted, fixed timeline. Only new work uses model timing.
                profile['image_motion_timing'] = 'natural'
                from .image_caption import draft_caption
                profile['image_caption'] = draft_caption(self.owner.sessions, image_draft_id)
            from .direct_video import make_plan, prompts as direct_prompts
            plan=make_plan(topic,chosen['duration'],model,allow_continuation=direct_extension)
            planned_direct=direct_prompts(plan,chosen,profile)
        s = self.owner
        with s.lock():
            for existing in s.listing():
                if existing.get('studio_request_id') == request_id:
                    if existing.get('studio_body_hash') != identity:
                        raise CharacterError('blocked')
                    return existing['id'], False
            identifier = uuid4().hex
            folder = s.folder(identifier)
            folder.mkdir()
            (folder / 'reference.png').write_bytes(raw)
            job = {'id': identifier, 'automation_version': 1, 'created_at': now().isoformat(),
                   'state': 'needs_script', 'topic': topic, 'character': profile, 'character_id': profile['id'],
                   'model': chosen['video_model'], 'claude_model': chosen['script_model'],
                   'script_provider': script_provider(chosen['script_model']), 'script': None,
                   'reference_sha256': reference_hash, 'episode_limit': str(per), 'day_limit': str(per),
                   'duration': chosen['duration'], 'events': [], 'scenes': [], 'reported_billed_usd': None,
                   'made_for_kids': False, 'studio_selection': frozen,
                   'studio_request_id': request_id, 'studio_body_hash': identity}
            if not direct_video:
                # Frozen per job, so a later setting change keeps this job's script valid.
                job['story_format'] = load_story_format()
                if job['story_format'] and job['story_format']['short_scenes'] and model.get('continuation_param'):
                    job['continuity_policy'] = 'single_incident_v3'
            if reference_only:job['character_reference_mode']='image_topic'
            if image_draft_id is not None:job['image_draft_id']=image_draft_id
            if direct_video:
                job.update(direct_video=True,direct_extension=direct_extension,state='script_review',script=dump(plan),
                    prompts=planned_direct,text_provider_calls=0)
                job['script_hash']=fp(job['script']);job['plan_hash']=s.plan_hash(job)
            s.save(job)
            return identifier, True

    def validate(self, job, value):
        if job.get('precision'):
            from .precision_video import validate
            return validate(job,value)
        chosen = check(job['studio_selection'])
        model = CATALOG.model(chosen['video_model'])
        if not model:
            raise CharacterError('provider')
        if job.get('direct_video'):
            from .direct_video import validate_plan
            return validate_plan(value,job['duration'],model,job['topic'],allow_continuation=job.get('direct_extension',False))
        from .scene_identity import resolve_scene_identity
        value = resolve_scene_identity(value, job['character'])
        return validate_episode(value, job['duration'], model, chosen['sound'] == 'on', job_story_format(job))

    def write(self, identifier, *, consent=False, review_token='', review_consent=False, cost_token='', cost_consent=False):
        s = self.owner
        s.consent(consent)
        with s.lock():
            job = s.read(identifier)
            attempt = job.get('script_attempts', 0) + 1
            if job['state'] != 'needs_script' and not (
                job['state'] == 'script_failed' and job.get('response_received') is True and attempt <= 3
            ):
                raise CharacterError('blocked')
            authoring = getattr(s, 'authoring', None)
            if authoring is None:
                raise CharacterError('provider')
            review_options = {}
            if cost_token or cost_consent:
                from .story_cost import StoryCostRequest
                cost_review=StoryCostRequest(s,identifier,cost_token,cost_consent)
                cost_review.context()
                review_options['cost_review']=cost_review
            if review_token or review_consent:
                from .story_review import StoryReviewRequest
                review = StoryReviewRequest(s, identifier, review_token, review_consent)
                review.context()  # Only a new episode with no previous dispatched story.
                review_options['story_review'] = review
            chosen = check(job['studio_selection'])
            payload = script_input(job['character'], job['topic'], job['duration'],
                                   CATALOG.model(chosen['video_model']), chosen['sound'] == 'on',
                                   [j['topic'] for j in s.listing() if j.get('character_id') == job['character_id']
                                    and j['id'] != identifier][:5], job_story_format(job), job.get('continuity_policy'))
            if job.get('scheduled_story_plan'):
                from .duration_plan import DurationPlan
                plan=DurationPlan.model_validate(job['scheduled_story_plan'])
                if plan.duration_seconds != job['duration']: raise CharacterError('blocked')
                payload['story_plan']=plan.model_dump()
            from .episode_story import bounded_validation_feedback, validation_feedback
            if attempt > 1:
                payload['validation_feedback'] = bounded_validation_feedback(job.get('script_validation_feedback', [])) or [
                    {'field': ['script'], 'type': 'invalid_value'}]
            remaining = amount(job['episode_limit']) - self.text_exposure(job)
            if not cost_token and remaining <= 0:
                raise CharacterError('budget')
            sequence = job.get('script_request_sequence', job.get('script_attempts', 0)) + 1
            job.update(state='writing', script_attempts=attempt, script_request_sequence=sequence,
                       response_received=False)
            s.save(job)  # An interrupted request cannot be automatically replayed.
            try:
                candidate = authoring.generate(script_instruction(job_story_format(job), job.get('continuity_policy')), payload, EpisodeScript,
                    Options(model=chosen['script_model'], max_tokens=4000, timeout=300),
                    provider=job['script_provider'], request_id=f'episode:{identifier}:script:{sequence}',
                    consent=True, kind='script', max_reserved_usd=None if cost_token else str(remaining), **review_options)
                story = self.validate(job, candidate)
            except Exception as error:
                from .episode_recovery import save_candidate
                save_candidate(s,job,authoring,attempt)
                self.record_text_cost(job, authoring, attempt)
                preflight = getattr(authoring, 'last_failure', None)
                not_dispatched = isinstance(preflight, dict) and preflight.get('dispatched') is False
                job.update(state='needs_script' if not_dispatched else 'script_failed',
                           response_received=bool(getattr(authoring, 'response_received', False)))
                if not_dispatched:
                    # Keep a unique request sequence but do not count a local refusal as a paid attempt.
                    job['script_attempts'] = attempt - 1
                feedback = validation_feedback(error) or bounded_validation_feedback(
                    preflight.get('validation_feedback', []) if isinstance(preflight, dict) else [])
                if not not_dispatched and job['response_received'] and feedback:
                    job['script_validation_feedback'] = feedback
                    job.setdefault('script_validation_history', []).append({'attempt': attempt, 'feedback': feedback})
                job['script_failure'] = {'failure_stage': 'preflight' if not_dispatched else 'schema',
                    'message': '설정·한도를 확인한 뒤 다시 요청하세요. 자동 실행하지 않습니다.' if not_dispatched else
                               '대본 형식·길이를 확인하세요. 자동 재생성하지 않습니다.'}
                if any(row.get('type') in {'duration','scene_count','edited_duration'} for row in feedback):
                    job['script_failure']['failure_stage']='timing'
                if not_dispatched:
                    from .story_response import bounded_preflight_reason
                    job['script_failure'].update(dispatched=False,
                        preflight_reason=bounded_preflight_reason(preflight.get('reason')))
                elif not job['response_received']:
                    from .story_response import bounded_request_reason
                    job['script_failure'] = {'failure_stage':'request',
                        'request_reason':bounded_request_reason((preflight or {}).get('reason'))}
                    details = (preflight or {}).get('http')
                    if isinstance(details, dict):
                        from newsflow.intelligence.provider import _safe_http_diagnostics, bounded_error_message
                        summary = bounded_error_message(details.get('error_message'))
                        if summary is not None: job['script_failure']['error_message'] = summary
                        job['script_failure'].update(_safe_http_diagnostics(**{key:details.get(key) for key in
                            ('http_status','error_type','request_issue','request_fields','diagnostic_ref')}))
                elif isinstance(preflight, dict) and preflight.get('reason') in {'envelope','json'}:
                    job['script_failure']['failure_stage'] = preflight['reason']
                s.save(job)
                raise CharacterError('provider') from None
            from .episode_recovery import save_candidate
            save_candidate(s,job,authoring,attempt)
            self.record_text_cost(job, authoring, attempt)
            job.update(state='script_review', script=dump(story), response_received=True)
            job.pop('script_validation_feedback', None)
            job.pop('script_failure', None)
            try:
                job['prompts'] = prompts(story, chosen, job['character'], job_story_format(job), job.get('continuity_policy'))
                job.pop('prompt_validation_error', None)
            except CharacterError:
                # Preserve the paid, valid script and reservation for a local edit.
                # Prompt assembly failure must not lose the result or trigger another AI call.
                job['prompts'] = []
                job['prompt_validation_error'] = True
            job['plan_hash'] = s.plan_hash(job)
            job['script_hash'] = fp(job['script'])
            s.save(job)
            (s.folder(identifier) / 'script.json').write_text(json.dumps(job['script'], ensure_ascii=False, indent=2), encoding='utf8')

    @staticmethod
    def record_text_cost(job, authoring, attempt):
        value = getattr(authoring, 'last_reserved_usd', None)
        if value is None:
            value = getattr(authoring, 'last_estimated_usd', None)
        if value is not None and Decimal(value) != 0:
            job.setdefault('text_reservations', []).append({'attempt': attempt, 'usd': str(amount(value)),
                'basis': 'reserved_ceiling_not_actual_bill'})

    @staticmethod
    def text_exposure(job):
        return sum((amount(r['usd']) for r in job.get('text_reservations', [])), Decimal(0))

    def edit(self, identifier, script, expected_hash):
        s = self.owner
        with s.lock():
            job = s.read(identifier)
            if job.get('precision') or job.get('direct_video') or job['state'] not in {'script_review', 'quoted'} or job.get('quote_approvals') or expected_hash != fp(job['script']):
                raise CharacterError('blocked')
            story = self.validate(job, script)
            if job.get('scenes'):
                job.setdefault('quote_history', []).append({'scenes': deepcopy(job['scenes']), 'at': now().isoformat()})
            job.update(script=dump(story),
                       prompts=prompts(story, check(job['studio_selection']), job['character'], job_story_format(job), job.get('continuity_policy')),
                       scenes=[], state='script_review')
            job.pop('prompt_validation_error', None)
            for key in ('script_approval', 'quote_hash', 'quote_total_usd', 'quoted_at', 'quote_key_id'):
                job.pop(key, None)
            job['script_hash'] = fp(job['script'])
            job['plan_hash'] = s.plan_hash(job)
            s.save(job)
            (s.folder(identifier) / 'script.json').write_text(json.dumps(job['script'], ensure_ascii=False, indent=2), encoding='utf8')

    def prepare(self, identifier, *, consent=False, script_reviewed=False):
        s = self.owner
        s.consent(consent)
        from newsflow.scheduler.character_authority import automated_script_authority
        scheduled_run = automated_script_authority(identifier)
        if scheduled_run is None:
            s.consent(script_reviewed)
        with s.lock():
            job = s.read(identifier)
            from .service import quote_settings_editable
            renewing = bool(job.get('precision') and job['state'] == 'quoted'
                            and quote_settings_editable(job))
            if job['state'] != 'script_review' and not renewing:
                raise CharacterError('blocked')
            story = self.validate(job, job['script'])
            chosen = check(job['studio_selection'])
            if job.get('precision'):
                planned = job['prompts']
            elif job.get('direct_video'):
                from .direct_video import prompts as direct_prompts
                planned=direct_prompts(story,chosen,job['character'])
            else:planned = prompts(story, chosen, job['character'], job_story_format(job), job.get('continuity_policy'))
            folder = s.folder(identifier)
            if digest(folder / 'reference.png') != job['reference_sha256']:
                raise CharacterError('reference')
            if renewing:
                # Explicit quote renewal preserves the frozen plan and old evidence.
                archived = {key: deepcopy(job[key]) for key in (
                    'state', 'plan_hash', 'prompts', 'scenes', 'quote_total_usd',
                    'quoted_at', 'quote_key_id', 'quote_hash', 'script_approval') if key in job}
                archived['archived_at'] = now().isoformat()
                job.setdefault('quote_history', []).append(archived)
                for key in ('quote_total_usd', 'quoted_at', 'quote_key_id', 'quote_hash'):
                    job.pop(key, None)
                job['scenes'] = []
            job['state'] = 'preparing'
            s.save(job)
            phase = 'connection'
            try:
                video = s.video_for(job)
                public = None
                if not job.get('precision'):
                    phase = 'image_upload'
                    path = generation_reference(folder, chosen)
                    public = video.upload_reference(path)
                scenes = []
                for row in planned:
                    if job.get('precision'):
                        phase = 'image_upload'
                        from .precision_video import reference_path
                        public = video.upload_reference(reference_path(s,job,row['position']))
                    phase = 'quote'
                    payload = video.payload(row['prompt'], row['seconds'], public)
                    if row['continuity'] == 'continue':
                        payload = self.with_start(job, payload, public)
                    price = str(amount(video.estimate(payload)))
                    scenes.append({**row, 'payload': payload, 'quote_usd': price, 'state': 'not_submitted',
                                   'attempt': 1, 'idempotency_key': f'{identifier}-s{row["position"]}-t1',
                                   'quoted_reference': public})
                job['script_approval'] = {'at': now().isoformat(), 'sha256': fp(job['script']),
                                          'plan_hash': job['plan_hash']}
                if scheduled_run is not None:
                    job['script_approval'].update(source='scheduled_automatic', run_id=scheduled_run,
                                                  human_reviewed=False)
                job.update(scenes=scenes, quote_total_usd=str(sum(amount(x['quote_usd']) for x in scenes)),
                           quoted_at=now().isoformat(), quote_key_id=hashlib.sha256(video.credential().encode()).hexdigest(),
                           state='quoted')
                job['quote_hash'] = fp([job['plan_hash'], scenes, job['quoted_at'], job['quote_key_id']])
                s.save(job)
                (folder / 'script.json').write_text(json.dumps({'script': job['script'], 'approval': job['script_approval']},
                    ensure_ascii=False, indent=2), encoding='utf8')
            except Exception as exc:
                job['state'] = 'prepare_failed'
                from .kling import QuoteFormatError
                diagnostics = getattr(exc, 'safe_diagnostics', {})
                status = diagnostics.get('http_status') if isinstance(diagnostics, dict) else None
                allowed = {'unsupported_response', 'video_ai_key_missing', 'video_ai_auth_failed',
                           'video_ai_credits', 'video_ai_bad_input', 'video_ai_bad_model',
                           'video_ai_rate_limited', 'video_ai_unavailable', 'video_ai_bad_response'}
                reason = (diagnostics.get('quote_reason') or diagnostics.get('error_code')
                          if isinstance(diagnostics, dict) else None)
                if reason not in allowed:
                    reason = getattr(exc, 'code', None)
                job['prepare_failure'] = {'phase': phase,
                    **({'reason': reason} if reason in allowed else {}),
                    **({'quote_shape': diagnostics['quote_shape']} if isinstance(exc, QuoteFormatError)
                       and isinstance(diagnostics, dict) and isinstance(diagnostics.get('quote_shape'), dict) else {}),
                    **({'http_status': status} if type(status) is int and 100 <= status <= 599 else {})}
                s.save(job)
                raise CharacterError('provider') from None

    def with_start(self, job, payload, url):
        from newsflow.video.ai.download import safe_url
        model = CATALOG.model(job['model'])
        field = model.get('continuation_param') if model else None
        if not field:
            raise CharacterError('provider')
        return {**payload, field: safe_url(url)}

    def submit(self, identifier, *, consent=False, quote_hash='', cost_confirmation_only=False):
        s = self.owner
        s.consent(consent)
        with s.lock():
            job = s.read(identifier)
            if job['state'] != 'quoted':
                raise CharacterError('blocked')
            from .quote_review import quote_review
            review = quote_review(job, now())
            if quote_hash != job.get('quote_hash') or review['quoteStatus'] == 'changed':
                raise CharacterError('quote_changed')
            if review['quoteStatus'] == 'expired':
                raise CharacterError('quote_expired')
            if (review['quoteStatus'] != 'ready' or
                hashlib.sha256(s.video_for(job).credential().encode()).hexdigest() != job['quote_key_id'] or
                job.get('script_approval', {}).get('sha256') != fp(job['script'])):
                raise CharacterError('quote_changed')
            self.validate(job, job['script'])
            if not cost_confirmation_only and amount(job['quote_total_usd']) + self.text_exposure(job) > amount(job['episode_limit']):
                raise CharacterError('budget')
            job['quote_approvals'] = [{'usd': job['quote_total_usd'], 'scope': 'initial', 'at': now().isoformat()}]
            job['approved_plan_hash'] = job['plan_hash']
            if cost_confirmation_only:
                job['explicit_video_approval'] = {'quote_hash':quote_hash,'plan_hash':job['plan_hash'],
                    'usd':job['quote_total_usd'],'key_id':job['quote_key_id']}
            for scene in job['scenes']:
                scene['approved_template_hash'] = fp(scene['payload'])
                scene['state'] = 'waiting_dependency' if scene['continuity'] == 'continue' else 'ready'
                if job.get('continuity_policy') == CAUSAL_POLICY and scene['position'] > 1 and scene['continuity'] == 'cut':
                    scene['state'] = 'waiting_review'
            job['state'] = 'generating'
            s.save(job)
            self.dispatch(job)

    def dispatch(self, job):
        """Only already approved cuts/dependencies. No retry, even on HTTP timeout."""
        s = self.owner
        if job.get('approved_plan_hash') != job['plan_hash']:
            raise CharacterError('blocked')
        ready = [row for row in job['scenes'] if row['state'] == 'ready']
        for row in ready:
            row.update(state='submitting', submitted_at=now().isoformat())
        s.save(job)  # Persist all intents before any concurrent POST.
        failure = False
        with ThreadPoolExecutor(max_workers=min(20, max(1, len(ready)))) as pool:
            futures = {pool.submit(copy_context().run, s.video_for(job).submit_scene, row['payload'], row['idempotency_key']): row for row in ready}
            for future in as_completed(futures):
                row = futures[future]
                try:
                    row.update(handle=future.result(), state='submitted')
                except _NotSent as error:
                    row['state'] = 'not_sent'
                    row['submit_diagnostics'] = {'stage': 'pre_submit', 'dispatched': False,
                        'error_code': error.reason if isinstance(error, SceneNotSent) else 'transport_not_sent'}
                    failure = True
                except Exception:
                    row['state'] = 'unknown'
                    failure = True
                s.save(job)
        if failure:
            unknown = any(row['state'] == 'unknown' for row in job['scenes'])
            job['state'] = 'submission_unknown' if unknown else 'submission_not_sent'
            s.save(job)
            raise CharacterError('blocked' if unknown else 'not_sent')

    def last_frame(self, job, parent):
        s = self.owner
        folder = s.folder(job['id'])
        clip = folder / parent['file']
        if parent['state'] != 'downloaded' or digest(clip) != parent['sha256']:
            raise CharacterError('media')
        frames = folder / 'frames'
        if frames.is_symlink() or frames.is_junction():
            raise CharacterError('reference')
        frames.mkdir(exist_ok=True)
        output = frames / f'scene-{parent["position"]}-t{parent["attempt"]}-last.png'
        if output.exists():
            if output.is_symlink() or output.is_junction() or digest(output) != parent.get('last_frame_sha256'):
                raise CharacterError('media')
        else:
            binary = str(FFmpegAdapter.executable('ffmpeg', s.ffmpeg))
            # Direct and new story continuity use the actual final decoded frame. Decode only
            # the final second, reverse that bounded tail and take its first frame.
            exact_end = job.get('direct_video') or job.get('continuity_policy') in {'single_incident_v2', 'single_incident_v3', 'precision-continuity-v2', CAUSAL_POLICY}
            tail = ['-sseof', '-1'] if exact_end else ['-sseof', '-0.1']
            filters = ['-vf', 'reverse'] if exact_end else []
            run([binary, '-nostdin', '-n', '-v', 'error', '-protocol_whitelist', 'file',
                 '-format_whitelist', FORMAT_WHITELIST, *tail, '-i', str(clip.resolve()),
                 *filters, '-frames:v', '1', '-update', '1', str(output.resolve())], folder)
            reference_bytes(output)
            parent['last_frame_sha256'] = digest(output)
            s.save(job)
        return output

    def check(self, identifier, *, consent=False):
        s = self.owner
        s.consent(consent)
        with s.lock():
            job = s.read(identifier)
            # A check can submit dependent scenes. A cancelled scheduled run must
            # not be restarted merely because its old project is opened in the UI.
            from sqlalchemy import select
            from newsflow.db.models import ScheduledRun
            cancelled = None
            if s.sessions is not None:
                with s.sessions() as session:
                    cancelled = session.scalar(select(ScheduledRun.id).where(
                        ScheduledRun.status == 'cancelled',
                        ScheduledRun.options['character_workflow']['artifacts']['create']['job_id'].as_string() == identifier,
                    ).limit(1))
            if cancelled is not None:
                raise CharacterError('blocked')
            if job['state'] not in {'generating', 'scene_review', 'submission_unknown', 'status_or_download_failed'}:
                raise CharacterError('blocked')
            video = s.video_for(job)
            folder = s.folder(identifier)
            for row in job['scenes']:
                if row['state'] == 'downloaded':
                    if digest(folder / row['file']) != row['sha256']:
                        raise CharacterError('media')
                    continue
                if row['state'] not in {'submitted', 'downloading'}:
                    continue
                try:
                    result = video.check(row['handle'])
                    from .status_diagnostics import diagnostic, private_inputs
                    row['status_diagnostics'] = diagnostic(result, result.state, now().isoformat(), private_inputs(job))
                    if result.state in {'failed', 'nsfw', 'canceled'}:
                        row.update(state=result.state, finished_at=now().isoformat())
                        s.save(job)
                    elif result.state == 'completed':
                        filename = f'scene-{row["position"]}.mp4' if row['attempt'] == 1 else f'scene-{row["position"]}-t{row["attempt"]}.mp4'
                        path = folder / filename
                        row['state'] = 'downloading'
                        row['download_expected'] = {'request_id': row['handle']['request_id'], 'seconds': row['seconds']}
                        s.save(job)
                        if path.exists():
                            if path.is_symlink() or path.is_junction() or not path.is_file():
                                raise CharacterError('media')
                            current_hash = digest(path)
                            if row.get('download_sha256') != current_hash:
                                receipt = row.get('partial_download_receipt', {})
                                if (receipt.get('request_id') != row['handle']['request_id']
                                        or receipt.get('sha256') != current_hash
                                        or receipt.get('bytes') != path.stat().st_size):
                                    raise CharacterError('media')  # Foreign/unowned bytes are never replaced.
                                archived = folder / f'partial-s{row["position"]}-t{row["attempt"]}-{uuid4().hex}.mp4'
                                path.rename(archived)  # Preserve the owned failed transfer, never delete it.
                                row.setdefault('partial_downloads', []).append({**receipt, 'file': archived.name})
                                row.pop('partial_download_receipt', None)
                                row.pop('download_sha256', None)
                                s.save(job)
                        if not path.exists():
                            try:
                                video.fetch(result, path, Event())
                            except Exception:
                                if path.is_file() and not path.is_symlink() and not path.is_junction():
                                    row['partial_download_receipt'] = {
                                        'request_id': row['handle']['request_id'],
                                        'sha256': digest(path), 'bytes': path.stat().st_size}
                                raise
                        row['download_sha256'] = digest(path)
                        s.save(job)
                        info = probe_clip(path, s.ffprobe)
                        if info['duration'] < row['seconds'] - .2:
                            raise CharacterError('media')
                        row.update(state='downloaded', file=path.name, sha256=digest(path), media=info,
                                   finished_at=now().isoformat())
                        s.save(job)
                except Exception:
                    job['state'] = 'status_or_download_failed'
                    s.save(job)
                    raise CharacterError('provider') from None
            uncertain = any(r['state'] in {'unknown', 'submitting'} for r in job['scenes'])
            # Keep observing accepted receipts after a failure, but do not spend
            # on new continuations or replay any failed/unsent scene.
            stopped = any(r['state'] in {'failed', 'nsfw', 'canceled', 'not_sent',
                'dependency_failed', 'dependency_quote_changed'} for r in job['scenes'])
            if not uncertain and not stopped:
                for row in job['scenes']:
                    if job.get('continuity_policy') == CAUSAL_POLICY and row['state'] in {'waiting_dependency','waiting_review'}:
                        if not clip_reviewed(job['scenes'][row['position']-2]):
                            continue
                    if row['state'] == 'waiting_review' and job.get('continuity_policy') == CAUSAL_POLICY:
                        if fp(row['payload']) != row['approved_template_hash']:
                            raise CharacterError('blocked')
                        row['state']='preparing_cut';s.save(job)
                        try:
                            price=amount(video.estimate(row['payload']))
                            if price > amount(row['quote_usd']):
                                row['state']='dependency_quote_changed'
                                raise CharacterError('budget')
                            row.update(state='ready',execution_quote_usd=str(price));s.save(job)
                        except Exception:
                            if row['state']=='preparing_cut':row['state']='dependency_failed'
                            job['state']='scene_review';s.save(job)
                            raise CharacterError('provider') from None
                    if row['state'] != 'waiting_dependency':
                        continue
                    parent = job['scenes'][row['from'] - 1]
                    if parent['state'] != 'downloaded':
                        continue
                    if fp(row['payload']) != row['approved_template_hash']:
                        raise CharacterError('blocked')
                    context_hash = None
                    if job.get('direct_video'):
                        from .direct_video import verify_continuation
                        context_hash = verify_continuation(job, row, parent)
                    # Context/prompt was quoted up front. Only the verified frame changes.
                    frame = self.last_frame(job, parent)
                    row['state'] = 'preparing_dependency'
                    s.save(job)
                    try:
                        public = video.upload_reference(frame)
                        payload = self.with_start(job, row['payload'], public)
                        quote = amount(video.estimate(payload))
                        if quote > amount(row['quote_usd']):
                            row['state'] = 'dependency_quote_changed'
                            job['state'] = 'scene_review'
                            s.save(job)
                            raise CharacterError('budget')
                        row.update(payload=payload, state='ready', dependency={
                            'position': parent['position'], 'attempt': parent['attempt'],
                            'clip_sha256': parent['sha256'], 'frame_sha256': digest(frame)},
                            execution_quote_usd=str(quote))
                        if context_hash is not None:
                            row['continuation_context_sha256'] = context_hash
                        s.save(job)
                    except Exception:
                        if row['state'] == 'preparing_dependency':
                            row['state'] = 'dependency_failed'
                            job['state'] = 'scene_review'
                            s.save(job)
                        raise CharacterError('provider') from None
                self.dispatch(job)
            states = {r['state'] for r in job['scenes']}
            job['state'] = ('clips_review' if states == {'downloaded'} else 'submission_unknown' if uncertain else
                            'scene_review' if states & {'failed', 'nsfw', 'canceled', 'dependency_failed', 'dependency_quote_changed'} else 'generating')
            if job.get('continuity_policy') == CAUSAL_POLICY and not states & {'submitted','downloading','unknown','submitting'} and states & {'waiting_dependency','waiting_review'}:
                job['state']='scene_review'
            s.save(job)

    def update_settings(self, identifier, settings, episode_limit):
        if self.owner.read(identifier).get('precision'): raise CharacterError('blocked')
        s = self.owner
        frozen = snapshot(settings)
        with s.lock():
            job = s.read(identifier)
            if job['state'] not in {'script_review', 'quoted'} or job.get('quote_approvals'):
                raise CharacterError('blocked')
            old = check(job['studio_selection'])
            if any(settings[key] != old[key] for key in ('duration','script_model','video_model')):
                raise CharacterError('retime')  # A different target requires a newly generated script.
            candidate = {**job, 'studio_selection': frozen}
            script = deepcopy(job['script'])
            if settings['sound'] == 'off':
                for scene in script['scenes']:
                    scene['sound'] = ''  # Explicit off ignores generation-stage ambience, never calls the author again.
            story = self.validate(candidate, script)
            job.setdefault('quote_history', []).append({k: deepcopy(job[k]) for k in
                ('scenes', 'quote_hash', 'quote_total_usd', 'quoted_at') if k in job})
            job.update(studio_selection=frozen, model=settings['video_model'], episode_limit=str(amount(episode_limit)),
                       script=dump(story), script_hash=fp(dump(story)),
                       prompts=prompts(story, settings, job['character'], job_story_format(job), job.get('continuity_policy')),
                       state='script_review', scenes=[])
            for key in ('script_approval', 'quote_hash', 'quote_total_usd', 'quoted_at', 'quote_key_id'):
                job.pop(key, None)
            job['plan_hash'] = s.plan_hash(job)
            s.save(job)
            (s.folder(identifier) / 'script.json').write_text(json.dumps(job['script'], ensure_ascii=False, indent=2), encoding='utf8')
