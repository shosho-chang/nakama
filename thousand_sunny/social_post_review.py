"""FB 宣傳貼文審核頁的資料層：讀草稿、跟交稿快照比對、讀企劃檔（brief）、存修修的修改。

不碰 FastAPI。頁面每次打開都重新算（ADR-068：read 時即時算，不存狀態快照）。

- 草稿          ``<episode>/repurpose/fb.md``（/social-post 交付；這頁存檔也寫這裡）
- 交稿快照      ``<episode>/repurpose/.baseline/fb.md``（/social-post 每次交付時留的；
                修修第一次在這頁存檔時如果還沒有，就把改之前那一版補存進去）
- 方向          ``<episode>/social_brief.md``（/social-brief 產出，唯讀）
- 定稿          ``<episode>/repurpose/.final/fb.md``（修修在這頁按「定稿」或標記已發布時
                存的那一版；IG Carousel 只從這一版做——修修 2026-12-20「Carousel 就等我
                看過貼文再做」）

「你改了哪裡」＝ 交稿快照 → 現在的草稿。快照是機器交的那一版，所以差異就是修修的手改
——/social-post SKILL.md〈交付〉要的回饋迴路。
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path
from typing import Callable, Optional

import yaml

ZWSP = "​"  # 段與段之間單獨一行（13-genre-social-post §7a），不是空行
_CJK = re.compile(r"[一-鿿]")
#: /social-post 只留這兩種佔位符（SKILL.md §7）；發布前都要填掉
EP_PLACEHOLDER = "EP??"
PLACEHOLDERS = ((EP_PLACEHOLDER, "EP 編號"), ("【連結待補】", "連結"))

DRAFT_PATH = Path("repurpose") / "fb.md"
BASELINE_PATH = Path("repurpose") / ".baseline" / "fb.md"
FINAL_PATH = Path("repurpose") / ".final" / "fb.md"
BRIEF_PATH = Path("social_brief.md")

#: 定稿狀態：還沒定稿／現在這版就是定稿／定稿之後又改過（要再按一次定稿）
NOT_FINAL, FINAL, CHANGED = "draft", "final", "changed"

_PAIR_RATIO = 0.45  # 兩段像到這個程度才當「同一段被改過」，不然算一刪一增


def paragraphs(text: str) -> list[str]:
    """同 social_lint.py：段落 = 不是 U+200B 的實際內容行。"""
    return [ln.strip() for ln in text.splitlines() if ln.strip() and ln.strip() != ZWSP]


def cjk_len(text: str) -> int:
    return len(_CJK.findall(text))


def normalize(text: str) -> str:
    """存檔前整理：段與段之間一律是單獨一行 U+200B，結尾一個換行。"""
    return f"\n{ZWSP}\n".join(paragraphs(text)) + "\n"


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


# ── 草稿 ─────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Draft:
    text: str
    sha: str
    chars: int
    paras: int
    missing: tuple[str, ...]  # 還沒填的佔位符（給人看的名字）


def read_draft(episode_dir: Path) -> Optional[Draft]:
    path = episode_dir / DRAFT_PATH
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    return draft_of(text)


def draft_of(text: str) -> Draft:
    return Draft(
        text=text,
        sha=sha(text),
        chars=cjk_len(text),
        paras=len(paragraphs(text)),
        missing=tuple(label for token, label in PLACEHOLDERS if token in text),
    )


# ── 跟交稿快照比對 ───────────────────────────────────────────────────────────


@dataclass(frozen=True)
class DiffPara:
    kind: str  # same | edit | add | del
    segs: tuple[tuple[str, str], ...]  # (same|ins|del, 文字)


@dataclass(frozen=True)
class Diff:
    paras: tuple[DiffPara, ...] = ()
    available: bool = False  # 沒有快照就沒得比

    @property
    def changed(self) -> int:
        return sum(1 for p in self.paras if p.kind != "same")


def _ratio(a: str, b: str) -> float:
    return SequenceMatcher(None, a, b, autojunk=False).ratio()


def _char_segs(a: str, b: str) -> tuple[tuple[str, str], ...]:
    raw: list[tuple[str, str]] = []
    for tag, i1, i2, j1, j2 in SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag == "equal":
            raw.append(("same", a[i1:i2]))
            continue
        if i2 > i1:
            raw.append(("del", a[i1:i2]))
        if j2 > j1:
            raw.append(("ins", b[j1:j2]))
    # 夾在兩處修改中間的一兩個字併進修改裡，不然中文會被切成一格一格、沒辦法讀
    merged: list[list[str]] = []
    for i, (kind, text) in enumerate(raw):
        lone = (
            kind == "same"
            and len(text) <= 2
            and 0 < i < len(raw) - 1
            and raw[i - 1][0] != "same"
            and raw[i + 1][0] != "same"
        )
        if lone:
            merged.append(["del", text])
            merged.append(["ins", text])
        else:
            merged.append([kind, text])
    # 併完之後把同一種的接起來：先刪後增
    out: list[list[str]] = []
    buf_del, buf_ins = "", ""

    def flush() -> None:
        nonlocal buf_del, buf_ins
        if buf_del:
            out.append(["del", buf_del])
        if buf_ins:
            out.append(["ins", buf_ins])
        buf_del, buf_ins = "", ""

    for kind, text in merged:
        if kind == "same":
            flush()
            out.append([kind, text])
        elif kind == "del":
            buf_del += text
        else:
            buf_ins += text
    flush()
    return tuple((k, t) for k, t in out)


def _pair_block(old: list[str], new: list[str]) -> list[DiffPara]:
    """一段被換掉的區塊：照順序配對，像的當修改，不像的各算刪除／新增。"""
    out: list[DiffPara] = []
    i = j = 0
    while i < len(old) and j < len(new):
        if _ratio(old[i], new[j]) >= _PAIR_RATIO:
            out.append(DiffPara("edit", _char_segs(old[i], new[j])))
            i, j = i + 1, j + 1
        elif j + 1 < len(new) and _ratio(old[i], new[j + 1]) >= _PAIR_RATIO:
            out.append(DiffPara("add", (("ins", new[j]),)))
            j += 1
        elif i + 1 < len(old) and _ratio(old[i + 1], new[j]) >= _PAIR_RATIO:
            out.append(DiffPara("del", (("del", old[i]),)))
            i += 1
        else:
            out.append(DiffPara("del", (("del", old[i]),)))
            out.append(DiffPara("add", (("ins", new[j]),)))
            i, j = i + 1, j + 1
    out.extend(DiffPara("del", (("del", p),)) for p in old[i:])
    out.extend(DiffPara("add", (("ins", p),)) for p in new[j:])
    return out


def diff(before: Optional[str], after: str) -> Diff:
    if before is None:
        return Diff()
    a, b = paragraphs(before), paragraphs(after)
    out: list[DiffPara] = []
    for tag, i1, i2, j1, j2 in SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag == "equal":
            out.extend(DiffPara("same", (("same", p),)) for p in a[i1:i2])
        elif tag == "delete":
            out.extend(DiffPara("del", (("del", p),)) for p in a[i1:i2])
        elif tag == "insert":
            out.extend(DiffPara("add", (("ins", p),)) for p in b[j1:j2])
        else:
            out.extend(_pair_block(a[i1:i2], b[j1:j2]))
    return Diff(paras=tuple(out), available=True)


def read_baseline(episode_dir: Path) -> Optional[str]:
    try:
        return (episode_dir / BASELINE_PATH).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


# ── 方向（social_brief.md） ──────────────────────────────────────────────────


@dataclass(frozen=True)
class BriefSection:
    title: str
    html: str
    count: int = 0  # 表格列數／清單項數／引言數；0 = 不顯示
    open: bool = False


@dataclass(frozen=True)
class Brief:
    date: str = ""
    chosen: str = ""
    ending: str = ""
    backups: tuple[str, ...] = ()
    sections: tuple[BriefSection, ...] = field(default_factory=tuple)


_FRONTMATTER = re.compile(r"\A---\s*\n(.*?)\n---\s*\n", re.S)
_H2 = re.compile(r"^##\s+(.+?)\s*$", re.M)
_LEAD_SYMBOL = re.compile(r"^[^\w（(「『]+")


def _count(html: str) -> int:
    for pattern in (r"<tbody>(.*?)</tbody>", r"<ol>(.*?)</ol>"):
        m = re.search(pattern, html, re.S)
        if m:
            tag = "<tr" if "tbody" in pattern else "<li"
            return m.group(1).count(tag)
    return html.count("<blockquote")


def parse_brief(text: str, render: Callable[[str], str]) -> Brief:
    """``render`` 是 markdown → 安全 HTML（正式頁用 shared.markdown.render_markdown）。"""
    meta: dict = {}
    m = _FRONTMATTER.match(text)
    if m:
        try:
            loaded = yaml.safe_load(m.group(1))
        except yaml.YAMLError:
            loaded = None
        meta = loaded if isinstance(loaded, dict) else {}
        text = text[m.end() :]
    parts = _H2.split(text)
    sections = []
    for title, body in zip(parts[1::2], parts[2::2]):
        clean = _LEAD_SYMBOL.sub("", title).strip() or title.strip()
        html = render(body.strip())
        sections.append(
            BriefSection(
                title=clean, html=html, count=_count(html), open=clean.startswith("不要碰")
            )
        )
    backups = meta.get("backup_angles")
    return Brief(
        date=str(meta.get("brief_date") or ""),
        chosen=str(meta.get("chosen_angle") or ""),
        ending=str(meta.get("ending_angle") or ""),
        backups=tuple(str(b) for b in backups) if isinstance(backups, list) else (),
        sections=tuple(sections),
    )


def read_brief(episode_dir: Path, render: Callable[[str], str]) -> Optional[Brief]:
    try:
        text = (episode_dir / BRIEF_PATH).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    return parse_brief(text, render)


# ── 存檔 ─────────────────────────────────────────────────────────────────────


class SaveError(Exception):
    """存不進去的原因；``code`` 給路由對應成畫面上的訊息。"""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _write_text(path: Path, text: str) -> None:
    # 指定 LF：Windows 預設會把換行寫成 CRLF，複製去貼 FB 之前不該多出歸位字元
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    tmp.replace(path)


def save_draft(episode_dir: Path, content: str, base_sha: str) -> Draft:
    """把修修在頁面上改的內容寫回 ``repurpose/fb.md``。

    - ``base_sha`` 是他打開頁面時那一版的指紋；檔案在那之後被別人改過（skill 重寫、
      另一個視窗存檔）就不寫，丟 ``conflict``——不默默蓋掉。
    - 還沒有交稿快照時，先把改之前那一版存成快照，之後才比得出他改了什麼。
    """
    path = episode_dir / DRAFT_PATH
    try:
        current = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise SaveError("missing") from error
    if sha(current) != base_sha:
        raise SaveError("conflict")
    if not paragraphs(content):
        raise SaveError("empty")
    text = normalize(content)
    if text == current:
        return draft_of(current)
    baseline = episode_dir / BASELINE_PATH
    if not baseline.is_file():
        _write_text(baseline, current)
    _write_text(path, text)
    return draft_of(text)


# ── 定稿 ─────────────────────────────────────────────────────────────────────


def read_final(episode_dir: Path) -> Optional[str]:
    try:
        return (episode_dir / FINAL_PATH).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def final_state(episode_dir: Path, current: Optional[str] = None) -> str:
    """``current`` 是現在的草稿全文；不給就讀檔。定稿存的是當下的檔案原樣，所以逐字比。"""
    final = read_final(episode_dir)
    if final is None:
        return NOT_FINAL
    if current is None:
        try:
            current = (episode_dir / DRAFT_PATH).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return CHANGED
    return FINAL if current == final else CHANGED


def finalize(episode_dir: Path, base_sha: Optional[str] = None, ep: Optional[int] = None) -> Draft:
    """把現在的草稿存成定稿。

    ``base_sha`` 是他打開頁面時那一版的指紋：檔案在那之後被改過，他定稿的就不是他看到的
    那一版，丟 ``conflict``。標記已發布時不給（發出去的就是現在這版）。

    ``ep``：他在定稿時填的 EP 編號（修修 2026-12-22）。草稿裡的「EP??」換成「EP127」，
    草稿與定稿一起寫——IG 圖卡封面的號碼就是從定稿貼文讀的。
    """
    path = episode_dir / DRAFT_PATH
    try:
        current = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise SaveError("missing") from error
    if base_sha is not None and sha(current) != base_sha:
        raise SaveError("conflict")
    if ep is not None and EP_PLACEHOLDER in current:
        current = current.replace(EP_PLACEHOLDER, f"EP{ep}")
        _write_text(path, current)
    _write_text(episode_dir / FINAL_PATH, current)
    return draft_of(current)
