"""Connect trend discovery and original stories to existing production adapters.

The caller supplies scoped services and durable storage. No credentials or media
are stored by this adapter; the scheduler owns reservations and retries.
"""
from dataclasses import asdict
from decimal import Decimal

from .generation import generate_story
from .reference_analysis import analyze_reference
from .reference import Reference
from .render_bridge import compile_render


class TrendShortsAdapter:
    def __init__(self, *, policy, discovery, author, author_quote, storage, video, transcripts=None, audio=None):
        self.policy = dict(policy)
        self.discovery, self.author, self.author_quote = discovery, author, author_quote
        self.storage, self.video = storage, video
        self.transcripts = transcripts
        self.audio = audio

    def quote(self, stage, context):
        if stage == 'reference_analysis':
            from .reference_analysis import output_tokens_for_model
            return self.author_quote(self.policy['analysis_provider'], self.policy['analysis_model'],
                                     output_tokens_for_model(self.policy['analysis_model']))
        if stage == 'creative_ideas':
            from .creative_pipeline import IDEAS_OUTPUT_TOKENS
            return self.author_quote(self.policy['analysis_provider'], self.policy['analysis_model'], IDEAS_OUTPUT_TOKENS)
        if stage == 'candidate_drafts' or (stage == 'script' and self.policy.get('creative_candidates_enabled') is True):
            from .creative_pipeline import CANDIDATE_OUTPUT_TOKENS
            tokens = CANDIDATE_OUTPUT_TOKENS if self.policy['analysis_model'] == 'claude-sonnet-4-6' else 9000
            return self.author_quote(self.policy['analysis_provider'], self.policy['analysis_model'], tokens)
        if stage == 'timed_review':
            from .timed_direction_review import TOKENS
            return self.author_quote(self.policy['analysis_provider'], self.policy['analysis_model'], TOKENS)
        if stage == 'candidate_review':
            from .creative_pipeline import REVIEW_OUTPUT_TOKENS
            return self.author_quote(self.policy['analysis_provider'], self.policy['analysis_model'], REVIEW_OUTPUT_TOKENS)
        if stage in {'script', 'scene_directions'}:
            return self.author_quote(self.policy['analysis_provider'], self.policy['analysis_model'])
        if stage == 'reference_audio':
            from .transcription_ledger import estimate
            return str(estimate(Decimal(240)))
        if stage == 'video':
            return self.video.quote(context)
        raise ValueError('제작 단계의 예상 비용을 확인하세요.')

    def execute(self, stage, context, request_id):
        artifacts = context['artifacts']
        if stage == 'discover':
            reference_id = self.policy.get('reference_video_id')
            found = self.discovery.search(self.policy['topic'], limit=5, reference_video_id=reference_id) if reference_id else self.discovery.search(self.policy['topic'], limit=5)
            if not found:
                raise ValueError('참고할 공개 영상을 찾지 못했습니다.')
            return {'references': [asdict(row) for row in found]}
        if stage == 'reference_audio':
            rows = (artifacts.get('discover') or {}).get('references', [])
            if self.policy.get('authorized') is not True or self.audio is None or len(rows) != 1:
                raise ValueError('선택한 영상과 음성 전사 연결을 확인하세요.')
            reference = Reference(**rows[0])
            available = Decimal(context['limit']) - Decimal(context['reserved'])
            observed = self.audio.fetch(reference.video_id, request_id=request_id, limit=available)
            result = {'video_id': reference.video_id, 'transcript_request_id': request_id}
            if isinstance(observed, dict) and observed.get('source') == 'visual_only':
                result.update(evidence_source='visual_only', audio_failure=observed['audio_failure'])
            if isinstance(observed, dict) and isinstance(observed.get('visual_summary'), dict):
                result['visual_summary'] = observed['visual_summary']
                if isinstance(observed.get('visual_image_sha256'), str):
                    result['visual_image_sha256'] = observed['visual_image_sha256']
            return result
        if stage == 'reference_analysis':
            rows = (artifacts.get('discover') or {}).get('references', [])
            if self.policy.get('authorized') is not True or len(rows) != 1:
                raise ValueError('선택한 영상과 자막 분석 연결을 확인하세요.')
            reference = Reference(**rows[0])
            previous = artifacts.get('reference_audio')
            if previous is not None:
                if self.audio is None or not isinstance(previous, dict) or previous.get('video_id') != reference.video_id:
                    raise ValueError('선택한 영상의 음성 전사 기록을 확인하세요.')
                transcript = self.audio.load(reference.video_id, previous.get('transcript_request_id'))
            else:
                if self.transcripts is None:
                    raise ValueError('선택한 영상의 자막 연결을 확인하세요.')
                transcript = self.transcripts.fetch(reference.video_id)
            if not isinstance(transcript, dict) or transcript.get('video_id') != reference.video_id:
                raise ValueError('자막과 선택한 영상이 일치하지 않습니다.')
            available = Decimal(context['limit']) - Decimal(context['reserved'])
            image = None
            image_hash = previous.get('visual_image_sha256') if isinstance(previous, dict) else None
            if image_hash and self.audio is not None:
                try: image = self.audio.load_visual(image_hash)
                except (ValueError, OSError): pass
            analysis, image_used = analyze_reference(self.author, video_id=reference.video_id,
                transcript=transcript.get('text'), provider=self.policy['analysis_provider'],
                model=self.policy['analysis_model'], request_id=request_id,
                limit=str(available), authorized=True,
                visual_summary=previous.get('visual_summary') if isinstance(previous, dict) else None,
                image_bytes=image, return_observation=True, visual_only=transcript.get('source') == 'visual_only')
            return {'video_id': reference.video_id, 'analysis': analysis.model_dump(),
                    'transcript_source': transcript.get('source'),
                    'visual_sampled': isinstance(previous, dict) and previous.get('visual_summary') is not None,
                    'visual_understood': image_used}
        if stage == 'creative_ideas':
            from .creative_pipeline import generate_ideas, select_topic, reference_material
            from .creative_brief import make_brief
            previous, analysis = artifacts.get('reference_audio') or {}, artifacts.get('reference_analysis') or {}
            reference_id = analysis.get('video_id')
            if (self.policy.get('creative_candidates_enabled') is not True or self.audio is None
                    or previous.get('video_id') != reference_id):
                raise ValueError('참고 영상과 기획 연결을 확인하세요.')
            transcript = self.audio.load(reference_id, previous.get('transcript_request_id'))
            if not isinstance(transcript, dict) or transcript.get('video_id') != reference_id:
                raise ValueError('참고 영상의 음성 기록을 확인하세요.')
            available = Decimal(context['limit']) - Decimal(context['reserved'])
            references = [Reference(**row) for row in (artifacts.get('discover') or {}).get('references', [])]
            topic_preference = make_brief(self.policy['topic'], references)['topic']
            ideas = generate_ideas(self.author, video_id=reference_id, transcript=reference_material(transcript, analysis),
                analysis=analysis.get('analysis'), topic_preference=topic_preference, provider=self.policy['analysis_provider'],
                model=self.policy['analysis_model'], request_id=request_id, limit=str(available), authorized=True)
            return {'video_id': reference_id, 'ideas': ideas.model_dump(), 'selected_topic': select_topic(ideas).model_dump()}
        if stage == 'candidate_drafts':
            from .creative_pipeline import generate_candidates, select_topic
            ideas, analysis = artifacts.get('creative_ideas') or {}, artifacts.get('reference_analysis') or {}
            if (self.policy.get('independent_review_enabled') is not True
                    or ideas.get('video_id') != analysis.get('video_id')
                    or ideas.get('selected_topic') != select_topic(ideas.get('ideas')).model_dump()):
                raise ValueError('선택한 주제와 참고 영상 분석을 확인하세요.')
            available = Decimal(context['limit']) - Decimal(context['reserved'])
            bundle = generate_candidates(self.author, ideas=ideas['ideas'], analysis=analysis['analysis'],
                provider=self.policy['analysis_provider'], model=self.policy['analysis_model'], request_id=request_id,
                limit=str(available), authorized=self.policy['authorized'], independent=True)
            return {'video_id': ideas['video_id'], 'candidates': bundle.model_dump(), 'request_id': request_id}
        if stage == 'candidate_review':
            from .creative_pipeline import review_candidates, reference_material
            ideas, drafts = artifacts.get('creative_ideas') or {}, artifacts.get('candidate_drafts') or {}
            audio = artifacts.get('reference_audio') or {}
            if (self.policy.get('independent_review_enabled') is not True or self.audio is None
                    or not ideas.get('video_id') or ideas['video_id'] != drafts.get('video_id')
                    or ideas['video_id'] != audio.get('video_id')):
                raise ValueError('참고 영상과 대본 후보를 확인하세요.')
            transcript = self.audio.load(ideas['video_id'], audio.get('transcript_request_id'))
            if not isinstance(transcript, dict) or transcript.get('video_id') != ideas['video_id']:
                raise ValueError('참고 영상의 음성 기록을 확인하세요.')
            available = Decimal(context['limit']) - Decimal(context['reserved'])
            review = review_candidates(self.author, video_id=ideas['video_id'],
                transcript=reference_material(transcript, artifacts.get('reference_analysis') or {}),
                ideas=ideas['ideas'], bundle=drafts['candidates'], provider=self.policy['analysis_provider'],
                model=self.policy['analysis_model'], request_id=request_id, limit=str(available),
                authorized=self.policy['authorized'])
            return {'video_id': ideas['video_id'], 'review': review.model_dump(), 'request_id': request_id}
        if stage == 'script':
            if self.policy.get('restyle_source'):
                from .storage import completed_style_source, styled_story
                from .story import Story
                with self.storage.sessions() as session:
                    source_policy, result = completed_style_source(session, self.policy['restyle_source'])
                if source_policy['youtube_account_id'] != self.policy['youtube_account_id']:
                    raise ValueError('원본 쇼츠의 계정을 확인하세요.')
                story = Story.model_validate(result['story'])
                evidence = result.get('selection_evidence')
                if style := self.policy.get('art_style'):
                    story = styled_story(story, style)
                    if evidence is not None:
                        evidence = {**evidence, 'art_style': style}
                return self.storage.save_story(story.model_dump(), compile_render(story, tuple(self.video.durations())),
                    references=result['references'], request_id=request_id, reference_analysis=result.get('reference_analysis'),
                    selection_evidence=evidence,
                    narration_enabled=result.get('narration_enabled', True),
                    narration_voice_id=self.policy.get('narration_voice_id'))
            saved = artifacts.get('discover') or {}
            references = [Reference(**row) for row in saved.get('references', [])]
            available = Decimal(context['limit']) - Decimal(context['reserved'])
            selection_evidence = None
            if self.policy.get('creative_candidates_enabled') is True:
                from .creative_pipeline import CandidateBundle, generate_candidates, select_candidate, select_reviewed_candidate, select_topic
                ideas, analysis = artifacts.get('creative_ideas') or {}, artifacts.get('reference_analysis') or {}
                if (ideas.get('video_id') != analysis.get('video_id') or
                        ideas.get('selected_topic') != select_topic(ideas.get('ideas')).model_dump()):
                    raise ValueError('선택한 주제와 참고 영상 분석을 확인하세요.')
                if self.policy.get('independent_review_enabled') is True:
                    drafts, review = artifacts.get('candidate_drafts') or {}, artifacts.get('candidate_review') or {}
                    if drafts.get('video_id') != ideas['video_id'] or review.get('video_id') != ideas['video_id']:
                        raise ValueError('대본 후보와 독립 평가 기록을 확인하세요.')
                    bundle = CandidateBundle.model_validate(drafts['candidates'])
                    if review.get('selection_method') == 'candidate_self_scores' and review.get('review') is None:
                        chosen = select_candidate(bundle)
                    else:
                        chosen = select_reviewed_candidate(bundle, review['review'])
                else:
                    bundle = generate_candidates(self.author, ideas=ideas['ideas'], analysis=analysis['analysis'],
                        provider=self.policy['analysis_provider'], model=self.policy['analysis_model'],
                        request_id=request_id, limit=str(available), authorized=self.policy['authorized'])
                    chosen = select_candidate(bundle)
                story = chosen.story
                selection_evidence = {'version': 1, 'video_id': ideas['video_id'], 'ideas': ideas['ideas'],
                                      'selected_topic': ideas['selected_topic'], 'candidates': bundle.model_dump(),
                                      'selected_candidate': chosen.id}
                if context.get('editorial_brief'):
                    from .editorial_recovery import EditorialBrief
                    brief = EditorialBrief.model_validate(context['editorial_brief'])
                    brief.check_story(story)
                    selection_evidence['editorial_brief'] = brief.model_dump()
                if self.policy.get('independent_review_enabled') is True:
                    selection_evidence['independent_review'] = review['review']
                    selection_evidence['selection_method'] = review.get('selection_method', 'independent_review')
                    if review.get('selection_method') == 'candidate_self_scores':
                        selection_evidence['review_failure_reason'] = review.get('review_failure_reason')
                    selection_evidence['candidate_request_id'] = drafts['request_id']
                    selection_evidence['review_request_id'] = review['request_id']
            else:
                story = generate_story(self.author, topic=self.policy['topic'], references=references,
                                       provider=self.policy['analysis_provider'], model=self.policy['analysis_model'],
                                       request_id=request_id, limit=str(available), authorized=self.policy['authorized'],
                                       reference_analysis=artifacts.get('reference_analysis'))
            if self.policy.get('narration_enabled') is False:
                from .story import without_narration
                story = without_narration(story, keep_dialogue_captions=True)
            if self.policy.get('art_style'):
                from .storage import styled_story
                story = styled_story(story, self.policy['art_style'])
                if selection_evidence is not None:
                    selection_evidence['art_style'] = self.policy['art_style']
            plan = compile_render(story, tuple(self.video.durations()))
            save_options = {'references': saved['references'], 'request_id': request_id}
            if self.policy.get('narration_enabled') is False:
                save_options['narration_enabled'] = False
            if self.policy.get('narration_voice_id'):
                from .narrator import select_narrator
                save_options['narration_voice_id'] = select_narrator(
                    story, self.policy.get('narrator_choices', {}), self.policy['narration_voice_id'])
            if artifacts.get('reference_analysis') is not None:
                save_options['reference_analysis'] = artifacts['reference_analysis']
            if selection_evidence is not None:
                save_options['selection_evidence'] = selection_evidence
            return self.storage.save_story(story.model_dump(), plan, **save_options)
        if stage == 'scene_directions':
            # The scheduler must opt into this paid stage and supply a scoped
            # author and an actual image-to-video model; older runs skip it.
            if self.policy.get('image_first_enabled') is not True:
                raise ValueError('장면 이미지 제작 설정을 확인하세요.')
            from .keyframe_plan import generate_directions, compile_keyframes_with_safe_cuts, verified_model_capabilities
            draft_id = (artifacts.get('script') or {}).get('draft_id')
            story = self.storage.load_story(draft_id)
            model = self.video.keyframe_model()
            if not isinstance(model, dict) or model.get('id') != self.policy.get('image_first_video_model'):
                raise ValueError('예약된 이미지 기반 영상 모델을 확인하세요.')
            capabilities = verified_model_capabilities(model)
            available = Decimal(context['limit']) - Decimal(context['reserved'])
            method = 'ai'
            try:
                directions = generate_directions(self.author, story=story,
                    provider=self.policy['analysis_provider'], model=self.policy['analysis_model'],
                    request_id=request_id, limit=str(available), authorized=self.policy['authorized'])
            except Exception as exc:
                from newsflow.scheduler.content_workflow import ConfirmedAuthoringFailure
                if not isinstance(exc, ConfirmedAuthoringFailure) or exc.reason not in {'schema','json','content','output_limit'}:
                    raise
                # The provider has confirmed a response, but it could not be read.
                # Reuse the already saved original story without another paid call.
                from .keyframe_plan import fallback_directions
                directions = fallback_directions(story)
                method = 'story_safe_cuts'
            self.storage.save_directions(draft_id, directions, request_id=request_id)
            plan = compile_keyframes_with_safe_cuts(story, directions,
                native_caption=self.policy.get('narration_enabled') is False, **capabilities)
            artifact = self.storage.save_scene_plan(draft_id, plan, request_id=request_id)
            if method != 'ai': artifact['directions_method'] = method
            return artifact
        if stage == 'prepare_video':
            if self.policy.get('image_first_enabled') is True and getattr(self.video, 'image_first_ready', False) is not True:
                raise ValueError('장면 이미지 기반 영상 연결을 확인하세요. 다른 제작 방식으로 변경하지 않습니다.')
            return self.video.prepare(context)
        if stage == 'narration_audio':
            if (self.policy.get('audio_first_enabled') is not True
                    or not callable(getattr(self.video, 'prepare_narration', None))):
                raise ValueError('음성 우선 제작 연결을 확인하세요.')
            return self.video.prepare_narration(context, request_id)
        if stage == 'timed_review':
            if self.policy.get('timed_review_enabled') is not True:
                raise ValueError('장면 연출 검사 설정을 확인하세요.')
            from .timed_direction_review import run_review
            return run_review(self, context, request_id)
        if stage == 'video':
            return self.video.submit(context)
        if stage == 'drafts':
            return self.video.drafts(context)
        raise ValueError('제작 단계를 확인하세요.')

    def poll_video(self, context):
        return self.video.poll(context)
