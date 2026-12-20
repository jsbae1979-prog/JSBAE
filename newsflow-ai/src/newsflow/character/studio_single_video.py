"""Allocate provider clips and pack precise Kling 4.5 shots into one timed request."""
import re
from copy import deepcopy

from .studio_kling45 import K45, check_prompt
from .studio_story_direction import PlanConstraint


def clip_lengths(model: str, total: int) -> list[int]:
    """Balance the fewest paid takes, independent of the number of story beats."""
    from .studio_film import capabilities
    if type(total) is not int or not 3 <= total <= 180:
        raise PlanConstraint("영상 길이를 3~180초 범위에서 선택하세요.")
    allowed = capabilities(K45 if model == "auto" else model)["durations"]
    # Also works for a catalogue whose available durations have gaps. For the
    # same count, minimizing squared length avoids a very short final clip.
    best = {0: (0, 0, ())}
    for seconds in range(1, total + 1):
        choices = []
        for n in allowed:
            if seconds - n in best:
                count, cost, lengths = best[seconds - n]
                choices.append((count + 1, cost + n * n, lengths + (n,)))
        if choices:
            best[seconds] = min(choices)
    if total not in best:
        raise PlanConstraint("선택한 모델의 촬영 길이로 전체 시간을 구성할 수 없습니다.")
    return sorted(best[total][2], reverse=True)


def _planned_clips(plan):
    return bool(plan and plan.get("scenes")
                and plan["scenes"][0].get("production_mode") in ("auto", "storyboard"))


def enabled(brief):
    return brief.get("model") == K45 and brief.get("kling_timeline_version") == 1


def single(p):
    if not enabled(p.get("brief", {})) or p.get("config", {}).get("model") != K45:
        return False
    seconds = p["brief"].get("duration_seconds") or sum(
        s["seconds"] for s in (p.get("plan") or {}).get("scenes", []))
    return 3 <= seconds <= 45


def schedule(sections):
    from .studio_film import _shot_durations
    timeline, turns, reactions = [], [], []
    cursor = 0
    for part in sections:
        shots = part.get("shots") or [part]
        if part.get("shots") and (part.get("resolved_directing_style") or any(s.get("seconds") for s in shots)):
            from .studio_direction_style import shot_seconds
            durations = shot_seconds(part)
        else:
            durations = _shot_durations(part) if part.get("shots") else [part["seconds"]]
        if (not durations or any(type(n) is not int or n < 1 for n in durations)
                or sum(durations) != part["seconds"]):
            raise PlanConstraint("촬영 숏의 시간·발화 분량을 장면 길이에 맞춰 주세요.")
        order = {}
        for shot, duration in zip(shots, durations, strict=True):
            order[shot["id"]] = len(timeline)
            timeline.append({"id":f"Q{len(timeline)+1}", "scene_id":part["id"], "start":cursor,
                             "end":cursor+duration, "action":shot["action"], "camera":shot["camera"]})
            if part.get("shots") and shot.get("direction"):
                timeline[-1]["direction"] = shot["direction"]
            cursor += duration
        for key, dest in (("dialogue", turns), ("vocal_reactions", reactions)):
            last = min(order.values())
            for line in part.get(key, []):
                position = order.get(line["shot_id"], -1) if line.get("shot_id") else last
                if position < last:
                    raise PlanConstraint("대사의 화자 순서와 촬영 숏을 맞춰 주세요.")
                dest.append({**line, "shot_id": timeline[position]["id"]})
                last = position
    return timeline, turns, reactions


def pack(p):
    from .studio_projects import StudioError
    plan = p.get("plan")
    # Flexible plans already contain one record per provider request. Packing
    # again would impose a fictitious shot timeline and change approved audio.
    if not plan or _planned_clips(plan) or not single(p) or plan.get("single_video"):
        return
    sources = plan["scenes"]
    if (not sources or any(r["status"] != "planned" or r.get("receipt") for r in p["scenes"])
            or any(k.endswith(":video") for k in p["ledger"])):
        raise StudioError("기존 촬영 기록이 있어 단일 영상으로 다시 묶을 수 없습니다.")
    timeline, dialogue, reactions = schedule(sources)
    duration = timeline[-1]["end"]
    if duration != (p["brief"].get("duration_seconds") or duration) or not 3 <= duration <= 45:
        raise StudioError("전체 숏 합계가 단일 촬영 시간과 다릅니다.")
    first, last = sources[0], sources[-1]
    take = deepcopy(first)
    if plan.get("resolved_directing_style"):
        from .studio_direction_style import rhythm_notes
        take["resolved_directing_style"] = plan["resolved_directing_style"]
        rhythm_notes(plan, timeline)
    for field in ("story_scene_id", "acting", "staging", "directed_effect", "music"):
        take.pop(field, None)
    for field in ("end", "required_end_relation", "end_image_needed", "camera_end"):
        take[field] = last.get(field, False if field == "end_image_needed" else "")
    for field in ("cast_identity", "cast_voice_profiles"):
        take[field] = {k:v for part in sources for k,v in part.get(field, {}).items()}
    take.update(seconds=duration, characters=list(dict.fromkeys(c for s in sources for c in s["characters"])),
                transition="cut", cut_type="multi_shot" if len(timeline)>1 else "camera_cut",
                shot_timeline=timeline, dialogue=dialogue, vocal_reactions=reactions, shots=[], caption="")
    plan.update(source_scenes=sources, scenes=[take], single_video=True)
    p["scenes"] = [{"id":take["id"], "seconds":duration, "caption":"", "status":"planned", "attempt":1}]


def valid_take(p, index, duration):
    plan = p.get("plan") or {}
    if _planned_clips(plan):
        scenes = plan["scenes"]
        brief = p["brief"]
        if not 0 <= index < len(scenes) or len(scenes) != len(p["scenes"]):
            return False
        total = brief.get("duration_seconds") or sum(s["seconds"] for s in scenes)
        lengths = clip_lengths(p["config"]["model"], total)
        return (duration == scenes[index]["seconds"] and len(lengths) == len(scenes)
                and all(s.get("production_mode") == brief.get("production_mode")
                        and s["id"] == row["id"] and s["seconds"] == row["seconds"] == target
                        and s.get("clip_number") == i and s.get("clip_count") == len(scenes)
                        for i, (s, row, target) in enumerate(zip(scenes, p["scenes"], lengths, strict=True), 1)))
    if not single(p):
        return True
    if (index != 0 or not plan.get("single_video") or not plan.get("source_scenes")
            or len(plan["scenes"]) != 1 or len(p["scenes"]) != 1):
        return False
    scene = plan["scenes"][0]
    timeline, turns, reactions = schedule(plan["source_scenes"])
    return (timeline == scene["shot_timeline"] and turns == scene["dialogue"]
            and reactions == scene["vocal_reactions"] and p["scenes"][0]["id"] == scene["id"]
            and timeline[-1]["end"] == duration == scene["seconds"] == p["scenes"][0]["seconds"]
            == (p["brief"].get("duration_seconds") or duration))


def public_timeline(p, include_script):
    plan = p.get("plan") or {}
    flexible = _planned_clips(plan)
    if not single(p) and not flexible:
        return {}
    sent = [k for k, v in p["ledger"].items() if re.fullmatch(r"s\d+-t\d+(?::draft)?:video", k)
            and v.get("status") not in ("not_sent", "reserved")]
    finalized = sum(":draft:" not in k for k in sent) if p["config"].get("kling_mode")=="draft" else 0
    data = {"single_video":True, "video_generations":len(sent)-finalized, "video_finalizations":finalized}
    if flexible:
        data["single_video"] = len(plan["scenes"]) == 1
        return data
    if include_script and plan.get("single_video"):
        data["shot_timeline"] = plan["scenes"][0]["shot_timeline"]
    elif include_script and p.get("stage")=="plan" and plan.get("scenes") and not sent:
        # Let users inspect planned cuts before a paid audit. Don't pack the
        # real take until the audit succeeds, or alter its source fingerprint.
        try:
            data["shot_timeline"] = schedule(plan["scenes"])[0]
        except (KeyError, ValueError, TypeError, AttributeError, IndexError):
            pass
    return data


def timed_scene(plan, scene):
    from .studio_endpoint import shooting_scene
    parts = [shooting_scene(plan, part, {}, None) for part in plan["source_scenes"]]
    return {**scene, "timed_sections":parts, "timed_world":plan.get("world", {}), "timed_story":plan.get("story") or {},
            "timed_cast":plan["cast"], "end_props":parts[-1].get("end_props", [])}


def _lead_bridge(scene):
    """Reinforce an existing middle beat, never invent a new entrance, cut or contact."""
    from .studio_direction_style import FAST
    parts = scene["timed_sections"]
    if scene.get("resolved_directing_style") not in FAST or len(parts) < 3:
        return {}
    lead = (parts[0].get("acting") or {}).get("actor")
    if not lead or lead != (parts[-1].get("acting") or {}).get("actor"):
        return {}
    actor = next((a for a in scene["timed_cast"] if a.get("id")==lead), {})
    name = actor.get("name")
    if not name or sum(a.get("name")==name for a in scene["timed_cast"]) != 1:
        return {}
    middle = parts[1:-1]
    if sum(p["seconds"] for p in middle) < 8:
        return {}
    if any((p.get("acting") or {}).get("actor")==lead or
           any(name in shot["action"] or lead in shot["action"] for shot in p.get("shots") or [p])
           for p in middle):
        return {}
    targets = {b["id"]:b.get("goal") for b in scene.get("timed_story",{}).get("scenes",[])}
    for part in middle:
        if lead not in part.get("characters",[]) or name not in (part.get("positions") or ""):
            continue
        if re.search(r"화면 밖|프레임 밖|off[- ]?screen|보이지 않",part["positions"],re.I):
            continue
        shots = [s for s in scene["shot_timeline"] if s["scene_id"]==part["id"]]
        # The opening pose and the decisive end detail have priority.
        candidates = [s for s in shots[1:-1] if s["end"]-s["start"] >= 2]
        goal = targets.get(part.get("story_scene_id"))
        if candidates and goal:
            shot = max(candidates,key=lambda s:s["end"]-s["start"])
            timing = ("한 박자 늦게 수습을 시도하는" if scene["resolved_directing_style"] == "slapstick"
                      else "사건의 진행 방향으로 즉각 대응하는")
            return {shot["id"]: f"{name}의 목표({goal}): 첫 구도와 등장 시점을 지킨 뒤, 기존 위치에서 "
                    f"몸의 중심을 옮겨 {timing} 반응을 같은 화면에 담는다. 기존 동선·손에 든 소품·주요 행동을 "
                    "유지한다. 등장 전이거나 보이지 않는 위치라면 사건의 움직임만 따른다."}
    return {}


def compile_prompt(scene, audio, *, compact=False):
    from .studio_film import _performance, _staging_lines, uses_native_music
    sections = scene["timed_sections"]
    timeline = scene["shot_timeline"]
    if timeline != schedule(sections)[0] or timeline[-1]["end"] != scene["seconds"]:
        raise PlanConstraint("시간대별 숏과 촬영 요청 길이가 일치하지 않습니다.")
    lines = [(f"One {scene['seconds']}s vertical 9:16 film. Follow timed camera cuts and action in order. "
             "Keep identities, relative scale, wardrobe and prop states across shots unless explicitly changed. "
             "No baked titles, captions, subtitles or watermarks. Keep environmental and action sounds.")]
    if scene.get("dialogue_enabled") is False and scene.get("audible_reactions", True):
        lines.append("No monologue or voiceover. Preserve appropriate laughs, cries, gasps, sighs, breathing, exertion and animal calls.")
    def describe(row, keys):
        seen = set()
        for key in keys:
            value = row.get(key)
            if value and str(value) not in seen:
                seen.add(str(value))
                lines.append(f"{key}: {value}")
    reframed = scene.get("moderation_reframe")
    bridges = _lead_bridge(scene) if reframed else {}
    if reframed:
        lines.append("The correction applies only to the specified detail. Keep the original shot rhythm, "
                     "cause before reaction, and each attempt and consequence. Treat the outline as context: "
                     "reveal the payoff only at its scheduled beat. Preserve the early visual clue and its callback.")
        describe(scene, ("correction",))
    describe(scene, ("genre", "secondary_genre"))
    if style := scene.get("resolved_directing_style"):
        from .studio_direction_style import FAST, PROFILES
        lines.append(f"Direction: {style}. {PROFILES[style]}")
        lines.append("Start in the triggering pose, not the outcome. Cut only on motive, preserve screen direction. "
                     "No speed-up, random shake or spinning. Sync reaction sounds and effects to visible contact.")
        if style in FAST:
            lines.append("Hook in 1-2s. Chain choices into escalating consequences. Brief reaction holds; "
                         "let the final reveal read. Drop the mix briefly before a surprise and accent the payoff.")
    if style or reframed:
        describe(scene.get("timed_story",{}), ("summary","hook","climax","twist","payoff","punchline","ending"))
    world = scene["timed_world"]
    if reframed and world.get("visual_style"):
        world = {**world,"visual_style":re.sub(r"Pixar-adjacent", "original", world["visual_style"],flags=re.I)}
    describe(world, world.keys())
    for actor in scene["timed_cast"]:
        describe(actor, ("id", "name", "role", "appearance", "wardrobe"))
    if any(len(part.get("characters", [])) >= 3 for part in sections):
        lines.append("Use the supplied first frame as the spatial reference for visible supporting cast. "
                     "Keep row, neighbours, props and open gaps across cuts in the same setting. "
                     "When the camera moves, preserve world positions, not screen pixels. "
                     "After an insert return to the last established formation, including any visible moves. "
                     "Only scripted movers change places; show their path. React in place after the trigger.")
    lines.extend(_staging_lines(scene))
    lines.extend(_performance(scene, audio, label_shots=True, concise=compact))
    previous = {}
    for part in sections:
        group = [s for s in timeline if s["scene_id"] == part["id"]]
        if (previous and part.get("place") and part["place"] == previous.get("place")
                and len(part.get("characters", [])) >= 3 and not compact
                and part.get("cut_type") in ("continuous","camera_cut","match_cut","multi_shot")):
            held = set(previous.get("characters", []))
            visible = part.get("opening_characters")
            recurring = [key for key in (part["characters"] if visible is None else visible) if key in held]
            if len(recurring) >= 2:
                lines.append(f"At {group[0]['start']}s carry forward the last positions of "
                             + ", ".join(recurring) + " except for the stated movement.")
        if part.get("opening_characters") is not None:
            initial = part["opening_characters"]
            later = [key for key in part["characters"] if key not in initial]
            lines.append(f"At {group[0]['start']}s show only: {', '.join(initial) or 'empty frame'}.")
            if later:
                lines.append("Keep " + ", ".join(later) + " off screen until their scripted entrance. "
                             "No early duplicates, reflections or silhouettes.")
        if len(group)>1:
            lines.append(f"[{group[0]['start']}-{group[-1]['end']}s] {part['id']}")
        else:
            lines.append(f"[{group[0]['start']}-{group[0]['end']}s] {group[0]['id']}")
        notes = dict(part)
        if compact:
            for key in ("place","characters","sound","music","required_props"):
                if notes.get(key) == previous.get(key):
                    notes.pop(key, None)
            if notes["start"] == previous.get("end"):
                notes.pop("start")
            if notes.get("essential_action")==part["action"]:
                notes.pop("essential_action")
        describe(notes, ("cut_type","place","characters","start","positions","camera_start","performance"))
        if len(part.get("characters", [])) > 4:
            group_cast = (part.get("staging") or {}).get("together") or []
            if len(group_cast) > 4:
                lines.append(f"At the shared action show all {len(group_cast)} specified actors in ONE frame. "
                             "Keep each face separately visible in staggered rows with stable positions. "
                             "Preserve the lead's silhouette and the full group through the reveal. "
                             "No duplicate actors, merged faces or split panels.")
        lines.extend(_staging_lines(notes))
        if reframed:
            beat = next((b for b in scene.get("timed_story",{}).get("scenes",[])
                         if b.get("id")==part.get("story_scene_id")), {})
            describe(beat, ("goal", "emotion"))
        if part.get("shots"):
            describe(part, ("action", "camera"))
            for shot, source in zip(group,part["shots"],strict=True):
                lines.append(f"[{shot['start']}-{shot['end']}s] {shot['id']} {shot['action']} | camera: {shot['camera']}")
                if shot.get("direction"):
                    lines.append(shot["direction"])
                if shot["id"] in bridges:
                    lines.append(bridges[shot["id"]])
                if uses_native_music(scene) and source.get("music"):
                    lines.append("Score: "+source["music"])
        else:
            lines.append(f"{part['action']} | camera: {part['camera']}")
        describe(notes, ("essential_action","sound","audio_cue","camera_end","end","required_end_relation"))
        if not compact:
            describe(part, ("optional_direction",))
        if effect := part.get("directed_effect"):
            lines.append(f"SFX at {group[0]['start']+effect['start_seconds']:g}s: {effect['effect_id']}")
        if uses_native_music(scene):
            describe(notes, ("music",))
        previous = part
    if not reframed:
        describe(scene, ("correction",))
    text = "\n".join(lines)
    if len(text) > 52000:
        if not compact:
            return compile_prompt(scene, audio, compact=True)
        raise PlanConstraint("52,000자 안에서 숏 시간·행동·대사·결말을 보존하고 반복 설명을 간결하게 작성하세요.")
    check_prompt(text)
    return text


def align_voices(voices, scene):
    from newsflow.intelligence.korean import speech_seconds

    from .studio_projects import StudioError
    windows = {s["id"]:s for s in scene["shot_timeline"]}
    queued = iter(voices)
    cursor = 0
    for i, line in enumerate(scene["dialogue"]):
        shot = windows[line["shot_id"]]
        cursor = max(cursor, shot["start"])
        if i in scene["external_indices"]:
            voice = next(queued)
            voice.update(start_seconds=cursor, timed_shot=True)
            cursor += voice["duration"]
            if cursor > shot["end"]+.01:
                raise StudioError("별도 음성이 해당 숏의 길이를 초과합니다. 촬영 대본을 확인하세요.")
        else:
            cursor += speech_seconds(line["text"]) + .12
