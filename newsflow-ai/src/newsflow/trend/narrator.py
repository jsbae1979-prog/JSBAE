"""Choose one narrator for a film; scene-specific delivery stays with the TTS requests."""
from collections import Counter
import re

DESCRIPTORS = {
    'conversational': ('conversational', 'casual', 'friendly', 'warm', '친근', '대화'),
    'reflective': ('warm', 'tender', 'calm', 'gentle', 'storyteller', '차분', '따뜻'),
    'curious': ('lecturer', 'informative', 'bright', 'curious', 'clear', '명료', '해설'),
    'urgent': ('energetic', 'intense', 'dynamic', 'confident', 'clear', '활기', '긴박'),
}


def voice_choices(voices, fallback):
    """Freeze a small set of Korean-sample account voices with the production quote."""
    candidates = [v for v in voices if v.get('sample_label') == '한국어 샘플'
                  and re.fullmatch(r'[A-Za-z0-9_-]{1,100}', v.get('voice_id') or '')]
    choices = {}
    for tone, words in DESCRIPTORS.items():
        def rank(v):
            name = v['name'].casefold()
            score = max((len(words) - i for i, word in enumerate(words) if word in name), default=0)
            return (score, v['voice_id'] == fallback, v['voice_id'])
        if candidates:
            best = max(candidates, key=rank)
            if rank(best)[0]:
                choices[tone] = best['voice_id']
    return choices


def select_narrator(story, choices, fallback):
    scores = Counter()
    for scene in story.scenes:
        if scene.narration.strip():
            tone = scene.narration_delivery or ('curious' if '?' in scene.narration else 'conversational')
            scores[tone] += len(scene.narration.strip())
    return choices.get(max(scores, key=scores.get), fallback) if scores else fallback
