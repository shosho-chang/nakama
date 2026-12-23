"""照稿影片的稿：快照、切段（規格 §1.4、§2.1）。

- 一段＝空行隔開的一塊。修修：「一段就是我有空行的，叫做一段。」
- 不唸、不比對：標題行（「標題:」開頭）、`#` 開頭的小標題、`---` 分隔線、`## Reference` 底下的內容。
- `## Outro` 標示正片結束；它底下的段落照樣要唸，只是標成 outro。
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

SNAPSHOT_FILE = "script.md"
SNAPSHOT_RECEIPT = "script.snapshot.json"

_TITLE = re.compile(r"^\s*標題\s*[:：]")
_HEADING = re.compile(r"^\s*(#{1,6})\s+(.*?)\s*$")
_RULE = re.compile(r"^\s*(-{3,}|\*{3,}|_{3,})\s*$")
# 比對時只看「字」：中英數。標點、空白、全半形符號都不算
_WORD_CHAR = re.compile(r"[0-9A-Za-z㐀-鿿]")


class ScriptError(RuntimeError):
    """稿讀不進來；訊息直接給修修看。"""


@dataclass(frozen=True)
class Paragraph:
    index: int  # 0 起算，照稿的順序
    text: str  # 原文（段內換行保留）
    heading: str  # 所在的 `##`／`###` 小標題（沒有就空字串）
    outro: bool  # 在 `## Outro` 底下

    @property
    def chars(self) -> str:
        """比對用的字串：只留中英數，英文轉小寫。"""
        return normalize_chars(self.text)


def normalize_chars(text: str) -> str:
    return "".join(_WORD_CHAR.findall(text)).lower()


def parse(text: str) -> list[Paragraph]:
    paragraphs: list[Paragraph] = []
    block: list[str] = []
    heading = ""
    in_reference = False
    outro = False

    def flush() -> None:
        if block and not in_reference:
            body = "\n".join(line.rstrip() for line in block).strip()
            if normalize_chars(body):
                paragraphs.append(Paragraph(len(paragraphs), body, heading, outro))
        block.clear()

    for line in text.splitlines():
        if not line.strip():
            flush()
            continue
        m = _HEADING.match(line)
        if m:
            flush()
            level, title = len(m.group(1)), m.group(2)
            if level <= 2:
                in_reference = title.strip().lower() == "reference"
                if title.strip().lower() == "outro":
                    outro = True
            if not in_reference:
                heading = title
            continue
        if _TITLE.match(line) or _RULE.match(line):
            flush()
            continue
        block.append(line)
    flush()
    if not paragraphs:
        raise ScriptError("稿裡找不到任何要唸的段落")
    return paragraphs


def headings(text: str) -> list[str]:
    """稿裡所有 `#` 小標題（`## Reference` 除外）；用來抓「錄影時唸到小標題」。"""
    out = []
    for line in text.splitlines():
        m = _HEADING.match(line)
        if m and m.group(2).strip().lower() not in ("reference", "outro"):
            out.append(m.group(2).strip())
    return out


def snapshot(source: Path, episode_dir: Path) -> Path:
    """把稿複製進集數資料夾（規格 §1.4）。已經有快照就沿用，不覆蓋——之後改 vault 不影響這一集。"""
    source, episode_dir = Path(source), Path(episode_dir)
    dest = episode_dir / SNAPSHOT_FILE
    receipt = episode_dir / SNAPSHOT_RECEIPT
    if dest.is_file():
        return dest
    if not source.is_file():
        raise ScriptError(f"找不到稿 {source}")
    shutil.copyfile(source, dest)
    digest = hashlib.sha256(dest.read_bytes()).hexdigest()
    receipt.write_text(
        json.dumps({"source": str(source), "sha256": digest}, ensure_ascii=False, indent=1),
        encoding="utf-8",
    )
    return dest


def load(episode_dir: Path) -> list[Paragraph]:
    path = Path(episode_dir) / SNAPSHOT_FILE
    if not path.is_file():
        raise ScriptError(f"集數資料夾裡還沒有稿的快照 {path}")
    return parse(path.read_text(encoding="utf-8-sig"))
