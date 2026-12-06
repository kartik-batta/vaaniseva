"""Mix clean speech with noise at a target SNR (computed over speech-active frames).

Usage: python mix_noise.py clean.wav noise.wav out.wav --snr 10 --seed 7
Inputs are resampled-free: both files must already be 16 kHz mono.
"""
import argparse

import numpy as np
import soundfile as sf


def active_mask(x: np.ndarray, sr: int = 16000, frame_ms: int = 20, floor_db: float = -40.0):
    if x.ndim != 1 or not len(x) or not np.isfinite(x).all():
        raise ValueError("finite mono speech required")
    n = sr * frame_ms // 1000
    rms = np.array([np.sqrt(np.mean(x[i:i+n].astype("float64") ** 2)) for i in range(0, len(x), n)])
    if rms.max() < 1e-5:
        raise ValueError("silent speech")
    return np.repeat(rms > rms.max() * 10 ** (floor_db / 20), n)[:len(x)]


def active_rms(x: np.ndarray, sr: int, frame_ms: int = 20, floor_db: float = -40.0) -> float:
    return float(np.sqrt(np.mean(x[active_mask(x, sr, frame_ms, floor_db)].astype("float64") ** 2)))


def mix_with_metadata(clean, noise, snr_db, rng, sr=16000):
    mask = active_mask(clean, sr)
    if noise.ndim != 1 or not len(noise) or not np.isfinite(noise).all() or not np.isfinite(snr_db):
        raise ValueError("invalid noise or SNR")
    if len(noise) < len(clean):
        noise = np.tile(noise, int(np.ceil(len(clean) / len(noise))))
    start = int(rng.integers(0, len(noise) - len(clean) + 1))
    segment = noise[start:start+len(clean)].astype("float64")
    speech = clean.astype("float64")
    rms = np.sqrt(np.mean(segment[mask] ** 2))
    if rms < 1e-8:
        raise ValueError("silent noise on active frames")
    scaled = segment * (np.sqrt(np.mean(speech[mask] ** 2)) / (10 ** (snr_db / 20) * rms))
    achieved = float(20 * np.log10(np.sqrt(np.mean(speech[mask] ** 2)) / np.sqrt(np.mean(scaled[mask] ** 2))))
    combined = speech + scaled
    gain = 0.98 / max(0.98, float(np.abs(combined).max()))
    return (combined * gain).astype("float32"), {"offset_samples": start, "common_gain": gain, "achieved_snr_db": achieved,
                                                   "active_samples": int(mask.sum())}


def mix(clean, noise, snr_db, rng, sr=16000):
    return mix_with_metadata(clean, noise, snr_db, rng, sr)[0]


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
