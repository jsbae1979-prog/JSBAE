"""Scheduled trend stages using image-first scenes and the existing composer."""
from decimal import Decimal
import json
import time

from newsflow.creation.catalog import snapshot
from newsflow.creation.image_pricing import estimate
from newsflow.db.models import AIVideoPlan
from newsflow.scheduler.content_workflow import WorkflowError, amount
from newsflow.scheduler.trend_video_workflow import TrendVideoStages
from newsflow.trend.keyframe_journal import KeyframeJournal
from newsflow.trend.scene_video_journal import SceneVideoJournal
from newsflow.trend.storage import TrendStorage
from newsflow.video.ai.production import read_contract
from newsflow.video_models.catalog import CATALOG, duration_values


class ImageFirstTrendVideoStages(TrendVideoStages):
    image_first_ready = True

    def __init__(self, *args, policy, access, **kwargs):
        super().__init__(*args, **kwargs)
        self.policy, self.access = dict(policy), access

    def keyframe_model(self):
        model = CATALOG.model(self.policy['image_first_video_model'])
        if not model or not model['enabled'] or not model['reference_image']:
            raise WorkflowError('예약된 이미지 기반 영상 모델을 확인하세요.')
        return model

    def durations(self):
        # The existing composition plan still requires a compatible registered
        # template model; only choose scene lengths both paths can accommodate.
        lengths = tuple(value for value in duration_values(self.keyframe_model()) if value <= max(self._durations))
        if not lengths:
            raise WorkflowError('영상 모델과 합성 계획의 장면 길이를 확인하세요.')
        return lengths

    def _plan(self, context):
        artifacts = context.get('artifacts') or {}
        story = artifacts.get('script') or {}
        if context.get('audio_first_enabled') is True and not artifacts.get('narration_audio'):
            raise WorkflowError('먼저 완성된 내레이션과 장면 길이를 확인하세요.')
        key = artifacts.get('narration_audio') or artifacts.get('scene_directions') or {}
        if story.get('draft_id') != key.get('draft_id'):
            raise WorkflowError('스토리와 장면 계획을 확인하세요.')
        return TrendStorage(self.sessions, self.policy['analysis_provider']).load_scene_plan(
            story['draft_id'], request_id=key['request_id'], expected_hash=key['plan_hash'])

    def prepare(self, context):
        # Before narration has been prepared, price the unchanged visual roles
        # against the original scene plan. No video is submitted here.
        source = dict(context)
        if context.get('audio_first_enabled') is True:
            source['audio_first_enabled'] = False
        plan = self._plan(source)
        image_selection = self.policy['image_selection']
        selection = snapshot('image', image_selection)
        # The v3 audio plan adds the story-wide identity context to each
        # image prompt after this stage. Include that text plus a generous
        # framing allowance in the upfront reserve for new jobs.
        identity_allowance = ''
        if context.get('audio_first_enabled') is True:
            identity_allowance = (json.dumps([scene['visual'] for scene in plan['story']['scenes']], ensure_ascii=False)
                                  + json.dumps(plan['story'].get('cast') or [], ensure_ascii=False) + ' ' * 600)
        from newsflow.trend.identity_selection import choose_anchors, _mentions
        from newsflow.trend.cast_reference_plan import build as build_cast_plan
        cast_plan = build_cast_plan(plan['story'], self.run_id) if context.get('audio_first_enabled') is True else {'characters':[]}
        cast_reserves = [str(estimate(selection, character['prompt'], now=time.time(), reference_count=0)['reserveUsd'])
                         for character in cast_plan['characters']]
        cast_total = sum((amount(value) for value in cast_reserves), Decimal(0))
        planned_journal = {'scenes': [{'state':'success', 'asset':'planned'}
            if row['image_role'] in {'start', 'destination'} else {'state':'skipped'} for row in plan['scenes']]}
        reserves = []
        for scene in plan['scenes']:
            if scene['image_role'] not in {'start', 'destination'}:
                reserves.append('0')
                continue
            position=scene['position']
            count=(len(choose_anchors(plan, planned_journal, position))
                   if context.get('audio_first_enabled') is True and position > 0 else 0)
            if cast_reserves:
                visual=plan['story']['scenes'][position]['visual']
                count=max(count,min(2,sum(_mentions(character['name'],visual) for character in cast_plan['characters'])))
            if scene.get('prop_source_position') is not None and context.get('audio_first_enabled') is True:
                count = min(2, count + 1)
            if (context.get('audio_first_enabled') is True and position > 0 and plan['directions']['scenes'][position]['set_id']
                    == plan['directions']['scenes'][position-1]['set_id'] and plan['story']['scenes'][position].get('location_link')
                    not in ('time_jump', 'new_place')):
                count = 2
            reserves.append(str(estimate(selection, scene['image_prompt'] + identity_allowance,
                                         now=time.time(), reference_count=count)['reserveUsd']))
        images = sum((amount(value) for value in reserves), Decimal(0))
        remaining = amount(context['limit']) - amount(context['reserved'])
        # Reserve a bounded separate ASR allowance only for new audio-first
        # jobs with an explicit character-dialogue caption. Old plans have no
        # such field and continue unchanged.
        from newsflow.trend.transcription_ledger import estimate as speech_estimate, PRICE_VALID_FROM, PRICE_VALID_UNTIL
        from datetime import datetime, timezone
        dialogue_count = sum(1 for scene in plan['story']['scenes']
                             if scene['caption'].strip() and not scene['narration'].strip())
        now = datetime.now(timezone.utc)
        speech_reserve = (speech_estimate(Decimal(60)) * dialogue_count
                          if context.get('audio_first_enabled') is True and PRICE_VALID_FROM <= now < PRICE_VALID_UNTIL
                          else Decimal(0))
        if remaining - images - cast_total - speech_reserve <= 0:
            speech_reserve = Decimal(0)  # Optional review must not prevent production.
        from newsflow.trend.generated_visual_review import REVIEW_OUTPUT_TOKENS
        visual_review_reserve = Decimal(0)
        if context.get('audio_first_enabled') is True:
            try:
                from newsflow.intelligence.api_settings import APIBudgetService, _prices, read_api_settings
                from newsflow.intelligence.api_providers import MAX_REQUEST_BYTES
                settings = read_api_settings(self.sessions, self.policy['analysis_provider'])
                if settings.approved and settings.model == self.policy['analysis_model']:
                    visual_review_reserve = APIBudgetService._cost(
                        {'prompt_tokens':MAX_REQUEST_BYTES,'completion_tokens':REVIEW_OUTPUT_TOKENS,'search_calls':0}, _prices(settings))
            except Exception:
                visual_review_reserve = Decimal(0)
        inspections = {}
        if context.get('audio_first_enabled') is True:
            if visual_review_reserve <= 0:
                raise WorkflowError('선택한 분석 모델의 장면 검사 비용을 확인하세요.')
            # Two inspections per scene, and at most one corrected still and retake.
            unit = visual_review_reserve
            visual_review_reserve = unit * (2 * len(plan['scenes']) + 2)
            repair_image = estimate(selection, '🎬'*4000, now=time.time(), reference_count=2)['reserveUsd']
            images += amount(repair_image)
            inspections = {'scene_inspection_version': 1, 'motion_detail_enabled': True, 'shooting_preflight': True,
                           'spatial_preflight': True, 'scene_inspection_unit_usd': str(unit),
                           'scene_repair_image_usd': str(repair_image)}
        video_cap = remaining - images - cast_total - speech_reserve - visual_review_reserve
        if images <= 0 or video_cap <= 0:
            raise WorkflowError('장면 이미지와 영상의 작업당 한도를 확인하세요.')
        draft_id = context['artifacts']['script']['draft_id']
        plan_id = self.video.create_plan(draft_id, plan['story']['duration_seconds'], mode='full',
                                         model_path=self.model_path, external_tts_consent=self.voice == 'elevenlabs')
        with self.sessions() as session:
            target, contract = session.get(AIVideoPlan, plan_id), read_contract(session, plan_id)
            if (not target or target.draft_id != draft_id or not contract
                    or contract.get('origin') != 'original_trend_story'
                    or (contract.get('production') or {}).get('voice') != self.voice):
                raise WorkflowError('스토리와 영상·음성 설정을 확인하세요.')
            revision = target.revision
        return {'plan_id': plan_id, 'revision': revision, 'draft_id': draft_id,
                'image_reserves': reserves, 'image_reserve_usd': str(images),
                'cast_reference_reserves': cast_reserves, 'cast_reference_limit': str(cast_total),
                'video_reserve_usd': str(video_cap), 'speech_review_reserve_usd': str(speech_reserve),
                'visual_review_output_tokens': REVIEW_OUTPUT_TOKENS,
                'visual_review_reserve_usd': str(visual_review_reserve),
                'total': str(remaining), **inspections}

    def prepare_narration(self, context, request_id):
        from bat_distribution.scheduled_trend_narration import prepare_narration
        return prepare_narration(self.access.app, self.run_id, context, request_id)

    def quote(self, context):
        prepared = (context.get('artifacts') or {}).get('prepare_video') or {}
        return str(amount(prepared.get('total')))

    def submit(self, context):
        """Initialize durable work only. No provider, image or speech call."""
        prepared = context['artifacts']['prepare_video']
        plan = self._plan(context)
        if 'cast_reference_reserves' in prepared:
            from newsflow.trend.cast_reference_plan import build as build_cast_plan
            from newsflow.trend.cast_reference_journal import CastReferenceJournal
            CastReferenceJournal(self.sessions).create(self.run_id, build_cast_plan(plan['story'],self.run_id),
                selection=self.policy['image_selection'], reserves=prepared['cast_reference_reserves'],
                limit=prepared['cast_reference_limit'], authorized=True)
        KeyframeJournal(self.sessions).create(self.run_id, plan, reserves=prepared['image_reserves'],
            limit=prepared['image_reserve_usd'], selection=self.policy['image_selection'], authorized=True)
        SceneVideoJournal(self.sessions).create(self.run_id, plan, model=self.policy['image_first_video_model'],
            remaining_limit=prepared['video_reserve_usd'], authorized=True)
        return {'image_first_run_id': self.run_id, 'plan_id': prepared['plan_id'],
                'image_reserve_usd': prepared['image_reserve_usd'], 'video_reserve_usd': prepared['video_reserve_usd']}

    def poll(self, context):
        from bat_distribution.scheduled_trend_video_authority import advance_trend_sequence
        from bat_distribution.scheduled_trend_compose import attach_clips, start_composition
        plan_id = (context.get('artifacts', {}).get('video') or {}).get('plan_id')
        with self.sessions() as session:
            target = session.get(AIVideoPlan, plan_id) if type(plan_id) is int else None
            if not target:
                raise WorkflowError('예약된 영상 계획을 확인하세요.')
            if target.render_job_id is not None:
                return super().poll(context)
            if target.status == 'composing':
                raise WorkflowError('이전 음성 합성 요청을 확인하세요. 자동 재요청하지 않습니다.')
        prepared = (context.get('artifacts') or {}).get('prepare_video') or {}
        if prepared.get('cast_reference_reserves'):
            from newsflow.trend.cast_reference_plan import build as build_cast_plan
            from newsflow.trend.cast_reference_executor import advance as advance_cast
            from bat_distribution.scheduled_cast_reference import cast_image_adapter
            plan = self._plan(context)
            cast_plan = build_cast_plan(plan['story'],self.run_id)
            state = advance_cast(self.run_id,cast_plan,selection=self.policy['image_selection'],
                                 sessions=self.sessions,studio_adapter=cast_image_adapter(self.access.app,self.run_id,cast_plan))
            if state['state'] in {'prepared','generated'}:
                return {'status':'running'}
            if state['state'] not in {'complete','needs_attention'}:
                raise WorkflowError('기준 이미지 상태를 확인하세요.')
        result = advance_trend_sequence(self.access, self.run_id)
        if result['state'] == 'scenes_complete':
            # Optional verification must never discard completed clips or prevent
            # composition. Provider requests have their own single-attempt ledger.
            prepared = (context.get('artifacts') or {}).get('prepare_video') or {}
            if 'speech_review_reserve_usd' in prepared:
                try:
                    from bat_distribution.scheduled_generated_speech import review_generated_dialogue
                    review_generated_dialogue(self.access.app, self.run_id, plan_id)
                except Exception:
                    pass
            if 'visual_review_reserve_usd' in prepared and not prepared.get('scene_inspection_version'):
                try:
                    from bat_distribution.scheduled_generated_visual_review import review_generated_visuals
                    review_generated_visuals(self.access.app, self.run_id, plan_id)
                except Exception:
                    pass
            attached = attach_clips(self.access.app, self.run_id, plan_id)
            start_composition(self.access.app, self.run_id, plan_id, attached['revision'])
        elif result['state'] not in {'repair_queued','waiting_image_slot','image_ready', 'submitted', 'downloaded', 'running'}:
            raise WorkflowError('영상 장면 생성 상태를 확인하세요.')
        return {'status': 'running'}
