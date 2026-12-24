"""圖卡文案的機械檢查：抓得到規則的 AI 寫作痕跡，在出圖之前就退回去重寫。

修修 2026-12-22 看了傑克飛 r004：「我覺得這整個內容還是有很多 AI slop 的痕跡」。那一組
一句一句看都沒錯，問題是整組卡片同一個節奏。這裡只放程式判斷得了的幾種；怎麼寫在
``skills/ig-cards/references/writing.md``。

FAIL：``scripts/ig_cards_tools.py materialise`` 不寫出 copy_spec，代理要改 draft.json 再跑。
WARN：印出來，由代理自己判斷。
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Any, Literal

MAX_PAGES = 10  # 超過 10 張只能手動發（publish_compatibility = manual_only）
MAX_TEMPLATE_HEADLINES = 2
MAX_COLON_CARDS = 2
MIN_REPEAT_CHARS = 8
# 重點框整塊不拆行，框太長就把整張的大字擠小：2026-12-23 傑克飛的開場框了 13 個字，
# 大字從 104px 掉到 66px，前面還剩「要怎麼」三個字自成一行。
MAX_EMPHASIS = {"cover": 8, "hook": 8, "point": 10}
MAX_COVER_LEAD = 16  # 封面框前面那一段最多兩行

# 「5 個做法」「5 個心法」要跟後面的重點卡張數一樣，不然讀者數得出來。
_COUNT = re.compile(
    r"(?<!第)(?<!第\s)(?<![\d一二三四五六七八九十])(\d{1,2}|[兩三四五六七八九十])\s*個"
    r"(?:心法|做法|方法|答案|理由|原因|重點|關鍵|步驟|建議|觀念|觀點|提醒|原則|習慣|技巧)"
)
_NUMERALS = {n: i for i, n in enumerate("兩三四五六七八九十", start=2)}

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


def _width(text: str) -> float:
    """排版寬度，一個中文字算 1，英文、數字、空格算半個。"""
    return sum(0.5 if ord(char) < 0x2E80 else 1 for char in text.strip())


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
                f"{MAX_TEMPLATE_HEADLINES} 個）：{listed}。標題一句話講完重點，"
                "不要一張一件來賓的事",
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

    for p in pages:
        pid, role, emphasis = _get(p, "page_id"), _get(p, "role"), _get(p, "emphasis")
        limit = MAX_EMPHASIS.get(role)
        if limit and _width(emphasis) > limit:
            out.append(
                LintFinding(
                    "FAIL",
                    pid,
                    f"重點框太長（「{emphasis}」，最多 {limit} 個字）：框最關鍵的那幾個字",
                )
            )
        if role == "cover" and emphasis:
            lead = _get(p, "headline").split(emphasis)[0]
            if _width(lead) > MAX_COVER_LEAD:
                out.append(
                    LintFinding(
                        "FAIL",
                        pid,
                        f"封面太長：框前面的「{lead.strip()}」最多 {MAX_COVER_LEAD} 個字，字才夠大",
                    )
                )

    points = sum(_get(p, "role") == "point" for p in pages)
    for p in pages:
        if _get(p, "role") not in {"cover", "hook"}:
            continue
        for match in _COUNT.finditer(
            "\n".join(_get(p, field) for field in ("headline", "question", "bridge"))
        ):
            if (_NUMERALS.get(match.group(1)) or int(match.group(1))) != points:
                out.append(
                    LintFinding(
                        "FAIL",
                        _get(p, "page_id"),
                        f"寫了「{match.group(0)}」，重點卡有 {points} 張：數字要一樣",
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


_SENTENCE_END = re.compile(r"[。！？!?\n]+")
# 前一句拿掉之後，句首的連接詞可以跟著拿掉或換掉；「他說，」也一樣。
_LEAD = re.compile(r"^(?:而且|而|但是|但|可是|不過|所以|好在|後來|然後|於是|結果|因此|就|說)+")
_SAME_SENTENCE = 0.5
# 一句一段之後，超過這個字數，字就得縮到 40px 以下；手機上一張卡只有 390px 寬。
# 2026-12-24 試過壓到 110：放不下「他發現這個真的可以做」，前後又接不起來。
MAX_POINT_BODY = 145


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in _SENTENCE_END.split(text) if s.strip()]


def _sentence_key(sentence: str, guest: str) -> str:
    """比對用：不看標點與 emoji，「他」和來賓的名字當成同一個字，句首連接詞和「也」不算。"""
    for name in filter(None, (guest and f"{guest}的", guest, "他的", "他", "也")):
        sentence = sentence.replace(name, "")
    return _LEAD.sub("", "".join(re.findall(r"\w", sentence)))


def lint_source(
    pages: Iterable[Any], post: str, guest: str, extra: Iterable[str] = ()
) -> list[LintFinding]:
    """重點卡內文的每一句，都要是修修定稿貼文裡的一整句。

    修修 2026-12-24：他在貼文把「他都一直緊盯著」補成「一直緊盯著目標」，圖卡上還是缺受詞的
    那一句。他一句一句補過主詞和受詞，圖卡把句子改短，補的字就又不見了。
    ``extra`` 是他在圖卡審核頁親手改過的字，跟貼文一樣算數，長短也由他決定。
    """
    extra = tuple(extra)
    source = {_sentence_key(s, guest): s for text in (post, *extra) for s in _sentences(text)}
    source.pop("", None)
    his_words = {"".join(text.split()) for text in extra}
    out: list[LintFinding] = []
    added: dict[str, list[str]] = {}
    for p in pages:
        if _get(p, "role") != "point":
            continue
        pid = _get(p, "page_id")
        body = "".join(_get(p, "body").split())
        if len(body) > MAX_POINT_BODY and body not in his_words:
            out.append(
                LintFinding(
                    "FAIL",
                    pid,
                    f"內文 {len(body)} 字，最多 {MAX_POINT_BODY} 字，手機上會擠成一團："
                    "拿掉一整句背景，不要把句子改短",
                )
            )
        for sentence in _sentences(_get(p, "body")):
            key = _sentence_key(sentence, guest)
            if not key or key in source:
                continue
            score, near = max(
                ((SequenceMatcher(None, key, k).ratio(), k) for k in source), default=(0.0, "")
            )
            if score >= _SAME_SENTENCE:
                out.append(
                    LintFinding(
                        "FAIL",
                        pid,
                        f"跟貼文的句子不一樣：「{sentence}」。貼文是「{source[near]}」。"
                        "整句照貼文，太長就整句拿掉",
                    )
                )
            else:
                added.setdefault(pid, []).append(sentence)
    level: Literal["FAIL", "WARN"] = "FAIL" if len(added) > 1 else "WARN"
    for pid, sentences in added.items():
        listed = "、".join(f"「{s}」" for s in sentences)
        out.append(
            LintFinding(
                level,
                pid,
                f"貼文裡沒有 {listed}：先找貼文別的地方（多半在開頭介紹來賓那幾段）有沒有寫，"
                "有就用那裡的原句；整篇都沒寫，才可以補，而且只有一張可以",
            )
        )
    return out


def failures(findings: Iterable[LintFinding]) -> list[LintFinding]:
    return [f for f in findings if f.level == "FAIL"]
