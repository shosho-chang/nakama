"""Sanji 建社群活動流程 — 曉宣／修修在 Slack 叫 Sanji 在 fleet.shosho.tw 發一場「待審核」活動。

流程（多輪，flow_name = ``event_draft``）：

1. 觸發：訊息含建活動關鍵字（見 :data:`TRIGGER_KEYWORDS`）→ :func:`start_flow`
2. LLM 把訊息整理成嚴格 JSON（``prompts/sanji/event_parse.md``），程式端再驗一次：
   - 文案（description）必須是使用者原文的子字串（空白正規化後比對）；LLM 改寫了就
     退回使用者原文（去掉觸發那一行），並記 log
   - 封面小標由程式依活動類型定案，不讓 LLM 自由發揮
3. 資料齊了就先產生封面（上傳到網站媒體庫拿預覽連結），再回確認卡；缺必填就只問缺的東西。
   **內容審核在這張確認卡**（2026-11-16 修修裁決：社群上的待審核活動內頁看不到，
   FluentEvent 寫死只顯示已發布貼文）。
4. :func:`continue_flow`：取消 → 結束；確認 → 執行；其他 → 當修改指示，讓 LLM 套用
5. 執行順序：封面（內容沒變就沿用）→ Zoom（線上）→ 發待審核活動。每一步的成果都寫進
   state，失敗時回報哪些完成、哪些失敗，流程保留；再回「確認」會從失敗那步接著做，
   不會重開 Zoom。

邊界：Sanji 只發「待審核」。社群上按 Review → Approve Post 才上線、才通知會員
（FluentCommunity Pro 內建審核；公告信也是核准後才排程寄出）。

執行端（開 Zoom、合成與上傳封面、發活動）在 freedom-fleet repo（ADR-071 分工 B），
透過 :mod:`shared.fleet_events` 呼叫。

state 會被 ConversationStore JSON 序列化 → 只放 str / int / bool / None / list / dict；
時間一律存 ISO 字串，圖片只存 Slack 下載網址，bytes 不進 state。
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import yaml

from gateway.handlers import sanji_calendar as cal
from gateway.handlers import slack_markdown
from gateway.handlers.base import Continuation, HandlerResponse
from shared import fleet_events
from shared.llm import ask
from shared.llm_json import extract_json_object
from shared.log import get_logger
from shared.prompt_loader import load_prompt

logger = get_logger("nakama.gateway.sanji_event")

FLOW_NAME = "event_draft"
TZ = ZoneInfo("Asia/Taipei")
DEFAULT_DURATION_MIN = 120
# 線上活動沒講結束時間／長度 → 預設 1.5 小時（2026-12-03 修修）；實體活動照舊追問
ONLINE_DEFAULT_DURATION_MIN = 90
PARSE_MAX_TOKENS = 2048
_IMAGE_DOWNLOAD_TIMEOUT_S = 30
_STATE_VERSION = 5
# 可以發活動的討論區（2026-12-02 修修：每場活動都要指定 space，不再用單一 env 寫死）
SPACES_PATH = Path(__file__).resolve().parents[2] / "config" / "sanji-event-spaces.yaml"
# FluentEvent 的報名方式（EventRequest::RULES entry_type 必填：rsvp / open / none）。
# 修修 2026-12-02：一律 RSVP（會員按「會去」），不讓發起人選。
ENTRY_TYPE = "rsvp"
# 誰請 Sanji 建活動，社群上就掛誰的名字（2026-11-17：曉宣建的活動作者都顯示 Sanji）。
# 格式「Slack user ID:網站 user id」，逗號分隔，例：U0CFJS8A8K1:92。對不到的人照舊由 Sanji 發。
ENV_AUTHORS = "SANJI_EVENT_AUTHORS"

# ── 觸發 ─────────────────────────────────────────────────────────────────
#
# 刻意保持「單純關鍵字比對」：誤觸的代價很低（Sanji 回確認卡 / 問缺什麼，回「取消」即可），
# 漏觸的代價也低（換個說法再講一次）。不用 LLM 分類，免得一般聊天多打一次模型。
# 「開活動」前面若是「公」（公開活動）不算，避免一般聊天被搶走。
TRIGGER_KEYWORDS = ("建活動", "建立活動", "新增活動", "開活動", "活動草稿", "幫我開一場")
_TRIGGER_RE = re.compile(
    "|".join(r"(?<!公)開活動" if kw == "開活動" else re.escape(kw) for kw in TRIGGER_KEYWORDS),
    re.IGNORECASE,
)

# 回覆詞比對前會去掉頭尾空白與標點、轉小寫
CONFIRM_WORDS = {"確認", "好", "好的", "ok", "okay", "建立", "沒問題", "確定"}
CANCEL_WORDS = {"取消", "算了", "cancel", "不用了"}
# 讀書會沒附書封時，確認前會先問一次；回這些就不放書封照建
NO_BOOK_COVER_WORDS = {"不用書封", "不放書封", "沒有書封", "不要書封", "不需要書封"}
BOOK_COVER_PROMPT = (
    "這場是讀書會，封面還沒有書封（目前右邊會是空的）。\n"
    "把書封圖直接貼在這串，我換好封面再給你看一次；不放書封就回「不用書封」。"
)
# AI 插圖（直播、實體聚會）可以叫 Sanji 重畫（2026-12-03 修修）：
# 「插圖改成 ……」換主題重畫（走模型，見 _resolve_illustration_topic）；
# 回這些詞＝同主題再畫一張（不叫模型）
REDRAW_WORDS = {
    "重畫",
    "重畫插圖",
    "插圖重畫",
    "重畫一張",
    "再畫一張",
    "插圖再畫一張",
    "換一張插圖",
    "插圖換一張",
}
# 修改時模型給了新的插圖主題，這次訊息裡要真的提到插圖／畫才採用
# （沒提就沿用，免得改別的東西時封面被重畫）
_ILLUSTRATION_CUE_RE = re.compile(r"插圖|插畫|主圖|畫")
REDRAW_BOOK_CLUB_REPLY = "讀書會的封面放書封，沒有 AI 插圖。要換書封，直接在這裡貼新的圖。"
_REPLY_STRIP = " \t\r\n。．.！!～~，,、？?…"

# ── 附件圖片（gateway/slack_files.image_attachment_lines 產生的行）──────────
_IMAGE_LINE_RE = re.compile(
    r"^\[附件圖片\]\s+(?P<name>.*?)\s*(?P<url>https?://\S+)\s+(?P<mime>image/\S+)\s*$"
)

_KINDS = ("book_club", "live", "meetup")
# 活動網址（社群貼文＋活動內頁共用）預設「日期＋類型」，修修 2026-11-16 選定
_KIND_SLUGS = {"book_club": "book-club", "live": "live", "meetup": "meetup"}
_SLUG_MAX = 80
# 必填（2026-12-02 修修選「方案 A：範本＋缺了就追問」）。順序＝追問時列出的順序。
# FluentEvent 本身必填 title / start_at / end_at / venue_type / entry_type 與討論區；
# 「實體要有地點」是我們自己加的（FluentEvent 不擋）。
# 2026-12-02 修修：社群貼文（標題、內文、公告信）和活動（名稱、介紹、時間地點）分開填。
_REQUIRED = (
    "space",
    "post_title",
    "announce",
    "post_message",
    "title",
    "start",
    "end",
    "venue",
    "location",
    "description",
)
_MISSING_LABELS = {
    "space": "【社群貼文】發在哪個討論區",
    "post_title": "【社群貼文】貼文標題（也是公告信的主旨）",
    "announce": "【社群貼文】要不要寄公告信給這個討論區的全部成員（回「要」或「不要」）",
    "post_message": "【社群貼文】貼文內文",
    "title": "【活動】活動名稱",
    "start": "【活動】日期和開始時間",
    "end": "【活動】結束時間（或活動長度，例如「兩小時」；線上活動沒講就算 1.5 小時）",
    "venue": "【活動】實體還是線上",
    "location": "【活動】實體活動的地點（場地名稱，有地址一起給）",
    "description": "【活動】活動介紹（放在活動頁上的文字）",
}
# 這四樣都沒有＝還沒給實質內容（只講「建活動」或亂貼）→ 直接回範本
_CONTENT_FIELDS = frozenset({"post_title", "post_message", "title", "description"})
# 給曉宣的範本：只講「建活動」或內容幾乎是空的時，Sanji 直接回這份。
# 括號提示（_TEMPLATE_HINTS）沒改掉就貼回來時會先被拿掉，免得模型把「線上或實體」「要或不要」
# 這種提示當成她選的答案。
EVENT_TEMPLATE = """建活動
【社群貼文】
發在：（討論區名稱）
貼文標題：（也是公告信的主旨）
公告信：（要或不要，一定要選一個）
貼文內文：
（整段貼上，我會一字不改照用）

【活動】
活動名稱：
時間：（例：12/20（六）20:00–22:00；線上沒寫結束就算 1.5 小時）
形式：（線上或實體）
地點：（實體才填，場地＋地址）
活動介紹：
（整段貼上，我會一字不改照用）"""
_TEMPLATE_HINTS = (
    "（討論區名稱）",
    "（也是公告信的主旨）",
    "（例：12/20（六）20:00–22:00；線上沒寫結束就算 1.5 小時）",
    "（例：12/20（六）20:00–22:00）",  # 舊版範本
    "（線上或實體）",
    "（實體才填，場地＋地址）",
    "（要或不要，一定要選一個）",
    "（整段貼上，我會一字不改照用）",
)
# 公告信（FluentCommunity 原生 send_announcement_email）一定要她選（2026-12-02 修修）。
# 只剩這一項沒填時，回一個字「要」「不要」就算答了，不用再叫模型。
ANNOUNCE_YES_WORDS = {"要", "要寄", "寄", "要寄公告信", "寄公告信", "要寄信"}
ANNOUNCE_NO_WORDS = {"不要", "不寄", "不用", "不要寄", "不用寄", "不寄公告信", "不要寄公告信"}
_ANNOUNCE_CUE_RE = re.compile(r"公告|寄|通知信|mail", re.IGNORECASE)
# 範本裡「公告信：」後面沒填（提示被拿掉後只剩欄名）不算有講
_EMPTY_ANNOUNCE_LINE_RE = re.compile(r"^\s*公告信\s*[:：]\s*$", re.MULTILINE)
# 她明講貼文跟活動用同一段（「同活動名稱」「跟活動介紹一樣」「同上」）才准兩邊一樣
_SAME_AS_RE = re.compile(r"同上|同活動|一樣|相同")
_WEEKDAYS = "一二三四五六日"


class EventParseError(RuntimeError):
    """LLM 兩次都沒給出可用的 JSON。"""


# ═════════════════════════════════════════════════════════════════════════
# 小工具
# ═════════════════════════════════════════════════════════════════════════


def _now() -> datetime:
    """現在時間（Asia/Taipei）。獨立成函式方便測試固定日期。"""
    return datetime.now(TZ)


def is_event_request(text: str) -> bool:
    """訊息是不是在叫 Sanji 建活動（關鍵字比對，見 :data:`TRIGGER_KEYWORDS`）。"""
    body, _ = extract_image_lines(text or "")
    return bool(_TRIGGER_RE.search(body))


# Slack 對「透過 AI 工具代發」的訊息會在最後加一行「*Sent using* <工具名>」，
# 不是使用者打的字；留著的話「確認」比對不到、也會混進文案。
_AI_FOOTER_RE = re.compile(r"\s*\*Sent using\*\s+\S[^\n]*\Z")


def strip_ai_footer(text: str) -> str:
    """移除 Slack 代發訊息結尾的「*Sent using* …」那一行。"""
    return _AI_FOOTER_RE.sub("", text or "").rstrip()


def extract_image_lines(text: str) -> tuple[str, dict | None]:
    """把 ``[附件圖片] ...`` 行從文字中拿掉，回 (乾淨文字, 最後一張圖片 or None)。

    多張圖只留最後一張（封面只用得到一張主圖）。
    """
    kept: list[str] = []
    image: dict | None = None
    for line in (text or "").splitlines():
        m = _IMAGE_LINE_RE.match(line.strip())
        if m:
            image = {
                "name": m.group("name").strip() or "image",
                "url": m.group("url"),
                "mimetype": m.group("mime"),
            }
        else:
            kept.append(line)
    return "\n".join(kept).strip(), image


def _normalize_reply(text: str) -> str:
    return (text or "").strip(_REPLY_STRIP).lower()


def strip_template_hints(text: str) -> str:
    """拿掉範本裡沒改掉的括號提示（她直接把範本貼回來、有幾格沒填時）。"""
    for hint in _TEMPLATE_HINTS:
        text = text.replace(hint, "")
    return text


def _strip_trigger_line(text: str) -> str:
    """去掉第一行含觸發關鍵字的那一行（文案 fallback 用）。"""
    lines = (text or "").splitlines()
    for i, line in enumerate(lines):
        if _TRIGGER_RE.search(line):
            return "\n".join(lines[:i] + lines[i + 1 :]).strip()
    return (text or "").strip()


def _collapse_ws(s: str) -> tuple[str, list[int]]:
    """空白正規化：連續空白縮成一個空格、去頭尾。回 (正規化字串, 每個字元在原字串的 index)。"""
    out: list[str] = []
    idx: list[int] = []
    prev_space = True  # 去掉開頭空白
    for i, ch in enumerate(s):
        if ch.isspace():
            if not prev_space:
                out.append(" ")
                idx.append(i)
            prev_space = True
        else:
            out.append(ch)
            idx.append(i)
            prev_space = False
    if out and out[-1] == " ":
        out.pop()
        idx.pop()
    return "".join(out), idx


def find_verbatim_span(candidate: str, source: str) -> str | None:
    """candidate 在空白正規化後若是 source 的子字串，回 source 中對應的**原文片段**
    （保留原本的換行／空白）；否則回 None。"""
    cand_norm, _ = _collapse_ws(candidate or "")
    if not cand_norm:
        return None
    src_norm, idx = _collapse_ws(source or "")
    pos = src_norm.find(cand_norm)
    if pos == -1:
        return None
    start = idx[pos]
    end = idx[pos + len(cand_norm) - 1] + 1
    return source[start:end]


def _parse_dt(value: Any) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TZ)
    return dt.astimezone(TZ)


def _to_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) and value > 0:
        return int(value)
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip()) or None
    return None


def _md(dt: datetime) -> str:
    """6/28（日）"""
    return f"{dt.month}/{dt.day}（{_WEEKDAYS[dt.weekday()]}）"


def _hm(dt: datetime) -> str:
    return dt.strftime("%H:%M")


def format_when(event: dict) -> str:
    """確認卡上的時間：2026/6/28（日）20:00–22:00。"""
    start = _parse_dt(event.get("start"))
    end = _parse_dt(event.get("end"))
    if start is None:
        return "（未定）"
    text = f"{start.year}/{_md(start)} {_hm(start)}"
    if end is not None:
        if end.date() == start.date():
            text += f"–{_hm(end)}"
        else:
            text += f" – {end.year}/{_md(end)} {_hm(end)}"
    return text


def cover_date_label(event: dict) -> str:
    """封面日期列。

    - 線上：``6/28（日）20:00・線上``；直播：``6/28（日）20:00・線上直播``
    - 實體：地點在前 ``台北場・8/9（六）14:00``
    """
    start = _parse_dt(event.get("start"))
    if start is None:
        return ""
    when = f"{_md(start)}{_hm(start)}"
    if event.get("is_online"):
        suffix = "線上直播" if event.get("kind") == "live" else "線上"
        return f"{when}・{suffix}"
    place = (event.get("cover_location_label") or event.get("location") or "").strip()
    return f"{place}・{when}" if place else when


def clean_slug(value: Any) -> str:
    """使用者指定的網址 → 小寫英數與 -；不合格回空字串（改用預設）。"""
    s = re.sub(r"[^a-z0-9]+", "-", str(value or "").strip().lower()).strip("-")
    return s[:_SLUG_MAX].strip("-")


def event_slug(event: dict) -> str:
    """實際要用的網址：使用者指定的優先，否則「YYYY-MM-DD-類型」。日期沒定就回空字串。"""
    custom = clean_slug(event.get("slug"))
    if custom:
        return custom
    start = _parse_dt(event.get("start"))
    if start is None:
        return ""
    return f"{start.strftime('%Y-%m-%d')}-{_KIND_SLUGS.get(event.get('kind'), 'event')}"


def _duration_min(event: dict) -> int:
    start = _parse_dt(event.get("start"))
    end = _parse_dt(event.get("end"))
    if start and end and end > start:
        return int((end - start).total_seconds() // 60)
    return int(event.get("duration_min") or DEFAULT_DURATION_MIN)


# ═════════════════════════════════════════════════════════════════════════
# LLM 解析 + 程式端驗證
# ═════════════════════════════════════════════════════════════════════════


def _ask_json(prompt: str) -> dict:
    """叫 LLM 回 JSON；第一次撈不到就補一句「只回 JSON」再試一次，還是不行就丟錯。"""
    reminder = "\n\n（提醒：只回傳一個 JSON 物件，不要任何其他文字或 code fence。）"
    attempts = [prompt, prompt + reminder]
    last_raw = ""
    for i, p in enumerate(attempts, start=1):
        try:
            last_raw = ask(prompt=p, max_tokens=PARSE_MAX_TOKENS, call_class="interactive")
        except Exception as e:  # provider 錯誤也算一次失敗
            logger.warning(f"event_parse ask failed (attempt {i}): {e}")
            continue
        data = extract_json_object(last_raw or "")
        if data:
            return data
        logger.warning(f"event_parse got non-JSON (attempt {i}): {str(last_raw)[:200]!r}")
    raise EventParseError(f"LLM 沒給出可解析的 JSON：{str(last_raw)[:200]!r}")


def load_spaces(path: Path | None = None) -> list[dict[str, str]]:
    """可以發活動的討論區 ``[{slug, label}]``。每次重讀（改設定檔不用重啟）；讀不到回空清單。"""
    p = path or SPACES_PATH
    try:
        data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as e:
        logger.error(f"event_draft: 讀不到討論區清單 {p}: {e}")
        return []
    out: list[dict[str, str]] = []
    for row in data.get("spaces") or []:
        if not isinstance(row, dict):
            continue
        slug = str(row.get("slug") or "").strip()
        label = str(row.get("label") or "").strip()
        if slug:
            out.append({"slug": slug, "label": label or slug})
    return out


def space_label(slug: str) -> str:
    """slug → 顯示名稱；不在清單裡回空字串。"""
    for row in load_spaces():
        if row["slug"] == slug:
            return row["label"]
    return ""


def _resolve_space(value: Any, spaces: list[dict[str, str]]) -> str:
    """LLM 給的討論區 → 清單裡的 slug。slug 或完整名稱都接受；對不到回空字串。"""
    v = str(value or "").strip()
    if not v:
        return ""
    for row in spaces:
        if v == row["slug"] or v == row["label"]:
            return row["slug"]
    logger.warning(f"event_parse: 討論區不在清單裡：{v!r}")
    return ""


# 「發在 XX」這類指定討論區的說法；後面一小段裡出現討論區名稱的片段才算有講
_SPACE_CUE_RE = re.compile(r"發在|發到|發佈在|發布在|放在|貼在|po\s*在|討論區|space", re.IGNORECASE)
_SPACE_CUE_WINDOW = 20
_SHORT_REPLY_MAX = 20


def _space_stated(row: dict[str, str], sources: list[str], titles: list[str]) -> bool:
    """使用者是不是真的講了這個討論區（2026-12-02 真模型實測：活動名稱有「讀書會」，
    模型就自己挑了船長讀書會）。活動名稱、貼文標題裡的字不算。

    算有講：完整名稱或 slug 出現在訊息裡；「發在／放在…」後面一小段出現名稱的兩字片段；
    或整則是短回覆（回答「發在哪個討論區」）且含名稱的兩字片段。
    """
    label = row["label"]
    chunks = {label[i : i + 2] for i in range(len(label) - 1)} or {label}
    for src in sources:
        text = src
        for t in titles:
            text = text.replace(t, "") if t else text
        if label in text or row["slug"] in text:
            return True
        for m in _SPACE_CUE_RE.finditer(text):
            window = text[m.end() : m.end() + _SPACE_CUE_WINDOW]
            if any(c in window for c in chunks):
                return True
        if len(text.strip()) <= _SHORT_REPLY_MAX and any(c in text for c in chunks):
            return True
    return False


def _copied_without_saying(value: str, other: str, sources: list[str]) -> bool:
    """貼文欄位跟活動欄位一字不差，但她沒說「同上」、原文裡也只出現一次 → 是模型拿活動的來充數。"""
    if not value or value != other:
        return False
    joined = "\n".join(sources)
    return joined.count(value) < 2 and not _SAME_AS_RE.search(joined)


def _spaces_for_prompt(spaces: list[dict[str, str]]) -> str:
    if not spaces:
        return "（清單讀不到；space 一律填空字串）"
    return "\n".join(f"- {row['slug']}：{row['label']}" for row in spaces)


def _build_prompt(user_message: str, current: dict | None) -> str:
    now = _now()
    current_json = "（無）"
    if current:
        visible = {k: v for k, v in current.items() if not k.startswith("_")}
        current_json = json.dumps(visible, ensure_ascii=False, indent=2)
    return load_prompt(
        "sanji",
        "event_parse",
        spaces=_spaces_for_prompt(load_spaces()),
        today=now.strftime("%Y-%m-%d"),
        weekday=f"星期{_WEEKDAYS[now.weekday()]}",
        now_time=now.strftime("%H:%M"),
        current_json=current_json,
        user_message=user_message,
    )


def _resolve_description(
    llm_desc: str,
    sources: list[str],
    *,
    previous: str,
    fallback: str,
) -> tuple[str, bool]:
    """文案逐字守門（活動介紹、貼文內文共用）。回 (最終文案, 是否用了 fallback 整則訊息)。

    LLM 給的文案必須是某則使用者原文的子字串（空白正規化後）；是 → 用原文片段（保留換行）。
    不是 → 有舊文案就保留舊的；沒有就用 fallback（只有「這一項正在被追問、她回了一則訊息」時
    才會給整則回覆，否則是空字串＝繼續追問）。
    """
    llm_desc = (llm_desc or "").strip()
    if not llm_desc:
        return previous, False
    for src in reversed(sources):
        span = find_verbatim_span(llm_desc, src)
        if span is not None:
            return span.strip(), False
    if previous:
        logger.warning("event_parse: LLM 文案不是使用者原文，保留上一版文案")
        return previous, False
    if fallback:
        logger.warning("event_parse: LLM 文案不是使用者原文，改用她這則回覆的全文")
        return fallback, True
    logger.warning("event_parse: LLM 文案不是使用者原文，先留空、追問")
    return "", False


def normalize_event(
    data: dict,
    *,
    sources: list[str],
    previous: dict | None = None,
    fallback_description: str = "",
    fallback_post_message: str = "",
) -> dict:
    """LLM JSON → 驗證過的活動 dict（JSON-safe）。"""
    previous = previous or {}
    title = str(data.get("title") or "").strip()
    if title and not any(find_verbatim_span(title, s) for s in sources):
        logger.warning(f"event_parse: 活動名稱不在使用者原文中：{title!r}")
    post_title = str(data.get("post_title") or "").strip() or str(previous.get("post_title") or "")
    if post_title and not any(find_verbatim_span(post_title, s) for s in sources):
        logger.warning(f"event_parse: 貼文標題不在使用者原文中：{post_title!r}")
    prev_post_title = str(previous.get("post_title") or "")
    if post_title != prev_post_title and _copied_without_saying(post_title, title, sources):
        logger.warning("event_parse: 貼文標題是模型拿活動名稱填的，不採用")
        post_title = prev_post_title

    description, desc_fallback = _resolve_description(
        str(data.get("description") or ""),
        sources,
        previous=str(previous.get("description") or ""),
        fallback=fallback_description,
    )
    post_message, post_fallback = _resolve_description(
        str(data.get("post_message") or ""),
        sources,
        previous=str(previous.get("post_message") or ""),
        fallback=fallback_post_message,
    )
    prev_post_message = str(previous.get("post_message") or "")
    if post_message != prev_post_message and _copied_without_saying(
        post_message, description, sources
    ):
        logger.warning("event_parse: 貼文內文是模型拿活動介紹填的，不採用")
        post_message, post_fallback = prev_post_message, False

    # 討論區、實體／線上：使用者沒明講就不猜（2026-12-02）。
    # 修改模式下 LLM 把已定的值弄丟時，沿用上一版（確認卡會再給使用者看一次）。
    spaces = load_spaces()
    prev_space = str(previous.get("space") or "")
    space = _resolve_space(data.get("space"), spaces)
    if space and space != prev_space:
        row = next(r for r in spaces if r["slug"] == space)
        if not _space_stated(row, sources, [title, post_title]):
            logger.warning(f"event_parse: 使用者沒講討論區，模型自己挑了 {space!r}，不採用")
            space = ""
    space = space or prev_space

    # 公告信：她沒明講就是 None（追問），不採用模型預設的 false。
    # 模型給的值跟上一版不同時，這次訊息裡要真的提到公告信／寄信才算數。
    prev_announce = previous.get("send_announcement_email")
    prev_announce = prev_announce if isinstance(prev_announce, bool) else None
    raw_announce = data.get("send_announcement_email")
    announce: bool | None = prev_announce
    if isinstance(raw_announce, bool) and raw_announce != prev_announce:
        latest = _EMPTY_ANNOUNCE_LINE_RE.sub("", sources[-1] if sources else "")
        for text in (description, post_message, post_title):  # 文案裡的「寄」「mail」不算
            latest = latest.replace(text, "") if text else latest
        if _ANNOUNCE_CUE_RE.search(latest):
            announce = raw_announce
        else:
            logger.warning(f"event_parse: 使用者沒講公告信，模型自己填了 {raw_announce!r}，不採用")

    raw_online = data.get("is_online")
    if isinstance(raw_online, bool):
        is_online: bool | None = raw_online
    elif isinstance(previous.get("is_online"), bool):
        is_online = previous["is_online"]
    else:
        is_online = None

    kind = data.get("kind") if data.get("kind") in _KINDS else None
    if kind is None:
        kind = "meetup" if is_online is False else "live"

    start = _parse_dt(data.get("start"))
    end = _parse_dt(data.get("end"))
    duration = _to_int(data.get("duration_min"))
    if duration is None and not (start and end and end > start):
        # 只改日期／開始時間（「改到 12/5」）：沿用上一版的活動長度，結束時間跟著移
        duration = _to_int(previous.get("duration_min"))
    if start is not None and end is not None and end > start:
        duration = int((end - start).total_seconds() // 60)
    elif start is not None and duration is not None and duration > 0:
        end = start + timedelta(minutes=duration)
    else:
        end = None  # 沒給結束時間也沒給長度 → 追問，不自己抓（FluentEvent 必填 end_at）
        if start is None:
            duration = None

    # 線上活動沒講長度 → 預設 1.5 小時。記住「這是預設的」：之後改成實體（或形式還沒定）
    # 就收回、照樣追問結束時間；模型在修改模式把同一個長度抄回來不算她講的。
    prev_duration = _to_int(previous.get("duration_min"))
    duration_defaulted = bool(previous.get("duration_defaulted")) and duration == prev_duration
    if duration_defaulted and is_online is not True:
        end, duration, duration_defaulted = None, None, False
    if start is not None and end is None and is_online is True:
        duration = ONLINE_DEFAULT_DURATION_MIN
        end = start + timedelta(minutes=duration)
        duration_defaulted = True

    eyebrow_llm = str(data.get("cover_eyebrow") or "").strip()
    if kind == "book_club":
        eyebrow = "Captain's Book Club"
    elif kind == "meetup":
        eyebrow = "Fleet Meetup"
    else:
        eyebrow = eyebrow_llm if eyebrow_llm.startswith("Live Room") else "Live Room"

    lines = [str(x).strip() for x in (data.get("cover_headline_lines") or []) if str(x).strip()]
    if not lines and title:
        lines = [title]
    lines = lines[:2]
    for line in lines:
        if len(line) > 7:
            logger.warning(f"event_parse: 封面大字超過 7 字：{line!r}")

    event = {
        "title": title,
        "space": space,
        "description": description,
        "start": start.isoformat() if start else None,
        "end": end.isoformat() if end else None,
        "duration_min": duration,
        "duration_defaulted": duration_defaulted,
        "kind": kind,
        "is_online": is_online,
        "location": "" if is_online else str(data.get("location") or "").strip(),
        "address": "" if is_online else str(data.get("address") or "").strip(),
        "cover_location_label": ""
        if is_online
        else str(data.get("cover_location_label") or "").strip(),
        "cover_eyebrow": eyebrow,
        "cover_headline_lines": lines,
        "illustration_topic": _resolve_illustration_topic(
            data, previous, kind, sources, [title, post_title, description, post_message]
        ),
        # 「重畫插圖」的次數：進封面快取鍵，同主題也會重畫
        "illustration_round": _to_int(previous.get("illustration_round")) or 0,
        "send_announcement_email": announce,
        # 只存使用者「明確指定」的網址；空字串＝用預設（日期＋類型，改日期會跟著變）
        "slug": clean_slug(data.get("slug")),
        "post_title": post_title,
        "post_message": post_message,
        "description_fallback": desc_fallback,
        "post_message_fallback": post_fallback,
    }
    event["missing"] = compute_missing(event)
    return event


def _resolve_illustration_topic(
    data: dict, previous: dict, kind: str, sources: list[str], copy: list[str]
) -> str:
    """AI 插圖主題（英文場景）。讀書會沒有插圖。

    已經有主題時，模型給的新主題要這次訊息真的提到插圖／畫才採用（文案裡的字不算）；
    否則沿用上一版——改時間、改討論區時，模型重寫一句意思差不多的英文也不會害封面重畫。
    """
    if kind == "book_club":
        return ""
    topic = str(data.get("illustration_topic") or "").strip()
    prev = str(previous.get("illustration_topic") or "").strip()
    if not prev or topic == prev:
        return topic or prev
    latest = sources[-1] if sources else ""
    for text in copy:
        latest = latest.replace(text, "") if text else latest
    if topic and _ILLUSTRATION_CUE_RE.search(latest):
        return topic
    logger.warning(f"event_parse: 使用者沒講要換插圖，模型改了插圖主題 {topic!r}，不採用")
    return prev


def compute_missing(event: dict) -> list[str]:
    """缺哪些必填，只看欄位值（不信 LLM 自己報的 missing）。順序照 :data:`_REQUIRED`。"""
    missing: set[str] = set()
    if not str(event.get("title") or "").strip():
        missing.add("title")
    slug = str(event.get("space") or "")
    if not slug or slug not in {row["slug"] for row in load_spaces()}:
        missing.add("space")
    start = _parse_dt(event.get("start"))
    end = _parse_dt(event.get("end"))
    if start is None:
        missing.add("start")
    elif end is None or end <= start:
        missing.add("end")
    if not isinstance(event.get("is_online"), bool):
        missing.add("venue")
    elif event["is_online"] is False and not str(event.get("location") or "").strip():
        missing.add("location")
    if not isinstance(event.get("send_announcement_email"), bool):
        missing.add("announce")
    if not str(event.get("description") or "").strip():
        missing.add("description")
    if not str(event.get("post_title") or "").strip():
        missing.add("post_title")
    if not str(event.get("post_message") or "").strip():
        missing.add("post_message")
    return [m for m in _REQUIRED if m in missing]


def parse_event(text: str) -> dict:
    """第一次解析：使用者原始訊息（已去掉圖片行）→ 活動 dict。"""
    data = _ask_json(_build_prompt(text, None))
    return normalize_event(data, sources=[text])


def revise_event(current: dict, instruction: str, sources: list[str]) -> dict:
    """修改：LLM 把修改指示套到目前的活動 JSON 上，再跑一次同樣的驗證。

    文案守門：新文案必須出自任一則使用者訊息；不是 → 保留舊文案。舊文案是空的、而且兩段文字
    （活動介紹、貼文內文）只缺這一段時，才把這則回覆的全文當成它（她就是在回答這一項）。
    """
    hidden = {"missing", "description_fallback", "post_message_fallback", "duration_defaulted"}
    llm_view = {k: v for k, v in current.items() if k not in hidden}
    data = _ask_json(_build_prompt(instruction, llm_view))
    missing = set(current.get("missing") or compute_missing(current))
    reply = instruction.strip()
    only_desc = "description" in missing and "post_message" not in missing
    only_post = "post_message" in missing and "description" not in missing
    return normalize_event(
        data,
        sources=sources,
        previous=current,
        fallback_description=reply if only_desc else "",
        fallback_post_message=reply if only_post else "",
    )


# ═════════════════════════════════════════════════════════════════════════
# 確認卡
# ═════════════════════════════════════════════════════════════════════════


def _author_id(user_id: str) -> int:
    """Slack 使用者對應的網站帳號；沒設定或對不到回 0（由 Sanji 發）。"""
    for pair in os.environ.get(ENV_AUTHORS, "").split(","):
        slack_id, _, wp_id = pair.strip().partition(":")
        if slack_id.strip() == user_id and wp_id.strip().isdigit():
            return int(wp_id.strip())
    return 0


def _needs_book_cover(state: dict) -> bool:
    """讀書會、沒附書封、也還沒說「不用書封」→ 確認前要先問。"""
    return (
        state["event"].get("kind") == "book_club"
        and not state.get("image")
        and not state.get("no_book_cover")
    )


def _cover_image_plan(event: dict, image: dict | None, no_book_cover: bool = False) -> str:
    if image:
        what = "書封" if event.get("kind") == "book_club" else "圖片"
        return f"用你附的{what}（{image.get('name') or 'image'}）"
    if event.get("kind") != "book_club":
        topic = event.get("illustration_topic") or "依活動主題"
        return (
            f"AI 生成插畫（場景：{topic}）"
            "；想換主題就說「插圖改成 ……」，同主題再畫一張回「重畫插圖」"
        )
    if no_book_cover:
        return "不放書封（你說不用）"
    return "⚠️ 還沒有書封：把書封圖直接貼在這串；不放書封就回「不用書封」"


def build_template_prompt() -> str:
    """只講「建活動」或內容幾乎是空的：直接給範本。"""
    return (
        "好，照這個格式填好貼在這串給我（複製整段改掉內容就好）：\n\n"
        f"{EVENT_TEMPLATE}\n\n"
        f"可以發的討論區：{_space_choices()}\n"
        "不做了就回「取消」。"
    )


def _space_choices() -> str:
    labels = [row["label"] for row in load_spaces()]
    if not labels:
        return "（清單讀不到，請修修檢查 config/sanji-event-spaces.yaml）"
    return "、".join(labels)


def build_missing_prompt(event: dict) -> str:
    missing = event.get("missing") or []
    if _CONTENT_FIELDS <= set(missing):
        return build_template_prompt()
    items = [f"・{_MISSING_LABELS[m]}" for m in missing]
    lines = ["要建活動，我這邊還缺這幾樣：", *items]
    if "space" in missing:
        lines += ["", f"可以發的討論區：{_space_choices()}"]
    lines += ["", "直接在這串回我就好；不做了就回「取消」。"]
    return "\n".join(lines)


def build_card(state: dict) -> str:
    """確認卡（純文字）。缺必填時只問缺的東西。內容審核就在這張卡上。"""
    event = state["event"]
    if event.get("missing"):
        return build_missing_prompt(event)

    when = format_when(event)

    if event.get("is_online"):
        where = "線上（確認後我會開一個 Zoom 會議）"
    else:
        where = f"實體・{event.get('location')}"
        if event.get("address"):
            where += f"（{event['address']}）"

    entry = "RSVP（會員按「會去」）"
    if event.get("is_online"):
        entry += "，按了才看得到會議連結"

    space_name = space_label(event.get("space") or "") or event.get("space") or ""
    announce = (
        "要寄，寄給這個 space 的全部成員（社群上核准後約 5 分鐘寄出；要改就說「不寄公告信」）"
        if event.get("send_announcement_email")
        else "不寄（要改就說「要寄公告信」）"
    )
    headline = " / ".join(event.get("cover_headline_lines") or []) or "（無）"
    image = state.get("image")
    progress = state.get("progress") or {}
    cover = progress.get("cover") or {}
    cover_fresh = cover.get("key") == _cover_key(event, image)
    lines = [
        "收到，活動內容我整理好了，先對一下（社群上看不到待審核活動的內頁，內容請在這裡確認）：",
        "",
        "【社群貼文】",
        f"發在：{space_name}",
        f"貼文標題：{event.get('post_title')}",
        f"公告信：{announce}",
        "貼文內文（照你的原文，一字不改）：",
    ]
    if event.get("post_message_fallback"):
        lines.append("（我直接放你那則回覆的全文，範圍不對的話直接貼正確的貼文內文給我）")
    lines += [
        event.get("post_message") or "",
        "",
        "【活動】",
        f"活動名稱：{event.get('title')}",
        f"時間：{when}"
        + (
            "（線上沒講結束時間，先抓 1.5 小時；不對就說幾點結束）"
            if event.get("duration_defaulted")
            else ""
        ),
        f"形式：{where}",
        f"報名：{entry}",
        f"網址：{event_slug(event)}（要改就說「網址改成 xxx」，只能用英數和 -）",
        "封面：",
        f"・小標：{event.get('cover_eyebrow')}",
        f"・大字：{headline}",
        f"・日期列：{cover_date_label(event)}",
        f"・主圖：{_cover_image_plan(event, image, bool(state.get('no_book_cover')))}",
    ]
    if cover_fresh and cover.get("url"):
        lines.append(f"・預覽：{cover['url']}")
    elif state.get("cover_error"):
        lines.append(f"・預覽：這次沒產生成功（{state['cover_error']}），確認時我會再試一次")
    if cover_fresh and cover.get("note"):
        lines.append(f"・備註：{cover['note']}")
    lines += cal.card_lines(state.get("calendar"), state.get("force_calendar", False))

    zoom = progress.get("zoom")
    if zoom and zoom.get("key") != _zoom_key(event):
        lines += [
            "",
            f"注意：Zoom 會議之前已經用舊的設定開好了（{zoom.get('join_url')}），"
            "我不會再開一個；時間或名稱改了的話，記得到 Zoom 後台手動調整。",
        ]

    lines += ["", "活動介紹（照你的原文，一字不改）："]
    if event.get("description_fallback"):
        lines.append("（我直接放你那則回覆的全文，範圍不對的話直接貼正確的活動介紹給我）")
    lines += [
        event.get("description") or "",
        "",
        "沒問題就回「確認」，我會發到社群，狀態是「待審核」：會員看不到，"
        "要到社群上按 Review → Approve Post 才會上線、通知會員。",
        "要改就直接說，例如「時間改成 8 點」；不做了就回「取消」。",
    ]
    return "\n".join(lines)


def _respond(state: dict, text: str) -> HandlerResponse:
    return HandlerResponse(text=text, continuation=Continuation(flow_name=FLOW_NAME, state=state))


def _card_response(state: dict, user_id: str) -> HandlerResponse:
    """資料齊了就先備好封面預覽，再出確認卡。"""
    state.pop("cover_error", None)
    if not state["event"].get("missing"):
        try:
            _ensure_cover(state, user_id)
        except Exception as e:  # 預覽失敗不擋確認卡；確認時會再試
            logger.warning(f"event_draft: cover preview failed user={user_id}: {e}")
            state["cover_error"] = str(e)[:200]
    # 跟 Nami 同一套：先查修修的 Google 行事曆有沒有衝突（2026-11-16 修修要求）
    span = None if state["event"].get("missing") else _event_span(state["event"])
    state["calendar"] = cal.check(*span) if span else None
    return _respond(state, build_card(state))


def _event_span(event: dict) -> tuple[datetime, datetime] | None:
    start = _parse_dt(event.get("start"))
    if start is None:
        return None
    end = _parse_dt(event.get("end")) or start + timedelta(minutes=_duration_min(event))
    return start, end


# ═════════════════════════════════════════════════════════════════════════
# 流程入口
# ═════════════════════════════════════════════════════════════════════════


def start_flow(text: str, user_id: str) -> HandlerResponse:
    """handle() 偵測到建活動請求時呼叫。"""
    body, image = extract_image_lines(text)
    body = strip_template_hints(strip_ai_footer(body))
    if not _strip_trigger_line(body):
        # 只講「建活動」：不用叫模型，直接給範本；她填好貼回這串就接著整理
        event = normalize_event({}, sources=[body])
    else:
        try:
            event = parse_event(body)
        except EventParseError as e:
            logger.error(f"event_draft start: parse failed user={user_id}: {e}")
            return HandlerResponse(
                text="抱歉，這則活動資訊我沒整理成功。可以再傳一次嗎？"
                "最好照這個格式寫在同一則訊息裡：\n\n" + EVENT_TEMPLATE
            )
    state = {
        "version": _STATE_VERSION,
        "event": event,
        "sources": [body],
        "image": image,
        "progress": {},
    }
    logger.info(
        f"event_draft start: user={user_id} title={event.get('title')!r} "
        f"missing={event.get('missing')} image={'yes' if image else 'no'}"
    )
    return _card_response(state, user_id)


def continue_flow(state: dict, text: str, user_id: str) -> HandlerResponse:
    """thread 裡的後續訊息：取消 / 確認 / 修改。"""
    state = json.loads(json.dumps(state))  # 不就地改 store 傳進來的 dict
    state.setdefault("progress", {})
    state.setdefault("sources", [])
    # 必填每次重算：舊版 state（v2 沒有 space／實體線上可能是猜的）也要被追問
    state["event"].setdefault("space", "")
    old_version = int(state.get("version") or 0)
    if old_version < 4 and state["event"].get("send_announcement_email") is not True:
        # v4 前沒講公告信會被當成「不寄」；舊進度一律重問一次（講了要寄的才會是 True）
        state["event"]["send_announcement_email"] = None
    if old_version < 5:
        # v5 前貼文標題＝活動名稱、貼文內文＝活動文案；舊進度照舊帶過來，確認卡上看得到可改
        state["event"].setdefault("post_title", state["event"].get("title") or "")
        state["event"].setdefault("post_message", state["event"].get("description") or "")
    state["version"] = _STATE_VERSION
    state["event"]["missing"] = compute_missing(state["event"])
    body, new_image = extract_image_lines(text)
    body = strip_template_hints(strip_ai_footer(body))
    if new_image:
        state["image"] = new_image

    reply = _normalize_reply(body)
    if reply in CANCEL_WORDS:
        logger.info(f"event_draft cancelled: user={user_id}")
        zoom = state["progress"].get("zoom")
        extra = (
            f"\n提醒：Zoom 會議之前已經開好了（{zoom.get('join_url')}），"
            "不用的話記得到 Zoom 後台刪掉。"
            if zoom
            else ""
        )
        return HandlerResponse(text="好，這場活動先不建了。" + extra)

    if not body:  # 只補一張圖（沒打字）→ 換圖後重出確認卡
        return _card_response(state, user_id)

    if reply in NO_BOOK_COVER_WORDS:
        state["no_book_cover"] = True
        return _card_response(state, user_id)

    if reply in REDRAW_WORDS:
        if state["event"].get("kind") == "book_club":
            return _respond(state, REDRAW_BOOK_CLUB_REPLY)
        # 同主題再畫一張：次數 +1 讓封面快取失效；要 AI 插圖就不用她附的圖
        state["event"]["illustration_round"] = (
            _to_int(state["event"].get("illustration_round")) or 0
        ) + 1
        state.pop("image", None)
        return _card_response(state, user_id)

    if reply in cal.FORCE_WORDS and not state["event"].get("missing"):
        state["force_calendar"] = True
        if _needs_book_cover(state):
            return _respond(state, BOOK_COVER_PROMPT)
        return execute(state, user_id)

    if reply in CONFIRM_WORDS:
        if state["event"].get("missing"):
            return _respond(state, build_missing_prompt(state["event"]))
        if _needs_book_cover(state):
            return _respond(state, BOOK_COVER_PROMPT)
        if cal.blocked(state.get("calendar"), state.get("force_calendar", False)):
            return _respond(
                state,
                "這個時段修修的 Google 行事曆已經有行程，我先不建。\n"
                + "\n".join(cal.card_lines(state["calendar"], False)),
            )
        return execute(state, user_id)

    if state["event"]["missing"] == ["announce"] and reply in (
        ANNOUNCE_YES_WORDS | ANNOUNCE_NO_WORDS
    ):
        # 只差公告信、回一個「要／不要」：直接記下，不叫模型
        state["sources"].append(body)
        state["event"]["send_announcement_email"] = reply in ANNOUNCE_YES_WORDS
        state["event"]["missing"] = compute_missing(state["event"])
        return _card_response(state, user_id)

    state["sources"].append(body)
    try:
        if _CONTENT_FIELDS <= set(state["event"]["missing"]):
            # 還沒有實質內容（例如先拿範本、這則才是填好的範本）→ 當第一次整理
            state["event"] = normalize_event(
                _ask_json(_build_prompt(body, None)),
                sources=state["sources"],
                previous=state["event"],
            )
        else:
            old_topic = state["event"].get("illustration_topic")
            state["event"] = revise_event(state["event"], body, state["sources"])
            new_topic = state["event"].get("illustration_topic")
            if old_topic and new_topic and new_topic != old_topic:
                # 她叫 Sanji 換插圖主題 → 封面改用 AI 插圖，不再用她之前附的圖
                state.pop("image", None)
    except EventParseError as e:
        logger.error(f"event_draft revise failed user={user_id}: {e}")
        return _respond(
            state,
            "抱歉，這個修改我沒看懂。可以換個說法再講一次嗎？"
            "（例如「時間改成 8 點」「地點改成台北」）不做了就回「取消」。",
        )
    state["force_calendar"] = False  # 改了內容要重新看衝突
    return _card_response(state, user_id)


# ═════════════════════════════════════════════════════════════════════════
# 執行
# ═════════════════════════════════════════════════════════════════════════


def _zoom_key(event: dict) -> str:
    return f"{event.get('title')}|{event.get('start')}|{_duration_min(event)}"


def _cover_key(event: dict, image: dict | None) -> str:
    payload = json.dumps(
        [
            event.get("kind"),
            event.get("is_online"),  # 膠囊 icon（攝影機／地圖針）
            event.get("cover_eyebrow"),
            event.get("cover_headline_lines"),
            cover_date_label(event),
            event.get("illustration_topic"),
            event.get("illustration_round") or 0,  # 「重畫插圖」：同主題也要重畫
            (image or {}).get("url"),
        ],
        ensure_ascii=False,
    )
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()


def _download_image(url: str) -> bytes:
    """用 Sanji bot token 下載 Slack 附圖；拿到 HTML（缺 files:read scope 時 Slack 回登入頁）
    或非圖片內容就丟錯。"""
    token = os.environ.get("SANJI_SLACK_BOT_TOKEN", "").strip()
    if not token:
        raise RuntimeError("沒有 SANJI_SLACK_BOT_TOKEN")
    resp = httpx.get(
        url,
        headers={"Authorization": f"Bearer {token}"},
        follow_redirects=True,
        timeout=_IMAGE_DOWNLOAD_TIMEOUT_S,
    )
    resp.raise_for_status()
    ctype = (resp.headers.get("content-type") or "").lower()
    data = resp.content or b""
    if "text/html" in ctype or data[:64].lstrip().lower().startswith((b"<!doctype", b"<html")):
        raise RuntimeError("Slack 回了 HTML 而不是圖片（可能缺 files:read 權限）")
    if not data:
        raise RuntimeError("下載到空檔案")
    return data


def _cover_payload(event: dict, image: dict | None) -> tuple[dict, str]:
    """組 freedom-fleet ``cover`` 指令的輸入。回 (payload, 給使用者的備註)。

    使用者附圖由這裡下載（要用 Sanji 的 Slack token）；AI 插畫交給 freedom-fleet 生。
    """
    start = _parse_dt(event.get("start"))
    payload: dict[str, Any] = {
        "eyebrow": event["cover_eyebrow"],
        "headline_lines": list(event["cover_headline_lines"]),
        "date_label": cover_date_label(event),
        "filename": f"sanji-cover-{start.strftime('%Y%m%d') if start else 'event'}.jpg",
        "main_kind": "none",
        # 封面配色（讀書會米色／直播天空＋綠點／實體聚會深藍）與膠囊 icon（線上／實體）；
        # 舊版 freedom-fleet 不認得這兩欄會直接忽略，照原本天空樣式出圖
        "kind": event.get("kind"),
        "is_online": event.get("is_online"),
    }
    note = ""
    is_book = event.get("kind") == "book_club"
    if image and image.get("url"):
        try:
            data = _download_image(image["url"])
            payload["main_kind"] = "book" if is_book else "illustration"
            payload["main_image_b64"] = base64.b64encode(data).decode("ascii")
            return payload, ""
        except Exception as e:
            logger.warning(f"event_draft: 附圖下載失敗 {image.get('name')}: {e}")
            note = "你附的圖片我下載不到（Slack app 可能缺 files:read 權限），封面先不放這張圖。"
    if not is_book:
        payload["main_kind"] = "illustration"
        payload["illustration_topic"] = event.get("illustration_topic") or event.get("title") or ""
    return payload, note


def _ensure_cover(state: dict, user_id: str) -> dict:
    """封面內容沒變就沿用；變了（或還沒有）就請 freedom-fleet 重新合成並上傳。"""
    event = state["event"]
    image = state.get("image")
    progress = state.setdefault("progress", {})
    key = _cover_key(event, image)
    cover = progress.get("cover")
    if cover and cover.get("key") == key:
        return cover
    payload, note = _cover_payload(event, image)
    out = fleet_events.run("cover", payload)
    note = " ".join(x for x in (note, str(out.get("note") or "")) if x)
    cover = {"id": int(out["media_id"]), "url": str(out["url"]), "key": key, "note": note}
    progress["cover"] = cover
    logger.info(f"event_draft: cover uploaded id={cover['id']} user={user_id}")
    return cover


def _local(dt: datetime) -> str:
    """FluentEvent EventRequest 的時間格式：當地時間 ``Y-m-d H:i:s``。"""
    return dt.astimezone(TZ).strftime("%Y-%m-%d %H:%M:%S")


def _post_payload(state: dict, space: str, user_id: str = "") -> dict:
    event = state["event"]
    progress = state["progress"]
    start = _parse_dt(event["start"])
    end = _parse_dt(event.get("end")) or start + timedelta(minutes=_duration_min(event))
    fe: dict[str, Any] = {
        "title": slack_markdown.emojize(event["title"]),
        # Slack 的表情代碼、<網址|文字>、*粗體* 網站看不懂，送出前轉成 Markdown
        "description_md": slack_markdown.to_markdown(event["description"]),
        "start_at": _local(start),
        "end_at": _local(end),
        "timezone": "Asia/Taipei",
        "cover_url": progress["cover"]["url"],
        "entry_type": ENTRY_TYPE,
        "show_guest_count": "yes",
    }
    if event.get("is_online"):
        fe["venue_type"] = "online"
        fe["online_meeting_url"] = (progress.get("zoom") or {}).get("join_url", "")
    else:
        fe["venue_type"] = "offline"
        fe["venue"] = event.get("location", "")
        fe["address"] = event.get("address", "")
    payload: dict[str, Any] = {
        "space": space,
        "slug": event_slug(event),
        # 社群貼文和活動分開填（2026-12-02）：貼文標題也是公告信主旨
        "post_title": slack_markdown.emojize(event["post_title"]),
        "message": slack_markdown.to_markdown(event["post_message"]),
        "send_announcement_email": bool(event.get("send_announcement_email")),
        "event": fe,
    }
    author = _author_id(user_id)
    if author:
        payload["author_id"] = author  # 社群上掛發起人的名字（建立仍由 Sanji 代勞）
    return payload


def _success_text(state: dict, created: dict) -> str:
    progress = state["progress"]
    cover = progress.get("cover") or {}
    zoom = progress.get("zoom")
    event = state["event"]
    lines = [
        f"活動「{event.get('title')}」已經發到社群，狀態是「待審核」（會員還看不到）。",
        "",
        f"・待審核貼文：{created.get('permalink') or '（站上沒回連結，請到 space 動態找）'}",
        f"・封面圖：{cover.get('url') or '（無）'}",
    ]
    if zoom:
        lines.append(f"・Zoom 會議連結：{zoom.get('join_url')}")
    if created.get("author_note"):
        note = created["author_note"]
        lines.append(f"・發文者：這次還是 Sanji，沒改成你的帳號（網站回：{note}）")
    if cover.get("note"):
        lines += ["", cover["note"]]
    lines += [
        "",
        "下一步：到社群打開這篇，按 Review → Approve Post，活動才會上線、通知會員。",
    ]
    if event.get("send_announcement_email"):
        lines.append("公告信會在核准後約 5 分鐘寄給這個 space 的全部成員。")
    added = progress.get("calendar") or {}
    if added.get("ok"):
        lines.append("已寫進修修的 Google 行事曆。")
    elif added:
        lines.append(f"行事曆沒寫進去（{added.get('error')}），請手動加。")
    return "\n".join(lines)


def _failure_text(state: dict, step: str, err: Exception) -> str:
    progress = state["progress"]
    done: list[str] = []
    if progress.get("cover"):
        done.append(f"・封面已經上傳：{progress['cover'].get('url')}")
    if progress.get("zoom"):
        done.append(f"・Zoom 會議已經開好：{progress['zoom'].get('join_url')}")
    lines = [f"活動還沒發出去，卡在「{step}」這一步：{err}"]
    if done:
        lines += ["", "已經完成的部分（不會重做）：", *done]
    lines += [
        "",
        "處理好之後回「確認」，我會從失敗的那一步接著做；不做了就回「取消」。",
    ]
    return "\n".join(lines)


def execute(state: dict, user_id: str) -> HandlerResponse:
    """依序執行：封面 → Zoom（線上）→ 發待審核活動。每步成果寫回 state。"""
    event = state["event"]
    progress = state.setdefault("progress", {})
    # 最後一道保險：必填沒齊（例如討論區清單改了、原本選的 space 被拿掉）就不建
    event["missing"] = compute_missing(event)
    if event["missing"]:
        return _respond(state, build_missing_prompt(event))
    space = event["space"]
    space_name = space_label(space) or space

    step = "準備"
    try:
        step = "產生封面"
        _ensure_cover(state, user_id)

        if event.get("is_online") and not progress.get("zoom"):
            step = "開 Zoom 會議"
            start = _parse_dt(event["start"])
            out = fleet_events.run(
                "zoom",
                {
                    "title": event["title"],
                    "start": start.isoformat(),
                    "duration_min": _duration_min(event),
                },
            )
            progress["zoom"] = {
                "id": out["id"],
                "join_url": out["join_url"],
                "key": _zoom_key(event),
            }
            logger.info(f"event_draft: zoom created id={out['id']} user={user_id}")

        step = "發待審核活動"
        created = fleet_events.run("post", _post_payload(state, space, user_id))
        logger.info(
            f"event_draft: pending event feed={created.get('feed_id')} "
            f"event={created.get('event_id')} space={space} user={user_id}"
        )
    except Exception as e:
        logger.error(f"event_draft execute failed at {step!r} user={user_id}: {e}", exc_info=True)
        text = _failure_text(state, step, e)
        if getattr(e, "maybe_done", False):
            # 逾時／5xx／回應異常：站上可能已經建了，盲目重試會變成兩篇（或兩場 Zoom）
            text += (
                "\n\n⚠️ 這種錯誤有可能是其實已經做完、只是回應出問題。"
                f"回「確認」之前，請先到社群「{space_name}」看有沒有這篇待審核貼文"
                "（或到 Zoom 後台看有沒有這場會議），有的話就不要再確認，避免重複。"
            )
        return _respond(state, text)

    # 寫進修修的 Google 行事曆（失敗不擋，成功訊息裡提醒手動加）
    span = _event_span(event)
    if span:
        desc = [f"社群貼文（待審核）：{created.get('permalink') or ''}"]
        if progress.get("zoom"):
            desc.append(f"Zoom：{progress['zoom']['join_url']}")
        progress["calendar"] = cal.add(
            title=event["title"],
            start=span[0],
            end=span[1],
            description="\n".join(desc) + "\n（Sanji 建的社群活動）",
            key=f"sanji-event-{created.get('feed_id')}",
        )
    return HandlerResponse(text=_success_text(state, created))
