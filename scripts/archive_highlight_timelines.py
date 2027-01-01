r"""把一集既有的精華 timeline 整理成「Highlights 裡每支只有最新一條」。

新做的精華每一步都會自動整理（`shared/resolve_timeline_archive.py`）；這支給在那之前做的集數用。
只搬 bin，不刪、不改名。Resolve 要開著那一集的專案——不會替你切換專案。

    E:\nakama\.venv-v2\Scripts\python.exe scripts\archive_highlight_timelines.py "<episode>"
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from run_highlight_cut import FORMAT_LABEL  # noqa: E402

from shared.highlight_shortlist import winners_path  # noqa: E402
from shared.resolve_timeline_archive import archive_superseded, latest_name  # noqa: E402


def tidy_episode(project: Any, episode_dir: Path) -> dict[str, list[str]]:
    """{這支最新的 timeline: [收走的舊版]}；還沒建 timeline 的精華略過。"""
    highlights = episode_dir / "highlights"
    candidates = {
        row["id"]: row
        for row in json.loads((highlights / "candidates.json").read_text(encoding="utf-8"))[
            "candidates"
        ]
    }
    result: dict[str, list[str]] = {}
    seen: set[str] = set()
    for fmt in ("long", "short"):
        path = winners_path(highlights, fmt)
        if not path.is_file():
            continue
        for winner in json.loads(path.read_text(encoding="utf-8"))["winners"]:
            cut = candidates[winner["id"]]
            if cut["id"] in seen:
                continue
            seen.add(cut["id"])
            base = f"{FORMAT_LABEL[cut['format']]}{winner['rank']} - {cut['title']}"
            current = latest_name(project, base)
            if current is not None:
                result[current] = archive_superseded(project, current=current, cut_id=cut["id"])
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("episode", type=Path)
    args = parser.parse_args(argv)

    from build_resolve_project import connect_resolve

    manager = connect_resolve().GetProjectManager()
    project = manager.GetCurrentProject()
    opened = project.GetName() if project is not None else None
    if opened != args.episode.name:
        raise SystemExit(f"Resolve 現在開著的是「{opened}」，不是「{args.episode.name}」")
    result = tidy_episode(project, args.episode)
    if not manager.SaveProject():
        raise SystemExit("Resolve SaveProject 失敗")
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
