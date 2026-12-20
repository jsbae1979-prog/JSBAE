import json

import pytest

from newsflow.character.studio_delete import RECEIPT
from newsflow.character.studio_story_history import (
    MAX_CONTEXT_BYTES,
    originality_review,
    select_story_history,
)


def episode(actor='여울', place='정류장'):
    events = ['마지막 우산을 펼친다', '찢어진 천에서 떨어지는 빗물을 모은다', '고인 물로 시든 묘목을 살린다']
    emotions = ['기대', '낙담', '안도']
    return {'title': '비를 담은 우산', 'genre': 'healing', 'cast': [{'name': actor, 'library_id': 'fixture-cast'}],
            'story': {'summary': '우산의 빗물로 시든 묘목을 살리는 이야기', 'climax': events[-1],
                      'ending': '새 잎이 펼쳐진다', 'scenes': [
                          {'stage': stage, 'event': event, 'emotion': emotion}
                          for stage, event, emotion in zip(('hook', 'conflict', 'payoff'), events, emotions)]},
            'scenes': [{'place': place, 'action': f'{actor}은 {place}에서 {event}', 'end': event,
                        'dialogue': [{'emotion': emotion, 'text': 'private@example.test'}]}
                       for event, emotion in zip(events, emotions)]}


def write_work(root, number, plan, synopsis, *, status='complete'):
    folder = root / f'{number:032x}'
    folder.mkdir(exist_ok=True)
    record = {'id': folder.name, 'status': status, 'brief': {'synopsis': synopsis}, 'plan': plan,
              'ledger': {'director': {'url': 'https://example.test/signed-secret'}}}
    (folder / 'project.json').write_text(json.dumps(record, ensure_ascii=False), encoding='utf-8')
    return folder


def test_read_only_bounded_selection_finds_relevant_older_work_and_skips_deleted(tmp_path):
    synopsis = '찢어진 우산의 빗물로 묘목을 살린다'
    current = write_work(tmp_path, 1, episode(), synopsis)
    best = write_work(tmp_path, 2, episode(), synopsis)
    archived = write_work(tmp_path, 3, episode(), synopsis)
    (archived / RECEIPT).write_text('{}')
    write_work(tmp_path, 4, episode(), synopsis, status='draft')
    damaged = write_work(tmp_path, 5, episode(), synopsis)
    (damaged / 'project.json').write_text('{')
    for i in range(6, 40):
        write_work(tmp_path, i, {'title': 'An orbit', 'genre': 'healing',
                                 'scenes': [{'action': 'Calculate gravity'}]}, 'Two moons collide in outer space')
    before = (best / 'project.json').read_bytes()
    history = select_story_history(current, {'synopsis': synopsis, 'genre': 'healing'})
    assert len(history) == 1 and history[0]['title'] == '비를 담은 우산'
    assert history[0]['original'] == synopsis and history[0]['conflict'] == '찢어진 천에서 떨어지는 빗물을 모은다'
    assert select_story_history(current, {'synopsis': synopsis}) == history
    assert (best / 'project.json').read_bytes() == before
    assert list(best.iterdir()) == [best / 'project.json']
    (best / RECEIPT).write_text('{}')
    assert select_story_history(current, {'synopsis': synopsis}) == []


def test_limits_context_and_omits_sensitive_narrative_or_operational_fields(tmp_path):
    current = tmp_path / ('a' * 32)
    for i in range(10):
        plan = episode()
        plan.update(title='Rain on the roof', producer_notes='private-diagnostics')
        plan['story'].update(ending='send to person@example.test', climax='Bearer fixture-private-token')
        plan['scenes'][0]['place'] = r'C:\Users\fixture\private.png'
        write_work(tmp_path, i, plan, 'Rain on the roof https://example.test/private')
    history = select_story_history(current, {'synopsis': 'rain on the roof'})
    wire = json.dumps(history, ensure_ascii=False)
    assert 1 <= len(history) <= 3 and len(wire.encode('utf-8')) <= MAX_CONTEXT_BYTES
    for secret in ('private', 'example.test', 'Bearer', 'Users', 'ledger', 'fixture-cast', 'dialogue'):
        assert secret not in wire


def test_new_cast_and_location_do_not_hide_repeated_action_emotion_or_ending(tmp_path):
    current = tmp_path / ('f' * 32)
    write_work(tmp_path, 1, episode(), '우산의 빗물로 묘목을 살린다')
    brief = {'synopsis': '우산의 빗물로 묘목을 살린다'}
    history = select_story_history(current, brief)
    report = originality_review(episode('모리', '광장'), history, brief)
    assert report['intent'] == 'original' and report['compared'] == 1 and report['warnings']
    assert {'events','actions','emotions','climax','ending'} <= set(report['overlaps'][0]['dimensions'])
    different = {'title': '새 우체부', 'cast': episode()['cast'], 'genre': 'healing',
                 'scenes': [{'place': '정류장', 'action': '흩날리는 편지를 붙잡고 분류한다'}]}
    report = originality_review(different, history, brief)
    assert report['overlaps'] == report['warnings'] == []


def test_twist_is_compared_and_a_reversed_emotional_arc_is_distinct(tmp_path):
    current = tmp_path / ('f' * 32)
    plan = episode()
    plan['story']['scenes'][1]['stage'] = '위기와 갈등'
    plan['story']['scenes'][-1]['stage'] = '절정과 반전'
    brief = {'synopsis': '우산의 빗물로 묘목을 살린다'}
    write_work(tmp_path, 1, plan, brief['synopsis'])
    history = select_story_history(current, brief)
    for row, emotion in zip(plan['story']['scenes'], ['안도', '낙담', '기대']):
        row['emotion'] = emotion
    dimensions = originality_review(plan, history, brief)['overlaps'][0]['dimensions']
    assert {'twist', 'conflict'} <= set(dimensions) and 'emotions' not in dimensions


def test_search_includes_an_event_outside_compact_scene_sample(tmp_path):
    plan = episode()
    detail = '잃어버린 나침반의 눈금을 달빛으로 읽는다'
    plan['story']['scenes'] = [{'event': detail if i == 1 else f'우산을 {i}번 펼친다'} for i in range(7)]
    write_work(tmp_path, 1, plan, '비 내리는 오후')
    history = select_story_history(tmp_path / ('b' * 32), {'synopsis': detail})
    assert detail not in history[0]['events'] and history[0]['related_detail'] == detail


@pytest.mark.parametrize(('synopsis','intent'), [('전작의 후속편', 'series'), ('지난 이야기를 리메이크', 'remake')])
def test_series_and_remakes_can_retrieve_by_cast_without_warning(tmp_path, synopsis, intent):
    current = tmp_path / ('f' * 32)
    plan = episode()
    del plan['story']  # A project completed before story-direction fields existed.
    write_work(tmp_path, 1, plan, '장마와 묘목')
    brief = {'synopsis': synopsis, 'cast': [{'character_id': 'fixture-cast'}]}
    history = select_story_history(current, brief)
    assert len(history) == 1 and history[0]['ending'] == plan['scenes'][-1]['end']
    assert history[0]['emotions'] == ['기대', '낙담', '안도']
    report = originality_review(plan, history, brief)
    assert report['intent'] == intent and report['overlaps'] and report['warnings'] == []
