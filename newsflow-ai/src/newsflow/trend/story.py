"""Validated original short-video story; scene audio and visuals stay separate."""
import re
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator, model_serializer
from pydantic_core import PydanticCustomError
from newsflow.intelligence.schema import Scene as SharedScene, Script


class Scene(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    duration_seconds: int = Field(ge=3, le=15)
    visual: str = Field(min_length=1, max_length=200)
    movement: str = Field(min_length=1, max_length=250)
    narration: str = Field(max_length=200)
    caption: str = Field(max_length=150)
    location_link: Literal['same_moment', 'new_place', 'time_jump'] | None = None
    narration_delivery: Literal['conversational', 'curious', 'urgent', 'reflective'] | None = None
    setting: str | None = Field(default=None, max_length=65)
    transition_caption: str | None = Field(default=None, max_length=24)

    @field_validator('setting', 'transition_caption')
    @classmethod
    def single_line_optional(cls, value):
        return (' '.join(value.split()) or None) if value else None

    @model_serializer(mode='wrap')
    def omit_missing_location(self, handler):
        data = handler(self)
        for key in ('setting', 'transition_caption', 'location_link', 'narration_delivery'):
            if data.get(key) is None:
                data.pop(key, None)
        return data

    @field_validator('visual', 'movement', 'narration', 'caption')
    @classmethod
    def single_line(cls, value):
        return ' '.join(value.split())


class CastMember(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    name: str = Field(min_length=1, max_length=30)
    appearance: str = Field(min_length=1, max_length=250)
    species: str | None = Field(default=None, min_length=1, max_length=50, exclude_if=lambda value: value is None)

    @field_validator('name', 'appearance')
    @classmethod
    def single_line(cls, value):
        value=' '.join(value.split())
        if not value: raise ValueError('인물 정보를 확인하세요.')
        return value


def include_described_animals(story):
    """Recover an explicitly described recurring animal in a newly generated story."""
    from .identity_selection import _mentions
    cast = list(story.cast or [])
    visuals = [scene.visual for scene in story.scenes]
    # Free-form species are accepted in cast. For omitted entries only use
    # explicit descriptions following an unambiguous Korean species label.
    pattern = r'(?<![가-힣])(너구리|오소리|라쿤|여우|토끼|고양이|강아지|다람쥐|사슴|호랑이|판다|수달|펭귄)\s*(?:[—–]\s*([^—–]{2,100})\s*[—–]|[（(]([^()（）]{2,100})[)）])'
    for visual in visuals:
        for match in re.finditer(pattern, visual):
            species, dash, bracket = match.groups()
            appearance = (dash or bracket).strip()
            if (len(cast) >= 8 or any(p.name == species or p.species == species or species in p.appearance for p in cast)
                    or not re.search(r'털|얼굴|눈|귀|부리|무늬|꼬리', appearance)
                    or sum(_mentions(species, v) for v in visuals) < 2):
                continue
            cast.append(CastMember(name=species, species=species, appearance=appearance))
    return story.model_copy(update={'cast':cast}) if cast != list(story.cast or []) else story


class Story(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    title: str = Field(min_length=1, max_length=100)
    concept: str = Field(min_length=1, max_length=500)
    visual_style: str = Field(min_length=1, max_length=200)
    duration_seconds: int = Field(ge=15, le=60)
    scenes: list[Scene] = Field(min_length=2, max_length=8)
    cast: list[CastMember] | None = Field(default=None, max_length=8)

    @model_serializer(mode='wrap')
    def legacy_compatible(self, handler):
        result=handler(self)
        if result.get('cast') is None: result.pop('cast',None)
        return result

    @model_validator(mode='after')
    def coherent_timing(self):
        if not (15 <= self.duration_seconds <= 35 or self.duration_seconds in (45, 60)):
            raise PydanticCustomError('story_duration_unsupported', '현재 지원하는 영상 길이를 확인하세요.')
        if sum(scene.duration_seconds for scene in self.scenes) != self.duration_seconds:
            raise PydanticCustomError('story_duration_sum', '장면 길이의 합이 영상 길이와 다릅니다.')
        for value in (self.title, self.concept, self.visual_style):
            if not value.strip():
                raise PydanticCustomError('story_blank_text', '스토리 정보를 확인하세요.')
        if any(not all((scene.visual, scene.movement)) for scene in self.scenes):
            raise PydanticCustomError('story_blank_scene', '장면 지시를 확인하세요.')
        if self.cast is not None and len({x.name.casefold() for x in self.cast}) != len(self.cast):
            raise PydanticCustomError('story_duplicate_cast', '등장인물 이름을 구분하세요.')
        return self


class TrendRenderScene(SharedScene):
    """Only trend stories may have an unspoken visual or dialogue beat."""
    narration: str = Field(max_length=400)
    caption: str = Field(max_length=150)


class TrendRenderScript(Script):
    scenes: list[TrendRenderScene] = Field(min_length=1, max_length=8)


def location_captions(scenes):
    """Attach an editorial cue only to a scripted change of established location."""
    previous = None
    result = []
    for scene in scenes:
        setting = scene.get('setting')
        cue = scene.get('transition_caption')
        result.append(cue if previous and setting and previous != setting and cue else '')
        previous = setting
    return result


def dialogue_caption(scene):
    """Keep selected dialogue or an exact excerpt, never an invented summary."""
    caption = scene.caption.strip()
    if not caption or len(caption) > 80:
        return ''
    pattern = (r"(?:'([^'\n]+)'|\"([^\"\n]+)\"|‘([^’\n]+)’|“([^”\n]+)”)(?=\s*"
               r"(?:이라고|라고|라며|하며|하고|을|를)?\s*[^.!?。\"“”'‘’\n]{0,25}"
               r"(?:말|외치|묻|답|소리|중얼|속삭))")
    quotes = re.findall(pattern, scene.movement)
    for group in quotes:
        for part in group:
            if not part:
                continue
            spoken = ' '.join(part.split())
            if caption == spoken or (len(caption) >= 2 and caption in spoken):
                return caption
    return ''


def restore_spoken_line(scene):
    """Bind an authored conversational caption to a single unambiguous speaking action."""
    line = scene.caption.strip()
    if (not line or len(line) > 80 or line == scene.narration.strip()
            or any(c in scene.movement + line for c in "'\"“”‘’")
            or re.search(r'목소리로|말한다|설명한다|내레이션|나레이션|효과음|^[\[(]', line)
            or not re.search(r'(?:[?!]|(?:요|죠|네|야|게|니다|세요|거든|잖아)[.!…]*)$', line)):
        return scene
    cues = list(re.finditer(r'혼잣말을 한다|(?<![가-힣])(?:말한다|외친다|속삭인다|묻는다|답한다|중얼거린다)', scene.movement))
    if len(cues) != 1:
        return scene
    cue = cues[0]
    verb = '중얼거린다' if cue.group() == '혼잣말을 한다' else cue.group()
    movement = scene.movement[:cue.start()] + f'“{line}”라고 {verb}' + scene.movement[cue.end():]
    if len(movement) > 250:
        return scene
    return scene.model_copy(update={'movement': movement})


def without_narration(story, *, keep_dialogue_captions=False):
    """Remove explanatory speech, optionally retaining only authored dialogue captions."""
    story = Story.model_validate(story)
    scenes = map(restore_spoken_line, story.scenes) if keep_dialogue_captions else story.scenes
    return Story.model_validate({**story.model_dump(), 'scenes': [
        {**scene.model_dump(), 'narration': '',
         'caption': dialogue_caption(scene) if keep_dialogue_captions else ''}
        for scene in scenes]})


def unfinished_dialogue(result, saved_story, first):
    """Recover lines only from the selected draft whose silent version matches this saved plan."""
    if result.get('narration_enabled') is not False:
        return {}
    evidence = result.get('selection_evidence') or {}
    candidates = (evidence.get('candidates') or {}).get('candidates', [])
    chosen = [c for c in candidates if c['id'] == evidence.get('selected_candidate')]
    if len(chosen) != 1:
        return {}
    story = Story.model_validate(chosen[0]['story'])
    review = evidence.get('independent_review')
    if isinstance(review, dict) and (review.get('final_check') is not None
                                     or any('scene_edit' in row for row in review.get('reviews', []))):
        from .creative_pipeline import select_reviewed_candidate
        selected = select_reviewed_candidate(evidence['candidates'], review)
        if selected.id != evidence['selected_candidate']:
            return {}
        story = selected.story
    saved = Story.model_validate(saved_story)
    if without_narration(story) != without_narration(saved):
        return {}
    recovered = without_narration(story, keep_dialogue_captions=True)
    return {i: {'movement': s.movement, 'line': s.caption} for i, s in enumerate(recovered.scenes)
            if i >= first and s.caption and not saved.scenes[i].caption}
