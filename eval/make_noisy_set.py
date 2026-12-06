"""Generate reproducible paired noise mixes and content-hash sidecars."""
import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
import soundfile as sf

from mix_noise import mix_with_metadata
from dataset import sha

HERE = Path(__file__).parent


def generate(audio_dir, noise_path, levels, seed):
    audio_dir, noise_path = Path(audio_dir), Path(noise_path)
    noise, sr = sf.read(noise_path, dtype="float32")
    if noise.ndim > 1:
        noise = noise.mean(axis=1)
    if sr != 16000:
        raise ValueError("noise must be 16 kHz")
    count = 0
    for wav in sorted(audio_dir.glob("*/*.wav")):
        if not wav.stem.isdecimal():
            continue
        clean, csr = sf.read(wav, dtype="float32")
        if csr != 16000:
            raise ValueError("speech must be 16 kHz")
        # Same segment at every SNR; independent of iteration order or extra files.
        key = hashlib.sha256(f"{seed}:{wav.relative_to(audio_dir)}:{sha(noise_path)}".encode()).digest()
        for snr in levels:
            out = wav.with_name(f"{wav.stem}_snr{snr:g}.wav")
            mixed, metadata = mix_with_metadata(clean, noise, snr, np.random.default_rng(int.from_bytes(key[:8], "big")))
            sf.write(out, mixed, 16000, subtype="PCM_16")
            metadata.update(seed=seed, snr_db=snr, clean_sha256=sha(wav), noise_sha256=sha(noise_path),
                            output_sha256=sha(out), noise_name=noise_path.name, measurement="active-frame RMS pre-quantization")
            out.with_suffix(".json").write_text(json.dumps(metadata, indent=2))
            count += 1
    return count


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--noise", required=True)
    ap.add_argument("--snr", type=float, nargs="+", default=[20, 10, 5, 0])
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--audio-dir", default=str(HERE / "audio"))
    a = ap.parse_args()
    print(f"wrote {generate(a.audio_dir, a.noise, a.snr, a.seed)} noisy files")
