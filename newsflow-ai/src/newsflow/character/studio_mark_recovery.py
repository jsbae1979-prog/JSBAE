"""Offline visual accents for unmarked footage. Never starts a generation or a review."""

from __future__ import annotations

import itertools
import math
import re
import subprocess

from PIL import Image, ImageChops, ImageFilter, ImageStat

from .studio_mark_tracking import FPS, H, W, _frames, theme
from .studio_marks import PROFILES, profile

SCAN_VERSION = 3


def policy(plan, scenes, *, version=SCAN_VERSION):
    if not plan.get("local_mark_check") or plan.get("reaction_library_version") != 4:
        return None
    level = profile(
        plan.get("reaction_style"),
        plan.get("genre"),
        plan.get("resolved_directing_style") or plan.get("directing_style"),
    )
    if level == "off":
        return None
    # Preserve the fingerprint of sealed renders.
    sources = {s.get("id"): s for s in plan.get("source_scenes") or [] if s.get("id")}
    return {
        "version": version,
        "level": level,
        "design": theme(plan),
        "scenes": [
            {
                "observed": s.get("observed_marks", []),
                "recut": bool(s.get("recut_picture")),
                "beats": [
                    (
                        q.get("start"),
                        q.get("end"),
                        _legacy_intent(q)
                        if version == 1
                        else _shot_intent(q, sources.get(q.get("scene_id"), {}), motion=version >= 3),
                    )
                    for q in s.get("shot_timeline") or []
                ],
                "default": _legacy_intent(s) if version == 1 else _intent(s),
            }
            for s in scenes
        ],
    }


def _legacy_intent(beat):
    text = " ".join(str(beat.get(k, "")) for k in ("action", "direction", "performance")).lower()
    for kind, pattern in (
        ("sweat", "당황|당혹|난감|안절부절|불안|nervous|anxious|embarrass"),
        ("alert", "놀라|놀란|깜짝|눈이 커|눈 크게|번쩍|화들짝|startl|surpris"),
        ("impact", "충돌|부딪|쾅|쿵|딱 잡|내리치|slam|crash|impact"),
        ("shock", "경악|충격|얼어|굳어|굳음|shock|freeze"),
        ("glint", "웃음|미소|안도|반짝|활짝|신나|기쁨|relief|smil|delight"),
    ):
        if re.search(pattern, text):
            return kind
    return None


def _intent(beat):
    text = " ".join(str(beat.get(k) or "") for k in ("action", "direction", "performance", "emotion")).lower()
    # A bright object or raised arm by itself does not express surprise.
    for kind, pattern in (
        ("impact", "충돌|부딪|쾅|쿵|딱 잡|내리치|slam|crash|impact"),
        ("alert", "깜짝|화들짝|놀라|놀란|눈.{0,3}(커지|크게|번쩍)|귀.{0,3}(번쩍|직립)|startl|surpris"),
        ("shock", "경악|충격|얼어붙|굳어|굳음|멍하|망연|shock|freeze|stunned"),
        ("sweat", "당황|당혹|난감|안절부절|불안|식은땀|진땀|nervous|anxious|embarrass"),
        ("question", "어리둥절|의아|갸웃|영문을 몰|puzzled|confused"),
        ("anger", "분노|화가 나|씩씩거|발끈|furious|angry"),
        ("heart", "설레|반한다|사랑스럽|두근두근|in love|smitten"),
        ("sleep", "꾸벅꾸벅|잠들|졸음|코를 골|snor|asleep"),
        ("laugh", "깔깔|폭소|웃음.{0,4}터|웃음을 터|활짝 웃|laugh|giggl"),
        ("dizzy", "어질|현기증|비틀거|dizz"),
        ("cloud", "시무룩|풀죽|낙담|울먹|dejected"),
        ("glint", "미소|안도|반짝|신나|기쁨|신남|relief|smil|delight"),
    ):
        if re.search(pattern, text):
            return kind
    return None


def _action_intent(shot):
    # Read the on-screen action, not camera speed or musical dynamics.
    action = str(shot.get("action") or "").lower()
    if re.search("직전|준비|하려다|않고|않는|about to|prepares? to", action):
        return None
    for kind, pattern in (
        ("wind", "미끄러|미끄러짐|휘청|헛디|skids?|slips? "),
        ("speed", "질주|전력으로 달|쏜살같|뛰어나|힘껏 차|sprints?|dashes? "),
        ("sweat", "어색하|헐떡|가쁜 숨|숨을 몰아|식은땀|panting|out of breath"),
        ("handoff", "건넨다|건네준다|건네주며|hands? over|passes? the"),
        ("alert", "눈이 커진|눈이 커지|eyes widen"),
        ("shock", "화들짝|황당|눈이 휘둥|입이 벌어|jaw drops"),
        ("impact", "제동|급정거|쿵|폴짝|brakes? hard|collides?"),
    ):
        if re.search(pattern, action):
            return kind
    return None


def _shot_intent(shot, source, *, motion=False):
    if motion and re.search("준비 완료|직전|about to", str(shot.get("direction", "")).lower()):
        return None
    if motion and re.search("아이디어|묘안|번뜩|eureka", str(shot.get("direction", "")).lower()):
        return "spark"
    if motion and (action := _action_intent(shot)):
        return action
    if motion and re.search("황당|난처|어색한|어색하게", str(shot.get("direction", ""))):
        return "sweat"
    direct = _intent(shot)
    # Do not anticipate a reaction during a setup or before the triggering action.
    text = str(shot.get("action") or "")
    if not direct and re.search("려는 순간|직전|준비|about to|prepares to", text.lower()):
        return None
    performance = str(source.get("performance", ""))
    if not direct and re.search("치켜들|번쩍 들|들어 올|raises? (?:a |the )?", text.lower()):
        return None
    if "→" in performance and direct == "question" and re.search("안도|relief", performance):
        return "glint"
    if direct:
        return direct
    if motion and re.search("→|;|동료|조연", performance) and (shot.get("direction") or shot.get("emotion")):
        return None
    if ";" in performance and "→" not in performance:
        return None
    # A reaction can be written only in the parent scene's acting notes.
    reactions = [_intent({"performance": part}) for part in re.split("[;→]", performance)]
    return next((k for k in reversed(reactions) if k and k != "impact"), None)


def _settled(frames):
    """Find held expressions right after a cut or fast camera move."""
    motion = [ImageStat.Stat(ImageChops.difference(a, b)).mean[0] for a, b in itertools.pairwise(frames)]
    for j in range(1, len(motion) - 8):
        if motion[j - 1] < 16 or max(motion[j : j + 8]) >= 14:
            continue
        band = frames[j + 2].crop((24, 48, W - 24, 152))
        edges = ImageChops.difference(band, band.filter(ImageFilter.GaussianBlur(2)))
        values = edges.resize((6, 4), Image.Resampling.BOX).tobytes()
        if max(values) < 4:
            continue
        index = max(range(len(values)), key=lambda n: values[n] - abs(n % 6 - 2.5))
        yield 54, j + 2, 35 + 22 * (index % 6), 61 + 26 * (index // 6)


def _peaks(frames):
    """Local motion, with a short settled tail. Reject cuts, camera sweeps and flat holds."""
    changes = []
    for a, b in itertools.pairwise(frames):
        grid = ImageChops.difference(a, b).resize((12, 20), Image.Resampling.BOX)
        box = grid.crop((1, 3, 11, 15))
        peak = max(box.tobytes())
        cell = box.tobytes().index(peak)
        changes.append(
            (peak, ImageStat.Stat(grid).mean[0], (cell % 10 + 1) * 15 + 7, (cell // 10 + 3) * 16 + 8)
        )
    for i in range(2, len(changes) - 7):
        peak, mean, x, y = changes[i]
        if peak < 21 or mean > 14 or peak < 4 * mean or max(c[1] for c in changes[i - 1 : i + 7]) > 21:
            continue
        if peak < max(c[0] for c in changes[i - 2 : i + 3]):
            continue
        # Two or more moving frames, not just a one-frame flash or a hard cut.
        if max(changes[i - 1][0], changes[i + 1][0]) < 10:
            continue
        yield peak - 2 * mean, i + 1, x, y


def _space(frames, x, y, box, top, bottom, scale):
    """Use only a persistently clear patch near the action, never the moving patch itself."""
    left, offset, width, height = box
    radius = math.ceil(108 * scale * max(W / width, H / height))
    low = high = frames[0]
    for f in frames[1:]:
        low, high = ImageChops.darker(low, f), ImageChops.lighter(high, f)
    delta = ImageChops.difference(high, low)
    # A plain shirt or sleeve can be as flat as a wall. Prefer patches connected
    # to the upper or side background over isolated solid areas on the subject.
    reference = frames[len(frames) // 2].resize((12, 20), Image.Resampling.BOX)
    edge = [reference.getpixel((u, v)) for u in (0, 11) for v in range(2, 11)]
    edge += [reference.getpixel((u, 1)) for u in range(1, 11)]
    edge.sort()
    background = edge[len(edge) // 2]
    for distance in (40, 52, 64, 76, 88, 100):
        for angle in (0, -20, 20, -40, 40, -60, 60, -80, 80):
            u = x + round(distance * math.sin(math.radians(angle)))
            v = y - round(distance * math.cos(math.radians(angle)))
            px, py = round(left + u * width / W), round(offset + v * height / H)
            if not (
                radius <= u < W - radius
                and radius <= v < H - radius
                and 144 <= px <= 850
                and top + 120 <= py <= bottom - 120
            ):
                continue
            rect = (u - radius, v - radius, u + radius, v + radius)
            if delta.crop(rect).getextrema()[1] > 30:
                continue
            lo = low.crop(rect).getextrema()[0]
            hi = high.crop(rect).getextrema()[1]
            if hi - lo <= 58 and abs(background - (hi + lo) / 2) <= 62:
                return [px, py]
    return None


def _compact_space(frames, x, y, box, top, scale, kind):
    """Look for a small, quiet edge-connected background beside a busy group."""
    left, offset, width, height = box
    rx, ry = {
        "speed": (132, 65),
        "wind": (143, 90),
        "glint": (85, 89),
        "spark": (90, 90),
        "impact": (99, 99),
        "sweat": (98, 101),
    }.get(kind, (118, 118))
    rx = math.ceil(rx * scale * W / width) + 1
    ry = math.ceil(ry * scale * H / height) + 1
    lo = hi = frames[0]
    for f in frames[1:]:
        lo, hi = ImageChops.darker(lo, f), ImageChops.lighter(hi, f)
    delta = ImageChops.difference(hi, lo)
    if kind == "spark":
        # Fit the short rays in the small opening next to a reaction.
        for d in (17, 20, 24, 28, 32):
            for u in (x + d, x - d):
                for v in (y, y - 9, y + 9):
                    px, py = round(left + u * width / W), round(offset + v * height / H)
                    if not (
                        rx <= u < W - rx and ry <= v < H - ry and 138 <= px <= 840 and top + 105 <= py <= 1370
                    ):
                        continue
                    rect = (u - rx, v - ry, u + rx, v + ry)
                    if (
                        lo.crop(rect).getextrema()[0] > 30
                        and ImageStat.Stat(delta.crop(rect)).mean[0] < 12
                        and all(ImageStat.Stat(frame.crop(rect)).stddev[0] < 24 for frame in frames)
                    ):
                        return [px, py]
        return None
    if kind == "sweat" and y < H * 0.55:
        # Close-up: a falling drop may sit just below a cheek. Only allow
        # low-detail patches clear of changing contours throughout the gesture.
        for u in (x - 24, x + 24, x - 32, x + 32, x - 46, x + 46):
            for v in range(y + 32, min(y + 86, 228), 6):
                px, py = round(left + u * width / W), round(offset + v * height / H)
                if not (rx <= u < W - rx and 138 <= px <= 846 and top + 110 <= py <= 1380):
                    continue
                rect = (u - rx, v - ry, u + rx, v + ry)
                if (
                    lo.crop(rect).getextrema()[0] > 125
                    and ImageStat.Stat(delta.crop(rect)).mean[0] < 40
                    and all(ImageStat.Stat(frame.crop(rect)).stddev[0] < 9 for frame in frames)
                ):
                    return [px, py]
    for distance in (20, 24, 26, 28, 32, 36, 40, 44, 48, 56, 64, 72):
        for angle in (-120, 120, -145, 145, 180, -65, 65, -90, 90, -40, 40, 0):
            u = x + round(distance * math.sin(math.radians(angle)))
            v = y - round(distance * math.cos(math.radians(angle)))
            px, py = round(left + u * width / W), round(offset + v * height / H)
            if not (
                rx <= u < W - rx
                and ry <= v < H - ry
                and 138 <= px <= 846
                and top + 105 <= py <= 1500 - 6 * ry
            ):
                continue
            rect = (u - rx, v - ry, u + rx, v + ry)
            if ImageStat.Stat(delta.crop(rect)).mean[0] > 30:
                continue
            a, b = lo.crop(rect).getextrema()[0], hi.crop(rect).getextrema()[1]
            if b - a > 112 or a < (12 if kind == "glint" else 20):
                continue
            # Require a clear route to the background, avoiding isolated patches
            # of otherwise uniform fur, skin, clothing or a large moving prop.
            if (
                (kind == "glint" or v > H * 0.64)
                and ImageStat.Stat(delta.crop(rect)).mean[0] <= 10
                and ImageStat.Stat(frames[0].crop(rect)).stddev[0] < 18
            ):
                return [px, py]
            for strip in (
                (0, v - 3, u + 1, v + 3),
                (u, v - 3, W, v + 3),
                (u - 3, 0, u + 3, v + 1),
                (u - 3, v, u + 3, H),
            ):
                if lo.crop(strip).getextrema()[0] >= a - 55 and hi.crop(strip).getextrema()[1] <= b + 55:
                    return [px, py]
    return None


def _drop_path(window, box, pos, scale, top):
    """Release the drop downward only when its entire path is unobstructed."""
    left, offset, width, height = box
    u = round((pos[0] - left) * W / width)
    v = round((pos[1] - offset) * H / height)
    rx = math.ceil(53 * scale * W / width) + 1
    ry = math.ceil(98 * scale * H / height) + 1
    for lift in (32, 24, 16, 8):
        start = [pos[0], pos[1] - round(lift * height / H)]
        if start[1] < top + 125 or v - lift - ry < 0:
            continue
        for index, frame in enumerate(window):
            y = v - round(lift * (1 - index / (len(window) - 1)))
            tile = frame.crop((u - rx, y - ry, u + rx, y + ry))
            if ImageStat.Stat(tile).stddev[0] > 18 or tile.getextrema()[0] < 90:
                break
        else:
            return [start, pos]
    return [pos, pos]


MOVEMENT = {"speed", "wind", "impact"}


def _motion_samples(frames, beats, rate):
    """Collect extra evidence for planned beats, never assign a mark from text alone."""
    for a, b, kind in beats:
        if type(a) not in (int, float) or type(b) not in (int, float) or not 0 <= a < b:
            continue
        if kind == "handoff":
            for j in range(
                math.ceil((a + (b - a) * 0.45) * FPS / rate), min(len(frames) - 1, int(b * FPS / rate)), 2
            ):
                patch = ImageChops.difference(frames[j], frames[j + 1]).crop((36, 120, 144, 244))
                grid = patch.resize((6, 6), Image.Resampling.BOX).tobytes()
                peak = max(grid)
                if peak >= 20:
                    index = grid.index(peak)
                    yield (peak, j, 45 + 18 * (index % 6), 130 + 20 * (index // 6))
        if kind == "sweat":
            # A brief reaction can be framed by two cuts or a rapid tilt.
            for j in range(max(2, math.ceil(a * FPS / rate)), min(len(frames) - 2, int(b * FPS / rate)), 3):
                diff = ImageChops.difference(frames[j - 1], frames[j])
                if 3 < ImageStat.Stat(diff).mean[0] < 28:
                    patch = diff.crop((24, 48, 156, 176)).resize((6, 4), Image.Resampling.BOX).tobytes()
                    if max(patch) >= 30:
                        index = patch.index(max(patch))
                        yield (max(patch), j, 35 + 22 * (index % 6), min(175, 114 + 32 * (index // 6)))
        if kind not in MOVEMENT:
            continue
        # Fast tracking shots can have no isolated local peak. Require
        # sustained motion across consecutive samples inside this shot.
        for j in range(max(1, math.ceil(a * FPS / rate)), min(len(frames) - 3, int(b * FPS / rate)), 3):
            changes = [
                ImageStat.Stat(ImageChops.difference(frames[k], frames[k + 1])).mean[0]
                for k in range(j - 1, j + 2)
            ]
            if min(changes) >= 3 and max(changes) < 35:
                yield (min(80, 4 * sum(changes) / 3), j, W // 2, H // 2)


def recover(binary, clips, timeline, check, existing, captions, title_height):
    """Preserve approved cues first. Rank alternatives globally, not one icon per shot."""
    level = check["level"]
    _, gap, limit = PROFILES[level]
    total = sum(r["seconds"] for r in timeline)
    limit = min(12, max(1, round(total / 45 * min(7, limit))))
    modern = check.get("version", 2) >= 3
    occupied = [e["start"] for e in existing]
    failed = False
    candidates = []
    for clip, row, scene in zip(clips, timeline, check["scenes"], strict=True):
        start, seconds = row["start"], row["seconds"]
        info = row["info"]
        crop = row.get("source_crop")
        if (
            (not modern or not scene["beats"] or scene["recut"])
            and any(start <= t < start + seconds for t in occupied)
        ) or (crop and list(crop) != [0, 0, info["width"], info["height"]]):
            continue
        fit = min(1080 / info["width"], 1920 / info["height"])
        w, h = info["width"] * fit, info["height"] * fit
        box = row.get("content_box") or row.get("picture_box") or [(1080 - w) / 2, (1920 - h) / 2, w, h]
        scale = min(0.91, box[2] / 1080, box[3] / 1920) * (0.8 if level == "soft" else 1.0)
        if scale < 0.5:
            continue
        trim = row["trim_start"]
        span = info["duration"] - trim
        rate = seconds / span
        try:
            frames = _frames(binary, clip, trim, span)
        except (OSError, subprocess.SubprocessError):
            failed = True
            continue
        if len(frames) < math.floor(span * FPS) - 1:
            failed = True
            continue
        choices = []
        settled = {row[1]: row for row in _settled(frames)}
        motion_samples = (
            list(_motion_samples(frames, scene["beats"], rate)) if modern and not scene["recut"] else []
        )
        for score, i, x, y in itertools.chain(_peaks(frames), settled.values(), motion_samples):
            src = i / FPS
            if any(abs(obs["at"] - trim - src) <= 1.8 for obs in scene["observed"]):
                continue
            kind = (
                next(
                    (
                        k
                        for a, b, k in scene["beats"]
                        if type(a) in (int, float) and type(b) in (int, float) and a <= src * rate < b
                    ),
                    None,
                )
                if not scene["recut"]
                else None
            )
            if kind == "handoff" and (score, i, x, y) not in motion_samples:
                continue
            if not scene["beats"] and not scene["recut"]:
                kind = scene["default"]
            if level == "soft" and kind not in {"glint", "heart", "sleep", "cloud"}:
                continue
            if not kind and (score < 65 or y > 190):
                continue
            # A fast entry, a hand or feet often move more than the face. Prefer
            # the held expression after that motion and reserve the payoff.
            reaction = kind not in (None, "impact")
            closing = reaction and start + src * rate >= total * 0.9
            still = (score, i, x, y) == settled.get(i)
            if still and not reaction and kind != "impact":
                continue
            rank = (
                (70 if modern and kind in MOVEMENT else 0)
                + min(score, 90)
                + (120 if kind else 0)
                + (115 if closing else 0)
            )
            if reaction:
                rank += 52 if still and kind in ("shock", "glint", "laugh", "heart") else 0
                rank -= max(0, y - 146) * 1.25
                rank -= 38 if y < 75 else 0
            choices.append((rank, i, x, y, kind or "focus"))
        accepted = []
        for score, i, x, y, kind in sorted(choices, reverse=True)[
            : (max(60, 8 * len(scene["beats"])) if modern else 48)
        ]:
            src = i / FPS
            onset = i if i in settled or kind in ("impact", "handoff") else i - 1
            at = round(start + onset / FPS * rate, 3)
            transfer = kind == "handoff"
            if transfer:
                kind = "glint"
            length = {"impact": 0.55, "focus": 0.55, "glint": 0.65, "sweat": 0.93, "shock": 0.87}.get(
                kind, 0.8
            )
            if transfer:
                length = 0.5
            if modern and kind in ("wind", "speed"):
                motion = [
                    ImageStat.Stat(ImageChops.difference(frames[k], frames[k + 1])).mean[0]
                    for k in range(onset, min(onset + 8, len(frames) - 1))
                ]
                if sum(d >= 8 for d in motion) < (2 if kind == "wind" else 4):
                    continue
            if modern and kind == "sweat":
                length = 0.6
            if modern and kind in MOVEMENT:
                length = 0.6 if kind != "impact" else 0.53
            if modern and kind == "spark":
                # The most detailed patch after a cut is often a static bystander.
                # Prefer the actual moving character over the group's centre.
                motion = ImageChops.difference(frames[onset], frames[min(len(frames) - 1, onset + 7)])
                cells = motion.crop((0, 64, W, 224)).resize((9, 8), Image.Resampling.BOX).tobytes()
                if max(cells) > 15:
                    cell = cells.index(max(cells))
                    x, y = 10 + 20 * (cell % 9), 74 + 20 * (cell // 9)
            if modern and kind == "wind" and i in settled:
                continue
            if modern and any(abs(at - t) < gap for t in occupied):
                continue
            if at + length > min(start + seconds - 0.05, total - 0.45) or any(
                abs(at - t) < gap for t in accepted
            ):
                continue
            # Caption layout may move to the upper half. Keep its entire window free.
            if any(a < at + length and b > at for a, b, *_ in captions):
                continue
            reframe = row.get("picture_reframe")
            if (
                reframe
                and src - 0.2 < reframe["end"] - trim
                and src + length / rate + 0.2 > reframe["start"] - trim
            ):
                continue
            if modern:
                if any(
                    at - 1.8 <= start + (obs["at"] - trim) * rate <= at + length + 1.0
                    for obs in scene["observed"]
                ):
                    continue
                if scene["beats"] and not scene["recut"]:
                    beat = next(
                        (
                            (a, b)
                            for a, b, _ in scene["beats"]
                            if type(a) in (int, float) and type(b) in (int, float) and a <= src * rate < b
                        ),
                        None,
                    )
                    if not beat or at + length > start + beat[1] or at < start + beat[0] - 0.08:
                        continue
            end = onset + math.ceil(length * FPS / rate)
            if end >= len(frames):
                continue
            window = frames[onset : end + 1]
            cut_threshold = 36 if modern and kind in MOVEMENT else 30 if modern and kind == "sweat" else 18
            if any(
                ImageStat.Stat(ImageChops.difference(a, b)).mean[0] > cut_threshold
                for a, b in itertools.pairwise(window)
            ):
                continue
            if (
                kind in ("glint", "sweat", "heart", "laugh", "question")
                and not transfer
                and not (modern and kind == "sweat")
            ):
                y = max(60, y - (58 if kind == "glint" else 36))
            pos = _space(window, x, y, box, max(120, title_height), 1500, scale)
            used_scale = scale
            if not pos and modern and kind != "focus" and at >= 2 and not scene["recut"]:
                used_scale = min(scale, {"spark": 0.51, "speed": 0.78}.get(kind, 0.62))
                pos = _compact_space(window, x, y, box, max(120, title_height), used_scale, kind)
                if not pos and used_scale > 0.62:
                    used_scale = 0.62
                    pos = _compact_space(window, x, y, box, max(120, title_height), used_scale, kind)
            if not pos:
                continue
            if modern:
                distance = math.dist((x, y), ((pos[0] - box[0]) * W / box[2], (pos[1] - box[1]) * H / box[3]))
                if kind == "sweat" and (pos[1] < box[1] + box[3] * 0.24 or pos[1] > box[1] + box[3] * 0.70):
                    continue
                max_distance = 62 if transfer else 84 if kind == "sweat" else 75
                if distance > max_distance or (kind == "speed" and pos[1] < box[1] + box[3] * 0.24):
                    continue
                score -= distance * 0.7
                if at < gap and used_scale == scale and not occupied:
                    score += 185
                if kind == "speed" and abs(pos[0] - box[0] - box[2] / 2) > box[2] * 0.19:
                    score += 35
                if transfer:
                    score += 120
                if kind == "speed" and i >= 1 and i + 5 < len(frames):
                    score += (
                        sum(
                            min(22, ImageStat.Stat(ImageChops.difference(frames[k], frames[k + 1])).mean[0])
                            for k in range(i - 1, i + 5)
                        )
                        / 2
                    )
            if not modern:
                accepted.append(at)
            track = (
                _drop_path(window, box, pos, used_scale, title_height)
                if modern and kind == "sweat"
                else [pos, pos]
            )
            candidates.append(
                (
                    score,
                    {
                        "kind": kind,
                        "start": at,
                        "duration": length,
                        "design": check["design"],
                        "timing": "adaptive",
                        "motion_version": 4,
                        "intensity": 2,
                        "scale": used_scale,
                        "origin": track[0],
                        "points": track[0] + track[-1],
                        "track": track,
                        "guards": [],
                        "safe": [24, max(120, title_height), 970, 1500],
                        "sync": "picture",
                        "source": "motion_scan",
                        **(
                            {"flow": [0.4, 0.82, 1.0, 0.95, 0.74, 0.45]} if modern and kind == "speed" else {}
                        ),
                    },
                )
            )
            if len(accepted) >= limit * 2:
                break
    selected = list(existing)
    for _, e in sorted(candidates, key=lambda c: c[0], reverse=True):
        if len(selected) >= limit:
            break
        if e["kind"] == "focus" and selected:
            continue
        if any(
            m["kind"] == e["kind"] and abs(m["start"] - e["start"]) < max(30, total * 0.55) for m in selected
        ):
            continue
        if not any(
            abs(e["start"] - m["start"]) < gap * (2 if m["kind"] == e["kind"] else 1) for m in selected
        ):
            selected.append(e)
    return sorted(selected, key=lambda e: e["start"]), failed
