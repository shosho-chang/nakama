"""長精華的滿版品牌動畫：文件劃線、解釋動畫。渲好、放進素材庫，給 DP 挑。

元件就是 YouTube 照稿影片那兩支（`visuals/doc_highlight.py`、`visuals/explainer.py`），
這裡只把長精華登錄檔的字幕換成它們認得的規劃表，不另寫一份渲染。

它們需要規格檔（文件哪一頁、劃哪裡、圖表數字），Director／DP 的事件只有一行字放不下，
所以比照 Stock：**在登錄剪輯之前先做好**，以 `non_editorial_clip` 進素材庫，DP 再用參照挑它。

工作資料夾 `<集數>/highlights/brand-visuals/<cut_id>/`：

    rows.json                    要做哪幾張（見下）
    visual_sources/<id>.json     每張的規格，格式見 skill youtube-doc-highlight、youtube-explainer；
                                 `cue` 寫登錄檔裡的 cue_id。文件本身也放這個資料夾
    visuals/<id>.mov、.json      渲好的檔案與收據

rows.json：

    [{"id": "doc-1", "category": "doc_highlight", "start_cue": "cue-0101", "end_cue": "cue-0104",
      "source": "行政院主計總處〈…〉表 6", "summary": "劃出最高五分位的淨資產"}]

用法（先 --check 看過，再渲，看過成品才 --publish）：

    python scripts/render_longform_clips.py --episodes-root G:/Footages --registration <reg.json> --check
    python scripts/render_longform_clips.py --episodes-root G:/Footages --registration <reg.json>
    python scripts/render_longform_clips.py --episodes-root G:/Footages --registration <reg.json> --publish
"""  # noqa: E501

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agents.brook.script_video.finished_cut_production._active_store import (  # noqa: E402
    ActiveAssetPublication,
    ActiveAssetStore,
)
from agents.brook.script_video.finished_cut_production._assets import AssetKind  # noqa: E402
from agents.brook.script_video.finished_cut_production._derived_assets import (  # noqa: E402
    MAX_ASSET_BACKED_BROLL_SHOW_SEC,
)
from agents.brook.youtube_video.visuals import delivery, doc_highlight, explainer  # noqa: E402

_MODULES = {"doc_highlight": doc_highlight, "explainer": explainer}
_LABELS = {"doc_highlight": "文件劃線", "explainer": "解釋動畫"}
_ROW_FIELDS = {"id", "category", "start_cue", "end_cue", "source", "summary"}


def build_plan(registration: Mapping[str, Any], rows: list[dict[str, Any]]) -> dict[str, Any]:
    """登錄檔的字幕＋rows.json → YouTube 元件認得的規劃表。寫錯就擋，不猜。"""
    cues = [
        {"id": cue["cue_id"], "start": cue["t0"], "end": cue["t1"], "text": cue["text"]}
        for cue in registration["cues"]
    ]
    order = {cue["cue_id"]: index for index, cue in enumerate(registration["cues"])}
    planned: list[dict[str, Any]] = []
    for row in rows:
        row_id = row.get("id")
        if set(row) != _ROW_FIELDS or not all(str(row[key]).strip() for key in _ROW_FIELDS):
            raise delivery.DeliveryError(f"{row_id}: 欄位要剛好是 {sorted(_ROW_FIELDS)}，都要填")
        if row["category"] not in _MODULES:
            raise delivery.DeliveryError(f"{row_id}: 只做 {sorted(_MODULES)}")
        if row_id in {item["id"] for item in planned}:
            raise delivery.DeliveryError(f"{row_id}: id 重複")
        if row["start_cue"] not in order or row["end_cue"] not in order:
            raise delivery.DeliveryError(f"{row_id}: 字幕不在登錄檔裡")
        first, last = order[row["start_cue"]], order[row["end_cue"]]
        if first > last:
            raise delivery.DeliveryError(f"{row_id}: 起訖字幕順序反了")
        covered = registration["cues"][first : last + 1]
        if len({cue["section_id"] for cue in covered}) != 1:
            raise delivery.DeliveryError(f"{row_id}: 不能跨章節")
        span = covered[-1]["t1"] - covered[0]["t0"]
        if span > MAX_ASSET_BACKED_BROLL_SHOW_SEC:
            raise delivery.DeliveryError(
                f"{row_id}: 蓋住 {span:.1f} 秒，長精華上限 "
                f"{MAX_ASSET_BACKED_BROLL_SHOW_SEC:g} 秒，請拆開"
            )
        planned.append({**row, "kind": "overlay", "layout": "full", "status": "approved"})
    return {"cues": cues, "rows": planned}


def visual_summary(plan: Mapping[str, Any], row: Mapping[str, Any]) -> str:
    """DP 在素材目錄裡看到的那一行；動畫是照字幕時間做的，所以落點要寫死。"""
    start, span = delivery.overlay_window(plan, row)
    return (
        f"{_LABELS[row['category']]}（滿版）：{row['summary']}；"
        f"placement_cue_ids 必須剛好是 {row['start_cue']} 到 {row['end_cue']}"
        f"（{start:.2f} 秒起，{span:.2f} 秒）"
    )


def check(work: Path, plan: Mapping[str, Any], row: Mapping[str, Any]) -> str:
    if row["category"] == "doc_highlight":
        _, _, _, layout = doc_highlight.card_variables(work, plan, row)
        return f"看框線圖：{doc_highlight.write_check(work, row['id'], layout)}"
    _refuse_comic(work, row)
    chart, _, problems = explainer.check_row(work, plan, row)
    if problems:
        raise delivery.DeliveryError(f"{row['id']}: " + "；".join(problems))
    return f"版面 OK：{chart}"


def render(work: Path, plan: Mapping[str, Any], row: Mapping[str, Any]) -> str:
    if row["category"] == "explainer":
        _refuse_comic(work, row)
    receipt, rendered = _MODULES[row["category"]].deliver_row(work, plan, row)
    path = delivery.asset_paths(work, row["id"]).media
    return f"{'渲好' if rendered else '沿用'}（{receipt['duration_sec']:.2f} 秒）：{path}"


def publish(
    store: ActiveAssetStore, work: Path, plan: Mapping[str, Any], row: Mapping[str, Any]
) -> str:
    # 先確認檔案對得上現在的規格；改了規格沒重渲，這一步會補渲而不是放舊檔。
    render(work, plan, row)
    _, span = delivery.overlay_window(plan, row)
    resolved = store.publish(
        ActiveAssetPublication(
            source_path=delivery.asset_paths(work, row["id"]).media,
            kind=AssetKind.NON_EDITORIAL_CLIP,
            visual_summary=visual_summary(plan, row),
            width=1920,
            height=1080,
            duration_sec=round(span, 3),
        )
    )
    return f"已進素材庫：{resolved.record.reference}"


def _refuse_comic(work: Path, row: Mapping[str, Any]) -> None:
    if explainer.is_comic(work, row["id"]):
        raise delivery.DeliveryError(f"{row['id']}: 漫畫有音效軌，長精華還不支援")


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="長精華：文件劃線、滿版解釋動畫")
    parser.add_argument("--episodes-root", required=True, type=Path)
    parser.add_argument("--registration", required=True, type=Path, help="登錄剪輯用的那份 JSON")
    parser.add_argument("--row", help="只做這一張")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="只檢查，不渲")
    mode.add_argument("--publish", action="store_true", help="放進素材庫（沒渲過會先渲）")
    args = parser.parse_args(argv)

    registration = json.loads(args.registration.read_text(encoding="utf-8"))
    highlights = args.episodes_root / registration["episode_id"] / "highlights"
    work = highlights / "brand-visuals" / registration["cut_id"]
    rows = json.loads((work / "rows.json").read_text(encoding="utf-8"))
    try:
        plan = build_plan(registration, rows)
    except delivery.DeliveryError as exc:
        print(f"✗ {exc}", file=sys.stderr)
        return 1
    selected = [row for row in plan["rows"] if args.row in (None, row["id"])]
    if not selected:
        print(f"找不到這一張：{args.row}", file=sys.stderr)
        return 2
    store = (
        ActiveAssetStore.open(highlights / "assets-v2", episode_id=registration["episode_id"])
        if args.publish
        else None
    )
    failures = 0
    for row in selected:
        try:
            if store is not None:
                message = publish(store, work, plan, row)
            elif args.check:
                message = check(work, plan, row)
            else:
                message = render(work, plan, row)
        except (delivery.DeliveryError, RuntimeError, ValueError) as exc:
            failures += 1
            print(f"✗ {row['id']}: {exc}", file=sys.stderr)
            continue
        print(f"{row['id']}：{message}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
