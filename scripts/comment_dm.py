"""留言轉私訊：哪一集該設了、設好之後記下來。Claude 桌面版的排程任務在用。

    python scripts/comment_dm.py due                       # 只讀；印 JSON，[] 就是沒有要做的
    python scripts/comment_dm.py done "<集數資料夾名>"      # Meta 後台確認是開的之後
    python scripts/comment_dm.py problem "<集數資料夾名>" --why "Meta 的登入過期了"

``due`` 讀 state.db 裡完整節目的影片編號，再直接問 YouTube 公開了沒（只讀），不等 Bridge 確認。
步驟在 ``.claude/skills/podcast-pipeline/references/comment-dm.md``。
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from collections.abc import Iterable
from dataclasses import asdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from shared import comment_dm  # noqa: E402


def _videos() -> dict[str, str]:
    """每一集完整節目的 YouTube 影片編號。唯讀開資料庫：這支常常跟正在跑的 Bridge 用同一個檔。"""
    from shared.config import get_db_path

    conn = sqlite3.connect(f"{get_db_path().resolve().as_uri()}?mode=ro", uri=True)
    try:
        rows = conn.execute(
            "SELECT r.episode, t.video_id FROM releases r"
            " JOIN release_targets t ON t.release_id = r.id"
            " WHERE r.cut_id = 'full' AND t.platform = 'youtube'"
            " AND COALESCE(t.video_id, '') != '' ORDER BY r.id"
        ).fetchall()
    finally:
        conn.close()
    return {episode: str(video_id) for episode, video_id in rows}


def _public(video_ids: Iterable[str]) -> set[str]:
    from thousand_sunny.youtube_status import load_service

    ids = list(video_ids)
    service, public = load_service(), set()
    for start in range(0, len(ids), 50):
        batch = ",".join(ids[start : start + 50])
        response = service.videos().list(part="status", id=batch).execute()
        for item in response.get("items") or []:
            if (item.get("status") or {}).get("privacyStatus") == "public":
                public.add(str(item["id"]))
    return public


def _root() -> Path:
    value = os.environ.get("PODCAST_EPISODES_ROOT", "").strip()
    if not value:
        raise SystemExit("沒有設定 PODCAST_EPISODES_ROOT（集數資料夾在哪裡）")
    return Path(value)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("due", help="現在該設的集數（JSON）")
    done = sub.add_parser("done", help="記下這一集設好、開著了")
    done.add_argument("episode")
    problem = sub.add_parser("problem", help="記下這一集沒設成的原因")
    problem.add_argument("episode")
    problem.add_argument("--why", required=True)
    args = parser.parse_args(argv)
    from shared.config import load_config

    load_config()
    root = _root()
    if args.command == "due":
        found = comment_dm.due(root, _videos(), _public)
        print(json.dumps([asdict(s) for s in found], ensure_ascii=False, indent=2))
        return 0
    folder = root / args.episode
    if Path(args.episode).name != args.episode or not folder.is_dir():
        print(f"沒有這一集：{args.episode}")
        return 1
    if args.command == "problem":
        comment_dm.record_problem(folder, args.why)
        print("記下了")
        return 0
    setup = comment_dm.plan(folder, _videos().get(args.episode, ""))
    if setup is None:
        print("沒有要記的：這一集已經記過，或貼文沒有留言關鍵字、完整節目還沒上傳")
        return 1
    comment_dm.record_on(folder, setup)
    print(f"記下了：{setup.name}，留言「{setup.keyword}」→ {setup.link}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
