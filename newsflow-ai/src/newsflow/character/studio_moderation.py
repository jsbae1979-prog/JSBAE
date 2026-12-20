"""Local rejection analysis. No network, approval changes or synthetic provider receipts."""
from hashlib import sha256
import json
import re

from .studio_costs import moderated, uncharged_videos


def provider_hint(message):
    # Keep only known categories. Never persist reflected prompts, URLs or credentials.
    if not isinstance(message, str):
        return ""
    for pattern, label in (
        (r"input image|reference image|start frame", "입력 이미지"),
        (r"input prompt|text prompt|prompt moderation", "입력 문구"),
        (r"output video|generated video|generated frame", "생성 영상"),
        (r"generated audio|audio moderation", "생성 음향"),
    ):
        if re.search(pattern, message, re.I):
            return label
    return ""


def _prior(p, row):
    return [r for r in p.get("history", ()) if r.get("id") == row["id"] and moderated(r)]


def _text(row):
    return (row.get("request") or {}).get("prompt") or ""


def _digest(text):
    return sha256("".join(c for c in text.casefold() if c.isalnum()).encode()).hexdigest()


def can_retake(p, index):
    """Keep a three-take cap. Only discount a proven storyboard-only revision."""
    row = p["scenes"][index]
    ledger = p.get("ledger", {})
    attempt = row["attempt"]
    if attempt < 3:
        return True
    if not moderated(row) or attempt != 3:
        return False
    prefix = f"s{index+1}-t"
    seen = set()
    for key, item in ledger.items():
        if key.startswith(prefix) and ":video" in key:
            if item.get("status") != "received":
                return False
            seen.add(key.split(":", 1)[0])
    for old in [*p.get("history", ()), row]:
        if old.get("id") == row["id"] and (old.get("receipt") or old.get("clip")):
            seen.add(prefix + str(old.get("attempt")))
    return (len(seen) < 3 and prefix+"3" in seen and
            any(prefix+str(n) not in seen and
                ledger.get(f"{prefix}{n}:start", {}).get("status") == "received"
                for n in (1, 2)))


def _story_lock(p, index):
    """Fingerprint the approved narrative, never a rejected prompt or its private URLs."""
    plan = p.get("plan") or {}
    scenes = plan.get("source_scenes") if plan.get("single_video") else plan.get("scenes", [])[index:index+1]
    if not scenes:
        return {}
    fields = ("id", "story_scene_id", "seconds", "characters", "opening_characters", "action", "camera",
              "essential_action", "start", "end", "required_end_relation", "performance", "positions",
              "movement", "shots", "sound", "music", "audio_cue", "dialogue", "vocal_reactions")
    snapshot = [plan.get("story"), plan.get("resolved_directing_style"),
                [{k:s.get(k) for k in fields} for s in scenes]]
    if plan.get("production_mode") in ("auto","storyboard"):
        snapshot.append([plan["production_mode"], plan["story_summary"], plan["key_events"],
                         [(s["key_events"], s.get("boards", [])) for s in scenes]])
    data = json.dumps(snapshot, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return dict(signature=sha256(data.encode()).hexdigest(),
                shots=sum(len(s.get("shots") or [s]) for s in scenes),
                seconds=sum(s.get("seconds",0) for s in scenes))


def analyze(p, index):
    row = p["scenes"][index]
    text = _text(row)
    if not moderated(row) or not isinstance(text, str) or not text.strip():
        return None
    draft = row.get("video_phase") == "draft"
    key = f"s{index+1}-t{row['attempt']}" + (":draft:video" if draft else ":video")
    issues, directions = [], []
    previous = _prior(p, row)
    brief = p.get("brief", {})
    if re.search(r"이마에.{0,10}찍|주먹|내리치|주먹질|폭행|폭발물|유혈|punch(?:es|ing)?\b|bloodshed", text, re.I):
        issues.append("신체 충돌 또는 위협 묘사")
        directions.append("위협·충돌은 제외하고 같은 목적의 안전한 소품 동작으로 바꾼 뒤 원래의 반전으로 연결한다.")
    if re.search(r"쏟아|쏟는|쏟음|(?:잔|컵|물병|주전자).{0,8}넘어뜨|spill(?:s|ed|ing)?\b",text,re.I):
        issues.append("액체와 인물의 접촉 범위")
        directions.append("액체가 닿는 부분만 소품 표면으로 한정한다. 흐름과 수습 동작은 원래 방향과 박자로 잇는다.")
    if re.search(r"쪼그려|상반신|가슴 아래|몸 전체 squash|몸에 밀착",text):
        issues.append("신체 중심 구도")
        directions.append("신체에 집중된 구도만 의상과 동작이 함께 읽히는 눈높이 구도로 조정한다.")
    if brief.get("dialogue_enabled") is False and re.search(r"낮은 대화|웅성거리는 대화|background chatter",text,re.I):
        issues.append("대사 OFF와 배경 대화 충돌")
        directions.append("배경은 장소의 생활 소리만 쓰고 표정에 맞는 짧은 비언어 반응을 유지한다.")
    if previous:
        issues.append("같은 장면 반복 거절")
        directions.append("문제 구간의 접점만 안전하게 재구성한다. 주인공의 선택이 다음 사건을 일으키는 순서를 지킨다.")
    if not directions:
        issues.append("구체적인 원인 미확인")
        directions.append("불명확한 접점은 소품과 주변 공간이 함께 읽히도록 조정한다. 동선과 연쇄 반응을 이어 간다.")
    lock = _story_lock(p, index)
    saved = (row.get("moderation_analysis") or {}).get("story_lock")
    manual = False
    blocked = ""
    if key not in set(uncharged_videos(p)) or any(x.get("status") == "sending" for x in p["ledger"].values()):
        blocked = "접수 기록과 미확정 비용을 확인하세요."
    elif saved and lock != saved:
        blocked = "거절 당시와 대본이 다릅니다. 원래 사건 순서와 결말을 확인하고 변경한 대본을 다시 검수하세요."
    elif row.get("provider_hint") == "입력 이미지":
        blocked = "공급사가 입력 이미지를 언급했습니다. 시작 이미지를 다시 검토하세요."
        manual = True
    elif not can_retake(p, index):
        blocked = "촬영 한도에 도달했습니다. 지원팀 검토가 필요합니다."
    elif any((r.get("moderation_repair") or {}).get("version") for r in [*previous,row]):
        manual = True
        blocked = "자동 보정 후에도 거절됐습니다. 대본과 시작 이미지를 직접 검토하세요."
    elif "신체 충돌 또는 위협 묘사" in issues:
        blocked = "충돌이 이야기의 핵심일 수 있어 대본을 먼저 수정하세요."
    return dict(version=2, story_lock=lock, provider=row.get("provider_hint"), source=key, fingerprint=_digest(text), checks=issues,
                direction=" ".join(directions), blocked=blocked, manual=manual)


def notice(report):
    if not report:
        return ""
    message = " 자동 점검(추정) · " + ", ".join(report["checks"]) + ". "
    if report.get("provider"):
        message = " 공급사 응답에서 언급 · " + report["provider"] + "." + message
    if report["blocked"]:
        return message + report["blocked"]
    if lock := report.get("story_lock"):
        message += f'{lock["seconds"]}초 · {lock["shots"]}숏의 순서와 복선·절정·결말 유지. '
    return message + "자동 수정안 · " + report["direction"] + " 재생성 승인 시 적용합니다."


def previous_board(p, index, images, scene):
    """Reuse only a matching, passed opening from this project's previous attempt."""
    from .studio_image_review import _signature
    row = p["scenes"][index]
    single = p["plan"].get("single_video") or (p["plan"].get("production_mode") in ("auto","storyboard")
                                               and len(p["plan"]["scenes"]) == 1)
    if (not row.get("moderation_repair") or index or not single
            or p["config"].get("image_review_version") != 1):
        return None
    old = next((r for r in reversed(_prior(p,row)) if r["attempt"] == row["attempt"]-1), None)
    if not old or not old.get("preview_asset"):
        return None
    asset = old["preview_asset"]
    plan = p["plan"]
    prompt, refs = images._board(plan, scene, p["cast_assets"], plan["world"]["visual_style"], "start")
    sig = _signature(asset,prompt,[(f"CAST {i}",r) for i,r in enumerate(refs,1)])
    for fix in ("fix:fix:", "fix:", ""):
        key = f"{fix}s1-t{old['attempt']}:start"
        entry = p["ledger"].get(key, {})
        from .studio_image_review import inspection_key
        review = p["ledger"].get(inspection_key(p,key), {})
        result = review.get("result") or {}
        if (entry.get("status") == review.get("status") == "received"
                and entry.get("result") == result.get("asset") == asset and result.get("signature") == sig
                and (result.get("decision") or {}).get("still_status") == "pass"):
            from .compose import digest
            if digest(images.images.asset(asset)) not in old["request"].get("inputs",{}).get("image_url",[]):
                raise ValueError("기존 촬영의 시작 이미지가 변경됐습니다.")
            row["reused_board"] = key
            return asset
    return None


def guard(p, row, evidence):
    from .studio_projects import StudioError
    prior = _prior(p,row)
    if not prior:
        return
    text = evidence.get("prompt") or ""
    if not text or any(_digest(text) == _digest(_text(r)) for r in prior):
        raise StudioError("거절된 영상과 동일한 촬영 지시입니다. 재전송하지 않았습니다.")


def retake_report(p, index):
    """Check the approved story before any new image, audio or video expense."""
    from .studio_projects import StudioError

    row = p["scenes"][index]
    report = row.get("moderation_repair")
    if not report and row.get("retake_direction"):
        # A manually replaced opening must not acquire automatic board-reuse permission.
        previous = _prior(p, row)
        if previous and previous[-1]["attempt"] == row["attempt"] - 1:
            analysis = previous[-1].get("moderation_analysis") or {}
            report = {"checks": [], "direction": "", "story_lock": analysis.get("story_lock")}
    if report and report.get("story_lock") and report["story_lock"] != _story_lock(p, index):
        raise StudioError("보정 전후의 촬영 대본이 다릅니다. 사건 순서와 반전을 다시 확인하세요.")
    return report


def repair_scene(scene, report):
    """Adapt only camera blocking and conflicting cues. Never change the approved lines or timings."""
    from copy import deepcopy
    from .studio_single_video import schedule
    scene = deepcopy(scene)
    scene["correction"] = " ".join(dict.fromkeys(filter(None, [
        report["direction"], scene.get("correction"), "해당 표현만 변경. 원인→행동→결과의 박자와 복선·반전 유지."])))
    parts = scene.get("timed_sections") or [scene]

    def reframe(text):
        if not isinstance(text, str):
            return text
        if scene.get("dialogue_enabled") is False:
            text = re.sub(r"낮은 대화|웅성거리는 대화|background chatter", "잔잔한 실내 환경음", text, flags=re.I)
        if "신체 중심 구도" in report["checks"]:
            return (text.replace("상반신", "눈높이 중경").replace("가슴 아래에서 ", "앞쪽에서 ")
                    .replace("가슴 아래", "인물 앞쪽").replace("쪼그려 앉아", "무릎을 굽혀")
                    .replace("몸 전체 squash", "옷차림을 유지한 탄력 있는 반동"))
        return text

    for part in parts:
        if part.get("production_mode") in ("auto","storyboard"):
            part["key_events"] = [reframe(event) for event in part["key_events"]]
            part["story_summary"] = reframe(part["story_summary"])
        for shot in [part,*part.get("shots",[]),*part.get("boards",[])]:
            for field in ("action", "camera", "direction", "sound", "audio_cue", "start", "end", "performance", "essential_action",
                          "camera_start", "camera_end", "required_end_relation", "optional_direction"):
                if shot.get(field):
                    shot[field] = reframe(shot[field])
    if scene.get("timed_sections"):
        story = scene.get("timed_story") or {}
        for key, value in story.items():
            if isinstance(value, str):
                story[key] = reframe(value)
        scene["shot_timeline"] = schedule(parts)[0]
        scene["moderation_reframe"] = True
    return scene


def verify_prompt(scene, prompt):
    """Check the actual assembled text, including compact mode, before upload."""
    from .studio_projects import StudioError

    story = scene.get("timed_story") or {}
    for key in ("summary", "hook", "climax", "twist", "payoff", "punchline", "ending"):
        if story.get(key) and str(story[key]) not in prompt:
            raise StudioError("촬영 지시에서 원래 대본의 도입·절정·반전이 누락됐습니다. 전송하지 않았습니다.")
    for part in scene["timed_sections"]:
        if part["action"] not in prompt or part["camera"] not in prompt:
            raise StudioError("장면의 핵심 행동 또는 촬영 구도가 누락됐습니다. 전송하지 않았습니다.")
    offset = 0
    for shot in scene["shot_timeline"]:
        cue = f'[{shot["start"]}-{shot["end"]}s] {shot["id"]}'
        motion = f'{shot["action"]} | camera: {shot["camera"]}'
        for detail in (cue, motion, shot.get("direction")):
            if not detail:
                continue
            pos = prompt.find(detail, offset)
            if pos == -1:
                raise StudioError(f'{shot["id"]}의 시간·행동·구도·반응 순서가 누락됐습니다. 전송하지 않았습니다.')
            offset = pos + len(detail)
