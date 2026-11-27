"""Visual reveal pacing through the real handoff, with synthetic providers only."""
from copy import deepcopy

import pytest

from test_character_precision import precision, confirmed
from test_precision_causal import causal
from newsflow.character.editing import write_captions, load_edit_presets


@pytest.mark.parametrize('new_work', [True, False])
def test_handoff_preserves_legacy_and_freezes_new_edge_captions(precision, new_work):
    p = causal(precision)
    if not new_work:
        p.w.pop('caption_pacing', None)
        p.s.save(p.w)
    w = confirmed(p)
    original = deepcopy(w['scenario'])
    w = p.s.handoff(w['id'], w['revision'])
    script = p.owner.read(w['video_job_id'])['script']
    assert script['hook_caption'] == (original['scenes'][0]['caption'] if new_work else '')
    assert script['end_caption'] == (original['scenes'][-1]['caption'] if new_work else '')
    assert p.s.read(w['id'])['scenario'] == original
    assert sum(s['seconds'] for s in script['scenes']) == 26
    assert not p.video.sent and not p.writer.calls


@pytest.mark.parametrize('preset', ['social_v1', 'classic'])
@pytest.mark.parametrize('last_seconds,expected_start', [(5, '0:00:24.00'), (3, '0:00:22.50')])
def test_reveal_follows_action_once_within_final_scene(tmp_path, preset, last_seconds, expected_start):
    durations = [5, 5, 6, 5, last_seconds]
    start = 0
    timeline = []
    for seconds in durations:
        timeline.append({'start': start, 'seconds': seconds})
        start += seconds
    story = {'hook_caption': '쿠키가 어디 갔지?', 'end_caption': '내 주머니에!',
             'scenes': [{'caption': text} for text in
                        ['쿠키가 어디 갔지?', '친구를 의심', '뜻밖의 단서', '주머니 확인', '내 주머니에!']]}
    original = deepcopy(story)
    presets = load_edit_presets()
    presets['caption']['preset'] = preset
    target = tmp_path / 'captions.ass'
    assert write_captions(target, story, timeline, presets, precision_edges=True) == 5
    events = [line for line in target.read_text(encoding='utf-8-sig').splitlines()
              if line.startswith('Dialogue:')]
    assert len([line for line in events if '쿠키가 어디 갔지?' in line]) == 1
    ending = [line for line in events if '내 주머니에!' in line]
    assert len(ending) == 1 and ending[0].split(',')[1] == expected_start
    assert events[0].split(',')[1] == '0:00:00.00'
    assert story == original


@pytest.mark.parametrize('preset', ['social_v1', 'classic'])
def test_empty_edge_captions_leave_scene_captions_available(tmp_path, preset):
    presets = load_edit_presets()
    presets['caption']['preset'] = preset
    story = {'hook_caption': '', 'end_caption': '', 'scenes': [{'caption': '발견'}, {'caption': '반응'}]}
    timeline = [{'start': 0, 'seconds': 5}, {'start': 5, 'seconds': 5}]
    target = tmp_path / 'captions.ass'
    assert write_captions(target, story, timeline, presets, precision_edges=True) == 2
    result = target.read_text(encoding='utf-8-sig')
    assert '발견' in result and '반응' in result


def test_writer_receives_visual_action_contract(precision):
    p = causal(precision)
    recorded = []
    original = p.writer.generate

    def capture(instruction, *args, **kwargs):
        recorded.append(instruction)
        return original(instruction, *args, **kwargs)

    p.writer.generate = capture
    p.s.write_story(p.w['id'], p.w['revision'], True)
    assert len(recorded) == 1
    for phrase in ('first frame and first second', 'same situation', 'owner and position',
                   'within its first half', 'sound muted', 'No dialogue, no voices, no music.'):
        assert phrase in recorded[0]
    assert not p.adapter.calls and not p.video.sent


def test_real_ffmpeg_receives_reveal_timing_without_extra_generation(precision):
    from test_precision_causal import submitted, accept

    p = causal(precision)
    jid = submitted(p)
    for number in range(1, 6):
        p.owner.check(jid, consent=True)
        if number < 5:
            accept(p, jid)
            p.owner.check(jid, consent=True)
    assert p.owner.read(jid)['state'] == 'clips_review'
    calls = (len(p.adapter.calls), len(p.video.sent), len(p.writer.calls))
    final = p.owner.render(jid, reviewed=True)
    captions = (final.parent / 'compose' / 'captions.ass').read_text(encoding='utf-8-sig')
    endings = [line for line in captions.splitlines() if line.startswith('Dialogue:') and '쿠키 사건 5' in line]
    assert final.is_file() and len(endings) == 1
    assert endings[0].split(',')[1:3] == ['0:00:24.00', '0:00:26.00']
    assert calls == (len(p.adapter.calls), len(p.video.sent), len(p.writer.calls))
