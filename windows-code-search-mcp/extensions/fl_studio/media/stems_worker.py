"""Build aligned, editable WAV stems from user-selected local files."""
import json
import math
import os
import re
import sys
from pathlib import Path
from math import gcd
import numpy as np
import soundfile as sf
from scipy.signal import resample_poly

RATE=48000


def arrange(spec):
    bpm=float(spec["bpm"])
    if not 20<=bpm<=400: raise ValueError("Tempo must be 20-400 BPM")
    length=float(spec["beats"])*60/bpm
    if not 0<length<=300: raise ValueError("Arrangement must be at most five minutes")
    tracks=spec["tracks"]
    if not 1<=len(tracks)<=16: raise ValueError("Use 1-16 tracks")
    frames=round(length*RATE)
    if frames < 1:
        raise ValueError("Arrangement is shorter than one output sample")
    dest=Path(spec["output_dir"])
    # Prevalidate before any writing.
    names=set()
    for track in tracks:
        name=track["name"]
        if (not re.fullmatch(r"[A-Za-z0-9_-]{1,64}",name)
                or name.casefold() in names
                or getattr(os.path, "isreserved", lambda _: False)(name+".wav")):
            raise ValueError("Use unique ASCII track names")
        names.add(name.casefold())
        if not 1<=len(track["clips"])<=250: raise ValueError("Use 1-250 clips per stem")
        for clip in track["clips"]:
            start=float(clip["start_beat"])
            offset=float(clip.get("source_start",0))
            duration=float(clip["duration_seconds"])
            gain=float(clip.get("gain_db",0))
            if not all(math.isfinite(x) for x in (start,offset,duration,gain)) or start<0 or offset<0 or duration<=0 or not -60<=gain<=12 or start*60/bpm+duration>length+.00001:
                raise ValueError("Invalid clip range or gain")
            with sf.SoundFile(clip["path"]) as source:
                if source.channels not in (1,2) or not 8000<=source.samplerate<=192000:
                    raise ValueError("Use mono or stereo audio")
                source_start = round(offset*source.samplerate)
                source_count = round(duration*source.samplerate)
                output_start = round(start*60/bpm*RATE)
                if source_count < 1 or source_start + source_count > source.frames or output_start >= frames:
                    raise ValueError("Clip range exceeds source or arrangement, or is shorter than one sample")
    dest.mkdir(parents=False,exist_ok=False)
    completed=[]
    try:
        for track in tracks:
            stem=np.zeros((frames,2),dtype=np.float32)
            for clip in track["clips"]:
                with sf.SoundFile(clip["path"]) as src:
                    rate=src.samplerate
                    src.seek(round(float(clip.get("source_start",0))*rate))
                    samples=src.read(round(float(clip["duration_seconds"])*rate),dtype="float32",always_2d=True)
                if not np.isfinite(samples).all(): raise ValueError("Nonfinite audio")
                if not len(samples):
                    raise ValueError("Source changed or clip is empty")
                if rate!=RATE:
                    g=gcd(rate,RATE)
                    samples=resample_poly(samples,RATE//g,rate//g,axis=0)
                start=round(float(clip["start_beat"])*60/bpm*RATE)
                count=min(len(samples),frames-start)
                stem[start:start+count]+=samples[:count]*10**(float(clip.get("gain_db",0))/20)
            # Float WAV preserves over-unity peaks for mixing; no implicit limiter.
            if not np.isfinite(stem).all():
                raise ValueError("Mixed stem contains nonfinite audio")
            path=dest/(track["name"]+".wav")
            with path.open("xb") as output:
                sf.write(output,stem,RATE,format="WAV",subtype="FLOAT")
            completed.append({"path":str(path),"peak":float(np.max(np.abs(stem)))})
        with (dest/"arrangement.json").open("x", encoding="utf-8") as output:
            json.dump(spec,output,indent=2,allow_nan=False)
    except BaseException:
        # Retain partial files for inspection; never overwrite them on retry.
        raise
    return {"stems":completed,"seconds":length,"sample_rate":RATE,"import_at_bar":1}


if __name__=="__main__":
    print(json.dumps(arrange(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))),allow_nan=False))
