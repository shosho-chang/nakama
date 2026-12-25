# -*- coding: utf-8 -*-
"""Words and sentences from asr_aligned.json: the part assign_speakers.py (two speakers) and
single_speaker.py (one speaker) share, so both write the same words.json / sentences.json.

Not a CLI. Import it the way videometa.py is imported (sys.path.insert first, see README).
"""

import re

SENT_END = re.compile(r"[.?!]$")
SENT_MIN_WORDS = 3  # a word ending in . ? ! closes the sentence only from the third word on


def words_from_asr(asr):
    """[{w, s, e, seg}] for every aligned word of asr_aligned.json, in order. `seg` is the index
    of the ASR segment the word came from. Words the aligner gave no start time (bare numbers,
    symbols) are left out.
    """
    words = []
    for si, seg in enumerate(asr["segments"]):
        for w in seg.get("words", []):
            if "start" not in w:
                continue
            words.append({"w": w["word"], "s": float(w["start"]), "e": float(w["end"]), "seg": si})
    return words


def split_sentences(words):
    """Sentences [{id, s, e, spk, text, w0, w1}] from words that carry `spk` and `seg`.

    A sentence ends
      - before a word whose speaker or ASR segment differs from the word before it, and
      - after a word ending in . ? ! once the sentence has SENT_MIN_WORDS words.
    So every sentence has one speaker and stays inside one ASR segment. w0 / w1 index `words`
    (both inclusive), s / e are the first word's start and the last word's end, 2 decimals.
    """
    sents = []
    cur = []

    def flush():
        if cur:
            sents.append(
                {
                    "id": len(sents) + 1,
                    "s": round(words[cur[0]]["s"], 2),
                    "e": round(words[cur[-1]]["e"], 2),
                    # all words of `cur` have the same speaker (a change closes the sentence)
                    "spk": int(words[cur[0]]["spk"]),
                    "text": " ".join(words[t]["w"] for t in cur).strip(),
                    "w0": cur[0],
                    "w1": cur[-1],
                }
            )
            cur.clear()

    for t, w in enumerate(words):
        if cur and (w["spk"] != words[cur[-1]]["spk"] or w["seg"] != words[cur[-1]]["seg"]):
            flush()
        cur.append(t)
        if SENT_END.search(w["w"]) and len(cur) >= SENT_MIN_WORDS:
            flush()
    flush()
    return sents
