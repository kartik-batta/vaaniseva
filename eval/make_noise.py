"""Generate a reproducible synthetic 'courtyard' noise bed for CI (16 kHz mono).

  python eval/make_noise.py --out eval/noise/synthetic_courtyard.wav --seconds 30 --seed 7

Pink noise, a low traffic-like rumble with passing swells, and short random clatter. It is a stand-in
for real recordings (e.g. Vaani-Noise traffic/household clips); report it as synthetic.
"""
import argparse
from pathlib import Path

import numpy as np
import soundfile as sf


def make(seconds: float = 30.0, seed: int = 7, sr: int = 16000) -> np.ndarray:
    rng = np.random.default_rng(seed)
    n = int(seconds * sr)
    spec = np.fft.rfft(rng.normal(size=n))
    f = np.fft.rfftfreq(n, 1 / sr)
    f[0] = f[1]
    pink = np.fft.irfft(spec / np.sqrt(f), n)
    pink /= np.abs(pink).max()
    t = np.arange(n) / sr
    rumble = np.sin(2 * np.pi * 55 * t) * (0.5 + 0.5 * np.sin(2 * np.pi * 0.07 * t)) ** 2
    clatter = np.zeros(n)
    for start in rng.integers(0, n - sr // 10, size=int(seconds)):
        clatter[start:start + sr // 20] += rng.normal(0, 1, sr // 20) * np.hanning(sr // 20)
    mix = 0.6 * pink + 0.3 * rumble + 0.25 * clatter
    return (0.5 * mix / np.abs(mix).max()).astype("float32")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(Path(__file__).parent / "noise" / "synthetic_courtyard.wav"))
    ap.add_argument("--seconds", type=float, default=30.0)
    ap.add_argument("--seed", type=int, default=7)
    a = ap.parse_args()
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    sf.write(a.out, make(a.seconds, a.seed), 16000, subtype="PCM_16")
    print(f"wrote {a.out}")
