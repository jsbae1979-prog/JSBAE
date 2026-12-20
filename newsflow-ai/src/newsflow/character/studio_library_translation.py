"""Translate only library metadata after the saved director plan passes film validation."""
from types import SimpleNamespace
import re

from pydantic import Field, ValidationError

from .schema import Strict
from .studio_director import Text, direct, library_appearance, library_profile, saved_candidate
from .studio_story_direction import PlanConstraint


DIRECTION = ('Translate each supplied visual description faithfully into English, in exactly the supplied order. '
             'Preserve all colors, textures, mood, motion, clothing and visual details. '
             'Return only the English descriptions in english. Add no facts and no other fields.')


class LibraryEnglish(Strict):
    english: list[Text] = Field(min_length=1,max_length=25)


def latest_response(project):
    ledger = project['ledger']
    priors = sorted((int(k.rsplit(':',1)[1]),v) for k,v in ledger.items()
                    if re.fullmatch(r'director:prior:[1-9]\d*',k))
    for _,row in reversed([*priors,(len(priors)+1,ledger.get('director') or {})]):
        if row.get('status') not in ('not_sent','sending'):
            return row
    return {}


def english(value):
    return bool(re.search('[A-Za-z]',value)) and not re.search('[가-힣]',value)


def prepare(folder,project,registry,brief):
    row = latest_response(project)
    if row.get('status') != 'invalid_response' or not brief.get('save_characters'):
        return None
    raw = saved_candidate(folder,project,row.get('response_diagnostic') or {})
    collection = 'scenes' if brief.get('production_mode','precise') == 'precise' else 'clips'
    if not isinstance(raw,dict) or not {'world','cast',collection} <= raw.keys():
        return None
    try:
        plan = direct(SimpleNamespace(generate=lambda *a,**kw:raw),registry,{**brief,'save_characters':False},
                      model=project['config']['director'],request_id=None,consent=True)
        fresh = [m for m in plan['cast'] if not m.get('library_id')]
        fields = {}
        style = plan['world']['visual_style']
        if fresh and not english(style):
            fields['world.visual_style'] = style
        for member in fresh:
            appearance = library_appearance(member)
            if not english(appearance):
                fields['cast.'+member['id']+'.appearance'] = member['appearance']
            # Check the remaining library constraints locally before quoting any translation.
            library_profile({**member,'appearance':appearance if english(appearance) else 'Reference'},
                            style if english(style) else 'Reference')
        if fields and len(fields)<=25:
            return plan,fields
    except (ValueError,TypeError,KeyError,OSError):
        return None
    return None


def token_limit(fields):
    return min(8000,max(256,2*sum(map(len,fields.values()))+64*len(fields)))


def apply(target,result):
    plan,fields = target
    if len(result.english)!=len(fields) or not all(english(s) for s in result.english):
        raise PlanConstraint('캐릭터 보관함 번역의 영어 항목과 개수를 확인하세요.')
    translations = dict(zip(fields,result.english,strict=True))
    for member in plan['cast']:
        if member.get('library_id'):
            continue
        metadata = {}
        if 'world.visual_style' in translations:
            metadata['style_lock']=translations['world.visual_style']
        field = 'cast.'+member['id']+'.appearance'
        if field in translations:
            metadata['appearance']=translations[field]
        if metadata:
            member['library_metadata']=metadata
        try:
            library_profile(member,plan['world']['visual_style'])
        except ValidationError:
            raise PlanConstraint('번역 결과가 캐릭터 보관함의 등록 형식과 맞지 않습니다.') from None
    return plan
