"""HyperFrames CLI 的唯一呼叫方式：版本鎖死在 ``video/package.json``，永遠不問。

2026-11-06 修修存了新封面，Bridge 一直顯示「沒有人在做」。原因不在 watcher：
``npx hyperframes`` 沒寫版本，npx 每次都去查 registry 的最新版。hyperframes 當天
發了 0.9.19，本機快取沒有，npx 就停在「Need to install … Ok to proceed? (y)」
等人按鍵——watcher 是排程起的、有 console，npx 認定它是互動終端機，於是永遠等下去。
render_request 的 600 秒逾時只殺掉直接子行程，卡住的 npx 會變成孤兒（當天還找到
一支 2026-10-27 起、同樣沒有開瀏覽器就停住的 npx hyperframes render）。

兩件事一起修：
- ``hyperframes@<確切版本>``：版本只從 ``video/package.json`` 讀，那也是封面
  sidecar 記錄 renderer 版本的同一個來源，記的就是實際跑的。上游發新版不會再悄悄
  換掉出圖引擎。
- ``--yes``：第一次用到這個版本時自動安裝，不會再停下來問。
"""

from __future__ import annotations

import json
import logging
import re
import subprocess
import sys
import time
from pathlib import Path

from shared.quiet_subprocess import quiet_kwargs

logger = logging.getLogger(__name__)

DEFAULT_VIDEO_DIR = Path(__file__).resolve().parents[1] / "video"

# 只收確切版本。`^0.8.0`、`latest` 這類範圍會讓 npx 回去查 registry，等於沒鎖。
_EXACT_VERSION = re.compile(r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?")


def pinned_version(video_dir: Path = DEFAULT_VIDEO_DIR) -> str:
    """``video/package.json`` 裡 hyperframes 的確切版本；不是確切版本就直接報錯。"""
    package = json.loads((video_dir / "package.json").read_text(encoding="utf-8"))
    version = (package.get("dependencies") or {}).get("hyperframes")
    if not isinstance(version, str) or not _EXACT_VERSION.fullmatch(version):
        raise RuntimeError(
            f"{video_dir / 'package.json'} 的 hyperframes 版本必須是確切版本"
            f"（例如 0.8.206），目前是 {version!r}"
        )
    return version


def package_spec(video_dir: Path = DEFAULT_VIDEO_DIR) -> str:
    """給 npx 的套件名：``hyperframes@<pinned>``。字卡、短片、封面都從這裡拿版本。"""
    return f"hyperframes@{pinned_version(video_dir)}"


def npx_argv(*args: str, video_dir: Path = DEFAULT_VIDEO_DIR) -> list[str]:
    """``npx --yes hyperframes@<pinned> <args…>``。argv[0] 交給呼叫端解析成 npx.cmd。"""
    return ["npx", "--yes", package_spec(video_dir), *args]


def run_render(argv: list[str], cwd: Path) -> None:
    """跑一次渲染指令（npx 或 ffmpeg），失敗就丟出錯誤。

    Windows 上連續渲染偶爾會有一次一兩秒就結束、什麼訊息都沒印的失敗，同一張重跑就好
    （2026-08-04 在 0.7.72、2026-12-31 在 0.10.84 都遇過）。只有這種沒有訊息的失敗才
    重試一次；有錯誤訊息的直接報，重跑也不會變好。
    """
    for attempt in (1, 2):
        proc = subprocess.run(
            argv,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            shell=sys.platform == "win32" and argv[0] == "npx",  # npx 在 Windows 是 .cmd
            **quiet_kwargs(),
        )
        if proc.returncode == 0:
            return
        message = (proc.stderr or proc.stdout or "").strip()
        if message or attempt == 2:
            break
        logger.warning("渲染沒有訊息就結束（代碼 %s），5 秒後重試一次", proc.returncode)
        time.sleep(5)
    raise RuntimeError(f"{argv[0]} 失敗（代碼 {proc.returncode}）：{message[-600:]}")
