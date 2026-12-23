# -*- coding: utf-8 -*-
"""WhisperX large-v3 ASR + wav2vec2 word alignment (English reference episodes).

Usage: py -3.10 -I asr_diarize.py <media> <out_dir> [--device cpu|cuda]
Writes out_dir/asr_raw.json and out_dir/asr_aligned.json (segments with words).

Speaker assignment is NOT done here: pyannote's gated diarization models were unavailable
(HTTP 403), so speakers come from spk_embed.py + assign_speakers.py instead.
Default device is CPU (slow but safe); see README for the GPU caveat.
"""

import json
import os
import sys
from pathlib import Path


def load_hf_token() -> str | None:
    """HF_TOKEN from the environment, else from the repo-root .env."""
    if os.environ.get("HF_TOKEN"):
        return os.environ["HF_TOKEN"]
    env = Path(__file__).resolve().parents[3] / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            if line.startswith("HF_TOKEN="):
                return line.split("=", 1)[1].strip().strip('"') or None
    return None


def main():
    media, out_dir = sys.argv[1], Path(sys.argv[2])
    device = sys.argv[sys.argv.index("--device") + 1] if "--device" in sys.argv else "cpu"
    out_dir.mkdir(parents=True, exist_ok=True)
    import whisperx

    audio = whisperx.load_audio(media)
    model = whisperx.load_model(
        "large-v3",
        device,
        compute_type="float16" if device == "cuda" else "int8",
        language="en",
        asr_options={
            "condition_on_previous_text": False,
            "compression_ratio_threshold": 2.4,
            "no_speech_threshold": 0.6,
        },
    )
    result = model.transcribe(audio, batch_size=16, language="en")
    (out_dir / "asr_raw.json").write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    del model
    align_model, meta = whisperx.load_align_model(language_code="en", device=device)
    aligned = whisperx.align(
        result["segments"], align_model, meta, audio, device, return_char_alignments=False
    )
    (out_dir / "asr_aligned.json").write_text(
        json.dumps(aligned, ensure_ascii=False), encoding="utf-8"
    )
    print("ASR done:", len(aligned["segments"]), "segments", flush=True)


if __name__ == "__main__":
    main()
