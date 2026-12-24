"""Tests for thousand_sunny.build_info — 「我看到的是哪一版」。

背景見 build_info.py 的模組 docstring：2026-09-14 兩個已合併的修正都沒有到達
修修面前，因為 Bridge 的 process 是三天前啟動的。這裡鎖的是那個判斷的邊界。

2026-12-04 起「需重啟」只看 Bridge 會載入的檔案：VPS 部署只動 gateway／文件時
不重啟 thousand-sunny（那是對的），舊版警示卻照樣亮，於是常駐假警報。
"""

from __future__ import annotations

import shutil
import subprocess
from datetime import UTC, datetime, timedelta

import pytest

from thousand_sunny import build_info


@pytest.fixture(autouse=True)
def _fresh_diff_cache():
    build_info._BRIDGE_DIFF_CACHE.clear()
    yield
    build_info._BRIDGE_DIFF_CACHE.clear()


def _boot(monkeypatch, *, commit, started_at=None):
    monkeypatch.setattr(
        build_info,
        "BOOT",
        build_info.BootIdentity(
            commit=commit,
            branch="main",
            committed_at="2026-09-11T10:00:00+08:00",
            started_at=started_at or datetime(2026, 9, 11, 2, 0, tzinfo=UTC),
        ),
    )


def _fake_git(monkeypatch, *, head, changed=None, diff_fails=False):
    """假 git：`rev-parse HEAD` 回 head，`diff` 回 changed 那幾個路徑。"""
    calls: list[tuple[str, ...]] = []

    def fake(*args):
        calls.append(args)
        if args[:2] == ("rev-parse", "HEAD"):
            return None if head is None else head + "\n"
        if "diff" in args:
            if diff_fails:
                return None
            return "".join(f"{path}\0" for path in (changed or []))
        return None

    monkeypatch.setattr(build_info, "_git_output", fake)
    return calls


def test_same_commit_is_not_stale(monkeypatch):
    _boot(monkeypatch, commit="a" * 40)
    _fake_git(monkeypatch, head="a" * 40)

    stamp = build_info.build_stamp()

    assert stamp["stale"] is False
    assert stamp["known"] is True
    assert stamp["commit_short"] == "aaaaaaa"
    assert stamp["bridge_changed_files"] == 0


def test_bridge_code_moved_ahead_of_running_process_is_stale(monkeypatch):
    """這就是 9/11 那個 process 的處境：磁碟上已經是新碼，它還跑在舊的。"""
    _boot(monkeypatch, commit="a" * 40)
    _fake_git(
        monkeypatch,
        head="b" * 40,
        changed=["thousand_sunny/routers/packaging.py", "shared/x.py", "docs/a.md"],
    )

    stamp = build_info.build_stamp()

    assert stamp["stale"] is True
    assert stamp["bridge_changed_files"] == 2
    assert stamp["commit_short"] == "aaaaaaa"
    assert stamp["current_commit_short"] == "bbbbbbb"


def test_commit_moved_but_nothing_bridge_loads_changed_is_not_stale(monkeypatch):
    """2026-12-03 VPS 實例：pull 只動 Sanji 的 gateway handler、文件、測試、記憶。

    deploy_vps.sh 依路徑判定不重啟 thousand-sunny——Bridge 跑的程式其實就是最新的，
    舊版警示卻亮了將近一天。
    """
    _boot(monkeypatch, commit="a" * 40)
    _fake_git(
        monkeypatch,
        head="b" * 40,
        changed=[
            "gateway/handlers/sanji_event.py",
            "docs/runbooks/sanji-event-draft.md",
            "tests/test_sanji_event_flow.py",
            "memory/claude/MEMORY.md",
            "prompts/sanji/event_parse.md",
        ],
    )

    stamp = build_info.build_stamp()

    assert stamp["stale"] is False
    assert stamp["bridge_changed_files"] == 0
    # 執行中與磁碟上的 commit 仍照實回報，只是不叫人重啟。
    assert stamp["current_commit_short"] == "bbbbbbb"


def test_unreadable_diff_falls_back_to_stale(monkeypatch):
    """比不出差異（例如啟動時那個 commit 已經不在 repo 裡）就保守當作需重啟。

    查不到不能當成「沒變」——那會讓真的過期的服務安靜地繼續跑。
    """
    _boot(monkeypatch, commit="a" * 40)
    _fake_git(monkeypatch, head="b" * 40, diff_fails=True)

    stamp = build_info.build_stamp()

    assert stamp["stale"] is True
    assert stamp["bridge_changed_files"] is None


def test_unknown_commit_never_claims_stale_or_fresh(monkeypatch):
    """讀不到 commit 是「不知道」，不是「沒問題」。

    非 git 部署、或 git 不在 PATH 上時 git 全部失敗。如果那時把 stale 算成
    False 又宣稱一致，header 就會安靜地宣稱一切正常——那正是這個功能要消滅的沉默。
    """
    _boot(monkeypatch, commit=None)
    _fake_git(monkeypatch, head=None)

    stamp = build_info.build_stamp()

    assert stamp["known"] is False
    assert stamp["stale"] is False
    assert stamp["commit"] is None
    assert stamp["commit_short"] is None
    assert stamp["bridge_changed_files"] is None


def test_half_known_commit_is_not_treated_as_a_mismatch(monkeypatch):
    """啟動時讀得到、現在讀不到（或反過來）也只是不知道，不能報成需重啟。"""
    _boot(monkeypatch, commit="a" * 40)
    _fake_git(monkeypatch, head=None)

    stamp = build_info.build_stamp()

    assert stamp["known"] is False
    assert stamp["stale"] is False


def test_diff_is_computed_once_per_commit_pair(monkeypatch):
    """chassis 每一頁都 fetch /bridge/build；同一對 commit 不必每次重跑 git diff。"""
    _boot(monkeypatch, commit="a" * 40)
    calls = _fake_git(monkeypatch, head="b" * 40, changed=["docs/a.md"])

    build_info.build_stamp()
    build_info.build_stamp()

    assert sum(1 for args in calls if "diff" in args) == 1


def test_failed_diff_is_not_cached(monkeypatch):
    """git 一時逾時不能把「需重啟」釘死到下次重啟。"""
    _boot(monkeypatch, commit="a" * 40)
    _fake_git(monkeypatch, head="b" * 40, diff_fails=True)
    assert build_info.build_stamp()["stale"] is True

    _fake_git(monkeypatch, head="b" * 40, changed=["docs/a.md"])
    assert build_info.build_stamp()["stale"] is False


def test_uptime_counts_from_boot(monkeypatch):
    started = datetime(2026, 9, 11, 2, 0, tzinfo=UTC)
    _boot(monkeypatch, commit="a" * 40, started_at=started)
    _fake_git(monkeypatch, head="a" * 40)

    stamp = build_info.build_stamp(now=started + timedelta(days=3, hours=2))

    assert stamp["uptime_seconds"] == (3 * 86400) + (2 * 3600)
    assert stamp["started_at"] == started.isoformat()


def test_restart_hint_names_the_way_to_restart_on_this_machine(monkeypatch):
    """舊提示叫人「重啟 Nakama-ThousandSunny」——那個排程碰不到已經在跑的 Bridge。"""
    _boot(monkeypatch, commit="a" * 40)
    _fake_git(monkeypatch, head="a" * 40)

    monkeypatch.setattr(build_info.sys, "platform", "win32")
    assert "restart_thousand_sunny.ps1" in build_info.build_stamp()["restart_hint"]

    monkeypatch.setattr(build_info.sys, "platform", "linux")
    assert "systemctl restart thousand-sunny" in build_info.build_stamp()["restart_hint"]


def test_git_failure_is_swallowed(monkeypatch):
    """git 回非 0 或根本不存在時回 None，不能讓例外冒到頁面上。"""

    class _Failed:
        returncode = 128
        stdout = ""

    monkeypatch.setattr(build_info.subprocess, "run", lambda *a, **k: _Failed())
    assert build_info._git("rev-parse", "HEAD") is None
    assert build_info._git_output("diff", "--name-only", "a", "b") is None

    def _explode(*args, **kwargs):
        raise OSError("git not found")

    monkeypatch.setattr(build_info.subprocess, "run", _explode)
    assert build_info._git("rev-parse", "HEAD") is None


# ---------------------------------------------------------------------------
# 路徑 → 要不要重啟 Bridge。這張表必須跟 scripts/deploy_vps.sh 的
# thousand-sunny 那一欄一致；兩邊實際跑起來的比對在 tests/test_deploy_vps_script.py。
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("thousand_sunny/routers/bridge.py", True),
        ("thousand_sunny/static/chassis_nav.js", True),
        ("thousand_sunny/README.md", True),  # thousand_sunny/ 先比對到，不落到 *.md
        ("shared/llm.py", True),
        ("agents/robin/reader.py", True),
        # Bridge 的 packaging／publish／highlight 頁直接 import agents.usopp。
        ("agents/usopp/publish_timeline.py", True),
        ("agents/usopp.py", True),
        ("requirements.txt", True),
        ("requirements-dev.txt", True),
        ("pyproject.toml", True),
        ("config.yaml", True),  # 沒列到的路徑寧可多報
        ("scripts/render_watcher.py", True),
        ("gateway/handlers/sanji_event.py", False),
        ("docs/runbooks/x.md", False),
        ("docs/decisions/ADR-070.md", False),
        ("memory/claude/MEMORY.md", False),
        ("prompts/sanji/event_parse.md", False),
        ("tests/thousand_sunny/test_build_info.py", False),
        (".github/workflows/ci.yml", False),
        ("CLAUDE.md", False),
        ("CONTEXT-MAP.md", False),
        ("cowork-outputs/2026-07-05-財富階梯.md", False),
    ],
)
def test_affects_bridge(path, expected):
    assert build_info.affects_bridge(path) is expected


@pytest.mark.skipif(shutil.which("git") is None, reason="需要 git")
def test_bridge_changes_against_a_real_repo(tmp_path, monkeypatch):
    """真的 git：非 ASCII 檔名要原樣比對（git 預設會把中文路徑轉成 "\\344..." 引號字串）。"""

    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    def head():
        return subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=tmp_path, check=True, capture_output=True, text=True
        ).stdout.strip()

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@t.t")
    git("config", "user.name", "t")
    (tmp_path / "README.md").write_text("v1\n", encoding="utf-8")
    git("add", "README.md")
    git("commit", "-q", "-m", "v1")
    boot = head()

    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "財富階梯.md").write_text("文件\n", encoding="utf-8")
    git("add", "docs")
    git("commit", "-q", "-m", "docs only")
    docs_only = head()

    (tmp_path / "thousand_sunny").mkdir()
    (tmp_path / "thousand_sunny" / "頁面.py").write_text("# x\n", encoding="utf-8")
    git("add", "thousand_sunny")
    git("commit", "-q", "-m", "bridge change")
    bridge_change = head()

    monkeypatch.setattr(build_info, "_REPO_ROOT", tmp_path)

    assert build_info.bridge_changes(boot, docs_only) == ()
    assert build_info.bridge_changes(boot, bridge_change) == ("thousand_sunny/頁面.py",)
    assert build_info.bridge_changes(boot, "f" * 40) is None
