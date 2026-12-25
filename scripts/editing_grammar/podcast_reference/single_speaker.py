# -*- coding: utf-8 -*-
"""words.json / sentences.json for a video with ONE speaker (explainer, narration): no speaker
embeddings, no clustering.

Usage: python -I single_speaker.py <analysis_dir> [--force]
Reads  asr_aligned.json (asr_from_captions.py or asr_diarize.py)
Writes words.json     [{w, s, e, seg, spk: 0, conf: 1.0}]
       sentences.json [{id, s, e, spk: 0, text, w0, w1}]
The same files assign_speakers.py writes for two speakers, cut into sentences by the same
function (word_sentences.split_sentences), so stats_timing.py and the sheet scripts read them
unchanged. Every word is speaker 0 with conf 1.0. Not written: best_sim (a similarity to a
speaker centroid, there are no embeddings here) and spk_clusters.json.
Stops when words.json already holds more than one speaker (an assign_speakers.py result) unless
--force is given.
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import word_sentences  # noqa: E402

SPK, CONF = 0, 1.0


def build(asr):
    """(words, sentences) with every word on speaker 0."""
    words = word_sentences.words_from_asr(asr)
    for w in words:
        w["spk"] = SPK
        w["conf"] = CONF
    return words, word_sentences.split_sentences(words)


def other_speakers(words):
    """Speaker ids other than 0 in an existing words.json."""
    return sorted({w.get("spk") for w in words} - {SPK}, key=str)


def main():
    force = "--force" in sys.argv
    args = [a for a in sys.argv[1:] if a != "--force"]
    if len(args) != 1:
        sys.exit(__doc__)
    d = Path(args[0])
    src = d / "asr_aligned.json"
    if not src.exists():
        sys.exit(
            f"single_speaker: no {src}\n"
            "Make the word-level transcript first: asr_from_captions.py <video> <video.en.json3> "
            "<analysis_dir> (or asr_diarize.py)."
        )
    with open(src, encoding="utf-8") as f:
        asr = json.load(f)
    n_all = sum(len(seg.get("words", [])) for seg in asr["segments"])
    words, sents = build(asr)
    if not words:
        sys.exit(f"single_speaker: {src} has no word with a start time")
    old = d / "words.json"
    if old.exists() and not force:
        with open(old, encoding="utf-8") as f:
            others = other_speakers(json.load(f))
        if others:
            sys.exit(
                f"single_speaker: {old} already has speakers {others} besides 0 (an "
                "assign_speakers.py result?). Running this would put every word on speaker 0.\n"
                "Add --force if that is what you want."
            )
    with open(d / "words.json", "w", encoding="utf-8") as f:
        json.dump(words, f, ensure_ascii=False)
    with open(d / "sentences.json", "w", encoding="utf-8") as f:
        json.dump(sents, f, ensure_ascii=False)
    print(
        f"words {len(words)} (dropped {n_all - len(words)} without a time) "
        f"sentences {len(sents)} speech {words[0]['s']:.2f}-{words[-1]['e']:.2f}s, all speaker 0"
    )


if __name__ == "__main__":
    main()
