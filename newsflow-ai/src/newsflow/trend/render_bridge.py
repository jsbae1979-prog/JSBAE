"""Translate a validated trend story for the existing video and speech services.

This prepares data only: no model call, file write, or approval is performed.
"""
from newsflow.shortform import allowed_duration
from newsflow.video.ai.costs import clip_seconds
from newsflow.video.ai.policy import check_prompt
from .story import Story, TrendRenderScript


def compile_render(story: Story, model_durations: tuple[int, ...]) -> dict:
    story = Story.model_validate(story)
    if not allowed_duration(story.duration_seconds, True):
        raise ValueError('현재 영상 합성기가 지원하는 전체 길이를 확인하세요.')
    if (not isinstance(model_durations, tuple) or not model_durations or
            any(type(n) is not int or not 1 <= n <= 30 for n in model_durations) or
            tuple(sorted(set(model_durations))) != model_durations):
        raise ValueError('선택한 영상 모델의 장면 길이를 확인하세요.')
    if any(scene.duration_seconds > model_durations[-1] for scene in story.scenes):
        raise ValueError('영상 모델에서 지원하지 않는 장면 길이입니다.')

    content = TrendRenderScript.model_validate({
        'title': story.title, 'hook': story.scenes[0].narration or story.scenes[0].caption or story.title, 'summary': story.concept,
        'scenes': [{'seconds': scene.duration_seconds, 'narration': scene.narration,
                    'caption': scene.caption, 'material': scene.visual} for scene in story.scenes],
    }).model_dump(exclude_none=True)
    start = 0
    scenes = []
    for position, scene in enumerate(story.scenes):
        end = start + 1000 * scene.duration_seconds
        prompt = check_prompt(f'{story.visual_style}. {scene.visual}. Movement: {scene.movement}.')
        scenes.append({'position': position, 'start_ms': start, 'end_ms': end,
                       'narration': scene.narration, 'caption': scene.caption,
                       'prompt': prompt, 'clip_seconds': clip_seconds(scene.duration_seconds, model_durations)})
        start = end
    return {'duration': story.duration_seconds, 'content': content, 'scenes': scenes,
            'visual_style': story.visual_style}
