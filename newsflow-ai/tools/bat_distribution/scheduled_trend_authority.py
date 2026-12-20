"""Scope a single saved trend story to its scheduled worker and provider."""
from contextlib import contextmanager
from copy import deepcopy
import json
from threading import current_thread

from newsflow.db.models import ScheduledRun, ProductionSchedule, AppSetting
from newsflow.scheduler.content_workflow import validate_authorization, amount, WorkflowError, stages_for, ConfirmedAuthoringFailure, stage_request_id
from newsflow.trend.creative_brief import make_brief, production_audio_brief
from newsflow.trend.reference import Reference
from bat_distribution.character_authoring import _REQUEST


@contextmanager
def trend_story_step(app, run_id, request_id, payload, *, stage='script'):
    scheduler = getattr(app.state, 'scheduler', None)
    if not scheduler or scheduler.thread is not current_thread() or scheduler.stop.is_set():
        raise WorkflowError('예약 실행기에서 스토리 작업을 진행하세요.')
    with app.state.sessions() as session:
        run = session.get(ScheduledRun, run_id)
        schedule = session.get(ProductionSchedule, run.schedule_id) if run else None
        if not run or run.status != 'running':
            raise WorkflowError('예약 실행 기록을 확인하세요.')
        policy = validate_authorization(schedule, run)
        flow = deepcopy(run.options['content_workflow'])
    try:
        from newsflow.character.authoring import provider_for_model
        references = [Reference(**row) for row in flow['artifacts']['discover']['references']]
        if stage in {'script', 'candidate_drafts'}:
            result = flow['artifacts'].get('reference_analysis')
            if policy.get('creative_candidates_enabled') is True:
                from newsflow.trend.creative_pipeline import candidates_payload, select_topic
                ideas = flow['artifacts']['creative_ideas']
                if (not result or ideas['video_id'] != result['video_id']
                        or ideas['video_id'] not in {row.video_id for row in references}
                        or ideas['selected_topic'] != select_topic(ideas['ideas']).model_dump()):
                    raise ValueError
                expected = candidates_payload(ideas['ideas'], result['analysis'])
            else:
                expected = make_brief(policy['topic'], references)
            if result is not None and policy.get('creative_candidates_enabled') is not True:
                from newsflow.trend.reference_analysis import ReferenceAnalysis
                if result['video_id'] not in {row.video_id for row in references}:
                    raise ValueError
                expected['reference_structure'] = ReferenceAnalysis.model_validate(result['analysis']).model_dump()
            valid_payload = payload == expected
            if stage == 'candidate_drafts':
                valid_payload = valid_payload and policy.get('independent_review_enabled') is True
        elif stage == 'candidate_review':
            from newsflow.trend.creative_pipeline import review_payload, reference_material
            audio = flow['artifacts']['reference_audio']
            ideas = flow['artifacts']['creative_ideas']
            drafts = flow['artifacts']['candidate_drafts']
            with app.state.sessions() as session:
                row = session.get(AppSetting, 'trend.transcript:' + audio['transcript_request_id'])
                saved = json.loads(row.value) if row else {}
            valid_payload = (policy.get('independent_review_enabled') is True and len(references) == 1
                and audio['video_id'] == ideas['video_id'] == drafts['video_id'] == references[0].video_id == saved.get('video_id')
                and payload == review_payload(saved.get('video_id'), reference_material(saved, flow['artifacts'].get('reference_analysis', {})),
                                             ideas['ideas'], drafts['candidates']))
        elif stage == 'creative_ideas':
            from newsflow.trend.creative_pipeline import ideas_payload, reference_material
            audio = flow['artifacts']['reference_audio']
            analysis = flow['artifacts']['reference_analysis']
            with app.state.sessions() as session:
                row = session.get(AppSetting, 'trend.transcript:' + audio['transcript_request_id'])
                saved = json.loads(row.value) if row else {}
            valid_payload = (policy.get('creative_candidates_enabled') is True and len(references) == 1
                and audio['video_id'] == analysis['video_id'] == references[0].video_id == saved.get('video_id')
                and payload == ideas_payload(saved.get('video_id'), reference_material(saved, analysis), analysis['analysis'],
                                             make_brief(policy['topic'], references)['topic']))
        elif stage == 'reference_analysis':
            previous_visual = (flow.get('artifacts', {}).get('reference_audio') or {}).get('visual_summary')
            visual_only = (flow.get('artifacts', {}).get('reference_audio') or {}).get('evidence_source') == 'visual_only'
            expected_keys = {'video_id', 'evidence_source' if visual_only else 'transcript'} | ({'visual_summary'} if previous_visual is not None else set())
            if isinstance(payload, dict) and 'visual_image_sha256' in payload:
                expected_keys.add('visual_image_sha256')
            valid_payload = (flow.get('reference_analysis_enabled') is True and len(references) == 1
                             and isinstance(payload, dict) and set(payload) == expected_keys
                             and payload['video_id'] == references[0].video_id
                             and ((policy.get('reference_audio_enabled') is True and payload.get('evidence_source') == 'visual_only'
                                   and 'visual_image_sha256' in payload) if visual_only else
                                  isinstance(payload['transcript'], str) and 1 <= len(payload['transcript']) <= 20000))
            if valid_payload and previous_visual is not None:
                from newsflow.trend.reference_analysis import valid_visual_summary
                valid_payload = valid_visual_summary(previous_visual) and payload.get('visual_summary') == previous_visual
            if valid_payload and 'visual_image_sha256' in payload:
                image_sha = payload['visual_image_sha256']
                prior_sha = (flow['artifacts'].get('reference_audio') or {}).get('visual_image_sha256')
                valid_payload = (previous_visual is not None and isinstance(image_sha,str)
                                 and len(image_sha) == 64 and image_sha == prior_sha)
            if valid_payload and flow.get('reference_audio_enabled') is True:
                audio = flow['artifacts']['reference_audio']
                with app.state.sessions() as session:
                    row = session.get(AppSetting, 'trend.transcript:' + audio['transcript_request_id'])
                    saved = json.loads(row.value) if row else {}
                valid_payload = (audio['video_id'] == references[0].video_id
                                 and saved.get('video_id') == references[0].video_id
                                 and ((saved.get('source') == 'visual_only' and saved.get('visual_summary') == previous_visual
                                       and saved.get('visual_image_sha256') == payload['visual_image_sha256'])
                                      if visual_only else saved.get('text') == payload['transcript']))
        elif stage == 'timed_review':
            from newsflow.trend.storage import TrendStorage
            from newsflow.trend.timed_direction_review import review_input
            source = flow['artifacts']['narration_audio']
            plan = TrendStorage(app.state.sessions, policy['analysis_provider']).load_scene_plan(
                source['draft_id'], request_id=source['request_id'], expected_hash=source['plan_hash'])
            valid_payload = (policy.get('timed_review_enabled') is True
                             and source['draft_id'] == flow['artifacts']['script']['draft_id']
                             and payload == review_input(plan, source['cues'], flow.get('approved_timed_retry')))
        elif stage == 'scene_directions':
            from newsflow.trend.storage import TrendStorage
            draft_id = flow['artifacts']['script']['draft_id']
            valid_payload = (policy.get('image_first_enabled') is True
                             and payload == {'story': TrendStorage(app.state.sessions,
                                 policy['analysis_provider']).load_story(draft_id)})
        else:
            valid_payload = False
        repair = flow.get('pending_repair')
        valid = (policy['mode'] == 'trend_shorts' and flow['state'] == 'inflight'
                 and stages_for(flow)[flow['stage']] == stage
                 and (repair is None or policy.get('auto_authoring_repair') is True)
                 and request_id == stage_request_id(run_id, stage, flow) == flow['request_id']
                 and provider_for_model(policy['analysis_model']) == policy['analysis_provider']
                 and valid_payload and amount(flow['reserved']) <= amount(flow['limit']))
    except (IndexError, KeyError, TypeError, ValueError):
        valid = False
    if not valid:
        raise WorkflowError('예약된 스토리 입력을 확인하세요.')
    owner = app.state.character._character_authoring_connection
    action = {'timed_review':'trend_timed_review', 'reference_analysis': 'trend_reference_analysis', 'scene_directions': 'trend_scene_directions',
              'creative_ideas': 'trend_creative_ideas', 'candidate_drafts': 'trend_story_candidates',
              'candidate_review': 'trend_candidate_review'}.get(stage, 'trend_story_candidates' if policy.get('creative_candidates_enabled') is True else 'trend_story')
    production_payload = production_audio_brief(payload, stage=stage,
                                                narration_enabled=policy.get('narration_enabled') is not False)
    if flow.get('editorial_brief') and stage in {'candidate_drafts', 'candidate_review'}:
        from newsflow.trend.editorial_recovery import EditorialBrief
        brief = EditorialBrief.model_validate(flow['editorial_brief'])
        production_payload = {**production_payload, 'selected_topic': brief.subject()}
    if policy.get('art_style') and stage in {'script', 'candidate_drafts', 'scene_directions'}:
        from newsflow.trend.storage import ART_STYLES
        production_payload = {**production_payload, 'requested_rendering_style': ART_STYLES[policy['art_style']][1]}
    context = {'owner': owner, 'action': action, 'model': policy['analysis_model'],
               'request_id': request_id, 'payload': deepcopy(production_payload), 'limit': policy['limit']}
    if repair is not None:
        context['authoring_repair'] = repair
    if stage == 'reference_analysis' and 'visual_image_sha256' in payload:
        context['visual_image_sha256'] = payload['visual_image_sha256']
    from newsflow.scheduler.content_workflow import active_trend_run
    run_token = active_trend_run.set(run_id)
    token = _REQUEST.set(context)
    try:
        yield production_payload
    finally:
        _REQUEST.reset(token)
        active_trend_run.reset(run_token)


class ScopedTrendAuthor:
    def __init__(self, app, run_id):
        self.app, self.run_id = app, run_id

    def generate(self, instruction, payload, schema, options, **kwargs):
        from newsflow.trend.reference_analysis import INSTRUCTION as ANALYSIS_INSTRUCTION, ReferenceAnalysis
        from newsflow.trend.keyframe_plan import DIRECTION_INSTRUCTION, KeyframeDirections
        from newsflow.trend.creative_pipeline import (IDEAS_INSTRUCTION, CreativeIdeas, DRAFTS_INSTRUCTION,
                                                       REVIEW_INSTRUCTION, CandidatePair, SelectedScriptReview)
        from newsflow.trend.timed_direction_review import INSTRUCTION as TIMED, TimedReview
        stage = ('timed_review' if instruction == TIMED and schema is TimedReview else
                 'reference_analysis' if instruction == ANALYSIS_INSTRUCTION and schema is ReferenceAnalysis else
                 'creative_ideas' if instruction == IDEAS_INSTRUCTION and schema is CreativeIdeas else
                 'candidate_drafts' if instruction == DRAFTS_INSTRUCTION and schema is CandidatePair else
                 'candidate_review' if instruction == REVIEW_INSTRUCTION and schema is SelectedScriptReview else
                 'scene_directions' if instruction == DIRECTION_INSTRUCTION and schema is KeyframeDirections else 'script')
        with trend_story_step(self.app, self.run_id, kwargs.get('request_id'), payload, stage=stage) as production_payload:
            try:
                return self.app.state.character_authoring.generate(instruction, production_payload, schema, options, **kwargs)
            except Exception:
                author = self.app.state.character_authoring
                receipt = getattr(author, 'last_failure', None)
                if (isinstance(receipt, dict) and receipt.get('dispatched') is False
                        and receipt.get('response_received') is False and receipt.get('stage') in {'budget','preflight'}):
                    from newsflow.scheduler.content_workflow import AuthoringNotSent
                    raise AuthoringNotSent(receipt.get('reason') or 'preflight') from None
                if isinstance(receipt, dict) and receipt.get('response_received') is True:
                    raise ConfirmedAuthoringFailure(receipt.get('reason'), receipt.get('validation_feedback'),
                        getattr(author, 'last_candidate', None)) from None
                raise
