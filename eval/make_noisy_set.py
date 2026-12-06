"""Make noisy copies of every recorded turn: eval/audio/<task>/<n>_snr<X>.wav.

  python eval/make_noisy_set.py --noise noise/courtyard.wav --snr 20 10 5 0 --seed 7

Use real Indian background noise (e.g. Vaani-Noise traffic/household clips, MUSAN babble),
converted to 16 kHz mono. Publish the noise file names, SNRs and seed with your results.
"""
import argparse
from pathlib import Path

import numpy as np
import soundfile as sf

from mix_noise import mix

HERE = Path(__file__).parent

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--noise", required=True)
    ap.add_argument("--snr", type=float, nargs="+", default=[20, 10, 5, 0])
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--audio-dir", default=str(HERE / "audio"))
    a = ap.parse_args()
    audio_dir = Path(a.audio_dir)
    noise, sr = sf.read(a.noise, dtype="float32")
    if noise.ndim > 1:
        noise = noise.mean(axis=1)
    assert sr == 16000, "convert the noise file to 16 kHz mono first"
    rng = np.random.default_rng(a.seed)
    count = 0
    for wav in sorted(audio_dir.glob("*/[0-9].wav")) + sorted(audio_dir.glob("*/[0-9][0-9].wav")):
        clean, csr = sf.read(wav, dtype="float32")
        assert csr == 16000, f"{wav} is not 16 kHz"
        for snr in a.snr:
            out = wav.with_name(f"{wav.stem}_snr{snr:g}.wav")
            sf.write(out, mix(clean, noise, snr, rng), 16000)
            count += 1
    print(f"wrote {count} noisy files")
