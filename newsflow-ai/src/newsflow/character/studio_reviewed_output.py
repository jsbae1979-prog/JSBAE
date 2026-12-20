"""Register a locally rendered edit solely from this project's verified takes."""
from copy import deepcopy
from hashlib import sha256
import json
import math
from pathlib import Path
import re

from .compose import digest
from .registry import safe_path
from .studio_projects import StudioError
from newsflow.video.ai.clips import probe_clip


def held_video_reviews(project):
    """Only a rejected Claude review of footage already received may be edited offline."""
    pending = {k: v for k,v in project['ledger'].items() if v.get('status') == 'sending'}
    if not pending or not isinstance(project.get("plan"),dict) or not reviewable(project):
        return False
    for key, entry in pending.items():
        detail = entry.get('outcome_diagnostic') or {}
        match = re.fullmatch(r's([1-9]\d*)-t([1-9]\d*):qc(?::[a-f0-9]{16}|:(?:visual2|closing):[a-f0-9]{64})?',key)
        if (not match or not isinstance(detail,dict) or detail.get('http_status') != 400 or detail.get('reason') not in
                {'request_rejected','schema_complexity','schema_invalid','credit_balance_low'}):
            return False
        i = int(match[1])-1
        if i >= len(project['scenes']):
            return False
        row = project['scenes'][i]
        stem = key.split(':')[0]
        video = project['ledger'].get(stem+':video',{})
        if (row.get('clip') != stem+'.mp4' or row.get('attempt') != int(match[2])
                or row.get('video_phase') == 'draft' or not row.get('sha256')
                or not (row.get('receipt') or {}).get('request_id')
                or video.get('status') != 'received' or video.get('result') != row['receipt']):
            return False
    return True


def reviewed_final(project, folder):
    edit = (project.get('reviewed_edits') or [{}])[-1]
    if (project.get('status') != 'complete' or project.get('stage') != 'complete'
            or not project.get('output_sha256') or edit.get('sha256') != project['output_sha256']
            or edit.get('generation') != project.get('generation')
            or project.get('output') != f"final-{project.get('generation')}.mp4"):
        return False
    path = safe_path(folder/project['output'],folder)
    size = ((project.get('edit') or {}).get('media') or {}).get('bytes')
    return path.is_file() and (size is None or path.stat().st_size == size) and path.stat().st_size > 0


def reviewable(project):
    rows = project.get("history",[]) + project.get("scenes",[])
    ids = {r["id"] for r in rows if r.get("video_phase") != "draft" and r.get("clip") and r.get("sha256") and r.get("receipt")}
    scenes = project.get("scenes",[])
    planned = (project.get("plan") or {}).get("scenes") or []
    return (bool(scenes) and [s.get("id") for s in scenes] == [s.get("id") for s in planned]
            and all(s["id"] in ids and s.get("status") != "submitted"
                    and type(s.get("seconds")) in (float,int) and math.isfinite(s["seconds"])
                    and s["seconds"] > 0 for s in scenes))


def suggested_edit(project, *, latest=False):
    if latest:
        recipe = suggested_edit(project)
        takes = project.get("history", []) + project["scenes"]
        changed = False
        for index, (scene, cut) in enumerate(zip(project["scenes"], recipe["scenes"], strict=True), 1):
            if scene["status"] not in {"approved", "review", "downloaded"}:
                continue
            candidates = []
            for row in takes:
                if row["id"] != scene["id"] or type(row.get("attempt")) is not int:
                    continue
                prefix = f"s{index}-t{row['attempt']}"
                receipt = row.get("receipt") or {}
                ledger = project.get("ledger", {}).get(prefix + ":video", {})
                if (row.get("clip") == prefix + ".mp4" and row.get("sha256") and receipt.get("request_id")
                        and ledger.get("status") == "received" and ledger.get("result") == receipt):
                    candidates.append(row)
            if not candidates:
                continue
            take = max(candidates, key=lambda row: row["attempt"])
            sources = [cut.get("audio_file"), *(part.get("file") for part in cut["segments"])]
            attempts = [int(match[1]) for name in sources if name and
                        (match := re.fullmatch(rf"s{index}-t([1-9]\d*)\.mp4", name))]
            if not attempts or take["attempt"] <= max(attempts):
                continue
            recipe["scenes"][index-1] = {"id": scene["id"], "audio_file": take["clip"], "audio_sha256": take["sha256"],
                "segments": [{"file": take["clip"], "sha256": take["sha256"], "start": 0, "end": scene["seconds"]}]}
            voices = {voice["path"]: voice["sha256"] for voice in take.get("voices", [])}
            recipe["voices"] = [voice for voice in recipe["voices"] if not voice["file"].startswith(f"speech-{index}-")
                                or voices.get(voice["file"]) == voice["sha256"]]
            changed = True
        return recipe if changed else None
    previous = (project.get("reviewed_edits") or [{}])[-1]
    if previous.get("recipe") and (previous.get("sha256") == project.get("output_sha256")
            or (project.get("caption_directory") or "").startswith("subtitles-")
            and previous["generation"] < project["generation"]
            and all(any(rev["generation"] == gen for rev in project.get("caption_revisions", []))
                    for gen in range(previous["generation"] + 1, project["generation"] + 1))):
        return deepcopy(previous["recipe"])
    takes = project.get("history",[])+project["scenes"]
    cuts = []
    for row in project["scenes"]:
        candidates = [r for r in takes if r["id"]==row["id"] and r.get("clip") and r.get("sha256") and r.get("receipt")]
        candidates = [r for r in candidates if r.get("video_phase") != "draft"]
        take = min(candidates,key=lambda r:(r["status"]!="approved",-r["attempt"] if r["status"]=="approved" else r["attempt"]))
        cuts.append({"id":row["id"],"segments":[{"file":take["clip"],"sha256":take["sha256"],
                                                "start":0,"end":row["seconds"]}],
                     "audio_file":take["clip"],"audio_sha256":take["sha256"]})
    return {"scenes":cuts,"voices":[]}


def _selected_sources(project, folder, recipe):
    if (not isinstance(recipe,dict) or set(recipe) not in
            ({"scenes","voices"}, {"scenes","voices","original_sound_without_subtitles"})
            or type(recipe.get("original_sound_without_subtitles", False)) is not bool):
        raise StudioError("편집 장면 및 음성 목록을 확인하세요.")
    cuts = recipe["scenes"]
    if (not isinstance(cuts,list) or not all(isinstance(c,dict) for c in cuts)
            or [c.get("id") for c in cuts] != [r["id"] for r in project["scenes"]]):
        raise StudioError("연출 계획 순서대로 모든 장면을 선택하세요.")
    versions = {r["clip"]:r for r in project.get("history",[])+project["scenes"] if r.get("clip")}
    voices, takes = [], []
    for i,(cut, scene) in enumerate(zip(cuts,project["scenes"],strict=True),1):
        segments = cut.get("segments")
        if not isinstance(segments,list) or not 1 <= len(segments) <= 40 or not all(isinstance(s,dict) for s in segments):
            raise StudioError("각 장면의 사용할 영상 구간을 확인하세요.")
        seen = set()
        for source in [*segments,{"file":cut.get("audio_file"),"sha256":cut.get("audio_sha256")}]:
            name = source.get("file")
            if not isinstance(name,str) or not re.fullmatch(rf"s{i}-t[1-9]\d*\.mp4",name):
                raise StudioError("다른 장면이나 외부 파일은 편집할 수 없습니다.")
            row = versions.get(name)
            if not row or row["id"]!=scene["id"] or row.get("sha256")!=source.get("sha256"):
                raise StudioError("저장된 원본 장면과 해시가 다릅니다.")
            if name in seen:
                continue
            seen.add(name)
            prefix = name[:-4]
            ledger = project["ledger"].get(prefix+":video",{})
            receipt = row.get("receipt") or {}
            path = safe_path(folder/name,folder)
            seal = safe_path(path.with_suffix(".receipt.json"),folder)
            proof = json.loads(seal.read_bytes())
            if (row.get("attempt") != int(prefix.split("-t")[1]) or ledger.get("status")!="received"
                    or ledger.get("result")!=receipt or not receipt.get("request_id")
                    or proof.get("request_id")!=receipt["request_id"] or proof.get("model")!=project["config"]["model"]
                    or proof.get("sha256")!=row["sha256"] or digest(path)!=row["sha256"]):
                raise StudioError("공급사 접수 기록과 원본 영상이 일치해야 편집할 수 있습니다.")
        take = versions[cut["audio_file"]]
        takes.append(take)
        names = set()
        for line in take.get("voices",[]):
            name = line.get("path")
            if (not isinstance(name,str) or not re.fullmatch(rf"speech-{i}-[1-9]\d*\.wav",name)
                    or name in names or line.get("scene_id") != scene["id"]
                    or digest(safe_path(folder/name,folder))!=line["sha256"]):
                raise StudioError("음성 원본 해시를 확인하세요.")
            names.add(name)
            voices.append({**line,"path":folder/name})
    return takes, voices


def confirm_sources(project, folder, recipe):
    return _selected_sources(project,folder,recipe)[1]


def _reviewed_plan(project, takes, cuts):
    from .studio_marks import edit_settings, take_marks
    scenes = []
    for original,row,take,cut in zip(project["plan"]["scenes"],project["scenes"],takes,cuts,strict=True):
        scene = {**original,"seconds":row["seconds"],"external_voice":bool(take.get("voices"))}
        # The sound take is a valid source for picture coordinates only for an intact cut.
        parts = cut.get("segments") or []
        if (len(parts)==1 and not parts[0].get("crop") and parts[0].get("start")==0
                and take.get("clip") and parts[0].get("file")==take["clip"] and parts[0].get("sha256")==take.get("sha256")):
            scene.update(take_marks(take))
            end = parts[0]["end"]
            scene["reviewed_marks"] = [m for m in scene["reviewed_marks"] if m["at"] < end]
        else:
            scene.update(reviewed_marks=[], observed_marks=[], recut_picture=True)
        if project["plan"].get("audio_policy_version") == 2:
            mode = take.get("audio_mode", original.get("audio_mode","native"))
            scene.update(audio_mode=mode, speech_cues=[])
            review = take.get("speech_review") or {}
            if mode != "external" and not cut.get("mute_native_audio"):
                checked_hash = take.get("speech_source_sha256") or take.get("speech_checked_sha256")
                if review.get("status") != "pass" or checked_hash != cut["audio_sha256"]:
                    raise StudioError("선택한 촬영분의 실제 음성과 자막을 다시 검수하세요.")
                scene.update(speech_cues=review.get("cues",take.get("speech_cues",[])),
                             speech_source_sha256=cut["audio_sha256"])
        scenes.append(scene)
    return {**project["plan"],**edit_settings(project),"scenes":scenes}


def review_music_only_takes(project, folder, takes, cuts, ffmpeg):
    """Verify already received sound-only media during a local edit, preserving the original verdict."""
    from .studio_speech_review import inspect_speech
    checked = {}
    if project["plan"].get("audio_policy_version") != 2:
        return checked
    for index, (scene, take, cut) in enumerate(zip(project["plan"]["scenes"], takes, cuts, strict=True)):
        previous = take.get("speech_review") or {}
        if (scene.get("dialogue") != [] or take.get("audio_mode") != "native" or cut.get("mute_native_audio")
                or previous.get("status") not in (None, "unavailable", "uncertain")
                or take.get("speech_checked_sha256") not in (None, cut["audio_sha256"])):
            continue
        clip = safe_path(folder / cut["audio_file"], folder)
        if digest(clip) != cut["audio_sha256"]:
            raise StudioError("선택한 영상의 원본 음원이 변경되었습니다.")
        review = inspect_speech(clip, [], ffmpeg=ffmpeg, wordless=True)
        if review["status"] != "pass" or review["cues"]:
            raise StudioError(review["reason"])
        checked[scene["id"]] = {"sha256":cut["audio_sha256"], "result":review}
        takes[index] = {**take, "speech_review":review, "speech_checked_sha256":cut["audio_sha256"]}
    return checked


def save_reviewed(service,folder,project,data):
    from .studio_manual_edit import render_reviewed_cut
    music_only = data.get("music_only") is True
    if music_only:
        prior_edit = project.get("edit") or {}
        if (set(data) != {"music_only","expected_updated_at","reviewed"} or data["reviewed"] is not True
                or data["expected_updated_at"] != project["updated_at"] or project["status"] != "complete"
                or project["plan"].get("dialogue_enabled") is not False or not project.get("output")
                or (prior_edit.get("music") or {}).get("source") != "original_procedural"):
            raise StudioError("음악을 교체할 수 있는 최신 무대사 완성본을 선택하세요.")
        if prior_edit["music"].get("mix") == "audible-v2":
            return
        data = {k:v for k,v in data.items() if k != "music_only"}
        data["recipe"] = suggested_edit(project)
    required = {"reviewed","expected_updated_at","recipe"}
    if (set(data) not in (required, required | {"top_title_enabled"}) or data["reviewed"] is not True
            or ("top_title_enabled" in data and type(data["top_title_enabled"]) is not bool)):
        raise StudioError("원본을 검토한 편집 지시와 작품 버전을 확인하세요.")
    recipe = data["recipe"]
    takes, voices = _selected_sources(project,folder,recipe)
    identity_input = recipe
    title_choice = data.get("top_title_enabled",project["plan"].get("top_title_enabled"))
    corrections = []
    if title_choice is not None:
        identity_input = {"recipe":recipe,"top_title_enabled":title_choice}
        prior_edit = project.get("edit") or {}
        if prior_edit.get("caption_json_sha256") and project.get("caption_directory"):
            metadata = safe_path(folder/project["caption_directory"]/"captions.json",folder)
            if digest(metadata) != prior_edit["caption_json_sha256"]:
                raise StudioError("저장된 자막 원본의 해시가 다릅니다.")
            corrections = [cue for cue in json.loads(metadata.read_bytes())["cues"] if "recognized_text" in cue]
            if corrections:
                identity_input["caption_corrections"] = [{k:v for k,v in c.items() if k != "layout"} for c in corrections]
    if music_only:
        identity_input = {"edit":identity_input,"picture":project["output_sha256"],"music_mix":"audible-v2"}
    elif project.get("config",{}).get("reaction_library_version")==4:
        from .studio_marks import filming_policy
        effects = filming_policy(project)
        if effects:
            # Explicitly saving a reviewed edit may upgrade the local accents.
            # Reading, resuming and reopening an old movie never replace it.
            from .studio_mark_recovery import SCAN_VERSION
            identity_input = {"edit":identity_input,"mark_scan_version":SCAN_VERSION,"effects":effects}
    identity = sha256(json.dumps(identity_input,sort_keys=True,ensure_ascii=False,separators=(",",":")).encode()).hexdigest()
    previous = (project.get("reviewed_edits") or [{}])[-1]
    if previous.get("recipe_sha256")==identity and project.get("output_sha256")==previous.get("sha256"):
        if digest(safe_path(folder/project["output"],folder)) == previous["sha256"]:
            return
        raise StudioError("이미 등록한 편집본의 해시가 변경되었습니다.")
    if data["expected_updated_at"]!=project["updated_at"]:
        raise StudioError("작품 상태가 변경되었습니다. 최신 장면을 확인하세요.")
    revision = project["generation"]+1
    work = safe_path(folder/f"reviewed-{revision}-{identity[:16]}",folder)
    work.mkdir(exist_ok=True)
    checked = review_music_only_takes(project, folder, takes, recipe["scenes"], getattr(service.runtime.film, "ffmpeg", None))
    plan = _reviewed_plan(project,takes,recipe["scenes"])
    if recipe.get("original_sound_without_subtitles"):
        if (plan.get("audio_policy_version") != 2 or recipe["voices"] or
                any(scene["audio_mode"] == "external" or cut.get("mute_native_audio")
                    for scene, cut in zip(plan["scenes"], recipe["scenes"], strict=True))):
            raise StudioError("검수한 촬영 원음이 있는 장면만 원음 편집본으로 저장할 수 있습니다.")
        voices = []
        corrections = []
        plan.update(subtitles_enabled=False, omit_caption_files=True)
        for scene in plan["scenes"]:
            scene.update(audio_mode="native", external_voice=False, speech_cues=[])
    if title_choice is not None:
        from .studio_title_layout import set_project_title_option
        set_project_title_option(project,title_choice)
        plan.update({k:project["plan"][k] for k in ("top_title_enabled","fixed_top_title","safe_title_layout","screen_title_style","title_font_family")
                     if k in project["plan"]})
    if corrections:
        plan["caption_corrections"] = corrections
    result = render_reviewed_cut(service.runtime.film,plan,folder,work,recipe,voices)
    if checked:
        result["local_speech_rechecks"] = checked
    movie = Path(result["file"])
    movie = safe_path(movie if movie.is_absolute() else work/movie,work)
    if music_only:
        from .compose import run
        original = safe_path(folder/project["output"],folder)
        if (digest(original) != project["output_sha256"] or (result.get("music") or {}).get("mix") != "audible-v2"
                or [(s["id"],s["start"],s["seconds"],s["trim_start"]) for s in result["timeline"]]
                != [(s["id"],s["start"],s["seconds"],s["trim_start"]) for s in prior_edit["timeline"]]):
            raise StudioError("현재 영상과 새 음악의 편집 구간을 확인하세요.")
        remixed = safe_path(work / "music-master.mp4",work)
        run([str(service.runtime.film.ffmpeg),"-nostdin","-v","error","-y","-protocol_whitelist","file",
             "-i",str(original),"-protocol_whitelist","file","-i",str(movie),"-map","0:v:0","-map","1:a:0",
             "-c","copy","-movflags","+faststart",str(remixed)],work)
        movie = remixed
        result = {**deepcopy(prior_edit),"music":result["music"],"file":movie.name,"sha256":digest(movie)}
    expected = sum(s["seconds"] for s in plan["scenes"])
    media = probe_clip(movie,service.runtime.film.ffprobe,max_seconds=expected+.15)
    if ((media["width"],media["height"],media["video_codec"])!=(1080,1920,"h264")
            or not media["has_audio"] or abs(media["duration"]-expected)>.15 or digest(movie)!=result["sha256"]):
        raise StudioError("완성본의 소리·길이·화면 규격을 확인하세요.")
    from os import link
    final = safe_path(folder/f"final-{revision}.mp4",folder)
    if final.exists():
        if digest(final)!=result["sha256"]:
            raise StudioError("동일 세대에 다른 편집본이 이미 저장되어 있습니다.")
    else:
        try:
            link(movie,final)
        except OSError:
            from tempfile import TemporaryDirectory
            from shutil import copyfile
            with TemporaryDirectory(dir=folder) as pending:
                copy = Path(pending)/"final.mp4"
                copyfile(movie,copy)
                if digest(copy)!=result["sha256"]:
                    raise StudioError("편집본을 복사하는 중 해시가 달라졌습니다.")
                copy.rename(final)
    if project.get("output"):
        project.setdefault("prior_outputs",[]).append(project["output"])
    project.setdefault("reviewed_edits",[]).append({"generation":revision,"sha256":result["sha256"],
            "recipe_sha256":identity,"recipe":deepcopy(recipe),"source_status":project["status"],
            "source_stage":project["stage"],"source_message":project["message"],"directory":work.name})
    from .studio_marks import completion_message
    project.update(status="complete",stage="complete",message=completion_message("검토한 장면으로 편집본을 저장했습니다.",result),
            generation=revision,output=final.name,output_sha256=result["sha256"],edit=result,current_scene_id=None)
    if result.get("sidecars"):
        project["caption_directory"] = work.name
    else:
        project.pop("caption_directory",None)
