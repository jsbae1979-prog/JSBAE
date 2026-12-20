"""Local voiced pitch estimates for news delivery (semitones relative to the same voice)."""
import math
from statistics import median


def contour(samples, rate, start, stop):
    step = max(1,round(rate/6000))
    hz = rate/step
    window = round(.045*hz)
    delta = max(1,round(.022*rate))
    pitches=[]
    for pos in range(start,stop-window*step,delta):
        frame=samples[pos:pos+window*step:step]
        mean=sum(frame)/len(frame)
        values=[v-mean for v in frame]
        energy=sum(v*v for v in values)
        if energy < len(values)*160**2:
            continue
        scores={}
        for lag in range(round(hz/500),round(hz/75)+1):
            a,b=values[:-lag],values[lag:]
            power=math.sqrt(sum(x*x for x in a)*sum(x*x for x in b))
            scores[lag]=sum(x*y for x,y in zip(a,b))/power if power else 0.
        peak=max(scores.values())
        if peak < .78:
            continue
        candidates=[k for k,v in scores.items() if v>=max(.78,peak-.055)
                    and scores.get(k-1,0)<=v>=scores.get(k+1,0)]
        if candidates:
            pitches.append(12*math.log2(hz/min(candidates)))
    if len(pitches)<4:
        return None
    center=median(pitches)
    pitches=[p for p in pitches if abs(p-center)<8]
    if len(pitches)<4:
        return None
    n=max(2,len(pitches)//3)
    return round(median(pitches[-n:])-median(pitches[:n]),2)


def change_for(role, measured):
    if measured is None:
        return 0.
    if role=="settle":
        # Leave an ordinary declarative fall intact; also soften an excessive drop.
        if -4.5 <= measured <= -.7:
            return 0.
        return max(-2.,min(2.,measured+2.2))
    if abs(measured) >= 6.5:
        return math.copysign(min(3.,abs(measured)-4.5),measured)
    if role == "smooth":
        return 0.
    # A prominent existing pitch movement already signals the word's emphasis.
    return 0. if abs(measured)>2.4 else (.70 if role=="focus" else .38)
