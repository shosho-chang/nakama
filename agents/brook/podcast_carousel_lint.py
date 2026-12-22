"""圖卡文案的機械檢查：抓得到規則的 AI 寫作痕跡，在出圖之前就退回去重寫。

修修 2026-12-22 看了傑克飛 r004：「我覺得這整個內容還是有很多 AI slop 的痕跡」。那一組
通過了 copy-voice.md 的七條，三位盲審 10 輪 148 條意見只有一條碰到寫法——痕跡不是哪
一句寫錯，是整組卡片同一個節奏。這裡只放程式判斷得了的幾種；其餘的（逐字稿沒有的口號詞、
開場預告後面的卡）寫在 ``skills/ig-cards/references/copy-voice.md`` 的 *Template tells*，
由代理逐張讀。

FAIL：``scripts/ig_cards_tools.py materialise`` 不寫出 copy_spec，代理要改 draft.json 再跑。
WARN：印出來，由代理自己判斷。
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Literal

MAX_PAGES = 10  # 超過 10 張只能手動發（publish_compatibility = manual_only）
MAX_TEMPLATE_HEADLINES = 2
MAX_COLON_CARDS = 2
MIN_REPEAT_CHARS = 8

# 「做到大概第 6 個案子，他才說這個可以做」「搬回台南的日子，他三年前就訂好了」：
# 前面一段情境，逗號，接「他」做了什麼。r004 八個標題有七個；呂冠緯、李海碩兩組是 0。
_TEMPLATE = re.compile(r"^[^，。？！]{2,}，他")
# 先否定再更正：「不是 X，而是 Y」「不是 X，是 Y」，以及標題開頭就否定（「不用 all in，他…」）。
_NEGATION = re.compile(r"不是[^，。？！；]{1,20}，?(?:而)?是")
_NEGATION_LEAD = re.compile(r"^(?:不是|不用|不必)[^，。？！]{1,12}，")
# 段尾補一句收尾：「後來他決定離開外商。」「現在公司已經有 300 多個客戶。」「原來可以這樣子活。」
_CLOSER = re.compile(r"^(?:後來|現在|最後|於是|從此|原來)|原來")
_CLOSER_MAX = 20


@dataclass(frozen=True)
class LintFinding:
    level: Literal["FAIL", "WARN"]
    page_id: str | None
    message: str

    def __str__(self) -> str:
        where = f"{self.page_id}：" if self.page_id else ""
        return f"{self.level} {where}{self.message}"


def _get(page: Any, name: str) -> str:
    value = page.get(name) if isinstance(page, dict) else getattr(page, name, None)
    return value.strip() if isinstance(value, str) else ""


def _longest_common(a: str, b: str) -> str:
    best = ""
    for i in range(len(a)):
        for j in range(i + len(best) + 1, len(a) + 1):
            if a[i:j] in b:
                best = a[i:j]
            else:
                break
    return best


def _last_sentence(text: str) -> str:
    parts = [p.strip() for p in re.split(r"[。！？]", text) if p.strip()]
    return parts[-1] if parts else ""


def lint_pages(pages: Iterable[Any]) -> list[LintFinding]:
    """``pages`` 是 draft.json 的頁（``_DraftPage``）或同樣欄位的 dict。"""
    pages = list(pages)
    out: list[LintFinding] = []

    if len(pages) > MAX_PAGES:
        out.append(
            LintFinding(
                "FAIL",
                None,
                f"共 {len(pages)} 張，超過 {MAX_PAGES} 張只能手動發：重點最多 {MAX_PAGES - 4} 張",
            )
        )

    headlines = [
        (_get(p, "page_id"), _get(p, "headline"))
        for p in pages
        if _get(p, "role") in {"cover", "point"} and _get(p, "headline")
    ]
    templated = [(pid, h) for pid, h in headlines if _TEMPLATE.search(h)]
    if len(templated) > MAX_TEMPLATE_HEADLINES:
        listed = "、".join(f"「{h}」" for _, h in templated)
        out.append(
            LintFinding(
                "FAIL",
                None,
                f"{len(templated)} 個標題都是「前面一段情境，他…」的句型（最多 "
                f"{MAX_TEMPLATE_HEADLINES} 個）：{listed}。標題寫讀者帶得走的結論，"
                "不寫來賓做了什麼",
            )
        )

    for p in pages:
        pid = _get(p, "page_id")
        for field in ("headline", "question"):
            text = _get(p, field)
            if text and (_NEGATION.search(text) or _NEGATION_LEAD.search(text)):
                out.append(
                    LintFinding(
                        "FAIL", pid, f"{field} 先否定再更正：「{text}」。直接講肯定的那一句"
                    )
                )

    colon_cards: list[str] = []
    for p in pages:
        pid, role = _get(p, "page_id"), _get(p, "role")
        if role not in {"point", "hook"}:
            continue
        body = _get(p, "body") if role == "point" else _get(p, "bridge")
        if not body:
            continue
        if "；" in body or ";" in body:
            out.append(LintFinding("FAIL", pid, "內文有分號：拆成兩句"))
        if "—" in body:
            out.append(LintFinding("FAIL", pid, "內文有破折號：拆成兩句，或整句拿掉"))
        colons = body.count("：")
        if colons > 1:
            out.append(LintFinding("FAIL", pid, f"內文有 {colons} 個冒號：一張最多一個"))
        if colons:
            colon_cards.append(pid)
        if _NEGATION.search(body):
            out.append(LintFinding("WARN", pid, "內文先否定再更正（不是…而是／不是…是）"))
        if role == "point":
            headline = _get(p, "headline")
            repeat = _longest_common(headline, body)
            if len(repeat) >= MIN_REPEAT_CHARS:
                out.append(
                    LintFinding(
                        "FAIL",
                        pid,
                        f"內文把標題再講一遍（「{repeat}」）：內文補標題放不下的事",
                    )
                )
            last = _last_sentence(body)
            if last and len(last) <= _CLOSER_MAX and _CLOSER.search(last):
                out.append(
                    LintFinding(
                        "WARN",
                        pid,
                        f"最後一句像補上去的收尾：「{last}」。重點講完就停",
                    )
                )
    if len(colon_cards) > MAX_COLON_CARDS:
        out.append(
            LintFinding(
                "FAIL",
                None,
                f"{len(colon_cards)} 張的內文都用冒號（{'、'.join(colon_cards)}），最多 "
                f"{MAX_COLON_CARDS} 張：直接講，不用「X 的是：」起頭",
            )
        )
    return out


def failures(findings: Iterable[LintFinding]) -> list[LintFinding]:
    return [f for f in findings if f.level == "FAIL"]
