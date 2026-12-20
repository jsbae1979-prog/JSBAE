from copy import deepcopy
import pytest
from newsflow.trend.creative_pipeline import IndependentReview, select_reviewed_candidate


def sample_candidates():
    scenes = [
        dict(duration_seconds=5, visual='주원이 마른 흙을 본다.', movement='주원이 잎을 만진다.',
             narration='잎이 축 늘어졌습니다.', caption='잎이 축 늘어졌습니다.'),
        dict(duration_seconds=5, visual='주원이 컵을 든다.', movement='컵을 기울인다.',
             narration='물을 조금 줍니다.', caption='물을 조금 줍니다.'),
        dict(duration_seconds=5, visual='주원이 화분 옆에 선다.', movement='주원이 “됐어!”라고 말한다.',
             narration='결과를 살펴봅니다.', caption='됐어!'),
    ]
    return {'candidates': [
        dict(id=i, story=dict(title='작은 화분 '+i, concept='시든 화분에 물을 준다.', visual_style='실사',
                              duration_seconds=15, scenes=deepcopy(scenes)), hook=4, clarity=4,
             originality=4, continuity=4, rationale='마른 흙을 보여준다.') for i in ('A','B')]}


def proposed():
    return dict(scene_number=3,visual='주원이 물기 어린 흙의 단면을 들어 보인다.',
                movement='주원이 젖은 층을 짚고 “됐어!”라고 말한다.')


def score(i, edit, **changes):
    return dict(dict(id=i, hook=4, clarity=4, originality=4, continuity=4, scene_edit=edit,
                     reference_similarity='low', unsupported_factual_claims=False, rationale='마지막 변화 확인'),
                **changes)


def test_apply_only_selected_scene_and_replay_evidence():
    candidates=sample_candidates()
    saved=deepcopy(candidates)
    review={'reviews':[score('A',proposed()),score('B',proposed(),clarity=2)]}
    selected=select_reviewed_candidate(candidates,review)
    assert selected.id=='A'
    scenes=selected.story.model_dump()['scenes']
    original=candidates['candidates'][0]['story']['scenes']
    assert scenes[:-1]==original[:-1]
    assert scenes[-1]==dict(original[-1],visual=proposed()['visual'],movement=proposed()['movement'])
    assert candidates==saved
    assert select_reviewed_candidate(candidates,IndependentReview.model_validate(review).model_dump())==selected


def test_ready_script_wins_without_rewriting():
    candidates=sample_candidates()
    review={'reviews':[score('A',proposed(),originality=5),score('B',None)]}
    chosen=select_reviewed_candidate(candidates,review)
    assert chosen.id=='B' and chosen.story.model_dump()==candidates['candidates'][1]['story']


@pytest.mark.parametrize('change',[{'scene_number':8},{'movement':'주원이 “끝!”이라고 외친다.'},
                                   {'movement':'   '},{'visual':'   '}])
def test_unusable_edit_keeps_original_without_blocking(change):
    review={'reviews':[score('A',dict(proposed(),**change)),score('B',proposed(),reference_similarity='high')]}
    candidates=sample_candidates()
    chosen=select_reviewed_candidate(candidates,review)
    assert chosen.story.model_dump()==candidates['candidates'][0]['story']


def test_historical_choice_can_be_replayed():
    candidates=sample_candidates()
    rows=[score('A',None, originality=5),score('B',None, continuity=5)]
    for row in rows:
        del row['scene_edit']
    stored=IndependentReview.model_validate({'reviews':rows}).model_dump()
    assert not any('scene_edit' in row for row in stored['reviews'])
    assert select_reviewed_candidate(candidates,stored).id=='A'


def test_api_checks_all_scenes_once_then_production_replays_applied_edits():
    from newsflow.trend.creative_pipeline import SelectedScriptReview, review_candidates

    bundle = sample_candidates()
    bundle['candidates'][1]['originality'] = 5
    original = deepcopy(bundle)
    review = {'final_check': {
        'candidate_id': 'B', 'checked_scenes': [1, 2, 3], 'corrections': [
            dict(scene_number=1, visual='주원이 마른 흙을 본다.', movement='주원이 잎을 만진다.',
                 narration='잎이 축 늘어졌어요.', reason='시청자에게 들려주는 해요체로 통일'),
            {**proposed(), 'reason':'물기가 남은 흙을 보여 주어 앞 장면의 결과를 확인'}]}}
    review['cuts'] = [
        dict(next_scene=2, preceding_evidence='마른 흙', following_evidence='컵을 기울인다', story_link='마른 흙을 보고 물을 준다.'),
        dict(next_scene=3, preceding_evidence='컵을 기울인다', following_evidence='물기 어린 흙', story_link='물을 부은 결과를 확인한다.')]
    requests = []
    class Author:
        def generate(self, instruction, payload, schema, options, **kwargs):
            requests.append((schema, payload['selected_candidate']['id'], 'candidates' in payload, kwargs['request_id']))
            return schema.model_validate(review)

    ideas = dict(sentence_insights=[dict(order=1, role='도입', audience_hypothesis='변화가 궁금하다')],
                 topics=[dict(title=title, premise='물 주기', separation='새로운 상황', clarity=3,
                              originality=4, visual_feasibility=5) for title in ('화분', '정원', '새싹')])
    result = review_candidates(Author(), video_id='abcde123456', transcript='물 주기 이야기',
                               ideas=ideas, bundle=bundle, provider='claude_api', model='claude-sonnet-4-6',
                               request_id='a'*32, limit='1', authorized=True)
    chosen = select_reviewed_candidate(bundle, result.model_dump())
    assert requests == [(SelectedScriptReview, 'B', False, 'a'*32)]
    assert chosen.id == 'B' and bundle == original
    assert chosen.story.scenes[0].caption == chosen.story.scenes[0].narration == '잎이 축 늘어졌어요.'
    assert chosen.story.scenes[1].model_dump() == bundle['candidates'][1]['story']['scenes'][1]
    assert chosen.story.scenes[2].movement == proposed()['movement']
    assert chosen.story.scenes[2].caption == '됐어!'


def test_new_review_requires_visible_evidence_for_every_cut_and_replays_old_reviews():
    from newsflow.trend.creative_pipeline import SelectedScriptReview
    candidates = sample_candidates()
    check = dict(candidate_id='A', checked_scenes=[1,2,3], corrections=[])
    historical = {'final_check':check}
    assert select_reviewed_candidate(candidates,historical).id == 'A'
    with pytest.raises(ValueError):
        SelectedScriptReview.model_validate(historical)
    first = dict(next_scene=2, preceding_evidence='마른 흙', following_evidence='컵을 기울인다', story_link='물을 준다.')
    last = dict(next_scene=3, preceding_evidence='컵을 기울인다', following_evidence='화분 옆', story_link='결과를 살핀다.')
    for bad in ([first], [first,first], [last,first], [first,dict(last,following_evidence='결과를 살펴봅니다.')]):
        with pytest.raises(ValueError):
            select_reviewed_candidate(candidates,dict(historical,cuts=bad))


@pytest.mark.parametrize('coverage,edits', [
    ([1, 3], []), ([1, 2, 2], []),
    ([1, 2, 3], [proposed(), proposed()]),
    ([1, 2, 3], [dict(proposed(), scene_number=8)]),
    ([1, 2, 3], [dict(proposed(), movement='주원이 “다른 말”이라고 한다.')]),
    ([1, 2, 3], [dict(proposed(), caption='원래 대사에 없는 새 자막')]),
])
def test_incomplete_or_invalid_final_check_cannot_be_applied(coverage, edits):
    review = {'reviews':[score('A',None), score('B',None)],
              'final_check':dict(candidate_id='A',checked_scenes=coverage,
                                 corrections=[dict(e,reason='장면 연결 수정') for e in edits])}
    with pytest.raises(ValueError):
        select_reviewed_candidate(sample_candidates(), review)


def test_shortened_action_quote_recovers_unique_source_without_changing_the_actor_or_outcome():
    from newsflow.trend.creative_pipeline import expanded_action_quote

    names = {'아라', '루나'}
    quote = '아라가 뒤를 돌아보며 손짓한다'
    exact = '아라가 발을 한 번 더 힘껏 눌러 확인한 뒤 뒤를 돌아보며 손짓한다'
    assert expanded_action_quote(quote, ('빙판 위에 선다. ' + exact + '.', ''), names) == exact
    for fields in (
        (exact, '아라가 끈을 확인한 뒤 뒤를 돌아보며 손짓한다.'),
        (exact.replace('아라가', '루나가'), ''),
        (exact.replace('손짓한다', '손짓하지 않는다'), ''),
        (exact.replace('발을', '루나가 발을'), ''),
    ):
        assert expanded_action_quote(quote, fields, names) is None


def test_clean_script_and_legacy_review_remain_distinct():
    from newsflow.trend.creative_pipeline import ProductionScriptReview
    bundle = sample_candidates()
    old = {'reviews': [score('A',None), score('B',None)]}
    with pytest.raises(ValueError):
        ProductionScriptReview.model_validate(old)
    assert 'final_check' not in IndependentReview.model_validate(old).model_dump()
    certified = dict(old, final_check=dict(candidate_id='B', checked_scenes=[1,2,3], corrections=[]))
    assert select_reviewed_candidate(bundle, certified).story.model_dump() == bundle['candidates'][1]['story']
def test_evidence_expands_registered_appearance_only():
    from newsflow.trend.creative_pipeline import quoted_with_cast_descriptions
    cast = {'은지':'단발머리, 낡은 파란 점퍼, 고무신.', '검둥이':'전신 검은 털, 흰 별 무늬.'}
    quote = '은지가 담장에서 나와 검둥이 앞에 선다'
    exact = '은지(단발머리, 고무신)가 담장에서 나와 검둥이(검은 털) 앞에 선다'
    assert quoted_with_cast_descriptions(quote, ('같은 자리에서 '+exact+'.', ''), cast) == exact
    for change in ('말을 바꿔치기한 뒤', '빨간 점퍼'):
        assert quoted_with_cast_descriptions(quote, (exact.replace('고무신',change), ''), cast) is None
    assert quoted_with_cast_descriptions(quote, (exact.replace('앞에', '뒤에'), ''), cast) is None

