"""Analyze a local audio file in the optional isolated analysis environment."""
import argparse
import json
import math

import numpy as np
import soundfile as sf


def analyze(path, max_seconds=120, musical=True):
    with sf.SoundFile(path) as source:
        rate = int(source.samplerate)
        channels = int(source.channels)
        frames = int(source.frames)
        if not 1 <= channels <= 16 or not 8000 <= rate <= 192000:
            raise ValueError("Unsupported number of channels or sample rate")
        count = min(frames, int(max_seconds * rate), 16_000_000 // channels)
        samples = source.read(count, dtype="float32", always_2d=True)
    if not len(samples) or not np.isfinite(samples).all():
        raise ValueError("Audio is empty or contains non-finite samples")
    def db(value):
        return round(20 * math.log10(max(float(value), 1e-12)), 2)
    peak = np.max(np.abs(samples))
    rms = np.sqrt(np.mean(np.square(samples, dtype=np.float64)))
    result = {
        "sample_rate": rate, "channels": channels, "duration_seconds": round(frames / rate, 4),
        "analyzed_seconds": round(len(samples) / rate, 4), "partial": len(samples) < frames,
        "peak_dbfs": db(peak), "rms_dbfs": db(rms), "crest_db": round(db(peak)-db(rms), 2),
        "clipped_samples": int(np.count_nonzero(np.abs(samples) >= 1.0)),
        "per_channel_peak_dbfs": [db(p) for p in np.max(np.abs(samples), axis=0)],
    }
    if len(samples) >= rate * .4 and channels <= 5:
        import pyloudnorm as pyln
        lufs = pyln.Meter(rate).integrated_loudness(samples)
        result["integrated_lufs"] = round(float(lufs), 2) if np.isfinite(lufs) else None
    if musical and len(samples) >= rate * 3 and rms > 1e-5:
        import librosa
        mono = samples.mean(axis=1, dtype=np.float64)
        if peak > 1:
            mono /= float(peak)
        if rate != 22050:
            mono = librosa.resample(mono, orig_sr=rate, target_sr=22050)
        tempo, beats = librosa.beat.beat_track(y=mono, sr=22050)
        chroma = librosa.feature.chroma_stft(y=mono, sr=22050)
        energy = np.mean(chroma, axis=1)
        pitch_names = ['C','C#','D','D#','E','F','F#','G','G#','A','A#','B']
        result.update(
            estimated_bpm=round(float(np.asarray(tempo).reshape(-1)[0]), 2),
            detected_beats=int(len(beats)),
            pitch_class_energy={name:round(float(x), 4) for name,x in zip(pitch_names, energy)},
            musical_estimates_are_heuristic=True,
        )
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("path")
    parser.add_argument("--seconds", type=int, default=120)
    parser.add_argument("--levels-only", action="store_true")
    args = parser.parse_args()
    print(json.dumps(analyze(args.path, args.seconds, not args.levels_only), allow_nan=False))
