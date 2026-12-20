"""A validated creative brief shared by character image and story generation."""
from pydantic import Field, field_validator

from .duration_plan import DurationPlan
from .registry import CharacterProfile
from .schema import Strict


AUTO_CHARACTER_INSTRUCTION = (
    'Create an original, memorable character and a self-contained short visual story. '
    'Make the first beat immediately understandable, develop one concrete situation '
    'through visible actions and cause-and-effect, and end with a satisfying payoff. '
    'Let genre, mood and visual style suit the concept; do not default to a detective or mystery plot. '
    'Keep the number of locations and recurring props manageable, and describe actions '
    'that can be shown clearly in short clips. Do not make success depend on spoken dialogue. '
    'Return a character profile, a short Korean story topic, a concise English image '
    'prompt, and a duration plan with four visual beats. Select a supported length '
    'that fits the story. Make the image prompt consistent with the profile and '
    'show one full-body character clearly. Do not use existing copyrighted characters, '
    'text, captions, speech bubbles, logos or watermarks in the reference image. '
    'Keep profile.appearance and profile.style_lock entirely in English, without Korean characters. '
    'Keep all text fields single-line and within their schema length limits; '
    'use concise Korean for name, personality, topic and four story beats. '
    'Choose duration_seconds only from the provided options.'
)


class AutoCharacterBrief(Strict):
    profile: CharacterProfile
    topic: str = Field(min_length=1, max_length=60)
    image_prompt: str = Field(min_length=20, max_length=2000)
    story: DurationPlan

    @field_validator('topic', 'image_prompt')
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError('empty creative brief')
        return value.strip()


def planning_payload():
    return {
        'goal': 'Original character short with a clear, visually engaging beginning, development and ending',
        'duration_options': [15, 20, 25, 30, 35, 40, 45, 50, 55, 60],
        'image_format': 'vertical, full body, a single character, clean background',
        'language': 'Korean story and personality; English visual description',
    }


def reference_prompt(brief):
    """Bind the approved visual description to the reference-image request."""
    brief = AutoCharacterBrief.model_validate(brief)
    return (f'{brief.image_prompt}\nCharacter appearance: {brief.profile.appearance}\n'
            f'Visual style: {brief.profile.style_lock}\n'
            'Single original full-body character. No words, captions, speech bubbles, '
            'logos or watermarks.')


def recover_brief(candidate):
    """Recover harmless whitespace errors only; reject missing or invalid facts."""
    def normalize(value):
        if isinstance(value, str): return ' '.join(value.split())
        if isinstance(value, list): return [normalize(item) for item in value]
        if isinstance(value, dict): return {key:normalize(item) for key,item in value.items()}
        return value
    return AutoCharacterBrief.model_validate(normalize(candidate))
