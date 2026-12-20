"""Structured story-first duration selection for future character episodes."""
from typing import Literal
from pydantic import Field, field_validator
from .schema import Strict, CharacterError
from .kling import validate as validate_settings
from newsflow.video_models.catalog import CATALOG, duration_values

DURATION_INSTRUCTION = (
    'You plan a concise character short. Read the topic and character personality, '
    'then choose a duration that gives the setup, escalation, reaction and ending '
    'enough time without padding. Choose one of the supported durations. '
    'Outline four distinct visual beats in Korean. Do not invent factual claims.'
)


class DurationPlan(Strict):
    duration_seconds: Literal[15, 20, 25, 30, 35, 40, 45, 50, 55, 60]
    setup: str = Field(min_length=1, max_length=140)
    escalation: str = Field(min_length=1, max_length=140)
    reaction: str = Field(min_length=1, max_length=140)
    ending: str = Field(min_length=1, max_length=140)

    @field_validator('setup', 'escalation', 'reaction', 'ending')
    @classmethod
    def nonblank(cls, value):
        if not value.strip(): raise ValueError('empty story beat')
        return value.strip()


def apply_duration(settings, planned):
    """Keep the selected provider/model and validate its actual duration contract."""
    try:
        plan = DurationPlan.model_validate(planned)
        chosen = validate_settings({**settings, 'duration':plan.duration_seconds})
        model = CATALOG.model(chosen['video_model'])
        if not model or not duration_values(model): raise ValueError('model')
        return chosen, plan.model_dump()
    except (ValueError, TypeError, KeyError, CharacterError):
        raise CharacterError('provider') from None


def planning_payload(profile, topic):
    """Keep the planning request focused on the selected character and story."""
    if not isinstance(profile,dict) or not isinstance(topic,str) or not 1<=len(topic.strip())<=150:
        raise CharacterError('provider')
    name, personality = profile.get('name_ko'), profile.get('personality')
    if (not isinstance(name,str) or not name.strip() or len(name)>60 or
            not isinstance(personality,str) or not personality.strip() or len(personality)>800):
        raise CharacterError('provider')
    return {'character':{'name':name,'personality':personality}, 'topic':topic.strip(),
            'duration_options':[15,20,25,30,35,40,45,50,55,60],
            'guidance':'한 가지 사건의 전개와 결말이 자연스러운 최소 길이를 고르세요.'}
