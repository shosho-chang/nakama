"""resolve-project：episode 資料夾 → DaVinci Resolve 專案（影片 + 校正字幕上 timeline）。

需求（修修 2026-07-25）：字幕校對完成後，一鍵生成可直接打開的 Resolve 專案——
project 名稱 = episode 資料夾名（如「20260723 謝伯讓」），timeline 上已擺好
主影片與校正後字幕。

前提：
- **DaVinci Resolve Studio**（外部 scripting 為 Studio 功能）且 Resolve 正在執行
- episode 已跑完 subtitle-correct（`transcript.srt` 存在）

佈局：
- Media pool：主影片 + `Cameras` bin（Video/ 全部機位）+ `Audio` bin（Live-Mix 等）
- Timeline（同 project 名）：V1 = 主影片；A1 = `normalized.wav`（Auphonic 處理後、
  與原始錄影同起點）——episode 根目錄沒有 normalized.wav 時退回影片內嵌音軌；
  subtitle 軌 = transcript.srt。既有 timeline 用 `--swap-audio` 把內嵌音軌換掉
- 主影片選擇：episode 根目錄的 `Default_*.mp4`（program feed），沒有則取
  Video/ 中時長最接近字幕音檔的檔案；`--video` 可覆寫

- 字幕待確認 marker（ADR-063 v2/v3）：release 把「沒有任何來源支持的 Memo 文字」
  列進 review_items（v3 畫面上已換成最接近雙 ASR 的校對候選；marker note 第一行
  「畫面字幕」、有 Reader C 提案就加「判讀」）——完整建立時在**主影片 media-pool
  clip** 上打紅色 clip marker（不是 timeline marker：修修會剪 timeline，clip marker
  跟著素材走）；既有專案用 `--review-markers` 只補 marker

用法：
    python scripts/build_resolve_project.py "G:/footages/20260723 謝伯讓"
    python scripts/build_resolve_project.py <episode> --video <path> --dry-run
    python scripts/build_resolve_project.py <episode> --review-markers
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import math
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agents.brook.script_video.subtitle_handoff import (  # noqa: E402
    HASH_BOUND_RELEASE_MODES,
    Stage5MemoDualAuditReleaseHandoff,
    Stage5SubtitleContractError,
    Stage5SubtitleRequest,
    Stage5SubtitleSelection,
)
from shared.resolve_append import append_checked  # noqa: E402
from shared.subtitle_corrections import (  # noqa: E402
    apply_corrections_text,
    open_for_release,
)
from shared.subtitle_finalize import (  # noqa: E402
    finalize_srt_file,
    format_srt,
    parse_srt_text,
    space_han_latin_srt_file,
    strip_fillers_srt_file,
)
from shared.subtitle_long_cues import (  # noqa: E402
    find_long_cues,
    qwen_aligner,
    read_manual_splits,
    split_long_cues,
)

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

logger = logging.getLogger("resolve_project")

DEFAULT_SCRIPT_API = r"C:\ProgramData\Blackmagic Design\DaVinci Resolve\Support\Developer\Scripting"
DEFAULT_SCRIPT_LIB = r"C:\Program Files\Blackmagic Design\DaVinci Resolve\fusionscript.dll"
SUBTITLE_NAME = "transcript.srt"
# 版本化 SRT 複本目錄（Resolve 依路徑快取，同路徑重匯拿到舊內容）
RESOLVE_SUBS_DIR = "subs/resolve_subs"
LONG_CUES_NAME = "long-cues.txt"
LONG_CUES_HEADER = (
    "# 太長的字幕，一行一句，| 是切點。切得不順就移動 |，字不要改。建 Resolve 專案時照這份切。\n"
)
RESOLVE_LINEAGE_RECEIPT = Path(".stage5") / "resolve-project-lineage.v1.json"
RESOLVE_LINEAGE_CONTRACT = "podcast-resolve-project-subtitle-lineage-v1"
# 字幕樣式模板（DRT）：帶著已套用 preset（如「Shosho YT」）的空字幕軌。
# API 不開放 subtitle style preset，樣式只能靠 DRT 模板攜帶——
# 用 --make-template 從「已手動套好樣式」的 timeline 產生一次，之後全自動
DEFAULT_TEMPLATE = (
    Path(__file__).resolve().parent.parent / "data" / "resolve" / "subtitle-template.drt"
)
# 短片直式專用模板（修修「short」preset：字級 50、位置上移）——與長片
# 樣式分家（2026-07-26 十輪）。缺檔時退回主模板
DEFAULT_TEMPLATE_SHORT = (
    Path(__file__).resolve().parent.parent / "data" / "resolve" / "subtitle-template-short.drt"
)


def _template_path() -> Path:
    return Path(os.environ.get("RESOLVE_SUBTITLE_TEMPLATE") or DEFAULT_TEMPLATE)


def _template_path_short() -> Path:
    env = os.environ.get("RESOLVE_SUBTITLE_TEMPLATE_SHORT")
    if env:
        return Path(env)
    if DEFAULT_TEMPLATE_SHORT.exists():
        return DEFAULT_TEMPLATE_SHORT
    return _template_path()  # 短模板尚未產生 → 退回主模板（樣式舊但不裸奔）


def _subtitle_lineage(subtitle: Stage5SubtitleSelection) -> dict:
    return subtitle.identity()


def _canonical_json(payload: dict) -> bytes:
    return json.dumps(
        payload,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _resolve_lineage_receipt_path(episode_dir: Path) -> Path:
    return episode_dir.resolve() / RESOLVE_LINEAGE_RECEIPT


def _write_resolve_lineage_receipt(
    episode_dir: Path,
    *,
    project_name: str,
    timeline_name: str,
    subtitle: Stage5SubtitleSelection,
) -> Path:
    unsigned = {
        "schema_version": 1,
        "contract": RESOLVE_LINEAGE_CONTRACT,
        "project_name": project_name,
        "timeline_name": timeline_name,
        "subtitle_lineage": _subtitle_lineage(subtitle),
    }
    payload = {**unsigned, "content_hash": _sha256(_canonical_json(unsigned))}
    encoded = _canonical_json(payload)
    path = _resolve_lineage_receipt_path(episode_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=path.parent,
    )
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_name, path)
    finally:
        Path(temporary_name).unlink(missing_ok=True)
    return path


def _verify_resolve_lineage_receipt(
    episode_dir: Path,
    *,
    project_name: str,
    timeline_name: str,
    subtitle: Stage5SubtitleSelection,
) -> Path:
    path = _resolve_lineage_receipt_path(episode_dir)
    try:
        raw = path.read_bytes()
        payload = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise Stage5SubtitleContractError(
            "existing Resolve timeline lacks a valid subtitle lineage receipt"
        ) from exc
    required = {
        "schema_version",
        "contract",
        "project_name",
        "timeline_name",
        "subtitle_lineage",
        "content_hash",
    }
    if not isinstance(payload, dict) or set(payload) != required:
        raise Stage5SubtitleContractError("Resolve subtitle lineage receipt schema drift")
    if _canonical_json(payload) != raw:
        raise Stage5SubtitleContractError("Resolve subtitle lineage receipt is not canonical")
    unsigned = {key: value for key, value in payload.items() if key != "content_hash"}
    if payload.get("content_hash") != _sha256(_canonical_json(unsigned)):
        raise Stage5SubtitleContractError("Resolve subtitle lineage receipt content hash mismatch")
    if (
        payload.get("schema_version") != 1
        or payload.get("contract") != RESOLVE_LINEAGE_CONTRACT
        or payload.get("project_name") != project_name
        or payload.get("timeline_name") != timeline_name
        or payload.get("subtitle_lineage") != _subtitle_lineage(subtitle)
    ):
        raise Stage5SubtitleContractError(
            "existing Resolve timeline subtitle lineage differs from this release"
        )
    return path


def _versioned_srt(
    episode_dir: Path,
    *,
    subtitle: Stage5SubtitleSelection,
) -> Path:
    """把最新 transcript.srt 定版成遞增版本檔（顯示層副本），回傳新路徑。

    Resolve 的 media pool 依「檔案路徑」快取——transcript.srt 內容更新後
    用同路徑 ImportMedia 會拿回舊 item。每次匯入都用新路徑的複本繞開快取；
    複本要保留（media pool item 引用該檔），佔用極小（純文字）。

    複本同時套修修 2026-08-05 字幕定版兩規則（句尾零標點 + cue 間 ≤3s
    空隙補平連續顯示）——transcript.srt 本體不動，工作真值必須貼語音。
    """
    src = subtitle.srt_path
    out_dir = episode_dir / RESOLVE_SUBS_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    n = 1
    while (out_dir / f"transcript_r{n:03d}.srt").exists():
        n += 1
    dst = out_dir / f"transcript_r{n:03d}.srt"
    if subtitle.mode in HASH_BOUND_RELEASE_MODES:
        _write_release_display_copy(episode_dir, src, dst)
        _split_long_cues_file(episode_dir, dst)
        return dst
    stats = finalize_srt_file(src, dst)
    msg = f"字幕定版: 尾標點剝 {stats['stripped']} 句、空隙補平 {stats['closed']} 處"
    if stats.get("reboundary_moved"):
        msg += f"、切點重修 {stats['reboundary_moved']} 處"
    if stats["true_silences"]:
        msg += f"、>3s 真靜默不補 {len(stats['true_silences'])} 處（字幕該消失）"
    if stats.get("bad_boundaries"):
        msg += f"、⚠️ 斷句疑點 {len(stats['bad_boundaries'])} 處（不准默默出貨——列出待修）"
        for f in stats["bad_boundaries"][:5]:
            logger.warning(f"斷句疑點 cue{f['cue']}: …{f['tail']}｜{f['head']}…（{f['reason']}）")
    logger.info(msg)
    return dst


def _write_release_display_copy(episode_dir: Path, src: Path, dst: Path) -> None:
    # Hash-bound release 不跑完整定版（標點／空隙屬顯示層處理，會默默改動
    # 已審核文字）。但語助詞清理是修修 2026-09-03 的明示編輯決策，套用並
    # 報數；release.srt 本體不動，lineage 仍綁來源 release identity。
    #
    # 人工勘誤（修修 2026-09-11 定的流程）走同一條顯示層，且**先於**語助詞
    # 清理：勘誤單上的 cue 編號與原文都是對著 release.srt 抄的，清理會刪 cue
    # 也會改字，跑完就對不上了。沒有勘誤檔是常態，不是錯誤。
    corrections = open_for_release(episode_dir, release_srt=src)
    if corrections is not None:
        corrected, applied = apply_corrections_text(
            src.read_text(encoding="utf-8-sig"), corrections
        )
        dst.write_text(corrected, encoding="utf-8")
        src = dst
        logger.info(
            "人工勘誤：套用 %d 筆（具名 %s，release %s）",
            applied["corrections_applied"],
            corrections.attested_by,
            corrections.release_srt_sha256[:12],
        )
    stats = strip_fillers_srt_file(src, dst)
    # 半形↔漢字之間補空白（修修 2026-09-11：「AI5分鐘 全部連在一起，觀眾看不懂」）。
    # 純顯示層、冪等，放在最後一關，對 release 與人工勘誤都不回頭影響。
    spacing = space_han_latin_srt_file(dst, dst)
    if spacing["spaced"]:
        logger.info("半形空白：補了 %d 句", spacing["spaced"])
    logger.info(
        "Hash-bound 字幕：語助詞清理 %d → %d 句（整條刪 %d、刪字保句 %d）",
        stats["cues_in"],
        stats["cues"],
        stats["filler_cues_dropped"],
        stats["filler_stripped"],
    )


def _display_cues(episode_dir: Path, subtitle: Stage5SubtitleSelection) -> list:
    """上 timeline 的字幕副本（切長句之前），不留檔。"""
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "display.srt"
        _write_release_display_copy(episode_dir, subtitle.srt_path, copy)
        return parse_srt_text(copy.read_text(encoding="utf-8-sig"))


def _split_long_cues_file(episode_dir: Path, srt: Path) -> None:
    """顯示副本的最後一關：切開太長的句子（修修 2027-01-01）。

    切不了（沒有 normalized.wav、對齊模型不能用）不擋建置，但一定要講——
    漏報的話，他校對時才會自己發現。
    """
    cues = parse_srt_text(srt.read_text(encoding="utf-8-sig"))
    long = find_long_cues(cues)
    if not long:
        return
    audio = _normalized_audio(episode_dir)
    if audio is None:
        logger.warning("長句 %d 句沒有切：找不到 normalized.wav", len(long))
        return
    manual = read_manual_splits(episode_dir / RESOLVE_SUBS_DIR / LONG_CUES_NAME)
    try:
        out, stats = split_long_cues(cues, qwen_aligner(audio), manual=manual)
    except Exception:
        logger.exception("長句 %d 句沒有切：對齊失敗", len(long))
        return
    srt.write_text(format_srt(out), encoding="utf-8")
    logger.info("長句：%d 句切開 %d 句", stats["long"], stats["split"])
    for start, _, text in stats["left"]:
        logger.warning("長句沒切開 %s：%s", _clock(start), text)


def _clock(seconds: float) -> str:
    return f"{int(seconds // 3600)}:{int(seconds // 60 % 60):02d}:{int(seconds % 60):02d}"


def review_long_cues(episode_dir: Path, subtitle: Stage5SubtitleSelection) -> dict:
    """列出所有長句與切點，寫成可改的文字檔。不碰 Resolve。

    已經在檔案裡的句子（可能改過切點）原樣保留，只補上新的。
    """
    path = episode_dir / RESOLVE_SUBS_DIR / LONG_CUES_NAME
    audio = _normalized_audio(episode_dir)
    if audio is None:
        raise FileNotFoundError(f"找不到 {episode_dir / 'normalized.wav'}（先跑 audio-prep）")
    manual = read_manual_splits(path)
    cues = _display_cues(episode_dir, subtitle)
    _, stats = split_long_cues(cues, qwen_aligner(audio), manual=manual)
    added = []
    for parts in stats["parts"]:
        key = "".join("".join(parts).split())
        if key not in manual and " | ".join(parts) not in added:
            added.append(" | ".join(parts))
    path.parent.mkdir(parents=True, exist_ok=True)
    old = path.read_text(encoding="utf-8-sig") if path.exists() else LONG_CUES_HEADER
    path.write_text(old.rstrip("\n") + "\n" + "".join(f"{x}\n" for x in added), encoding="utf-8")
    print(path.read_text(encoding="utf-8"))
    return {
        "path": str(path),
        "long": stats["long"],
        "added": len(added),
        "left": [f"{_clock(start)} {text}" for start, _, text in stats["left"]],
    }


def _versioned_srt_exact(episode_dir: Path, source: Path) -> Path:
    """Return an audited SRT unchanged for a first-time Resolve import.

    The reviewed V2 file already has a unique path.  Importing it directly
    avoids both Resolve's same-path cache and an unnecessary write beside the
    episode media on a different volume.
    """
    if not source.exists():
        raise FileNotFoundError(f"audited subtitle not found: {source}")
    logger.info("Using audited SRT unchanged: %s", source)
    return source


def _probe(path: Path) -> dict:
    r = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=r_frame_rate,width,height",
            "-show_entries",
            "format=duration",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    data = json.loads(r.stdout or "{}")
    stream = (data.get("streams") or [{}])[0]
    num, _, den = (stream.get("r_frame_rate") or "30/1").partition("/")
    fps = float(num) / float(den or 1)
    return {
        "fps": fps,
        "width": stream.get("width"),
        "height": stream.get("height"),
        "duration": float((data.get("format") or {}).get("duration") or 0),
    }


REVIEW_MARKER_COLOR = "Red"
REVIEW_MARKER_PREFIX = "字幕待確認 cue "


def review_marker_specs(review_items: list[dict] | tuple[dict, ...], fps: float) -> list[dict]:
    """Release v2/v3 `review_items` → main-video clip marker specs (pure; unit-tested).

    Frame = round(start_ms × fps / 1000) on the main-video clip's own frame clock;
    the main video and normalized.wav share their start point (修修 2026-07-25), so
    release cue times map straight onto the source clip.  Duration covers at least
    the flagged cue span (≥ 1 frame).
    """
    if not fps or fps <= 0:
        raise ValueError(f"marker fps must be positive: {fps!r}")
    specs: list[dict] = []
    for item in review_items:
        start_ms, end_ms = item["start_ms"], item["end_ms"]
        frame = round(start_ms * fps / 1000)
        end_frame = math.ceil(end_ms * fps / 1000)
        cues = item["cue_numbers"]
        cue_label = str(cues[0]) if len(cues) == 1 else f"{cues[0]}-{cues[-1]}"
        lines = [
            f"Memo：{item['original']}",
            f"校對：{'／'.join(item['candidates']) or '（無候選）'}",
            f"Faster：{item['faster_observation'] or '（無語音）'}",
            f"Qwen：{item['qwen_observation'] or '（無語音）'}",
        ]
        # v3：畫面上實際顯示的字（校對候選或 Memo）放第一行；Reader C 有提案就附上。
        if "shown_text" in item:
            lines.insert(0, f"畫面字幕：{item['shown_text']}")
        if item.get("reading_proposed"):
            lines.append(f"判讀：{item['reading_proposed']} ({item['reading_confidence']})")
        note = "\n".join(lines)
        specs.append(
            {
                "frame": frame,
                "color": REVIEW_MARKER_COLOR,
                "name": f"{REVIEW_MARKER_PREFIX}{cue_label}",
                "note": note,
                "duration": max(1, end_frame - frame),
                "custom_data": item["component_id"],
            }
        )
    return specs


def _release_review_items(subtitle: Stage5SubtitleSelection) -> tuple[dict, ...]:
    """v2/v3 release 的待確認清單；v1／degraded／legacy 一律沒有。"""
    handoff = subtitle.handoff
    if not isinstance(handoff, Stage5MemoDualAuditReleaseHandoff):
        return ()
    return handoff.review_items


def _clip_fps(item, project) -> float:
    """主影片 clip 自己的幀率；讀不到退回 timeline 幀率。"""
    for raw in (
        (item.GetClipProperty("FPS") if item else None),
        project.GetSetting("timelineFrameRate"),
    ):
        try:
            fps = float(str(raw).split()[0])
        except (TypeError, ValueError, IndexError):
            continue
        if fps > 0:
            return fps
    raise SystemExit("讀不到主影片與 timeline 的幀率，無法換算 marker 位置")


def add_review_markers(project, main_item, review_items) -> dict:
    """在主影片 media-pool clip 上打「字幕待確認」marker（冪等：同 frame 已有就跳過）。"""
    if not review_items:
        return {"review_items": 0, "markers_added": 0, "markers_existing": 0}
    if main_item is None:
        raise SystemExit("找不到主影片的 media-pool clip，無法打字幕待確認 marker")
    fps = _clip_fps(main_item, project)
    existing = set((main_item.GetMarkers() or {}).keys())
    added = skipped = 0
    for spec in review_marker_specs(review_items, fps):
        if spec["frame"] in existing:
            skipped += 1
            continue
        ok = main_item.AddMarker(
            spec["frame"],
            spec["color"],
            spec["name"],
            spec["note"],
            spec["duration"],
            spec["custom_data"],
        )
        if not ok:
            raise SystemExit(f"字幕待確認 marker 打不上去：{spec['name']}（frame {spec['frame']}）")
        existing.add(spec["frame"])
        added += 1
    logger.info(f"字幕待確認 marker：新增 {added}、已存在 {skipped}（共 {len(review_items)} 處）")
    return {"review_items": len(review_items), "markers_added": added, "markers_existing": skipped}


def _find_media_pool_item(folder, path: Path):
    """遞迴找 file path 等於 `path` 的 media-pool clip。"""
    target = os.path.normcase(str(path.resolve()))
    for clip in folder.GetClipList() or []:
        clip_path = clip.GetClipProperty("File Path") or ""
        if clip_path and os.path.normcase(str(Path(clip_path).resolve())) == target:
            return clip
    for sub in folder.GetSubFolderList() or []:
        found = _find_media_pool_item(sub, path)
        if found is not None:
            return found
    return None


def review_markers_only(
    episode_dir: Path,
    *,
    video: Path | None = None,
    subtitle_request: Stage5SubtitleRequest | None = None,
) -> dict:
    """既有專案只補字幕待確認 marker——不建 project、不動 timeline。"""
    subtitle = (subtitle_request or Stage5SubtitleRequest()).open(episode_dir)
    review_items = _release_review_items(subtitle)
    project_name = episode_dir.name
    if not review_items:
        logger.info("這份 release 沒有字幕待確認項目（v1 release 或零待確認）")
        return {"project": project_name, "status": "no-review-items", "review_items": 0}
    main_video = find_main_video(episode_dir, video)
    resolve = connect_resolve()
    pm = resolve.GetProjectManager()
    project = pm.GetCurrentProject()
    if project is None or project.GetName() != project_name:
        project = pm.LoadProject(project_name)
    if project is None:
        raise SystemExit(
            f"project「{project_name}」不存在，先跑完整建立（--review-markers 不建專案）"
        )
    main_item = _find_media_pool_item(project.GetMediaPool().GetRootFolder(), main_video)
    result = add_review_markers(project, main_item, review_items)
    pm.SaveProject()
    return {"project": project_name, "status": "review-markers", **result}


def _normalized_audio(episode_dir: Path) -> Path | None:
    """episode 根目錄的 normalized.wav（audio-prep 產出、與原始錄影同起點）。"""
    p = episode_dir / "normalized.wav"
    return p if p.exists() else None


def find_main_video(episode_dir: Path, override: Path | None) -> Path:
    if override:
        if not override.exists():
            raise FileNotFoundError(f"--video 指定的檔案不存在: {override}")
        return override
    defaults = sorted(episode_dir.glob("Default_*.mp4"))
    if defaults:
        return defaults[0]
    video_dir = next(
        (d for d in episode_dir.iterdir() if d.is_dir() and d.name.lower() == "video"), None
    )
    candidates = sorted(video_dir.glob("*.mp4")) if video_dir else []
    if not candidates:
        raise FileNotFoundError(f"找不到主影片（{episode_dir} 無 Default_*.mp4 或 Video/*.mp4）")
    return candidates[0]


def connect_resolve():
    """連上執行中的 DaVinci Resolve（Studio）。回傳 resolve 物件。"""
    api = os.environ.get("RESOLVE_SCRIPT_API", DEFAULT_SCRIPT_API)
    lib = os.environ.get("RESOLVE_SCRIPT_LIB", DEFAULT_SCRIPT_LIB)
    os.environ["RESOLVE_SCRIPT_API"] = api
    os.environ["RESOLVE_SCRIPT_LIB"] = lib
    sys.path.append(str(Path(api) / "Modules"))
    try:
        import DaVinciResolveScript as dvr
    except ImportError as e:
        raise SystemExit(f"找不到 DaVinciResolveScript（RESOLVE_SCRIPT_API={api}）: {e}")
    resolve = dvr.scriptapp("Resolve")
    if resolve is None:
        raise SystemExit(
            "無法連上 DaVinci Resolve：請確認 (1) Resolve 正在執行 "
            "(2) 是 Studio 版 (3) Preferences → System → General → "
            "External scripting using 設為 Local"
        )
    product = resolve.GetProductName()
    if "Studio" not in product:
        logger.warning(f"偵測到 {product}（非 Studio），外部 scripting 可能受限")
    logger.info(f"已連上 {product} {resolve.GetVersionString()}")
    return resolve


def apply_project_settings(project, info: dict) -> None:
    """把主影片探到的規格寫進 project 設定。

    **播放幀率一定要跟著 timeline 幀率走。** 不設的話它停在 Resolve 的預設 24，
    而 timeline 是 30——沒有自己覆寫 `useCustomSettings` 的 timeline 就繼承 24，
    等於用 24 播 30 的素材：畫面一格一格頓、聲音斷續，而且沒有任何錯誤訊息。
    2026-09-18 謝伯讓集為此耗掉一個上午，量出來的 project 正是
    timelineFrameRate 30 / timelinePlaybackFrameRate 24。

    設在 project 層就夠了——這個 project 底下的 timeline 一次解決，不需要逐條
    去翻 `useCustomSettings`。
    """
    fps_str = f"{info['fps']:.3f}".rstrip("0").rstrip(".")
    project.SetSetting("timelineFrameRate", fps_str)
    project.SetSetting("timelinePlaybackFrameRate", fps_str)
    if info["width"] and info["height"]:
        project.SetSetting("timelineResolutionWidth", str(info["width"]))
        project.SetSetting("timelineResolutionHeight", str(info["height"]))
    # 素材比例跟 timeline 不合時，用「填滿並裁切」而不是預設的「縮到能放進去」。
    # Envato 的 stock 常是 DCI 4K（4096×2160，1.896:1），放進 16:9 timeline 用
    # scaleToFit 就會上下留黑邊——修修 2026-09-08：「第一個的 resolution 不對，
    # 上下都有沒蓋滿畫面的部分」。DCI→16:9 只要左右各裁約 3%，不會傷到構圖。
    project.SetSetting("timelineInputResMismatchBehavior", "centerCrop")


def timeline_from_template(project, media_pool, template: Path, name: str, fill):
    """從 DRT 模板匯入 timeline、改名、填入主影片；填不進去就丟掉重匯一次。

    ⛔ 2026-10-08（20261001 洪瀞）實測：建置當下匯入的模板 timeline 可能**整條卡死**——
    之後對它 append 幾次都回 `[None]`，等幾分鐘也一樣；同一個 project、同一個模板、
    同一支主影片，**重新匯入一條**就立刻放得上去（5/5）。所以對同一條 timeline 加大
    重試沒用（8/05 安吉集、9/03 蘇予昕都當成時序問題放寬重試），要換一條新的。

    模板匯入失敗回 None，讓呼叫端退回無樣式建立（既有行為）；重匯後仍失敗就 fail loud。
    """
    for attempt in (1, 2):
        timeline = media_pool.ImportTimelineFromFile(str(template), {})
        if timeline is None:
            if attempt == 1:
                return None
            raise SystemExit(f"模板重新匯入失敗（{template}）")
        if not timeline.SetName(name):
            logger.warning(f"timeline 改名失敗，保留模板名「{timeline.GetName()}」")
        project.SetCurrentTimeline(timeline)
        try:
            fill(timeline)
            return timeline
        except SystemExit as exc:
            if attempt == 2:
                raise
            logger.warning(f"模板 timeline 卡住（{exc}）——刪掉重新匯入一次")
            if not media_pool.DeleteTimelines([timeline]):
                raise SystemExit("卡住的模板 timeline 刪除失敗，無法重新匯入") from exc
    raise AssertionError("unreachable")


def build_project(
    episode_dir: Path,
    *,
    video: Path | None = None,
    subtitle: Path | None = None,
    dry_run: bool = False,
    subtitle_request: Stage5SubtitleRequest | None = None,
) -> dict:
    subtitle = (subtitle_request or Stage5SubtitleRequest()).open(
        episode_dir,
    )
    project_name = episode_dir.name
    srt_path = subtitle.srt_path

    main_video = find_main_video(episode_dir, video)
    info = _probe(main_video)
    video_dir = next(
        (d for d in episode_dir.iterdir() if d.is_dir() and d.name.lower() == "video"), None
    )
    cameras = [p for p in sorted(video_dir.glob("*.mp4")) if p != main_video] if video_dir else []
    audio_dir = next(
        (d for d in episode_dir.iterdir() if d.is_dir() and d.name.lower() == "audio"), None
    )
    audio_files = sorted(audio_dir.glob("*.wav")) if audio_dir else []

    normalized = _normalized_audio(episode_dir)
    plan = {
        "project": project_name,
        "main_video": str(main_video),
        "fps": info["fps"],
        "resolution": f"{info['width']}x{info['height']}",
        "subtitle": str(srt_path),
        **_subtitle_lineage(subtitle),
        "timeline_audio": str(normalized) if normalized else "（影片內嵌音軌）",
        "cameras": [str(p) for p in cameras],
        "audio_files": [str(p) for p in audio_files],
        "review_items": len(_release_review_items(subtitle)),
    }
    logger.info(f"計畫: {json.dumps(plan, ensure_ascii=False, indent=2)}")
    if dry_run:
        return plan

    resolve = connect_resolve()
    pm = resolve.GetProjectManager()

    project = pm.LoadProject(project_name) or pm.CreateProject(project_name)
    if project is None:
        raise SystemExit(f"無法建立/載入 project「{project_name}」")
    logger.info(f"project 就緒: {project.GetName()}")

    # Fail closed before mutating project settings or media-pool state.  A same-name
    # timeline is idempotent only when its persisted receipt proves that it was
    # built from the exact subtitle selection opened above.
    for i in range(1, project.GetTimelineCount() + 1):
        tl = project.GetTimelineByIndex(i)
        if tl and tl.GetName() == project_name:
            _verify_resolve_lineage_receipt(
                episode_dir,
                project_name=project_name,
                timeline_name=project_name,
                subtitle=subtitle,
            )
            logger.info(f"timeline「{project_name}」已存在，跳過重建")
            pm.SaveProject()
            return {**plan, "status": "already-exists"}

    apply_project_settings(project, info)

    mp = project.GetMediaPool()
    root = mp.GetRootFolder()

    mp.SetCurrentFolder(root)
    main_items = mp.ImportMedia([str(main_video)])
    if not main_items:
        raise SystemExit(f"主影片匯入失敗: {main_video}")

    if cameras:
        cam_bin = next(
            (f for f in root.GetSubFolderList() if f.GetName() == "Cameras"),
            None,
        ) or mp.AddSubFolder(root, "Cameras")
        mp.SetCurrentFolder(cam_bin)
        mp.ImportMedia([str(p) for p in cameras])
    if audio_files:
        audio_bin = next(
            (f for f in root.GetSubFolderList() if f.GetName() == "Audio"),
            None,
        ) or mp.AddSubFolder(root, "Audio")
        mp.SetCurrentFolder(audio_bin)
        mp.ImportMedia([str(p) for p in audio_files])

    mp.SetCurrentFolder(root)
    norm_items = mp.ImportMedia([str(normalized)]) if normalized else None
    if normalized and not norm_items:
        logger.warning(f"normalized.wav 匯入失敗（{normalized}），退回影片內嵌音軌")

    def _fill_av(timeline) -> None:
        """主影片與音軌上 timeline：有 normalized 就純視訊 + normalized 音軌。

        ⚠️ 一律走 append_checked——timeline 剛從模板匯入時 Resolve 常還沒就緒，
        第一次 append 回 `[None]`（truthy，舊的 `if not ok` 判不出來）。
        2026-08-05 安吉集：主影片整支沒上軌卻回報 created，到緊湊化才炸出來。
        """
        if norm_items:
            append_checked(
                mp,
                [{"mediaPoolItem": main_items[0], "mediaType": 1}],
                "主影片（純視訊）",
            )
            append_checked(
                mp,
                [
                    {
                        "mediaPoolItem": norm_items[0],
                        "mediaType": 2,
                        "trackIndex": 1,
                        "recordFrame": timeline.GetStartFrame(),
                    }
                ],
                "normalized.wav",
            )
        else:
            append_checked(mp, main_items, "主影片")
        placed = len(timeline.GetItemListInTrack("video", 1) or [])
        if placed < 1:
            raise SystemExit(f"主影片上軌後 v1 仍是空的（items={placed}）")

    template = _template_path()
    timeline = None
    if template.exists():
        # 從樣式模板長出 timeline（帶已套 preset 的字幕軌），再改名、填入主影片
        timeline = timeline_from_template(project, mp, template, project_name, _fill_av)
        if timeline is not None:
            logger.info(f"timeline 由樣式模板建立: {template.name}")
        else:
            logger.warning(f"模板匯入失敗（{template}），退回無樣式建立")
    if timeline is None:
        timeline = mp.CreateEmptyTimeline(project_name)
        if timeline is None:
            raise SystemExit("timeline 建立失敗")
        project.SetCurrentTimeline(timeline)
        _fill_av(timeline)

    # 字幕：SRT 匯入 media pool 後 append —— Resolve 會放上 subtitle 軌
    # （模板軌已帶樣式，不可刪軌重建）
    if timeline.GetTrackCount("subtitle") == 0:
        timeline.AddTrack("subtitle")
    srt_items = mp.ImportMedia([str(_versioned_srt(episode_dir, subtitle=subtitle))])
    subtitle_ok = False
    if srt_items:
        appended = mp.AppendToTimeline(srt_items)
        subtitle_ok = bool(appended)
    if not subtitle_ok:
        logger.warning(
            "字幕自動上軌失敗——media pool 內已有 transcript.srt，"
            "請在 Resolve 對它右鍵 → Insert Selected Subtitles to Timeline"
        )

    review = add_review_markers(project, main_items[0], _release_review_items(subtitle))
    pm.SaveProject()
    if subtitle_ok:
        _write_resolve_lineage_receipt(
            episode_dir,
            project_name=project_name,
            timeline_name=project_name,
            subtitle=subtitle,
        )
    logger.info(
        f"完成: project「{project_name}」/ timeline 就緒"
        f"（字幕 {'已上軌' if subtitle_ok else '需手動插入'}）"
    )
    return {
        **plan,
        "status": "created",
        "subtitle_on_timeline": subtitle_ok,
        "review_markers": review,
    }


def _refuse_if_hand_edited(episode_dir: Path, timeline) -> None:
    """timeline 上的字幕被人改過就不准刷新——刷新是整軌清空重寫。

    修修 2026-09-11 定的流程：勘誤套完之後，他在 Resolve 上從頭到尾校對，
    抓到錯**直接在 timeline 上改並儲存**，那份才是 Editorial Master 的來源。
    在那之後再跑一次 refresh，他的校對會被無聲洗掉——而且洗掉之後看起來
    一切正常，因為字幕軌還是滿的。所以這裡寧可擋死。

    判準是拿 timeline 現況比對**我們最後寫進去的那份顯示副本**：兩邊都只看
    文字序列（Resolve 的 subtitle item 名稱就是該句文字）。相符＝還沒人動過。
    """
    copies = sorted((episode_dir / RESOLVE_SUBS_DIR).glob("transcript_r*.srt"))
    if not copies:
        return
    latest = copies[-1]
    expected = [text for _, _, text in parse_srt_text(latest.read_text(encoding="utf-8-sig"))]
    live = [
        (item.GetName() or "").strip()
        for item in (timeline.GetItemListInTrack("subtitle", 1) or [])
    ]
    if not live or live == [text.strip() for text in expected]:
        return
    raise SystemExit(
        "timeline 的字幕已經被人工修改過，refresh 會整軌清空重寫、把那些修改洗掉。\n"
        f"  最後寫入的顯示副本：{latest.name}（{len(expected)} 句）\n"
        f"  timeline 現況      ：{len(live)} 句\n"
        "如果那些修改就是要保留的（Editorial Master 校對），不要刷新——直接 seal。\n"
        "如果確定要丟掉重來，先手動刪掉字幕軌內容再跑。"
    )


def refresh_subtitles(
    episode_dir: Path,
    *,
    subtitle_request: Stage5SubtitleRequest | None = None,
) -> dict:
    """把 timeline 的字幕軌整個換成最新的 transcript.srt（QC 裁決迭代用）。"""
    subtitle = (subtitle_request or Stage5SubtitleRequest()).open(
        episode_dir,
    )
    project_name = episode_dir.name
    srt_path = subtitle.srt_path

    resolve = connect_resolve()
    pm = resolve.GetProjectManager()
    project = pm.GetCurrentProject()
    if project is None or project.GetName() != project_name:
        project = pm.LoadProject(project_name)
    if project is None:
        raise SystemExit(f"project「{project_name}」不存在，先跑完整建立")

    timeline = None
    for i in range(1, project.GetTimelineCount() + 1):
        tl = project.GetTimelineByIndex(i)
        if tl and tl.GetName() == project_name:
            timeline = tl
            break
    if timeline is None:
        raise SystemExit(f"timeline「{project_name}」不存在")
    _verify_resolve_lineage_receipt(
        episode_dir,
        project_name=project_name,
        timeline_name=project_name,
        subtitle=subtitle,
    )
    project.SetCurrentTimeline(timeline)
    _refuse_if_hand_edited(episode_dir, timeline)

    # 清字幕「內容」但**保留軌**——subtitle 軌樣式（如 Shosho YT preset）
    # 掛在軌上，刪軌 = 洗掉樣式
    if timeline.GetTrackCount("subtitle") == 0:
        timeline.AddTrack("subtitle")
    for ti in range(1, timeline.GetTrackCount("subtitle") + 1):
        items = timeline.GetItemListInTrack("subtitle", ti) or []
        if items:
            timeline.DeleteClips(items)

    # 清舊 SRT items（依名稱前綴），改匯版本化複本繞開 Resolve 的路徑快取
    mp = project.GetMediaPool()
    root = mp.GetRootFolder()
    stale = [
        c
        for c in (root.GetClipList() or [])
        if (c.GetName() or "").startswith(("transcript", srt_path.stem))
    ]
    if stale:
        mp.DeleteClips(stale)
    mp.SetCurrentFolder(root)
    srt_items = mp.ImportMedia([str(_versioned_srt(episode_dir, subtitle=subtitle))])
    appended = bool(mp.AppendToTimeline(srt_items)) if srt_items else False
    pm.SaveProject()
    if appended:
        _write_resolve_lineage_receipt(
            episode_dir,
            project_name=project_name,
            timeline_name=project_name,
            subtitle=subtitle,
        )
    count = len(timeline.GetItemListInTrack("subtitle", 1) or [])
    logger.info(f"字幕軌已刷新: {count} 句（{'成功' if appended else '失敗'}）")
    return {"project": project_name, "status": "subtitles-refreshed", "subtitle_items": count}


def swap_audio(episode_dir: Path) -> dict:
    """既有 timeline 的音軌換成 normalized.wav（內嵌音軌移除）。

    修修 2026-07-25：timeline 上的 audio 要用 Auphonic normalize 過的檔案，
    不要影片內嵌音軌。開錄點一致（修修確認），normalized 直接放 timeline 起點。
    """
    project_name = episode_dir.name
    normalized = _normalized_audio(episode_dir)
    if normalized is None:
        raise FileNotFoundError(f"找不到 {episode_dir / 'normalized.wav'}（先跑 audio-prep）")

    resolve = connect_resolve()
    pm = resolve.GetProjectManager()
    project = pm.GetCurrentProject()
    if project is None or project.GetName() != project_name:
        project = pm.LoadProject(project_name)
    if project is None:
        raise SystemExit(f"project「{project_name}」不存在，先跑完整建立")

    timeline = None
    for i in range(1, project.GetTimelineCount() + 1):
        tl = project.GetTimelineByIndex(i)
        if tl and tl.GetName() == project_name:
            timeline = tl
            break
    if timeline is None:
        raise SystemExit(f"timeline「{project_name}」不存在")
    project.SetCurrentTimeline(timeline)

    # 移除既有音軌內容（影片內嵌音軌）：先解除 video-audio link 再刪，
    # 避免連動刪掉 V1 的影片
    old_items = []
    for ti in range(1, timeline.GetTrackCount("audio") + 1):
        old_items.extend(timeline.GetItemListInTrack("audio", ti) or [])
    if old_items:
        timeline.SetClipsLinked(old_items, False)
        if not timeline.DeleteClips(old_items):
            raise SystemExit("移除既有音軌內容失敗")
    video_count = len(timeline.GetItemListInTrack("video", 1) or [])
    if video_count == 0:
        raise SystemExit("V1 影片在刪音軌後消失——請在 Resolve 內 undo（Ctrl+Z）並回報")

    mp = project.GetMediaPool()
    mp.SetCurrentFolder(mp.GetRootFolder())
    norm_items = mp.ImportMedia([str(normalized)])
    if not norm_items:
        raise SystemExit(f"normalized.wav 匯入失敗: {normalized}")
    ok = mp.AppendToTimeline(
        [
            {
                "mediaPoolItem": norm_items[0],
                "mediaType": 2,
                "trackIndex": 1,
                "recordFrame": timeline.GetStartFrame(),
            }
        ]
    )
    if not ok:
        raise SystemExit("normalized.wav 上 timeline 失敗")
    pm.SaveProject()
    new_items = timeline.GetItemListInTrack("audio", 1) or []
    logger.info(f"音軌已換成 normalized.wav（移除 {len(old_items)} 個內嵌音軌 clip）")
    return {
        "project": project_name,
        "status": "audio-swapped",
        "removed_audio_items": len(old_items),
        "audio_items": len(new_items),
        "audio_source": str(normalized),
    }


def make_template(
    episode_dir: Path, *, source_name: str | None = None, out_path: Path | None = None
) -> dict:
    """從「已手動套好字幕樣式」的 timeline 產生 DRT 樣式模板（一次性設定）。

    流程：DuplicateTimeline → 複本清空所有 video/audio/subtitle 內容
    （軌與樣式保留）→ Export DRT → 刪複本。之後 build_project 自動套用。
    source_name 預設主 timeline（= project 名）；out_path 預設主模板路徑
    （短片模板：source 給某支（緊·導播）、out 給 DEFAULT_TEMPLATE_SHORT）。
    """
    project_name = episode_dir.name
    source_name = source_name or project_name
    resolve = connect_resolve()
    pm = resolve.GetProjectManager()
    project = pm.GetCurrentProject()
    if project is None or project.GetName() != project_name:
        project = pm.LoadProject(project_name)
    if project is None:
        raise SystemExit(f"project「{project_name}」不存在")

    source_tl = None
    for i in range(1, project.GetTimelineCount() + 1):
        tl = project.GetTimelineByIndex(i)
        if tl and tl.GetName() == source_name:
            source_tl = tl
            break
    if source_tl is None:
        raise SystemExit(f"timeline「{source_name}」不存在")
    project.SetCurrentTimeline(source_tl)

    dup = source_tl.DuplicateTimeline("__subtitle_template_build__")
    if dup is None:
        raise SystemExit("DuplicateTimeline 失敗")
    project.SetCurrentTimeline(dup)
    for track_type in ("video", "audio", "subtitle"):
        for ti in range(1, dup.GetTrackCount(track_type) + 1):
            items = dup.GetItemListInTrack(track_type, ti) or []
            if items:
                dup.DeleteClips(items)

    template = out_path or _template_path()
    template.parent.mkdir(parents=True, exist_ok=True)
    ok = dup.Export(str(template), resolve.EXPORT_DRT)
    project.SetCurrentTimeline(source_tl)
    project.GetMediaPool().DeleteTimelines([dup])
    pm.SaveProject()
    if not ok:
        raise SystemExit("DRT 模板匯出失敗")
    logger.info(f"樣式模板已存: {template}")
    return {"status": "template-saved", "template": str(template)}


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="episode → DaVinci Resolve 專案")
    parser.add_argument("episode", help="episode 資料夾")
    parser.add_argument("--video", help="主影片路徑（覆寫自動偵測）")
    parser.add_argument("--dry-run", action="store_true", help="只印計畫，不動 Resolve")
    parser.add_argument(
        "--legacy-v1",
        action="store_true",
        help="明確使用 episode/transcript.srt；正式流程禁止使用",
    )
    parser.add_argument(
        "--subtitle-release-handoff",
        help=(
            "episode-local official Memo Dual-Audit Stage 5 handoff JSON; "
            "omitted means subtitle-release/memo-dual-audit-v1/STAGE5-HANDOFF.json"
        ),
    )
    parser.add_argument(
        "--degraded-release-handoff",
        help="episode-local degraded dual-ASR Stage 5 handoff JSON",
    )
    parser.add_argument(
        "--refresh-subtitles",
        action="store_true",
        help="只刷新既有 timeline 的字幕內容（transcript.srt 更新後用；軌與樣式保留）",
    )
    parser.add_argument(
        "--swap-audio",
        action="store_true",
        help="既有 timeline 的音軌換成 normalized.wav（移除影片內嵌音軌）",
    )
    parser.add_argument(
        "--long-cues",
        action="store_true",
        help="不碰 Resolve：列出太長的字幕與切點，寫成可改的 subs/resolve_subs/long-cues.txt",
    )
    parser.add_argument(
        "--review-markers",
        action="store_true",
        help=(
            "只在既有專案的主影片 clip 補「字幕待確認」marker（release v2/v3 review_items；"
            "不建專案、專案不存在就拒絕）"
        ),
    )
    parser.add_argument(
        "--make-template",
        action="store_true",
        help="從此 episode 已套好字幕樣式的 timeline 產生 DRT 樣式模板（一次性）",
    )
    parser.add_argument(
        "--make-template-short",
        metavar="TIMELINE_NAME",
        help="從指定 timeline 產生**短片**字幕樣式模板（修修「short」preset）",
    )
    args = parser.parse_args(argv)
    args.subtitle_request = Stage5SubtitleRequest(
        legacy_v1=args.legacy_v1,
        subtitle_release_handoff=args.subtitle_release_handoff,
        degraded_release_handoff=args.degraded_release_handoff,
    )
    return args


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    args = _parse_args(argv)
    episode_dir = Path(args.episode)
    if not episode_dir.is_dir():
        logger.error(f"episode 資料夾不存在: {episode_dir}")
        return 1
    started = time.time()
    if args.make_template_short:
        result = make_template(
            episode_dir,
            source_name=args.make_template_short,
            out_path=DEFAULT_TEMPLATE_SHORT,
        )
    elif args.make_template:
        result = make_template(episode_dir)
    elif args.swap_audio:
        result = swap_audio(episode_dir)
    elif args.refresh_subtitles:
        result = refresh_subtitles(episode_dir, subtitle_request=args.subtitle_request)
    elif args.long_cues:
        result = review_long_cues(episode_dir, args.subtitle_request.open(episode_dir))
    elif args.review_markers:
        result = review_markers_only(
            episode_dir,
            video=Path(args.video) if args.video else None,
            subtitle_request=args.subtitle_request,
        )
    else:
        result = build_project(
            episode_dir,
            video=Path(args.video) if args.video else None,
            dry_run=args.dry_run,
            subtitle_request=args.subtitle_request,
        )
    result["elapsed_sec"] = round(time.time() - started, 1)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
