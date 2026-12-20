"""Art direction is distinct from genre, rendering style and the number of billable clips."""
import re
from math import ceil

from newsflow.intelligence.korean import speech_seconds

from .studio_story_direction import PlanConstraint

PROFILES = {
    "standard": "Readable natural timing. Establish geography, show a decision, then its visible consequence.",
    "dynamic": "Drive momentum through purposeful changes of position, direction, framing and stakes. Cut on action.",
    "slapstick": ("Start from an ordinary task. Escalate one mistake into surprising physical consequences under "
                  "one consistent rule. Use exaggerated but anatomically clear gestures, sharply contrasting "
                  "reactions, a beat of stillness before the reversal, then a crisp visual punchline."),
    "cinematic": ("Reveal scale, depth and point of view through motivated tracking, dolly and match cuts. "
                   "Hold dramatic choices and pay off an earlier visual detail."),
    "gentle": ("Let emotion build through small changes of gesture, gaze, light and surroundings. "
               "Favor steady compositions, breathing space, natural sound and a lingering payoff."),
}
FAST = {"dynamic", "slapstick"}


def director_guidance(brief, timed):
    selected = brief["directing_style"]
    profiles = PROFILES if selected == "auto" else {selected: PROFILES[selected]}
    instructions = (
        " Decide resolved_directing_style BEFORE outlining. For auto weigh premise, genre and secondary genre, "
        "runtime, cast anatomy, temperament and relationships. Prefer dynamic for action, adventure, chase, "
        "escape or brisk comedy; slapstick for physical comedy. Preserve sincere or quiet moments for romance, "
        "healing and emotional stories. A manual choice is binding; keep genre and rendering style separate. "
        "Make every episode self-contained. Reuse recurring characters, not the prior chain of actions, "
        "obstacle, reveal or ending in related_stories. Show the first visual question in 1-2 seconds. "
        "Choose only actions motivated by the goal. Track hands, props, eyelines, direction of travel, "
        "distinguishing anatomical hand from screen position. Make the opening hook consistent with "
        "the exact first-frame cast. For ensemble endings name who remains visible and who is in focus. "
        "Check the line of sight from each camera to the intended face or prop. Match seating, gaze and "
        "travel to the visible side of any vehicle. For forward-facing riders use an interior reverse "
        "angle or a side window for reactions, then a separate exterior departure view if needed. "
        "In light comedy communicate voluntary participation and harmless mishaps through visible "
        "choices, reactions and safe landings. Do not add coercion, injury or distress for intensity. Track "
        "landmarks and consequences. Each new obstacle changes the next choice. Let a silent viewer follow. "
        "Use a wide or POV for geography, tracking for travel, medium for interaction, close-up or extreme "
        "close-up for a clue or reaction. Motivate angle changes, whip pan, zoom, high/low angle, dolly, "
        "match or action cuts. No aimless spins, shake or repeated setups. Vary perspective only when useful. "
        "In dynamic or slapstick, accelerate events, never playback. Keep the lead driving the middle: "
        "show an attempted fix that changes the stakes, then a reversal that pays off the opening clue. "
        "A portrait, prop close-up or name in the cast list cannot replace the lead acting. When revising "
        "a risky beat, change only the unsafe mechanism. Preserve the goal, attempts, causal chain, "
        "contrasting reactions, camera rhythm, setup and surprise without revealing the result early. "
        "For 45s a flexible rhythm is "
        "0-3 hook, 3-9 disruption, 9-18 chain, 18-30 escalation, 30-40 crisis and solution, 40-45 surprise "
        "or emotional afterbeat. Adapt freely, do not force six scenes. Cue footsteps, wind, slide or impact "
        "only on the matching action. Let facial reactions and audible breaths land before the next turn. "
        "Where appropriate contrast brief quiet with a final synchronized accent. Keep score beneath effects. "
        "Use only approved music and speech modes. Never predict viewer response."
        " Work backwards from the decisive action. If the ending depends on a prop, gesture or hidden rule, "
        "demonstrate a small visible consequence early in the action, then repeat its distinctive shape, "
        "motion or sound with changed stakes at the payoff. A prop inventory is not a demonstration. "
        "Track its holder, side and path. Put both beats in actual actions, not just review notes. "
        "In story_review.notes identify both scenes. Avoid spoiling a mystery or adding unrelated props."
    )
    if timed:
        instructions += (
            " For a single film put camera shots inside a few causal sections. At 45s in dynamic or slapstick "
            "aim for 12-18 shots around 2-4 seconds each, flexible with story and runtime. Count shots, not sections. "
            "For each section list all participants in characters but ONLY IDs visible at its very first instant "
            "in opening_characters ([] for an empty frame). Keep arrivals, transformations, copies and reveals "
            "out of the opening pose. Specify the exact entrance cue and first appearance in the timed action. "
            "Use scene.shots for 2-6 angles within a section, cut_type=multi_shot on cut sections. A section "
            "without a cut uses shots=[]. For a dynamic or slapstick chase, escape or chain reaction, "
            "write the actual shots array, never an arrow list in camera. For 10-15 seconds of pursuit "
            "use 4-6 timed views: establish the route, track the lead, cut to the obstacle, catch the reaction, "
            "show the gap changing, then land the decisive detail. Preserve axis and match action. "
            "Use only views motivated by that story. Do not add story events or duplicate shots to meet a count. "
            "Use unique shot IDs across the film. Within each section give each shot integer seconds summing "
            "to that section. Use action for visible goal, movement, direction and result; camera for framing "
            "and move; direction for actor IDs, location, expression change, transition, reaction and synchronized "
            "environmental or action sound. In shot.music specify a brief dynamic or pause only for native music, "
            "otherwise empty. Keep music out of other fields. Use Korean for the shot descriptions. "
            "Assign every line to its shot. Leave speaking and settling time. In start and camera_start describe "
            "the exact opening instant, with the cause just beginning, never the later outcome."
        )
    return instructions, {"directing_style": selected, "direction_profiles": profiles}


def resolve(plan, brief):
    selection = brief.get("directing_style")
    suggested = plan.pop("resolved_directing_style", None)
    if not selection:
        return
    if selection != "auto":
        style = selection
    elif suggested in PROFILES:
        style = suggested
    else:
        # Recover a stored response which omitted the optional recommendation without another API call.
        genre = plan.get("genre") or brief.get("genre")
        supporting = brief.get("secondary_genre")
        premise = brief.get("synopsis", "")
        if genre in {"romance", "healing", "heartwarming"}:
            style = "gentle"
        elif genre == "comedy" and (supporting in {"action", "fantasy"} or re.search("슬랩스틱|몸개그|우당탕",premise)):
            style = "slapstick"
        elif genre in {"action", "adventure", "comedy"} or re.search("추격|탈출|쫓기|질주",premise):
            style = "dynamic"
        elif genre in {"horror", "mystery", "fantasy"}:
            style = "cinematic"
        else:
            style = "standard"
        plan["direction_notes"] = ["감독 응답에 연출 추천이 없어 줄거리와 장르로 보완했습니다."]
    plan["resolved_directing_style"] = style
    for scene in plan["scenes"]:
        scene["resolved_directing_style"] = style


def cover_action(plan, brief=None):
    """Recover missing coverage before the full-script review, never on a saved or billed take."""
    if plan.get("resolved_directing_style") not in FAST:
        return
    used = {q["id"] for s in plan["scenes"] for q in s.get("shots", [])}
    for index, part in enumerate(plan["scenes"], 1):
        if (part.get("shots") or part.get("dialogue") or part.get("vocal_reactions")
                or part.get("transition") != "cut" or part.get("cut_type") not in ("camera_cut", "location_cut")
                or part["seconds"] < 6 or re.search(
                    r"롱\s*테이크|원\s*테이크|무편집|고정\s*구도\s*유지|unbroken|no cuts?|single take|one[- ]take",
                    " ".join((part["camera"], (brief or {}).get("synopsis",""))), re.I)):
            continue
        beats = re.split(r"(?<=[.!?。])\s+", part["action"].strip())
        if len(beats) < 2 or len(set(beats)) != len(beats):
            continue
        settle = ceil((part.get("staging") or {}).get("settle_seconds", 0))
        count = min(len(beats), 6, part["seconds"] // 2, part["seconds"] - settle + 1)
        if count < 2:
            continue
        angles = re.split(r"\s*(?:→|->|⇒)\s*", part["camera"])
        shots = []
        for i in range(count):
            action = " ".join(beats[i*len(beats)//count:(i+1)*len(beats)//count])
            if i == 0:
                camera = part.get("camera_start") or angles[0] or "와이드로 출발 위치와 진행 방향 확인"
            elif i == count - 1:
                camera = part.get("camera_end") or (angles[-1] if len(angles)>1 else "중경에서 동작의 결과와 반응을 함께 잡는다")
            elif re.search(r"충돌|부딪|걸려|떨어|쏟|crash|collid|spill",action,re.I):
                camera = "낮은 근접 구도로 접촉 지점과 직후의 변화를 잡는다"
            elif re.search(r"달리|달려|추격|쫓|미끄|질주|도약|뛰어|run|chas|slid|jump",action,re.I):
                camera = "측면 트래킹으로 진행 방향과 배경의 상대 이동을 보여 준다"
            elif i % 2:
                camera = "중경으로 동작의 원인과 대상을 한 화면에 둔다"
            else:
                camera = "근접 구도로 행동이 일으킨 변화를 따라간다"
            if shots and camera == shots[-1]["camera"]:
                camera = ("와이드로 동선과 거리 변화를 확인한다" if i < count-1
                          else "반응과 도착 위치를 함께 보여 주는 중경")
            key = f"auto{index}_{i+1}"
            while key in used:
                key += "x"
            used.add(key)
            shots.append(dict(id=key,action=action,camera=camera,
                              direction="기존 이동 축과 소품 위치를 유지하고 앞 동작을 반복하지 않는다."))
        part.update(shots=shots,cut_type="multi_shot")
        for shot,seconds in zip(shots,shot_seconds(part),strict=True):
            shot["seconds"] = seconds
        plan.setdefault("direction_notes",[]).append(f"{index}번 구간의 연속 행동을 {count}개 구도로 나누었습니다.")


def shot_seconds(part):
    """Fit suggested weights to a reconciled section while protecting dialogue and the final reaction."""
    shots = part["shots"]
    weights = [s.get("seconds") or 1 for s in shots]
    floors = [1] * len(shots)
    positions = {s["id"]: i for i, s in enumerate(shots)}
    spoken = [0.] * len(shots)
    index = 0
    for line in part.get("dialogue", []):
        index = positions.get(line.get("shot_id"), index)
        spoken[index] += speech_seconds(line["text"])
        floors[index] = max(1, ceil(spoken[index]+.22))
    settle = (part.get("staging") or {}).get("settle_seconds",0)
    floors[-1] = max(floors[-1], ceil(settle))
    total = part["seconds"]
    if sum(floors) > total:
        raise PlanConstraint("숏별 발화·마지막 반응 시간을 확보하도록 대사나 촬영 구도를 줄여 주세요.")
    targets = [total * w / sum(weights) for w in weights]
    for _ in range(total - sum(floors)):
        i = max(range(len(shots)),key=lambda j: targets[j]-floors[j])
        floors[i] += 1
    return floors


def rhythm_notes(plan, timeline):
    """Advisory only. These are screenplay properties, never measurements of finished footage."""
    if plan.get("resolved_directing_style") not in FAST:
        return
    notes = plan.setdefault("direction_notes", [])
    if len(timeline) > 2 and len({s["camera"].strip().casefold() for s in timeline}) == 1:
        notes.append("대본의 카메라 구도가 같습니다. 이동과 반응이 읽히는지 확인하세요.")
    if any(a["action"].strip()==b["action"].strip() for a,b in zip(timeline,timeline[1:])):
        notes.append("인접한 숏에 같은 행동이 있습니다. 반복에 따른 결과 변화가 있는지 확인하세요.")
    if timeline[-1]["end"] >= 40 and not 12 <= len(timeline) <= 18:
        notes.append(f"계획은 {len(timeline)}숏입니다. 45초 기준 12~18숏은 권장치이며 이야기 흐름을 우선합니다.")
