"""Local image-video caption protection. Never invoke a generation provider."""

from __future__ import annotations

import json
from math import ceil
import os
from pathlib import Path
import subprocess
import unicodedata
from tempfile import TemporaryDirectory

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, ImageStat

from newsflow.video.engine import font_path
from newsflow.video.tts import local_process_env
from newsflow.video.ai.clips import FORMAT_WHITELIST

WIDTH, HEIGHT = 360, 640


def input_caption(prompt):
    """Only the exact suffix from Image Studio is copy. Never display a topic as copy."""
    if not isinstance(prompt, str):
        return None
    lines = prompt.splitlines()
    if lines and lines[-1] == "이미지에 글자나 문구를 넣지 마세요.":
        return ""
    marker = "이미지에 넣을 문구(원문 유지): "
    if (
        len(lines) >= 2
        and lines[-2].startswith(marker)
        and lines[-1]
        == "문구를 이미지와 조화롭게 디자인하세요. 읽기 쉬운 한글, 여백과 강조색을 사용하고 글자를 자르지 마세요."
    ):
        value = lines[-2][len(marker) :].strip()
        if 0 < len(value) <= 120:
            return value
    return None


def draft_caption(sessions, identifier):
    from newsflow.db.models import IntelligenceRun

    if sessions is None or type(identifier) is not int:
        return None
    with sessions() as session:
        row = session.get(IntelligenceRun, identifier)
        if row and row.kind == "image_draft":
            return input_caption((row.result or {}).get("prompt"))
    return None


def _letters(value):
    return "".join(c for c in unicodedata.normalize("NFKC", value).casefold() if c.isalnum())


def fallback_start(readings, text, seconds):
    """Start just after the last confirmed reading, not after the first missing one."""
    indices = sample_indices(seconds)
    if not isinstance(readings, list) or len(readings) != len(indices):
        return 0
    expected = _letters(text) or "".join(text.split())
    for i, lines in enumerate(readings):
        if not isinstance(lines, list) or not all(isinstance(line, str) for line in lines):
            return 0
        raw = "".join(lines)
        if expected not in (_letters(raw) or "".join(raw.split())):
            return indices[i - 1] + 1 if i else 0
    return None


def _read_caption(frames, text, work, seconds):
    if os.name != "nt" or not frames:
        return 0
    shell = (
        Path(os.environ.get("SystemRoot", "C:/Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    )
    script = Path(__file__).resolve().parents[1] / "video/read_headline.ps1"
    try:
        with TemporaryDirectory(dir=work) as temp:
            for index, gray in enumerate(frames):
                frame = Image.frombytes("L", (WIDTH, HEIGHT), gray)
                frame.resize((WIDTH * 2, HEIGHT * 2)).convert("RGB").save(
                    Path(temp) / f"opening-sample-{index}.png"
                )
            env = local_process_env()
            env.pop("NEWSFLOW_OCR_BOXES", None)
            result = subprocess.run(
                [
                    str(shell),
                    "-NoProfile",
                    "-NonInteractive",
                    "-Command",
                    script.read_text(encoding="utf-8-sig"),
                ],
                cwd=temp,
                env=env,
                check=True,
                timeout=12,
                capture_output=True,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            rows = json.loads(result.stdout.decode("utf-8-sig"))
            return fallback_start(rows, text, seconds)
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        return 0


def _runs(values, gap=2):
    """Half-open ranges of nearby glyph strokes, ignoring narrow gaps."""
    start = previous = None
    for index, active in enumerate(values):
        if not active:
            continue
        if previous is not None and index - previous > gap + 1:
            yield start, previous + 1
            start = None
        if start is None:
            start = index
        previous = index
    if previous is not None:
        yield start, previous + 1


def _stroke_rows(gray):
    # A persistent decorative title can be unreadable to Windows OCR. Look for
    # a row of separated high-contrast, pen-width strokes, not a static backdrop.
    for plane in (gray, ImageChops.invert(gray)):
        ink = plane.point(lambda v: 255 if v >= 174 else 0)
        contrast = ImageChops.subtract(plane, plane.filter(ImageFilter.MinFilter(7)))
        strokes = ImageChops.darker(ink, contrast.point(lambda v: 255 if v >= 74 else 0))
        data = strokes.tobytes()
        counts = [data.count(255, i, i + WIDTH) for i in range(0, len(data), WIDTH)]
        for y, end in _runs([n >= 7 for n in counts]):
            h = end - y
            if not 12 <= h <= 76:
                continue
            cols = [data[y * WIDTH + x:end * WIDTH:WIDTH].count(255) for x in range(WIDTH)]
            for x, right in _runs([v >= 2 for v in cols], gap=min(18, h // 2)):
                w = right - x
                if w < max(50, h * 1.5) or w > WIDTH * .96:
                    continue
                box = (x, y, right, end)
                ref = strokes.crop(box)
                n = ref.histogram()[255]
                if not .08 <= n / (w * h) <= .48:
                    continue
                # Reject broad light/dark surfaces and single outlines.
                if ink.crop(box).histogram()[255] > .55 * w * h:
                    continue
                if sum(v >= h * .25 for v in cols[x:right]) < w * .18:
                    continue
                if sum(row.count(b'\x00\xff') >= 5 for row in
                       (data[i * WIDTH + x:i * WIDTH + right] for i in range(y, end))) < h * .35:
                    continue
                yield box, ref, plane is gray


def persistent_lettering(frames):
    """Cross-check both stroke and surrounding paper on every sample, including the tail."""
    if len(frames) != 8 or any(len(f) != WIDTH * HEIGHT for f in frames):
        return False
    images = [Image.frombytes("L", (WIDTH, HEIGHT), f) for f in frames]
    found = False
    for box, ref, light in _stroke_rows(images[0]):
        outside = ImageChops.invert(ref.filter(ImageFilter.MaxFilter(5)))
        n, m = ref.histogram()[255], outside.histogram()[255]
        if m < n * .45:
            continue
        initial = images[0].crop(box)
        paper = ImageStat.Stat(initial, outside)
        if paper.stddev[0] > 26 or abs(ImageStat.Stat(initial, ref).mean[0] - paper.mean[0]) < 120:
            continue
        found = True
        for image in images[1:]:
            crop = image.crop(box)
            if not light:
                crop = ImageChops.invert(crop)
            current = crop.point(lambda v: 255 if v >= 144 else 0)
            overlap = ImageChops.multiply(ref, current).histogram()[255] / n
            spill = ImageChops.multiply(outside, current).histogram()[255] / m
            if overlap < .48 or overlap - spill < .38:
                return False
    return found


def caption_start(frames, text, work, seconds):
    """OCR misses alone are not evidence that artwork needs a second caption."""
    start = _read_caption(frames, text, work, seconds)
    if start is not None and persistent_lettering(frames):
        return None
    return start


def lettering_transition(binary, clip, seconds):
    """Time a replacement even when the letters cannot be transcribed.

    Independently track the contrast of strokes present early and gone at the end.
    This path only delays the input copy when there is positive visual evidence.
    """
    if seconds < 3 or seconds > 30:
        return 0
    command = [
        str(binary),
        "-nostdin",
        "-v",
        "error",
        "-protocol_whitelist",
        "file",
        "-format_whitelist",
        FORMAT_WHITELIST,
        "-i",
        str(clip.resolve()),
        "-an",
        "-vf",
        f"fps=4,scale={WIDTH}:{HEIGHT}:flags=area,format=gray",
        "-frames:v",
        str(int(seconds * 4)),
        "-pix_fmt",
        "gray",
        "-f",
        "rawvideo",
        "-",
    ]
    try:
        data = subprocess.run(
            command,
            capture_output=True,
            check=True,
            timeout=20,
            env=local_process_env(),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return 0
    size = WIDTH * HEIGHT
    frames = [data[i : i + size] for i in range(0, len(data) - size + 1, size)]
    if len(frames) < 10:
        return 0
    region = _disappearing_strokes(frames[:8:2], frames[-2], frames[-1])
    if not region:
        return 0
    first, last = frames[0], frames[-1]
    sign = 1 if region["dark"] else -1
    anchors = [
        i
        for y in range(region["y"], region["y"] + region["h"])
        for i in range(y * WIDTH + region["x"], y * WIDTH + region["x"] + region["w"])
        if (last[i] - first[i]) * sign > 85 and all(abs(frame[i] - first[i]) < 34 for frame in frames[1:8:2])
    ]
    if len(anchors) < 240:
        return 0
    for n, frame in enumerate(frames):
        if (
            sum((last[i] - frame[i]) * sign > 0.54 * abs(last[i] - first[i]) for i in anchors)
            < len(anchors) * 0.68
        ):
            return max(0, int((n - 0.5) * 30 / 4))
    return 0


def caption_card(text, width, height, frames, path):
    """Rasterize untrusted copy once. It never enters a filter expression or a shell."""
    from newsflow.video.engine import text_lines

    face = font_path()
    bold = face.with_name("malgunbd.ttf")
    if face.name.lower() == "malgun.ttf" and bold.is_file():
        face = bold
    draw = ImageDraw.Draw(Image.new("L", (1, 1)))
    for size in range(round(width * 0.055), 9, -1):
        font = ImageFont.truetype(str(face), size)
        limit = int(width * 0.78)
        lines = text_lines(draw, text, font, limit)
        if len(lines) == 2 and size > width * 0.039 and font.getlength(text) < limit * 1.35:
            continue
        if len(lines) == 2:
            pairs = [(text[:i].rstrip(), text[i:].lstrip()) for i, ch in enumerate(text) if ch == " "]
            fits = [pair for pair in pairs if max(map(font.getlength, pair)) <= limit]
            if fits:
                lines = min(fits, key=lambda pair: abs(font.getlength(pair[0]) - font.getlength(pair[1])))
        spacing = round(size * 0.32)
        content = "\n".join(lines)
        left, top, right, bottom = draw.multiline_textbbox(
            (0, 0), content, font=font, spacing=spacing, align="center"
        )
        if bottom - top <= height * 0.15 and right - left <= width * 0.8:
            break
    pad = round(width * 0.021)
    w, h = ceil(right - left) + pad * 2, ceil(bottom - top) + pad * 2
    layer = Image.new("RGBA", (w, h))
    draw = ImageDraw.Draw(layer)
    draw.rounded_rectangle((0, 0, w - 1, h - 1), radius=pad, fill=(10, 20, 41, 218))
    draw.multiline_text(
        (pad - left, pad - top),
        content,
        font=font,
        spacing=spacing,
        align="center",
        fill="#fff5d3",
        stroke_width=1,
        stroke_fill="#fff5d3",
    )
    layer.save(path)

    # Prefer uncluttered bands away from the subject, the right controls and the bottom UI.
    x = min((width - w) // 2, int(width * 0.90) - w)
    positions = (max(round(height * 0.045), round(height * 0.144) - h), int(height * 0.78) - h)

    def clutter(y):
        box = (
            int(x * WIDTH / width),
            int(y * HEIGHT / height),
            int((x + w) * WIDTH / width),
            int((y + h) * HEIGHT / height),
        )
        return sum(Image.frombytes("L", (WIDTH, HEIGHT), frame).crop(box).entropy() for frame in frames)

    y = min(positions, key=clutter)
    return x // 2 * 2, y // 2 * 2


def sample_indices(seconds):
    end = int(seconds * 30) - 1
    # Include the last encoded frame. Compare both sides of a possible late fade.
    return (0, end // 6, end // 3, end // 2, end * 2 // 3, end * 3 // 4, end - 6, end)


def samples(binary, clip, seconds):
    indices = sample_indices(seconds)
    select = "+".join(f"eq(n,{i})" for i in indices)
    command = [
        str(binary),
        "-nostdin",
        "-v",
        "error",
        "-protocol_whitelist",
        "file",
        "-format_whitelist",
        FORMAT_WHITELIST,
        "-i",
        str(clip.resolve()),
        "-vf",
        f"fps=30,tpad=stop_mode=clone:stop_duration=2,select='{select}',"
        f"scale={WIDTH}:{HEIGHT}:flags=area,format=gray",
        "-frames:v",
        str(len(indices)),
        "-fps_mode",
        "passthrough",
        "-pix_fmt",
        "gray",
        "-f",
        "rawvideo",
        "-",
    ]
    try:
        data = subprocess.run(
            command,
            capture_output=True,
            check=True,
            timeout=45,
            env=local_process_env(),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    size = WIDTH * HEIGHT
    if len(data) != size * len(indices):
        return []
    return [data[i : i + size] for i in range(0, len(data), size)]


def fading_caption(frames):
    """Find high-contrast strokes that stay put, then disappear on a plain background."""
    if len(frames) != 8:
        return None
    for anchor in (5, 3):
        region = _disappearing_strokes(frames[: anchor + 1], frames[-2], frames[-1])
        if region:
            return dict(region, anchor=anchor)
    return None


def _disappearing_strokes(stable, late, last):
    first, *middle = stable
    tiles = {}
    for i, value in enumerate(first):
        diff = last[i] - value
        if abs(diff) < 55 or abs(late[i] - last[i]) > abs(diff) + 12:
            continue
        if (diff > 0 and last[i] < 178) or (diff < 0 and last[i] > 96):
            continue
        x, y = i % WIDTH, i // WIDTH
        if not 6 <= x < WIDTH - 6 or not 6 <= y < HEIGHT - 6:
            continue
        if any(abs(f[i] - value) > 38 for f in middle):
            continue
        neighbors = (i - 4, i + 4, i - 4 * WIDTH, i + 4 * WIDTH)
        if (
            max(abs(first[k] - value) for k in neighbors) < 47
            or max(abs(last[k] - last[i]) for k in neighbors) > 27
        ):
            continue
        key = (x // 10, y // 10, diff > 0)
        tiles[key] = tiles.get(key, 0) + 1
    groups = []
    active = {k for k, n in tiles.items() if n >= 4}
    while active:
        seed = min(active)
        queue = [seed]
        active.remove(seed)
        for x, y, dark in queue:
            for u in range(x - 2, x + 3):
                for v in range(y - 2, y + 3):
                    neighbor = (u, v, dark)
                    if neighbor in active:
                        active.remove(neighbor)
                        queue.append(neighbor)
        if len(queue) < 6:
            continue
        xs, ys, _ = zip(*queue)
        x0, y0 = min(xs) * 10, min(ys) * 10
        w, h = (max(xs) - min(xs) + 1) * 10, (max(ys) - min(ys) + 1) * 10
        score = sum(tiles[k] for k in queue)
        # Reject small badges, scattered pixels and full scene changes.
        if w >= 110 and h >= 30 and score >= max(240, w * h * 0.04) and w * h < WIDTH * HEIGHT * 0.38:
            groups.append((score, x0, y0, w, h, dark))
    if not groups:
        return None
    score, x, y, w, h, dark = max(groups)
    return {"x": x, "y": y, "w": w, "h": h, "dark": dark, "anchors": score}


def _peak(rgb):
    r, g, b = rgb.split()
    return ImageChops.lighter(r, ImageChops.lighter(g, b))


def _stationary_ink(early, last, dark):
    """Keep fixed strokes and coloured accents. Exclude changing sky, hair and passers-by."""
    anchor = early[-1]
    votes = Image.new("L", anchor.size)
    for frame in early[:-1]:
        drift = _peak(ImageChops.difference(anchor, frame))
        votes = ImageChops.add(votes, drift.point(lambda v: int(v <= 42)))
    # A glint or a passing subject can briefly wash out one part of a glyph.
    stable = votes.point(lambda v: 255 if v == len(early) - 1 else 0)
    difference = _peak(ImageChops.difference(anchor, last)).point(lambda v: 255 if v > 48 else 0)
    gray = anchor.convert("L")
    tone = gray.point(lambda v: 255 if (v < 150 if dark else v > 166) else 0)
    # A yellow highlight may have the same luminance as a bright sky.
    saturation = anchor.convert("HSV").getchannel("S").point(lambda v: 255 if v >= 135 else 0)
    ink = ImageChops.lighter(tone, saturation)
    core = ImageChops.darker(stable, ImageChops.darker(difference, ink))
    # Reconnect edges even where the background underneath matches part of the ink.
    vivid = anchor.convert("HSV").getchannel("S").point(lambda v: 255 if v >= 170 else 0)
    supported = ImageChops.lighter(vivid, ImageChops.darker(ink, votes.point(lambda v: 255 if v >= 2 else 0)))
    for _ in range(8):
        core = ImageChops.darker(core.filter(ImageFilter.MaxFilter(5)), supported)
    core = core.filter(ImageFilter.MedianFilter(3))
    if not 0.008 < ImageStat.Stat(core).mean[0] / 255 < 0.55:
        return None
    # A few pixels of camera drift can produce a second outline while the
    # original title is fading. Cover that fringe only on clean, flat backing.
    if dark:
        spread = core.filter(ImageFilter.MaxFilter(17))
        ring = ImageChops.subtract(spread, core.filter(ImageFilter.MaxFilter(7)))
        if ring.getbbox():
            backing = ImageStat.Stat(gray, ring)
            if backing.mean[0] > 202 and backing.stddev[0] < 33:
                return spread.filter(ImageFilter.GaussianBlur(1.6))
    return core.filter(ImageFilter.MaxFilter(7)).filter(ImageFilter.GaussianBlur(1.25))


def fixed_artwork(binary, clip, region, seconds, width, height, path):
    """Extract one transparent title track from the clip, without re-typesetting the words."""
    if not region or width * HEIGHT != height * WIDTH:
        return None
    # Look beyond the high-contrast lines for decorations above/beside the text.
    pad = min(72, max(20, region["h"] // 2))
    x = max(0, region["x"] - pad)
    y = max(0, region["y"] - pad)
    w = min(WIDTH, region["x"] + region["w"] + pad) - x
    h = min(HEIGHT, region["y"] + region["h"] + pad) - y
    indices = sample_indices(seconds)
    start = indices[region["anchor"]]
    selected = (*indices[: region["anchor"] + 1], indices[-1])
    expression = "+".join(f"eq(n,{i})" for i in selected)
    cmd = [
        str(binary), "-nostdin", "-v", "error", "-protocol_whitelist", "file",
        "-format_whitelist", FORMAT_WHITELIST, "-i", str(clip.resolve()), "-an",
        "-vf", f"fps=30,tpad=stop_mode=clone:stop_duration=2,select='{expression}',"
        f"scale={2*WIDTH}:{2*HEIGHT}:flags=area,crop={2*w}:{2*h}:{2*x}:{2*y}",
        "-fps_mode", "passthrough", "-frames:v", str(len(selected)), "-pix_fmt", "rgb24",
        "-f", "rawvideo", "-",
    ]
    try:
        raw = subprocess.run(
            cmd, capture_output=True, check=True, timeout=45, env=local_process_env(),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout
        stride = w * h * 12
        if len(raw) != len(selected) * stride:
            return None
        frames = [Image.frombytes("RGB", (2*w, 2*h), raw[i:i+stride]) for i in range(0, len(raw), stride)]
        matte = _stationary_ink(frames[:-1], frames[-1], region["dark"])
        if matte is None:
            return None
        layer = frames[-2]
        layer.putalpha(matte)
        left, top = int(x * width / WIDTH) // 2 * 2, int(y * height / HEIGHT) // 2 * 2
        size = round((x + w) * width / WIDTH) - left, round((y + h) * height / HEIGHT) - top
        layer.resize(size, Image.Resampling.LANCZOS).save(path)
        return left, top, start + 1
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def check_overlay_tail(binary, movie, seconds, layer, width, height, x, y):
    """Measure the encoded image under opaque lettering near the end, including the last frame."""
    observed = samples(binary, movie, seconds)
    if not observed:
        return None
    with Image.open(layer) as source:
        size = round(source.width * WIDTH / width), round(source.height * HEIGHT / height)
        copy = source.resize(size, Image.Resampling.BOX)
    left, top = round(x * WIDTH / width), round(y * HEIGHT / height)
    ink = copy.getchannel('A').point(lambda a: 255 if a >= 246 else 0)
    total = ink.histogram()[255]
    if not total:
        return None
    expected = copy.convert('L')
    ratios = []
    for data in observed[-2:]:
        actual = Image.frombytes('L', (WIDTH, HEIGHT), data).crop((left, top, left+size[0], top+size[1]))
        diff = ImageChops.difference(actual, expected)
        ratios.append(round(sum(diff.histogram(ink)[:56]) / total, 3))
    return ratios


def restore_filter(region, width, height, seconds):
    """Reuse the last intact lettering, including its colours, without freezing the whole image."""
    if not region:
        return ""
    sx, sy = width / WIDTH, height / HEIGHT

    def aligned(value):
        return int(value) // 2 * 2

    # Light lettering needs a tight crop to keep nearby highlights out of the mask.
    a, b, c, e = (6, 15, 17, 17) if region["dark"] else (0, 14, 18, 7)
    left = max(0, aligned((region["x"] - a) * sx))
    top = max(0, aligned((region["y"] - b) * sy))
    right = min(width, aligned((region["x"] + region["w"] + c) * sx))
    bottom = min(height, aligned((region["y"] + region["h"] + e) * sy))
    start = sample_indices(seconds)[region["anchor"]]
    # Keep sparse pre-roll timestamps until the snapshot so overlay doesn't queue
    # the full-resolution movie waiting for the second stream's first frame.
    # Dark strokes on pale paper or light strokes on dark backgrounds. Feather around the ink.
    level = "clip((226-val)*9,0,255)" if region["dark"] else "clip((val-142)*9,0,255)"
    if not region["dark"]:
        # Light ink on darker skies: use the original colour before moving objects cross the text.
        return (
            f",split[track][snapshot];[snapshot]trim=end_frame=1,"
            f"crop={right - left}:{bottom - top}:{left}:{top},split[ink][luma];"
            f"[luma]extractplanes=y,lut=y='{level}',erosion,dilation,split[fill][edge];"
            f"[edge]dilation,dilation,dilation,dilation,gblur=sigma=1.8[matte];"
            f"[ink]split[base][fg];[base]lutyuv=y=38:u=128:v=128[outline];"
            f"[fg][fill]alphamerge[fgfilled];[outline][fgfilled]overlay[paint];"
            f"[paint][matte]alphamerge[lettering];[track][lettering]overlay={left}:{top}:"
            f"eof_action=repeat:enable='gte(n,{start + 1})'"
        )
    return (
        f",split[track][snapshot];[snapshot]trim=end_frame={start + 1},select='not(mod(n,10))+eq(n,{start})',"
        f"crop={right - left}:{bottom - top}:{left}:{top},split[ink][luma];"
        f"[luma]extractplanes=y,lut=y='{level}',dilation,dilation,dilation,dilation,dilation,dilation,gblur=sigma=1.6[matte];"
        f"[ink][matte]alphamerge[lettering];[track][lettering]overlay={left}:{top}:"
        f"eof_action=repeat:enable='gte(n,{start + 1})'"
    )
