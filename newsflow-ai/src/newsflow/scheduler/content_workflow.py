"""Durable stage coordination for scheduled content; adapters own actual services.

This module neither starts schedules nor accesses credentials or publishes posts. A
caller must supply an already-authorized run, a scoped adapter and an existing
ScheduledRun row. Any stage that might have been dispatched is never replayed.
"""
from __future__ import annotations

from copy import deepcopy
from contextvars import ContextVar
import json
from decimal import Decimal, InvalidOperation
from typing import Protocol
from uuid import UUID, uuid5

from newsflow.db.models import ScheduledRun, utcnow


STAGES = {
    "news_images": ("collect", "analyze", "prepare_images", "image_1", "image_2", "image_3", "drafts"),
    "news_shorts": ("collect", "analyze", "script", "prepare_video", "video", "wait_video", "drafts"),
    "trend_shorts": ("discover", "script", "prepare_video", "video", "wait_video", "drafts"),
}
PAID = frozenset({"analyze", "image_1", "image_2", "image_3", "script", "video", "reference_analysis", "reference_audio", "scene_directions", "creative_ideas", "candidate_drafts", "candidate_review", "timed_review"})
PLATFORMS = frozenset({"instagram", "youtube", "tiktok"})


def stages_for(flow: dict) -> tuple[str, ...]:
    stages = STAGES[flow['mode']]
    if flow['mode'] == 'trend_shorts':
        if flow.get('restyle_source'):
            return ('script', 'scene_directions', 'prepare_video', 'narration_audio', *stages[3:])
        reference = (*(['reference_audio'] if flow.get('reference_audio_enabled') is True else []),
                     *(['reference_analysis'] if flow.get('reference_analysis_enabled') is True else []))
        return ('discover', *reference, *(['creative_ideas'] if flow.get('creative_candidates_enabled') is True else []),
                *(['candidate_drafts', 'candidate_review'] if flow.get('independent_review_enabled') is True else []), 'script',
                *(['scene_directions'] if flow.get('image_first_enabled') is True else []),
                'prepare_video', *(['narration_audio'] if flow.get('audio_first_enabled') is True else []),
                *(['timed_review'] if flow.get('timed_review_enabled') else []), *stages[3:])
    return stages


class WorkflowError(ValueError):
    pass


REPAIR_STAGES = {'reference_analysis', 'creative_ideas', 'candidate_drafts', 'candidate_review', 'timed_review'}
AUTHORING_STAGES = REPAIR_STAGES | {'script', 'scene_directions'}
active_trend_run = ContextVar('active_trend_run', default=None)


class AuthoringNotSent(Exception):
    """The author explicitly reports a local refusal before transport."""


def reviewed_prior_ids(session, row, policy, rows):
    from newsflow.intelligence.api_settings import _unknown_fingerprint
    from newsflow.db.models import AppSetting
    review = session.get(AppSetting, 'trend.prior:' + row.id)
    if not review:
        return set()
    grant = json.loads(review.value)
    flow = row.options['content_workflow']
    if (grant['video_id'] != policy.get('reference_video_id') or grant['limit'] != policy['limit']
            or grant['provider'] != policy['analysis_provider'] or grant['model'] != policy['analysis_model']
            or grant['held'] != flow.get('prior_exposure') or amount(flow['reserved']) < amount(grant['held'])):
        return set()
    return {r.id for r in rows if r.status == 'unknown' and r.finished_at and not r.test_only
            and r.provider == grant['provider'] and r.model == grant['model']
            and r.reserved_usd == grant['held'] and _unknown_fingerprint(r) == grant['fingerprint']}


def visual_review_request_id(run_id):
    return uuid5(UUID(run_id), 'generated-visual-review').hex


def completed_other_trend_requests(session, current_id, rows):
    """Match finished, uncertain receipts to a different completed production."""
    from sqlalchemy import select
    candidates = {r.request_id: r.id for r in rows if r.kind == 'script' and r.status == 'unknown'
                  and r.finished_at and not r.test_only}
    if not candidates:
        return set()
    owners = session.scalars(select(ScheduledRun.id).where(
        ScheduledRun.id != current_id, ScheduledRun.status == 'completed',
        ScheduledRun.options['content_workflow']['mode'].as_string() == 'trend_shorts',
        ScheduledRun.options['content_workflow']['state'].as_string() == 'completed'))
    matched = set()
    for owner in owners:
        try:
            UUID(owner)
        except (ValueError, TypeError):
            continue
        ids = {authoring_request_id(owner, stage) for stage in AUTHORING_STAGES}
        ids.add(visual_review_request_id(owner))
        for stage in REPAIR_STAGES:
            original = authoring_request_id(owner, stage)
            ids.add(uuid5(UUID(original), 'schema-correction-1').hex)
        ids.add(uuid5(UUID(authoring_request_id(owner, 'timed_review')), 'user-approved-timed-review-1').hex)
        matched.update(candidates[key] for key in ids & candidates.keys())
    return matched


def scoped_authoring_run(session, request_id, provider, model, kind):
    from newsflow.db.models import ProductionSchedule
    run_id = active_trend_run.get()
    if not run_id or kind != 'script':
        return None
    run = session.get(ScheduledRun, run_id)
    if not run or run.status != 'running':
        return None
    policy = validate_authorization(session.get(ProductionSchedule, run.schedule_id), run)
    flow = run.options['content_workflow']
    stage = stages_for(flow)[flow['stage']]
    if (policy['mode'] != 'trend_shorts' or provider != policy['analysis_provider'] or model != policy['analysis_model']
            or amount(flow['reserved']) > amount(policy['limit'])):
        return None
    if stage == 'wait_video':
        artifacts = flow['artifacts']
        video = artifacts.get('video', {})
        reserve = artifacts.get('prepare_video', {}).get('visual_review_reserve_usd', '0')
        from newsflow.trend.scene_inspection import request_key
        prepared = artifacts.get('prepare_video', {})
        valid_id = request_id == visual_review_request_id(run_id)
        if prepared.get('scene_inspection_version') == 1:
            from newsflow.db.models import AppSetting
            phases = ('opening','result','detail') if prepared.get('motion_detail_enabled') is True else ('opening','result')
            valid_id = (request_id in {request_key(run_id, phase, pos, attempt)
                        for phase in phases for pos in range(len(prepared['image_reserves']))
                        for attempt in ((0,1,2,3) if pos == 0 and (prepared.get('landmark_revision') or prepared.get('prop_prompt_corrected')) else
                                        (0,1,2) if pos == 0 and (prepared.get('opening_layout_replanned') or
                                                                 prepared.get('recheck_cast_prop')) else (0,1))} and session.get(AppSetting,'trend.check:'+request_id) is not None)
            if not valid_id and session.get(AppSetting, 'trend.check:'+request_id):
                from newsflow.trend.opening_layout import inspection_attempt
                saved = session.get(AppSetting, 'trend.keyframes:'+run_id)
                frames = json.loads(saved.value) if saved else {}
                source = artifacts.get('narration_audio') or artifacts.get('scene_directions') or {}
                if source.get('plan_hash') and frames.get('plan_hash') == source['plan_hash']:
                    valid_id = any(
                        frame.get('direction_refinement') and frame.get('position') == pos
                        and request_id in {request_key(run_id, phase, pos, inspection_attempt(frame)) for phase in phases}
                        for pos, frame in enumerate(frames['scenes']) if pos < len(prepared['image_reserves']))
        if (flow['state'] != 'ready' or not valid_id
                or video.get('image_first_run_id') != run_id or not 0 < amount(reserve) <= amount(flow['reserved'])):
            return None
    elif (stage not in AUTHORING_STAGES or flow['state'] != 'inflight'
          or flow['request_id'] != request_id or stage_request_id(run_id, stage, flow) != request_id):
        return None
    return run, policy


def scoped_prior_ids(session, rows, request_id, provider, model, kind):
    scope = scoped_authoring_run(session, request_id, provider, model, kind)
    if not scope:
        return set()
    run, policy = scope
    return reviewed_prior_ids(session, run, policy, rows) | completed_other_trend_requests(session, run.id, rows)


def resume_reviewed_reference(sessions, *, run_id, video_id, limit, prior_run_id, prior_request, held, consent):
    """Carry one other production's acknowledged maximum into this production's budget."""
    from sqlalchemy import select
    from newsflow.db.models import APIRequestReservation, AppSetting, ProductionSchedule
    from newsflow.intelligence.api_settings import _unknown_fingerprint
    from newsflow.trend.transcription_ledger import estimate
    with sessions.begin() as session:
        session.connection().exec_driver_sql('BEGIN IMMEDIATE')
        row = session.get(ScheduledRun, run_id)
        prior = session.get(ScheduledRun, prior_run_id)
        if consent is not True or not row or not prior or run_id == prior_run_id or prior.status != 'completed':
            raise WorkflowError('승인한 두 작품의 기록을 확인하세요.')
        policy = validate_authorization(session.get(ProductionSchedule, row.schedule_id), row)
        flow = deepcopy(row.options['content_workflow'])
        original = authoring_request_id(run_id, 'reference_analysis')
        previous = session.scalar(select(APIRequestReservation).where(APIRequestReservation.request_id == prior_request))
        if (policy['mode'] != 'trend_shorts' or policy.get('reference_video_id') != video_id
                or amount(policy['limit']) != amount(limit) or flow.get('pending_repair')
                or set(flow['artifacts']) != {'discover','reference_audio'}
                or flow['artifacts']['reference_audio'].get('video_id') != video_id
                or stages_for(flow)[flow['stage']] != 'reference_analysis' or flow.get('request_id') != original
                or not ((row.status == 'interrupted' and flow['state'] == 'unknown')
                        or (row.status in ('running', 'interrupted') and flow.get('waiting_author') and flow['state'] == 'ready'))
                or prior_request != authoring_request_id(prior_run_id, 'timed_review')
                or not previous or previous.status != 'unknown' or not previous.finished_at or previous.test_only
                or previous.kind != 'script' or previous.provider != policy['analysis_provider']
                or previous.model != policy['analysis_model'] or amount(previous.reserved_usd) != amount(held)
                or session.scalar(select(APIRequestReservation.id).where(APIRequestReservation.request_id == original))
                or session.get(AppSetting, 'trend.prior:' + run_id)):
            raise WorkflowError('전송·비용·작품 상태가 달라 재개할 수 없습니다.')
        # Discovery is free. Only the bounded transcription can have been sent so far.
        audio = estimate(Decimal(240))
        if not audio <= amount(flow['reserved']) or audio + amount(held) >= amount(limit):
            raise WorkflowError('보관할 비용이 승인 범위와 다릅니다.')
        grant = {'video_id':video_id, 'limit':policy['limit'], 'provider':previous.provider, 'model':previous.model,
                 'prior_run_id':prior_run_id, 'fingerprint':_unknown_fingerprint(previous), 'held':previous.reserved_usd}
        session.add(AppSetting(key='trend.prior:'+run_id, value=json.dumps(grant)))
        flow.update(state='ready', prior_exposure=previous.reserved_usd, reserved=str(audio + amount(held)))
        flow.pop('waiting_author', None)
        row.options = {**row.options, 'content_workflow':flow}
        row.status, row.message = 'dispatching', '확보한 음성과 화면으로 참조 분석을 이어갑니다.'
        row.updated_at, row.revision = utcnow(), row.revision + 1


def authoring_request_id(run_id, stage, repair=None):
    origin = uuid5(UUID(run_id), stage).hex
    if repair is None:
        return origin
    if stage not in REPAIR_STAGES or repair.get('stage') != stage or repair.get('original') != origin:
        raise WorkflowError('AI 교정 작업의 원래 요청을 확인하세요.')
    return uuid5(UUID(origin), 'schema-correction-1').hex


def stage_request_id(run_id, stage, flow):
    approval = flow.get('approved_timed_retry') if stage == 'timed_review' else None
    if approval is None:
        return authoring_request_id(run_id, stage, flow.get('pending_repair'))
    original = authoring_request_id(run_id, stage)
    if (flow.get('pending_repair') or approval['original'] != original
            or approval['measured_plan'] != flow['artifacts']['narration_audio']['plan_hash']):
        raise WorkflowError('승인한 연출 재검사 대상이 다릅니다.')
    return uuid5(UUID(original), 'user-approved-timed-review-1').hex


def approved_review_prior(session, grant, request_id, operation, rows, provider, model, upper, tokens):
    """Match a one-time consent to the exact prior unknown and the new directed request."""
    from newsflow.db.models import ProductionSchedule
    from newsflow.intelligence.api_settings import _unknown_fingerprint
    from newsflow.trend.timed_direction_review import TOKENS
    run = session.get(ScheduledRun, grant['run_id'])
    policy = validate_authorization(session.get(ProductionSchedule, run.schedule_id), run)
    flow = run.options['content_workflow']
    approval = flow['approved_timed_retry']
    prior = next((row for row in rows if row.request_id == approval['original']), None)
    if (not prior or prior.kind != 'script' or prior.test_only or prior.status != 'unknown'
            or prior.finished_at is None or _unknown_fingerprint(prior) != grant['fingerprint']
            or run.status != 'running' or flow['state'] != 'inflight'
            or stages_for(flow)[flow['stage']] != 'timed_review' or not policy.get('timed_review_enabled')
            or request_id != flow['request_id'] or request_id != stage_request_id(run.id, 'timed_review', flow)
            or provider != prior.provider or model != prior.model or model != policy['analysis_model']
            or operation['key'] != grant['operation_key'] or tokens != TOKENS
            or upper > amount(approval['max_usd']) or amount(flow['reserved']) > amount(flow['limit'])):
        raise WorkflowError('승인한 연출 검사와 원래 요청 또는 비용이 다릅니다.')
    return prior


class ConfirmedAuthoringFailure(Exception):
    """A provider response was received but could not be used."""
    def __init__(self, reason, feedback=None, candidate=None):
        self.reason = reason if reason in {'schema', 'json', 'content', 'response', 'output_limit'} else 'response'
        # Authoring emits a bounded list of field paths and error codes only.
        self.feedback = deepcopy(feedback) if isinstance(feedback, list) else []
        self.candidate = None
        if isinstance(candidate, dict) and len(json.dumps(candidate, ensure_ascii=False).encode()) <= 65536:
            self.candidate = candidate
        super().__init__(self.reason)


class Adapter(Protocol):
    def quote(self, stage: str, context: dict) -> str: ...
    def execute(self, stage: str, context: dict, request_id: str) -> dict: ...
    def poll_video(self, context: dict) -> dict: ...


def amount(value: object) -> Decimal:
    if not isinstance(value, str) or len(value) > 24:
        raise WorkflowError("금액을 확인하세요.")
    try:
        number = Decimal(value)
    except InvalidOperation:
        raise WorkflowError("금액을 확인하세요.") from None
    if not number.is_finite() or number < 0 or number > Decimal("10000"):
        raise WorkflowError("금액을 확인하세요.")
    return number


def make_options(mode: str, platforms: list[str], limit: str, *, authorized: bool,
                 reference_analysis_enabled: bool = False, reference_audio_enabled: bool = False,
                 image_first_enabled: bool = False, audio_first_enabled: bool = False,
                 creative_candidates_enabled: bool = False, independent_review_enabled: bool = False) -> dict:
    if authorized is not True or mode not in STAGES:
        raise WorkflowError("자동 제작 범위를 확인하세요.")
    if not isinstance(platforms, list) or not platforms or any(p not in PLATFORMS for p in platforms):
        raise WorkflowError("게시 초안을 만들 플랫폼을 선택하세요.")
    ceiling = amount(limit)
    if ceiling <= 0:
        raise WorkflowError("작업당 한도를 확인하세요.")
    if type(reference_analysis_enabled) is not bool or (reference_analysis_enabled and mode != 'trend_shorts'):
        raise WorkflowError('참고 영상 분석 설정을 확인하세요.')
    if type(reference_audio_enabled) is not bool or (reference_audio_enabled and not reference_analysis_enabled):
        raise WorkflowError('참고 영상 음성 전사 설정을 확인하세요.')
    if type(image_first_enabled) is not bool or (image_first_enabled and mode != 'trend_shorts'):
        raise WorkflowError('장면 이미지 제작 설정을 확인하세요.')
    if type(audio_first_enabled) is not bool or (audio_first_enabled and not image_first_enabled):
        raise WorkflowError('음성 우선 제작 설정을 확인하세요.')
    if (type(creative_candidates_enabled) is not bool
            or creative_candidates_enabled and not (reference_analysis_enabled and reference_audio_enabled)):
        raise WorkflowError('참고 영상 기획 설정을 확인하세요.')
    if type(independent_review_enabled) is not bool or (independent_review_enabled and not creative_candidates_enabled):
        raise WorkflowError('독립 대본 평가 설정을 확인하세요.')
    result = {"version": 1, "mode": mode, "platforms": sorted(set(platforms)),
              "limit": str(ceiling), "reserved": "0", "stage": 0, "state": "ready", "artifacts": {}}
    if reference_analysis_enabled:
        result['reference_analysis_enabled'] = True
    if reference_audio_enabled:
        result['reference_audio_enabled'] = True
    if image_first_enabled:
        result['image_first_enabled'] = True
    if audio_first_enabled:
        result['audio_first_enabled'] = True
    if creative_candidates_enabled:
        result['creative_candidates_enabled'] = True
    if independent_review_enabled:
        result['independent_review_enabled'] = True
    return result


def validate_authorization(schedule, run):
    """Require the exact saved user authorization, not arbitrary run JSON."""
    if schedule is None or schedule.status not in {'active', 'finished'}:
        raise WorkflowError('활성 예약을 확인하세요.')
    policy = (schedule.options or {}).get('content_authorization')
    saved = (run.options or {}).get('content_authorization')
    flow = (run.options or {}).get('content_workflow')
    if not isinstance(policy, dict) or policy != saved or not isinstance(flow, dict):
        raise WorkflowError('예약 동의를 확인하세요.')
    if (type(flow.get('timed_review_enabled', False)) is not bool
            or flow.get('timed_review_enabled', False) is not policy.get('timed_review_enabled', False)
            or (flow.get('timed_review_enabled') and not (flow.get('audio_first_enabled') and flow.get('independent_review_enabled')))):
        raise WorkflowError('실측 음성·장면 검토 설정을 확인하세요.')
    if (type(flow.get('auto_authoring_repair', False)) is not bool
            or flow.get('auto_authoring_repair', False) is not policy.get('auto_authoring_repair', False)
            or (flow.get('auto_authoring_repair') and not policy.get('independent_review_enabled'))):
        raise WorkflowError('AI 자동 교정 설정을 확인하세요.')
    if (flow.get('reference_analysis_enabled', False) != policy.get('reference_analysis_enabled', False)
            or type(flow.get('reference_analysis_enabled', False)) is not bool):
        raise WorkflowError('참고 영상 분석 설정을 확인하세요.')
    if (flow.get('reference_audio_enabled', False) != policy.get('reference_audio_enabled', False)
            or type(flow.get('reference_audio_enabled', False)) is not bool
            or (flow.get('reference_audio_enabled') is True and flow.get('reference_analysis_enabled') is not True)):
        raise WorkflowError('참고 영상 음성 전사 설정을 확인하세요.')
    if (flow.get('image_first_enabled', False) != policy.get('image_first_enabled', False)
            or type(flow.get('image_first_enabled', False)) is not bool
            or (flow.get('image_first_enabled') is True and policy.get('mode') != 'trend_shorts')):
        raise WorkflowError('장면 이미지 제작 설정을 확인하세요.')
    if (flow.get('audio_first_enabled', False) != policy.get('audio_first_enabled', False)
            or type(flow.get('audio_first_enabled', False)) is not bool
            or (flow.get('audio_first_enabled') is True and policy.get('image_first_enabled') is not True)):
        raise WorkflowError('음성 우선 제작 설정을 확인하세요.')
    if (flow.get('creative_candidates_enabled', False) != policy.get('creative_candidates_enabled', False)
            or type(flow.get('creative_candidates_enabled', False)) is not bool
            or (flow.get('creative_candidates_enabled') is True and
                (policy.get('reference_analysis_enabled') is not True or policy.get('reference_audio_enabled') is not True))):
        raise WorkflowError('참고 영상 기획 설정을 확인하세요.')
    if (flow.get('independent_review_enabled', False) != policy.get('independent_review_enabled', False)
            or type(flow.get('independent_review_enabled', False)) is not bool
            or (flow.get('independent_review_enabled') is True and policy.get('creative_candidates_enabled') is not True)):
        raise WorkflowError('독립 대본 평가 설정을 확인하세요.')
    platforms = policy.get('platforms')
    mode = policy.get('mode')
    if mode == 'news_images':
        from newsflow.creation.catalog import validate as validate_selection
        try:
            selection = validate_selection('image', policy.get('image_selection'))
        except Exception:
            raise WorkflowError('예약된 이미지 모델을 확인하세요.') from None
        if policy.get('image_provider') != 'openai' or selection != policy.get('image_selection'):
            raise WorkflowError('예약된 이미지 모델을 확인하세요.')
    elif mode in {'news_shorts', 'trend_shorts'}:
        import re
        voice_allowed = (policy.get('voice') == 'elevenlabs' or
                         mode == 'trend_shorts' and policy.get('narration_enabled') is False
                         and policy.get('voice') == 'offline-silence')
        if (policy.get('video_provider') != 'higgsfield' or not voice_allowed
                or not isinstance(policy.get('video_model'), str)
                or not re.fullmatch(r'[a-z0-9][a-z0-9._-]{0,40}(/[a-z0-9][a-z0-9._-]{0,40}){1,6}',policy['video_model'])):
            raise WorkflowError('예약된 영상 모델과 음성을 확인하세요.')
        if mode == 'trend_shorts':
            if flow.get('restyle_source') != policy.get('restyle_source'):
                raise WorkflowError('원본 쇼츠 정보가 일치하지 않습니다.')
            topic = policy.get('topic')
            if (not isinstance(topic, str) or not 1 <= len(topic.strip()) <= 120
                    or type(policy.get('youtube_account_id')) is not int or policy['youtube_account_id'] < 1):
                raise WorkflowError('예약된 트렌드 주제를 확인하세요.')
            reference_id = policy.get('reference_video_id', '')
            if not isinstance(reference_id, str) or (reference_id and not re.fullmatch(r'[A-Za-z0-9_-]{11}', reference_id)):
                raise WorkflowError('선택한 참고 영상을 확인하세요.')
            if policy.get('image_first_enabled') is True:
                from newsflow.creation.catalog import validate as validate_selection
                try:
                    selection = validate_selection('image', policy.get('image_selection'))
                except Exception:
                    raise WorkflowError('예약된 장면 이미지 모델을 확인하세요.') from None
                if selection != policy.get('image_selection'):
                    raise WorkflowError('예약된 장면 이미지 모델을 확인하세요.')
                from newsflow.video_models.catalog import CATALOG
                image_video_model = CATALOG.model(policy.get('image_first_video_model'))
                if (not image_video_model or image_video_model.get('enabled') is not True
                        or image_video_model.get('reference_image') is not True
                        or '9:16' not in image_video_model.get('aspect_ratios', [])):
                    raise WorkflowError('예약된 이미지 기반 영상 모델을 확인하세요.')
                from newsflow.character.kling import check as checked_video_settings
                try:
                    fixed_settings = checked_video_settings(policy.get('image_first_video_settings'))
                except Exception:
                    raise WorkflowError('예약된 이미지 기반 영상 설정을 확인하세요.') from None
                if fixed_settings['video_model'] != image_video_model['id']:
                    raise WorkflowError('예약된 이미지 기반 영상 모델과 설정이 다릅니다.')
    else:
        raise WorkflowError('예약된 콘텐츠 종류를 확인하세요.')
    if (policy.get('version') != 1 or policy.get('authorized') is not True or
            flow.get('mode') != mode or
            policy.get('analysis_provider') not in {'openai', 'claude_api'} or
            not isinstance(policy.get('analysis_model'), str) or not 1 <= len(policy['analysis_model']) <= 160 or
            any(ord(c) < 32 for c in policy['analysis_model']) or
            not isinstance(platforms, list) or not platforms or
            any(p not in PLATFORMS for p in platforms) or sorted(set(platforms)) != flow.get('platforms') or
            amount(policy.get('limit')) <= 0 or amount(policy['limit']) != amount(flow.get('limit'))):
        raise WorkflowError('예약된 공급사와 작업 범위를 확인하세요.')
    return deepcopy(policy)


class ContentWorkflow:
    def __init__(self, sessions, adapter: Adapter):
        self.sessions, self.adapter = sessions, adapter

    def _read(self, run_id: str) -> dict:
        with self.sessions() as session:
            row = session.get(ScheduledRun, run_id)
            if not row or not isinstance(row.options, dict) or not isinstance(row.options.get("content_workflow"), dict):
                raise WorkflowError("예약 제작 기록을 확인하세요.")
            return deepcopy(row.options["content_workflow"])

    def allocate_completed_analysis(self, run_id):
        """Move only verified, unused source-analysis allowances into this run's video envelope."""
        from sqlalchemy import select
        from newsflow.db.models import APIRequestReservation, AppSetting, ProductionSchedule
        from newsflow.intelligence.api_settings import APIBudgetService
        with self.sessions.begin() as session:
            session.connection().exec_driver_sql('BEGIN IMMEDIATE')
            run = session.get(ScheduledRun,run_id)
            policy = validate_authorization(session.get(ProductionSchedule,run.schedule_id),run)
            flow = deepcopy(run.options['content_workflow'])
            artifacts = flow['artifacts']
            if (run.status not in {'interrupted','running'} or flow['mode'] != 'trend_shorts'
                    or flow['state'] != 'ready' or stages_for(flow)[flow['stage']] != 'wait_video'
                    or not flow.get('image_first_enabled') or flow.get('analysis_settlement')
                    or not artifacts.get('narration_audio') or not artifacts.get('creative_ideas')):
                return False
            video = artifacts['video']
            prepared = artifacts['prepare_video']
            journal = session.get(AppSetting,'trend.videos:'+run_id)
            if not journal:
                return False
            data = json.loads(journal.value)
            if (video.get('image_first_run_id') != run_id or prepared['plan_id'] != video['plan_id']
                    or data['model'] != policy['image_first_video_model']
                    or data['plan_hash'] != artifacts['narration_audio']['plan_hash']
                    or data['limit'] != video['video_reserve_usd'] or data.get('authoring_credit_used')
                    or any(s.get('attempts') or s['state'] not in {'pending','downloaded'} for s in data['scenes'])
                    or not any(s['state']=='pending' for s in data['scenes'])):
                return False
            savings = {}
            for stage in ('reference_analysis','creative_ideas'):
                if (artifacts[stage].get('video_id') != policy.get('reference_video_id')
                        or stage in flow.get('authoring_repairs',{})):
                    return False
                identifier = authoring_request_id(run_id,stage)
                r = session.scalar(select(APIRequestReservation).where(APIRequestReservation.request_id==identifier))
                if (not r or r.status!='success' or not r.finished_at or r.test_only or r.kind!='script'
                        or r.provider!=policy['analysis_provider'] or r.model!=policy['analysis_model']
                        or r.estimated_usd is None or any(type(r.usage.get(k)) is not int or r.usage[k]<0
                            for k in ('prompt_tokens','completion_tokens','search_calls'))
                        or APIBudgetService._cost(r.usage,r.prices) != amount(r.estimated_usd)
                        or APIBudgetService._cost(r.bounds,r.prices) != amount(r.reserved_usd)):
                    return False
                savings[identifier] = str(max(Decimal(0),amount(r.reserved_usd)-amount(r.estimated_usd)))
            credit = sum(map(amount,savings.values()))
            reserved = amount(flow['reserved'])
            if (not credit or reserved > amount(policy['limit'])
                    or amount(prepared['total']) + credit + amount(flow.get('prior_exposure','0')) > reserved):
                return False
            flow['analysis_settlement'] = savings
            data['limit'] = video['video_reserve_usd'] = prepared['video_reserve_usd'] = str(amount(data['limit'])+credit)
            prepared['total'] = str(amount(prepared['total'])+credit)
            journal.value = json.dumps(data)
            run.options = {**run.options,'content_workflow':flow}
            if run.status=='interrupted':
                run.status='dispatching'
            run.updated_at,run.revision = utcnow(),run.revision+1
            run.message = '완료한 분석의 사용량을 정산해 남은 장면을 진행합니다.'
            return True

    def recover_saved_candidate_review(self, run_id):
        """Revalidate the exact first response against the saved candidates, without a provider call."""
        from sqlalchemy import select
        from newsflow.db.models import APIRequestReservation, ProductionSchedule
        from newsflow.trend.creative_pipeline import SelectedScriptReview, select_reviewed_candidate
        with self.sessions.begin() as session:
            session.connection().exec_driver_sql('BEGIN IMMEDIATE')
            row = session.get(ScheduledRun, run_id)
            policy = validate_authorization(session.get(ProductionSchedule, row.schedule_id), row)
            flow = deepcopy(row.options['content_workflow'])
            repair = flow.get('pending_repair') or {}
            if (row.status not in {'running','failed'} or flow['state'] != 'authoring_failed'
                    or stages_for(flow)[flow['stage']] != 'candidate_review'
                    or policy.get('independent_review_enabled') is not True or repair.get('stage') != 'candidate_review'
                    or not isinstance(repair.get('candidate'),dict)
                    or flow.get('request_id') != stage_request_id(run_id, 'candidate_review', flow)):
                return False
            attempts = {repair['original'],flow['request_id']}
            receipts = list(session.scalars(select(APIRequestReservation).where(APIRequestReservation.request_id.in_(attempts))))
            if len(receipts) != 2 or any(r.status != 'failed' or not r.finished_at or r.test_only
                    or r.provider != policy['analysis_provider'] or r.model != policy['analysis_model']
                    or r.kind != 'script' for r in receipts):
                return False
            draft = flow['artifacts']['candidate_drafts']
            if draft['video_id'] != flow['artifacts']['creative_ideas']['video_id']:
                return False
            try:
                review = SelectedScriptReview.model_validate(repair['candidate'])
                select_reviewed_candidate(draft['candidates'],review)
            except (TypeError, ValueError):
                return False
            flow['artifacts']['candidate_review'] = {'video_id':draft['video_id'], 'review':review.model_dump(),
                'request_id':repair['original'], 'locally_revalidated':True}
            flow.setdefault('authoring_repairs',{})['candidate_review'] = {
                'original':repair['original'], 'corrected':flow['request_id'], 'used':repair['original']}
            flow.pop('pending_repair')
            flow.pop('failure',None)
            flow.update(stage=flow['stage']+1,state='ready')
            row.options = {**row.options,'content_workflow':flow}
            if row.status == 'failed':
                row.status = 'dispatching'
            row.updated_at, row.revision = utcnow(), row.revision+1
            row.message = '저장된 대본 검사 응답을 검증해 다음 단계를 진행합니다.'
            return True

    def queue_cached_narration(self, run_id, *, recheck_completed_files=False):
        """A single local-only continuation under the same voice, script and stage identity."""
        from newsflow.db.models import ProductionSchedule
        with self.sessions.begin() as session:
            session.connection().exec_driver_sql('BEGIN IMMEDIATE')
            row = session.get(ScheduledRun, run_id)
            policy = validate_authorization(session.get(ProductionSchedule, row.schedule_id), row)
            flow = deepcopy(row.options['content_workflow'])
            if (row.status not in {'running','interrupted'} or policy.get('audio_first_enabled') is not True
                    or not flow.get('artifacts',{}).get('prepare_video')
                    or (flow.get('narration_cache_only') and not (recheck_completed_files is True and row.status == 'interrupted'))
                    or flow['state'] != 'unknown' or stages_for(flow)[flow['stage']] != 'narration_audio'
                    or flow['request_id'] != authoring_request_id(run_id, 'narration_audio')):
                return False
            flow.update(state='ready',narration_cache_only=True)
            row.options = {**row.options,'content_workflow':flow}
            if row.status == 'interrupted':
                row.status = 'dispatching'
            row.updated_at, row.revision = utcnow(), row.revision+1
            row.message = '저장된 장면 음성과 자막 시점을 다시 확인합니다.'
            return True

    def recover_local_video_initialization(self, run_id: str) -> bool:
        """Resume only image-first journal setup; it never dispatches a provider."""
        from newsflow.db.models import ProductionSchedule
        with self.sessions() as session:
            run = session.get(ScheduledRun, run_id)
            schedule = session.get(ProductionSchedule, run.schedule_id) if run else None
            if not run or run.status not in {'running', 'interrupted'}:
                return False
            try:
                validate_authorization(schedule, run)
            except WorkflowError:
                return False
        flow = self._read(run_id)
        try:
            eligible = (flow.get('version') == 1 and flow.get('mode') == 'trend_shorts'
                        and flow.get('image_first_enabled') is True and flow.get('state') == 'inflight'
                        and stages_for(flow)[flow['stage']] == 'video'
                        and flow.get('request_id') == uuid5(UUID(run_id), 'video').hex
                        and amount(flow['reserved']) <= amount(flow['limit'])
                        and getattr(getattr(self.adapter, 'video', None), 'image_first_ready', False) is True)
        except (KeyError, IndexError, TypeError, ValueError):
            eligible = False
        if not eligible:
            return False
        result = self.adapter.execute('video', deepcopy(flow), flow['request_id'])
        if not isinstance(result, dict) or not result:
            raise WorkflowError('영상 작업 초기화 기록을 확인하세요.')
        self._finish(run_id, flow['request_id'], 'ready', result)
        return True

    def advance(self, run_id: str) -> str:
        # Only a prepared stage is eligible. Re-entry after a crash cannot repeat it.
        snapshot = self._read(run_id)
        if snapshot.get("version") != 1 or snapshot.get("mode") not in STAGES:
            raise WorkflowError("저장된 제작 설정을 확인하세요.")
        stages = stages_for(snapshot)
        index = snapshot.get("stage")
        if type(index) is not int or not 0 <= index <= len(stages):
            raise WorkflowError("제작 단계를 확인하세요.")
        if snapshot.get("state") != "ready" or index == len(stages):
            return str(snapshot.get("state", "unknown"))
        stage = stages[index]
        if snapshot.get('waiting_author'):
            from sqlalchemy import select
            from newsflow.db.models import APIRequestReservation, ProductionSchedule
            with self.sessions() as session:
                row = session.get(ScheduledRun, run_id)
                policy = validate_authorization(session.get(ProductionSchedule, row.schedule_id), row)
                pending = list(session.scalars(select(APIRequestReservation).where(
                    APIRequestReservation.provider == policy['analysis_provider'],
                    APIRequestReservation.status.in_(('reserved', 'unknown')))))
                reviewed = reviewed_prior_ids(session, row, policy, pending)
                if snapshot['mode'] == 'trend_shorts':
                    reviewed |= completed_other_trend_requests(session, row.id, pending)
                blocked = [r for r in pending if r.id not in reviewed]
                if any(r.status == 'unknown' and r.finished_at for r in blocked):
                    return 'author_receipt_unresolved'
                if blocked:
                    return 'waiting_author'
        context = deepcopy(snapshot)
        polled = None
        if stage == 'wait_video':
            if (snapshot['mode'] == 'trend_shorts' and snapshot.get('image_first_enabled')
                    and snapshot['artifacts'].get('creative_ideas') and not snapshot.get('analysis_settlement')
                    and self.allocate_completed_analysis(run_id)):
                return 'ready'
            polled = self.adapter.poll_video(context)
            if not isinstance(polled, dict):
                raise WorkflowError('영상 진행 상태를 확인하세요.')
            if polled.get('status') == 'running':
                return 'waiting'
            if polled.get('status') != 'success' or type(polled.get('render_id')) is not int or polled['render_id'] < 1:
                raise WorkflowError('영상 제작 결과를 확인하세요.')
        paid = stage in PAID and not (stage == 'script' and snapshot.get('independent_review_enabled') is True)
        quote = amount(self.adapter.quote(stage, context)) if paid else Decimal("0")
        if paid and quote <= 0:
            raise WorkflowError("확인된 유료 요청 한도가 없습니다.")
        if amount(snapshot["reserved"]) + quote > amount(snapshot["limit"]):
            raise WorkflowError("작업당 한도를 초과합니다.")
        if stage == 'timed_review' and snapshot.get('approved_timed_retry'):
            if quote > amount(snapshot['approved_timed_retry']['max_usd']):
                raise WorkflowError('연출 재검사 비용이 승인한 금액을 초과합니다.')
        request_id = stage_request_id(run_id, stage, snapshot)
        with self.sessions.begin() as session:
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
            row = session.get(ScheduledRun, run_id)
            current = deepcopy(row.options["content_workflow"])
            if current != snapshot:
                raise WorkflowError("작업 상태가 변경됐습니다.")
            current.update(state="inflight", request_id=request_id,
                           reserved=str(amount(current["reserved"]) + quote))
            current.pop('waiting_author', None)
            row.options = {**row.options, "content_workflow": current}
            row.updated_at, row.revision = utcnow(), row.revision + 1
        try:
            result = polled if stage == 'wait_video' else self.adapter.execute(stage, context, request_id)
            if not isinstance(result, dict) or not result or any(not isinstance(k, str) for k in result):
                raise WorkflowError("제작 결과를 확인할 수 없습니다.")
        except Exception as exc:
            from newsflow.trend.transcript import TranscriptUnavailable, TranscriptRateLimited
            if isinstance(exc, AuthoringNotSent) and stage in AUTHORING_STAGES:
                from newsflow.db.models import APIRequestReservation
                from sqlalchemy import select
                with self.sessions.begin() as session:
                    session.connection().exec_driver_sql("BEGIN IMMEDIATE")
                    row = session.get(ScheduledRun, run_id)
                    current = deepcopy(row.options['content_workflow'])
                    receipt = session.scalar(select(APIRequestReservation.id).where(
                        APIRequestReservation.request_id == request_id))
                    if (receipt is None and current['state'] == 'inflight' and current['request_id'] == request_id):
                        reason = str(exc)
                        retry = reason == 'unresolved_requests' and current.get('last_preflight_retry') != request_id
                        current.update(state='ready' if retry else 'authoring_not_sent',
                                       reserved=str(amount(current['reserved']) - quote),
                                       failure={'failure_reason': reason})
                        if retry:
                            current.update(waiting_author=True, last_preflight_retry=request_id)
                        row.options = {**row.options, 'content_workflow': current}
                        row.updated_at, row.revision = utcnow(), row.revision + 1
                        return 'waiting_author' if retry else 'authoring_not_sent'
            if stage == 'script' and snapshot.get('independent_review_enabled') is True:
                from newsflow.trend.creative_pipeline import CandidateSelectionError
                failure = 'script_review_failed' if isinstance(exc, CandidateSelectionError) else 'script_save_failed'
                self._finish(run_id, request_id, failure, None)
                return failure
            if stage in {'script', 'reference_analysis', 'scene_directions', 'creative_ideas', 'candidate_drafts', 'candidate_review', 'timed_review'} and isinstance(exc, ConfirmedAuthoringFailure):
                if stage == 'candidate_review' and not snapshot.get('timed_review_enabled') and exc.reason in {'schema', 'json', 'content'}:
                    # Only a confirmed response can use existing candidate scores.
                    # Never repeat a request whose outcome might be unknown.
                    from newsflow.trend.creative_pipeline import CandidateBundle
                    ideas = snapshot.get('artifacts', {}).get('creative_ideas') or {}
                    drafts = snapshot.get('artifacts', {}).get('candidate_drafts') or {}
                    try:
                        CandidateBundle.model_validate(drafts.get('candidates'))
                        if not ideas.get('video_id') or ideas['video_id'] != drafts.get('video_id'):
                            raise ValueError('candidate identity mismatch')
                    except (ValueError, TypeError):
                        pass
                    else:
                        return self._finish(run_id, request_id, 'ready', {
                            'video_id': ideas['video_id'], 'review': None,
                            'selection_method': 'candidate_self_scores',
                            'review_failure_reason': exc.reason, 'request_id': request_id})
                details = {'failure_reason': exc.reason}
                if exc.feedback:
                    details['validation_feedback'] = exc.feedback
                if (stage in REPAIR_STAGES and snapshot.get('auto_authoring_repair') is True
                        and not snapshot.get('pending_repair') and exc.reason in {'schema','json','output_limit'}
                        and not (stage == 'timed_review' and snapshot.get('approved_timed_retry'))):
                    if amount(snapshot['reserved']) + quote * 2 > amount(snapshot['limit']):
                        details['repair_blocked'] = 'limit'
                    elif self._prepare_repair(run_id, stage, request_id, details, exc.candidate, quote):
                        return 'ready'
                if stage == 'timed_review' and isinstance(exc.candidate, dict):
                    # Keep the returned edit for local correction when the approved call is spent.
                    details['review_candidate'] = exc.candidate
                self._finish(run_id, request_id, 'authoring_failed', details)
                if stage == 'candidate_review' and self.recover_saved_candidate_review(run_id):
                    return 'ready'
                return 'authoring_failed'
            if stage in {'reference_analysis', 'reference_audio'} and isinstance(exc, TranscriptRateLimited):
                self._finish(run_id, request_id, 'captions_rate_limited', None)
                return 'captions_rate_limited'
            if stage in {'reference_analysis', 'reference_audio'} and isinstance(exc, TranscriptUnavailable):
                self._finish(run_id, request_id, 'captions_unavailable', None)
                return 'captions_unavailable'
            if stage == 'reference_audio':
                from newsflow.trend.speech_transcription import TranscriptionError
                if isinstance(exc, TranscriptionError):
                    allowed = {'authentication', 'rate_limit', 'request', 'service', 'connection', 'response', 'visual_unavailable'}
                    reason = exc.reason if exc.reason in allowed else 'unknown'
                    self._finish(run_id, request_id, 'unknown', {'failure_reason': reason})
                    return 'unknown'
            # It may already have reached a paid provider. Do not retry or release its reservation.
            self._finish(run_id, request_id, "unknown", None)
            if stage == 'narration_audio' and self.queue_cached_narration(run_id):
                return 'ready'
            return "unknown"
        return self._finish(run_id, request_id, "ready", result)

    def _prepare_repair(self, run_id, stage, original, details, candidate, quote):
        from sqlalchemy import select
        from newsflow.db.models import APIRequestReservation, ProductionSchedule
        with self.sessions.begin() as session:
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
            row = session.get(ScheduledRun, run_id)
            policy = validate_authorization(session.get(ProductionSchedule, row.schedule_id), row)
            flow = deepcopy(row.options['content_workflow'])
            if (row.status != 'running' or policy.get('auto_authoring_repair') is not True
                    or flow.get('pending_repair') or flow['state'] != 'inflight'
                    or flow['request_id'] != original or original != authoring_request_id(run_id, stage)
                    or amount(flow['reserved']) + quote > amount(flow['limit'])):
                return False
            receipt = session.scalar(select(APIRequestReservation).where(APIRequestReservation.request_id == original))
            if (not receipt or receipt.status != 'failed' or not receipt.finished_at or receipt.test_only
                    or receipt.provider != policy['analysis_provider'] or receipt.model != policy['analysis_model']
                    or receipt.kind != 'script' or not isinstance(receipt.usage, dict)
                    or not all(type(receipt.usage.get(k)) is int and receipt.usage[k] >= 0
                               for k in ('prompt_tokens', 'completion_tokens'))):
                return False
            flow.update(state='ready', pending_repair={'stage': stage, 'original': original,
                        **details, 'candidate': candidate})
            row.options = {**row.options, 'content_workflow': flow}
            row.message = 'AI가 응답 오류를 분석하고 해당 단계만 교정합니다.'
            row.updated_at, row.revision = utcnow(), row.revision + 1
            return True

    def _finish(self, run_id: str, request_id: str, state: str, result: dict | None) -> str:
        with self.sessions.begin() as session:
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
            row = session.get(ScheduledRun, run_id)
            current = deepcopy(row.options["content_workflow"])
            if current.get("state") != "inflight" or current.get("request_id") != request_id:
                raise WorkflowError("작업 상태가 변경됐습니다.")
            if result is not None and state in {'authoring_failed', 'unknown'}:
                current['failure'] = result
            elif result is not None:
                stages = stages_for(current)
                stage = stages[current["stage"]]
                repair = current.pop('pending_repair', None)
                if repair:
                    current.setdefault('authoring_repairs', {})[stage] = {
                        'original': repair['original'], 'corrected': request_id,
                        'reason': repair['failure_reason']}
                    row.message = 'AI 교정 결과가 검증을 통과해 다음 단계를 진행합니다.'
                if stage == 'timed_review':
                    # All existing image, video and composition paths use this same plan pointer.
                    # Keep both the original measured plan receipt and the new one in the review.
                    current['artifacts']['narration_audio'] = result['plan']
                    # The initial media quote used the full remaining allowance before TTS.
                    # Deduct the actual review reservations, including a confirmed format repair.
                    production = current['artifacts']['prepare_video']
                    remaining = amount(current['limit']) - amount(current['reserved'])
                    difference = amount(production['total']) - remaining
                    production['total'] = str(remaining)
                    production['video_reserve_usd'] = str(max(Decimal('0'), amount(production['video_reserve_usd']) - difference))
                current["artifacts"][stage] = result
                current.pop('failure', None)
                current["stage"] += 1
                if current["stage"] == len(stages):
                    state = "completed"
            current["state"] = state
            row.options = {**row.options, "content_workflow": current}
            row.updated_at, row.revision = utcnow(), row.revision + 1
            return state
