"""Encode a short local audio excerpt as mono PCM WAV for MCP audio content."""
import math
import sys
import io
import base64
from math import gcd

import numpy as np
import soundfile as sf
from scipy.signal import resample_poly


def preview(path, start, duration):
    if not math.isfinite(start) or start < 0 or not 0.1 <= duration <= 15:
        raise ValueError("Use an in-file start and duration 0.1-15 seconds")
    with sf.SoundFile(path) as source:
        if not 1 <= source.channels <= 16 or not 8000 <= source.samplerate <= 192000:
            raise ValueError("Unsupported audio dimensions")
        rate = source.samplerate
        pos = round(start * rate)
        if pos >= source.frames:
            raise ValueError("Start is outside the audio")
        source.seek(pos)
        data = source.read(round(duration * rate), dtype="float32", always_2d=True)
    if not len(data) or not np.isfinite(data).all():
        raise ValueError("Audio is empty or contains nonfinite samples")
    mono = data.mean(axis=1, dtype=np.float64)
    g = gcd(rate, 16000)
    mono = resample_poly(mono, 16000//g, rate//g)
    output = io.BytesIO()
    sf.write(output, np.clip(mono,-1,1), 16000, format="WAV", subtype="PCM_16")
    return base64.b64encode(output.getvalue()).decode("ascii")


if __name__ == "__main__":
    print(preview(sys.argv[1],float(sys.argv[2]),float(sys.argv[3])))
