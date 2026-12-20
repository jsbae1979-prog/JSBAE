"""Two local, versioned posters per committed movie. No provider or editing calls."""

from __future__ import annotations

import hashlib
import io
import json
import logging
import re
import subprocess
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps, ImageStat

from newsflow.video.ai.clips import FORMAT_WHITELIST, probe_clip
from newsflow.video.engine import FFmpegAdapter
from newsflow.video_models.catalog import CONFIG

from .compose import digest
from .episode_policy import load_edit_presets
from .registry import atomic_json, safe_path

SIZE = (1080, 1920)
COVER = re.compile(r"cover-([a-f0-9]{64})\.jpg")
SLOTS = ("a", "b")


def version(p):
    key = p.get("output_sha256")
    if re.fullmatch(r"final-[1-9]\d*\.mp4", p.get("output") or "") and re.fullmatch(
        "[a-f0-9]{64}", key or ""
    ):
        return key
    return None


def record(folder, p):
    """A thumbnail choice is independent of the project journal and its paid receipts."""
    key = version(p)
    if key:
        return folder / f"covers-{key}.json"
    return None


@lru_cache(maxsize=512)
def _valid_picture(path, stamp):
    # Stat changes invalidate the cached check, including replacement under the same name.
    if digest(path) != path.stem[6:]:
        return False
    with Image.open(path) as image:
        if image.format != "JPEG" or image.size != SIZE:
            return False
        image.verify()
    return True


def _manifest(folder, p):
    path = record(folder, p)
    if path is None or not path.is_file():
        return None
    try:
        if safe_path(path, folder).stat().st_size > 4096:
            return None
        info = json.loads(path.read_bytes())
        if info["selected"] not in SLOTS or info["version"] != version(p):
            return None
        files = info["files"]
        for slot in SLOTS:
            name = files[slot]
            if not COVER.fullmatch(name):
                return None
        if files["a"] != files["b"]:
            return info
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return None


def read(folder, p):
    info = _manifest(folder, p)
    if info:
        try:
            for slot in SLOTS:
                path = safe_path(folder / info["files"][slot], folder)
                st = path.stat()
                if not path.is_file() or not 0 < st.st_size < 16 * 1024 * 1024:
                    return None
                if not _valid_picture(path, (st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)):
                    return None
            return info
        except (OSError, ValueError):
            pass
    return None


def public(folder, p):
    key = version(p)
    if not key:
        return {}
    info = read(folder, p)
    data = {"cover_version": key}
    if info:
        base = f"/api/character-studio/projects/{p['id']}/assets/"
        data.update(cover_selected=info["selected"], cover_urls={k: base + info["files"][k] for k in SLOTS})
    return data


def _decode(ffmpeg, path, filters, limit, seek=0):
    return subprocess.run(
        [
            str(ffmpeg),
            "-nostdin",
            "-loglevel",
            "error",
            "-threads",
            "2",
            "-protocol_whitelist",
            "file",
            "-format_whitelist",
            FORMAT_WHITELIST,
            "-ss",
            f"{seek:.5f}",
            "-i",
            str(path),
            "-an",
            "-sn",
            "-dn",
            "-vf",
            filters,
            "-frames:v",
            str(limit),
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "pipe:1",
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=True,
        timeout=45,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ).stdout


def _distance(a, b):
    return sum(ImageStat.Stat(ImageChops.difference(a, b)).mean) / 3


def _timeline_row(p, at):
    rows = (p.get("edit") or {}).get("timeline") or []
    return next(
        (
            row
            for row in rows
            if isinstance(row, dict)
            and isinstance(row.get("start"), (float, int))
            and isinstance(row.get("seconds"), (float, int))
            and row["start"] <= at < row["start"] + row["seconds"]
        ),
        {},
    )


def _candidates(ffmpeg, path, seconds, p):
    # Rank at low resolution, then inspect a small number of distinct actual frames.
    count = min(108, max(6, round(seconds * 2)))
    raw = _decode(ffmpeg, path, f"fps={count}/{seconds:.6f},scale=108:192:flags=area", count)
    step = 108 * 192 * 3
    shots = []
    for s in (p.get("plan") or {}).get("scenes", []):
        shots.extend(s.get("shot_timeline") or [])
    edit = p.get("edit") or {}
    cues = edit.get("caption_cues") or [] if edit.get("captions_added") else []
    frames = []
    for i in range(len(raw) // step):
        image = Image.frombytes("RGB", (108, 192), raw[i * step : (i + 1) * step])
        frames.append(image.crop((5, 48, 103, 151)))
    if len(frames) < 2:
        raise ValueError("영상에서 서로 다른 시점을 찾지 못했습니다.")
    options = []
    for i, im in enumerate(frames):
        at = (i + 0.5) * seconds / count
        mono = im.convert("L")
        stats = ImageStat.Stat(mono)
        edges = ImageChops.difference(mono, mono.filter(ImageFilter.GaussianBlur(1.3)))
        detail = ImageStat.Stat(edges).mean[0]
        brightness = stats.mean[0]
        score = min(9, detail) * 2 + min(54, stats.stddev[0]) * 0.22
        if brightness < 23 or brightness > 238 or stats.stddev[0] < 8:
            score -= 65
        if any(a <= at <= b for a, b, *_ in cues):
            score -= 13
        motion = min(_distance(im, frames[max(0, i - 1)]), _distance(im, frames[min(len(frames) - 1, i + 1)]))
        score += min(motion, 22) * 0.22 - max(0, motion - 48) * 0.4
        shot = next((s for s in shots if s["start"] <= at < s["end"]), {})
        action = str(shot.get("action", ""))
        close = bool(re.search(r"클로즈|근접|close.up|리액션", str(shot.get("camera", "")), re.IGNORECASE))
        chase = bool(re.search(r"달리|질주|쫓|탈출|뛰|점프|잡아|던지|밀어|추격", action))
        feeling = bool(re.search(r"놀라|웃|얼어|경악|반전|미소|눈물|기뻐|반응|당황|표정", action))
        beat = next(
            (
                m["kind"]
                for m in edit.get("reaction_marks", [])
                if m["start"] <= at <= m["start"] + m["duration"]
            ),
            None,
        )
        if beat in {
            "alert",
            "shock",
            "anger",
            "laugh",
            "sweat",
            "glint",
            "question",
            "heart",
            "dizzy",
            "sleep",
        }:
            score += 13
            feeling = True
        score += min(8, ImageStat.Stat(edges.crop((16, 1, 82, 54))).mean[0])
        boundary = shot.get("id") or _timeline_row(p, at).get("id")
        options.append((at, score, im.resize((12, 14)), boundary, close, chase, feeling))

    def first(o):
        at, score, _, _, close, chase, feeling = o
        return score + 9 * chase + 4 * close + 4 * feeling - 22 * abs(at / seconds - 0.27)

    a = max(options, key=first)

    def second(o):
        at, score, feature, shot, close, _, feeling = o
        return (
            score
            + 4 * close
            + 16 * feeling
            + min(48, _distance(a[2], feature)) * 0.45
            - 19 * abs(at / seconds - 0.83)
            - 15 * bool(shot and shot == a[3])
        )

    different = [o for o in options if abs(o[0] - a[0]) >= seconds * 0.19 and o[1] > -20]
    b = max(different or [o for o in options if o is not a], key=second)

    def shortlist(primary, other, rank):
        choices = [primary]
        ranked = sorted(options, key=rank, reverse=True)
        for option in ranked:
            if option[1] <= -20 or option is other:
                continue
            if any(
                abs(option[0] - o[0]) < min(1.5, seconds * 0.08)
                or (option[3] and o[3] == option[3])
                or _distance(option[2], o[2]) < 6
                for o in choices
            ):
                continue
            choices.append(option)
            if len(choices) == 4:
                break
        if len(choices) == 1:
            # A single long take can have a safe later composition without a shot boundary.
            choices.extend(
                o
                for o in ranked
                if o is not other
                and o[1] > -20
                and abs(o[0] - primary[0]) >= seconds * 0.12
                and _distance(o[2], primary[2]) >= 6
            )
        return [(o[0], o[3]) for o in choices[:4]]

    return shortlist(a, b, first), shortlist(b, a, second)


def _headline(p, second):
    plan = p.get("plan") or {}

    def clean(s):
        return " ".join(re.sub(r"[^\w가-힣 !?.,…·‘’“”'~&+\-]", " ", str(s)).split())

    title = clean(plan.get("title") or p.get("title") or "")
    lines = [clean(line) for line in (plan.get("screen_headline") or []) if clean(line)]
    if second and lines:
        question = next((s for s in reversed(lines) if "?" in s and len(s) <= 16), None)
        if question:
            title = question
        elif len(lines) == 2 and max(map(len, lines)) <= 10:
            return lines
        else:
            title = min(lines, key=len)
    if len(title) > 22:
        title = clean(plan.get("title_emphasis") or "") or (lines[0] if lines else title)
    if len(title) > 26:
        title = title[:25].rsplit(" ", 1)[0] + "…"
    if not title or len(title) < 4:
        return [title or "캐릭터 쇼츠"]
    if "," in title and all(title.split(",", 1)):
        return [line.strip() + ("," if not i else "") for i, line in enumerate(title.split(",", 1))]
    breaks = [i for i, c in enumerate(title) if c == " "]
    split = min(breaks, key=lambda x: abs(x / len(title) - 0.43)) if breaks else len(title) // 2
    return [title[:split].strip(), title[split:].strip()]


def _lettering(lines, second):
    sheet = Image.new("RGBA", (1080, 490))
    path = CONFIG.parent / load_edit_presets()["caption"]["font"]
    heights = [193, 211] if len(lines) == 2 else [246]
    center = 247 if len(lines) == 1 else 133
    for i, (text, h) in enumerate(zip(lines, heights, strict=True)):
        font = ImageFont.truetype(str(path), 240)
        try:
            font.set_variation_by_name("Black")
        except (ValueError, OSError):
            pass
        left, top, right, bottom = font.getbbox(text)
        size = min(1, 930 / max(1, right - left), h / max(1, bottom - top))
        font = ImageFont.truetype(str(path), max(18, int(240 * size)))
        try:
            font.set_variation_by_name("Black")
        except (ValueError, OSError):
            pass
        left, top, right, bottom = font.getbbox(text)
        stroke = round(font.size * 0.055)
        row = Image.new("RGBA", (right - left + 64, bottom - top + 72))
        draw = ImageDraw.Draw(row)
        accent = "#ffdf15" if not second else "#71f8ff"
        fill = accent if i == len(lines) - 1 else "#fffdf4"
        outline = "#0b0d22"
        for offset, color, edge in [
            (14, "#e73d21" if not second else "#3347bc", stroke + 3),
            (0, outline, stroke + 4),
        ]:
            draw.text(
                (31 - left, 27 - top + offset),
                text,
                font=font,
                fill=color,
                stroke_width=edge,
                stroke_fill=color,
            )
        draw.text(
            (31 - left, 27 - top),
            text,
            font=font,
            fill=fill,
            stroke_width=max(1, stroke // 4),
            stroke_fill=fill,
        )
        row = row.resize((min(1000, round(row.width * 1.10)), row.height), Image.Resampling.LANCZOS)
        sheet.alpha_composite(row, ((1080 - row.width) // 2, round(center - row.height / 2)))
        center += 196
    return sheet if second else sheet.rotate(3, Image.Resampling.BICUBIC)


def _picture(frame, p, at):
    """Remove only a recorded title band, never an estimated chunk of an actor's head."""
    edit = p.get("edit") or {}
    if not edit.get("top_title"):
        return frame
    box = _timeline_row(p, at).get("picture_box")
    layout = edit.get("title_layout")
    top = layout.get("band_height") if isinstance(layout, dict) else 0
    if isinstance(box, (list, tuple)) and len(box) == 4:
        top = box[1]
    if type(top) is int and 0 < top < SIZE[1] // 2:
        return frame.crop((0, top, *SIZE))
    return frame


def _faces(previews):
    """Reuse the local Windows detector in one batch, in preview coordinates."""
    from .studio_caption_layout import _boxes

    try:
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for i, sample in enumerate(previews.values()):
                sample.save(folder / f"face-{i}.png")
            detected = _boxes(folder, len(previews))
            if not isinstance(detected, dict):
                return {}
            return {t: detected.get(f"face-{i}") or [] for i, t in enumerate(previews)}
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}


TITLE_TOP = 42


def _title_ink(art):
    ink = art.crop(art.getchannel("A").getbbox())
    if ink.height > 345:
        ink = ink.resize((round(ink.width * 345 / ink.height), 345), Image.Resampling.LANCZOS)
    return ink


def _risk(sample, faces, ink):
    """Test a full-width composition against the actual ink, including stroke and shadow."""
    left = (SIZE[0] - ink.width) // 2
    right, bottom = left + ink.width, TITLE_TOP + ink.height
    scale = sample.width / SIZE[0]
    # Bottom-align the picture. A little breathing room above heads counts too.
    y = round(sample.height - (SIZE[1] - bottom - 36) * scale)
    if y <= 0:
        return ()
    x0, x1 = max(0, round((left - 32) * scale)), min(sample.width, round((right + 32) * scale))
    risks = []
    if any(x + w * 1.15 > x0 and x - w * 0.15 < x1 and fy - h * 0.3 < y for x, fy, w, h in faces):
        risks.append("face")
    # Local contrast and colour boundaries also catch small props, ears and stylized faces
    # that an ordinary human face detector cannot identify.
    small = sample.resize((144, round(sample.height * 144 / sample.width)), Image.Resampling.LANCZOS)
    delta = ImageChops.difference(small, small.filter(ImageFilter.GaussianBlur(4)))
    r, g, b = delta.split()
    detail = ImageChops.lighter(ImageChops.lighter(r, g), b)
    detail = detail.filter(ImageFilter.BoxBlur(4))
    ratio = small.width / sample.width
    zone = detail.crop((int(x0 * ratio), 0, round(x1 * ratio), max(1, round(y * ratio))))
    peak = zone.getextrema()[1]
    if peak >= 30:
        risks.append("detail")
    if peak >= 52:
        risks.append("high_contrast")
    return tuple(risks)


def _poster(frame, art, second):
    # Keep the entire foreground out of the lettering, even if the detector missed a prop.
    ink = _title_ink(art)
    picture_top = TITLE_TOP + ink.height + 28
    foreground = ImageOps.contain(frame, (SIZE[0], SIZE[1] - picture_top), Image.Resampling.LANCZOS)
    foreground = ImageEnhance.Color(ImageEnhance.Contrast(foreground).enhance(1.08)).enhance(1.12)
    origin = ((SIZE[0] - foreground.width) // 2, SIZE[1] - foreground.height)
    backdrop = ImageOps.fit(frame, (180, 320)).filter(ImageFilter.GaussianBlur(6))
    background = Image.blend(
        backdrop, Image.new("RGB", backdrop.size, "#101433" if not second else "#071f40"), 0.58
    )
    background = background.resize(SIZE)
    background.paste(foreground, origin)
    xy = ((SIZE[0] - ink.width) // 2, TITLE_TOP)
    if xy[1] + ink.getchannel("A").getbbox()[3] + 24 > origin[1]:
        raise ValueError("썸네일 제목과 영상 영역이 겹칩니다.")
    background.paste(ink, xy, ink)
    buf = io.BytesIO()
    background.save(buf, "JPEG", quality=94, subsampling=0)
    return buf.getvalue()


def store_pair(folder, p, pictures, *, review=None):
    """Publish both immutable pictures together, never partially change the active pair."""
    previous = _manifest(folder, p)
    files = {}
    with TemporaryDirectory(dir=folder) as scratch:
        for slot, data in zip(SLOTS, pictures, strict=True):
            name = f"cover-{hashlib.sha256(data).hexdigest()}.jpg"
            target = safe_path(folder / name, folder)
            tmp = Path(scratch) / name
            tmp.write_bytes(data)
            if not target.exists() or digest(target) != name[6:-4]:
                tmp.replace(target)
            files[slot] = name
    if files["a"] == files["b"]:
        raise ValueError("같은 표지가 중복되었습니다.")
    selected = previous["selected"] if previous else "a"
    info = {"version": version(p), "files": files, "selected": selected}
    if review:
        info["review"] = review
    atomic_json(record(folder, p), info, folder)


def _select_pair(shortlists, previews, faces, art, seconds):
    inks = [_title_ink(sheet) for sheet in art]
    risks = [
        {t: _risk(previews[t], faces.get(t, []), inks[i]) for t, _ in group}
        for i, group in enumerate(shortlists)
    ]
    features = {t: im.resize((16, 20)) for t, im in previews.items()}

    def cost(pair):
        a, b = pair
        flags = (risks[0][a[0]], risks[1][b[0]])
        return (
            sum("face" in f for f in flags),
            sum("detail" in f for f in flags),
            sum("high_contrast" in f for f in flags),
            _distance(features[a[0]], features[b[0]]) < 6,
            bool(a[1] and a[1] == b[1]),
            abs(a[0] - b[0]) < seconds * 0.15,
            -sum(bool(faces.get(t)) for t, _ in pair),
            shortlists[0].index(a) + shortlists[1].index(b),
        )

    pairs = ((a, b) for a in shortlists[0] for b in shortlists[1] if a[0] != b[0])
    chosen = min(pairs, key=cost)
    review = {}
    for i, slot in enumerate(SLOTS):
        original = shortlists[i][0][0]
        at = chosen[i][0]
        review[slot] = {
            "initial": round(original, 3),
            "seconds": round(at, 3),
            "initial_risks": risks[i][original],
            "selected_overlay_risks": risks[i][at],
            "candidates": len(shortlists[i]),
            "separate_title": True,
        }
    return chosen, review


def ensure(folder, p, film, *, simple=False):
    if read(folder, p):
        return
    if not version(p):
        raise ValueError("완성 영상을 확인하세요.")
    video = safe_path(folder / p["output"], folder)
    if digest(video) != version(p):
        raise ValueError("완성 영상이 바뀌었습니다.")
    binary = FFmpegAdapter.executable("ffmpeg", film.ffmpeg)
    seconds = probe_clip(video, film.ffprobe, max_seconds=365)["duration"]
    # A broken analysis pass or optional shot metadata must not block two local stills.
    groups = (
        ([(seconds * 0.25, None), (seconds * 0.45, None)], [(seconds * 0.72, None), (seconds * 0.89, None)])
        if simple
        else _candidates(binary, video, seconds, p)
    )
    design = {"title": p.get("title")} if simple else p
    art = [_lettering(_headline(design, second), second) for second in (False, True)]
    frames, previews = {}, {}
    for at in dict.fromkeys(t for group in groups for t, _ in group):
        raw = _decode(binary, video, "scale=1080:1920:flags=lanczos", 1, min(at, seconds - 0.04))
        picture = _picture(Image.frombytes("RGB", SIZE, raw), p, at)
        frames[at] = picture
        previews[at] = picture.resize((360, round(picture.height / 3)), Image.Resampling.LANCZOS)
    faces = _faces(previews)
    chosen, review = _select_pair(groups, previews, faces, art, seconds)
    pictures = (_poster(frames[t], art[i], bool(i)) for i, (t, _) in enumerate(chosen))
    store_pair(folder, p, pictures, review=review)
    if not read(folder, p):
        raise ValueError("저장된 썸네일 두 장을 확인하지 못했습니다.")


def on_finish(studio, folder, p):
    if p.get("status") != "complete" or not version(p):
        return
    for simple in (False, True):
        try:
            ensure(folder, p, studio.runtime.film, simple=simple)
            return True
        except Exception as exc:  # noqa: BLE001 - never restart a paid movie for a poster failure
            logging.getLogger(__name__).warning(
                "Local poster %s failed for %s (%s)",
                "fallback" if simple else "scan",
                p.get("id"),
                type(exc).__name__,
            )
    return False


def change(studio, identifier, data):
    from filelock import FileLock, Timeout

    from .studio_projects import StudioError

    folder = studio.folder(identifier)
    try:
        with FileLock(safe_path(folder / "worker.lock", folder), timeout=0):
            p = studio.read(identifier)
            if (
                p.get("status") != "complete"
                or not version(p)
                or set(data) != {"version", "choice"}
                or data["version"] != version(p)
            ):
                raise StudioError("완성본이 변경되었습니다. 작품을 다시 열어 주세요.")
            choice = data["choice"]
            info = read(folder, p)
            if choice == "prepare":
                if not info:
                    with studio.cover_work(p):
                        if not on_finish(studio, folder, p):
                            raise StudioError("썸네일을 만들지 못했습니다. 완성 영상과 저장 공간을 확인하세요.")
            elif choice in SLOTS and info:
                if info["selected"] != choice:
                    info["selected"] = choice
                    atomic_json(record(folder, p), info, folder)
            else:
                raise StudioError("저장된 썸네일을 선택하세요.")
            with studio._mutex:
                studio._finished_cards.pop(identifier, None)
    except Timeout:
        raise StudioError("작품을 저장 중입니다. 잠시 후 다시 선택하세요.") from None
    except StudioError:
        raise
    except Exception:  # noqa: BLE001 - keep local paths and decoder details private
        raise StudioError(
            "썸네일을 저장하지 못했습니다. 원본 영상과 저장 공간을 확인하고 다시 시도하세요."
        ) from None
    return studio.view(identifier)
