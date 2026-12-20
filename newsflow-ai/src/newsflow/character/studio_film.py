"""Shot-specific Higgsfield requests and local photographic evidence for the character studio."""
from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import json
import re

from newsflow.trend.continuity_frame import _digest
from newsflow.video.ai.clips import probe_clip
from newsflow.video.ai.download import safe_url
from newsflow.video_models.catalog import CATALOG, GenerationSettings, build_request, duration_values
from .higgsfield_client import MODEL as SEEDANCE, MODEL_DOC, amount, reference_bytes, request_url, validate_scene_key
from .kling import K3, O3, valid_multishot
from .studio_kling45 import K45
from .studio_underscore import native_theme, uses_native_music


def capabilities(model_id=None):
    """Expose exact product routes; None denotes an undocumented provider limit."""
    rows = [dict(id=K45, endpoint=K45, label="Kling 4.5 Preview",
                 docs="https://open.higgsfield.ai/models/"+K45+"/playground",
                 durations=list(range(3,46)), resolutions=["1080p"], default_resolution="1080p",
                 aspect_ratios=["9:16"], first="image_url", last="end_image_url",
                 image_references=None, reference_limit=1, video_references=None, multishot=False,
                 audio=True, text_to_video=False, prompt_limit=52000, multishot_prompt_limit=None,
                 rate_limit=None, pricing={"draft_per_second":"0.049","final_per_second":"0.197"})]
    for item in CATALOG.refresh()["models"]:
        if not item["enabled"] or item["id"] not in (K3, O3):
            continue
        is_o3 = item["id"] == O3
        rows.append(dict(id=item["id"], endpoint=item["api_path"], label=item["label"],
                         docs=item["docs_ref"], durations=duration_values(item), resolutions=item["resolutions"],
                         default_resolution=item["default_resolution"], aspect_ratios=item["aspect_ratios"],
                         first="first_frame_url" if is_o3 else "image_url",
                         last="last_frame_url" if is_o3 else "last_image_url",
                         image_references="image_urls" if is_o3 else None,
                         reference_limit=None if is_o3 else 1, video_references=None, multishot=True,
                         audio=item["audio"]["native"], text_to_video=False, prompt_limit=None,
                         multishot_prompt_limit=None, rate_limit=None, pricing=item["pricing"]))
    # The existing Seedance client uses the dedicated reference endpoint. A reference
    # is not a temporal first-frame constraint; never invent image_url on this route.
    rows.append(dict(id=SEEDANCE, endpoint=SEEDANCE, label="Seedance 2.0 Reference", docs=MODEL_DOC,
                     durations=list(range(4, 16)), resolutions=["480p", "720p", "1080p", "4k"],
                     default_resolution="720p", aspect_ratios=["9:16", "16:9", "1:1", "4:3", "3:4", "21:9"],
                     first=None, last=None, image_references="image_urls", reference_limit=9,
                     video_references="video_urls", multishot=False, audio=True, text_to_video=False,
                     prompt_limit=None, multishot_prompt_limit=None, rate_limit=None, pricing=None))
    for row in rows:
        # Official API schemas specify URI fields. These additional limits describe
        # the application's validated upload path, not an inferred provider policy.
        row.update(native_spoken_prompt=bool(row["audio"]), native_music=row["id"] in (SEEDANCE,K45),
                   audio_parameter={SEEDANCE:"generate_audio", K45:None}.get(row["id"],"sound"),
                   korean_dialogue_quality="unverified", multiple_speaker_quality="unverified",
                   voice_id_parameter=None, lipsync_parameter=None,
                   documented_audio_reference="audio_urls" if row["id"] == SEEDANCE else None,
                   audio_reference_adapter=False,
                   input_image={"source":"uploaded_url", "local_format":"PNG", "max_bytes":10*1024*1024,
                                "min_side":128, "max_side":4096},
                   native_video_reference_limit=3 if row["id"] == SEEDANCE else None,
                   provider_video_formats=None, quote_method="POST /estimate/"+row["endpoint"],
                   prompt_policy={"source":"local", "soft_chars":1000, "max_chars":row["prompt_limit"] or 2000,
                                  "per_shot_chars":512 if row["multishot"] else None,
                                  "all_shots_chars":2000 if row["multishot"] else None},
                   frame_combination=("reference_array_only" if row["id"] == SEEDANCE
                                      else "frame_pair_or_reference_array" if row["id"] == O3 else "frame_pair"))
    if model_id is None:
        return rows
    for row in rows:
        if row["id"] == model_id:
            return row
    raise ValueError("선택한 모델의 요청 형식을 확인할 수 없습니다.")


def dependent_scenes(plan, changed_scene_id, *, include_match_reviews=False, referenced=()):
    scenes = plan["scenes"]
    index = next(i for i, scene in enumerate(scenes) if scene["id"] == changed_scene_id)
    result = []
    for scene in scenes[index + 1:]:
        if (scene["transition"] != "continue" and scene["id"] not in referenced
                and not (include_match_reviews and scene.get("cut_type") == "match_cut")):
            break
        result.append(scene["id"])
    return result


SHOT_TRANSITIONS = {
    "continuous": "Continue the preceding movement from the supplied frame; keep camera axis and momentum.",
    "camera_cut": "Establish this camera angle clearly and preserve screen direction.",
    "match_cut": "Open on the planned matching pose, object shape or movement, then reveal the new shot.",
    "location_cut": "Establish the new location immediately, then follow the action.",
    "time_transition": "Establish the elapsed time through visible changes in lighting or the setting.",
    "fantasy_transition": "Make the shift into or out of the imagined setting legible through the planned visual cue.",
    "multi_shot": "Follow the planned sequence of angles within this clip. Keep actions in order.",
}


def transition_type(scene):
    cut_type = scene.get("cut_type") or ("continuous" if scene["transition"] == "continue"
                                         else "multi_shot" if len(scene.get("shots", [])) > 1 else "camera_cut")
    if cut_type not in SHOT_TRANSITIONS or (cut_type == "continuous") != (scene["transition"] == "continue"):
        raise ValueError("장면 연결 유형과 이전 장면 의존성이 다릅니다.")
    return cut_type


def route_setting(scene):
    """Separate a route's named departure point from the cast's position in a reframed shot."""
    if (scene.get('transition')!='cut' or scene.get('cut_type')!='camera_cut'
            or not all(scene.get(k) for k in ('start','end','positions','camera_start','camera_end'))):
        return None
    setting,comma,origin = (scene.get('place') or '').rpartition(',')
    if not comma or not setting.strip() or not re.fullmatch(
        r'(?:(?:상단|하단|중앙|좌측|우측)\s+)?(?:출발|시작)\s*(?:지점|위치)|'
        r'(?:(?:upper|lower|central|left|right)\s+)?(?:departure|starting)\s+point',origin.strip(),re.I):
        return None
    return f'{setting.strip()}. Route origin: {origin.strip()}'


def _performance(scene, audio, shot_id=None, *, label_shots=False, concise=False):
    mode = scene.get("audio_mode") or ("external" if scene.get("external_voice") else "native")
    if mode not in ("native", "external", "hybrid"):
        raise ValueError("장면의 음성 제작 방식을 확인하세요.")
    lines = scene.get("dialogue") or []
    native = scene.get("native_dialogue")
    if native is None:
        native = [] if mode == "external" else lines
    wordless = scene.get("dialogue_enabled") is False
    if wordless and (not audio or lines or native or mode != "native"):
        raise ValueError("대사 OFF 촬영에는 언어적 대사 없이 원본 음향 생성이 필요합니다.")
    if native and (mode == "external" or not audio) and "audio_mode" in scene:
        raise ValueError("장면 대사가 있으나 자체 음성 생성이 꺼져 있습니다.")
    directions = []
    has_spoken = False
    profiles = scene.get("cast_voice_profiles") or {}
    external = scene.get("external_indices")
    for index, line in enumerate(lines):
        if shot_id is not None and line.get("shot_id") != shot_id:
            continue
        actor = line["speaker"]
        identity = (scene.get("cast_identity") or {}).get(actor)
        subject = f"{actor} [{identity}]" if identity else actor
        kind = line.get("kind") or ("narration" if actor == "narrator" else "dialogue")
        voiceover = kind in ("inner_monologue", "narration", "offscreen_dialogue")
        spoken = mode != "external" and audio and (
            index not in external if external is not None else line in native)
        if spoken:
            has_spoken = True
            profile = profiles.get(actor) or {}
            traits = [str(profile[k]) for k in ("age","gender","timbre","style") if profile.get(k)]
            traits.extend(line.get(k) or profile.get(k) for k in ("emotion","pace") if line.get(k) or profile.get(k))
            note = ", ".join(traits)
            action = ("audible from offscreen; visible listener silent, mouth still" if voiceover else
                      "natural vocal reaction" if kind == "vocal_reaction" else "synchronized lips/gesture")
            directions.append(f'{subject} ({kind}, {action}{", " + note if note else ""}): "{line["text"]}"')
        elif voiceover:
            directions.append("Keep lips still for separately mixed voice-over.")
        else:
            directions.append(f'{subject} mouths silently for dubbing: "{line["text"]}"')
        if label_shots and line.get("shot_id"):
            directions[-1] = f'During {line["shot_id"]}: ' + directions[-1]
    if audio:
        from .reaction_audio import REACTION_CUE, SHORT_CUE, is_interjection
        directed_reaction = False
        react = scene.get("audible_reactions", True)
        for reaction in (scene.get("vocal_reactions", []) if react else []):
            if shot_id is None or reaction.get("shot_id") == shot_id:
                directed_reaction = True
                if is_interjection(reaction["text"]):
                    directions.append(f'{reaction["speaker"]} 표정에 맞춰 짧은 감탄사 {reaction["text"]} 한 번만 또렷이.')
                else:
                    directions.append(f'Nonverbal reaction from {reaction["speaker"]}: {reaction["text"]}. Make it clearly audible in sync. Do not speak these words.')
                if label_shots and reaction.get("shot_id"):
                    directions[-1] = f'During {reaction["shot_id"]}: ' + directions[-1]
        if not react:
            directions.append("No vocal reactions.")
        elif not directed_reaction:
            directions.append(SHORT_CUE if concise or shot_id else REACTION_CUE)
        native_music = uses_native_music(scene)
        if wordless and not react:
            directions.append("No intelligible words, dialogue, narration or captions. Keep ambient effects."
                              + ("" if native_music else " No music."))
        elif wordless and concise:
            directions.append("No intelligible words. 대사·내레이션·자막 금지. 표정·동작에 맞춘 비언어 반응음과 환경·행동음 유지."
                              + ("" if native_music else " 음악 금지."))
        elif wordless:
            forbidden = "captions." if native_music else "captions or music."
            directions.append("No intelligible words, spoken dialogue, narration, " + forbidden + " "
                              "Match audible nonverbal reactions to expressions and gestures. Keep ambience and action sounds.")
        else:
            rules = ("Speak listed Korean lines exactly once, in order. Only the named speaker speaks."
                     if has_spoken else "Keep ambience and effects; no spoken sentences.")
            directions.append(rules + (" No extra speech or subtitles." if native_music else " No extra speech, subtitles or music."))
        if native_music:
            free = scene.get("production_mode") in ("auto", "storyboard")
            style = scene.get("resolved_directing_style")
            theme = native_theme(("action" if style == "dynamic" else "comedy")
                                 if free and style in ("dynamic", "slapstick") else scene.get("genre"))
            if free and scene.get("clip_count", 1) == 1:
                directions.append("Original instrumental score following the story rhythm, under voices and effects. No lyrics.")
            elif concise and wordless:
                directions.append(f"매 장면 같은 창작 연주곡 {theme} 반복. 반응음·효과음보다 작게. 노래·가사 금지.")
            else:
                directions.append(f"Original instrumental score: repeat {theme} in every clip. "
                                  "Keep it under dialogue, reactions and effects. No singing or lyrics.")
            if scene.get("music"):
                directions.append("Score dynamics: " + scene["music"])
    return directions


def _staging_lines(scene):
    flexible = scene.get("production_mode") in ("auto", "storyboard")
    if scene.get("acting") and not flexible:
        from .studio_performance import take_notes
        yield from take_notes(scene)
    props = list(dict.fromkeys(scene.get("required_props", [])))
    if props:
        yield "Props (when visible): " + " | ".join(props)
    for phase in ("start", "end"):
        if states := scene.get(phase + "_props"):
            yield f"At {phase}: " + " | ".join(states)
    staging = scene.get("staging")
    if not staging or flexible:
        return
    action, settle = staging["action_seconds"], staging["settle_seconds"]
    if action + settle > scene["seconds"] + 1e-6:
        raise ValueError("행동과 결과를 보여 줄 시간이 장면 길이보다 깁니다.")
    yield f"Allow {action:g}s for action" + (f", then {settle:g}s for outcome." if settle else ".")
    if staging["together"]:
        cast = scene.get("cast_identity", {})
        names = [cast.get(actor, actor) for actor in staging["together"]]
        yield "Frame together during the key action: " + ", ".join(names)


def _fixed_directions(scene, audio, single_shot, seedance, *, concise=False):
    lines = [SHOT_TRANSITIONS[transition_type(scene)], *_staging_lines(scene)]
    if scene.get("render_style"):
        lines.append("Style: " + scene["render_style"])
    elif scene.get("series_live_action"):
        lines.append("Photoreal live action throughout. Natural faces and proportions, no CGI.")
    if scene.get("cast_pages"):
        cast = scene.get("cast_identity", {})
        order = ", ".join(cast.get(k,k) for k in scene["characters"])
        lines.append(f"마지막 {scene['cast_pages']}장은 장당 최대 5명, 왼쪽부터 행 순서로 외형만 참고. "
                     f"격자 없이 얼굴과 의상, 위치 유지. 사진 순서: {order}")
    if scene.get("observed_opening"):
        lines.append("Start: " + scene["start"])
    if scene.get("reference_previous") and scene.get("shot_preflight"):
        lines.append("이미지 1은 직전 마지막 화면. 얼굴·무늬·크기·소품 수와 소유자·배경 유지. 배역 사진은 외형만 참조. 수정 지시 우선."
                     + (" 이미지 2는 구도만 참조." if scene.get("composition_reference") else ""))
    elif scene.get("reference_previous"):
        lines.append("Image 1 is the preceding clip ending. Match cast, scale, props, lighting and geography. "
                     "If references conflict, Image 1 and the correction take precedence. Cast portraits establish "
                     "identity only; keep transferred props with their current holder, without duplicates." +
                     (" Image 2 is only a camera composition guide." if scene.get("composition_reference") else ""))
    elif seedance and scene["transition"] == "continue":
        lines.append("이미지 1은 직전 끝 화면. 같은 지형지물 기준으로 자세·방향 이어가기. 나머지는 배역 외형 참조."
                     if concise else
                     "Image 1 is the actual preceding endpoint. Resume its pose and direction past the same landmark. "
                     "Use additional images for cast identity.")
    if scene["transition"] == "continue" and scene.get("required_props"):
        lines.append("연결부 소품 모양·개수·화면 위치 유지. 화면 밖 물건은 인물·카메라가 닿기 전까지 보이지 않게."
                     if concise else
                     "Match each story prop's shape, count and screen position at the seam. "
                     "An object already out of frame stays out until the camera or actors visibly catch up.")
    if scene.get("shot_preflight"):
        lines.append("의인화된 얼굴 유지. 소품·손 복제 금지. 양손이 차면 내려놓은 뒤 다음 동작.")
    genres = [scene[k] for k in ("genre","secondary_genre") if scene.get(k) and scene[k] != "auto"]
    if genres:
        lines.append("Genre: " + " / ".join(genres))
    if scene.get("essential_action"):
        lines.append(("필수: " if concise else "Essential beat: ") + scene["essential_action"])
    if scene.get("story_scene_id") and scene.get("required_end_relation"):
        lines.append(("끝 유지: " if concise else "Hold at end: ") + scene["required_end_relation"])
    if scene.get("dialogue_enabled") is False and scene.get("cast_identity") and not scene.get("cast_pages"):
        lines.append("Cast: " + ", ".join(f"{key} ({role})" for key,role in scene["cast_identity"].items()))
    for field, label in (("place", "Location"), ("positions", "Cast positions"), ("performance", "Acting"),
                         ("camera_start", "Opening framing"), ("camera_end", "Closing framing"),
                         ("movement", "Movement"), ("correction", "Correction (overrides conflicting details)")):
        if scene.get(field):
            route = route_setting(scene) if field=='place' and seedance else None
            if route:
                lines.append(f"Setting: {route}. Stage the cast and props from Start to End in the specified framing.")
            else:
                if concise:
                    label = {"place":"장소","positions":"위치","performance":"연기","camera_start":"첫 구도",
                             "camera_end":"끝 구도","movement":"이동","correction":"수정 우선"}[field]
                lines.append(f"{label}: {scene[field]}")
    label_shots = bool(scene.get("story_scene_id") and scene.get("shots"))
    if single_shot:
        for shot in scene.get("shots", []):
            prefix = f'{shot["id"]}: ' if label_shots else ""
            lines.append(prefix + _shot_prompt(shot))
    if audio and scene.get("sound"):
        lines.append(f'Ambience: {scene["sound"]}')
    if audio and (trigger := (scene.get("staging") or {}).get("cue_trigger")):
        lines.append("Sync effect only to: " + trigger)
    if audio and scene.get("audio_cue"):
        lines.append("Sound cue: " + scene["audio_cue"])
    if audio and scene.get("directed_effect"):
        effect = scene["directed_effect"]
        lines.append(f'At {effect["start_seconds"]:g}s: one {effect["effect_id"].replace("_"," ")} synced to the action.')
    if single_shot:
        lines.extend(_performance(scene, audio, label_shots=label_shots, concise=concise))
    lines.append("배역·화면 방향·소품 위치 유지. 글자 금지." if concise else
                 "Keep the cast, screen direction and prop placement consistent. No rendered text.")
    # Shorten only our own boilerplate before asking the director to rewrite motion.
    # Use the same calculation in both the provider request and its cost guard.
    if (not concise and seedance and scene.get("dialogue_enabled") is False
            and min(1000,len(_motion_text(scene))) + sum(len(s)+1 for s in lines) > 2000):
        return _fixed_directions(scene,audio,single_shot,seedance,concise=True)
    return lines


def motion_room(lines):
    room = 2000 - sum(len(s)+1 for s in lines)
    if room < 1:
        raise ValueError("배역·소품·대사 지시만으로 장면 한도를 넘었습니다. 촬영 전에 장면을 나눠 주세요.")
    return room


def _motion_text(scene):
    motion = []
    for field, label in (("start", "Start"), ("action", "Action"), ("camera", "Camera"), ("end", "End")):
        if field == "start" and scene.get("observed_opening"):
            continue
        text = " ".join(scene.get(field, "").split())
        if text:
            motion.append(f"{label}: {text}")
    return "\n".join(motion)


def _prompt(scene, audio, compress, single_shot, *, seedance=False):
    prompt = _motion_text(scene)
    lines = _fixed_directions(scene, audio, single_shot, seedance)
    room = motion_room(lines)
    if compress is not None and len(prompt) > min(1000, room):
        prompt = compress(prompt)
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("핵심 동작이 담긴 촬영 지시문이 필요합니다.")
    prompt = "\n".join([prompt, *lines])
    # A soft editorial target and a local adapter ceiling, not supplier limits.
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 2000:
        raise ValueError("동작과 종료 상태를 보존하여 장면 지시문을 압축하세요.")
    if re.search(r'https?://|data:[^\s,]+;base64,', prompt, re.I):
        raise ValueError("장면 지시문에는 외부 주소나 인라인 파일을 넣을 수 없습니다.")
    return prompt


def _story_prompt(scene, audio, spec, *, compact=False):
    """Compile approved story constraints without importing precise-shot directions."""
    from .studio_kling45 import check_prompt

    is_board = scene["production_mode"] == "storyboard"
    number, count = scene.get("clip_number", 1), scene.get("clip_count", 1)
    summary = scene.get("story_summary")
    events = scene.get("key_events")
    if not summary or not events or not 1 <= number <= count:
        raise ValueError("촬영 전 전체 이야기와 클립별 핵심 사건을 확인하세요.")
    lines = [f"9:16 · {scene['seconds']}s · {number}/{count}"]
    if is_board:
        lines.append("스토리보드 순서와 사건·목표 길이를 따르되 세부 표정·동작·카메라·전환은 자유롭게 연출.")
    else:
        lines.append("전체 이야기의 흐름에 맞춰 장면 수·시간 배분·카메라·동작·표정·전환·리듬을 직접 연출.")
    lines.append("의도된 시간·장소·나이·의상 변화 외에는 인물·외형·소품·동선 유지. 인물 복제 및 화면 제목·자막 금지.")
    if count > 1:
        lines.append("전체 줄거리는 맥락용. 이번 구간만 촬영하고 앞뒤 사건을 반복하거나 미리 보여주지 말 것.")
    genres = [g for g in (scene.get("genre"), scene.get("secondary_genre") or scene.get("subgenre"))
              if g and g != "auto"]
    style = [*genres, scene.get("visual_style"), scene.get("resolved_directing_style")]
    lines.append("장르·화풍·연출: " + " / ".join(s for s in style if s))
    lines.append("전체: " + summary)
    opening = scene.get("opening_characters")
    identities, looks = scene.get("cast_identity", {}), scene.get("cast_looks", {})
    if scene.get("series_live_action"):
        lines.append("첫 화면 인물은 참조 이미지의 얼굴·현재 나이·의상을 기준으로 유지. 이야기에서 명시한 때만 나이·복장을 변경. 장소가 바뀌어도 같은 소품은 하나만 유지.")
    for key in scene["characters"]:
        # The opening image already supplies visible appearance, but later
        # arrivals without a separate reference still need their full look.
        details = [identities.get(key)]
        if not opening or key not in opening or (not compact and not scene.get("series_live_action")):
            details.append(looks.get(key))
        lines.append(key + ": " + " · ".join(dict.fromkeys(x for x in details if x)))
    if opening is not None:
        lines.append("첫 화면 출연 한정: " + (", ".join(opening) or "없음"))
    if scene.get("cast_pages"):
        lines.append(f"마지막 {scene['cast_pages']}장은 장당 최대 5명, 왼쪽부터 행 순서로 배역 외형만 참조. 격자 금지.")
    connection = transition_type(scene)
    if scene["transition"] == "continue" or scene.get("reference_previous"):
        lines.append("직전 끝 화면에서 자세·이동 방향·소품 위치와 수량을 이어갈 것.")
        if spec["id"] == SEEDANCE:
            lines.append("이미지 1은 직전 끝 화면 참조. 나머지는 인물 외형용."
                         + (" 단, 이미지 2는 구도용." if scene.get("composition_reference") else ""))
    else:
        if spec["id"] == SEEDANCE:
            lines.append("이미지 1은 이번 구간의 시작 구도 참조. 나머지는 배역 외형용.")
        if connection not in ("camera_cut", "multi_shot"):
            lines.append("연결: " + connection)
    lines.extend(_staging_lines(scene))
    if scene.get("place"):
        lines.append("장소: " + scene["place"])
    if scene.get("positions"):
        lines.append("배치: " + scene["positions"])
    lines.append("시작: " + scene["start"])
    beats = " → ".join(events)
    boards = scene.get("boards") if is_board else None
    if not boards or events != [b["action"] for b in boards]:
        lines.append("이번 필수 사건: " + beats)
    # A compact clip's action may be the event list rendered for the script
    # review panel. Never ask the model to play that same sequence twice.
    for field in ("action", "essential_action"):
        value = scene.get(field)
        if (value and value not in beats
                and re.sub(r"\W", "", value) != re.sub(r"\W", "", beats)):
            lines.append("핵심 행동: " + value)
            beats += " " + value
    if is_board:
        if (not boards or any(type(b["seconds"]) is not int or b["seconds"] <= 0 for b in boards)
                or sum(b["seconds"] for b in boards) != scene["seconds"]):
            raise ValueError("스토리보드의 장면 길이 합계와 촬영 구간 길이가 다릅니다.")
        lines.append("필수 장면 순서 (목표 시간 | 인물 | 장소 | 상태·사건·결과 | 연결 | 구도·음향)")
        previous = {"end": scene["start"]}
        for board in boards:
            fields = [str(board["seconds"]) + "s", ",".join(board["characters"]), board["location"]]
            if board["start"] != previous.get("end"):
                fields.append(board["start"])
            fields.extend((board["action"], board["end"], board["transition"]))
            if not compact or board["camera"] != previous.get("camera"):
                fields.append("구도 " + board["camera"])
            if audio and (not compact or board["sound"] != previous.get("sound")):
                fields.append("음향 " + board["sound"])
            lines.append(" | ".join(fields))
            previous = board
    lines.append("종료: " + scene["end"])
    if scene.get("required_end_relation"):
        lines.append("필수 관계: " + scene["required_end_relation"])
    if scene.get("correction"):
        lines.append("보정 우선: " + scene["correction"])
    if audio and scene.get("sound") and not any(scene["sound"] == b["sound"] for b in boards or []):
        lines.append("환경·행동음: " + scene["sound"])
    lines.extend(_performance(scene, audio, concise=compact))
    prompt = "\n".join(lines)
    if len(prompt) > spec["prompt_policy"]["max_chars"]:
        if not compact:
            return _story_prompt(scene, audio, spec, compact=True)
        raise ValueError("핵심 사건·배역·결말·대사를 유지하면 촬영 지시문 한도를 초과합니다. 전송하지 않았습니다.")
    if spec["id"] == K45:
        check_prompt(prompt)
    elif re.search(r'https?://|data:[^\s,]+;base64,', prompt, re.I):
        raise ValueError("촬영 지시문에는 주소나 인라인 파일을 넣을 수 없습니다.")
    return prompt


def _check_request(scene, body):
    """Check the assembled supplier text after compression and multishot fallback."""
    prompt = body["prompt"]
    if scene.get("moderation_reframe"):
        from .studio_moderation import verify_prompt
        verify_prompt(scene, prompt)
    for detail in _staging_lines(scene):
        if detail not in prompt:
            raise ValueError("촬영 요청에서 소품 상태 또는 필수 동작 정보가 빠졌습니다.")
    spoken = scene.get("native_dialogue")
    if spoken is None:
        return
    script = "\n".join(s["prompt"] for s in (body.get("multi_prompt") or [])) or prompt
    offset = 0
    for line in spoken:
        quote = '"' + line["text"] + '"'
        start = script.find(quote, offset)
        if start < 0:
            raise ValueError("촬영 요청의 대사 내용 또는 화자 순서를 확인하세요.")
        offset = start + len(quote)


def _shot_prompt(shot):
    text = shot.get("prompt") or f'{shot["action"]}. Camera: {shot["camera"]}'
    if not isinstance(text, str) or re.search(r'https?://|data:[^\s,]+;base64,', text, re.I):
        raise ValueError("숏 지시문에 주소나 인라인 파일을 넣을 수 없습니다.")
    return text


def _shot_durations(scene):
    """Reserve time for speech in each angle and the visible final reaction."""
    from math import ceil
    from newsflow.intelligence.korean import speech_seconds
    shots = scene["shots"]
    if not scene.get("staging") or any(s.get("seconds") is not None for s in shots):
        base, extra = divmod(scene["seconds"], len(shots))
        return [s["seconds"] if s.get("seconds") is not None else base + (i < extra) for i,s in enumerate(shots)]
    durations = []
    for shot in shots:
        spoken = sum(speech_seconds(line["text"]) for line in scene.get("dialogue", [])
                     if line.get("shot_id") == shot["id"])
        durations.append(max(1, ceil(spoken + .22) if spoken else 1))
    durations[-1] = max(durations[-1], ceil(scene["staging"]["settle_seconds"]))
    remaining = scene["seconds"] - sum(durations)
    if remaining < 0:
        return None
    for _ in range(remaining):
        durations[durations.index(min(durations))] += 1
    return durations


class FilmEngine:
    def __init__(self, client_for_model, ffmpeg=None, ffprobe=None, *, reviewer=None):
        self.client_for_model = client_for_model
        self.ffmpeg, self.ffprobe = ffmpeg, ffprobe
        self.reviewer = reviewer

    def prepare(self, model_id, scene, start, *, end=None, references=(), resolution=None, audio=True, compress=None):
        spec = capabilities(model_id)
        if uses_native_music(scene) and (not spec["native_music"] or not audio):
            raise ValueError("모델 생성 배경음악에는 Kling 4.5 또는 Seedance의 원본 음향 생성이 필요합니다.")
        if scene.get("reference_previous") and model_id != SEEDANCE:
            raise ValueError("앞 장면을 참조한 재촬영은 Seedance Reference 모델에서 지원합니다.")
        resolution = spec["default_resolution"] if resolution is None else resolution
        seconds = scene["seconds"]
        flexible = scene.get("production_mode") in ("auto", "storyboard")
        fields = ("start", "action", "end") if flexible else ("start", "action", "end", "camera")
        if (type(seconds) is not int or seconds not in spec["durations"] or resolution not in spec["resolutions"]
                or type(audio) is not bool or not all(isinstance(scene.get(f), str) and scene[f].strip()
                                                       for f in fields)):
            raise ValueError("장면 행동·구도와 선택 모델의 길이·화질을 확인하세요.")
        shots = [] if flexible else (scene.get("shots") or [])
        multi_allowed = spec["multishot"] and end is None and scene["transition"] != "continue"
        turns = [*scene.get("dialogue", []), *scene.get("vocal_reactions", [])]
        if len(shots) > 1 and turns:
            shot_order = [s.get("id") for s in shots]
            linked = [line.get("shot_id") for line in scene.get("dialogue", [])]
            # Old projects can lack a shot-to-line assignment. Keep the complete
            # performance in the single prompt rather than duplicating/dropping lines.
            multi_allowed = multi_allowed and all(t.get("shot_id") and t["shot_id"] in shot_order for t in turns)
            if multi_allowed:
                multi_allowed = linked == sorted(linked, key=shot_order.index)
        durations = _shot_durations(scene) if multi_allowed and len(shots) > 1 else None
        if flexible:
            prompt = _story_prompt(scene, audio, spec)
        elif model_id == K45 and scene.get("shot_timeline"):
            from .studio_single_video import compile_prompt
            prompt = compile_prompt(scene, audio)
        else:
            prompt = _prompt(scene, audio, compress, single_shot=durations is None,
                             seedance=model_id == SEEDANCE)
        if model_id == SEEDANCE:
            body = dict(prompt=prompt, duration=seconds, aspect_ratio="9:16", resolution=resolution, generate_audio=audio)
        elif model_id == K45:
            mode = scene.get("kling_mode","draft")
            if mode not in ("draft","direct"):
                raise ValueError("Kling 4.5 제작 방식을 확인하세요.")
            body = dict(prompt=prompt, duration=seconds, resolution="480p" if mode=="draft" else "1080p", draft=mode=="draft")
        else:
            settings = GenerationSettings(model_id, "9:16", resolution, seconds, None, audio)
            body = build_request(settings, prompt)["body"]
        files = {}
        if spec["first"]:
            files[spec["first"]] = Path(start)
        # For O3 use the actual start/end frame pair OR reference array. Unknown joint
        # combinations must not replace an approved start or a continuation frame.
        notes = []
        refs = list(dict.fromkeys(map(Path, references)))
        if model_id == SEEDANCE:
            files["image_urls"] = list(dict.fromkeys([Path(start), *refs]))
            if len(files["image_urls"]) > spec["reference_limit"]:
                raise ValueError("선택한 모델의 이미지 참조 수량을 초과했습니다.")
            if scene["transition"] == "continue" or scene.get("reference_previous"):
                notes.append("이 모델은 이전 프레임을 참조 이미지로 사용하며 첫 프레임 고정을 지원하지 않습니다.")
        elif refs and model_id == O3 and scene["transition"] != "continue" and end is None:
            files = {"image_urls": list(dict.fromkeys([Path(start), *refs]))}
        elif refs:
            notes.append("배우와 소품은 장면 시작 이미지에 포함됩니다.")
        if end is not None:
            if spec["last"]:
                files[spec["last"]] = Path(end)
            else:
                notes.append("종료 목표는 동작 지시문으로 전달합니다.")
        if len(shots) > 1:
            if durations is not None:
                entries = [{"prompt": "\n".join([_shot_prompt(s), *_performance(scene, audio, s.get("id"))]),
                            "duration": duration}
                           for s, duration in zip(shots, durations, strict=True)]
                multi = {**body, "multi_prompt": entries, "multi_shots": True}
                if any(re.search(r'https?://|data:[^\s,]+;base64,', s['prompt'], re.I) for s in entries):
                    raise ValueError("숏 지시문에는 외부 주소나 인라인 파일을 넣을 수 없습니다.")
                if (not 2 <= len(entries) <= 6
                        or not all(type(s["duration"]) is int and 1 <= s["duration"] <= 15 for s in entries)
                        or sum(s["duration"] for s in entries) != seconds):
                    raise ValueError("멀티샷마다 연출 지시문과 시간을 지정하고 장면 총 길이에 맞추세요.")
                if any(len(s['prompt']) > 512 for s in entries) or sum(len(s['prompt']) for s in entries) > 2000:
                    # Shot-specific voice direction can outgrow the local 512-character guard.
                    # Retain the ordered camera beats and exact line in a single supplier prompt.
                    prompt = _prompt(scene, audio, compress, single_shot=True)
                    body["prompt"] = prompt
                    notes.append("숏별 대사 길이에 맞춰 같은 모델의 단일 지시문에 대사와 구도 순서를 보존했습니다.")
                elif valid_multishot(multi):
                    body = multi
                else:
                    raise ValueError("멀티샷마다 연출 지시문과 시간을 지정하고 장면 총 길이에 맞추세요.")
            elif multi_allowed:
                notes.append("대사와 마지막 반응 시간을 확보하도록 한 지시문 안에 구도 순서를 담았습니다.")
            else:
                notes.append("연결 프레임과 시작·종료 동작을 우선하여 단일 숏을 사용합니다.")
        from .studio_marks import direct_effects
        accents = scene.get("native_marks")
        ceiling = spec["prompt_policy"]["max_chars"]
        if flexible:
            ceiling = min(ceiling, len(body["prompt"]) + 180)
        requested = direct_effects(body, accents, ceiling)
        prompt = body["prompt"]
        if accents and not requested:
            notes.append("촬영 지시문 길이 제한으로 감정·동작 효과는 검수 후 필요한 곳만 보완합니다.")
        _check_request(scene, body)
        # Validate every file before the first upload. Keep signed URLs only in memory.
        assets = {}
        for media in files.values():
            for path in media if isinstance(media, list) else [media]:
                if path not in assets:
                    reference_bytes(path)
                    assets[path] = _digest(path)
        client = self.client_for_model(model_id)
        urls = {p: safe_url(client.upload_reference(p)) for p in assets}
        evidence = dict(model=model_id, endpoint=spec["endpoint"], transition=transition_type(scene),
                        prompt=prompt, prompt_chars=len(prompt),
                        prompt_bytes=len(prompt.encode("utf-8")),
                        shot_prompt_sizes=[{"chars":len(s["prompt"]), "bytes":len(s["prompt"].encode("utf-8"))}
                                           for s in body.get("multi_prompt",[])],
                        params=body.copy(), notes=notes, inputs={})
        if requested:
            evidence["native_marks"] = accents
        if flexible:
            evidence.update(production_mode=scene["production_mode"], clip_number=scene.get("clip_number",1),
                            clip_count=scene.get("clip_count",1))
        elif scene.get("shot_timeline"):
            evidence["shot_timeline"] = scene["shot_timeline"]
        if scene.get("story_scene_id"):
            evidence.update(story_scene_id=scene["story_scene_id"], clip_id=scene["id"],
                            planned_shot_ids=[shot["id"] for shot in shots])
        if scene["transition"] == "continue" or scene.get("reference_previous"):
            evidence["continuity_input"] = {
                "sha256": assets[Path(start)], "parameter":spec["first"] or spec["image_references"],
                "role":"first_frame" if spec["first"] else "reference_image",
            }
        for key, media in files.items():
            many = isinstance(media, list)
            paths = media if many else [media]
            evidence["inputs"][key] = [assets[p] for p in paths]
            body[key] = [urls[p] for p in paths] if many else urls[media]
        return body, evidence

    def estimate(self, model_id, payload):
        return str(amount(self.client_for_model(model_id).estimate(payload)))

    def submit(self, model_id, payload, key):
        finalize = model_id == K45 and set(payload) == {"draft_id"}
        validate_scene_key(key.removesuffix("-final") if finalize else key)
        received = self.client_for_model(model_id).submit_scene(payload, key)
        receipt = {"request_id": received["request_id"],
                "status_url": request_url(received["status_url"], received["request_id"])}
        return receipt

    def poll(self, model_id, receipt, target):
        return self.poll_with_facts(model_id, receipt, target, {})

    def poll_with_facts(self, model_id, receipt, target, facts):
        request_url(receipt.get("status_url"), receipt.get("request_id"))
        target = Path(target)
        seal = target.with_suffix(".receipt.json")
        identity = {"model": model_id, "request_id": receipt["request_id"]}
        if target.is_symlink() or seal.is_symlink():
            raise ValueError("영상 수신 기록의 저장 위치를 확인하세요.")
        proof = json.loads(seal.read_text("utf-8")) if seal.is_file() else {}
        if proof and any(proof.get(k) != v for k, v in identity.items()):
            raise ValueError("다른 공급사 요청의 저장 위치입니다.")
        if target.exists():
            if not proof or _digest(target) != proof.get("sha256"):
                raise ValueError("완료된 영상과 공급사 수신 기록이 일치하지 않습니다.")
            return "completed"
        client = self.client_for_model(model_id)
        status = client.check(receipt)
        if status.state in {"failed", "nsfw"} and isinstance(getattr(status, "facts", None), dict):
            from .studio_moderation import provider_hint
            hint = provider_hint(status.facts.get("error_message"))
            if hint:
                facts["provider_hint"] = hint
        if status.state == "completed":
            target.parent.mkdir(parents=True, exist_ok=True)
            with TemporaryDirectory(dir=target.parent) as work:
                candidate = Path(work) / "received.mp4"
                client.fetch(status, candidate, Event())
                probe_clip(candidate, self.ffprobe)
                current = {**identity, "sha256": _digest(candidate)}
                if proof and current != proof:
                    raise ValueError("같은 요청에서 내려받은 영상의 해시가 바뀌었습니다.")
                if not proof:
                    pending = Path(work) / "receipt.json"
                    pending.write_text(json.dumps(current, sort_keys=True), encoding="utf-8")
                    pending.rename(seal)
                candidate.rename(target)
        return status.state

    def inspect(self, clip, directory, scene, *, previous_frame=None):
        from .studio_film_edit import inspect_clip
        return inspect_clip(self, Path(clip), Path(directory), scene, previous_frame)

    def compose(self, plan, clips, directory, *, voices=None, music=None, effects=None):
        from .studio_film_edit import finish
        return finish(self, plan, clips, Path(directory), voices=voices, music=music, effects=effects)
