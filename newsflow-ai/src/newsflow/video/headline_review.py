"""Check the actual clip on the local PC before adding narration subtitles."""
import json
import os
import subprocess
import unicodedata
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from .news_headline import STYLES, timing
from .tts import local_process_env


def _key(text):
    return "".join(unicodedata.normalize("NFC", text).split())


def _sample_frames(seconds, start, end):
    last = max(0, int(seconds * 30) - 1)
    # Check both lines early, through the hold, and after their disappearance.
    hold = sorted({min(last, round(t*30)) for t in (.46, start*.62, start-.10) if 0 < t < start})
    after = sorted({min(last, round(t*30)) for t in (end+.06, (end+seconds)/2, seconds-.05) if t < seconds})
    return hold, [n for n in after if n not in hold]


def native_title_matches(binary, scene, spec, work, layout=None):
    start, end = timing(spec, scene.seconds)
    hold, after = _sample_frames(scene.seconds, start, end)
    if not hold or not after or not scene.clip_duration:
        return False
    ratio = scene.seconds / scene.clip_duration
    factor = ratio if scene.full_clip_fit else min(1.25, max(.8, ratio))
    wanted = "+".join(f"eq(n,{n})" for n in sorted(hold + after))
    graph = (f"setpts={factor:.6f}*(PTS-STARTPTS),scale=540:960:force_original_aspect_ratio=increase,"
             f"crop=540:960,fps=30,select='{wanted}',crop=540:320:0:0")
    env = local_process_env()
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        subprocess.run([str(binary), "-nostdin", "-v", "error", "-protocol_whitelist", "file",
                        "-y", "-f", scene.clip_format, "-stream_loop", "-1", "-i", str(scene.clip),
                        "-an", "-vf", graph, "-frames:v", str(len(hold+after)), "-fps_mode", "vfr",
                        "opening-sample-%02d.png"], cwd=work, env=env, check=True,
                       timeout=18, capture_output=True, creationflags=flags)
        # Execute installed local code; paths, article text and prompts never enter shell expressions.
        command = Path(__file__).with_name("read_headline.ps1").read_text(encoding="utf-8-sig")
        shell = Path(os.environ.get("SystemRoot", "C:/Windows"))/"System32/WindowsPowerShell/v1.0/powershell.exe"
        env["NEWSFLOW_OCR_BOXES"] = "1"
        result = subprocess.run([str(shell), "-NoProfile", "-NonInteractive", "-Command", command],
                                cwd=work, env=env, check=True, timeout=18, capture_output=True, creationflags=flags)
        readings = json.loads(result.stdout.decode("utf-8-sig"))
        from .news_opening_regions import resembles
        if len(readings) != len(hold+after):
            return False
        if layout is not None:
            # OCR coordinates are at half output size. The ordinary erase ends at y=550.
            bottoms = [max((round(r["bottom"]*2) for r in row if r["bottom"]*2 > 530
                            and resembles(r["text"],spec["lines"])),default=0) for row in readings]
            if sum(y > 0 for y in bottoms) >= 2:
                layout["title_bottom"] = max(bottoms)
        readings = [[r["text"] for r in row] for row in readings]
        expected = [_key(line) for line in spec["lines"]]
        return (len(readings) == len(hold+after)
                and all([_key(t) for t in row] == expected for row in readings[:len(hold)])
                and all(not row for row in readings[len(hold):]))
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        # Missing OCR/ambiguous recognition is recoverable using the approved local text.
        return False


def _layers(work, spec, font_path):
    width, height = 1080, 680
    wash = Image.new("RGBA", (1,height))
    wash.putdata([(241,248,248,round(255*max(0,min(1,(height-y)/215)))) for y in range(height)])
    wash.resize((width,height)).save(work/"opening-wash.png")
    # A heavy Korean face with a verified local fallback. No downloaded fonts.
    from .news_typography import typeface
    for index, line in enumerate(spec["lines"]):
        layer = Image.new("RGBA",(width,height))
        draw = ImageDraw.Draw(layer)
        file, _ = typeface(font_path, line.endswith("?"))
        size = 86 if index == 0 else 103
        font = ImageFont.truetype(str(file),size)
        measured = draw.textlength(line,font=font)
        if measured > 880:
            font = ImageFont.truetype(str(file),max(12,int(size*875/measured)))
        color = "#192934" if index == 0 else STYLES[spec["style"]][0]
        # Fit even unusually long previously saved headlines without rewriting the words.
        box = draw.textbbox((0,0),line,font=font,stroke_width=1)
        ink = Image.new("RGBA",(max(1,box[2]-box[0]+4),max(1,box[3]-box[1]+4)))
        ImageDraw.Draw(ink).text((2-box[0],2-box[1]),line,font=font,fill=color,stroke_width=1,stroke_fill=color)
        if ink.width>880:
            ink=ink.resize((880,max(1,round(ink.height*880/ink.width))),Image.Resampling.LANCZOS)
        center = spec["style"] == "violet" and not spec["lines"][1].endswith("?")
        x = max(82, (1000 - ink.width)//2) if center else 82
        layer.alpha_composite(ink,(x,174 if index == 0 else 298))
        layer.save(work/f"opening-line{index}.png")


def correction_filter(scene, spec, font, work, *, clean_background=False):
    start, end = timing(spec, scene.seconds)
    _layers(work,spec,font)
    # Remove provider lettering in the reserved upper band for the entire first clip:
    # the native text can linger or reappear after the desired fade. Subtitles are added later.
    graph = "null[clean];" if clean_background else "delogo=x=45:y=85:w=982:h=465[clean];"
    for n, name in enumerate(("wash","line0","line1")):
        delay = min(.12,start*.12) if n==2 else 0
        graph += (f"movie=opening-{name}.png,format=rgba,loop=loop=-1:size=1:start=0,setpts=N/(30*TB),"
                  f"fade=t=in:st={delay:.3f}:d={min(.18,start*.25):.3f}:alpha=1,"
                  f"fade=t=out:st={start:.2f}:d={end-start:.2f}:alpha=1[layer{n}];")
    motion = "'14*(1-clip(t/.34,0,1))'" if STYLES[spec["style"]][1]=="slide up" else "0"
    return (graph + "[clean][layer0]overlay=shortest=1[a];[a][layer1]overlay=shortest=1[b];"
            f"[b][layer2]overlay=x=0:y={motion}:shortest=1," + OUTPUT_FORMAT)


def native_fade_filter(spec, seconds):
    # Keep legible native typography. Blend only its designated band toward a clean
    # background during the planned exit, before narration subtitles are drawn.
    start, end = timing(spec, seconds)
    return ("split[native][cleaninput];[cleaninput]delogo=x=45:y=85:w=982:h=465[clean];"
            f"[native][clean]blend=all_expr='A+(B-A)*clip((T-{start:.2f})/{end-start:.2f},0,1)'"
            f":enable='between(t,{start:.2f},{end+.12:.2f})'," + OUTPUT_FORMAT)


# Match the color levels and H.264 metadata used by the remaining NewsFlow shots.
OUTPUT_FORMAT = ("scale=out_range=tv,format=yuv420p,setsar=0,"
                 "setparams=range=unknown:color_primaries=unknown:color_trc=unknown:colorspace=unknown")
