"""Bridge 在背景開的那個行程：做一版 IG 圖卡，把進度與結果寫回 receipt。

由 ``thousand_sunny/ig_cards_autostart.py`` 在他按下 FB 貼文「定稿」時啟動，一集一次。
receipt 在 ``<episode>/ig-carousel/.autostart.json``，工作台讀它顯示「我在做／沒做成」。
這支只負責接線：開工前檢查、準備工作夾、拿 L1 名額、跑代理、確認圖真的出好了。
"""

from __future__ import annotations

import argparse
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from shared.background_job import atomic_job_write, load_job  # noqa: E402

TIMEOUT_SECONDS = 90 * 60
L1_WAIT_SECONDS = 30 * 60
_HEARTBEAT_SECONDS = 30


def _now() -> str:
    return datetime.now(UTC).isoformat()


class Receipt:
    """只改自己這一次（attempt_id 對得上）的 receipt；被別次蓋掉就不再寫。"""

    def __init__(self, path: Path, attempt_id: str):
        self.path = path
        self.attempt_id = attempt_id
        self._last_beat = 0.0

    def update(self, **fields: object) -> None:
        current = load_job(self.path) or {}
        if current.get("attempt_id") not in (None, self.attempt_id):
            return
        atomic_job_write(self.path, {**current, **fields, "updated_at": _now()})

    def beat(self, step: str) -> None:
        if time.monotonic() - self._last_beat < _HEARTBEAT_SECONDS:
            return
        self._last_beat = time.monotonic()
        self.update(step=step)


def _step_of(msg: object) -> str:
    """最近一個工具呼叫的名字，給工作台顯示做到哪（寫文案／查出處／出圖）。"""
    for block in getattr(msg, "content", None) or []:
        name = getattr(block, "name", None)
        if name:
            command = str((getattr(block, "input", None) or {}).get("command") or "")
            if name == "Bash" and "run_podcast_carousel" in command:
                return "出圖"
            if name == "Bash" and "ig_cards_tools.py caption" in command:
                return "寫 IG 文案"
            if name == "Bash" and "materialise" in command:
                return "整理文案"
            if name in ("Task", "Agent"):
                return "查出處"
            if name in ("Write", "Edit"):
                return "寫文案"
    return ""


def run(episode_dir: Path, receipt: Receipt) -> int:
    import anyio

    from agents.brook import podcast_carousel_agent as agent
    from shared.agent_sdk import l1_session

    try:
        post, number = agent.check_ready(episode_dir)
        revision = agent.next_revision(episode_dir)
        work = agent.prepare(episode_dir, revision, post=post, number=number)
    except Exception as exc:  # noqa: BLE001 — 原因直接寫給工作台
        receipt.update(status="failed", error=str(exc)[:400], exit_code=1, finished_at=_now())
        return 1
    receipt.update(
        status="running",
        revision=revision,
        ep=number,
        step="準備",
        error=None,
        exit_code=None,
        finished_at=None,
    )
    policy = agent.Policy(episode_dir=episode_dir, work_dir=work, revision=revision)

    def on_message(msg: object) -> None:
        step = _step_of(msg)
        if step:
            receipt.beat(step)

    try:
        with l1_session(
            call_class="ig_cards",
            ttl_s=TIMEOUT_SECONDS + 120,
            wait_s=L1_WAIT_SECONDS,
        ):
            outcome = anyio.run(
                lambda: agent.run_agent(
                    policy, number=number, timeout_s=TIMEOUT_SECONDS, on_message=on_message
                )
            )
    except Exception as exc:  # noqa: BLE001 — 拿不到名額、沒有憑證
        receipt.update(status="failed", error=str(exc)[:400], exit_code=1, finished_at=_now())
        return 1
    ok, error, pages = agent.verify_render(episode_dir, revision)
    if not outcome.ok and not ok:
        error = outcome.error or error
    if not ok:
        receipt.update(
            status="failed", error=error, summary=outcome.summary, exit_code=1, finished_at=_now()
        )
        return 1
    receipt.update(
        status="done",
        pages=pages,
        summary=outcome.summary,
        error=None,
        exit_code=0,
        finished_at=_now(),
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("episode_dir", type=Path)
    parser.add_argument("--receipt", type=Path, required=True)
    parser.add_argument("--attempt-id", required=True)
    args = parser.parse_args(argv)
    from shared.config import load_config

    load_config()  # 讀 .env：CLAUDE_CODE_OAUTH_TOKEN（Bridge 用 --env-file 啟動時本來就帶著）
    return run(args.episode_dir.resolve(), Receipt(args.receipt, args.attempt_id))


if __name__ == "__main__":
    raise SystemExit(main())
