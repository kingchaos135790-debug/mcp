"""Create an editable multi-track Standard MIDI File from supplied note data."""
import math
import struct
from .files import local_path

PPQ = 480


def varlen(number):
    if not 0 <= number <= 0x0FFFFFFF:
        raise ValueError("MIDI delta outside supported range")
    result = [number & 127]
    while number > 127:
        number >>= 7
        result.append((number & 127) | 128)
    return bytes(reversed(result))


def chunk(data):
    return b"MTrk" + struct.pack(">I",len(data)) + data


def beat_tick(value):
    if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value) or not 0<=value<=100000:
        raise ValueError("Invalid beat time (quarter notes)")
    return round(value*PPQ)


def integer(x,low,high):
    if type(x) is not int or not low<=x<=high:
        raise ValueError(f"Expected integer {low}..{high}")
    return x


def make_midi(path, bpm, tracks):
    if not math.isfinite(bpm) or not 20<=bpm<=400 or not 1<=len(tracks)<=16:
        raise ValueError("Use 20-400 BPM and 1-16 tracks")
    tempo = round(60000000/bpm).to_bytes(3,"big")
    output = [chunk(b"\x00\xff\x51\x03"+tempo+b"\x00\xff\x58\x04\x04\x02\x18\x08\x00\xff\x2f\x00")]
    total=0
    used=set()
    for i,t in enumerate(tracks):
        channel=integer(t.get("channel",i),0,15)
        if channel in used:
            raise ValueError("Each track needs a distinct MIDI channel")
        used.add(channel)
        name=t.get("name",f"Track {i+1}").encode("utf-8")
        if not 1<=len(name)<=128: raise ValueError("Invalid track name")
        header=b"\x00\xff\x03"+varlen(len(name))+name
        header+=bytes([0,0xc0|channel,integer(t.get("program",0),0,127)])
        events=[]
        notes=t.get("notes",[])
        total+=len(notes)
        if total>20000: raise ValueError("Maximum 20000 notes")
        intervals={}
        for n in notes:
            pitch=integer(n["midi"],0,127)
            start=beat_tick(n["time"])
            duration=beat_tick(n["duration"])
            if duration<1: raise ValueError("Note duration must be positive")
            end=start+duration
            vel=integer(n.get("velocity",100),1,127)
            intervals.setdefault(pitch,[]).append((start,end))
            events.extend([(start,1,bytes([0x90|channel,pitch,vel])),
                           (end,0,bytes([0x80|channel,pitch,0]))])
        for spans in intervals.values():
            previous=-1
            for start,end in sorted(spans):
                if start<previous: raise ValueError("Overlapping notes of the same pitch in one MIDI channel")
                previous=end
        controllers = t.get("controllers", [])
        if len(events)+len(controllers) > 50000:
            raise ValueError("Too many MIDI events")
        for cc in controllers:
            events.append((beat_tick(cc["time"]),0,bytes([0xb0|channel,integer(cc["cc"],0,127),integer(cc["value"],0,127)])))
        if len(events)>50000: raise ValueError("Too many MIDI events")
        last=0
        for tick,priority,msg in sorted(events):
            header+=varlen(tick-last)+msg
            last=tick
        output.append(chunk(header+b"\x00\xff\x2f\x00"))
    path = local_path(path)
    if path.suffix.lower() not in (".mid", ".midi"):
        raise ValueError("Use an absolute local .mid path")
    with path.open("xb") as f:
        f.write(b"MThd"+struct.pack(">IHHH",6,1,len(output),PPQ)+b"".join(output))
    return {"path":str(path),"tracks":len(tracks),"notes":total,"bpm":bpm,"ppq":PPQ}
