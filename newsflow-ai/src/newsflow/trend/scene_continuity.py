"""Keep the visible cast and a reappearing prop consistent in provider shot prompts."""
import re

from newsflow.character.kling import VIDEO_PROMPT_LIMIT
from .identity_selection import _mentions


def identity_appearance(profile):
    """Keep permanent identity; the scene action supplies transient grips and poses."""
    if not profile:
        return ''
    held = re.compile(r'^(?:(?:왼|오른|양|두|한)?손에(?:는|서)?\s|팔짱을\s|(?:holding|carrying|holds|carries)\s)',re.I)
    # Permanent markings and medical aids on a hand are identity details.
    marking = re.compile(r'흉터|점이|문신|의수|손가락이|tattoo|scar|prosthe',re.I)
    parts = [part.strip() for part in re.split(r'[,;·]',profile)]
    return ', '.join(part for part in parts if part and (not held.search(part) or marking.search(part)))


def reaction_sound(payload, scene):
    """The same sealed shot feeds preview, submission, retakes and video extension."""
    if not scene.get('audible_reactions') or not payload.get('prompt') or not (
            payload.get('sound') == 'on' or payload.get('generate_audio') is True):
        return payload
    from newsflow.character.reaction_audio import REACTION_CUE, SHORT_CUE

    def directed(text, limit):
        for cue in (REACTION_CUE, SHORT_CUE, '표정에 맞춘 감탄사·웃음·한숨.'):
            if text.startswith(cue):
                return text
            if len(text) + len(cue) + 1 <= limit:
                return cue + ' ' + text
        return text

    result = {**payload, 'prompt': directed(payload['prompt'], VIDEO_PROMPT_LIMIT)}
    if payload.get('multi_shots') and payload.get('multi_prompt'):
        result['multi_prompt'] = [{**shot, 'prompt': directed(shot['prompt'],512)}
                                  for shot in payload['multi_prompt']]
    return result


def preserve_appearance(payload, prompt, scene, direction, story, original_scene):
    original = payload.get('prompt')
    payload = reaction_sound(payload, scene)
    if not scene.get('appearance_continuity'):
        return payload
    prop = direction.get('recurring_prop')
    cast = [p for p in story.get('cast') or []
            if _mentions(p['name'], original_scene['visual'])]
    if not prop and not cast:
        return payload
    fixed = ' Keep wardrobe and object depth, outline and attachment across cuts unless changed on screen.'
    details = ([prop['appearance']] if prop else []) + [p['name'] + ': ' + identity_appearance(p['appearance']) for p in cast]
    animals = [p for p in cast if p.get('species')]
    if animals:
        fixed = ' Match the reference animal: species, face mask, ears, muzzle and body size.'
        details = [p['name'] + ' (' + p['species'] + '): ' + identity_appearance(p['appearance']) for p in animals] + details

    def add(text, limit):
        remaining = limit - len(text)
        if remaining < len(fixed):
            return text
        extra = fixed
        for detail in details:
            if len(extra) + len(detail) + 1 <= remaining:
                extra += ' ' + detail
        return text + extra

    if payload.get('multi_shots') and payload.get('multi_prompt'):
        return {**payload, 'multi_prompt': [{**shot, 'prompt': add(shot['prompt'], 512)}
                for shot in payload['multi_prompt']]}
    if original == prompt:
        return {**payload, 'prompt': add(payload['prompt'], VIDEO_PROMPT_LIMIT)}
    return payload
