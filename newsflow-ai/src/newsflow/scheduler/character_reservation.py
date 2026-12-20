"""Pin a character reference and select an unused topic without provider calls."""
from copy import deepcopy
from hashlib import sha256
import json
import re

from .content_workflow import WorkflowError, PLATFORMS, amount
from newsflow.character.schema import CharacterError

_CHARACTER_ID = re.compile(r'char_[a-f0-9]{32}\Z')


def snapshot_hash(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                             separators=(',', ':')).encode('utf-8')).hexdigest()


def freeze_character(registry, identifier):
    """Capture only a valid registered character; registry verifies the image hash."""
    if not isinstance(identifier, str) or not _CHARACTER_ID.fullmatch(identifier):
        raise WorkflowError('예약할 캐릭터를 확인하세요.')
    try:
        profile = registry.snapshot(identifier)
    except CharacterError:
        raise WorkflowError('캐릭터 참조 이미지를 확인하세요.') from None
    if (not isinstance(profile, dict) or profile.get('id') != identifier
            or type(profile.get('revision')) is not int or profile['revision'] < 1
            or not isinstance(profile.get('reference_image'), dict)
            or not re.fullmatch(r'[a-f0-9]{64}', str(profile['reference_image'].get('sha256', '')))):
        raise WorkflowError('캐릭터 참조 이미지를 확인하세요.')
    return {'character_id': identifier, 'revision': profile['revision'],
            'reference_sha256': profile['reference_image']['sha256'],
            'snapshot_sha256': snapshot_hash(profile), 'profile': deepcopy(profile)}


def verify_character(registry, frozen):
    """Do not silently use a different profile or reference than the reservation."""
    if not isinstance(frozen, dict):
        raise WorkflowError('예약된 캐릭터를 확인하세요.')
    current = freeze_character(registry, frozen.get('character_id'))
    if current != frozen:
        raise WorkflowError('캐릭터 정보가 바뀌었습니다. 예약을 확인하세요.')
    return deepcopy(current['profile'])


def next_topic(topics, character_service, character_id):
    """Select the oldest unused saved topic; historical jobs count as used."""
    if not isinstance(character_id, str) or not _CHARACTER_ID.fullmatch(character_id):
        raise WorkflowError('예약할 캐릭터를 확인하세요.')
    rows = topics.with_usage(character_id, character_service.listing())
    available = [r for r in rows if r.get('character_id') == character_id and r.get('status') == 'new']
    if not available:
        raise WorkflowError('이 캐릭터의 사용하지 않은 주제가 없습니다.')
    selected = min(available, key=lambda r: (r.get('created_at', ''), r.get('id', '')))
    if not re.fullmatch(r'[a-f0-9]{32}', str(selected.get('id', ''))):
        raise WorkflowError('캐릭터 주제를 확인하세요.')
    return deepcopy(selected)


def validate_authorization(schedule, run):
    from newsflow.character.kling import check, snapshot
    policy = (schedule.options or {}).get('character_authorization') if schedule else None
    saved = (run.options or {}).get('character_authorization') if run else None
    flow = (run.options or {}).get('character_workflow') if run else None
    if (not schedule or schedule.status not in {'active','finished'} or not isinstance(policy,dict)
            or policy != saved or not isinstance(flow,dict) or policy.get('version') not in {1,2,3}
            or flow.get('version') != policy.get('version')
            or (policy.get('version') in {2,3} and policy.get('duration_mode') != 'story_auto')
            or policy.get('authorized') is not True or policy.get('mode') != 'character_shorts'):
        raise WorkflowError('캐릭터 예약 범위를 확인하세요.')
    frozen = policy.get('character') or {}
    profile = frozen.get('profile') or {}
    platforms = policy.get('platforms')
    if policy['version'] == 3:
        from newsflow.creation.catalog import validate
        try:
            if frozen or validate('image',policy.get('image_selection')) != policy['image_selection']:
                raise ValueError
        except (ValueError,TypeError):
            raise WorkflowError('캐릭터 이미지 모델 설정을 확인하세요.') from None
    elif (not _CHARACTER_ID.fullmatch(str(frozen.get('character_id','')))
            or profile.get('id') != frozen['character_id'] or profile.get('revision') != frozen.get('revision')
            or (profile.get('reference_image') or {}).get('sha256') != frozen.get('reference_sha256')
            or snapshot_hash(profile) != frozen.get('snapshot_sha256')):
        raise WorkflowError('캐릭터 이미지와 예약 설정을 확인하세요.')
    if (not isinstance(platforms,list) or not platforms or any(p not in PLATFORMS for p in platforms)
            or sorted(set(platforms)) != platforms or amount(policy.get('limit')) <= 0
            or amount(policy['limit']) != amount(flow.get('limit'))):
        raise WorkflowError('캐릭터 이미지와 예약 설정을 확인하세요.')
    try:
        if snapshot(check(policy['settings'])) != policy['settings']:
            raise ValueError('changed')
    except Exception:
        raise WorkflowError('캐릭터 영상 모델 설정을 확인하세요.') from None
    return deepcopy(policy)
