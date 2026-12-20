from copy import deepcopy
from hashlib import sha256
import json
from types import SimpleNamespace
import wave

import pytest

from newsflow.character import studio_speech_review as speech, studio_manual_edit, studio_reviewed_output as edit
from newsflow.character.studio_projects import StudioProjects, StudioError, ClaudeOutcomeUnknown, save


def test_music_at_decoder_boundaries_requires_audio_evidence(monkeypatch, tmp_path):
    wav = tmp_path / 'input.wav'
    with wave.open(str(wav),'wb') as f:
        f.setparams((1,2,16000,0,'NONE',''))
        f.writeframes(bytes(36*32000))
    parts = [dict(start=t,end=t+2,text='[unknown label]',speech_activity=False) for t in (0,30)]
    ev = dict(engine='whisper.cpp',segments=parts,planned=[],wordless=True,audible_signal=True,
              semantic_review_eligible=False,speech_activity=[],language_probability=.35)
    def check(evidence):
        return speech._recheck_chunk_labels(dict(status='uncertain',cues=[],evidence=evidence),
                                            None,wav,None,None,tmp_path)['status']
    monkeypatch.setattr(speech,'_activity',lambda *a,**kw:[])
    for sounds in (['music','music','music'], ['music','music',''],['music','hello','music'],['no','music','music']):
        results = iter(sounds)
        monkeypatch.setattr(speech,'_window_labels',lambda *a:[next(results)])
        assert check(ev)==('pass' if set(sounds)=={'music'} else 'uncertain')
    for changes in (dict(planned=['hi']), dict(speech_activity=[[1,2]]), dict(language_probability=.8),
                    dict(segments=[parts[0],dict(parts[1],start=29)]),
                    dict(segments=[parts[0],dict(parts[1],text='실제 대사')])):
        assert check({**ev,**changes})=='uncertain'
    monkeypatch.setattr(speech,'_activity',lambda *a,**kw:[[.5,1.]])
    assert check(ev)=='uncertain'


def test_fixed_claude_review_schema():
    from newsflow.character.authoring import request_body
    from newsflow.character.studio_director import SceneReview
    from newsflow.intelligence.provider import Options
    body = request_body('review', {}, SceneReview, Options(model='claude-sonnet-4-6',max_tokens=2000), 'claude_api')
    shape = body['output_config']['format']['schema']
    for obj in (shape, *shape['$defs'].values()):
        assert obj['required'] == list(obj['properties'])
    assert 'comic_cues' in shape['properties']
    assert SceneReview.model_validate({'pass':True,'issues':[],'correction':''}).passed
    assert 'private' not in str(ClaudeOutcomeUnknown('request_rejected',400,['messages','private']))
    assert '입력 자료' in str(ClaudeOutcomeUnknown('request_rejected',400,['messages','private']))


def test_declined_review_edit_is_local_and_reservation_survives(tmp_path,monkeypatch):
    svc=StudioProjects(tmp_path,SimpleNamespace(settings=lambda b:{'model':'fake'},recoverable=lambda p:False,
        film=SimpleNamespace(ffmpeg=None,ffprobe=None)))
    try:
        pid=svc.create({'synopsis':'풍선이 터지는 날','duration_seconds':10})['id']
        folder=svc.folder(pid)
        p=svc.read(pid)
        raw=b'source'
        sha=sha256(raw).hexdigest()
        receipt={'request_id':'receipt'}
        row=dict(id='one',seconds=10,status='downloaded',attempt=1,clip='s1-t1.mp4',receipt=receipt,sha256=sha)
        (folder/row['clip']).write_bytes(raw)
        (folder/'s1-t1.receipt.json').write_text(json.dumps(dict(**receipt,model='fake',sha256=sha)))
        ledger={'s1-t1:video':dict(status='received',result=receipt,bound_usd='1',actual_usd=None),
                's1-t1:qc':dict(status='sending',actual_usd=None,bound_usd='0.3',
                                outcome_diagnostic={'reason':'request_rejected','http_status':400})}
        p.update(status='error',stage='quality',plan={'scenes':[{'id':'one','seconds':10}]},scenes=[row],ledger=ledger)
        save(folder,p)
        def render(engine,plan,folder,work,recipe,voices):
            (work/'final.mp4').write_bytes(b'edited')
            return {'file':'final.mp4','sha256':sha256(b'edited').hexdigest()}
        monkeypatch.setattr(studio_manual_edit,'render_reviewed_cut',render)
        monkeypatch.setattr(edit,'probe_clip',lambda *a,**kw: dict(duration=10,video_codec='h264',width=1080,height=1920,has_audio=True))
        before=svc.view(pid)
        assert before['status']=='needs_confirmation' and before['available_actions']==['save-edit']
        result=svc.command(pid,'save-edit',dict(reviewed=True,expected_updated_at=before['updated_at'],recipe=before['edit_suggestion']))
        assert result['status']=='complete' and result['output_url'] and '미확정' in result['message']
        assert svc.listing()[0]['status']=='complete'
        assert svc.read(pid)['ledger']==ledger and result['project_exposure_usd']=='1.3'
        for action in ('resume','regenerate'):
            with pytest.raises(StudioError):
                svc.command(pid,action,{})
        complete=svc.read(pid)
        for failure in ('timeout','draft','other','missing'):
            broken=deepcopy(complete)
            if failure=='timeout': broken['ledger']['s1-t1:qc']['outcome_diagnostic']={'reason':'timeout'}
            if failure=='draft': broken['scenes'][0]['video_phase']='draft'
            if failure=='other': broken['ledger']['director']=deepcopy(ledger['s1-t1:qc'])
            if failure=='missing': broken['output']='final-99.mp4'
            save(folder,broken)
            assert svc.view(pid)['status']=='needs_confirmation'
            if failure!='missing': assert not svc.view(pid)['available_actions']
    finally:
        svc.close()


@pytest.mark.parametrize('fail_at',[None,0,1,2])
def test_annotation_loop_needs_music_in_all_checks(tmp_path,monkeypatch,fail_at):
    wav=tmp_path/'test.wav'
    with wave.open(str(wav),'wb') as f:
        f.setparams((1,2,16000,0,'NONE',''))
        f.writeframes(bytes(160000))
    parts=[dict(start=i,end=i+.5,text='[잡음]',speech_activity=i==2) for i in range(6)]
    report=dict(status='uncertain',cues=[],evidence=dict(engine='whisper.cpp',planned=[],wordless=True,
            audible_signal=True,semantic_review_eligible=False,language_probability=.3,
            segments=parts,speech_activity=[[2,2.5]]))
    calls=[]
    def decode(*args):
        calls.append(args[-1])
        return [''] if fail_at==len(calls)-1 else ['upbeat music']
    monkeypatch.setattr(speech,'_window_labels',decode)
    for key,value in [('speech_activity',[[2,3]]),('wordless',False),('language_probability',.9)]:
        bad=deepcopy(report)
        bad['evidence'][key]=value
        assert speech._recheck_label_loop(bad,wav,None,None,tmp_path) is bad
    assert not calls
    result=speech._recheck_label_loop(report,wav,None,None,tmp_path)
    assert (result['status']=='pass') == (fail_at is None)
    assert not result['cues'] and report['status']=='uncertain'
