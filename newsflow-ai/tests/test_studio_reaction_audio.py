from newsflow.character.studio_film import _performance
from newsflow.character.studio_audio_policy import scene_audio
from newsflow.trend.scene_continuity import preserve_appearance
from newsflow.character.reaction_audio import wants_quiet


def test_no_dialogue_is_not_mute_and_each_shot_has_one_reaction():
    scene = dict(dialogue=[], dialogue_enabled=False,
                 vocal_reactions=[dict(speaker='민아', shot_id='2', text='와!')])
    prompt = ' '.join(_performance(scene, True, '2'))
    assert '민아' in prompt and '와!' in prompt and 'No intelligible words' in prompt
    assert 'Do not speak these words' not in prompt and '웃음' not in prompt
    assert '와!' not in ' '.join(_performance(scene, True, '1'))
    assert 'No vocal reactions.' in _performance(dict(scene, audible_reactions=False), True)
    assert not wants_quiet('내레이션과 대사 없이 놀란다')
    assert wants_quiet('사람 목소리 없이')


def test_dubbed_actor_keeps_verified_reaction_track_without_music():
    plan = dict(cast=[dict(id='a',voice_id='fixed')], audible_reactions=True, music_enabled=False)
    scene = dict(characters=['a'],dialogue=[dict(speaker='a', text='안녕하세요')])
    route = scene_audio(plan,scene,{},dict(audio=True,native_spoken_prompt=True))
    assert route['audio_mode']=='hybrid' and not route['native_dialogue'] and route['external_indices']==[0]
    assert scene_audio(plan,scene,{},dict(audio=False))['audio_mode']=='external'
    assert scene_audio(dict(plan,audible_reactions=False),scene,{},dict(audio=True))['audio_mode']=='external'


def test_reaction_cue_on_trend_cut_and_motion_continuation_preserves_original():
    base = dict(prompt='script',sound='on',multi_shots=True,
                multi_prompt=[dict(prompt='close',duration=3),dict(prompt='x'*480,duration=4)])
    def render(item, enabled):
        return preserve_appearance(item,'script',dict(audible_reactions=enabled),{},{},{})
    assert render(base,False) == base
    assert render(dict(base,sound='off'),True)['prompt']=='script'
    updated=render(base,True)
    assert '감탄사' in updated['prompt']
    for shot in updated['multi_prompt']:
        assert '감탄사' in shot['prompt'] and len(shot['prompt'])<=512
    assert updated['multi_prompt'][1]['prompt'].endswith('x'*480)
    assert base['multi_prompt'][0]['prompt']=='close'
    assert render(dict(prompt='continue',generate_audio=True),True)['prompt'].endswith(' continue')


def test_precise_shots_legacy_and_silent_settings():
    from newsflow.character.precision_contract import motion_rows
    shot = dict(characters=['lead'],motion='looks up',motion_camera='static',continuity='cut',
                no=1,seconds=5,sound='wind')
    cast = {'lead':dict(name_ko='보리',appearance='rabbit')}
    def make(on, enabled):
        return motion_rows(dict(style='3D'), cast, [shot], dict(sound=on), reactions=enabled)[0]['prompt']
    assert '감탄사' in make('on',True) and 'wind' in make('on',True)
    assert 'Silent video' in make('off',True) and '감탄사' not in make('off',True)
    assert 'no voices' in make('on',False)
