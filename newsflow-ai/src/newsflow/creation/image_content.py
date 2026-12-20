"""Content projection excludes production intermediates; never removes assets."""
import json
import re
from pathlib import Path
from sqlalchemy import or_
from newsflow.db.models import IntelligenceRun


def character_scene_drafts(data_dir):
    # Legacy records predate purpose tags. Resolve only explicit journal IDs,
    # never classify by prompt text, filenames or a character-looking picture.
    root=Path(data_dir)/'character-scene-images'
    ids=set()
    if not root.exists() or root.is_symlink() or root.is_junction():return ids
    for path in root.glob('*.json'):
        if not re.fullmatch(r'[a-f0-9]{32}\.json',path.name) or path.is_symlink():continue
        try:
            if path.stat().st_size>2_000_000:continue
            work=json.loads(path.read_bytes())
            if work.get('id')!=path.stem:continue
            for scene in work.get('scenes',[])+work.get('reference_history',[]):
                for version in scene.get('versions',[]):
                    draft=version.get('draft_id')
                    if type(draft) is int and draft>0:ids.add(draft)
        except (OSError,ValueError,TypeError,AttributeError):continue
    return ids


def content_drafts(query,data_dir):
    purpose=IntelligenceRun.options['purpose'].as_string()
    query=query.where(or_(purpose.is_(None),purpose.not_in(('character_scene','character_reference','trend_scene'))))
    ids=character_scene_drafts(data_dir)
    if ids:query=query.where(IntelligenceRun.id.not_in(ids))
    return query
