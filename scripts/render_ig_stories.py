#!/usr/bin/env python3
"""render_ig_stories.py — 一集的四張 IG 限時動態出圖（桌機端）。

    python scripts/render_ig_stories.py --episode "G:/Footages/20261222 洪元建"
    python scripts/render_ig_stories.py --episode "…" --repick   # 台詞重挑一批

第一次做會先挑台詞、配畫面（``agents/brook/ig_story_picks.py``，用 Claude 訂閱，約一兩分鐘），
記在 ``stories.v1.json``；之後重做圖沿用同一批，標題換了才重挑。出圖用 headless Chrome 以
file:// 載入 ``static/shosho/ig-story-card.{css,js}`` 截圖，寫到 ``<集數>/ig-stories/``。

YouTube 和 Apple Podcasts 的頁面是照手機上的樣子排的，字用這一集的標題和說明欄：限動在節目
上線當晚就要發，圖得先做好，那時候還沒有單集頁可以截。

Bridge 的「做限動圖」在背景開這一支（``--receipt``／``--attempt-id``），進度寫在那份 receipt。
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from html import escape
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

_REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_REPO))

from scripts import render_social_cover  # noqa: E402
from scripts.render_social_cover import file_uri  # noqa: E402
from shared import ig_stories  # noqa: E402

STATIC = _REPO / "thousand_sunny" / "static" / "shosho"
WIDTH, HEIGHT = 1080, 1920
_UNFINISHED = (255, 0, 255)  # ig-story-card.js 還沒排好的記號


def chrome_path() -> Path:
    """裝在電腦上的 Chrome 優先：貼文封面用的 Playwright Chromium 配上自己的 profile 會卡住不出圖

    （2026-12-29 實測，同一頁 Chrome 約 1 秒、Chromium 20 秒還沒好）。
    """
    installed = Path(os.path.expandvars(r"%ProgramFiles%\Google\Chrome\Application\chrome.exe"))
    if os.environ.get("NAKAMA_CHROME", "").strip() or not installed.is_file():
        return render_social_cover.chrome_path()
    return installed


def minutes(episode_dir: Path) -> int:
    """節目長度（分鐘）。Apple Podcasts 的播放鈕上會寫。"""
    video = Path(episode_dir) / "editorial-master" / "v1" / "master.mp4"
    done = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0"]
        + [str(video)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    try:
        return int(float(done.stdout.strip()) // 60)
    except ValueError as error:
        raise ig_stories.NotReady("讀不到完整節目的長度") from error


def _quote(episode_dir: Path, line: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    if line is None:
        return None
    frame = Path(episode_dir) / ig_stories.FRAMES / f"{line['id']}.jpg"
    return {"src": file_uri(frame), **{k: line[k] for k in ("text", "face", "mouth")}}


def build_html(
    kind: ig_stories.Kind,
    src: ig_stories.Source,
    *,
    quote: Optional[dict[str, Any]] = None,
    ring: str = "",
    length: int = 0,
    intro: str = "",
) -> str:
    story = {
        "kind": kind.key,
        "number": src.number,
        "title": src.title,
        "titleEm": src.title_emphasis,
        "fullTitle": src.full_title,
        "ring": ring if ring in src.title else "",
        "description": src.description,
        "minutes": length,
        "intro": intro or " ".join(x for x in (src.guest_title, src.guest_name) if x),
        "assets": file_uri(src.assets).rstrip("/") + "/",
        "brand": file_uri(STATIC / "brand").rstrip("/") + "/",
        "cover": file_uri(src.cover),
        "sticker": {"x": kind.at[0] * WIDTH / 100, "y": kind.at[1] * HEIGHT / 100},
        "quote": quote,
    }
    data = json.dumps(story, ensure_ascii=False).replace("</", "<\\/")
    # 先把圖放進頁面載好，ig-story-card.js 才量得到位置
    images = [story["cover"], story["assets"] + "face-mark-black.png"]
    images += [f"{story['brand']}ig-story-{name}.png" for name in ("face", "cover", "avatar")]
    images += [quote["src"]] if quote else []
    preload = "".join(f'<img src="{escape(x)}" alt="" decoding="sync">' for x in images)
    return f"""<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8">
<link rel="stylesheet" href="{file_uri(STATIC / "ig-story-card.css")}"></head>
<body><div id="c"></div><div class="preload">{preload}</div><script>window.STORY = {data};</script>
<script src="{file_uri(STATIC / "ig-story-card.js")}"></script></body></html>"""


def _shoot(html: Path, out: Path, profile: Path, run) -> None:
    run(
        [
            str(chrome_path()),
            "--headless=new",
            "--disable-gpu",
            "--hide-scrollbars",
            "--allow-file-access-from-files",
            "--force-device-scale-factor=1",
            f"--window-size={WIDTH},{HEIGHT}",
            f"--user-data-dir={profile}",
            "--no-first-run",
            "--disable-extensions",
            "--disable-background-networking",
            "--disable-component-update",
            "--virtual-time-budget=4000",
            f"--screenshot={out}",
            file_uri(html),
        ],
        check=True,
        capture_output=True,
        timeout=45,
    )


def _pick(episode_dir: Path, title: str, on_step: Callable[[str], None]) -> dict[str, Any]:
    from agents.brook import ig_story_picks

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        return ig_story_picks.pick(
            episode_dir, title, episode_dir / ig_stories.FRAMES, Path(td), on_step=on_step
        )


def _has_picks(episode_dir: Path, title: str) -> bool:
    picks = ig_stories.record(episode_dir).get("picks") or {}
    return picks.get("title") == title and len(ig_stories.lines(episode_dir)) >= 2


def _candidates(episode_dir: Path, *, only_chosen: bool) -> dict[str, list]:
    """每一張依序試哪幾句。整批做的時候，排不下就換一張圖都沒用到的下一句。"""
    chosen = {k.key: ig_stories.line_of(episode_dir, k) for k in ig_stories.KINDS if k.quote}
    if any(line is None for line in chosen.values()):
        raise ig_stories.NotReady("對話框沒有台詞可以用")
    taken = {line["id"] for line in chosen.values()}
    spare = [x for x in ig_stories.lines(episode_dir) if x["id"] not in taken]
    return {key: [line, *([] if only_chosen else spare)] for key, line in chosen.items()}


def render(
    episode_dir: Path,
    *,
    kinds: Optional[Iterable[str]] = None,
    repick: bool = False,
    intro: Optional[str] = None,
    pick=_pick,
    run=subprocess.run,
    on_step: Callable[[str], None] = lambda _step: None,
) -> list[Path]:
    """要做的都做好才換上去：做到一半失敗，原本的圖不動。原因記進紀錄後照丟。

    ``kinds`` 沒給就是四張。只重做一兩張是他在頁面上換了台詞：用他選的那句，排不下就說排不下。
    """
    from PIL import Image

    episode_dir = Path(episode_dir)
    out_dir = episode_dir / ig_stories.STORIES_DIR
    wanted = [k for k in ig_stories.KINDS if kinds is None or k.key in set(kinds)]
    try:
        src = ig_stories.source(episode_dir)
        source_now = ig_stories.fingerprint(src)
        if kinds is not None and ig_stories.outdated(episode_dir):
            raise ig_stories.NotReady("標題、說明欄或封面改過了，要先重做圖")
        if kinds is None and (repick or not _has_picks(episode_dir, src.full_title)):
            picks = {**pick(episode_dir, src.full_title, on_step), "title": src.full_title}
            fresh = {k.key: {"line": None} for k in ig_stories.KINDS if k.quote}
            ig_stories.update(episode_dir, {"picks": picks, "items": fresh})
        saved = ig_stories.record(episode_dir)
        intro = saved.get("intro") if intro is None else intro
        ring = str((saved.get("picks") or {}).get("ring") or "")
        length = minutes(episode_dir)
        candidates = _candidates(episode_dir, only_chosen=kinds is not None)
        used: dict[str, dict] = {}
        on_step("出圖")
        done: list[Path] = []
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            tmp, shots = Path(td), {}
            for kind in wanted:
                html, shot = tmp / f"{kind.key}.html", tmp / f"{kind.key}.png"
                tries = candidates.get(kind.key) or [None]
                for nth, line in enumerate(tries):
                    page = build_html(
                        kind,
                        src,
                        quote=_quote(episode_dir, line),
                        ring=ring,
                        length=length,
                        intro=intro or "",
                    )
                    html.write_text(page, encoding="utf-8")
                    _shoot(html, shot, tmp / "chrome", run)
                    with Image.open(shot) as opened:
                        image = opened.convert("RGB")
                    if image.size != (WIDTH, HEIGHT):
                        raise RuntimeError(f"{kind.label} 的尺寸不對：{image.size}")
                    if image.getpixel((2, 2)) != _UNFINISHED:
                        break
                else:
                    raise ig_stories.NotReady(f"{kind.label} 的字或畫面排不下")
                if nth:
                    used[kind.key] = {"line": line["id"]}
                    for rest in candidates.values():  # 兩張不要用到同一句
                        rest[:] = [x for x in rest if x["id"] != line["id"]]
                shots[kind.key] = image
            out_dir.mkdir(parents=True, exist_ok=True)
            for key, image in shots.items():
                staged = out_dir / f".{key}.tmp.png"
                image.save(staged)
                os.replace(staged, out_dir / f"{key}.png")
                done.append(out_dir / f"{key}.png")
    except Exception as error:
        why = str(error) if isinstance(error, ig_stories.NotReady) else type(error).__name__
        ig_stories.update(episode_dir, {"error": f"圖沒做成：{why}"[:300]})
        raise
    change: dict[str, Any] = {"intro": intro or None, "error": None, "items": used}
    if kinds is None:
        change |= {"made_at": datetime.now(UTC).isoformat(), "source": source_now}
    ig_stories.update(episode_dir, change)
    return done


def run_job(episode_dir: Path, receipt: Path, attempt_id: str) -> int:
    """Bridge 在背景開的那一次：進度寫回 receipt，做完順便找 Spotify／Apple 的連結。"""
    from shared.background_job import atomic_job_write, load_job

    def report(**fields: object) -> None:
        current = load_job(receipt) or {}
        if current.get("attempt_id") in (None, attempt_id):  # 被別次蓋掉就不再寫
            atomic_job_write(receipt, {**current, **fields})

    try:
        render(episode_dir, on_step=lambda step: report(step=step))
        report(step="找連結")
        ig_stories.refresh_links(episode_dir)
    except Exception as error:  # noqa: BLE001 — 原因已經寫進紀錄，頁面會顯示
        report(status="failed", exit_code=1)
        print(f"出圖失敗：{error}", file=sys.stderr)
        return 1
    report(status="done", exit_code=0)
    return 0


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="一集的四張 IG 限時動態出圖")
    ap.add_argument("--episode", required=True, type=Path, help="集數資料夾")
    ap.add_argument("--repick", action="store_true", help="台詞重挑一批")
    ap.add_argument("--intro", help="節目那張下面的一句話；沒給就寫來賓的頭銜和名字")
    ap.add_argument("--receipt", type=Path, help="Bridge 背景工作的 receipt")
    ap.add_argument("--attempt-id", default="")
    a = ap.parse_args(argv)
    from shared.config import load_config

    load_config()  # 挑台詞要用訂閱的憑證
    if a.receipt:
        return run_job(a.episode, a.receipt, a.attempt_id)
    try:
        for path in render(a.episode, repick=a.repick, intro=a.intro, on_step=print):
            print(path)
    except Exception as error:  # noqa: BLE001 — CLI 要把原因印出來
        print(f"出圖失敗：{error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
