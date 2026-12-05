"""Persist original trend scripts without modifying existing projects."""
import hashlib
import json
import re

from newsflow.db.models import AppSetting, ContentDraft, IntelligenceRun, utcnow
from .render_bridge import compile_render
from .story import Story, TrendRenderScript, without_narration, dialogue_caption


ART_STYLES = {
    'watercolor_anime': ('시네마틱 수채화 애니메이션', '수채화 질감의 시네마틱 2D 애니메이션. 부드러운 윤곽선, 청백색 그림자와 따뜻한 호박색 하이라이트, 은은한 빛 번짐. 조명은 각 장면의 시간과 장소에 맞춘다.'),
    'cel': ('셀 애니메이션', '또렷한 선과 단순한 면 그림자, 선명한 색 대비의 2D 셀 애니메이션.'),
    'ink': ('잉크 드로잉', '섬세한 펜선과 교차 해칭, 절제된 색면으로 묘사한 잉크 일러스트.'),
    'soft_3d': ('입체 3D 애니메이션', '부드러운 입체 조명, 형태감 있는 재질과 깊이 있는 배경의 3D 애니메이션.'),
    'cinema': ('시네마틱 실사', '자연스러운 광원, 사실적인 재질과 인물, 영화 카메라의 심도로 촬영한 실사풍.'),
}


def styled_story(story, style):
    if style not in ART_STYLES:
        raise ValueError('사용할 그림체를 선택하세요.')
    return Story.model_validate({**story.model_dump(), 'visual_style': ART_STYLES[style][1]})


def completed_style_source(session, run_id):
    from newsflow.db.models import ScheduledRun
    run = session.get(ScheduledRun, run_id)
    options = run.options if run and run.status == 'completed' else {}
    flow = options.get('content_workflow', {})
    policy = options.get('content_authorization', {})
    artifacts = flow.get('artifacts', {})
    if policy.get('mode') != 'trend_shorts' or not artifacts.get('wait_video', {}).get('render_id'):
        raise ValueError('재생성할 완성 쇼츠를 확인하세요.')
    draft = session.get(ContentDraft, artifacts['script']['draft_id'])
    if verified_plan(session, draft) is None:
        raise ValueError('원본 대본의 저장 기록을 확인하세요.')
    result = session.get(IntelligenceRun, draft.run_id).result
    return policy, result


def selected_story_candidate(evidence, story, *, narration_enabled):
    from .creative_pipeline import CandidateBundle, select_candidate, select_reviewed_candidate
    bundle = CandidateBundle.model_validate(evidence['candidates'])
    fallback = evidence.get('selection_method') == 'candidate_self_scores'
    if fallback and (evidence.get('independent_review') is not None or
                     evidence.get('review_failure_reason') not in {'schema', 'json', 'content'}):
        raise ValueError('대본 평가 기록을 확인하세요.')
    chosen = (select_reviewed_candidate(bundle, evidence['independent_review'])
              if 'independent_review' in evidence and not fallback else select_candidate(bundle))
    allowed = ([chosen.story] if narration_enabled else
               [without_narration(chosen.story, keep_dialogue_captions=True), without_narration(chosen.story)])
    if 'art_style' in evidence:
        allowed = [styled_story(candidate, evidence['art_style']) for candidate in allowed]
    if evidence['selected_candidate'] != chosen.id or Story.model_validate(story) not in allowed:
        raise ValueError('선택한 대본과 제작 기록이 일치하지 않습니다.')
    return chosen


class TrendStorage:
    def __init__(self, sessions, provider):
        if provider not in {'openai', 'claude_api'}:
            raise ValueError('스토리 공급사를 확인하세요.')
        self.sessions, self.provider = sessions, provider

    def save_story(self, story, plan, *, references, request_id, reference_analysis=None, selection_evidence=None,
                   narration_enabled=True, narration_voice_id=None):
        if not isinstance(request_id, str) or not re.fullmatch(r'[a-f0-9]{32}', request_id):
            raise ValueError('작업 식별자를 확인하세요.')
        story = Story.model_validate(story)
        if (type(narration_enabled) is not bool or
                (not narration_enabled and any(s.narration or (s.caption and dialogue_caption(s) != s.caption)
                                               for s in story.scenes))):
            raise ValueError('내레이션 설정과 대본이 다릅니다.')
        if narration_voice_id is not None and (not isinstance(narration_voice_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', narration_voice_id)):
            raise ValueError('내레이션 목소리를 확인하세요.')
        if not isinstance(plan, dict) or plan.get('duration') != story.duration_seconds:
            raise ValueError('영상 제작 계획을 확인하세요.')
        rows = plan.get('scenes')
        if not isinstance(rows, list) or not rows or any(not isinstance(row, dict) for row in rows):
            raise ValueError('영상 장면 계획을 확인하세요.')
        try:
            durations = tuple(sorted({row['clip_seconds'] for row in rows}))
            if compile_render(story, durations) != plan:
                raise ValueError
        except (KeyError, TypeError, ValueError):
            raise ValueError('대본과 영상 장면 계획이 다릅니다.') from None
        content = TrendRenderScript.model_validate(plan.get('content')).model_dump(exclude_none=True)
        if (content['title'] != story.title or len(content['scenes']) != len(story.scenes) or
            any((row['seconds'], row['material'], row['narration'], row['caption']) !=
                (scene.duration_seconds, scene.visual, scene.narration, scene.caption)
                for row, scene in zip(content['scenes'], story.scenes, strict=True))):
            raise ValueError('대본과 영상 계획이 다릅니다.')
        if not isinstance(references, list) or not 1 <= len(references) <= 5:
            raise ValueError('참고 영상 정보를 확인하세요.')
        payload = {'story': story.model_dump(), 'plan': plan, 'references': references}
        if not narration_enabled:
            payload['narration_enabled'] = False
        if narration_voice_id is not None:
            payload['narration_voice_id'] = narration_voice_id
        if reference_analysis is not None:
            from .reference_analysis import ReferenceAnalysis
            if (not isinstance(reference_analysis, dict) or
                    reference_analysis.get('video_id') not in {row.get('video_id') for row in references
                                                              if isinstance(row, dict)}):
                raise ValueError('분석 결과와 선택한 영상이 일치하지 않습니다.')
            payload['reference_analysis'] = {
                'video_id': reference_analysis['video_id'],
                'analysis': ReferenceAnalysis.model_validate(reference_analysis.get('analysis')).model_dump(),
            }
        if selection_evidence is not None:
            from .creative_pipeline import CreativeIdeas, select_topic
            try:
                if (not isinstance(selection_evidence, dict) or selection_evidence.get('version') != 1
                        or selection_evidence['video_id'] not in {row.get('video_id') for row in references}
                        or reference_analysis is None or selection_evidence['video_id'] != reference_analysis['video_id']):
                    raise ValueError
                ideas = CreativeIdeas.model_validate(selection_evidence['ideas'])
                if 'independent_review' in selection_evidence and (
                        not re.fullmatch(r'[a-f0-9]{32}', str(selection_evidence.get('candidate_request_id', '')))
                        or not re.fullmatch(r'[a-f0-9]{32}', str(selection_evidence.get('review_request_id', '')))
                        or selection_evidence['candidate_request_id'] == selection_evidence['review_request_id']):
                    raise ValueError
                selected_story_candidate(selection_evidence, story, narration_enabled=narration_enabled)
                if selection_evidence['selected_topic'] != select_topic(ideas).model_dump():
                    raise ValueError
            except (KeyError, TypeError, ValueError):
                raise ValueError('기획·대본 후보와 선택 결과를 확인하세요.') from None
            payload['selection_evidence'] = selection_evidence
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
        if len(encoded) > 50000:
            raise ValueError('스토리 정보가 너무 깁니다.')
        fingerprint = hashlib.sha256(encoded.encode('utf-8')).hexdigest()
        key = 'trend.story:' + request_id
        with self.sessions.begin() as session:
            session.connection().exec_driver_sql('BEGIN IMMEDIATE')
            existing = session.get(AppSetting, key)
            if existing:
                saved = json.loads(existing.value)
                if saved['hash'] != fingerprint or not session.get(ContentDraft, saved['draft_id']):
                    raise ValueError('기존 스토리 요청과 내용이 다릅니다.')
                return {'draft_id': saved['draft_id'], 'duration': story.duration_seconds}
            context = ({'production_options_version': 1, 'initial_voice': 'offline-silence'}
                       if not narration_enabled else {'trend_voice_id': narration_voice_id} if narration_voice_id else {})
            run = IntelligenceRun(kind='trend_story', status='success', provider=self.provider,
                                  options={'kind': 'original_trend_story', 'request_id': request_id,
                                           'production_context': context}, evidence={'references': references},
                                  result=payload, message='트렌드 참고 창작 대본', finished_at=utcnow())
            session.add(run)
            session.flush()
            sources = {'references': references, 'origin': 'original_trend_story',
                       'shortform': {'enabled': True, 'speed': 1.0, 'target_seconds': min(35, story.duration_seconds)}}
            draft = ContentDraft(run_id=run.id, duration=story.duration_seconds, content=content,
                                 sources=sources, review_status='review_required', review_notes=[])
            session.add(draft)
            session.flush()
            session.add(AppSetting(key=key, value=json.dumps({'hash': fingerprint, 'draft_id': draft.id})))
            return {'draft_id': draft.id, 'duration': story.duration_seconds}

    def load_story(self, draft_id):
        if type(draft_id) is not int or draft_id < 1:
            raise ValueError('대본 기록을 확인하세요.')
        with self.sessions() as session:
            draft = session.get(ContentDraft, draft_id)
            if verified_plan(session, draft) is None:
                raise ValueError('저장된 스토리와 제작 기록이 일치하지 않습니다.')
            run = session.get(IntelligenceRun, draft.run_id)
            return Story.model_validate(run.result['story']).model_dump()

    def save_directions(self, draft_id, directions, *, request_id):
        """Persist the confirmed response before compiling, so it is recoverable."""
        from .keyframe_plan import KeyframeDirections
        if not isinstance(request_id, str) or not re.fullmatch(r'[a-f0-9]{32}', request_id):
            raise ValueError('장면 기획 요청을 확인하세요.')
        result = KeyframeDirections.model_validate(directions).model_dump()
        encoded = json.dumps({'draft_id': draft_id, 'directions': result}, ensure_ascii=False, sort_keys=True)
        if len(encoded.encode('utf-8')) > 100_000:
            raise ValueError('장면 기획 응답이 너무 큽니다.')
        key = 'trend.directions:' + request_id
        with self.sessions.begin() as session:
            session.connection().exec_driver_sql('BEGIN IMMEDIATE')
            if verified_plan(session, session.get(ContentDraft, draft_id)) is None:
                raise ValueError('저장된 스토리를 확인하세요.')
            old = session.get(AppSetting, key)
            if old and old.value != encoded:
                raise ValueError('기존 장면 기획 응답이 다릅니다.')
            if not old:
                session.add(AppSetting(key=key, value=encoded))

    def save_scene_plan(self, draft_id, plan, *, request_id):
        from .keyframe_journal import _plan_hash
        if not isinstance(request_id, str) or not re.fullmatch(r'[a-f0-9]{32}', request_id):
            raise ValueError('장면 계획 요청을 확인하세요.')
        fingerprint = _plan_hash(plan)
        if plan.get('story') != self.load_story(draft_id):
            raise ValueError('장면 계획과 원본 스토리가 다릅니다.')
        encoded = json.dumps({'draft_id': draft_id, 'plan': plan}, ensure_ascii=False, sort_keys=True)
        if len(encoded.encode('utf-8')) > 100_000:
            raise ValueError('장면 계획이 너무 큽니다.')
        key = 'trend.keyplan:' + request_id
        with self.sessions.begin() as session:
            session.connection().exec_driver_sql('BEGIN IMMEDIATE')
            draft = session.get(ContentDraft, draft_id)
            if verified_plan(session, draft) is None:
                raise ValueError('스토리 변경으로 장면 계획을 저장하지 않았습니다.')
            run = session.get(IntelligenceRun, draft.run_id)
            if plan.get('story') != Story.model_validate(run.result['story']).model_dump():
                raise ValueError('스토리 변경으로 장면 계획을 저장하지 않았습니다.')
            current = session.get(AppSetting, key)
            if current:
                existing = json.loads(current.value)
                if existing.get('draft_id') != draft_id or _plan_hash(existing.get('plan')) != fingerprint:
                    raise ValueError('기존 장면 계획 요청과 내용이 다릅니다.')
            else:
                session.add(AppSetting(key=key, value=encoded))
        return {'draft_id': draft_id, 'request_id': request_id, 'plan_hash': fingerprint}

    def load_scene_plan(self, draft_id, *, request_id, expected_hash):
        from .keyframe_journal import _plan_hash
        if not isinstance(request_id, str) or not re.fullmatch(r'[a-f0-9]{32}', request_id):
            raise ValueError('장면 계획 요청을 확인하세요.')
        with self.sessions() as session:
            draft = session.get(ContentDraft, draft_id)
            if verified_plan(session, draft) is None:
                raise ValueError('스토리 변경으로 장면 계획을 사용할 수 없습니다.')
            run = session.get(IntelligenceRun, draft.run_id)
            row = session.get(AppSetting, 'trend.keyplan:' + request_id)
            try:
                record = json.loads(row.value) if row else {}
                plan = record['plan']
                if (record['draft_id'] != draft_id or _plan_hash(plan) != expected_hash
                        or plan['story'] != Story.model_validate(run.result['story']).model_dump()):
                    raise ValueError
                return plan
            except (KeyError, TypeError, ValueError):
                raise ValueError('저장된 장면 계획을 확인하세요.') from None


def verified_plan(session, draft):
    """Return the saved original scene plan only when its receipt still matches."""
    run = session.get(IntelligenceRun, draft.run_id) if draft else None
    if not run or run.kind != 'trend_story' or run.status != 'success':
        return None
    try:
        request_id = run.options['request_id']
        if not re.fullmatch(r'[a-f0-9]{32}', request_id):
            return None
        receipt = session.get(AppSetting, 'trend.story:' + request_id)
        record = json.loads(receipt.value) if receipt else {}
        payload = run.result
        digest = hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True,
                                           separators=(',', ':')).encode('utf-8')).hexdigest()
        story = Story.model_validate(payload['story'])
        plan, references = payload['plan'], payload['references']
        durations = tuple(sorted({row['clip_seconds'] for row in plan['scenes']}))
        if (record.get('draft_id') != draft.id or record.get('hash') != digest or
                plan != compile_render(story, durations) or draft.duration != story.duration_seconds or
                draft.content != plan['content'] or draft.sources.get('references') != references or
                draft.sources.get('origin') != 'original_trend_story'):
            return None
        return plan
    except (AttributeError, KeyError, TypeError, ValueError):
        return None
