# -*- coding: utf-8 -*-
"""YouTube auto-caption words (json3) + wav2vec2 forced alignment, CPU only.

A fast alternative to asr_diarize.py (WhisperX large-v3 on CPU takes hours per episode).
The caption text gives the words and rough start times; WhisperX's wav2vec2 aligner then
re-times every word against the audio. Validated against asr_diarize.py on the main sample.

Usage: py -3.10 -I asr_from_captions.py <media> <video.en.json3> <out_dir>
Writes out_dir/asr_aligned.json (same shape as asr_diarize.py),
       out_dir/caption_tags.json ([{t, tag}]: "[Music]", "[Applause]", ">>" speaker-change marks)
       and out_dir/fillers.json.

Fillers (uh/um/mhm/ah) are aligned but then dropped from the word list, because WhisperX large-v3
leaves them out; keeping them moves "new speaker's first word" earlier and shifts the
speaker-change cut offset from -0.24 s to -0.13 s (median, main sample). Validation on the main
sample: 97% of words match WhisperX, start-time difference median 0.003 s, 96% within 0.05 s.
"""

import json
import re
import sys
from pathlib import Path

TAG = re.compile(r"^\[[^\]]+\]$")
FILLERS = {"uh", "um", "mm", "hmm", "mhm", "uhh", "umm", "ah", "er"}


def norm(w):
    return re.sub(r"[^a-z0-9']", "", w.lower())


def caption_words(j3):
    words, tags = [], []
    for e in json.load(open(j3, encoding="utf-8"))["events"]:
        t0 = e.get("tStartMs", 0)
        for s in e.get("segs", []):
            txt = s.get("utf8", "")
            if not txt.strip():
                continue
            t = (t0 + s.get("tOffsetMs", 0)) / 1000.0
            if TAG.match(txt.strip()):
                tags.append({"t": round(t, 2), "tag": txt.strip()})
                continue
            for tok in txt.split():
                if tok == ">>":
                    tags.append({"t": round(t, 2), "tag": ">>"})
                    words.append((t, None))  # segment break at caption speaker change
                elif norm(tok):
                    words.append((t, tok))
    words.sort(key=lambda x: x[0])
    return words, tags


def segments_from(words, dur):
    segs, cur = [], []
    for t, w in words:
        if w is None:
            if cur:
                segs.append(cur)
                cur = []
            continue
        if cur and (t - cur[-1][0] > 1.5 or len(cur) >= 40):
            segs.append(cur)
            cur = []
        cur.append((t, w))
        if re.search(r"[.?!][\"')]?$", w) and len(cur) >= 3:
            segs.append(cur)
            cur = []
    if cur:
        segs.append(cur)
    out = []
    for k, sg in enumerate(segs):
        start = max(0.0, sg[0][0] - 0.3)
        nxt = segs[k + 1][0][0] if k + 1 < len(segs) else dur
        end = min(nxt, sg[-1][0] + 1.2, dur)
        text = " ".join(w for _, w in sg)
        out.append({"start": start, "end": max(end, start + 0.3), "text": text})
    return out


def main():
    media, j3, out = sys.argv[1], sys.argv[2], Path(sys.argv[3])
    out.mkdir(parents=True, exist_ok=True)
    import whisperx

    audio = whisperx.load_audio(media)
    dur = len(audio) / 16000
    words, tags = caption_words(j3)
    segs = segments_from(words, dur)
    (out / "caption_tags.json").write_text(json.dumps(tags, ensure_ascii=False), encoding="utf-8")
    model, meta = whisperx.load_align_model(language_code="en", device="cpu")
    aligned = whisperx.align(segs, model, meta, audio, "cpu", return_char_alignments=False)
    fillers = []
    for seg in aligned["segments"]:
        keep = []
        for w in seg.get("words", []):
            (fillers if norm(w["word"]) in FILLERS else keep).append(w)
        seg["words"] = keep
    aligned.pop("word_segments", None)
    (out / "fillers.json").write_text(json.dumps(fillers, ensure_ascii=False), encoding="utf-8")
    (out / "asr_aligned.json").write_text(json.dumps(aligned, ensure_ascii=False), encoding="utf-8")
    n = sum(1 for _, w in words if w)
    print("caption words", n, "segments", len(segs), "tags", len(tags), flush=True)


if __name__ == "__main__":
    main()
