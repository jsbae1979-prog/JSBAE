"""Original procedural musical beds, generated locally from notes without samples."""
from array import array
import math
import re
import wave


def uses_native_music(settings):
    return settings.get("music_enabled", True) and settings.get("music_source") == "native"


def native_theme(genre):
    # Repeat a concrete cue even when the supplier receives each clip independently.
    mood = underscore_mood([], genre)
    return {
        "gentle": "C4 E4 G4 E4 on soft piano at 76 BPM",
        "dreamy": "A4 C5 E5 B4 on celesta at 72 BPM",
        "playful": "G4 B4 A4 D5 on pizzicato violin at 108 BPM",
        "suspense": "D3 Eb3 A3 E3 on muted cello at 68 BPM",
        "driving": "E3 G3 A3 E3 on electric bass at 112 BPM",
    }[mood]


def underscore_mood(scenes, genre=None, secondary_genre=None):
    directions = [s.get("music","").strip().lower() for s in scenes]
    silence = {"none","off","no music","no background music","없음","음악 없음","무음"}
    if directions and all(d.rstrip(".") in silence for d in directions):
        return None
    direction = " ".join(directions)
    if re.search(r"tense|suspense|긴장|불안|미스터리",direction):
        return "suspense"
    if re.search(r"playful|comic|bright|경쾌|코믹|발랄|장난",direction):
        return "playful"
    if re.search(r"gentle|calm|warm|잔잔|차분|따뜻",direction):
        return "gentle"
    moods = {"action":"driving","adventure":"driving","comedy":"playful",
             "mystery":"suspense","horror":"suspense","fantasy":"dreamy",
             "romance":"gentle","healing":"gentle","daily":"gentle","heartwarming":"gentle"}
    for selected in (genre,secondary_genre):
        if selected in moods:
            return moods[selected]
    return "gentle"


def score_segments(scenes, timeline, genre, secondary_genre):
    """Place mood changes at edited clip boundaries and sustain matching cues."""
    segments = []
    for scene, row in zip(scenes, timeline, strict=True):
        direction = scene.get("music", "").strip().lower()
        cue = re.match(r"^(off|gentle|playful|suspense|driving|dreamy)\b", direction)
        mood = cue[1] if cue else underscore_mood([scene], genre, secondary_genre)
        if mood == "off":
            mood = None
        end = row["start"] + row["seconds"]
        if segments and segments[-1]["mood"] == mood:
            segments[-1]["end"] = end
        else:
            segments.append({"start": row["start"], "end": end, "mood": mood})
    return segments


def make_segmented_underscore(path, segments):
    """Write an original score with short fades into and out of each cue."""
    phrases = {}
    rate = 24000
    with wave.open(str(path), "wb") as output:
        output.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        for segment in segments:
            frames = round(segment["end"] * rate) - round(segment["start"] * rate)
            mood = segment["mood"]
            if mood is None:
                output.writeframes(bytes(2 * frames))
                continue
            if mood not in phrases:
                phrase = path.with_name(f"phrase-{mood}.wav")
                make_underscore(phrase, mood)
                with wave.open(str(phrase), "rb") as source:
                    phrases[mood] = array("h", source.readframes(source.getnframes()))
            phrase = phrases[mood]
            samples = (phrase * math.ceil(frames / len(phrase)))[:frames]
            fade = min(round(.18 * rate), frames // 2)
            for i in range(fade):
                samples[i] = round(samples[i] * i / fade)
                samples[-1-i] = round(samples[-1-i] * i / fade)
            output.writeframes(samples.tobytes())


def make_underscore(path, mood):
    # Original four-bar, two-phrase variations. End each envelope at zero so
    # the bed can repeat under a continuous mix without a boundary click.
    bpm, chords = {
        "gentle": (76, ((62,66,69),(59,62,66),(55,59,62),(57,61,64))),
        "playful": (98, ((60,64,67),(65,69,72),(62,65,69),(67,71,74))),
        "suspense": (68, ((57,60,64),(53,57,60),(52,55,59),(55,59,62))),
        "driving": (112, ((62,65,69),(58,62,65),(60,64,67),(57,61,64))),
        "dreamy": (82, ((60,64,71),(57,60,67),(53,57,64),(55,59,66))),
    }[mood]
    rate = 24000
    beat = 60/bpm
    samples = array("f", [0]) * round(16*beat*rate)
    def note(at, beats, pitch, level):
        offset = round(at*beat*rate)
        length = min(round(beats*beat*rate),len(samples)-offset)
        step = math.tau*440*2**((pitch-69)/12)/rate
        for i in range(length):
            attack = min(1,i/(rate*.035))
            release = min(1,(length-1-i)/(rate*.13))
            envelope = attack*release*math.exp(-2.4*i/length)
            samples[offset+i] += level*envelope*(math.sin(i*step)+.13*math.sin(2*i*step))
    for bar,chord in enumerate(chords):
        note(4*bar,3.95,chord[0]-12,.15)
        pattern = (0,1,2,1) if bar % 2 == 0 else (1,2,1,0)
        for k,degree in enumerate(pattern):
            note(bar*4+k,.92 if mood=="playful" else 1.6,chord[degree],.23)
    with wave.open(str(path),"wb") as stream:
        stream.setparams((1,2,rate,0,"NONE","not compressed"))
        stream.writeframes(array("h",(round(v*20000) for v in samples)).tobytes())
