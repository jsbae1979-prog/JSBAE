import os
from array import array
import math
from pathlib import Path
import shutil
import subprocess

import pytest

from newsflow.character.higgsfield_client import MODEL as SEEDANCE
from newsflow.character.studio_audio_policy import scene_audio
from newsflow.character.studio_film import FilmEngine
from newsflow.character.studio_projects import StudioError
from newsflow.character.studio_speech_review import compare_transcript
from newsflow.character.studio_underscore import underscore_mood
from test_character_studio_film import Recorder, image, scene
from test_character_studio_speech_review import transcript


@pytest.mark.parametrize("utterance,confidence,audible,status", [
    ("하하하!", .9, True, "pass"),
    ("와!", .9, True, "pass"),
    ("우와!", .9, True, "pass"),
    ("휴…", .9, True, "pass"),
    ("와, 여기 봐!", .9, True, "mismatch"),
    ("[sigh]", .6, True, "pass"),
    ("야옹", .38, True, "pass"),
    ("네!", .9, True, "mismatch"),
    ("도망가!", .3, True, "uncertain"),
    ("[음악]", .9, False, "mismatch"),
])
def test_wordless_observation(utterance, confidence, audible, status):
    result = compare_transcript([], transcript(utterance, confidence=confidence), 1,
                                [(.1,.9)], .9, wordless=True, audible=audible)
    assert result["status"] == status
    assert result["cues"] == []
    assert result["evidence"]["type_of_sound_verified"] is False


def test_dialogue_with_nonverbal_reaction_only_captions_words():
    result = compare_transcript([{"speaker":"guard","text":"문을 열어요!"}],
                                transcript("헉!", "문을 열어요!"), 2,
                                [(.1,.7),(1.1,1.8)], .9)
    assert result["status"] == "pass"
    assert [cue["text"] for cue in result["cues"]] == ["문을 열어요!"]


def test_music_between_laughs_and_split_reaction_is_not_dialogue():
    from copy import deepcopy
    from newsflow.character.studio_speech_review import reclassify_ambient
    texts = ('(laughs)', '(upbeat music)', '（경쾌한 음악）', '[웃음 소리]', '(laughing)')
    data = transcript(*texts, language='en', confidence=.35)
    result = compare_transcript([], data, 5, [(0, .38), (3.35, 4.01)], .26, wordless=True, audible=True)
    assert result['status'] == 'pass' and result['cues'] == []
    ev = result['evidence']
    assert len(ev['excluded_reactions']) == 3 and len(ev['excluded_ambient_annotations']) == 2
    assert not ev['segments'] and not ev.get('operator_confirmed_wordless')
    old = dict(ev, segments=sorted(ev['excluded_reactions'] + ev['excluded_ambient_annotations'],
                                   key=lambda s: s['start']))
    del old['excluded_reactions'], old['excluded_ambient_annotations']
    report = dict(status='uncertain', cues=[], evidence=old)
    original = deepcopy(report)
    assert reclassify_ambient(report)['status'] == 'pass' and report == original
    old['speech_activity'].append((1.2, 1.6))
    assert reclassify_ambient(report) is None


@pytest.mark.parametrize('sound', ['[놀람]', '(woman laughs)', 'Wow!', 'Yeah!', '야호!', '[환호성]', '- 우와!'])
def test_reaction_beside_music_only_in_wordless_scene(sound):
    data = transcript(sound, '(light music)', language='en')
    assert compare_transcript([], data, 2, [(.1,.7)], .94, wordless=True, audible=True)['status'] == 'pass'
    assert compare_transcript([], data, 2, [(.1,.7)], .94)['status'] != 'pass'
    assert compare_transcript([], data, 2, [(.1,.7)], .94, wordless=True, audible=False)['status'] == 'mismatch'


@pytest.mark.parametrize('speech', ['응', '네!', 'Yeah', 'Wow! Come here!', '야호! 성공이다!',
                                    '[laughs] hello', '(laughs) (speech)', '(웃음]','[foreign speech]',
                                    '[노래 가사]', '이제 시작합니다.', 'This is music.'])
def test_mixed_words_are_not_waived(speech):
    data = transcript('(laughs)', '(upbeat music)', speech)
    result = compare_transcript([], data, 3, [(.1,.5), (2.1,2.7)], .8, wordless=True, audible=True)
    assert result['status'] != 'pass' and not result['cues']
    assert speech in [s['text'] for s in result['evidence']['segments']]


def test_mixed_music_hits_require_consistent_second_decode():
    from newsflow.character.studio_speech_review import compare_music_decode, music_recheck_candidate
    data = transcript('(light music)', '(laughs)', '(upbeat music)', confidence=.49)
    report = compare_transcript([], data, 3, [(1.1,1.3),(2.2,2.6)], .3, wordless=True, audible=True)
    assert report['status'] == 'uncertain' and music_recheck_candidate(report)
    assert compare_music_decode(report, transcript('music', '(light music)'))['status'] == 'pass'
    assert compare_music_decode(report, transcript('music', 'help!')) is report
    report['evidence']['speech_activity'].append((.1,.6))
    assert not music_recheck_candidate(report)


def test_ambiguous_voice_after_laughter_is_not_ignored():
    data = transcript('(laughs)')
    report = compare_transcript([], data, 3, [(.1,.5),(2.2,2.6)], .3, wordless=True, audible=True)
    assert report['status'] == 'uncertain'
    data['transcription'][0]['text'] = 'Yeah!'
    data['transcription'][0]['offsets']['to'] = 3000
    assert compare_transcript([], data, 3, [(0,3)], .3, wordless=True, audible=True)['status'] != 'pass'
    assert compare_transcript([dict(speaker='a', text='안녕')], data, 3, [(0,3)], .3,
                              wordless=True, audible=True)['status'] == 'mismatch'


@pytest.mark.parametrize('second,expected', [('music', 'pass'), ('Someone is speaking', 'uncertain')])
def test_music_only_hit_is_rechecked_locally_before_retake(tmp_path, monkeypatch, second, expected):
    import json
    import wave
    from newsflow.character import studio_speech_review as review
    (tmp_path/'caption-alignment').mkdir()
    for name in ('clip.mp4', 'ffmpeg.exe', 'caption-alignment/whisper-cli.exe',
                 'caption-alignment/ggml-base-q5_1.bin'):
        (tmp_path/name).touch()
    calls = []
    def run(args, folder):
        calls.append(args)
        if len(calls) == 1:
            with wave.open(str(folder/'audio.wav'), 'wb') as wav:
                wav.setparams((1,2,16000,0,'NONE','uncompressed'))
                wav.writeframes(b'\x00\x12' * 16000)
        else:
            label = '(upbeat music)' if len(calls) == 2 else second
            (folder/((args[-1]).name+'.json')).write_text(json.dumps(transcript(label)))
        return ''
    monkeypatch.setattr(review, '_execute', run)
    monkeypatch.setattr(review, '_activity', lambda *_: [(.1,.6)])
    result = review.inspect_speech(tmp_path/'clip.mp4', [], ffmpeg=tmp_path/'ffmpeg.exe', wordless=True)
    assert len(calls) == 3 and result['status'] == expected and result['cues'] == []


@pytest.mark.parametrize('phrase,activity,expected', [
    ('[birds chirping]', [], 'pass'), ('（새소리）', [], 'pass'), ('[birds chirping]', None, 'uncertain'),
    ('[birds chirping]', [(.1,.8)], 'mismatch'), ('birds chirping', [], 'uncertain'),
    ('[birds chirping] 누가 왔어?', [], 'uncertain'), ('[아니]', [], 'uncertain'),
    ('[birds chirping) ', [], 'uncertain'), ('[softly says hello]', [], 'uncertain'),
    ('[냠]', [], 'pass'), ('(철컥)', [], 'pass'), ('냠', [], 'uncertain'),
    ('[냠]', [(.1,.8)], 'mismatch'), ('[냠] 맛있다', [], 'uncertain'),
    ('(upbeat music)', [], 'pass'), ('[soft piano music playing]', [], 'pass'),
    ('(upbeat music)', [(.1,.8)], 'mismatch'), ('[music says hello]', [], 'uncertain'),
])
def test_ambient_annotations_require_exact_labels_and_independent_silence(phrase,activity,expected):
    result = compare_transcript([], transcript(phrase,confidence=.738), 1, activity,.41,wordless=True,audible=True)
    assert result['status'] == expected and not result['cues']
    if expected=='pass':
        assert result['evidence']['excluded_ambient_annotations'][0]['text']==phrase.strip()


@pytest.mark.parametrize('dialogue_enabled', [False, True])
def test_reassess_original_wordless_clip_reuses_verdict_and_preserves_record(tmp_path, dialogue_enabled):
    from copy import deepcopy
    from types import SimpleNamespace
    from newsflow.character.compose import digest
    from newsflow.character.studio_runtime import StudioRuntime
    from newsflow.character.studio_visual_recheck import wordless_candidate
    clip=tmp_path/'s1-t1.mp4'; clip.write_bytes(b'saved media')
    sha=digest(clip)
    original=compare_transcript([],transcript('birds chirping',confidence=.738),1,[],.41,wordless=True,audible=True)
    original['evidence']['segments'][0]['text']='[birds chirping]'
    verdict={'pass':True,'issues':[],'warnings':['부수적 연출 차이']}
    row=dict(id='S01',attempt=1,status='review',clip=clip.name,sha256=sha,seconds=1,
             speech_checked_sha256=sha,quality_message=original['reason'],speech_review=original,
             review=verdict,audio_mode='native')
    scene=dict(id='S01',dialogue=[],characters=[])
    plan=dict(dialogue_enabled=dialogue_enabled,audio_policy_version=2,scenes=[scene])
    receipt=dict(status='received',result=verdict)
    project=dict(status='needs_review',brief={'dialogue_enabled':False},plan=plan,scenes=[row],
                 config={'model':SEEDANCE},ledger={'s1-t1:qc':receipt})
    before=deepcopy(project)
    assert wordless_candidate(project)[0]==0 and project==before
    ambiguous = deepcopy(project)
    ambiguous['brief'].update(subtitles_enabled=False)
    audio = ambiguous['scenes'][0]['speech_review']
    audio['evidence']['segments'][0]['text']='[unknown sound]'
    assert wordless_candidate(ambiguous) is None
    assert wordless_candidate(ambiguous,listening=True)[1]['sha256']==sha
    ambiguous['brief']['dialogue_enabled']=True
    assert wordless_candidate(ambiguous,listening=True) is None
    ambiguous['brief']['dialogue_enabled']=False
    ambiguous['scenes'][0]['speech_checked_sha256']='0'*64
    assert wordless_candidate(ambiguous,listening=True) is None
    project['ledger']['s1-t1:qc']={**receipt,'status':'sending'}
    assert wordless_candidate(project) is None
    project['ledger']['s1-t1:qc']=receipt
    _,updated=wordless_candidate(project)
    row.update(status='downloaded',speech_review=updated,ambient_reassessment={
        'original':original,'sha256':sha,'review_receipt':'s1-t1:qc','pending':True})
    last=tmp_path/'end.png';last.write_bytes(b'local endpoint')
    runtime=StudioRuntime.__new__(StudioRuntime)
    runtime.film=SimpleNamespace(inspect=lambda *a,**k:{'issues':[],'last_frame':str(last)})
    runtime._scene(tmp_path,project,None,None,0,scene,row,None)
    assert row['status']=='approved' and row['speech_cues']==[]
    assert row['ambient_reassessment']['original']==before['scenes'][0]['speech_review']
    assert not row['ambient_reassessment']['pending'] and row['review']==verdict
    assert project['ledger']==before['ledger'] and digest(clip)==sha


def test_wordless_project_prevents_tts_and_uses_native_audio():
    brief = {"audio_preference":"external"}
    plan = {"dialogue_enabled":False}
    assert scene_audio(plan, {"dialogue":[]}, brief, {"audio":True}) == {
        "dialogue_enabled":False,"audio_mode":"native","native_dialogue":[],"external_indices":[]}
    with pytest.raises(StudioError):
        scene_audio(plan, {"dialogue":[{"speaker":"cat","text":"나야."}]}, brief, {"audio":True})
    with pytest.raises(StudioError):
        scene_audio(plan, {"dialogue":[]}, brief, {"audio":False})


def test_wordless_seedance_payload_preserves_action_and_native_audio(tmp_path):
    source = scene(action="move ahead " * 180, genre="mystery", essential_action="lift the latch",
                   audio_mode="native", dialogue_enabled=False, dialogue=[], seconds=5,
                   sound="metal click", vocal_reactions=[{"speaker":"cat","text":"quick gasp"}])
    payload, _ = FilmEngine(lambda _: Recorder()).prepare(SEEDANCE, source, image(tmp_path,"ref.png","blue"),
                            compress=lambda _: "Cat lifts the latch in a close-up.")
    assert payload["generate_audio"] is True
    assert all(item in payload["prompt"] for item in
               ["No intelligible words","metal click","quick gasp","mystery","lift the latch"])


@pytest.mark.parametrize("title_choice,style", [(None,None),(False,"editorial_v3"),(True,"editorial_v3"),
                                                (False,"editorial_v4"),(True,"editorial_v4"),
                                                (False,"editorial_v5"),(True,"editorial_v5")])
def test_wordless_export_preserves_sound_without_sidecars(tmp_path,title_choice,style):
    ffmpeg = os.environ.get("NEWSFLOW_FFMPEG") or shutil.which("ffmpeg")
    ffprobe = os.environ.get("NEWSFLOW_FFPROBE") or shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        pytest.skip("local FFmpeg required")
    film = FilmEngine(None, Path(ffmpeg), Path(ffprobe))
    clip = tmp_path/"native.mp4"
    subprocess.run([ffmpeg,"-v","error","-f","lavfi","-i","testsrc2=s=180x320:r=15,drawbox=0:0:iw:6:white:fill,drawbox=0:314:iw:6:white:fill",
                    "-f","lavfi","-i","sine=f=710","-t","1","-c:v","libx264","-c:a","aac",str(clip)],check=True)
    plan = dict(dialogue_enabled=False,audio_policy_version=2,music_enabled=True,genre="fantasy",
                fixed_top_title=True,title="말 없는 여행",scenes=[dict(id="s1",seconds=1,transition="cut",
                audio_mode="native",dialogue=[],speech_cues=[])])
    if title_choice is not None:
        plan.update(top_title_enabled=title_choice,safe_title_layout=True,screen_title_style=style)
    out = tmp_path/"export"
    result = film.compose(plan,[clip],out)
    assert result["sidecars"] == {} and not list(out.glob("captions.*"))
    assert result["media"]["has_audio"] and result["music"]["mood"] == "dreamy"
    assert not result["voice_added"] and not result["captions_added"]
    assert bool(result.get("top_title")) == (title_choice is True)
    if title_choice:
        assert ("colors" in result["title_layout"]) == (style in ("editorial_v4","editorial_v5"))
        assert ("marker" in result["title_layout"]) == (style=="editorial_v5")
        assert result["timeline"][0]["picture_box"][2] == 1080
        band = result["title_layout"]["band_height"]
        assert result["timeline"][0]["source_crop"] == [0,0,180,320]
        assert result["timeline"][0]["content_box"][1] >= band
        # Inspect the actual encoded extremities. A centre crop loses both.
        visible = subprocess.check_output([ffmpeg,"-v","error","-i",str(out/"final.mp4"),"-an",
                    "-vf",f"crop=200:{1920-band}:440:{band},scale=8:ih","-frames:v","1",
                    "-pix_fmt","gray","-f","rawvideo","pipe:1"])
        assert min(visible[24:56]) > 220 and min(visible[-56:-24]) > 220
        rendered = subprocess.check_output([ffmpeg,"-v","error","-i",str(out/"final.mp4"),"-an",
                    "-vf",f"select='eq(n,0)+eq(n,29)',crop=1080:{band}:0:0,scale=270:48",
                    "-fps_mode","vfr","-pix_fmt","gray","-f","rawvideo","pipe:1"])
        frame = 270*48
        assert len(rendered) == frame*2
        opening, closing = rendered[:frame], rendered[frame:]
        assert max(opening)-min(opening) > 80
        assert sum(abs(a-b) for a,b in zip(opening,closing))/frame < 3
    assert result["sha256"] == film.compose(plan,[clip],out)["sha256"]
    assert not list(out.glob("captions.*"))
    # The native signal must survive in the mixed output alongside the score.
    pcm = subprocess.check_output([ffmpeg,"-v","error","-i",str(out/"final.mp4"),"-ac","1",
                                   "-ar","8000","-f","s16le","pipe:1"])
    window = array("h",pcm)[2000:3600]
    phase = math.tau * 710 / 8000
    level = abs(sum(sample * complex(math.cos(i*phase),math.sin(i*phase))
                    for i,sample in enumerate(window))) / len(window)
    assert level > 100
    assert underscore_mood([{"music":"off"}],"fantasy") is None
def test_disputed_bracket_label_requires_wordless_audio_and_two_clean_windows():
    from newsflow.character.studio_speech_review import compare_background_windows
    ev = dict(engine='whisper.cpp',wordless=True,audible_signal=True,planned=[],speech_activity=[],
              language_probability=.31,segments=[dict(text='[unknown noise]',speech_activity=False)])
    report = dict(status='uncertain',cues=[],evidence=ev)
    for texts in [([],['와']),(['[music]'],['와, 여기 봐']),(['stop'],['와'])]:
        assert compare_background_windows(report,*texts) is report
    assert compare_background_windows(report,['[MUSIC]'],['-와.'])['status']=='pass'
    ev['speech_activity']=[(.1,.4)]
    assert compare_background_windows(report,['[MUSIC]'],['와']) is report


def test_short_music_hit_requires_two_matching_decodes():
    from newsflow.character.studio_speech_review import compare_music_decode
    evidence = dict(engine='whisper.cpp',wordless=True,audible_signal=True,semantic_review_eligible=False,
                    planned=[],speech_activity=[(.1,.73)],segments=[
                        dict(text='(upbeat music)',speech_activity=True,confidence=.477)])
    report = dict(status='uncertain',cues=[],evidence=evidence)
    def confirm(text):
        return compare_music_decode(report,dict(transcription=[dict(text=text)]))
    assert confirm('music')['status']=='pass'
    assert report['status']=='uncertain' and evidence['segments']
    for line in ('Hello music','됐어요','', 'music speaking'):
        assert confirm(line) is report
    for key, value in [('planned',['말']),('speech_activity',[(0,2)]),('wordless',False)]:
        original = evidence[key]
        evidence[key]=value
        assert confirm('music') is report
        evidence[key]=original
    evidence['segments'][0]['speech_activity']=False
    assert confirm('music') is report
    assert compare_music_decode(report,dict(transcription=[dict(text='(gentle piano music)')]),
                                isolated=True)['status']=='pass'
    assert compare_music_decode(report,dict(transcription=[dict(text='(music) welcome')]),
                                isolated=True) is report
    evidence['segments'][0]['text']='(music) please'
    assert confirm('music') is report


