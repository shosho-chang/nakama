"""完整節目（podcast full episode）標題的形狀規則——長度與引號。

依據是修修**實際上架**的完整節目標題（`scripts/youtube_recent_titles.py`，2026-12-04 讀）：
ft. 之前 17–40 字，多數 29–36 字；最多一組「」。

- 2026-11-27 20261118 楊智鈞：Top 5 都在 40–50 字、塞兩三組整句引號，
  「完整標題都太長了，不夠簡單吸睛」。他選的定稿是 ft. 前 25 字、沒有引號。
- 當時記憶寫成「ft. 前 15–28 字」，但頻道上他自己定稿的標題有一半超過 28 字
  （例：「知道該做長期的事，為什麼撐不過三天？腦科學家：你的大腦已經被餵成只吃短的」36 字），
  28 是那一次的觀察，不是他的上限。這裡只擋他從來沒上架過的形狀：超過 40 字、兩組以上引號。

標題好不好看的是內容（有沒有講到觀眾自己），不是字數；這支只負責把明顯過長的擋下來。
`lint_titles.py --full` 與 `emit_packages.py`（cut_id=full）共用。

只管完整節目：長精華的標題他會補成「hook ＋ 第二個承諾」，另有規則，不套這條。
"""

from __future__ import annotations

import re

FULL_TITLE_MAX_CHARS = 40
FULL_TITLE_MAX_QUOTE_PAIRS = 1

_FT_SPLIT = re.compile(r"\s*\bft\.", re.IGNORECASE)


def headline(text: str) -> str:
    """`ft.` 之前那段——來賓名不算進長度。"""
    return _FT_SPLIT.split(text.strip(), maxsplit=1)[0].strip()


def full_title_problems(text: str) -> list[str]:
    """回傳完整節目標題違反形狀規則的地方；空 list 代表通過。"""
    head = headline(text)
    problems: list[str] = []
    if len(head) > FULL_TITLE_MAX_CHARS:
        problems.append(f"ft. 前 {len(head)} 字 > {FULL_TITLE_MAX_CHARS}（完整節目標題太長）")
    quotes = head.count("「")
    if quotes > FULL_TITLE_MAX_QUOTE_PAIRS:
        problems.append(f"{quotes} 組「」 > {FULL_TITLE_MAX_QUOTE_PAIRS}（最多一組短引號）")
    return problems
