"""太長的字幕：偵測，並依錄音切開（顯示層）。

修修 2027-01-01（20261229 王梓沅）：「還是有很多字幕放太長了……你要把這個檢查加入程式裡面。」
在這之前「長句要切」只是 podcast-pipeline 手冊裡、封存前由人做的一步，所以交到他手上的
timeline 一定還有長句。

- **偵測** `find_long_cues`：視覺寬度（漢字 1、半形 0.5、空白不算）超過 `MAX_WIDTH`。
  用寬度不用字數：一句 30 個字母的英文在畫面上只有 15 個漢字寬，不該算長。
- **切分** `split_long_cues`：切點由語意（詞邊界、虛詞）與錄音停頓一起決定，時間一律取
  forced alignment 對到的字，**不按字數比例猜**。對不上或切出來不到 `MIN_PART_SEC` 就保留
  原句並回報，交給人處理。
- **人工切點** `read_manual_splits`：規則挑的切點約九成通順，其餘要人看。一行一句、用 `|` 標
  切點的文字檔優先於規則；時間照樣取自 alignment，所以改切點不用碰任何數字。

文字只在切點處剖開，不增刪任何字；原句的起訖時間不變。
只作用於要上 timeline 的副本，`release.srt` 永遠不動（ADR-063）。
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import NamedTuple

from shared.subtitle_finalize import _tw_jieba, boundary_reason

logger = logging.getLogger(__name__)

MAX_WIDTH = 16.0
#: 切過的半句允許略超過上限，免得為了半個字再切出「William｜Labov」
PART_SLACK = 1.5
MIN_PART_SEC = 0.5
MIN_PART_WIDTH = 3.0
#: 對齊時前後多給的音訊；字幕起訖常比語音早或晚一點
ALIGN_PAD_SEC = 0.3

ALIGNER_MODEL = "Qwen/Qwen3-ForcedAligner-0.6B"
ALIGNER_REVISION = "c7cbfc2048c462b0d63a45797104fc9db3ad62b7"

#: 後半句由這些詞起頭時，前面通常是一個完整的停頓點
_HEAD_STARTERS = tuple("是就跟去來把讓叫給用在有最為都那這他它你我") + (
    "可能", "通常", "所以", "如果", "因為", "可是", "提供", "從",
)  # fmt: skip
#: 前半句不該停在這些詞後面：代名詞、指示詞與量詞、繫詞、介詞、程度副詞（後面的話被切走）
_WEAK_TAILS = tuple("我你他她它這那個本是叫說來去跟在把讓給幫用從很有轉") + (
    "比較", "如果", "可能", "通常", "一些", "很多", "許多", "非常", "主動", "我們", "你們", "他們",
)  # fmt: skip
#: 後半句不該由這些詞起頭：方位詞、趨向補語、稱謂都屬於前一個詞
_WEAK_HEADS = (
    "裡面",
    "裡頭",
    "上面",
    "下面",
    "進去",
    "出來",
    "老師",
    "裡",
    "上",
    "中",
    "的",
    "得",
    "了",
    "到",
)
_ENGLISH_WEAK_TAIL = frozenset(
    "a an the to for and or but in on at by is are was i you we they it how what".split()
)
_ENGLISH_HEADS = frozenset(
    "a of for with and or but in on at by is are that which when where how".split()
)
_PAIRS = {"《": "》", "「": "」", "『": "』", "（": "）", "(": ")"}

Cue = tuple[float, float, str]


class Unit(NamedTuple):
    """forced alignment 對到的一個字（或一個英文詞），時間是該音檔的絕對秒數。"""

    text: str
    start: float
    end: float


Aligner = Callable[[Sequence[Cue]], Sequence[Sequence[Unit]]]


def cue_width(text: str) -> float:
    return sum(0.5 if ch.isascii() else 1.0 for ch in text if not ch.isspace())


def find_long_cues(cues: Sequence[Cue], limit: float = MAX_WIDTH) -> list[int]:
    """回傳太長的句子的 index。"""
    return [i for i, cue in enumerate(cues) if cue_width(cue[2]) > limit]


def _core(text: str) -> str:
    return re.sub(r"[\W_]", "", text).lower()


def _latin(ch: str) -> bool:
    return ch.isascii() and not ch.isspace()


def _candidates(text: str) -> list[int]:
    """可以切的字元位置（切在 text[i] 之前）：詞邊界，且不在英文詞或成對符號裡。"""
    bounds, pos = set(), 0
    for word in _tw_jieba().cut(text, HMM=False):
        pos += len(word)
        bounds.add(pos)
    out, closers = [], []
    for i, ch in enumerate(text):
        if i and not closers and not ch.isspace():
            prev = text[i - 1]
            if _SPEAKER_DASH.search(text[:i]):
                continue  # 換人的「-」屬於後面那句，切在它前面
            if prev.isspace() or (i in bounds and not (_latin(prev) and _latin(ch))):
                out.append(i)
        if closers and ch == closers[-1]:
            closers.pop()
        elif ch in _PAIRS:
            closers.append(_PAIRS[ch])
    return out


_SPEAKER_DASH = re.compile(r"(^|\s)-\s*$")


def _cut_times(text: str, units: Sequence[Unit]) -> dict[int, tuple[float, float]]:
    """核心字數 → (後一個字的起點, 前一個字到後一個字的停頓秒數)。文字對不上回空 dict。"""
    if _core("".join(u.text for u in units)) != _core(text):
        return {}
    times, count = {}, 0
    for left, right in zip(units, units[1:]):
        count += len(_core(left.text))
        times[count] = (right.start, max(0.0, right.start - left.end))
    return times


def _pos(text: str, last: bool) -> str:
    """text 最後（或第一）個詞的詞性。"""
    import jieba.posseg

    _tw_jieba()
    words = jieba.posseg.lcut(text, HMM=False)
    return words[-1 if last else 0].flag


def _cost(tail: str, head: str, pause: float, spaced: bool, limit: float) -> float:
    """切在 tail｜head 的代價，越低越好。"""
    left, right = cue_width(tail), cue_width(head)
    cost = 6 * abs(left - right) / (left + right)
    cost -= 10 * min(pause, 0.4)
    cost += 3 * sum(w > limit + PART_SLACK for w in (left, right))
    if head.startswith("-"):
        return cost - 20  # 兩人對話的換人處
    latin_tail, latin_head = _latin(tail[-1]), _latin(head[0])
    if latin_tail and latin_head:
        if tail.split()[-1].lower() in _ENGLISH_WEAK_TAIL:
            cost += 5
        if head.split()[0].lower() in _ENGLISH_HEADS:
            cost -= 1.5
        if re.search(r"[^\x00-\x7f]", tail + head):
            cost += 5  # 中文句子裡夾的英文詞組（spaced repetition）要留在一起
        return cost
    if boundary_reason(tail, head):
        cost += 8
    if spaced and not latin_tail and not latin_head:
        cost -= 3  # 漢字之間的空格是辨識時的停頓；中英之間的空格只是排版
    if tail.endswith(_WEAK_TAILS):
        cost += 4
    if head.startswith(_WEAK_HEADS):
        cost += 5
    elif head.startswith(_HEAD_STARTERS):
        cost -= 2
    if tail.endswith("的"):
        cost -= 1
    if re.search(r"把[^的]{1,3}$", tail):
        cost += 4  # 「把英文｜學好」
    if not spaced and _pos(tail, True)[0] in "na" and _pos(head, False)[0] == "n":
        cost += 4  # 名詞詞組（社會經濟地位、主動字彙）要留在一起
    return cost


def split_cue_at(cue: Cue, units: Sequence[Unit], parts: Sequence[str]) -> list[Cue]:
    """照人工切點切；對不上錄音就原樣回傳。"""
    start, end, text = cue
    if "".join("".join(parts).split()) != "".join(text.split()):
        raise ValueError(f"manual split does not match the subtitle: {parts!r} / {text!r}")
    times = _cut_times(text, units)
    edges, count = [start], 0
    for part in parts[:-1]:
        count += len(_core(part))
        if count not in times:
            return [cue]
        edges.append(times[count][0])
    edges.append(end)
    if any(b - a < MIN_PART_SEC for a, b in zip(edges, edges[1:])):
        return [cue]
    return [(a, b, part.strip()) for a, b, part in zip(edges, edges[1:], parts)]


def read_manual_splits(path: Path) -> dict[str, list[str]]:
    """讀人工切點檔：{去空白的整句: [各段]}。沒有檔案回空 dict；`#` 開頭是註解。"""
    if not path.exists():
        return {}
    splits = {}
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        parts = [part.strip() for part in line.split("|")]
        if line.strip() and not line.startswith("#"):
            if not all(parts):
                raise ValueError(f"{path}: empty part in {line!r}")
            splits["".join("".join(parts).split())] = parts
    return splits


def split_cue(cue: Cue, units: Sequence[Unit], limit: float = MAX_WIDTH) -> list[Cue]:
    """把一句切到每段都不超過 limit；找不到合格切點就原樣回傳（可能仍太長）。"""
    start, end, text = cue
    if cue_width(text) <= limit:
        return [cue]
    times = _cut_times(text, units)
    best = None
    for i in _candidates(text):
        tail, head = text[:i].rstrip(), text[i:]
        count = len(_core(tail))
        if count not in times or min(cue_width(tail), cue_width(head)) < MIN_PART_WIDTH:
            continue
        at, pause = times[count]
        if at - start < MIN_PART_SEC or end - at < MIN_PART_SEC:
            continue
        cost = _cost(tail, head, pause, text[i - 1].isspace(), limit)
        if best is None or cost < best[0]:
            best = (cost, at, tail, head, count)
    if best is None:
        return [cue]
    _, at, tail, head, count = best
    seen = k = 0
    while seen < count:
        seen += len(_core(units[k].text))
        k += 1
    return [
        *_split_part((start, at, tail), units[:k], limit),
        *_split_part((at, end, head), units[k:], limit),
    ]


def _split_part(cue: Cue, units: Sequence[Unit], limit: float) -> list[Cue]:
    return [cue] if cue_width(cue[2]) <= limit + PART_SLACK else split_cue(cue, units, limit)


def split_long_cues(
    cues: Sequence[Cue],
    align: Aligner,
    limit: float = MAX_WIDTH,
    manual: Mapping[str, Sequence[str]] | None = None,
) -> tuple[list[Cue], dict]:
    """切開所有長句，`manual` 有的句子照人工切點。

    回傳 (新字幕, {"long": 長句數, "split": 切開幾句, "parts": [每句長句的各段文字],
    "left": [沒切開的長句]})。人工切點留下的長段算人看過，不列入 left。
    """
    manual = manual or {}
    reviewed: set[Cue] = set()
    long = find_long_cues(cues, limit)
    parts: dict[int, list[Cue]] = {}
    if long:
        aligned = align([cues[i] for i in long])
        if len(aligned) != len(long):
            raise ValueError(f"aligner returned {len(aligned)} results for {len(long)} cues")
        for i, units in zip(long, aligned):
            chosen = manual.get("".join(cues[i][2].split()))
            if chosen:
                parts[i] = split_cue_at(cues[i], units, chosen)
                if len(parts[i]) == len(chosen):
                    reviewed.update(parts[i])
            else:
                parts[i] = split_cue(cues[i], units, limit)
            before = "".join(cues[i][2].split())
            if "".join("".join(p[2].split()) for p in parts[i]) != before:
                raise AssertionError(f"splitting changed the text: {cues[i][2]!r}")
    out = [part for i, cue in enumerate(cues) for part in parts.get(i, [cue])]
    return out, {
        "long": len(long),
        "split": sum(len(p) > 1 for p in parts.values()),
        "parts": [[part[2] for part in parts[i]] for i in long],
        "left": [
            cue
            for i in long
            for cue in parts[i]
            if cue not in reviewed
            and cue_width(cue[2]) > limit + (PART_SLACK if len(parts[i]) > 1 else 0)
        ],
    }


def qwen_aligner(audio: Path, device: str = "cuda:0") -> Aligner:
    """對 audio 做 forced alignment（釘死 revision、只讀本機模型）。只在有長句時才載入模型。"""

    def align(cues: Sequence[Cue]) -> list[list[Unit]]:
        import soundfile
        import torch
        from huggingface_hub import snapshot_download
        from qwen_asr import Qwen3ForcedAligner

        snapshot = snapshot_download(
            repo_id=ALIGNER_MODEL, revision=ALIGNER_REVISION, local_files_only=True
        )
        model = Qwen3ForcedAligner.from_pretrained(
            snapshot, dtype=torch.bfloat16, device_map=device, local_files_only=True
        )
        results = []
        with soundfile.SoundFile(str(audio)) as handle:
            rate = handle.samplerate
            for start, end, text in cues:
                first = max(0, int((start - ALIGN_PAD_SEC) * rate))
                handle.seek(min(first, len(handle)))
                clip = handle.read(
                    int((end + ALIGN_PAD_SEC) * rate) - first, dtype="float32", always_2d=True
                ).mean(axis=1)
                if not len(clip):
                    results.append([])
                    continue
                items = model.align(audio=(clip, rate), text=text, language="Chinese")[0]
                offset = first / rate
                results.append(
                    [Unit(u.text, offset + u.start_time, offset + u.end_time) for u in items]
                )
        del model
        torch.cuda.empty_cache()
        return results

    return align
