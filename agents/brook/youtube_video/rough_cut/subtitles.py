"""初剪第 6–9 步：補剪讀回 → 辨識 → 校對 → 字幕上時間軸（規格 §2.3）。

修修補剪好、說「補剪好了」之後，依序：

    # 6. 讀回目前的時間軸記成新的一版（要開著 Resolve；Resolve 只認 3.12 → venv-v2）
    <venv-v2 python> -m agents.brook.youtube_video.rough_cut.subtitles readback "<集數>"
    # 7. 照最新一版的剪點接出聲音、切段送 Memo 逐字辨識（一般 python）
    python -m agents.brook.youtube_video.rough_cut.subtitles recognize "<集數>"
    # 8a. 對齊稿，列出每一處不同 → subs/diffs.json
    python -m agents.brook.youtube_video.rough_cut.subtitles diff "<集數>"
    #     agent 逐處判斷，寫 subs/judgments.json：{"d001": "script" | "heard" | "<自己寫的字>"}
    #     第一集另寫 subs/judgments.haiku.json，跑 compare 列出兩邊不同的給修修裁決
    python -m agents.brook.youtube_video.rough_cut.subtitles compare "<集數>"
    # 8b. 套用判斷 → transcript.srt（交給 Director 的同一份；斷句以稿的標點優先，rough_cut/cues.py）
    python -m agents.brook.youtube_video.rough_cut.subtitles apply "<集數>"
    # 9. 從最新一版的剪點＋字幕鋪新的一條時間軸（舊的收進「舊版時間軸」bin）
    <venv-v2 python> -m agents.brook.youtube_video.rough_cut.subtitles place "<集數>"
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from agents.brook.youtube_video import timeline as tl
from agents.brook.youtube_video.rough_cut.readback import ReadbackError

SUBS = "subs"
VERSIONS_DIR = "versions"


class SubtitleError(RuntimeError):
    """訊息直接給修修看。"""


def latest_version(episode_dir: Path) -> tuple[int, Path]:
    """最新一版的剪點檔：versions/v<N>.json 最大的，沒有就是 rough_cut.json（v1）。"""
    folder = Path(episode_dir) / VERSIONS_DIR
    found = [(int(p.stem[1:]), p) for p in folder.glob("v*.json") if p.stem[1:].isdigit()]
    if found:
        return max(found)
    path = Path(episode_dir) / tl.ROUGH_CUT_FILE
    if not path.is_file():
        raise SubtitleError(f"找不到剪點 {path}（先跑初剪）")
    return 1, path


def load_version(episode_dir: Path) -> tuple[int, tl.RoughCut]:
    n, path = latest_version(episode_dir)
    data = json.loads(path.read_text(encoding="utf-8"))
    segments = tuple((int(s["src_in"]), int(s["src_out"])) for s in data["segments"])
    audio = Path(data["audio"]) if data.get("audio") else None
    return n, tl.RoughCut(media=Path(data["media"]), segments=segments, audio=audio)


# ── 6. 讀回 ────────────────────────────────────────────────────────────


def readback(episode_dir: Path) -> dict:
    from agents.brook.youtube_video.rough_cut import readback as rb
    from agents.brook.youtube_video.visuals.reframe import connect_resolve

    _, cut = load_version(episode_dir)
    resolve = connect_resolve()
    project = tl._open_project(resolve, Path(episode_dir).name)
    timeline = project.GetCurrentTimeline()
    if timeline is None:
        raise SubtitleError("Resolve 沒有打開任何時間軸")
    back = rb.read_segments(timeline, cut.media)
    path = rb.save(episode_dir, cut, back)
    seconds = sum(b - a for a, b in back.segments) / float(tl.FPS)
    return {"timeline": back.timeline, "version": path.name, "seconds": round(seconds, 2),
            "segments": len(back.segments), "others": len(back.others)}  # fmt: skip


# ── 7. 辨識 ────────────────────────────────────────────────────────────


def recognize(episode_dir: Path) -> dict:
    from agents.brook.youtube_video.rough_cut import chunks, claps, cuts, export
    from agents.brook.youtube_video.rough_cut.run import memo_prompt

    n, cut = load_version(episode_dir)
    if cut.audio is None:
        raise SubtitleError("這一版沒有處理後的聲音（audio），先跑初剪")
    work = Path(episode_dir) / SUBS / f"v{n}"
    wav = export.export(cut.audio, cut.segments, work / "audio.wav")
    samples = claps.decode_mono(wav)
    speech = cuts.speech_mask(cuts.frame_db(samples, claps.SR))
    plan = chunks.plan(speech, [])
    script_text = (Path(episode_dir) / "script.md").read_text(encoding="utf-8-sig")
    heard = chunks.recognize(wav, plan, work / "chunks", prompt=memo_prompt(script_text))
    (work / "heard.json").write_text(
        json.dumps(
            [
                {
                    "start": h.chunk.start,
                    "end": h.chunk.end,
                    "tokens": [[t.text, t.start, t.end] for t in h.tokens],
                }
                for h in heard
            ],
            ensure_ascii=False,
            indent=1,
        ),  # fmt: skip
        encoding="utf-8",
    )
    return {"version": n, "chunks": len(heard), "seconds": round(len(samples) / claps.SR, 2)}


def _load_heard(episode_dir: Path) -> tuple[int, list]:
    from agents.brook.youtube_video.rough_cut.chunks import Chunk, Heard
    from agents.brook.youtube_video.rough_cut.memo import Token

    n, _ = latest_version(episode_dir)
    path = Path(episode_dir) / SUBS / f"v{n}" / "heard.json"
    if not path.is_file():
        raise SubtitleError(f"第 {n} 版還沒辨識（先跑 recognize）")
    data = json.loads(path.read_text(encoding="utf-8"))
    return n, [
        Heard(Chunk(i, h["start"], h["end"]), tuple(Token(*t) for t in h["tokens"]))
        for i, h in enumerate(data)
    ]


# ── 8. 校對 ────────────────────────────────────────────────────────────


def _alignment(episode_dir: Path):
    from agents.brook.youtube_video.rough_cut import proofread, script

    n, heard = _load_heard(episode_dir)
    paragraphs = script.load(episode_dir)
    texts = [p.text for p in paragraphs]
    al = proofread.align(
        proofread.heard_units(heard, proofread.latin_vocab(texts)), proofread.script_units(texts)
    )
    return n, al


def diff(episode_dir: Path) -> dict:
    from agents.brook.youtube_video.rough_cut import proofread

    n, al = _alignment(episode_dir)
    items = proofread.diffs(al)
    path = Path(episode_dir) / SUBS / f"v{n}" / "diffs.json"
    proofread.save_diffs(path, items)
    todo = [d for d in items if d.decision is None]
    return {"diffs": str(path), "total": len(items), "for_agent": len(todo)}


def _judgments(path: Path) -> dict[str, str]:
    if not path.is_file():
        raise SubtitleError(f"找不到判斷檔 {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def compare(episode_dir: Path) -> dict:
    from agents.brook.youtube_video.rough_cut import proofread

    n, _ = latest_version(episode_dir)
    work = Path(episode_dir) / SUBS / f"v{n}"
    items = proofread.load_diffs(work / "diffs.json")
    a = _judgments(work / "judgments.json")
    b = _judgments(work / "judgments.haiku.json")
    rows = proofread.disagreements(items, a, b)
    lines = [
        "# 字幕校對：Sonnet 與 Haiku 意見不同的地方",
        "",
        f"共 {sum(1 for d in items if d.decision is None)} 處要判斷，意見不同 {len(rows)} 處。",
        "",
        "| # | 時間 | Memo 聽到 | 稿上 | Sonnet | Haiku | 上下文 |",
        "|---|---|---|---|---|---|---|",
    ]
    for d, x, y in rows:
        m, s = divmod(int(d.time), 60)
        lines.append(
            f"| {d.id} | {m:02d}:{s:02d} | {d.heard} | {d.script} | {x} | {y} | "
            f"…{d.before}【{d.heard}】{d.after}… |"
        )
    out = work / "對照.md"
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {"disagree": len(rows), "file": str(out)}


def apply(episode_dir: Path) -> dict:
    from agents.brook.youtube_video.rough_cut import cues as cue_split
    from agents.brook.youtube_video.rough_cut import proofread
    from shared import subtitle_finalize

    n, al = _alignment(episode_dir)
    work = Path(episode_dir) / SUBS / f"v{n}"
    items = proofread.load_diffs(work / "diffs.json")
    decided = _judgments(work / "judgments.json")
    missing = [d.id for d in items if d.decision is None and d.id not in decided]
    if missing:
        raise SubtitleError(f"還有 {len(missing)} 處沒判斷：{', '.join(missing[:10])}")
    units = proofread.apply(al, decided, items)
    cues = cue_split.build(units)
    cues, stats = subtitle_finalize.finalize_cues(cues)
    srt = Path(episode_dir) / tl.SRT_FILE
    srt.write_text(subtitle_finalize.format_srt(cues), encoding="utf-8")
    return {"srt": str(srt), "cues": len(cues), "silences": len(stats.get("true_silences", []))}


# ── 9. 上時間軸 ────────────────────────────────────────────────────────


def place(episode_dir: Path) -> dict:
    from agents.brook.youtube_video.visuals.reframe import connect_resolve

    n, cut = load_version(episode_dir)
    srt = Path(episode_dir) / tl.SRT_FILE
    if not srt.is_file():
        raise SubtitleError(f"找不到字幕 {srt}（先跑 apply）")
    name = f"v{n + 1} 字幕"
    return tl.build_version(connect_resolve(), Path(episode_dir), cut, srt, name)


STAGES = {
    "readback": readback,
    "recognize": recognize,
    "diff": diff,
    "compare": compare,
    "apply": apply,
    "place": place,
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="初剪第 6–9 步：讀回、辨識、校對、字幕上軌")
    parser.add_argument("stage", choices=list(STAGES))
    parser.add_argument("episode", type=Path)
    args = parser.parse_args(argv)
    try:
        out = STAGES[args.stage](args.episode)
    except (SubtitleError, tl.TimelineError, ReadbackError, ValueError) as exc:
        print(f"✗ {exc}", file=sys.stderr)
        return 1
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
