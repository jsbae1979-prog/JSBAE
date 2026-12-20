import copy
import wave

import pytest

from newsflow.character import studio_speech_review as review
from newsflow.character.studio_audio_timing import measure_mix


def ambiguous():
    ev = dict(engine='whisper.cpp', language='zh', language_probability=.42,
              audible_signal=True, wordless=True, semantic_review_eligible=False,
              planned=[], speech_activity=[[.1, .57]],
              segments=[dict(start=.1, end=.57, text='(不)', speech_activity=True),
                        dict(start=30, end=31, text='(不)', speech_activity=False)])
    return dict(status='uncertain', evidence=ev, cues=[])


@pytest.mark.parametrize('alter', [
    dict(language='ko'), dict(language_probability=.7), dict(semantic_review_eligible=True),
    dict(planned=[dict(text='네')]), dict(wordless=False), dict(operator_confirmed_wordless=True),
    dict(speech_activity=[[.1, .57], [25, 26]]), dict(speech_activity=None),
    dict(speech_activity=[[.1, .59]]), dict(speech_activity=[[.1, .7]])])
def test_language_or_other_activity_blocks_recheck(alter):
    r = ambiguous()
    r['evidence'].update(alter)
    assert not review._repeat_candidate(r)


@pytest.mark.parametrize('text', ['不', '(不行)', '왜', '(네)', '(no)', '(是)', '아니야', '(不) hello'])
def test_unbracketed_or_lexical_response_preserved(text):
    r = ambiguous()
    r['evidence']['segments'][1]['text'] = text
    assert not review._repeat_candidate(r)


@pytest.mark.parametrize('label,activity,passed', [
    ('gasp', [], True), ('yes', [], False), ('snoring', [], False), ('', [], False),
    ('gasp', [[.1, .4]], False), ('gasp', None, False)])
def test_two_local_decodes_must_agree(monkeypatch, tmp_path, label, activity, passed):
    r = ambiguous()
    old = copy.deepcopy(r)
    wav = tmp_path/'original.wav'
    with wave.open(str(wav), 'wb') as w:
        w.setparams((1, 2, 16000, 0, 'NONE', 'NONE'))
        w.writeframes(bytes(32 * 32000))
    monkeypatch.setattr(review, '_activity', lambda *a, **kw: activity)
    labels = iter(['upbeat music', 'upbeat music', 'gasp', label])
    monkeypatch.setattr(review, '_window_labels', lambda *a: [next(labels)])
    out = review._recheck_repeat(r, None, wav, None, None, tmp_path)
    assert old == r
    if not passed:
        assert out is r
        return
    assert out['status'] == 'pass' and not out['cues']
    assert out['evidence']['excluded_ambient_annotations'] == old['evidence']['segments']
    assert not out['evidence']['type_of_sound_verified']
    assert 'operator_confirmed_wordless' not in out['evidence']
    windows = out['evidence']['repeat_label_recheck']['windows']
    assert [(w['start'], w['end']) for w in windows] == [(0, 1.5), (29.3, 31.7)]


def test_mix_uses_final_clock_and_does_not_identify_music_or_effects():
    plan = dict(single_video=True, source_scenes=[
        dict(id='C1', seconds=2, sound='숨', music='도입부'),
        dict(id='C2', seconds=2, audio_cue='툭', directed_effect=dict(start_seconds=1))])
    timeline = [dict(id='C1', start=0, seconds=3.5, trim_start=.5, info=dict(duration=4))]
    power = [500**2]*70
    power[52] = 2000**2
    out = measure_mix(None, plan, timeline, power=power)
    assert out['status'] == 'measured' and not out['warnings']
    assert not out['type_of_sound_verified'] and not out['sync_verified']
    a, b = out['events']
    assert (a['start'], a['end'], a['music']) == (0, 1.5, '도입부')
    assert (b['start'], b['end'], b['effect_target'], b['accent_at'], b['offset_ms']) == (1.5, 3.5, 2.5, 2.6, 100)
    assert b['peak_dbfs'] > b['rms_dbfs']


def test_missing_accent_is_advisory_and_unavailable_does_not_block(tmp_path):
    plan = dict(scenes=[dict(id='A', seconds=2, directed_effect=dict(start_seconds=.5))])
    timeline = [dict(id='A', start=0, seconds=2)]
    out = measure_mix(None, plan, timeline, power=[500**2]*40)
    assert out['status'] == 'measured' and out['warnings'] and out['events'][0]['accent_at'] is None
    assert measure_mix(None, plan, timeline, ffmpeg=tmp_path/'missing.exe')['status'] == 'unavailable'
    assert measure_mix(None, plan, timeline, power=[])['status'] == 'unavailable'
