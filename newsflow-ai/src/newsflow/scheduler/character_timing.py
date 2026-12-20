"""Bounded, local timing repair for a received character script."""
from copy import deepcopy
import re
from newsflow.character.episode_policy import total_playback_seconds, valid_playback_seconds
from newsflow.character.episode_service import EpisodeFlow
from newsflow.character.episode_recovery import preview
from newsflow.video_models.catalog import CATALOG, duration_values
from .content_workflow import WorkflowError


def recover_story(service, job_id):
    """Apply only verifiable local repairs to an already received response."""
    job=service.read(job_id)
    feedback=job.get('script_validation_feedback') or []
    if feedback and all(item.get('type')=='edited_duration' for item in feedback):
        return recover_timing(service,job_id)
    if not feedback or any(item.get('field') != ['upload'] or item.get('type') != 'schema_relation' for item in feedback):
        raise WorkflowError('저장된 대본의 확인이 필요합니다.')
    saved=preview(service,job_id)
    candidate=deepcopy(saved['candidate'])
    upload=candidate.get('upload')
    tags=upload.get('hashtags') if isinstance(upload,dict) else None
    if not isinstance(tags,list) or not 3<=len(tags)<=6:
        raise WorkflowError('해시태그 형식을 확인하세요.')
    fixed=[]
    for tag in tags:
        if not isinstance(tag,str) or not re.fullmatch(r'#?[\w가-힣]{1,40}',tag):
            raise WorkflowError('해시태그 형식을 확인하세요.')
        fixed.append(tag if tag.startswith('#') else '#'+tag)
    if fixed==tags: raise WorkflowError('저장된 대본의 확인이 필요합니다.')
    upload['hashtags']=fixed
    EpisodeFlow(service).validate(job,candidate)
    service.recover_story_response(job_id,consent=True,script=candidate,expected_hash=saved['expected_hash'])
    return service.read(job_id)


def recover_timing(service, job_id):
    """Edit only scene durations, then apply the normal saved-response checks."""
    saved = preview(service, job_id)
    job = service.read(job_id)
    feedback = job.get('script_validation_feedback') or []
    if not feedback or any(item.get('type') != 'edited_duration' for item in feedback):
        raise WorkflowError('저장된 대본의 확인이 필요합니다.')
    candidate = deepcopy(saved['candidate'])
    scenes = candidate.get('scenes')
    model = CATALOG.model(job['model'])
    allowed = list(duration_values(model)) if model else []
    if not isinstance(scenes,list) or not scenes or len(scenes) > 60 or not allowed:
        raise WorkflowError('장면 길이를 확인하세요.')
    for _ in range(500):
        current = total_playback_seconds(candidate)
        if abs(current-job['duration']) <= .05:
            break
        target = job['duration']
        best = None
        for i,scene in enumerate(scenes):
            value=scene.get('seconds')
            if type(value) is not int or value not in allowed: raise WorkflowError('장면 길이를 확인하세요.')
            choices=[n for n in allowed if (n>value if current<target else n<value)]
            if not choices: continue
            n=min(choices) if current<target else max(choices)
            scene['seconds']=n
            revised=total_playback_seconds(candidate)
            scene['seconds']=value
            improvement=abs(current-target)-abs(revised-target)
            if improvement>0 and (best is None or improvement>best[0]): best=(improvement,i,n)
        if best is None:
            if valid_playback_seconds(current,job['duration']): break
            raise WorkflowError('대본의 장면 길이를 자동 조정할 수 없습니다.')
        scenes[best[1]]['seconds']=best[2]
    else:
        raise WorkflowError('대본의 장면 길이를 자동 조정할 수 없습니다.')
    EpisodeFlow(service).validate(job,candidate)
    service.recover_story_response(job_id,consent=True,script=candidate,expected_hash=saved['expected_hash'])
    return service.read(job_id)
