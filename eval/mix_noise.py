"""Mix clean speech with noise at a target SNR (computed over speech-active frames).

Usage: python mix_noise.py clean.wav noise.wav out.wav --snr 10 --seed 7
Inputs are resampled-free: both files must already be 16 kHz mono.
"""
import argparse

import numpy as np
import soundfile as sf


def active_rms(x: np.ndarray, sr: int, frame_ms: int = 20, floor_db: float = -40.0) -> float:
    n = int(sr * frame_ms / 1000)
    frames = [x[i:i + n] for i in range(0, len(x) - n, n)]
    rms = np.array([np.sqrt(np.mean(f ** 2)) + 1e-12 for f in frames])
    peak = rms.max()
    active = rms[20 * np.log10(rms / peak) > floor_db]
    return float(np.sqrt(np.mean(active ** 2)))


def mix(clean: np.ndarray, noise: np.ndarray, snr_db: float, rng: np.random.Generator, sr: int = 16000) -> np.ndarray:
    if len(noise) < len(clean):
        noise = np.tile(noise, int(np.ceil(len(clean) / len(noise))))
    start = rng.integers(0, len(noise) - len(clean) + 1)
    noise = noise[start:start + len(clean)]
    target = active_rms(clean, sr) / (10 ** (snr_db / 20))
    noise = noise * (target / (np.sqrt(np.mean(noise ** 2)) + 1e-12))
    out = clean + noise
    return out / max(1.0, np.abs(out).max())


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("clean"), ap.add_argument("noise"), ap.add_argument("out")
    ap.add_argument("--snr", type=float, default=10.0)
    ap.add_argument("--seed", type=int, default=7)
    a = ap.parse_args()
    c, sr = sf.read(a.clean, dtype="float32")
    n, sr2 = sf.read(a.noise, dtype="float32")
    assert sr == sr2 == 16000, "convert both files to 16 kHz mono first"
    sf.write(a.out, mix(c, n, a.snr, np.random.default_rng(a.seed)), sr)
    print(f"wrote {a.out} at {a.snr} dB SNR")
