"""驗收站：讀的是真的集數資料，但不會真的開 Resolve 輸出影片、不會上傳、不會發文。

2026-12-21 事故：給修修驗收用的 Bridge（port 8767）拿的是舊的資料庫副本，
不知道傑克飛的完整版早就輸出、登錄過了；他在標題封面頁按了 Approve，那支
程式照設計開 Resolve 重新輸出，把 G 槽上 7.5 GB 的完整版蓋成 433 MB。驗收站
讀寫的是真的 G 槽、真的 Resolve，憑證也是真的——差別只在資料庫。

所以驗收站要有一個開關，把「做了就收不回來」的事整類關掉：

- 用 Resolve 輸出影片（publish_prep）
- 上傳到 YouTube／IG／FB
- IG 圖卡的背景自動出圖（那是正式站的工作單，驗收站不能去認領）

審核頁上的決定（挑段、核准標題封面、改貼文）照樣寫進去——那些是修修真的在做的
決定，驗收站不攔。

開關是環境變數 ``NAKAMA_ACCEPTANCE=1``，只在啟動驗收站時設；正式站（8000）不設。

``NAKAMA_ACCEPTANCE_ALLOW``（逗號分隔）可以放行其中幾項：

- ``fb_post``：把 FB 貼文發到粉專，要修修同意才在啟動時設。
- ``carousel_post``：把 IG 圖卡發到 Instagram／FB 粉專，現在發或到點發（到點發還要
  ``NAKAMA_DUE_PUBLISH=1``）。
- ``carousel_edit``：他在圖卡審核頁改了字，就出新的一版圖（還要 ``NAKAMA_CAROUSEL_AUTORUN=1``）。

這幾項的紀錄都在集數資料夾裡，不靠驗收站那份資料庫副本。
"""

from __future__ import annotations

import os

from fastapi import HTTPException

ENV = "NAKAMA_ACCEPTANCE"
ALLOW_ENV = "NAKAMA_ACCEPTANCE_ALLOW"


def active() -> bool:
    """這個 process 是不是驗收站。"""
    return os.environ.get(ENV, "").strip().lower() in {"1", "true", "yes", "on"}


def blocks(key: str) -> bool:
    """驗收站上這一項要不要擋。正式站一律不擋；驗收站沒有特別放行就擋。"""
    allowed = {item.strip() for item in os.environ.get(ALLOW_ENV, "").split(",")}
    return active() and key not in allowed


def refuse(what: str) -> None:
    """驗收站上要做 ``what`` 就擋下來；正式站什麼都不做。

    ``what`` 寫成接在「不會真的」後面讀得通的動詞片語，例如「用 Resolve 輸出影片」。
    """
    if active():
        raise HTTPException(status_code=409, detail=f"這是驗收站，不會真的{what}。")
