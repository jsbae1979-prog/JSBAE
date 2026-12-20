"""Local post-composition checks for news clips. All edits are made below subtitle layers."""
import json
import math
import os
from pathlib import Path
import re
import subprocess
from difflib import SequenceMatcher
from tempfile import TemporaryDirectory

from PIL import Image, ImageChops, ImageFilter, ImageStat

from .headline_review import correction_filter
from .tts import local_process_env

SIZE = (360, 640)
ASSETS = Path(__file__).resolve().parent
PLURAL_CLOCKS = re.compile(r"(?:두|여러|세|각국|세계|복수의)\s*(?:개의?\s*)?시계|시계\s*(?:두|여러|세)\s*개|시간대별|(?:two|multiple|several|world|three|different)\s+(?:wall\s+)?clocks|different time zones", re.I)


def sample(binary, video, seconds, size=SIZE):
    result = subprocess.run([str(binary), "-nostdin", "-v", "error", "-ss", f"{seconds:.3f}",
                             "-protocol_whitelist", "file", "-i", str(video), "-frames:v", "1",
                             "-vf", f"scale={size[0]}:{size[1]}", "-pix_fmt", "rgb24",
                             "-f", "rawvideo", "pipe:1"], capture_output=True, check=True, timeout=15,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), env=local_process_env())
    return Image.frombytes("RGB", size, result.stdout)


def intersection(a, b):
    return max(0, min(a[2], b[2])-max(a[0], b[0])) * max(0, min(a[3], b[3])-max(a[1], b[1]))


def area(box):
    return (box[2]-box[0])*(box[3]-box[1])


def clock_boxes(hits):
    """YOLOX COCO output normalized to the unpadded portrait image, with NMS."""
    boxes = []
    for k, score, dx, dy, log_w, log_h in sorted(hits, key=lambda hit: -hit[1]):
        if score < .48:
            break
        stride, n = (8, k) if k < 6400 else (16, k-6400) if k < 8000 else (32, k-8000)
        cols = 640 // stride
        x, y = (n % cols + dx)*stride, (n // cols + dy)*stride
        w, h = math.exp(log_w)*stride/2, math.exp(log_h)*stride/2
        box = (max(0,(x-w)/360), max(0,(y-h)/640), min(1,(x+w)/360), min(1,(y+h)/640))
        if box[2] <= box[0] or box[3] <= box[1] or area(box) < .002:
            continue
        if all((v := intersection(box, old)) < .45*(area(box)+area(old)-v) for old in boxes):
            boxes.append(box)
    return boxes


def detect(frames, parent):
    with TemporaryDirectory(dir=parent) as directory:
        root = Path(directory)
        for key, frame in frames.items():
            pad = Image.new("RGB", (640,640), (114,114,114))
            pad.paste(frame)
            (root/(key+".chw")).write_bytes(b"".join(ch.tobytes() for ch in pad.split()))
        env = local_process_env()
        env.update(NEWSFLOW_CLOCK_MODEL=str(ASSETS/"news-objects.onnx"), NEWSFLOW_FRAME_DIR=str(root))
        script = (ASSETS/"detect_clocks.ps1").read_text(encoding="utf-8-sig")
        shell = Path(os.environ.get("SystemRoot","C:/Windows"))/"System32/WindowsPowerShell/v1.0/powershell.exe"
        out = subprocess.run([str(shell), "-NoProfile", "-NonInteractive", "-Command", script],
                             env=env, capture_output=True, check=True, timeout=25+4*len(frames),
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW",0))
        result = {r["frame"]:clock_boxes(r["hits"]) for r in json.loads(out.stdout)}
        if result.keys() != frames.keys():
            raise ValueError("missing frame detections")
        return result


def read_opening(frames, work):
    """Read only the title field, excluding subtitles. OCR can be unavailable offline."""
    with TemporaryDirectory(dir=work) as temp:
        for n, frame in enumerate(frames):
            frame.crop((0,0,360,315)).resize((720,630)).save(Path(temp)/f"opening-sample-{n:02d}.png")
        shell = Path(os.environ.get("SystemRoot","C:/Windows"))/"System32/WindowsPowerShell/v1.0/powershell.exe"
        try:
            script = (ASSETS/"read_headline.ps1").read_text(encoding="utf-8-sig")
            result = subprocess.run([str(shell),"-NoProfile","-NonInteractive","-Command",script],
                                    cwd=temp,env=local_process_env(),capture_output=True,check=True,timeout=15,
                                    creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
            readings = json.loads(result.stdout.decode("utf-8-sig"))
            return readings if len(readings) == len(frames) else []
        except (OSError, ValueError, subprocess.SubprocessError):
            return []


def title_matches(lines, recognized):
    def key(value):
        return "".join(c.lower() for c in value if c.isalnum())
    expected = [key(line) for line in lines]
    return [sum(bool(key(text)) and SequenceMatcher(None,line,key(text)).ratio() >= .77
                for text in recognized) for line in expected]


def choose_crop(detections, keep_clock):
    """Largest stable 9:16 crop, keeping central action and whole visible clock faces."""
    best = None
    for unit in (116,110,106,100,96,92,86,82,78):
        scale = unit / 120
        gap = 1-scale
        for fx in (0,.25,.5,.75,1):
            for fy in (0,.25,.5,.75,1):
                x,y = gap*fx,gap*fy
                rect = x,y,x+scale,y+scale
                kept = set()
                for boxes in detections:
                    ratios = [intersection(rect,b)/area(b) for b in boxes]
                    if any(.015 < r < .98 for r in ratios):
                        break
                    count = sum(r >= .98 for r in ratios)
                    if count > 1 or (boxes and keep_clock and not count):
                        break
                    if boxes:
                        kept.add(count)
                else:
                    if len(kept) != 1:
                        continue
                    score = scale + .26*max(kept) - .02*(abs(fx-.5)+abs(fy-.5))
                    if best is None or score > best[0]:
                        # Multiples of 9x16 and even pixels preserve 4:2:0 and portrait proportions.
                        best = score, (unit*9, unit*16, round(x*1080/2)*2, round(y*1920/2)*2)
    return best[1] if best else None


def text_rows(frame):
    """Horizontal groups of dark strokes against lighter backing; ignore continuous edges."""
    gray = frame.convert("L")
    ink = ImageChops.subtract(gray.filter(ImageFilter.GaussianBlur(2)),gray)
    rows = []
    for y in range(145,315):
        values = ink.crop((14,y,346,y+1)).tobytes()
        hits = [n for n,v in enumerate(values) if v >= 15]
        runs = sum(b-a > 1 for a,b in zip(hits,hits[1:]))+1
        if 5 <= runs <= 62 and len(hits) >= 19 and hits[-1]-hits[0] >= 55:
            rows.append(y)
    return set(rows)


def title_check(binary, video, offset, seconds, opening, work):
    fade = opening["fade_end"]
    last = min(seconds-.07, max(fade+.12,seconds-.42))
    late = sample(binary,video,offset+last)
    late_rows = text_rows(late)
    holds = [sample(binary,video,offset+t) for t in
             (max(.12,opening["fade_start"]*.43), max(.16,opening["fade_start"]*.79))]
    readings = read_opening([*holds,late],work)
    matches = [title_matches(opening["lines"], row) for row in readings]
    lingering = bool(matches and any(matches[-1]))
    duplicated = bool(matches and all(max(group)>1 for group in matches[:2]))
    delta = sorted((text_rows(holds[0]) & text_rows(holds[1])) - late_rows)
    # Do not treat every change of texture as a line of type. A printed line
    # has several closely spaced scanlines in both holds and disappears together.
    extra = any(sum(y <= r < y+22 for r in delta) >= 11 for y in delta)
    return duplicated or lingering or (extra and opening["result"] != "native_verified"), last, lingering


def clean_title_filter(binary, final, offset, last, lingering, work, scene, opening, font, *, height=1020):
    # Recover the field from the same shot after the native title has disappeared.
    # Feather only the lower edge of the reserved title area, above narration captions.
    plate = sample(binary,final,offset+last,(1080,1920)).crop((0,0,1080,height)).convert("RGBA")
    if lingering:
        # Lettering that never leaves cannot supply a clean plate. Build a local
        # gradient from the edge colors outside the text-safe area instead.
        strip = Image.new("RGB",(2,math.ceil(height/30)))
        for y in range(strip.height):
            for col,left in enumerate((0,1062)):
                tile = plate.crop((left,y*30,left+18,min(height,(y+1)*30)))
                strip.putpixel((col,y),tuple(ImageStat.Stat(tile).median[:3]))
        plate = strip.resize(plate.size,Image.Resampling.BILINEAR).convert("RGBA")
    mask = Image.new("L",(1,plate.height))
    mask.putdata([round(255*min(1,(plate.height-y)/165)) for y in range(plate.height)])
    plate.putalpha(mask.resize(plate.size))
    plate.save(work/"news-clean-title.png")
    graph = correction_filter(scene,opening,font,work)
    old = "delogo=x=45:y=85:w=982:h=465[clean];"
    if not graph.startswith(old):
        raise ValueError("unknown title filter")
    return ("null[original];movie=news-clean-title.png,format=rgba[plate];"
            "[original][plate]overlay=eof_action=repeat[clean];"+graph[len(old):])


def inspect_scenes(binary, video, positions, work, opening):
    frames, title = {}, None
    for i, scene, start in positions:
        for j, fraction in enumerate((.16,.50,.84)):
            frames[f"s{i}-{j}"] = sample(binary, video, start+scene.seconds*fraction)
        if i == 0 and opening:
            title = title_check(binary,video,start,scene.seconds,opening,work)
    # Text inspection remains useful if the local detector is unavailable.
    try:
        boxes = detect(frames, work)
    except (OSError, ValueError, subprocess.SubprocessError):
        boxes = None
    return boxes, title


def media_signature(binary, probe, path):
    kwargs = dict(capture_output=True,timeout=30,check=True,
                  creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0),env=local_process_env())
    audio = subprocess.run([str(binary),"-nostdin","-v","error","-i",str(path),"-map","0:a",
                            "-c","copy","-f","hash","pipe:1"],**kwargs).stdout
    frames = subprocess.run([str(probe),"-v","error","-select_streams","v:0","-show_entries",
                             "stream=nb_frames,avg_frame_rate,time_base,start_pts,duration_ts",
                             "-of","json",str(path)],**kwargs)
    return audio,json.loads(frames.stdout)["streams"][0]


def verify_and_repair(adapter, binary, probe, final, work, scenes, commands, opening, font, cancel, join, *, caption_design=None):
    from .engine import RenderError
    rows, changed, new_designs = [], {}, {}
    start = 0.
    positions = []
    for i, scene in enumerate(scenes):
        if i in commands:
            positions.append((i,scene,start))
        start += scene.seconds
    report = {"scenes": rows, "unresolved": [], "repaired": []}
    recoverable = (OSError, ValueError, subprocess.SubprocessError, RenderError)
    try:
        boxes, title = inspect_scenes(binary,final,positions,work,opening)
        for i,scene,offset in positions:
            if cancel.is_set():
                raise RenderError("영상 제작이 중단되었습니다.")
            visual = " ".join((scene.narration, scene.caption, scene.visual_brief))
            group = [boxes[f"s{i}-{j}"] for j in range(3)] if boxes is not None else []
            counts = [len(frame) for frame in group]
            row = {"scene": i+1,"clock_counts": counts, "repairs": []}
            rows.append(row)
            unresolved = report["unresolved"]
            if boxes is None:
                unresolved.append(f"{i+1}번 시계 검사 미완료")
            duplicate = sum(n>=2 for n in counts)
            intended = bool(PLURAL_CLOCKS.search(visual))
            crop = None
            if duplicate and not intended:
                crop = choose_crop(group, bool(re.search(r"시계|\bclock\b",scene.narration,re.I))) if duplicate >= 2 else None
                if not crop:
                    unresolved.append(f"{i+1}번 시계 배치 확인 필요")
            title_fix = i == 0 and title and title[0]
            regions = []
            if i == 0 and opening:
                from .news_opening_regions import inspect as inspect_regions
                try:
                    regions, ambiguous = inspect_regions(binary, final, scene.seconds, opening, scene.narration, work)
                    if ambiguous:
                        unresolved.append("1번 장면 배경 글자 확인 필요")
                except (OSError, ValueError, subprocess.SubprocessError):
                    unresolved.append("1번 장면 배경 글자 검사 미완료")
            from . import news_face_captions as fc
            design = (caption_design or {}).get(str(i))
            target_y = None
            if design:
                events = fc.observations(design["ass"],scene.seconds)
                if events:
                    try:
                        detections = fc.faces(binary,final,offset,scene,events,work)
                        target_y = fc.safe_y(design["position_y"],events,detections,i == 0)
                        row["face_samples"] = len(events)
                        if target_y is None:
                            unresolved.append(f"{i+1}번 자막 배치 확인 필요")
                    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
                        unresolved.append(f"{i+1}번 얼굴 검사 미완료")
            move = design and target_y is not None and target_y != design["position_y"]
            if not crop and not title_fix and not regions and not move:
                continue
            cmd, old_title = commands[i]
            cmd = cmd.copy()
            at = cmd.index("-filter_complex")+1
            graph = cmd[at]
            if move:
                corrected = fc.relocate(design["ass"],design["position_y"],target_y)
                src = f"ass=scene-{i:03d}.ass"
                if src not in graph or corrected == design["ass"]:
                    raise ValueError("caption layer missing")
                path = work/f"reviewed-{i:03d}.ass"
                path.write_text(corrected,encoding="utf-8-sig")
                graph = graph.replace(src,"ass="+path.name,1)
            if regions:
                filters = ",".join(f"delogo=x={x}:y={y}:w={w}:h={h}" for x,y,w,h in regions)
                if "[bg];" not in graph:
                    raise ValueError("background layer unavailable")
                graph = graph.replace("[bg];", "," + filters + "[bg];", 1)
            if crop:
                w,h,x,y = crop
                graph = graph.replace("[bg];",f",crop={w}:{h}:{x}:{y},scale=1080:1920,setsar=0[bg];",1)
            if title_fix:
                new_title = clean_title_filter(binary,final,offset,title[1],title[2],work,scene,opening,font)
                if old_title not in graph:
                    raise ValueError("opening graph changed")
                graph = graph.replace(old_title,new_title,1)
            cmd[at] = graph
            candidate = work/f"reviewed-{i:03d}.mp4"
            cmd[-1] = str(candidate)
            adapter.execute(cmd, work, cancel)
            edited_opening = {**opening,"result":"locally_typeset"} if title_fix else opening
            after, checked = inspect_scenes(binary,candidate,[(i,scene,0)],work,edited_opening if i==0 else None)
            if regions:
                remaining, ambiguous = inspect_regions(binary, candidate, scene.seconds, opening, scene.narration, work)
                if (remaining or ambiguous) and old_title and max(y+h for _,y,_,h in (remaining or regions)) < 960:
                    # Rebuild the reserved title field from the margins when blurring
                    # still leaves readable duplicate lettering in the composed frame.
                    alt = clean_title_filter(binary,final,offset,title[1],True,work,scene,opening,font)
                    cmd[at] = cmd[at].replace(new_title if title_fix else old_title,alt,1)
                    candidate = work/f"reviewed-title-{i:03d}.mp4"
                    cmd[-1] = str(candidate)
                    adapter.execute(cmd,work,cancel)
                    title_fix = True
                    edited_opening = {**opening,"result":"locally_typeset"}
                    after,checked = inspect_scenes(binary,candidate,[(i,scene,0)],work,edited_opening)
                    remaining,ambiguous = inspect_regions(binary,candidate,scene.seconds,opening,scene.narration,work)
                if remaining or ambiguous:
                    unresolved.append("1번 장면 배경 글자 교정 확인 필요")
                    continue
            if (crop and (after is None or any(len(v)>1 for v in after.values()))) or (title_fix and checked[0]):
                unresolved.append(f"{i+1}번 자동 교정 결과 확인 필요")
                continue
            if crop:
                row["repairs"].append("duplicate_clock")
                row["corrected_clock_counts"] = [len(after[f"s{i}-{j}"]) for j in range(3)]
            if title_fix:
                row["repairs"].append("duplicate_title")
            if regions:
                row["repairs"].append("background_title_text")
                row["background_text_regions"] = regions
            if move:
                rechecked = fc.faces(binary,candidate,0,scene,events,work)
                if not fc.clear(target_y,events,rechecked):
                    unresolved.append(f"{i+1}번 교정 자막 위치 확인 필요")
                    continue
                new_designs[str(i)] = {**design,"ass":corrected,"position_y":target_y}
                row["repairs"].append("caption_face_overlap")
                row["caption_y"] = [design["position_y"],target_y]
            if regions and "1번 장면 배경 글자 확인 필요" in unresolved:
                unresolved.remove("1번 장면 배경 글자 확인 필요")
            changed[i] = candidate
        if changed:
            manifest = work/"reviewed-concat.txt"
            manifest.write_text("".join(f"file '{changed[i].name if i in changed else f'scene-{i:03d}.mp4'}'\n"
                                        for i in range(len(scenes))),encoding="utf-8")
            candidate = work/"reviewed-result.mp4"
            join(manifest, candidate)
            adapter.inspect(probe,candidate,start)
            if media_signature(binary,probe,final) != media_signature(binary,probe,candidate):
                raise ValueError("audio or video timeline changed")
            candidate.replace(final)
            if new_designs:
                caption_design.update(new_designs)
            report["repaired"] = [i+1 for i in changed]
    except recoverable:
        if cancel.is_set():
            raise RenderError("영상 제작이 중단되었습니다.")
        report["unresolved"].append("합성 후 화면 검사 미완료")
        for row in rows:
            row["repairs"] = []
    return report
