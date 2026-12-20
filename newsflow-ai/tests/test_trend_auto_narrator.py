from types import SimpleNamespace

from newsflow.trend.narrator import select_narrator, voice_choices


def test_verified_account_voices_match_the_spoken_story():
    voices = [
        dict(voice_id='sola', name='Warm, Clear and Rich', sample_label='한국어 샘플'),
        dict(voice_id='jun', name='Clear Korean Lecturer', sample_label='한국어 샘플'),
        dict(voice_id='other', name='Curious Energetic', sample_label='기본 샘플'),
    ]
    choices = voice_choices(voices, 'sola')
    scene = SimpleNamespace(narration='어떻게 만들어졌을까요?', narration_delivery='curious')
    silent = SimpleNamespace(narration='', narration_delivery='reflective')
    story = SimpleNamespace(scenes=[scene, silent])
    assert select_narrator(story, choices, 'sola') == 'jun'
    scene.narration_delivery = 'reflective'
    assert select_narrator(story, choices, 'jun') == 'sola'
    assert select_narrator(story, {}, 'manual') == 'manual'
    assert select_narrator(SimpleNamespace(scenes=[silent]), choices, None) is None
    assert voice_choices(voices[2:], 'manual') == {}
