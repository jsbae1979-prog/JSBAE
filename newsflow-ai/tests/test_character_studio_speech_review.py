import pytest
from newsflow.character.studio_speech_review import (
    compare_transcript, inspect_speech, resolve_semantic, review_speech_semantics,
)


def line(speaker, text):
    return {'speaker':speaker,'text':text}


def transcript(*texts, language='ko', confidence=.85):
    return {'result':{'language':language},'transcription':[
        {'text':text,'offsets':{'from':i*1000,'to':(i+1)*1000},
         'tokens':[{'text':text,'p':confidence}]} for i,text in enumerate(texts)]}


def test_native_observed_cues_with_actual_timing_and_planned_roles():
    plan = [line('a','(속으로) 잘 잤어?'), line('b','네.')]
    result = compare_transcript(plan,transcript('잘','잤어?','네!'),3,[(.1,.9),(1.1,1.9),(2.1,2.7)],.99)
    assert result['status'] == 'pass'
    assert result['cues'][-1] == {'speaker':'b','start':2.1,'end':2.7,'text':'네!'}
    assert result['evidence']['actual_speaker_verified'] is False


@pytest.mark.parametrize('texts,activity,expected', [
    (['[음악]'], [], 'pass'), ([], None, 'uncertain'), ([],[(.2,.9)],'uncertain'),
    (['안녕하세요'],[(.2,.9)],'mismatch'), (['안녕하세요'],[],'uncertain'),
])
def test_scenes_without_planned_speech(texts,activity,expected):
    result = compare_transcript([],transcript(*texts),1,activity,.8)
    assert result['status'] == expected
    assert result['cues'] == []


def test_foreign_language_and_low_confidence_are_never_accepted_as_korean():
    plan = [line('a','점심 드셨어요?')]
    foreign = compare_transcript(plan,transcript('Good morning.',language='en'),1,[(.1,.8)],.91)
    assert foreign['status'] == 'mismatch'
    low = compare_transcript(plan,transcript('점심 드셨어요?',confidence=.2),1,[(.1,.8)],.9)
    assert low['status'] == 'uncertain'
    assert resolve_semantic(low,{'status':'pass','reason':'예','planned_line_indices':[0]}) is low
    assert low['cues'] == []


def test_semantic_equivalence_requires_complete_ordered_mapping_and_preserves_observed_words():
    plan = [line('a','지금 자는 겁니까?'),line('b','결과가 나왔습니다.')]
    report = compare_transcript(plan,transcript('지금 자고 있는 겁니까?','결과가 나왔습니다.'),2,None,.98)
    assert report['status'] == 'uncertain' and not report['cues']
    assert report['evidence']['semantic_review_eligible']
    for invalid in ([1,0], [0], [0,0], [-1,0]):
        result = resolve_semantic(report,{'status':'pass','reason':'의미 동일','planned_line_indices':invalid})
        assert result['status'] == 'uncertain' and not result['cues']
    approved = resolve_semantic(report,{'status':'pass','reason':'의미 동일','planned_line_indices':[0,1]})
    assert approved['status'] == 'pass'
    assert approved['cues'][0]['text'] == '지금 자고 있는 겁니까?'


def test_nonidentical_single_stt_segment_cannot_be_split_across_speakers():
    merged = compare_transcript([line('a','여기요.'),line('b','감사합니다.')],
                                transcript('여기요. 감사합니다.'),1,None,.94)
    verdict = {'status':'pass','reason':'대사 확인','planned_line_indices':[0,1]}
    assert not resolve_semantic(merged,verdict)['cues']


def test_missing_local_recognizer_reports_unavailable_without_remote_fallback(tmp_path):
    clip = tmp_path/'old.mp4'
    clip.write_bytes(b'clip')
    assert inspect_speech(clip,[],ffmpeg=tmp_path/'ffmpeg.exe')['status'] == 'unavailable'


def test_semantic_review_is_bounded_and_cannot_repeat_when_resolved():
    from unittest.mock import Mock
    provider = Mock()
    provider.generate.return_value = {'status':'mismatch','reason':'부정 표현이 사라졌습니다.',
                                      'planned_line_indices':[]}
    report = compare_transcript([line('a','가지 마세요')],transcript('가세요'),1,None,.88)
    kwargs = {'model':'test','request_id':'project:s1-t1:speech','consent':True,'max_reserved_usd':.01}
    reviewed = review_speech_semantics(provider,report,**kwargs)
    assert review_speech_semantics(provider,reviewed,**kwargs) is reviewed
    assert reviewed['status'] == 'mismatch' and not reviewed['cues']
    provider.generate.assert_called_once()
    assert provider.generate.call_args.kwargs['max_reserved_usd'] == .01


def test_restarted_worker_reuses_external_wav_and_cached_verdict(app,tmp_path,monkeypatch):
    import json
    import wave
    from types import SimpleNamespace
    from unittest.mock import Mock
    from newsflow.character.studio_projects import Journal, StudioError
    from newsflow.character.studio_runtime import StudioRuntime

    class LocalVoice:
        calls = 0
        def korean_voices(self):
            return [{'name':'test'}]
        def synthesize(self, text, path, voice, speed):
            LocalVoice.calls += 1
            with wave.open(str(path),'wb') as wav:
                wav.setparams((1,2,16000,0,'NONE','uncompressed'))
                wav.writeframes(bytes(32000))

    plan = [line('a','여기서 잡겠습니다.')]
    scene = {'id':'s1','dialogue':plan,'external_indices':[0]}
    p = {'id':'0'*32,'ledger':{},'config':{'director':'fixture'},'approval':{'max_cost_usd':'1'},
         'plan':{'cast':[{'id':'a'}]}}
    report = compare_transcript(plan,transcript('여기서 잡아 드릴게요.'),1,[(.1,.9)],.95)
    observed = Mock(side_effect=[{'status':'unavailable','reason':'도구 없음','evidence':{},'cues':[]},report])
    monkeypatch.setattr('newsflow.video.tts.WindowsTTS',LocalVoice)
    monkeypatch.setattr('newsflow.video.elevenlabs_tts.settings',lambda _: {'enabled':False})
    monkeypatch.setattr('newsflow.character.studio_speech_review.inspect_speech',observed)
    monkeypatch.setattr('newsflow.character.studio_speech_review.speech_review_quote',lambda *_:'.01')
    runtime = StudioRuntime.__new__(StudioRuntime)
    runtime.state = app.state
    runtime.film = SimpleNamespace(ffmpeg=None)
    runtime.authoring = Mock()
    runtime._directed = lambda callback:(callback(),'.001')
    runtime.authoring.generate.return_value = {'status':'pass','reason':'의미가 같습니다.','planned_line_indices':[0]}
    with pytest.raises(StudioError,match='도구 없음'):
        runtime._voices(tmp_path,p,scene,0,Journal(tmp_path,p))
    # Loading from disk reproduces the same path taken by resume after restart.
    recovered = json.loads((tmp_path/'project.json').read_bytes())
    voice, = runtime._voices(tmp_path,recovered,scene,0,Journal(tmp_path,recovered))
    assert voice['speech_cues'][0]['text'] == '여기서 잡아 드릴게요.'
    key = 'speech-check:s1-l1:'+voice['sha256'][:16]
    assert recovered['ledger'][key]['status'] == 'received'
    resumed = json.loads((tmp_path/'project.json').read_bytes())
    assert runtime._voices(tmp_path,resumed,scene,0,Journal(tmp_path,resumed)) == [voice]
    assert observed.call_count == 2 and LocalVoice.calls == runtime.authoring.generate.call_count == 1
    changed = {**scene,'dialogue':[line('a','전혀 다른 대사입니다.')]}
    with pytest.raises(StudioError,match='대사나 화자'):
        runtime._voices(tmp_path,resumed,changed,0,Journal(tmp_path,resumed))
    (tmp_path/voice['path']).write_bytes(b'changed')
    with pytest.raises(StudioError,match='음성 파일'):
        runtime._voices(tmp_path,resumed,scene,0,Journal(tmp_path,resumed))
@pytest.mark.parametrize('echo,second,expected', [
    ('(응답)', '응답', 'pass'), ('응답', '응답', 'uncertain'),
    ('(다른 말)', '응답', 'uncertain'), ('(응답)', '다른 말', 'uncertain'),
])
def test_repeated_unvoiced_annotations_require_all_spoken_turns(echo, second, expected):
    lines = [{'speaker':'a','text':'발견!'}, {'speaker':'b','text':'응답.'}]
    raw = transcript(echo,echo,'발견',second)
    actual = compare_transcript(lines, raw, 4, [(2.1,2.8),(3.1,3.8)], .95)
    assert actual['status'] == expected
    if expected == 'pass':
        assert [cue['text'] for cue in actual['cues']] == ['발견',second]
        assert len(actual['evidence']['excluded_unvoiced_echoes']) == 2
    else:
        assert actual['cues'] == []
