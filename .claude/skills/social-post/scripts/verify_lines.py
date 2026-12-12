"""verify_lines.py — 貼文裡每一句話的出處檢查（唯讀）。

`social_lint.py` 只查「」裡 8 字以上的引句有沒有在逐字稿裡。第一人稱的貼文幾乎不引句，
來賓的話用轉述、修修的話順過稿，那一層查不到什麼。這支查的是**每一句所根據的原話**：

- 在不在這一集的字幕裡（用 `shared.episode_transcript` 決定的那一份——有 Editorial
  Master 就用它，被剪掉的話不算播出過）
- 是誰講的（`transcript_prose.md` 的段落與講者）
- 有沒有落在兩人同時出聲的 cue 上（`transcript_prose_suspect.json`）——句級逐字稿
  在搶話的地方會把句子掛錯人

用法：
    python verify_lines.py <episode_dir> <lines.txt> [--host 張修修]
    python verify_lines.py <episode_dir> --outside-body

`lines.txt` 一行一句原話片段（從逐字稿複製）。行首可標預期的講者：
    我: 我做超多功課的啊          → 這句該是主持人講的
    賓: 你其實賺不了大錢          → 這句該是來賓講的
    他一支影片是 20 萬到 30 萬     → 不檢查講者，只查在不在、可不可疑
`#` 開頭與空行略過。同一句在字幕裡出現不只一次時，有一處符合就算過，位置後面標 ×N。

輸出的 `P<n>` 是段號：`transcript_prose.md` 裡第 n 個講者段落。

片頭片尾：`run_transcript_prose.py` 會把落在片頭片尾的 cue 整段排除（那裡沒有麥克風
分軌，判不出講者），所以逐字稿主體是字幕裡一段連續的 cue，前後剩下的就是片頭片尾旁白。
那是主持人自己錄的，這支把它當主持人的話：標成「旁白」，`我:` 會過、`賓:` 不會過。
`--outside-body` 把這些 cue 全部列出來——來賓的學經歷常常只在那裡。

逐字稿對不上字幕（例如逐字稿是舊版字幕產的）就直接報錯，不猜講者。

exit 0 = 每一句都找得到、講者相符、不在可疑 cue 上；1 = 有句子要處理；
2 = 查不了（缺逐字稿、缺字幕，或兩者對不上）。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, replace
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[4]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

PROSE_NAME = "transcript_prose.md"
SUSPECT_NAME = "transcript_prose_suspect.json"
DEFAULT_HOST = "張修修"
MIN_CHARS = 5  # 更短的片段到處都對得到，查了等於沒查

_PUNCT = re.compile(r"[\s，。？！、；：…「」『』（）()《》〈〉·,.?!:;\-—]")
_PREFIX = re.compile(r"^(我|賓)\s*[:：]\s*")
_PARA = re.compile(r"^\*\*(.+?)\*\*：(.*)$", re.S)


class TranscriptMismatch(RuntimeError):
    """transcript_prose.md 不是從這份字幕產的。"""


def _strip(s: str) -> str:
    return _PUNCT.sub("", s)


def _align(flats: list[str], body: str) -> tuple[int, int, int]:
    """逐字稿主體是字幕裡哪一段連續的 cue。

    回傳 (first, end, -1) 表示主體 = cue[first:end]；對不上回傳 (first, 斷在哪個 cue, 對到幾個字)，
    取對得最遠的那一次，給錯誤訊息用。
    """
    furthest = (0, 0, 0)
    for first, head in enumerate(flats):
        if not head or not body.startswith(head):
            continue
        pos, idx = 0, first
        while idx < len(flats) and pos < len(body) and body.startswith(flats[idx], pos):
            pos += len(flats[idx])
            idx += 1
        if pos == len(body):
            return first, idx, -1
        if pos > furthest[2]:
            furthest = (first, idx, pos)
    return furthest


@dataclass(frozen=True)
class Verdict:
    line: str
    ok: bool
    where: str
    problems: tuple[str, ...]


class Episode:
    """一集的字幕、逐字稿段落與可疑 cue，載入一次、查很多句。"""

    def __init__(self, episode_dir: Path, *, host: str = DEFAULT_HOST) -> None:
        from shared.episode_transcript import resolve_transcript_srt

        episode_dir = Path(episode_dir)
        self.host = host

        srt = resolve_transcript_srt(episode_dir).srt_path
        self.cues: list[tuple[int, str, str]] = []
        for block in re.split(r"\n\s*\n", srt.read_text(encoding="utf-8").strip()):
            lines = [ln for ln in block.splitlines() if ln.strip()]
            if len(lines) >= 3 and lines[0].strip().isdigit():
                self.cues.append((int(lines[0]), lines[1][:8], " ".join(lines[2:])))

        prose = episode_dir / PROSE_NAME
        if not prose.is_file():
            raise FileNotFoundError(f"找不到 {prose}（先產逐字稿）")
        self.paras: list[tuple[str, str]] = []
        for block in prose.read_text(encoding="utf-8").split("\n\n"):
            m = _PARA.match(block.strip())
            if m:
                self.paras.append((m.group(1), _strip(m.group(2))))
        body = "".join(text for _spk, text in self.paras)
        if not body:
            raise TranscriptMismatch(f"{prose} 裡沒有任何講者段落")

        suspect = episode_dir / SUSPECT_NAME
        self.suspect: dict[int, float] = {}
        if suspect.is_file():
            for row in json.loads(suspect.read_text(encoding="utf-8")):
                self.suspect[int(row["cue"])] = float(row.get("margin_db", 0.0))

        flats = [_strip(text) for _n, _ts, text in self.cues]
        first, end, reached = _align(flats, body)
        if reached >= 0:
            at = self.cues[end][0] if end < len(self.cues) else self.cues[-1][0]
            raise TranscriptMismatch(
                f"{PROSE_NAME} 與字幕 {srt.name} 對不上：主體 {len(body)} 字只對到 {reached} 字，"
                f"從 cue #{at} 開始不同。逐字稿可能是舊版字幕產的，重產之後再查。"
            )
        self._body = range(first, end)

        # 字幕串成一條，每個字記它屬於哪個 cue、哪一段（片頭片尾 = None）。
        para_of_body = [k for k, (_spk, text) in enumerate(self.paras) for _ in text]
        self._stream = "".join(flats)
        self._cue_at: list[int] = []
        self._para_at: list[int | None] = []
        pos = 0
        for idx, flat in enumerate(flats):
            in_body = idx in self._body
            for _ in flat:
                self._cue_at.append(idx)
                self._para_at.append(para_of_body[pos] if in_body else None)
                pos += in_body

    def check(self, raw: str) -> Verdict:
        m = _PREFIX.match(raw.strip())
        expected = m.group(1) if m else None
        line = _PREFIX.sub("", raw.strip())
        flat = _strip(line)
        if len(flat) < MIN_CHARS:
            return Verdict(line, False, "", (f"太短，查不準（至少 {MIN_CHARS} 個字）",))

        hits = []
        at = self._stream.find(flat)
        while at >= 0:
            hits.append(at)
            at = self._stream.find(flat, at + 1)
        if not hits:
            return Verdict(line, False, "", ("字幕裡找不到",))

        verdicts = [self._judge(line, at, len(flat), expected) for at in hits]
        best = next((v for v in verdicts if v.ok), verdicts[0])
        if len(hits) > 1:
            best = replace(best, where=f"{best.where} ×{len(hits)}")
        return best

    def _judge(self, line: str, at: int, length: int, expected: str | None) -> Verdict:
        span = range(at, at + length)
        cue_idx = sorted({self._cue_at[i] for i in span})
        numbers = [self.cues[i][0] for i in cue_idx]
        paras = sorted({p for i in span if (p := self._para_at[i]) is not None})
        narration = any(self._para_at[i] is None for i in span)
        speakers = {self.paras[p][0] for p in paras}

        problems: list[str] = []
        suspects = [f"#{n}({self.suspect[n]:+.1f}dB)" for n in numbers if n in self.suspect]
        if suspects:
            problems.append("落在兩人同時出聲的 cue：" + " ".join(suspects))
        if narration and paras:
            problems.append("這句跨了片頭片尾與正片")
        if expected == "我" and speakers - {self.host}:
            problems.append(f"預期是{self.host}講的，逐字稿掛在 {'、'.join(sorted(speakers))}")
        if expected == "賓":
            if not paras:
                problems.append(f"預期是來賓講的，這句是片頭片尾旁白（{self.host}錄的）")
            elif self.host in speakers:
                problems.append(f"預期是來賓講的，逐字稿掛在{self.host}")

        label = "、".join(f"P{p + 1}·{self.paras[p][0]}" for p in paras) or "旁白"
        where = f"{self.cues[cue_idx[0]][1]} cue#{numbers[0]}–{numbers[-1]} {label}"
        return Verdict(line, not problems, where, tuple(problems))

    def outside_body(self) -> list[tuple[int, str, str]]:
        return [c for idx, c in enumerate(self.cues) if idx not in self._body and _strip(c[2])]


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="貼文每一句話的出處檢查")
    ap.add_argument("episode", help="episode 資料夾")
    ap.add_argument("lines", nargs="?", help="一行一句原話片段的文字檔")
    ap.add_argument("--host", default=DEFAULT_HOST, help="主持人在逐字稿裡的名字")
    ap.add_argument("--outside-body", action="store_true", help="列出片頭片尾旁白的 cue")
    args = ap.parse_args(argv)

    from shared.episode_transcript import EpisodeTranscriptError

    try:
        episode = Episode(Path(args.episode), host=args.host)
    except (TranscriptMismatch, FileNotFoundError, EpisodeTranscriptError) as exc:
        print(f"❌ 查不了：{exc}")
        return 2
    if args.outside_body:
        for number, start, text in episode.outside_body():
            print(number, start, text)
        return 0
    if not args.lines:
        ap.error("要給 lines.txt，或用 --outside-body")

    bad = 0
    total = 0
    for raw in Path(args.lines).read_text(encoding="utf-8").splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        total += 1
        v = episode.check(raw)
        bad += 0 if v.ok else 1
        mark = "OK " if v.ok else "✗  "
        tail = "" if v.ok else "  ← " + "；".join(v.problems)
        print(f"{mark}{v.where:<44} ｜{v.line[:40]}{tail}")
    print(f"\n{'❌' if bad else '✅'} {total} 句，{bad} 句要處理")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
