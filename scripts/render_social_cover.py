#!/usr/bin/env python3
"""render_social_cover.py — Podcast 集數的社群貼文封面出圖（桌機端）。

    python scripts/render_social_cover.py --episode "G:/Footages/20261128 毛巾"

讀 ``<episode>/social-cover/cover.v1.json`` 的配方，用 headless Chromium 以 file:// 載入
Bridge 同一份版型（thousand_sunny/static/shosho/social-cover.{css,js}）截圖，寫出
``cover.png``（1080×1080）與 ``cover-320.png``，回填配方檔的 ``rendered_at``／``render_error``。

Bridge 的 ``/bridge/social-cover/<集數>`` 存配方後會直接呼叫 ``render_cover``（集數資料夾
只在桌機，那台 Bridge 就是出圖的機器）；也可以手動跑。做法比照 render_youtube_cover.py。

``rendered_at`` 記的是**開始出圖的時間**：出圖途中又存了一次配方（requested_at 變新），
``needs_render`` 仍為真，呼叫端會再出一次，不會被這次的回填蓋掉。
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")
    except Exception:
        pass

_REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_REPO))

from shared.schemas.social_cover import (  # noqa: E402
    CANVAS,
    COVER_DIR,
    COVER_FILE,
    COVER_PNG,
    COVER_SMALL_PNG,
    SocialCoverFileV1,
)

STATIC = _REPO / "thousand_sunny" / "static" / "shosho"
CUTOUT_DIR = Path("packaging") / "cutouts"
DEFAULT_CHROME = Path(
    os.path.expandvars(r"%LOCALAPPDATA%\ms-playwright\chromium-1223\chrome-win64\chrome.exe")
)


def chrome_path() -> Path:
    env = os.environ.get("NAKAMA_CHROME", "").strip()
    return Path(env) if env else DEFAULT_CHROME


def file_uri(p: Path) -> str:
    return "file:///" + quote(str(p.resolve()).replace("\\", "/"), safe="/:")


def build_html(recipe: dict, episode_dir: Path) -> str:
    cutouts_uri = file_uri(episode_dir / CUTOUT_DIR).rstrip("/") + "/"
    return f"""<!doctype html><html><head><meta charset="utf-8">
<link rel="stylesheet" href="{file_uri(STATIC / "social-cover.css")}">
<style>html,body{{margin:0;width:{CANVAS}px;height:{CANVAS}px;overflow:hidden;background:#000}}</style>
</head><body><div id="c"></div>
<script src="{file_uri(STATIC / "social-cover.js")}"></script>
<script>
const CUTOUTS = {json.dumps(cutouts_uri)};
const cover = SocialCover.mount(document.getElementById("c"), {{
  assetUrl: name => CUTOUTS + encodeURIComponent(name) }});
cover.draw({json.dumps(recipe, ensure_ascii=False)});
cover.ready().then(() => {{ document.title = "ready"; }});
</script></body></html>"""


def _atomic_write(path: Path, data: dict) -> None:
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def render_cover(episode_dir: Path, *, chrome: Path | None = None, run=subprocess.run) -> dict:
    """出圖並回填配方檔。回傳 {"png", "small"}；失敗時回填 render_error 後 raise。"""
    episode_dir = Path(episode_dir)
    out_dir = episode_dir / COVER_DIR
    path = out_dir / COVER_FILE
    cover = SocialCoverFileV1.model_validate(json.loads(path.read_text(encoding="utf-8")))
    started = datetime.now(timezone.utc)
    out = out_dir / COVER_PNG
    small = out_dir / COVER_SMALL_PNG
    try:
        with tempfile.TemporaryDirectory() as td:
            html = Path(td) / "cover.html"
            html.write_text(
                build_html(cover.recipe.model_dump(mode="json"), episode_dir), encoding="utf-8"
            )
            run(
                [
                    str(chrome or chrome_path()),
                    "--headless=new",
                    "--disable-gpu",
                    "--hide-scrollbars",
                    "--allow-file-access-from-files",
                    "--force-device-scale-factor=1",
                    f"--window-size={CANVAS},{CANVAS}",
                    # 這台桌機的 headless Chrome 光開一張空白頁就要 20 秒上下（2026-12-06 實測）；
                    # 關掉首次啟動、擴充功能與背景連線，並把等待時間收到 3 秒（素材都是本機檔）
                    "--no-first-run",
                    "--disable-extensions",
                    "--disable-background-networking",
                    "--disable-component-update",
                    "--virtual-time-budget=3000",
                    f"--screenshot={out}",
                    file_uri(html),
                ],
                check=True,
                capture_output=True,
                timeout=120,
            )
        from PIL import Image

        im = Image.open(out).convert("RGB")
        if im.size != (CANVAS, CANVAS):
            raise RuntimeError(f"出圖尺寸不對：{im.size}")
        im.save(out)
        im.resize((320, 320), Image.LANCZOS).save(small)
    except Exception as exc:
        latest = json.loads(path.read_text(encoding="utf-8"))
        latest["render_error"] = f"{type(exc).__name__}: {exc}"[:500]
        _atomic_write(path, latest)
        raise
    # 回填時重讀一次：出圖期間可能剛好又存了配方，只改出圖欄位，不動 recipe/requested_at
    latest = json.loads(path.read_text(encoding="utf-8"))
    latest.update(rendered_at=started.isoformat(), render_error=None)
    _atomic_write(path, latest)
    return {"png": str(out), "small": str(small)}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Podcast 集數社群貼文封面出圖")
    ap.add_argument("--episode", required=True, type=Path, help="集數資料夾")
    a = ap.parse_args(argv)
    try:
        res = render_cover(a.episode)
    except Exception as exc:  # noqa: BLE001 — CLI 要把原因印出來
        print(f"出圖失敗：{exc}", file=sys.stderr)
        return 1
    print(f"OK → {res['png']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
