"""初剪第 1–4 步：稿快照 → 聲音（Auphonic）→ 找剪點 → 縮停頓 → rough_cut.json＋剪輯報告。

    <venv-v2 python> -m agents.brook.youtube_video.rough_cut.run "G:/Footages/<集數>"
        --script "<稿.md>"

集數資料夾裡放修修的錄影（一個檔，修修：「基本上錄影就只會有一個檔而已」）。產出都在集數資料夾：
- `script.md`（稿快照）、`audio_processed.wav`（Auphonic 處理後，時間＝原始錄影）
- `rough_cut.json`（剪點，`timeline.py` 用它鋪「v1 初剪」）、`剪輯報告.md`（給修修補剪）
- `rough_cut_work/`（中間檔：原始音軌、拍手、Memo 分段辨識；重跑時沿用）
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import asdict
from fractions import Fraction
from pathlib import Path

from agents.brook.youtube_video.rough_cut import audio, chunks, claps, cuts, memo, repeats, script
from agents.brook.youtube_video.timeline import ROUGH_CUT_FILE, ROUGH_CUT_SCHEMA

WORK = "rough_cut_work"
PROCESSED = "audio_processed.wav"
REPORT = "剪輯報告.md"
VIDEO_SUFFIXES = {".mp4", ".mov", ".mxf", ".mkv"}
FPS = Fraction(30000, 1001)


class RoughCutError(RuntimeError):
    """訊息直接給修修看。"""


def find_media(episode_dir: Path) -> Path:
    videos = [
        p
        for p in sorted(episode_dir.iterdir())
        if p.is_file() and p.suffix.lower() in VIDEO_SUFFIXES
    ]
    if len(videos) != 1:
        names = "、".join(p.name for p in videos) or "沒有"
        raise RoughCutError(f"集數資料夾裡要剛好一個錄影檔，現在是：{names}（用 --media 指定）")
    return videos[0]


def memo_prompt(script_text: str) -> str:
    """給 Memo 的提示：稿裡的書名和英文專有名詞（辨識比較不會寫錯）。"""
    names = re.findall(r"《([^》]+)》", script_text)
    names += re.findall(r"[A-Za-z][A-Za-z0-9.\-]+(?:\s[A-Z][A-Za-z0-9.\-]+)*", script_text)
    seen: list[str] = []
    for n in names:
        if n not in seen and len(n) > 1:
            seen.append(n)
    return " ".join(seen[:30])


# ── 時間換算：原始錄影 → v1 時間軸 ─────────────────────────────────────


def to_timeline_sec(src_sec: float, segments: list[tuple[int, int]]) -> float:
    """原始錄影的秒數換成 v1 時間軸上的秒數；落在剪掉的地方就給接縫的位置。"""
    frame = Fraction(src_sec) * FPS
    acc = 0
    for a, b in segments:
        if frame < a:
            return float(acc / FPS)
        if frame < b:
            return float((acc + frame - a) / FPS)
        acc += b - a
    return float(acc / FPS)


def clock(sec: float) -> str:
    m, s = divmod(int(round(sec)), 60)
    return f"{m:02d}:{s:02d}"


# ── 報告 ───────────────────────────────────────────────────────────────


def group_redos(redos: list[cuts.Redo], gap: float = 1.0) -> list[list[cuts.Redo]]:
    """同一個接縫連拍好幾次手（剪的範圍重疊或幾乎相連）併成一處。"""
    groups: list[list[cuts.Redo]] = []
    for r in sorted(redos, key=lambda r: r.cut_in):
        if groups and r.cut_in <= max(x.cut_out for x in groups[-1]) + gap:
            groups[-1].append(r)
        else:
            groups.append([r])
    return groups


def write_report(
    episode_dir: Path,
    media: Path,
    result: cuts.RoughCutResult,
    suspects: list[repeats.Suspect],
    alignment: list[dict],
) -> Path:
    segs = result.segments
    t = lambda sec: clock(to_timeline_sec(sec, segs))  # noqa: E731
    content = [r for r in result.redos if r.restart]
    groups = group_redos(content)
    lines = [
        f"# 剪輯報告：{episode_dir.name}",
        "",
        f"原始錄影 `{media.name}` {clock(result.source_sec)} → v1 初剪 {clock(result.kept_sec)}。"
        f"剪掉重講 {len(groups)} 處（拍手 {len(content)} 次）、"
        f"縮短停頓 {result.pauses_shortened} 處。"
        "時間都是 **v1 初剪時間軸** 上的分:秒（從時間軸開頭算）。",
        "",
        "## 要你看的",
        "",
    ]
    todo = []
    for u in result.unresolved:
        if any(r.cut_in <= u.clap <= r.cut_out for r in content):
            continue  # 這次拍手已經被前後的重講一起剪掉了
        todo.append(
            (u.clap, f"- **{t(u.clap)}** 有拍手但沒剪內容：{u.reason}。拍手後講的是「{u.heard}」")
        )
    for s in suspects:
        heard = s.heard if len(s.heard) <= 50 else s.heard[:50] + "…"
        todo.append((s.start, f"- **{t(s.start)}** {s.kind}：「{heard}」"))
    if todo:
        lines += [line for _, line in sorted(todo)]
    else:
        lines.append("沒有。")
    lines += ["", "## 已經剪掉的重講", ""]
    for g in groups:
        cut_in, cut_out = min(r.cut_in for r in g), max(r.cut_out for r in g)
        claps_note = f"，拍手 {len(g)} 次" if len(g) > 1 else ""
        lines.append(
            f"- {t(cut_out)}：剪掉原始錄影 {clock(cut_in)}–{clock(cut_out)}"
            f"（{cut_out - cut_in:.1f} 秒{claps_note}），從「{g[-1].restart}」重講"
        )
    if not groups:
        lines.append("沒有。")
    lines += [
        "",
        "## 聲音",
        "",
        "Auphonic 處理後的聲音跟原始錄影比對："
        + "、".join(f"{c['at_sec']:.0f} 秒差 {c['offset_sec'] * 1000:+.1f}ms" for c in alignment),
        "",
    ]
    path = episode_dir / REPORT
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


# ── 主流程 ─────────────────────────────────────────────────────────────


def run(episode_dir: Path, script_source: Path | None, media: Path | None = None) -> dict:
    episode_dir = Path(episode_dir)
    if not episode_dir.is_dir():
        raise RoughCutError(f"找不到集數資料夾 {episode_dir}")
    work = episode_dir / WORK
    work.mkdir(exist_ok=True)

    # 1. 稿快照
    snap = episode_dir / script.SNAPSHOT_FILE
    if not snap.is_file():
        if script_source is None:
            raise RoughCutError("集數資料夾還沒有稿的快照，要用 --script 指定稿")
        script.snapshot(script_source, episode_dir)
    script_text = snap.read_text(encoding="utf-8-sig")
    paragraphs = script.parse(script_text)

    # 2. 聲音：原始音軌 → Auphonic → 驗證對得上
    media = Path(media) if media else find_media(episode_dir)
    raw = audio.extract(media, work / "raw.wav")
    processed = audio.auphonic(raw, episode_dir / PROCESSED)
    alignment = audio.verify_alignment(processed, raw)

    # 3. 拍手（原始音軌）＋分段辨識
    samples = claps.decode_mono(raw)
    found = claps.detect(samples)
    (work / "claps.json").write_text(
        json.dumps([asdict(c) for c in found], ensure_ascii=False, indent=1), encoding="utf-8"
    )
    speech = cuts.speech_mask(cuts.frame_db(samples, claps.SR))
    plan = chunks.plan(speech, found)
    heard = chunks.recognize(raw, plan, work / "chunks", prompt=memo_prompt(script_text))
    (work / "heard.json").write_text(
        json.dumps(
            [{"start": h.chunk.start, "end": h.chunk.end, "text": h.text} for h in heard],
            ensure_ascii=False,
            indent=1,
        ),
        encoding="utf-8",
    )

    # 3–4. 剪點＋縮停頓
    result = cuts.rough_cut(heard, found, speech)
    script_chars = "".join(p.chars for p in paragraphs)
    suspects = repeats.find(heard, result.redos, script_chars, script.headings(script_text))

    rough = {
        "schema": ROUGH_CUT_SCHEMA,
        "fps": "30000/1001",
        "media": str(media).replace("\\", "/"),
        "audio": str(processed).replace("\\", "/"),
        "made_from": "初剪 skill（拍手剪重講、停頓超過 0.5 秒縮成 0.25 秒）",
        "segments": [{"src_in": a, "src_out": b} for a, b in result.segments],
        "redos": [asdict(r) for r in result.redos],
        "unresolved": [asdict(u) for u in result.unresolved],
    }
    (episode_dir / ROUGH_CUT_FILE).write_text(
        json.dumps(rough, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    report = write_report(episode_dir, media, result, suspects, alignment)
    return {
        "source_sec": result.source_sec,
        "kept_sec": result.kept_sec,
        "segments": len(result.segments),
        "redos": sum(1 for r in result.redos if r.restart),
        "unresolved": len(result.unresolved),
        "suspects": len(suspects),
        "report": str(report),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="初剪：找剪點、縮停頓、出剪輯報告")
    parser.add_argument("episode", type=Path, help="集數資料夾（放錄影檔）")
    parser.add_argument("--script", type=Path, help="稿（Obsidian 的 .md）；第一次跑要給")
    parser.add_argument("--media", type=Path, help="錄影檔（資料夾裡不只一個影片時）")
    args = parser.parse_args(argv)
    from shared.config import load_config

    load_config()  # 載入 .env（Auphonic 帳號）
    try:
        out = run(args.episode, args.script, args.media)
    except (RoughCutError, script.ScriptError, audio.AudioError, memo.MemoError) as exc:
        print(f"✗ {exc}", file=sys.stderr)
        return 1
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
