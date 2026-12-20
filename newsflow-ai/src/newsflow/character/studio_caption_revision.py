"""Publish local text corrections against a verified picture, mix and transcript."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import re
import shutil
from tempfile import TemporaryDirectory
import unicodedata

from newsflow.video.ai.clips import probe_clip
from newsflow.video.engine import FFmpegAdapter
from .compose import digest, run
from .registry import safe_path
from .studio_projects import StudioError
from .studio_speech_captions import write_transcript


EDIT_DIRECTORY = re.compile(r"edit-\d+|reviewed-\d+-[0-9a-f]{16}|subtitles-\d+-[0-9a-f]{16}")


def editable(project):
    edit = project.get("edit") or {}
    return bool(project.get("status") == "complete" and project.get("output")
                and edit.get("caption_cues") and edit.get("caption_json_sha256")
                and edit.get("caption_picture") and edit.get("sha256") == project.get("output_sha256")
                and EDIT_DIRECTORY.fullmatch(project.get("caption_directory") or ""))


def save_caption_revision(service,folder,project,data):
    from .studio_film_edit import _write_captions
    if (not editable(project) or set(data) != {"expected_updated_at","expected_sha256","changes"}
            or data["expected_updated_at"] != project["updated_at"] or data["expected_sha256"] != project["output_sha256"]):
        raise StudioError("완성본이 변경되었습니다. 최신 자막을 다시 열어 주세요.")
    prior = project["edit"]
    old = safe_path(folder/project["output"],folder)
    directory = safe_path(folder/project["caption_directory"],folder)
    metadata = safe_path(directory/"captions.json",folder)
    picture = prior["caption_picture"]
    origin = picture.get("directory",directory.name)
    if (not EDIT_DIRECTORY.fullmatch(origin) or picture["file"] not in {"final.mp4","caption-picture.mp4"}
            or digest(old) != project["output_sha256"] or digest(metadata) != prior["caption_json_sha256"]):
        raise StudioError("저장된 영상 또는 자막 원본이 변경되었습니다.")
    master = safe_path(folder/origin/picture["file"],folder)
    if digest(master) != picture["sha256"]:
        raise StudioError("글씨가 없는 편집 원본이 변경되었습니다.")
    cues = json.loads(metadata.read_bytes())["cues"]
    changes = data["changes"]
    if not isinstance(changes,list) or not 1 <= len(changes) <= min(256,len(cues)):
        raise StudioError("수정한 자막을 선택하세요.")
    seen = set()
    for change in changes:
        if not isinstance(change,dict) or set(change) != {"index","text"}:
            raise StudioError("자막 번호와 문구만 수정할 수 있습니다.")
        index, text = change["index"], change["text"]
        if (type(index) is not int or not 0 <= index < len(cues) or index in seen
                or not isinstance(text,str) or not 1 <= len(text.strip()) <= 400
                or any(unicodedata.category(c) in {"Cc","Cf","Cs"} for c in text)):
            raise StudioError("자막 번호 또는 문구를 확인하세요.")
        seen.add(index)
        normalized = " ".join(text.split())
        if normalized == cues[index]["text"]:
            raise StudioError("변경한 문구만 저장할 수 있습니다.")
        cues[index].setdefault("recognized_text",cues[index]["text"])
        cues[index]["text"] = normalized
    revision = project["generation"]+1
    edit_key = sha256(json.dumps([project["output_sha256"],prior["caption_json_sha256"],cues],
                                 sort_keys=True,ensure_ascii=False).encode()).hexdigest()
    dest = safe_path(folder/f"subtitles-{revision}-{edit_key[:16]}",folder)
    target = safe_path(folder/f"final-{revision}.mp4",folder)
    rows = [(c["start"],c["end"],c["text"]) for c in cues]
    if not dest.exists():
        with TemporaryDirectory(dir=folder) as scratch:
            work = Path(scratch)
            pending = work/"render"
            pending.mkdir()
            _write_captions(pending,rows,[c["speaker"] for c in cues],transcript=cues)
            write_transcript(pending,cues)
            movie = pending/"final.mp4"
            if prior["captions_added"]:
                binary = str(FFmpegAdapter.executable("ffmpeg",service.runtime.film.ffmpeg))
                run([binary,"-nostdin","-n","-v","error","-protocol_whitelist","file","-i",str(master),
                     "-protocol_whitelist","file","-i",str(old),"-map","0:v:0","-map","1:a:0","-vf",
                     "subtitles=captions.ass:fontsdir=fonts","-c:v","libx264","-crf","21","-preset","veryfast",
                     "-threads","2","-c:a","copy","-movflags","+faststart",str(movie)],pending)
            else:
                shutil.copyfile(old,movie)
            info = probe_clip(movie,service.runtime.film.ffprobe,max_seconds=prior["media"]["duration"]+.15)
            if (not info["has_audio"] or abs(info["duration"]-prior["media"]["duration"]) > .09
                    or (info["width"],info["height"])!=(prior["media"]["width"],prior["media"]["height"])):
                raise StudioError("수정본의 영상과 음성 길이가 원본과 다릅니다.")
            result = deepcopy(prior)
            for effect in result.get("scene_effects",[]):
                if effect["source"] == "local_cc0":
                    effect.setdefault("directory",directory.name)
            result.update(sha256=digest(movie),media=info,caption_cues=rows,caption_picture={**picture,"directory":origin},
                          caption_json_sha256=digest(pending/"captions.json"),human_quality="not_reviewed")
            (pending/"revision.json").write_text(json.dumps({"key":edit_key,"result":result}),encoding="utf-8")
            pending.rename(dest)
    seal = json.loads(safe_path(dest/"revision.json",folder).read_bytes())
    movie = safe_path(dest/"final.mp4",folder)
    result = seal["result"]
    if seal["key"] != edit_key or digest(movie) != result["sha256"]:
        raise StudioError("이전 자막 저장 결과의 해시를 확인하세요.")
    if target.exists():
        if digest(target) != result["sha256"]:
            raise StudioError("이 버전에 이미 다른 완성본이 있습니다.")
    else:
        try:
            target.hardlink_to(movie)
        except OSError:
            with TemporaryDirectory(dir=folder) as scratch:
                temp = Path(scratch)/"final.mp4"
                shutil.copyfile(movie,temp)
                temp.rename(target)
    project.setdefault("prior_outputs",[]).append(project["output"])
    project.setdefault("caption_revisions",[]).append(dict(previous=project["output"],directory=directory.name,
            original_json_sha256=prior["caption_json_sha256"],generation=revision,changed_indices=sorted(seen)))
    project.update(generation=revision,output=target.name,output_sha256=result["sha256"],edit=result,
                   caption_directory=dest.name,message="수정한 자막으로 새 버전을 저장했습니다.")
