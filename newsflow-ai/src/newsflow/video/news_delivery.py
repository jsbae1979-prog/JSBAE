"""Give a news sentence a local pitch contour without moving its subtitle boundaries."""
from array import array
import math
import re
import wave


def phrase_plan(text, caption, focus="", link=""):
    words = list(re.finditer(r"[가-힣A-Za-z0-9]+", text))
    def exact(phrase):
        if not isinstance(phrase, str) or not phrase or text.count(phrase) != 1:
            return None
        start = text.index(phrase)
        if not any(w.start() == start for w in words):
            return None
        return (start, start + len(phrase))

    light = exact(link)
    accent = exact(focus)
    # Long clauses or a generic reporting verb sound unnatural when stressed.
    if accent and (len(focus.split()) > 3 or re.fullmatch(r"(?:발표|전망|예상|확인|설명)(?:합니다|했습니다|됩니다)", focus)):
        accent = None
    if not light:
        light = next((w.span() for i, w in enumerate(words[:-1])
                      if i + 1 < len(words) and re.search(r"(?:하고|했고|하며|지만|하면|면서|되고|돼서|으며)$", w[0])
                      and not re.search(r"[.!?]", text[w.end():words[i+1].start()])), None)
    if not accent:
        # A modifying verb and its object carry one thought, as in ‘실천할 계획’.
        for left, right in zip(words, words[1:]):
            if (not light or left.start() >= light[1]) and re.fullmatch(r"(계획|준비|방법|조건|예정|가능성|필요)[가-힣]{0,2}", right[0]):
                if re.search(r"(할|될|는|을|칠|볼|갈|릴|질)$", left[0]):
                    accent = left.start(), right.end()
                    break
    if not accent:
        candidates = [w for w in words if len(w[0]) >= 2 and (not light or w.start() >= light[1])
                      and w[0][:2] in caption and not re.search(r"(?:니다|어요|아요|해요|세요|죠|네요)$", w[0])]
        if candidates:
            accent = candidates[-1].span()
    if light and accent and light[0] < accent[1] and accent[0] < light[1]:
        light = None
    return [(role, span) for role, span in (("link", light), ("focus", accent)) if span]


def direct_voice(audio, spoken, alignment, caption, focus="", link="", *, closing=False):
    if not alignment or alignment[0] != spoken or len(alignment[1]) != len(spoken):
        return {"status": "no_alignment"}
    points = alignment[1]
    ranges = phrase_plan(spoken, caption, focus, link)
    if closing:
        ending = re.search(r"(겁니다|것입니다|습니다|입니다|됩니다|합니다)[.!…]?\s*$", spoken)
        if ending:
            # An embedded question carries the focus but the enclosing sentence resolves.
            embedded = re.search(r"(어디까지|얼마나|어떻게|언제까지|어디서).{0,32}?(?:느냐|는지|을지|될지)", spoken)
            if embedded:
                ranges = [(role,span) for role,span in ranges if role != "focus"]
                ranges.append(("focus",embedded.span(1)))
            ranges = [(role,span) for role,span in ranges if span[1] <= ending.start()]
            ranges.append(("settle",ending.span(1)))
    reserved = [span for _,span in ranges]
    if not spoken.rstrip().endswith("?"):
        for word in re.finditer(r"[가-힣]{2,}",spoken):
            if not any(a < word.end() and word.start() < b for a,b in reserved):
                ranges.append(("smooth",word.span()))
    if not ranges:
        return {"status":"neutral"}
    with wave.open(str(audio), "rb") as reader:
        params = reader.getparams()
        if params.sampwidth != 2 or params.nchannels != 1 or params.comptype != "NONE":
            return {"status": "unsupported_pcm"}
        samples = array("h", reader.readframes(params.nframes))
    result = samples[:]
    from .news_pitch import contour, change_for
    changes = []
    for role, (a, b) in ranges:
        start, end = points[a][0], points[b-1][1]
        first = round(start * params.framerate / 1000)
        stop = round(end * params.framerate / 1000)
        if not 0 <= first < stop <= len(samples) or end - start < 70:
            continue
        # A smooth time warp rises then settles on the stressed phrase. For a
        # connective, the tail falls gently. Both endpoints keep their exact sample.
        length = stop - first - 1
        depth = min(length * (.052 if role == "focus" else .031) / math.pi, params.framerate * .009)
        gain = 1.12 if role == "focus" else .93
        measured = contour(samples,params.framerate,first,stop)
        correction = change_for(role,measured)
        clamp = measured is not None and abs(measured) >= 6.5
        if role == "smooth" and not correction:
            continue
        if role == "settle" or clamp:
            depth = length*(2**(correction/24)-1)/math.pi
        else:
            depth *= correction
        if not correction and role == "settle":
            changes.append({"role":role,"phrase":spoken[a:b],"action":"preserved","pitch_delta_st":measured})
            continue
        for offset in range(1, length):
            x = offset / length
            envelope = math.sin(math.pi * x) ** 2
            # Ease into the terminal fall; anchor both ends to preserve sync.
            shape = math.sin(math.pi*x) if role == "settle" or clamp else envelope
            pos = first + offset + depth * shape
            i = int(pos)
            sample = samples[i] + (samples[i+1] - samples[i]) * (pos-i)
            volume = 1. if clamp else 1 + ((-.11 if role == "settle" else gain-1)*envelope)
            # Preserve headroom on recordings already mastered close to full scale.
            if volume > 1:
                volume = 1 + (volume-1)*(1-abs(sample)/32768)
            result[first+offset] = round(sample*volume)
        after = contour(result,params.framerate,first,stop)
        if (clamp or role == "settle") and measured is not None:
            target_st = -2.2 if role == "settle" else math.copysign(4.5,measured)
            if after is None or abs(after-target_st) >= abs(measured-target_st):
                result[first:stop] = samples[first:stop]
                changes.append({"role":role,"phrase":spoken[a:b],"action":"preserved","pitch_delta_st":measured})
                continue
        changes.append({"role":role, "phrase":spoken[a:b], "after_st":after, "start_ms":start, "end_ms":end,"pitch_delta_st":measured,"action":"adjusted"})
    if changes:
        target = audio.with_suffix(".delivery.wav")
        with wave.open(str(target),"wb") as writer:
            writer.setparams(params)
            writer.writeframes(result.tobytes())
        target.replace(audio)
    return {"status": "applied" if changes else "neutral", "phrases": changes}

