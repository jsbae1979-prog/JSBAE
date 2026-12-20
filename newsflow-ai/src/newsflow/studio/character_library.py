"""Project the Character Shorts Studio's committed edits into the video library."""
import re
from stat import S_ISREG

from newsflow.character.registry import safe_path
from newsflow.character.studio_covers import public as project_covers


def committed_movie(studio, project_id):
    """Resolve only the current committed cut, including during a pending retake."""
    project = studio.read(project_id)
    if project['id'] != project_id or project.get('trashed') or project.get('deleted'):
        raise ValueError('삭제된 작품입니다.')
    filename = project.get('output') or next(reversed(project.get('prior_outputs', [])), '')
    if not re.fullmatch(r'final-[1-9][0-9]*\.mp4', filename) or not re.fullmatch(
            '[a-f0-9]{64}', project.get('output_sha256') or ''):
        raise ValueError('저장된 완성본이 없습니다.')
    info = safe_path(studio.folder(project_id) / filename, studio.root).stat()
    if not S_ISREG(info.st_mode) or not info.st_size:
        raise ValueError('완성 영상을 열 수 없습니다.')
    return project, filename


def completed_movies(studio, image_studio, hidden):
    if studio is None:
        return []
    result = []
    for manifest in studio.root.glob('*/project.json'):
        project_id = manifest.parent.name
        key = 'character-studio:' + project_id
        if not re.fullmatch('[a-f0-9]{32}', project_id) or key in hidden:
            continue
        try:
            project, filename = committed_movie(studio, project_id)
            title = str(project['title'])[:150]
            updated = project.get('updated_at') or project['created_at']
        except (OSError, ValueError, TypeError, KeyError):
            continue
        covers = project_covers(manifest.parent,project)
        poster = covers.get("cover_urls",{}).get(covers.get("cover_selected"))
        assets = getattr(getattr(image_studio, 'images', None), 'assets', None)
        if not poster and assets is not None:
            for scene in project.get('scenes') or []:
                name = scene.get('preview_asset') if isinstance(scene, dict) else None
                if not isinstance(name, str) or not re.fullmatch(r'studio-[a-f0-9]{64}\.png', name):
                    continue
                try:
                    if safe_path(assets / name, assets).is_file():
                        poster = '/image-studio/assets/' + name
                        break
                except (OSError, ValueError):
                    continue
        route = '/studio/characters?project=' + project_id
        result.append({'id': key, 'kind': 'character', 'title': title, 'technicalStatus': 'completed',
                       'updatedAt': updated, 'sourceLabel': '캐릭터 쇼츠 제작실', 'href': route,
                       'studioUrl': route, 'thumbnailUrl': poster,
                       'mediaUrl': f'/api/character-studio/projects/{project_id}/assets/{filename}',
                       'contentReviewStatus': 'review_required', 'publishApprovalStatus': 'separate_approval_required'})
    return result
