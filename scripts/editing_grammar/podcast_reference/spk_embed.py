# -*- coding: utf-8 -*-
"""Sliding-window speaker embeddings (wespeaker resnet34) over the whole audio.

Usage: py -3.10 -I spk_embed.py <media> <out_dir> [--device cpu|cuda]
Writes out_dir/spk_emb.npy (T,256) and out_dir/spk_emb_times.npy (T,) window centers.
"""

import sys
from pathlib import Path

import numpy as np


def main():
    media, out = sys.argv[1], Path(sys.argv[2])
    device = sys.argv[sys.argv.index("--device") + 1] if "--device" in sys.argv else "cpu"
    sys.path.insert(0, str(Path(__file__).parent))
    import torch
    import whisperx
    from asr_diarize import load_hf_token
    from pyannote.audio import Inference, Model

    audio = whisperx.load_audio(media)
    model = Model.from_pretrained("pyannote/wespeaker-voxceleb-resnet34-LM", token=load_hf_token())
    inf = Inference(model, window="sliding", duration=1.5, step=0.25, batch_size=256)
    inf.to(torch.device(device))
    feat = inf({"waveform": torch.from_numpy(audio[None, :]), "sample_rate": 16000})
    data = np.asarray(feat.data, dtype=np.float32)
    sw = feat.sliding_window
    times = np.array([sw[i].middle for i in range(len(data))], dtype=np.float32)
    np.save(out / "spk_emb.npy", data)
    np.save(out / "spk_emb_times.npy", times)
    print("emb", data.shape, times[:3], times[-1])


if __name__ == "__main__":
    main()
