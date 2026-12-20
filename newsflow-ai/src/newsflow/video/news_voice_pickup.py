"""Replace one aligned spoken word, including its Korean particle, on the original timeline."""
import re
import wave
from array import array


def pickup_request(alignment, reading, name):
    if not alignment:
        return
    text, times = alignment
    if len(text) != len(times) or text.count(reading) != 1:
        return
    start = text.index(reading)
    if start and text[start - 1].isalnum():
        return
    end = start + len(reading)
    while end < len(text) and text[end].isalnum():
        end += 1
    word = reading.replace(" ", "") if name.isascii() else name
    if re.fullmatch(r"[0-9]+\.[0-9]+\s*(?:%\s*(?:[pP]|포인트)?|퍼센트(?:\s*포인트)?)",name):
        word = reading
    word += text[start+len(reading):end]
    if len(word) > 22:
        return
    # Read the surrounding clause in the original delivery, then extract just the word.
    before = re.split(r"[,;.!?…]",text[:start])[-1].split()[-3:]
    after = re.split(r"[,;.!?…]",text[end:],maxsplit=1)[0].split()[:6]
    prefix = word + ". " + (" ".join(before) + " " if before else "")
    prompt = prefix + " ".join([word,*after]) + "."
    return prompt, len(prefix), len(word), times[start][0], times[end-1][1]


def splice_word(binary, execute, folder, original, pickup, request, alignment, output):
    text, offset, count, start, end = request
    if not alignment or alignment[0] != text or len(alignment[1]) != len(text):
        return False
    times = alignment[1]
    a, b = times[offset][0], times[offset+count-1][1]
    if not (0 <= start < end and 0 <= a < b and .75 <= (b-a)/(end-start) <= 1.35):
        return False
    with wave.open(str(original), "rb") as src:
        if src.getsampwidth() != 2 or src.getnchannels() != 1:
            return False
        rate = src.getframerate()
        left, right = round(rate*start/1000), round(rate*end/1000)
        if not 0 <= left < right <= src.getnframes():
            return False
        samples = array("h", src.readframes(src.getnframes()))
    fitted = folder / "fitted.wav"
    execute([binary, "-v", "error", "-y", "-i", pickup, "-af",
             f"atrim=start={a/1000}:end={b/1000},asetpts=PTS-STARTPTS,atempo={(b-a)/(end-start):.6f},apad",
             "-t", str((right-left)/rate), "-ar", str(rate), "-ac", "1", "-c:a", "pcm_s16le", fitted], folder)
    with wave.open(str(fitted), "rb") as src:
        insert = array("h", src.readframes(right-left))
    if len(insert) != right-left:
        return False
    # Crossfade only inside the replaced interval. All surrounding samples stay exact.
    fade = min(round(rate*.006),len(insert)//2)
    for i in range(fade):
        weight = (i+1)/(fade+1)
        insert[i] = round(weight*insert[i] + (1-weight)*samples[left+i])
        insert[-1-i] = round(weight*insert[-1-i] + (1-weight)*samples[right-1-i])
    samples[left:right] = insert
    with wave.open(str(output), "wb") as dst:
        dst.setparams((1,2,rate,0,"NONE","not compressed"))
        dst.writeframes(samples.tobytes())
    return True


def caption_word_times(cues, alignment, names):
    if not alignment:
        return cues
    text, times = alignment
    if len(times) != len(text):
        return cues
    # Align display tokens to their actual spoken spellings, retaining original typography.
    pattern = re.compile("|".join(re.escape(k) for k in sorted(names, key=len, reverse=True)))
    cursor = 0
    result = []
    for cue in cues:
        starts = []
        for word in cue["text"].split():
            spoken = pattern.sub(lambda match: names[match[0]], word) if names else word
            while cursor < len(text) and text[cursor].isspace():
                cursor += 1
            if not text.startswith(spoken, cursor):
                return cues
            starts.append(times[cursor][0])
            cursor += len(spoken)
        result.append({**cue, "word_starts_ms":starts})
    return result if not text[cursor:].strip() else cues
