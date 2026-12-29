"""IG 限時動態：哪幾張該到 Meta 後台處理，處理完記下來。

    python scripts/ig_stories.py due                      # 只讀；印 JSON
    python scripts/ig_stories.py scheduled "<集數>" youtube --at 2026-12-30T22:00
    python scripts/ig_stories.py posted "<集數>" youtube --at 2026-12-30T22:00
    python scripts/ig_stories.py cancelled "<集數>" youtube

scheduled：在 Meta 上排好之後記。posted：看到 IG 上真的有這一則之後記。cancelled：從 Meta 取消
之後記。時間都是台北時間。出圖在 ``scripts/render_ig_stories.py``。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.comment_dm import _root, _videos  # noqa: E402
from shared import ig_stories as igs  # noqa: E402

_TODO = {igs.READY: "schedule", igs.CANCEL: "cancel", igs.CHECK: "check"}


def due(root: Path, videos: dict[str, str], plans: dict) -> list[dict]:
    """要到 Meta 後台做的事。``do``：schedule（排進去／改時間）| cancel | check。"""
    from thousand_sunny.publish_time import TAIPEI

    out = []
    for path in sorted(root.glob(f"*/{igs.RECORD.as_posix()}")):
        folder = path.parent.parent
        times = {k.key: at for k in igs.KINDS if (at := plans.get((folder.name, igs.piece(k.key))))}
        for s in igs.stories(folder, times=times, video_id=videos.get(folder.name)):
            if s.state not in _TODO:
                continue
            out.append(
                {
                    "do": "move" if s.moved and s.state == igs.READY else _TODO[s.state],
                    "episode": folder.name,
                    "kind": s.kind.key,
                    "image": str(s.image) if s.image else "",
                    "sticker": s.sticker,
                    "sticker_left_middle_percent": s.kind.at,
                    "link": s.link,
                    "at": s.at.astimezone(TAIPEI).isoformat() if s.at else "",
                    "in_meta": s.meta_at.astimezone(TAIPEI).isoformat() if s.meta_at else "",
                }
            )
    return out


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("due", help="要到 Meta 後台做的事（JSON）")
    for name in ("scheduled", "posted", "cancelled"):
        one = sub.add_parser(name)
        one.add_argument("episode")
        one.add_argument("kind", choices=[k.key for k in igs.KINDS])
        if name != "cancelled":
            one.add_argument("--at", required=True, help="台北時間，例如 2026-12-30T22:00")
    args = parser.parse_args(argv)
    from shared.config import load_config

    load_config()
    root = _root()
    if args.command == "due":
        from shared.publish_plan import get_plans

        print(json.dumps(due(root, _videos(), get_plans()), ensure_ascii=False, indent=2))
        return 0
    folder = root / args.episode
    if Path(args.episode).name != args.episode or not folder.is_dir():
        print(f"沒有這一集：{args.episode}")
        return 1
    if args.command == "cancelled":
        igs.update(folder, {"items": {args.kind: {"meta_at": None}}})
        print("記下了")
        return 0
    from thousand_sunny.publish_time import parse_local, stamp

    at = parse_local(args.at)
    (igs.record_scheduled if args.command == "scheduled" else igs.record_posted)(
        folder, args.kind, at
    )
    print(f"記下了：{stamp(at)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
