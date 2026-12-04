"""跑著的這個 process 載入的是哪一版程式碼，以及它是不是已經過期。

2026-09-14 同一個根因咬了兩次：#1257 把 packages.json 的「剛好 3 個封面」改成
「至多 3 個」，#1261 在發布頁加了複製鈕——兩個都合併進 main 了，修修看到的卻還是
舊行為。原因是 port 8000 上那個 uvicorn 是 9/11 啟動的，而 main 前進時沒有任何
東西會重啟它。三天是我們碰巧查出來的數字。

真正難受的不是「服務舊了」，是**看不出來它舊了**：畫面長得跟新版一模一樣，只有
行為不對。所以這裡回報的重點不是版本號，是 `stale` ——磁碟上 Bridge 會載入的
程式碼比這個 process 啟動時載入的新，就代表它跑的是舊碼，該重啟了。

2026-12-04 改成只看「Bridge 會載入的檔案」：原本只要啟動時的 commit 與磁碟上的
不同就報過期，但 VPS 的 deploy_vps.sh 依路徑決定重啟誰——只動到 gateway／文件
時刻意不重啟 thousand-sunny，警示卻照亮，結果 VPS 上常駐假警報（12/3 一次掛了
將近一天，Bridge 的程式其實一行都沒變）。路徑規則與 deploy_vps.sh 共用同一張表，
兩邊的一致性由 tests/test_deploy_vps_script.py 實際跑腳本比對。

不自動 pull、也不自動重啟：那會在剪片剪到一半把服務抽掉，風險比它解決的問題大。
"""

from __future__ import annotations

import subprocess
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from fnmatch import fnmatchcase
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
_GIT_TIMEOUT_SEC = 2.0


def _git_output(*args: str) -> str | None:
    """跑一個唯讀 git 指令，回傳原始 stdout；任何失敗都回 None，不讓它擋住頁面。

    部署方式不保證是 git checkout（tarball、容器層都可能），git 也可能不在
    PATH 上。這個資訊是輔助診斷用的，拿不到就不顯示，不是錯誤。
    """
    try:
        completed = subprocess.run(
            ["git", *args],
            cwd=_REPO_ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_GIT_TIMEOUT_SEC,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    return completed.stdout


def _git(*args: str) -> str | None:
    """`_git_output` 去頭尾空白；空字串也當成拿不到。"""
    output = _git_output(*args)
    if output is None:
        return None
    return output.strip() or None


# ── 路徑 → 這次變更要不要重啟 Bridge ────────────────────────────────────────
# 必須跟 scripts/deploy_vps.sh 的「路徑 → 服務」對照表中 thousand-sunny 那一欄一致：
# 部署時沒重啟的變更，這裡就不能報「需重啟」，反之亦然。順序有意義——第一個符合
# 的規則決定結果，與 bash `case` 相同（`*` 也會跨過 `/`，fnmatchcase 行為一致）。
_BRIDGE_RESTART_RULES: tuple[tuple[str, bool], ...] = (
    ("thousand_sunny/*", True),
    ("gateway/*", False),
    # 含 agents/usopp/：Bridge 的 packaging／publish／highlight 頁直接 import agents.usopp。
    ("agents/*", True),
    ("shared/*", True),
    ("requirements*.txt", True),
    ("pyproject.toml", True),
    ("docs/*", False),
    ("memory/*", False),
    ("prompts/*", False),
    ("tests/*", False),
    (".github/*", False),
    ("*.md", False),
)


def affects_bridge(path: str) -> bool:
    """這個 repo 相對路徑的變更，需不需要重啟 Bridge 才會生效。

    沒列在規則裡的路徑一律當成需要（deploy_vps.sh 的 `*)` 也是如此）——寧可多報
    一次，也不要讓真的過期的服務安靜地跑下去。
    """
    for pattern, needs_restart in _BRIDGE_RESTART_RULES:
        if fnmatchcase(path, pattern):
            return needs_restart
    return True


# (啟動時 commit, 磁碟上 commit) → 兩者之間 Bridge 會載入、且有變動的檔案。
# chassis 每一頁都會 fetch /bridge/build，同一對 commit 不必每次重跑 git diff。
_BRIDGE_DIFF_CACHE: dict[tuple[str, str], tuple[str, ...]] = {}


def bridge_changes(old: str, new: str) -> tuple[str, ...] | None:
    """old → new 之間有變動、且 Bridge 會載入的檔案；比不出來時回 None。

    `-z` 讓路徑原樣輸出——不加的話 git 會把中文檔名轉成 `"docs/\\344..."` 這種
    引號字串，規則就比對不到。`--no-renames` 讓搬走的檔案連舊路徑一起列出。
    失敗不進 cache：git 一時逾時不能把「需重啟」釘死到下次重啟。
    """
    key = (old, new)
    if key in _BRIDGE_DIFF_CACHE:
        return _BRIDGE_DIFF_CACHE[key]
    output = _git_output("diff", "--name-only", "--no-renames", "-z", old, new)
    if output is None:
        return None
    changed = tuple(path for path in output.split("\0") if path and affects_bridge(path))
    _BRIDGE_DIFF_CACHE[key] = changed
    return changed


def _restart_hint() -> str:
    """照這台機器的部署方式，告訴人怎麼重啟。"""
    if sys.platform == "win32":
        return r"在 PowerShell 執行 scripts\restart_thousand_sunny.ps1（render watcher 會一起重啟）"
    return "在 VPS 執行 sudo systemctl restart thousand-sunny"


@dataclass(frozen=True)
class BootIdentity:
    """import 當下（≈ process 啟動）那一刻的程式碼身分。"""

    commit: str | None
    branch: str | None
    committed_at: str | None
    started_at: datetime


def _capture_boot_identity() -> BootIdentity:
    return BootIdentity(
        commit=_git("rev-parse", "HEAD"),
        branch=_git("rev-parse", "--abbrev-ref", "HEAD"),
        committed_at=_git("log", "-1", "--format=%cI"),
        started_at=datetime.now(UTC),
    )


# 只在 import 時算一次——這就是「這個 process 載入的版本」的定義。
BOOT = _capture_boot_identity()


def build_stamp(now: datetime | None = None) -> dict:
    """給 `/bridge/build` 的 payload。每次呼叫都重讀磁碟上的 HEAD。

    `stale` 是這整個模組存在的理由：它為 True 就表示有人已經把 Bridge 會用到的
    新程式碼放進工作目錄，但這個 process 還跑在舊的上面。
    """
    moment = now or datetime.now(UTC)
    current = _git("rev-parse", "HEAD")
    boot = BOOT.commit
    # 兩邊都拿不到 commit 時不能宣稱「一致」——那是不知道，不是沒問題。
    known = bool(boot and current)

    changed_count: int | None = None
    stale = False
    if known and boot == current:
        changed_count = 0
    elif known:
        changed = bridge_changes(boot, current)
        if changed is None:
            # 比不出差異（例如啟動時的 commit 已經不在 repo 裡）：保守當作過期。
            stale = True
        else:
            changed_count = len(changed)
            stale = changed_count > 0

    return {
        "commit": boot,
        "commit_short": boot[:7] if boot else None,
        "branch": BOOT.branch,
        "committed_at": BOOT.committed_at,
        "current_commit": current,
        "current_commit_short": current[:7] if current else None,
        "stale": stale,
        "known": known,
        "bridge_changed_files": changed_count,
        "restart_hint": _restart_hint(),
        "started_at": BOOT.started_at.isoformat(),
        "uptime_seconds": max(0, int((moment - BOOT.started_at).total_seconds())),
    }
