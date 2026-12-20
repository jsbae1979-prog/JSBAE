"""Direction for new Image Studio animations. Existing approved prompts are immutable."""
import re

from .kling import VIDEO_PROMPT_LIMIT
from .schema import CharacterError


def _counting_to_sleep(topic):
    return bool(re.search(r'잠들|잠이|잠을|잠에|수면|sleep', topic, re.I)
                and re.search(r'양\s*(?:[0-9한두세네]|을?\s*세|마리)|\bsheep\b', topic, re.I)
                and not re.search(r'잠들지 않|잠이 들지 않|잠에서 깨|눈을 뜬 채|stay awake', topic, re.I))


def order_marks(topic, seconds):
    """Planned review times, not detections or evidence of a successful take."""
    sleep = _counting_to_sleep(topic)
    return [
        {'at': round(seconds * fraction, 1), 'label': labels[int(sleep)]}
        for fraction, labels in (
            (.16, ('시작 동작', '눈을 뜨고 양 세기')),
            (.66, ('앞 동작 완료', '마지막 양 사라짐')),
            (.72, ('다음 동작 시작', '눈 감기 시작')),
            (.92, ('마무리', '잠든 모습')),
        )
    ]


def expression_marks(topic, seconds):
    """Planned seek points, not observations of the generated footage."""
    marks = order_marks(topic, seconds)
    if not _counting_to_sleep(topic):
        marks[0]['label'] = '처음 감정과 동작'
        marks[2]['label'] = '표정 변화'
        if not _requested_words(topic):
            marks.insert(3, {'at': round(min(marks[2]['at'] + .8, seconds * .87), 2),
                             'label': '짧은 반응 후 이완'})
        marks[-1]['label'] = '마지막 표정'
    return [*marks, {'at': round(seconds - .04, 2), 'label': '끝 화면 확인'}]


def _expression(topic, caption, index, count, seconds):
    """Only use the caption as a local mood signal. Never quote it in the prompt."""
    if _counting_to_sleep(topic):
        return ''
    cue = '인물이 있을 때만, 명시한 표정·시선·시간과 첫 이미지 우선. '
    if not index:
        stress = re.search(r'월요병|피곤|피로|지친|지쳐|무기력|긴장|걱정|불안|번아웃|exhaust|tired', topic + ' ' + (caption or ''), re.I)
        if stress and not re.search(r'처음부터.*(?:웃|미소|행복|활기)|(?:피곤|지치|긴장)하지 않', topic):
            cue += '처음엔 눈꺼풀과 처진 어깨로 피로·긴장을 살짝 보여주세요. '
        else:
            cue += '시작 감정은 작게, 사건을 계기로 시선과 표정을 바꿉니다. '
    if not _requested_words(topic):
        cue += '일시적 감탄은 입을 벌린 채 멈추지 말고 0.8초 안에 입을 편하게 다뭅니다. '
    if index == count - 1:
        sun = re.search(r'햇살|햇볕|햇빛|볕을|sunshine|sunlight', topic, re.I)
        calm = re.search(r'즐기|즐긴|즐겨|미소|기분이?\s*좋|여유|편안|만끽|따스|따뜻|기쁨|행복|relax|enjoy', topic, re.I)
        hold = min(1.5, round(seconds * .12, 1))
        if (sun and calm and not _requested_words(topic)
                and not re.search(r'눈.{0,8}(?:뜨|뜬|감지|열)|운전|주행|슬프|우는|울며|무표정|미소 없이|eyes open', topic, re.I)):
            cue += f'멈춰 햇살을 즐길 때만 끝 {hold:g}초간 눈을 살며시 감고 입을 다문 미소와 호흡을 유지합니다. 다시 놀라지 않습니다.'
        else:
            cue += f'끝 {hold:g}초는 결과에 맞는 표정과 호흡으로 여운을 남기고 반응을 반복하지 마세요.'
    return cue.strip()


def _reaction_direction(topic, speaking):
    """Direct a sound at the visible reaction, never add a speaker to a still life."""
    if re.search(r'음악만|무음|환경음만|효과음만|(?:감탄사|리액션|목소리|음성|사람\s*소리|웃음소리)\s*(?:도|는|은|을|를)?\s*(?:없|빼|금지|제외|끄|꺼|off|불필요)|music only|no (?:voices?|vocals?)\b', topic, re.I):
        return "No human voices or vocal reactions."
    if re.search(r'놀라|놀란|놀랐|깜짝|화들짝|경악|surpris|startl', topic, re.I):
        example = '놀라는 순간 숨을 들이켜며 짧게 “헉!”'
    elif re.search(r'한숨|안도|긴장이 풀|sigh', topic, re.I):
        example = '긴장이 풀릴 때 짧게 “후…”'
    elif re.search(r'웃|미소|기뻐|기쁜|신나|신난|laugh|smil', topic, re.I):
        example = '웃는 순간 짧고 자연스러운 웃음소리'
    else:
        example = '감정에 맞는 짧은 탄성이나 숨소리'
    cue = (f"화면 속 인물이 반응하면 표정과 입 모양에 맞춰 실제 목소리로 감탄사를 반드시 들려주세요. 예: {example}. "
           "Make the visible person's reaction clearly audible in sync, above music and effects. "
           "No offscreen reactions or TV chatter. ")
    if speaking:
        return cue + "요청한 대사만 자연스럽게 말합니다. Use only the requested Korean lines. No translations."
    return cue + "감탄사 외 대사와 내레이션 금지. No spoken words beyond brief Korean exclamations. Natural scene sounds."


def _requested_words(topic):
    """A reaction, a caption or the presence of a person is not a speech request."""
    if re.search(r'무대사|(?:대사|말|대화|[내나]레이션|발화)\s*(?:은|는|를|을)?\s*(?:없이|없|빼|금지|제외|하지|않|off|불필요)|no (?:speech|dialogue|narration)', topic, re.I):
        return False
    from .reaction_audio import is_interjection
    topic = re.sub(r'[“"‘「\x27]([^”"’」\x27]+)[”"’」\x27]\s*(?:라?고\s*)?(?:외치|외친|말하|말한|속삭)\w*',
                   lambda m: '' if is_interjection(m[1]) else m[0], topic)
    topic = re.sub(r'(?:감탄사|탄성|한숨|리액션|웃음)\s*(?:을|를)?\s*(?:외치|외친|말하|말한)\w*','',topic)
    return bool(re.search(
        r'[내나]레이션|[내나]레이터|독백|대사(?!관|건)|대화(?:를|하|한|\s|$)|말(?:해|한다|하는|하며|하고|을 건)|'
        r'속삭|외친|외치|설명(?:해|한|하)|(?:목소리|육성)로\s*[“"‘「]|\b(?:narrat\w*|speak\w*|dialogue|voice.?over|says?)\b',
        topic, re.I))


def _reaction_only(topic, *, natural_timing=False):
    from .reaction_audio import wants_quiet
    if wants_quiet(topic):
        return 'No human voices or vocal reactions.'
    if natural_timing:
        if _requested_words(topic):
            return 'Use only the requested Korean lines. No improvised words or extra speakers.'
        return ('화면 속 인물의 표정에 맞는 자연스러운 감탄사·웃음·한숨만 허용합니다. '
                'Keep the reaction clearly audible in sync. No spoken words, dialogue, narration or background chatter. '
                'Keep natural scene sounds.')
    if _requested_words(topic):
        return _reaction_direction(topic, True) + ' No improvised words or extra speakers.'
    if re.search(r'놀라|놀란|깜짝|화들짝|surpris|startl',topic,re.I):
        reaction = '“헉!”'
    elif re.search(r'한숨|안도|긴장이 풀|sigh',topic,re.I):
        reaction = '“후…”'
    elif re.search(r'웃|미소|laugh|smil',topic,re.I):
        reaction = '짧은 웃음소리'
    elif re.search(r'감탄|신기|경이|올려다|기뻐|신나|amaze|wonder',topic,re.I):
        reaction = '“와!”'
    else:
        reaction = '짧은 탄성, 웃음, 한숨 중 표정에 맞는 소리 하나'
    return (f'화면 속 인물이 실제로 반응하는 순간에만 감탄사 한 번({reaction}, 1초 이내). '
            '즉시 입을 자연스럽게 닫고 끝까지 말없이 표정과 몸짓으로 이어가세요. '
            '호칭, 이름 부르기, 반복, 대화, 내레이션 금지. '
            'Make the visible person’s reaction clearly audible in sync. No spoken words, '
            'offscreen voices or trailing speech. Keep natural scene sounds.')


def _scene_sound(topic, index, *, korean_cast=False, audible_reactions=False, flowing=False, natural_timing=False):
    # Mention pronunciation only when speech was requested. Some models read a
    # visible caption aloud on seeing a general "narration language" instruction.
    excluded = re.search(r'(?:말|멘트|음성|내레이션|나레이션|대사|목소리|대화)\s*(?:는|은|를|을)?\s*(?:없|빼|금지|제외|하지|off|불필요)|무대사|no (?:voice|speech|dialogue|narration)', topic, re.I)
    speech_topic = topic
    if audible_reactions:
        speech_topic = re.sub(r'(?:감탄사|리액션|탄성|반응)\s*(?:을|를|의)?\s*(?:목소리|음성|육성|외친다|외치다)|(?:목소리|음성|육성)로\s*(?:감탄|리액션|반응)', '', topic)
    speaking = not excluded and re.search(
        r'[내나]레이션|[내나]레이터|대사|목소리|육성|독백|말(?:해|한다|하는|하듯|하며|하고|을 건)|속삭|외친|외치|대화|설명(?:해|한|하)|narrat|speak|dialogue|voice.?over|says?\b', speech_topic, re.I)
    cue = ("Only the requested speech. Default to natural Korean (ko-KR) unless specified. Never read image text aloud."
           if speaking else "No human voices, dialogue, narration, laughter or reading text aloud. People stay silent. Natural scene sounds.")
    if korean_cast:
        quiet = re.search(r'음악만|무음|사람\s*(?:소리|음성)\s*없|감탄사\s*(?:도|는|를)?\s*(?:없|빼|금지|제외)|music only|no (?:voices?|vocals?)\b', topic, re.I)
        if flowing:
            cue = _reaction_only(topic, natural_timing=natural_timing)
        elif audible_reactions:
            cue = _reaction_direction(topic, speaking)
        elif speaking and not quiet:
            cue = ("요청한 대사와 내레이션만 자연스러운 한국어 발음과 억양으로 말합니다. "
                   "Use only the requested Korean lines. No added lines or translations.")
        elif quiet:
            cue = "No human voices or vocal reactions."
        else:
            cue = ("대사와 내레이션 없이, 장면에 어울리는 짧은 비언어적 감탄사만 허용합니다. "
                   "No spoken words, dialogue, narration or background chatter. Natural scene sounds.")
        cue += " Never read on-screen text aloud."
    if (index == 0 and re.search(r'강아지|말티즈|멍멍|반려견|애견|댕댕|푸들|진돗개|시바견|리트리버|\b(?:dog|puppy|maltese)\b', topic, re.I)
            and not re.search(r'조용|고요|잠들|잠든|자고 있|자는 |수면|짖지|짖는 소리.{0,5}(?:없|빼|금지|제외)|음악만|효과음 없이|무음|silent|asleep|sleeping|no bark', topic, re.I)):
        if natural_timing:
            cue += " Natural dog bark in sync with the dog, no human imitation."
        else:
            cue += (" Let the dog lift its head and give a short, clearly audible real bark in sync with its mouth. "
                    "Match its size. Keep music beneath the bark; no human imitation.")
    return cue


def ordered_direction(topic, music, index, count, seconds, *, sound=True, scene_audio=False, korean_cast=False,
                      audible_reactions=False, flowing=False, expressive=False, caption=None, natural_timing=False,
                      music_request=''):
    """V4–9. Keep earlier approved directions reproducible when resuming jobs."""
    if natural_timing and re.search(r'무음|silent video', topic, re.I):
        sound = False
    music_note = "Original instrumental background music to match the scene. No singing." if music and sound else ""
    if music and sound and music_request:
        music_note = ("Original instrumental background music. No singing. Follow this music brief over any "
                      "music cues in the story. Keep reactions and action sounds clear.\n" + music_request)
    if natural_timing and sound and not music:
        music_note = "No background score."
    voice = (
        "Default narration language: Korean (ko-KR). Use natural Korean pronunciation and conversational "
        "intonation unless the user explicitly requests another language. No unsolicited speech or reading of titles."
        if sound else "Silent video. No audio."
    )
    if (scene_audio or korean_cast) and sound:
        voice = _scene_sound(topic, index, korean_cast=korean_cast, audible_reactions=audible_reactions,
                             flowing=flowing, natural_timing=natural_timing)
    if korean_cast:
        cast = ("등장하는 인물은 모두 한국 사람입니다. 원본 인물의 외모를 유지하고 요청하지 않은 인물을 추가하지 마세요. "
                "All people shown are Korean.")
        compact_cast = "한국 사람만. 외모와 인원 유지."
        if sound and flowing:
            cast += " Korean (ko-KR) only. No other languages."
            compact_cast += " Korean (ko-KR) only."
        elif sound:
            cast += " 한국어만 허용합니다. Korean (ko-KR) only, including any background voices. No other languages."
        compact_voice = compact_cast + " " + voice
        voice = cast + " " + voice
    title = ("Keep existing main title sharp, fixed and fully visible through the last frame. "
             "No new text, no zoom, cuts or loops. Keep framing and margins.")
    if not natural_timing:
        start, done, react, end = (m['at'] for m in order_marks(topic, seconds))
    if count > 1 and index < count - 1:
        timing = (f"Part {index+1}/{count}. Advance only this part of the visible action. "
                  "Leave it in progress. Do not show the outcome or final reaction yet.")
    elif natural_timing:
        timing = ('양이 모두 사라진 다음에만 눈을 감습니다. 사라진 양은 다시 나타나지 않습니다.'
                  if _counting_to_sleep(topic) else
                  '원본 구도와 요청한 인과관계, 명시된 시간을 존중하고 표정과 동작의 속도는 장면에 맞게 정하세요.')
    elif _counting_to_sleep(topic):
        timing = (
            f"0-{start:g}s: awake, eyes open looking at the sheep. "
            f"{start:g}-{done:g}s: eyes stay OPEN. Pull the blanket up, turn on the pillow while watching. "
            "The sheep bubbles with their own counts bob and disappear individually in numerical order. "
            f"All gone by {done:g}s. {done:g}-{react:g}s: show empty space AND both eyes OPEN together. "
            f"{react:g}-{end:g}s: only now close the eyes slowly. Sleep peacefully until {seconds}s. "
            "Never close eyes with a sheep still visible. No returning sheep."
        )
    else:
        timing = (
            f"0-{start:g}s: establish the initial state. {start:g}-{done:g}s: perform the visible action "
            "in the requested causal order, showing each prerequisite finishing. "
            f"{done:g}-{react:g}s: hold visible proof of completion before the dependent action begins. "
            f"{react:g}-{end:g}s: only now show the consequence or reaction. Let it settle until {seconds}s. "
            "For a single action show its natural follow-through, not a new event. Respect explicit timing or simultaneity."
        )
    if flowing and not _counting_to_sleep(topic):
        flow = ("One continuous visible action from the opening pose. Begin moving immediately. "
                "시선에서 고개와 어깨, 손과 무게중심까지 동작이 부드럽게 이어지게 하세요. "
                "쥔 소품은 손과 함께 움직이고 접촉과 방향을 유지합니다. "
                "중간에 첫 자세로 돌아가거나 눈만 깜박이며 멈추지 마세요. "
                "인물이 없으면 원래 피사체나 주변의 자연스러운 움직임만 이어갑니다. ")
        if natural_timing:
            # The supplied image can contain several moments. Do not prescribe
            # a single action, panel order or concurrent motion.
            timing = ('Natural visible action. 원본 피사체의 움직임을 자연스럽게 이어가세요. '
                      '인물이 있다면 무게중심과 소품 접촉을 유지하고 끝낸 행동은 반복하지 마세요. ' + timing)
        elif index < count - 1:
            timing = flow + timing
        else:
            timing = (flow + f"0-{start:g}s: initiate. {start:g}-{done:g}s: progress visibly in causal order. "
                      f"{done:g}-{react:g}s: complete the prerequisite without freezing. "
                      f"{react:g}-{end:g}s: follow through into the response. Ease out with natural breathing "
                      f"until {seconds}s. Respect explicit timing, stillness and simultaneous actions.")
    if index:
        timing = "Continue from the supplied last frame without replaying completed actions. " + timing
    if expressive and count == 1 and len(re.findall(r'\d+\s*[-~]\s*\d+\s*초', topic)) >= 2:
        timing = ('Follow the specified time ranges in order. Keep the original framing and layout. '
                  '지정한 구도와 주인공을 유지하고 재시작, 반복 금지. '
                  '손과 소품의 접촉, 이동 방향을 유지하고 각 행동의 결과를 보여주세요.')
    if expressive and re.search(r'(?:네|[234세두])\s*칸|[2-4]\s*분할|패널별|split.screen', topic, re.I):
        timing = ('Preserve all original panels and dividers, fixed in place. No zoom or cuts. '
                  '각 칸 안에서만 동시에 살아 움직이되 요청 순서대로 주동작을 한 번씩 강조합니다. '
                  '같은 인물과 의상, 표정, 양손과 소품의 접촉을 유지하고 칸 사이로 넘어가지 마세요. '
                  '미세한 숨결, 바람, 옷자락은 이어지고, 끝낸 행동은 반복하지 않습니다.')
    cue = _expression(topic, caption, index, count, seconds) if expressive else ''
    if cue:
        timing += ' ' + cue
    # Do not lose the action order, title, audio language or user words when a prompt is long.
    prompt = "\n".join(filter(None, (topic, timing, title, voice, music_note)))
    if len(prompt) > VIDEO_PROMPT_LIMIT:
        brief = ("Keep title through last frame. No zoom. " +
                 ("Korean narration (ko-KR) unless requested otherwise. No unrequested speech." if sound else "Silent."))
        if scene_audio or korean_cast:
            brief = "Keep all lettering fixed through last frame. No zoom. " + voice
        prompt = "\n".join(filter(None, (topic, timing, brief, music_note)))
    if korean_cast and len(prompt) > VIDEO_PROMPT_LIMIT:
        # Compact only the directions, never the topic, quoted lines, or language rule.
        if index < count-1:
            beat = f"Part {index+1}/{count}: continue the action; hold the outcome for later."
        elif natural_timing:
            beat = ('모든 양이 사라진 후 눈을 감습니다.' if _counting_to_sleep(topic) else
                    '원본 구도와 요청 순서를 유지하며 자연스럽게 움직입니다.')
        elif _counting_to_sleep(topic):
            beat = f"Count sheep one by one, eyes open until all gone at {done:g}s. Close eyes at {react:g}s."
        else:
            beat = f"Follow action order. Finish prerequisites by {done:g}s; react at {react:g}s."
        if index:
            beat = "Continue from last frame. " + beat
        if flowing:
            beat += (" 소품 접촉 유지, 반복 금지." if natural_timing else
                     " Continuous visible action: gaze, hands and props move together. No freeze or reset.")
            brief = "Keep title through last frame. No zoom. " + compact_voice
            if cue and len('\n'.join((topic, beat + ' ' + cue, brief, music_note))) <= VIDEO_PROMPT_LIMIT:
                beat += ' ' + cue
        prompt = "\n".join(filter(None, (topic, beat, brief, music_note)))
    if len(prompt) > VIDEO_PROMPT_LIMIT:
        raise CharacterError('prompt_length')
    return prompt


def persistent_direction(topic, music, index, count):
    """V3. The compositor controls the reveal. Never ask the model to zoom or fade the title."""
    import re
    from .schema import CharacterError
    sound = "Create original instrumental background music matching the action. No vocals." if music else ""
    beat = ("Advance one visible action to a lasting, different result." if count == 1 else
            "Begin one visible action and leave it underway." if not index else
            "Continue the visible action from the supplied last frame without restarting." +
            (" Settle into the final pose." if index == count - 1 else ""))
    motion = ("Show clear physical movement, weight shifts and interaction with the surroundings appropriate to the subject. "
              "Make progress visible beyond blinking or breathing. Respect intentional stillness. No loops.")
    if count == 1 and re.search(r'잠들|잠이|잠을|잠에|수면|sleep', topic, re.I) and re.search(
            r'양\s*(?:[0-9한두세네]|을?\s*세|마리)|sheep', topic, re.I):
        motion = (
            "The awake person visibly reaches with a free hand, grips the blanket and pulls it up over one shoulder. "
            "They roll onto their side, shift their head deeper into the pillow and relax their hand. "
            "Over the middle of the shot each sheep thought bubble in numerical order gently bobs then disappears "
            "WITH its own small count label. One at a time, a distinct pause between each. No returning sheep. "
            "Only after the last bubble is gone do their eyes close into peaceful sleep with soft breathing. "
            "The main headline above the bubbles and its decorations remain completely unchanged."
        )
    title = ("Lock the existing main title and caption graphics in place at full opacity through the last frame. "
             "Keep exact letters, color and spacing. No new text, fading or morphing of the title. "
             "Maintain the original framing and margins. Locked camera, no zoom, no cuts.")
    for instructions in ((title, beat, motion), (title, beat),
                         ("Keep main title unchanged through the last frame. No zoom. Show visible action.",)):
        prompt = "\n".join(filter(None, (topic, sound, *instructions)))
        if len(prompt) <= VIDEO_PROMPT_LIMIT:
            return prompt
    raise CharacterError('prompt_length')


def expanded_at(binary, clip, seconds, vertical):
    """Detect when both supplier mattes have given way to full-frame footage."""
    import subprocess
    from newsflow.video.ai.clips import FORMAT_WHITELIST
    from newsflow.video.tts import local_process_env
    command = [str(binary), '-nostdin', '-v', 'error', '-protocol_whitelist', 'file',
               '-format_whitelist', FORMAT_WHITELIST, '-i', str(clip.resolve()),
               '-t', str(seconds), '-vf', 'fps=4,scale=18:32:flags=area',
               '-pix_fmt', 'rgb24', '-f', 'rawvideo', '-']
    try:
        buf = subprocess.run(command, capture_output=True, check=True, timeout=45,
                             env=local_process_env(), creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0)).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    size = 18*32*3
    offsets = range(0,54,3) if vertical else range(0,size,54)
    opposite = size-54 if vertical else 51
    # Work backwards to reject a brief flash or a return to the matte.
    valid = 0
    for start in range(len(buf)-size, -1, -size):
        if any(sum(max(abs(buf[start+i+side+c]-v) for c,v in enumerate((9,23,42))) > 28
                   for i in offsets) < len(offsets)*.7 for side in (0, opposite)):
            break
        valid += 1
    if valid >= 4:
        return (len(buf)//size-valid)/4


def reveal_filter(reference, width, height, first, *, source=None):
    """Replace only known I2V padding with soft edge extensions. Slide the matte off once."""
    from PIL import Image
    with Image.open(reference) as picture:
        ratio = picture.width / picture.height
    x = max(0, round((width - height * ratio) / 4) * 2)
    y = max(0, round((height - width / ratio) / 4) * 2)
    if not (x or y) or max(x / width, y / height) >= .47:
        return ""
    # FFmpeg overlays in yuv420p. Keep even edges, never cut into the image to fill the canvas.
    w, h = width - 2*x, height - 2*y
    graph = (
        f",split[full][inside];[full]fillborders=left={x}:right={x}:top={y}:bottom={y}:mode=smear,"
        f"gblur=sigma={max(8,width//32)}[edges];[inside]crop={w}:{h}:{x}:{y}[art];"
        f"[edges][art]overlay={x}:{y}:shortest=1"
    )
    # Open outwards from the picture edges. Keep the generated sky/ground once
    # available rather than permanently smearing the outer portions of the shot.
    if source:
        ready = expanded_at(*source, vertical=bool(y))
        if ready is not None:
            graph = (",split[native][padded];[padded]" + graph[1:] +
                     f"[soft];[native]format=yuva420p,fade=t=in:st={ready:g}:d=0.65:alpha=1[wide];"
                     "[soft][wide]overlay=shortest=1")
    if first:
        ease = "(1-cos(PI*clip(t-2,0,1)))/2"
        for side in (-1, 1):
            a, b = (x, height) if x else (width, y)
            label = 'leading' if side < 0 else 'trailing'
            pos = f"-{x or y}*{ease}" if side < 0 else f"{width-x if x else height-y}+{x or y}*{ease}"
            graph += (f"[{label}];color=c=0x09172a:s={a}x{b}:r=30:d=3[{label}bar];"
                      f"[{label}][{label}bar]overlay={'x' if x else 'y'}='{pos}':eof_action=pass")
    return graph


def image_direction(topic, music, index, count):
    sound = "Create original instrumental background music matching the image, subject, mood and pace of the scene. No vocals."
    base = topic + ("\n" + sound if music else "")
    if count == 1:
        beat = "Advance one visible action once from its cause to a different, lasting end state."
    elif index == 0:
        beat = "Begin one visible action and leave it underway for the next shot."
    elif index == count - 1:
        beat = "Continue the visible action from the supplied last frame to a different, lasting end state."
    else:
        beat = "Continue the visible action from the supplied last frame and leave a new consequence for the next shot."
    motion = (
        "If the subject should stay still, let one nearby detail change once and settle. "
        "Avoid repeated gestures, camera oscillation, or returning to the opening pose."
    )
    lettering = (
        "Treat a short caption already in the image as one graphic. Keep its exact letters and spacing. "
        "Choose one cue suited to the action: a gentle drift, a reveal, or one fade out and back. "
        "Leave time to read it. Keep signs and logos in place. No new text, blinking or retyping."
        if index == 0 else
        "Carry existing lettering forward as it appears in the supplied frame. No new text or repeated title animation."
    )
    for direction in (
        " ".join((beat, motion, lettering)),
        beat + " Move or fade an existing caption once as a whole; preserve spelling. No new text or loops.",
        "No loops. Existing caption may drift or fade once. Preserve letters.",
    ):
        if len(base) + 1 + len(direction) <= VIDEO_PROMPT_LIMIT:
            return base + "\n" + direction
    return base
