"""A local editorial brief for restarting a failed draft from retained reference analysis."""
import re

from pydantic import BaseModel, ConfigDict, Field, field_validator


class EditorialBrief(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, str_strip_whitespace=True)
    premise: str = Field(min_length=3, max_length=250, pattern=r'^[^\x00-\x1f]+$')
    cast_terms: list[str] = Field(min_length=1, max_length=6)

    @field_validator('cast_terms')
    @classmethod
    def check_terms(cls, terms):
        if len(set(terms)) != len(terms) or any(not re.fullmatch(r'[\w가-힣 -]{1,30}', term) or not term.strip() for term in terms):
            raise ValueError('서로 다른 등장인물 또는 동물 종류를 입력하세요.')
        return terms

    def subject(self):
        return {'premise': self.premise, 'required_cast': self.cast_terms, 'source': 'creator',
                'direction': 'Use this approved original premise. For each required_cast term use the exact Korean '
                             'word in its own cast member appearance or species and show that character on screen.'}

    def check_story(self, story):
        matches = []
        for term in self.cast_terms:
            pattern = re.compile(r'(?<!\w)' + re.escape(term) + r'(?!\w)')
            matches.append({m.name for m in story.cast if (m.species == term or m.name == term or pattern.search(m.appearance))
                            and any(m.name in s.visual for s in story.scenes)})
        def assign(index, used):
            return index == len(matches) or any(assign(index+1, used | {name}) for name in matches[index] - used)
        if not assign(0, set()):
            raise ValueError('확정한 등장인물과 동물 종류가 대본의 화면에 모두 등장하는지 확인하세요.')
