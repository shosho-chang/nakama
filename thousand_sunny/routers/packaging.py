"""Packaging gate — `/bridge/packaging` (ADR-054 D10/D11, issue #1071).

穩態唯一人工介入點：修修看每支長片的 3 個 package（標題×封面綁定）後 approve。
資料面 SoT = vault `Attachments/packaging/<episode_slug>/`（Syncthing 同步）：

- packages.json  — packaging skill 寫（titles + packages）；本 router 有兩個
  寫入例外：短片標題改字（D4）與 compose 存配方（per-package `render_recipe`，
  2026-08-21 cutout-cache 熱修收編），皆整檔過 PackagesFileV1 驗證後才落盤
- approval.json  — 本 router 唯一寫入者（ApprovalFileV1；與 packages.json 分檔
  縮小 Syncthing conflict 破壞面 — ADR-054 A10③）。2026-09-15 起只寫 Approve；
  `reject_note` / `revision_job` 仍在 schema 裡（舊集數讀得動），但不再寫入

**UI 零 LLM**（D11）：無 brainstorm / reroll 按鈕；重抽路徑 = 回 Cowork 跑
thumbnail-brainstorm。

Syncthing conflict policy（docs/VAULT-LAYOUT.md）：目錄內出現 `*.sync-conflict-*`
即 fail loud — 列表頁該集標錯、board 拒開，不靜默讀任一版本。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
from urllib.parse import quote
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Cookie, Form, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from starlette.requests import Request

from agents.usopp.publish_timeline import export_matches_plan_record
from scripts.packaging_manifest import load_manifest
from shared.background_job import (
    atomic_job_write,
    job_expired,
    load_job,
    new_job,
)
from shared.config import get_db_path, get_vault_path
from shared.export_paths import export_roots
from shared.log import get_logger
from shared.release_store import ensure_target, get_release, register_release, update_target
from shared.render_timeout import looks_like_render_timeout
from shared.schemas.packaging import (
    ApprovalFileV1,
    ApprovalV1,
    CenterCandidatesFileV1,
    CenterGeometryV1,
    CenterProvenanceV1,
    GeometryV1,
    PackagesFileV1,
    RenderRequestV1,
    parse_approval_file,
    parse_packages,
)
from thousand_sunny import acceptance, youtube_status
from thousand_sunny.auth import check_auth
from thousand_sunny.episode_bar import build as build_episode_bar
from thousand_sunny.episode_bar import here_of

logger = get_logger("nakama.web.packaging")

page_router = APIRouter(prefix="/bridge/packaging", tags=["bridge-packaging"])
_templates = Jinja2Templates(
    directory=str(Path(__file__).resolve().parent.parent / "templates" / "bridge")
)

_EP_SLUG_MAX = 80
_TITLE_MAX = 200
_TAIPEI = ZoneInfo("Asia/Taipei")
_NOTE_MAX = 2000
_SAFE_RECEIPT_ID = re.compile(r"^[A-Za-z0-9._-]+$")
_DESCRIPTION_GENERATING = "DESCRIPTION_DRAFT_GENERATING"
_DESCRIPTION_INTERRUPTED = "DESCRIPTION_DRAFT_INTERRUPTED:"
_DESCRIPTION_TIMEOUT_SECONDS = 900
_DESCRIPTION_PROCESSES: dict[tuple[str, str], subprocess.Popen] = {}
_PUBLISH_PREP_TIMEOUT_SECONDS = 7200
_PUBLISH_PREP_PROCESSES: dict[tuple[str, str], subprocess.Popen] = {}


# 出圖失敗時畫面上該說的話。原始 stderr 是 Python traceback ——
# 2026-09-14 修修看到的是完整的 `subprocess.TimeoutExpired: Command '[...]'`，
# 含絕對路徑與 argv 陣列，於是以為系統壞了。實際上那次只是第一次跑 N2 版式，
# 算圖環境冷啟動超過 600 秒；同一張暖機後只要 10–14 秒，重按一次就過。
#
# 只翻譯認得出來的訊號，其餘老實說「失敗」並把原文留在可展開的細節裡——
# 硬替不認得的錯誤編一個人話說明，會比原始 traceback 更誤導。
def _timeout_streak(state: dict) -> int:
    """桌機端連續逾時幾次（watcher 寫在心跳上的）。

    只算**還新鮮**的心跳。死掉的 watcher 的 row 沒人刪，而重啟換 scope 會換 heartbeat
    key、舊 row 原地不動——不濾掉的話，一支卡死的 watcher 留下的連號會永遠掛在畫面上，
    照著畫面上那句「重啟它」做一百次也清不掉。判準與 `_watcher_covering` 對齊。
    """
    watchers = state.get("_watchers")
    if not isinstance(watchers, dict):
        return 0
    now = datetime.now(timezone.utc)
    counts: list[int] = []
    for row in watchers.values():
        if not isinstance(row, dict):
            continue
        try:
            seen = datetime.fromisoformat(str(row.get("seen_at")))
        except (TypeError, ValueError):
            continue
        if seen.tzinfo is None:
            seen = seen.replace(tzinfo=timezone.utc)
        if (now - seen).total_seconds() > _WATCHER_STALE_SEC:
            continue
        try:
            counts.append(int(row.get("consecutive_timeouts") or 0))
        except (TypeError, ValueError):
            # 手改壞的 state 不該讓整個 render-status 端點 500。
            continue
    return max(counts, default=0)


def _render_failure_sentence(raw_error: str | None, *, timeout_streak: int = 0) -> str:
    text = raw_error or ""
    if looks_like_render_timeout(text):
        if timeout_streak >= 2:
            # 一次逾時可能是冷啟動；**連續**逾時不是。2026-09-17 蘇予昕 punch-L02
            # 連五次撐到 600 秒，而同一條命令在前景跑 11 秒就出圖——卡住的是那支
            # 活了十四小時的 watcher 行程。當時這裡叫修修「再按一次就會過」，他按
            # 了五次都沒過。
            return (
                f"封面 render 連續第 {timeout_streak} 次逾時——"
                "卡住的是桌機端那支 render watcher，再按一次不會過，要把它重啟"
            )
        return (
            "封面 render 逾時。第一次跑這個版式要先把算圖環境準備好，"
            "通常就是這個原因——再按一次「存配方」就會過"
        )
    if "FileNotFoundError" in text or "No such file" in text:
        return "封面 render 失敗：有素材找不到（詳細見下方）"
    return "封面 render 失敗"


def _render_watcher_state_path() -> Path:
    """Desktop watcher state shared with the authenticated Bridge status surface."""
    configured = os.environ.get("NAKAMA_RENDER_WATCHER_STATE")
    if configured:
        return Path(configured)
    return Path(__file__).resolve().parents[2] / "logs" / "render-watcher-state.json"


def _thumbnail_url(episode_slug: str, thumbnail_png: str) -> str:
    """Package 封面的網址；`?v=` 跟著**這台機器上那個圖檔本身**變（mtime＋大小）。

    2026-12-11（20261208 張旭嵐）修修在 gate 存配方後，桌機 55 秒就照他的位置出好圖，
    他那一頁卻一直是舊圖。原本的版本號取自配方的 `requested_at`／watcher 的
    `rendered_at`，跟圖檔無關——gate 與出圖不在同一台時，`packages.json`（19 KB）比
    PNG（1 MB）先同步到：頁面看到配方檔就宣布完成、用那個版本號抓了一次，抓到的還是
    舊圖，而版本號之後不會再變，舊圖就被瀏覽器記在「新版」網址底下。
    版本跟著圖檔走，圖一到網址就變。整頁載入時的 `<img>` 也用這個，不再是無版本的網址。
    """
    try:
        stat = (get_vault_path() / thumbnail_png).stat()
        seed = f"{stat.st_mtime_ns}:{stat.st_size}"
    except OSError:
        seed = "missing"
    version = hashlib.sha1(seed.encode("utf-8")).hexdigest()[:12]
    filename = quote(Path(thumbnail_png).name, safe="")
    return f"/bridge/packaging/{quote(episode_slug, safe='')}/thumbnail/{filename}?v={version}"


def _same_requested_at(left: str, right: str) -> bool:
    """Compare ISO timestamps while accepting the equivalent Z/+00:00 spelling."""
    try:
        a = datetime.fromisoformat(left.replace("Z", "+00:00"))
        b = datetime.fromisoformat(right.replace("Z", "+00:00"))
    except ValueError:
        return False
    return a == b


class CompositionBBoxV1(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    x: float
    y: float
    width: float = Field(gt=0)
    height: float = Field(gt=0)


class LongThumbnailCompositionReceiptV2(BaseModel):
    """Measured long-highlight composition accepted by the packaging gate.

    v3 加了 `center_provenance`（中央卡來歷）。v2 仍然讀得進來——2026-08-29 之前
    產的 12 份 receipt 都是 v2，其中三份已核准；為了一個新欄位追溯作廢已交付的
    東西沒有道理。要擋的是「以後還能不交代就產出中央卡」，所以 v3 必填、v2 不准
    帶（帶了就是有人手改 schema 版號）。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_: Literal[
        "nakama.long_thumbnail_composition.v2",
        "nakama.long_thumbnail_composition.v3",
    ] = Field(alias="schema")
    episode: str
    cut_id: str
    package_rank: int = Field(ge=1, le=3)
    thumbnail_png: str
    canvas_width: int = Field(gt=0)
    canvas_height: int = Field(gt=0)
    center_visual_asset: str = Field(min_length=1)
    thumbnail_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    center_visual_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    measurement_sidecar: str = Field(min_length=1)
    measurement_sidecar_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    renderer_identity: str = Field(min_length=1)
    protected_center_bbox: CompositionBBoxV1
    host_bbox: CompositionBBoxV1
    guest_bbox: CompositionBBoxV1
    title_bbox: CompositionBBoxV1 | None = None
    max_protected_overlap_ratio: float = Field(default=1.0, ge=0, le=1.0)
    center_provenance: CenterProvenanceV1 | None = None

    @model_validator(mode="after")
    def _provenance_matches_schema(self) -> "LongThumbnailCompositionReceiptV2":
        is_v3 = self.schema_.endswith(".v3")
        if is_v3 and self.center_provenance is None:
            raise ValueError("v3 receipt 必須帶 center_provenance")
        if not is_v3 and self.center_provenance is not None:
            raise ValueError("v2 receipt 不該帶 center_provenance——schema 版號被手改過")
        return self

    @model_validator(mode="after")
    def _bounds_fit_canvas(self) -> "LongThumbnailCompositionReceiptV2":
        for name in ("protected_center_bbox", "host_bbox", "guest_bbox", "title_bbox"):
            box = getattr(self, name)
            if box is None:
                continue
            if name in {"host_bbox", "guest_bbox"}:
                if (
                    box.x >= self.canvas_width
                    or box.y >= self.canvas_height
                    or box.x + box.width <= 0
                    or box.y + box.height <= 0
                ):
                    raise ValueError(f"{name} does not intersect canvas")
            elif (
                box.x < 0
                or box.y < 0
                or box.x + box.width > self.canvas_width
                or box.y + box.height > self.canvas_height
            ):
                raise ValueError(f"{name} exceeds canvas bounds")
        protected = self.protected_center_bbox
        if not (protected.x <= self.canvas_width / 2 <= protected.x + protected.width):
            raise ValueError("protected_center_bbox 必須覆蓋畫布中央")
        if protected.width <= protected.height or protected.width < self.canvas_width * 0.5:
            raise ValueError("protected_center_bbox 必須是至少占畫布 50% 寬的橫向卡片")
        return self


def _shosho_asset_version() -> str:
    static_dir = Path(__file__).resolve().parent.parent / "static" / "shosho"
    h = hashlib.sha1()
    for name in ("tokens.css", "bridge.css", "bridge-pages.css"):
        p = static_dir / name
        if p.is_file():
            h.update(p.read_bytes())
    return h.hexdigest()[:8]


_SHOSHO_ASSET_VERSION = _shosho_asset_version()


def _packaging_root() -> Path:
    return get_vault_path() / "Attachments" / "packaging"


def _sync_conflicts(ep_dir: Path) -> list[str]:
    return sorted(p.name for p in ep_dir.glob("*sync-conflict*"))


# 桌機端落到 vault 的輔助 JSON（title_trace、cutouts_manifest、brief）沒有 schema 把關，
# 某個欄位被寫成別的型別是會發生的事。board 讀這類檔一律走這兩個轉換器：形狀不對就當
# 那一段不存在，跟 `_title_trace`「找不到或 cut_id 對不上就回 None（寧可不顯示）」同一
# 條路——**不**引進嚴格驗證，那會讓既有七集的 trace 全部失效。
#
# 2026-09-18 20260723-xieboran：`title_trace.panel_rounds[].candidates` 兩輪都被寫成
# 「這輪評了幾條」的數字，`for` 丟 TypeError，而它在 `_board_context` 裡——那一集所有
# cut 的標題、封面、核准整頁 500，全部打不開。少列幾條落選標題是小事，整頁消失不是。
def _as_list(value: object) -> list:
    """要拿來 `for` 的欄位；不是 list 就當成空的。"""
    return value if isinstance(value, list) else []


def _as_dict(value: object) -> dict:
    """要拿來查 key 的欄位；不是 dict 就當成空的。理由同 `_as_list`。"""
    return value if isinstance(value, dict) else {}


def _load_brief(ep_dir: Path, cut_id: str) -> dict | None:
    """讀該支的內容速覽（`briefs/<cut_id>.json`），沒有就回 None。

    修修 2026-07-30：「審 util-L4 的時候我不太清楚這支影片在講什麼，所以我也
    沒辦法判斷。」board 原本只給封面＋標題文字，零內容脈絡 → 判斷不了是必然的。

    **UI 零 LLM 不變**（ADR-054 D11）：速覽由 Cowork 端 `packaging_brief.py`
    從該支 SRT 生成後落檔，本 router 只讀。壞檔不擋 board——速覽是輔助資訊，
    不該讓它的問題阻擋裁決；改為在該區塊顯示錯誤。
    """
    path = ep_dir / "briefs" / f"{cut_id}.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        return {"error": f"brief 壞檔：{exc}"}
    if not isinstance(data, dict):
        return {"error": "brief 格式錯誤：頂層必須是物件"}
    # `beats` / `quotes` 是 template 直接 `for` 走的兩段，形狀不對就當那一段沒有：
    # 速覽的一角壞掉不該把整頁換成 500。整檔標成錯誤也不對——那會連好的那句一句話
    # 摘要一起藏掉。
    for key in ("beats", "quotes"):
        if key in data and not isinstance(data[key], list):
            data.pop(key)
    return data


def _load_cutout_choices(episode_slug: str) -> dict[str, list[dict]]:
    """列出這集可選的 cutout（vault `Attachments/cutouts/podcast/<slug>/`）。

    `records` 是本集所有已產出的正式 cutout；`validated` 只是量測狀態，不能拿來
    當 picker 過濾器。只收 records 中且頂層 PNG 實際存在的項目，避免把迭代路徑
    或 stale manifest row 呈現成可選素材。舊 manifest 沒 records 才退回 validated，
    再舊則列頂層 PNG，三條路徑都 fail-visible 標示 validated 狀態。

    manifest 的欄位形狀不對（`records` 不是 list、`validated` 不是物件）就當那一段
    沒有、退到下一條 fallback；cutout picker 在 `_board_context` 裡，它讀壞一個檔不
    該把整個審核頁換成 500。
    """
    d = get_vault_path() / "Attachments" / "cutouts" / "podcast" / episode_slug
    out: dict[str, list[dict]] = {"host": [], "guest": []}
    if not d.is_dir():
        return out
    manifest = d / "cutouts_manifest.json"
    rows: list[dict] = []
    validated_names: set[str] = set()
    if manifest.is_file():
        try:
            payload = _as_dict(json.loads(manifest.read_text(encoding="utf-8")))
            validated_names = set(_as_dict(payload.get("validated")).keys())
            for record in _as_list(payload.get("records")):
                if not isinstance(record, dict) or not isinstance(record.get("file"), str):
                    continue
                rows.append(record)
            if not rows:
                rows = [{"file": name} for name in sorted(validated_names)]
        except json.JSONDecodeError:
            rows = []
    if not rows:
        rows = [{"file": p.name} for p in sorted(d.glob("*.png"))]
    seen: set[str] = set()
    for record in rows:
        name = record["file"]
        if name in seen:
            continue
        seen.add(name)
        asset = d / name
        if not asset.is_file():
            continue
        role = record.get("role")
        if role not in {"host", "guest"}:
            role = (
                "host" if name.startswith("host") else "guest" if name.startswith("guest") else None
            )
        if role is None:
            continue
        parts = name.removesuffix(".png").split("_")
        out[role].append(
            {
                "file": name,
                "vault_path": f"Attachments/cutouts/podcast/{episode_slug}/{name}",
                "emotion": record.get("emotion") or (parts[-1] if len(parts) >= 3 else ""),
                "validated": bool(record.get("validated") or name in validated_names),
                # The selector intentionally uses stable filenames so saved recipes do not
                # drift.  The preview URL therefore needs a content version; otherwise a
                # replaced PNG remains visually stale in the browser cache.
                "version": hashlib.sha256(asset.read_bytes()).hexdigest(),
            }
        )
    return out


def _load_approvals(ep_dir: Path, episode: str) -> ApprovalFileV1:
    path = ep_dir / "approval.json"
    if not path.is_file():
        return ApprovalFileV1(episode=episode, approvals=[])
    return parse_approval_file(path)


def _load_cut_tabs(ep_dir: Path, pkg: PackagesFileV1) -> list[dict]:
    """Build Full/Long tabs from the resume ledger, falling back to packages.json.

    帳本（`manifest.json`）的正職是 packaging 段的 resume 紀錄（ADR-054 D14），
    寫在工作目錄的 packaging 資料夾；**沒有任何程式碼把它鏡射到 vault**，而這一頁
    是去 vault 讀它。結果是 2026-09-14 七集裡只有 20260805-linzhichen 有這個檔——
    那份是走了別條路留下的孤例，它自己在 G: 底下連 packaging 資料夾都沒有。其餘
    六集因此一個 tab 都長不出來，整頁變成一長串。

    修修看到兩種版面問「為什麼不一樣」，並指定要 tab 那一版。補那六個檔是錯的解
    ——等於把版面綁在一個為別的目的存在、又沒有人負責同步的檔案上，下一集照樣會
    缺。tab 需要的東西（cut_id、long/short、順序）packages.json 全都有，而它每一
    集都在。

    帳本在就照舊用它（它能顯示還沒進 packages.json 的 cut 是 queued/running），
    不在就退回 packages.json。退回時每個 tab 都必然是 ready——因為它就在
    packages.json 裡，所以原本那句「without inventing ready assets」仍然成立：
    沒有帳本時不是在猜狀態，是在陳述既成事實。
    """
    manifest_path = ep_dir / "manifest.json"
    manifest_cuts: dict = {}
    if manifest_path.is_file():
        try:
            manifest = load_manifest(ep_dir)
        except SystemExit as exc:
            raise HTTPException(status_code=422, detail=f"manifest.json 驗證失敗：{exc}") from exc
        manifest_cuts = manifest["cuts"]

    package_by_id = {cut.cut_id: cut for cut in pkg.cuts}
    ready_by_id = {cut_id: cut for cut_id, cut in package_by_id.items() if cut.format == "long"}
    rows: list[dict] = []
    used_ranks: set[int] = set()
    for order, (cut_id, raw) in enumerate(manifest_cuts.items()):
        if not cut_id.strip():
            raise HTTPException(status_code=422, detail="manifest.json cut_id 不可為空")
        packaged_cut = package_by_id.get(cut_id)
        if packaged_cut is not None and packaged_cut.format == "short":
            continue
        is_full = cut_id.casefold() == "full"
        rank = raw.get("rank")
        if not is_full and rank is not None:
            if not isinstance(rank, int) or rank < 1 or rank in used_ranks:
                raise HTTPException(
                    status_code=422,
                    detail=f"manifest.json Long rank 重複或不合法：{rank!r}",
                )
            used_ranks.add(rank)
        packaging_work = raw.get("packaging")
        if packaging_work is not None and not isinstance(packaging_work, dict):
            raise HTTPException(
                status_code=422, detail=f"manifest.json {cut_id}.packaging 必須是物件"
            )
        status = (packaging_work or {}).get("status")
        if cut_id in ready_by_id:
            status = "ready"
        elif status == "ready" or "emitted" in raw:
            raise HTTPException(
                status_code=422,
                detail=f"manifest.json {cut_id} 已標完成，但 packages.json 沒有該 cut",
            )
        elif status is None:
            status = (
                "running" if any(stage in raw for stage in ("titles", "thumbnails")) else "queued"
            )
        if status not in {"queued", "running", "ready", "failed"}:
            raise HTTPException(
                status_code=422,
                detail=f"manifest.json {cut_id} Packaging 狀態不合法：{status!r}",
            )
        video_work = raw.get("video") if isinstance(raw.get("video"), dict) else {}
        video_status = video_work.get("status")
        if video_status is not None and video_status not in {
            "queued",
            "running",
            "ready",
            "failed",
        }:
            raise HTTPException(
                status_code=422,
                detail=f"manifest.json {cut_id} video 狀態不合法：{video_status!r}",
            )
        rows.append(
            {
                "cut_id": cut_id,
                "rank": rank,
                "label": "Full" if is_full else None,
                "title": raw.get("title") or cut_id,
                "status": status,
                "video_status": video_status,
                "is_full": is_full,
                "order": order,
            }
        )

    known_ids = {row["cut_id"] for row in rows}
    for cut in ready_by_id.values():
        if cut.cut_id in known_ids:
            continue
        rows.append(
            {
                "cut_id": cut.cut_id,
                "rank": None,
                "label": "Full" if cut.cut_id.casefold() == "full" else None,
                "title": cut.cut_id,
                "status": "ready",
                "video_status": None,
                "is_full": cut.cut_id.casefold() == "full",
                "order": len(rows),
            }
        )

    next_rank = 1
    for row in sorted(rows, key=lambda item: item["order"]):
        if row["is_full"] or row["rank"] is not None:
            continue
        while next_rank in used_ranks:
            next_rank += 1
        # 2026-12-21 起選段不限三支（手冊本來就寫「幾支都可以」），這裡不再擋第四支。
        row["rank"] = next_rank
        used_ranks.add(next_rank)
    for row in rows:
        if not row["is_full"]:
            row["label"] = f"Long {row['rank']}"

    # 短片也要有 tab。帳本那條路刻意跳過 short（它只管長片的 packaging 流程），
    # 而 tab 一開，頁面就只渲染被選中的那支——短片沒有 tab 就等於整個消失，
    # 修修再也點不到它的改標題欄。2026-09-14 加 packages.json fallback 時被
    # test_board_renders_packages_runners_and_flags 抓到。
    for cut in pkg.cuts:
        if cut.format != "short":
            continue
        rows.append(
            {
                "cut_id": cut.cut_id,
                "rank": None,
                "label": f"Short · {cut.cut_id}",
                "title": cut.cut_id,
                "status": "ready",
                "video_status": None,
                "is_full": False,
                "is_short": True,
                "order": len(rows),
            }
        )
    for row in rows:
        row.setdefault("is_short", False)

    # full → long（依 rank）→ short（依 packages.json 順序）
    def _order(item: dict) -> tuple[int, int]:
        if item["is_full"]:
            return (0, 0)
        if item["is_short"]:
            return (2, item["order"])
        return (1, item["rank"])

    ordered = sorted(rows, key=_order)
    # 分頁上給人看的名字。`label`（Full／Long 1／Short · id）留著給舊程式與測試。
    short_no = 0
    for row in ordered:
        if row["is_full"]:
            row["name"] = "完整節目"
        elif row["is_short"]:
            short_no += 1
            row["name"] = f"短片 {short_no}"
        else:
            row["name"] = f"長精華 {row['rank']}"
    return ordered


def _scan_episodes() -> list[dict]:
    """列表頁資料：每個 episode 目錄一列；壞檔/conflict 標 error，不吞。"""
    root = _packaging_root()
    rows: list[dict] = []
    if not root.is_dir():
        return rows
    for ep_dir in sorted((p for p in root.iterdir() if p.is_dir()), reverse=True):
        row: dict = {
            "slug": ep_dir.name,
            "episode": ep_dir.name,
            "error": None,
            "cuts_total": 0,
            "long_total": 0,
            "approved": 0,
        }
        conflicts = _sync_conflicts(ep_dir)
        if conflicts:
            row["error"] = f"Syncthing conflict：{', '.join(conflicts)} — 先解 conflict 再進 gate"
            rows.append(row)
            continue
        # 主頻道 YouTube 影片（書籍介紹／主題介紹）走 /bridge/youtube-packaging，
        # 不套 podcast 的 package 數與 approve 規則
        from thousand_sunny.routers.youtube_packaging import is_youtube_episode

        if is_youtube_episode(ep_dir):
            row["youtube"] = True
            try:
                row["episode"] = json.loads(
                    (ep_dir / "packages.json").read_text(encoding="utf-8")
                ).get("episode", ep_dir.name)
            except (OSError, json.JSONDecodeError):
                pass
            row["youtube_rendered"] = (ep_dir / "cover.png").is_file()
            rows.append(row)
            continue
        pkg_path = ep_dir / "packages.json"
        if not pkg_path.is_file():
            row["error"] = "缺 packages.json"
            rows.append(row)
            continue
        try:
            pkg = parse_packages(pkg_path)
            approvals = _load_approvals(ep_dir, pkg.episode)
        except (ValidationError, json.JSONDecodeError) as exc:
            row["error"] = f"檔案驗證失敗：{type(exc).__name__} — {str(exc)[:200]}"
            rows.append(row)
            continue
        row["episode"] = pkg.episode
        row["cuts_total"] = len(pkg.cuts)
        row["long_total"] = sum(1 for c in pkg.cuts if c.format == "long")
        row["approved"] = sum(1 for a in approvals.approvals if a.approved)
        rows.append(row)
    return rows


def _board_context(episode_slug: str) -> dict:
    """Board 頁資料。壞檔 → HTTPException（fail loud，不渲染半套 board）。"""
    ep_dir = _packaging_root() / episode_slug
    if not ep_dir.is_dir():
        raise HTTPException(status_code=404, detail=f"packaging episode not found: {episode_slug}")
    conflicts = _sync_conflicts(ep_dir)
    if conflicts:
        raise HTTPException(
            status_code=409,
            detail=f"Syncthing conflict in {episode_slug}: {', '.join(conflicts)} — "
            "先在 vault 解掉 *.sync-conflict-* 檔再進 gate（VAULT-LAYOUT conflict policy）",
        )
    try:
        pkg = parse_packages(ep_dir / "packages.json")
        approvals = _load_approvals(ep_dir, pkg.episode)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=f"packages.json missing: {exc}") from exc
    except (ValidationError, json.JSONDecodeError) as exc:
        raise HTTPException(
            status_code=422, detail=f"packages/approval 驗證失敗：{str(exc)[:500]}"
        ) from exc

    approval_by_cut = {a.cut_id: a for a in approvals.approvals}
    cuts = []
    for cut in pkg.cuts:
        titles_by_rank = {t.rank: t for t in cut.titles}
        package_views = []
        for package in cut.packages:
            editor_recipe = package.render_recipe or _legacy_reaction_recipe(
                ep_dir,
                episode=pkg.episode,
                cut_id=cut.cut_id,
                package=package,
            )
            package_views.append(
                {
                    "pkg": package,
                    # 卡片顯示的是這包「配方裡選的那條標題」，不是 package 編號同號的標題
                    # ——修修 2026-12-04（20261128 毛巾）在封面 1 選了標題 #4，卡片還是 #1。
                    "title": titles_by_rank.get(_package_title_rank(package, editor_recipe)),
                    "thumbnail_url": _thumbnail_url(episode_slug, package.thumbnail_png),
                    "editor_recipe": editor_recipe,
                    "recipe_state": _recipe_render_state(
                        package.render_recipe, package.thumbnail_png
                    ),
                    "composition": _composition_status(
                        ep_dir,
                        episode=pkg.episode,
                        cut_id=cut.cut_id,
                        package_rank=package.title_rank,
                        thumbnail_png=package.thumbnail_png,
                    ),
                }
            )
        recipe_payload = [
            {
                "package_rank": item["pkg"].title_rank,
                "title_rank": (
                    item["editor_recipe"].title_rank
                    if item["editor_recipe"]
                    else item["pkg"].title_rank
                ),
                "host_cutout": item["pkg"].host_cutout,
                "guest_cutout": item["pkg"].guest_cutout,
                "recipe": (
                    item["editor_recipe"].model_dump(mode="json") if item["editor_recipe"] else None
                ),
                # 三態是 per-package 的：換分頁沒換這塊，就會拿 Package #1 的
                # 「已出圖」去描述 Package #2 尚未存過的配方。
                "recipe_state": item["recipe_state"],
                "center_visual_url": (
                    f"/bridge/packaging/{episode_slug}/center-visual/"
                    f"{cut.cut_id}/{item['pkg'].title_rank}"
                    if item["editor_recipe"]
                    and item["editor_recipe"].composition == "thumbnail_reaction"
                    else None
                ),
            }
            for item in package_views
        ]
        candidate_pool = _center_candidates(ep_dir, cut.cut_id)
        view = {
            "cut": cut,
            "description": _description_view(pkg.episode, cut.cut_id),
            "approval": approval_by_cut.get(cut.cut_id),
            "packages": package_views,
            # 前 5 名都在上面（標題欄位與「用哪一條標題」下拉），再列一次沒有意義
            # ——修修 2026-09-15。這裡只放沒進前 5 名的候選。
            "title_pool": _title_pool(ep_dir, cut.cut_id, {t.text.strip() for t in cut.titles}),
            "brief": _load_brief(ep_dir, cut.cut_id),
            "recipe_payload": recipe_payload,
            "center_candidates": [
                {
                    "candidate_id": row.candidate_id,
                    "asset": row.preview_png,
                    "url": (
                        f"/bridge/packaging/{episode_slug}/center-candidate/"
                        f"{cut.cut_id}/{row.candidate_id}"
                    ),
                    "title": row.title,
                    "author": row.author,
                    "source": row.source,
                    "query": row.query,
                }
                for row in (candidate_pool.candidates if candidate_pool else [])
            ],
        }
        cuts.append(view)
    cut_tabs = _load_cut_tabs(ep_dir, pkg)
    for tab in cut_tabs:
        approval = approval_by_cut.get(tab["cut_id"])
        tab["chosen"] = bool(approval and approval.approved)
    return {
        "episode_slug": episode_slug,
        "pkg": pkg,
        "cuts": cuts,
        "cut_tabs": cut_tabs,
        "cutouts": _load_cutout_choices(episode_slug),
    }


_DESCRIPTION_MAX = 5000  # YouTube 描述硬上限（同 publish_review._DESC_MAX）
_DESCRIPTION_LOCKED_STATUSES = ("uploading", "uploaded", "published")


def _release_youtube_target(episode: str, cut_id: str) -> dict | None:
    release = get_release(episode, cut_id)
    if release is None:
        return None
    return next((t for t in release["targets"] if t["platform"] == "youtube"), None)


def _description_view(episode: str, cut_id: str) -> dict:
    """Gate 上的描述欄（修修 2026-11-27：「我希望你能把 description 放到 packaging 的頁面裡面」）。

    描述本體存在 release target（跟 /bridge/publish 同一欄），這裡只是另一個編輯入口。
    完整節目的描述在 Editorial Master seal 後就平行寫好，不必等 packaging 核准。
    """
    target = _release_youtube_target(episode, cut_id)
    if target is None:
        return {"state": "no_release", "text": "", "locked": False}
    text = str(target.get("description") or "")
    error = str(target.get("error") or "")
    state = "ready"
    if not text.strip() and error == _DESCRIPTION_GENERATING:
        # 只讀判斷寫草稿的背景程式還在不在：逾時或已結束就是沒寫完，給「寫描述草稿」
        # 重來——不然這頁會說「正在寫」、每 5 秒重讀，永遠等下去。
        job = load_job(_description_job_path(episode, cut_id))
        process = _DESCRIPTION_PROCESSES.get((episode, cut_id))
        exited = process is not None and process.poll() is not None
        state = "interrupted" if job is None or job_expired(job) or exited else "generating"
    elif not text.strip() and error.startswith(_DESCRIPTION_INTERRUPTED):
        state = "interrupted"
    return {
        "state": state,
        "text": text,
        "locked": target.get("status") in _DESCRIPTION_LOCKED_STATUSES,
        "publish_url": _publish_url(episode, cut_id),
    }


def _composition_receipt_path(ep_dir: Path, cut_id: str, package_rank: int) -> Path:
    if not _SAFE_RECEIPT_ID.fullmatch(cut_id):
        raise HTTPException(status_code=409, detail="composition receipt cut_id 不安全")
    return ep_dir / "composition_receipts" / f"{cut_id}-r{package_rank}.json"


def _load_composition_receipt(
    ep_dir: Path,
    *,
    episode: str,
    cut_id: str,
    package_rank: int,
    thumbnail_png: str,
    vault_root: Path | None = None,
) -> LongThumbnailCompositionReceiptV2:
    path = _composition_receipt_path(ep_dir, cut_id, package_rank)
    if not path.is_file():
        raise HTTPException(
            status_code=409,
            detail=f"composition receipt 缺失: {path.name}；長 highlight 必須保留中央主圖",
        )
    try:
        receipt = LongThumbnailCompositionReceiptV2.model_validate_json(
            path.read_text(encoding="utf-8")
        )
    except (OSError, ValidationError) as exc:
        raise HTTPException(
            status_code=422, detail=f"composition receipt 無效: {str(exc)[:500]}"
        ) from exc
    expected = (episode, cut_id, package_rank, thumbnail_png)
    actual = (
        receipt.episode,
        receipt.cut_id,
        receipt.package_rank,
        receipt.thumbnail_png,
    )
    if actual != expected:
        raise HTTPException(
            status_code=409,
            detail="composition receipt 與 selected package 不一致",
        )
    asset_ref = receipt.center_visual_asset.replace("\\", "/")
    if (
        asset_ref.startswith("/")
        or re.match(r"^[A-Za-z]:/", asset_ref)
        or ".." in Path(asset_ref).parts
        or Path(asset_ref).suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"}
    ):
        raise HTTPException(status_code=422, detail="center visual asset 路徑無效")
    vault_root = (vault_root or get_vault_path()).resolve()
    asset_path = (vault_root / asset_ref).resolve()
    try:
        asset_path.relative_to(ep_dir.resolve())
    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail="center visual asset 必須位於該集 packaging 目錄",
        ) from exc
    if not asset_path.is_file():
        raise HTTPException(status_code=409, detail="center visual asset 檔案不存在")
    thumbnail_ref = receipt.thumbnail_png.replace("\\", "/")
    sidecar_ref = receipt.measurement_sidecar.replace("\\", "/")
    for label, ref in (("thumbnail", thumbnail_ref), ("measurement sidecar", sidecar_ref)):
        if ref.startswith("/") or re.match(r"^[A-Za-z]:/", ref) or ".." in Path(ref).parts:
            raise HTTPException(status_code=422, detail=f"{label} 路徑無效")
    thumbnail_path = (vault_root / thumbnail_ref).resolve()
    sidecar_path = (vault_root / sidecar_ref).resolve()
    try:
        thumbnail_path.relative_to(ep_dir.resolve())
        sidecar_path.relative_to(ep_dir.resolve())
    except ValueError as exc:
        raise HTTPException(
            status_code=422, detail="composition evidence 必須位於該集 packaging 目錄"
        ) from exc
    for label, evidence_path, expected_hash in (
        ("thumbnail", thumbnail_path, receipt.thumbnail_sha256),
        ("center visual", asset_path, receipt.center_visual_sha256),
        ("measurement sidecar", sidecar_path, receipt.measurement_sidecar_sha256),
    ):
        if not evidence_path.is_file():
            raise HTTPException(status_code=409, detail=f"{label} 檔案不存在")
        if hashlib.sha256(evidence_path.read_bytes()).hexdigest() != expected_hash:
            raise HTTPException(status_code=409, detail=f"{label} hash 不一致")
    try:
        measurement = json.loads(sidecar_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=422, detail="measurement sidecar 無效") from exc
    renderer = measurement.get("renderer") or {}
    measured_identity = f"{renderer.get('name')}@{renderer.get('version')}"
    center_hash = (measurement.get("assets") or {}).get("prop_image_data_url", {}).get("sha256")
    if (
        measurement.get("schema") != "nakama.thumbnail_composition_measurement.v1"
        or measurement.get("composition") != "thumbnail_reaction"
        or measured_identity != receipt.renderer_identity
        or measurement.get("png_sha256") != receipt.thumbnail_sha256
        or center_hash != receipt.center_visual_sha256
    ):
        raise HTTPException(status_code=409, detail="measurement sidecar identity/hash 不一致")
    measured_canvas = measurement.get("canvas") or {}
    measured_boxes = measurement.get("bboxes") or {}
    expected_boxes = {
        "protected_center_bbox": receipt.protected_center_bbox.model_dump(),
        "host_bbox": receipt.host_bbox.model_dump(),
        "guest_bbox": receipt.guest_bbox.model_dump(),
        "title_bbox": receipt.title_bbox.model_dump() if receipt.title_bbox else None,
    }
    if (
        measured_canvas != {"width": receipt.canvas_width, "height": receipt.canvas_height}
        or measured_boxes != expected_boxes
    ):
        raise HTTPException(status_code=409, detail="measurement sidecar bbox 與 receipt 不一致")
    return receipt


def _legacy_reaction_recipe(
    ep_dir: Path,
    *,
    episode: str,
    cut_id: str,
    package,
) -> RenderRequestV1 | None:
    """Hydrate one legacy N2 package only from its own measured receipt."""
    try:
        receipt = _load_composition_receipt(
            ep_dir,
            episode=episode,
            cut_id=cut_id,
            package_rank=package.title_rank,
            thumbnail_png=package.thumbnail_png,
        )
    except HTTPException:
        return None
    canvas_w = float(receipt.canvas_width)
    canvas_h = float(receipt.canvas_height)
    center = receipt.protected_center_bbox
    host = receipt.host_bbox
    guest = receipt.guest_bbox
    return RenderRequestV1(
        composition="thumbnail_reaction",
        title_rank=package.title_rank,
        host_cutout=package.host_cutout,
        guest_cutout=package.guest_cutout,
        big_text=[],
        requested_at=datetime.fromtimestamp(
            _composition_receipt_path(ep_dir, cut_id, package.title_rank).stat().st_mtime,
            tz=timezone.utc,
        ),
        geometry=GeometryV1(
            host_height_pct=host.height / canvas_h * 100,
            host_x_pct=host.x / canvas_w * 100,
            host_y_pct=(canvas_h - host.y - host.height) / canvas_h * 100,
            guest_height_pct=guest.height / canvas_h * 100,
            guest_x_pct=(canvas_w - guest.x - guest.width) / canvas_w * 100,
            guest_y_pct=(canvas_h - guest.y - guest.height) / canvas_h * 100,
        ),
        geometry_manual=True,
        center_visual_asset=receipt.center_visual_asset,
        center_geometry=CenterGeometryV1(
            width_pct=center.width / canvas_w * 100,
            height_px=center.height,
            x_pct=(center.x + center.width / 2) / canvas_w * 100,
            y_pct=(center.y + center.height / 2) / canvas_h * 100,
        ),
    )


# 存完配方之後，畫面上唯一會變的東西就是這三個字。gate 只寫配方、不出圖（D11），
# 所以「按下去什麼都沒發生」是必然的觀感——修修 2026-09-14：「我更新完之後，按下
# 『存配方』，但是什麼事情都沒有發生。」他當時的真實狀態是第三態：封面在，但那是
# 舊配方出的，新拖的位置要等桌機端再 render 一次才看得到。
#
# 判定只靠兩個事實，不靠時間比對：
#   - `render_recipe.rendered_png` 是桌機端 render 完回填的，指向它自己出的那張
#   - compose POST 每次都重建 RenderRequestV1，不帶 rendered_png（見 packaging_compose）
# 所以「存過新配方」在資料上就等於 `rendered_png is None`；此時 package 的
# `thumbnail_png` 若仍在磁碟上，那張就是舊配方的成品 → 第三態。
_RECIPE_STATE_TEXT: dict[str, tuple[str, str]] = {
    "unrendered": (
        "配方已存 · 尚未出圖",
        "存配方不會出圖。封面要等桌機端 render 過才會出現。",
    ),
    "rendered": (
        "已出圖 · 與配方相符",
        "下面看到的封面就是這份配方出的。",
    ),
    "stale": (
        "配方比封面新，需重出圖",
        "配方已經存好了，但下面那張封面是上一版配方出的——"
        "要看到你剛改的大字與位置，得等桌機端再 render 一次。",
    ),
}


def _recipe_render_state(recipe, thumbnail_png: str) -> dict | None:
    """這份**已存**配方跟現有封面的關係（三態），沒存過配方則 None。

    只吃 `package.render_recipe`（真的存過的那份），不吃 board 為舊 N2 package
    水合出來的 `_legacy_reaction_recipe`——後者沒人按過「存配方」，把它標成
    「配方比封面新」會是憑空捏造的待辦。
    """
    if recipe is None:
        return None
    if recipe.rendered_png:
        state = "rendered"
    elif thumbnail_png and (get_vault_path() / thumbnail_png).is_file():
        state = "stale"
    else:
        state = "unrendered"
    label, hint = _RECIPE_STATE_TEXT[state]
    return {"state": state, "label": label, "hint": hint}


# 修修 2026-09-15：「你在下面的落選標題把 4 到 5 名放進來，根本一點意義都沒有，因為
# 4 到 5 名就已經在上面有出現了。我要的是 5 名以外的，或許有漏網之魚、我覺得不錯的，
# 至少再列 10 個出來。」
#
# 那些候選只活在桌機端 title-brainstorm 的 title_trace：panel 每一輪評過的候選（帶分數）
# 加上 tier2/tier3 的疊加候選（沒分數，但有角度與 payoff）。本區把它們攤開，扣掉已經
# 進前 5 名的那幾條。
#
# 讀檔一律**先核對 cut_id**。同一集目前有三種檔名寫法，而 episode 根目錄那顆
# `title_trace.json` 裝的是哪一支是隨機的（20260805 林之晨那顆裝的是 value-L02），
# 不核對就會把別支影片的候選與分數當成這一支的端到他面前。
_TITLE_POOL_MAX = 12


def _title_trace(ep_dir: Path, cut_id: str) -> dict | None:
    """這一支自己的 title_trace；找不到或 cut_id 對不上都回 None（寧可不顯示）。"""
    safe = cut_id.replace("/", "_").replace("\\", "_")
    for candidate in (
        ep_dir / safe / "title_trace.json",
        ep_dir / f"title_trace-{safe}.json",
        ep_dir / "title_trace.json",
    ):
        if not candidate.is_file():
            continue
        try:
            data = json.loads(candidate.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        if not isinstance(data, dict) or data.get("cut_id") != cut_id:
            continue
        trace = data.get("title_trace")
        return trace if isinstance(trace, dict) else None
    return None


def _panel_totals(row: dict) -> list[int]:
    """每個 persona 的總分。trace 有兩種寫法，兩種都吃，看不懂就回空。

    A（punch-L04）：``{"scores": {"A": [4, 5, 5, 5, 19], ...}}`` — 最後一項是總分
    B（value-L02）：``{"A": {"score": [...], "total": 17}, ...}``
    """
    totals: list[int] = []
    scores = row.get("scores")
    if isinstance(scores, dict):
        for value in scores.values():
            if isinstance(value, list) and value and isinstance(value[-1], int):
                totals.append(value[-1])
        return totals
    for key, value in row.items():
        if key in {"id", "title", "gate", "feedback"} or not isinstance(value, dict):
            continue
        total = value.get("total")
        if isinstance(total, int):
            totals.append(total)
        elif isinstance(value.get("score"), list):
            nums = [n for n in value["score"] if isinstance(n, int)]
            if nums:
                totals.append(sum(nums))
    return totals


def _panel_note(row: dict) -> str:
    """評審對這條的一句話；沒有就把硬旗標（標題黨／術語…）當註記。"""
    feedback = row.get("feedback")
    if isinstance(feedback, str) and feedback.strip():
        return feedback.strip()
    flags: list[str] = []
    for key, value in row.items():
        if key in {"id", "title", "gate", "scores"} or not isinstance(value, dict):
            continue
        for flag in _as_list(value.get("flags")):
            if isinstance(flag, str) and flag not in flags:
                flags.append(flag)
    return "評審標記：" + "、".join(flags) if flags else ""


def _title_pool(ep_dir: Path, cut_id: str, taken: set[str]) -> list[dict]:
    """沒進前 5 名的候選標題，分數高的排前面。沒有 trace 就是空的。"""
    trace = _title_trace(ep_dir, cut_id)
    if trace is None:
        return []
    rows: dict[str, dict] = {}

    # 每一層都可能被寫成別的型別（見 `_as_list` 上面那段的 2026-09-18）。壞掉的那一
    # 段跳過就好，其餘照常——panel 那輪讀不了，tier2/tier3 的漏網之魚還是要列出來。
    for round_row in _as_list(trace.get("panel_rounds")):
        if not isinstance(round_row, dict):
            continue
        for candidate in _as_list(round_row.get("candidates")):
            if not isinstance(candidate, dict):
                continue
            text = str(candidate.get("title") or "").strip()
            if not text or text in taken:
                continue
            totals = _panel_totals(candidate)
            previous = rows.get(text)
            # 同一條可能評過兩輪；留分數較高（也就是改寫後）的那一次。
            if previous and sum(previous["totals"] or [0]) >= sum(totals or [0]):
                continue
            rows[text] = {
                "text": text,
                "totals": totals,
                "total": sum(totals) if totals else None,
                "note": _panel_note(candidate),
                "angles": [],
                "payoff": "",
            }

    for tier in ("tier2", "tier3"):
        for candidate in _as_list(trace.get(tier)):
            if not isinstance(candidate, dict):
                continue
            text = str(candidate.get("text") or "").strip()
            if not text or text in taken:
                continue
            angles = [a for a in _as_list(candidate.get("angles")) if isinstance(a, str)]
            payoff = str(candidate.get("payoff") or "").strip()
            # 沒被 panel 評到的也要列（那正是「漏網之魚」）；評過的就只補角度與 payoff。
            row = rows.setdefault(
                text,
                {
                    "text": text,
                    "totals": [],
                    "total": None,
                    "note": str(candidate.get("later_rejected_reason") or "").strip(),
                    "angles": [],
                    "payoff": "",
                },
            )
            row["angles"] = row["angles"] or angles
            row["payoff"] = row["payoff"] or payoff

    ordered = sorted(
        rows.values(),
        key=lambda row: (row["total"] is None, -(row["total"] or 0), row["text"]),
    )
    return ordered[:_TITLE_POOL_MAX]


def _composition_status(
    ep_dir: Path,
    *,
    episode: str,
    cut_id: str,
    package_rank: int,
    thumbnail_png: str,
) -> dict:
    try:
        receipt = _load_composition_receipt(
            ep_dir,
            episode=episode,
            cut_id=cut_id,
            package_rank=package_rank,
            thumbnail_png=thumbnail_png,
        )
    except HTTPException as exc:
        return {"verified": False, "reason": str(exc.detail)}
    return {
        "verified": True,
        "reason": "中央橫向主圖與 render 成品已驗證",
        "center_visual_asset": receipt.center_visual_asset,
    }


def _publish_url(episode: str, cut_id: str) -> str:
    return f"/bridge/publish/{quote(episode, safe='')}/{quote(cut_id, safe='')}"


def _youtube_target(release: dict) -> dict:
    target = next((row for row in release["targets"] if row["platform"] == "youtube"), None)
    if target is None:
        raise HTTPException(status_code=409, detail="youtube release target 不存在")
    return target


def _description_job_path(episode: str, cut_id: str) -> Path:
    data_dir = Path(os.environ.get("NAKAMA_DATA_DIR") or get_db_path().parent)
    safe = f"{episode}_{cut_id}".replace("/", "_").replace("\\", "_")
    return data_dir / "description_progress" / f"{safe}.job.json"


def _description_state(
    release: dict, episode: str | None = None, cut_id: str | None = None
) -> tuple[str, str | None]:
    target = _youtube_target(release)
    # Compatibility for old receipts/tests that predate the description column in the view.
    if "description" not in target:
        return "ready", None
    if str(target.get("description") or "").strip():
        return "ready", None
    error = str(target.get("error") or "")
    if error.startswith(_DESCRIPTION_INTERRUPTED):
        return "interrupted", error
    if error == _DESCRIPTION_GENERATING:
        if episode and cut_id:
            receipt_path = _description_job_path(episode, cut_id)
            job = load_job(receipt_path)
            process = _DESCRIPTION_PROCESSES.get((episode, cut_id))
            exit_code = process.poll() if process is not None else None
            stale = (
                job is None or job_expired(job) or (process is not None and exit_code is not None)
            )
            if stale:
                reason = (
                    f"background child exited ({exit_code})"
                    if process is not None and exit_code is not None
                    else "background attempt exceeded its deadline or receipt is missing"
                )
                interrupted = f"{_DESCRIPTION_INTERRUPTED} {reason}"
                update_target(int(target["id"]), error=interrupted)
                if job is not None:
                    atomic_job_write(
                        receipt_path,
                        {**job, "status": "failed", "exit_code": exit_code, "error": reason},
                    )
                return "interrupted", interrupted
        return "generating", None
    return "missing", None


def _episode_dir(episode: str) -> Path:
    configured = os.environ.get("PODCAST_EPISODES_ROOT", "").strip()
    if not configured:
        raise HTTPException(status_code=503, detail="PODCAST_EPISODES_ROOT 未設定")
    root = Path(configured).resolve()
    episode_dir = (root / episode).resolve()
    try:
        episode_dir.relative_to(root)
    except ValueError as exc:
        raise HTTPException(
            status_code=403,
            detail="episode 路徑超出 PODCAST_EPISODES_ROOT",
        ) from exc
    if not episode_dir.is_dir():
        raise HTTPException(status_code=404, detail=f"episode 不存在: {episode}")
    return episode_dir


def _start_description_draft(episode: str, cut_id: str, target_id: int) -> None:
    """Start subscription-backed description generation without blocking the review UI."""
    episode_dir = _episode_dir(episode)
    receipt = _description_job_path(episode, cut_id)
    current = load_job(receipt)
    running = _DESCRIPTION_PROCESSES.get((episode, cut_id))
    if running is not None and running.poll() is None:
        return
    if current and current.get("status") == "generating" and not job_expired(current):
        return
    job = new_job(
        status="generating",
        timeout_seconds=_DESCRIPTION_TIMEOUT_SECONDS,
        episode=episode,
        cut_id=cut_id,
        target_id=target_id,
    )
    atomic_job_write(receipt, job)
    update_target(target_id, error=_DESCRIPTION_GENERATING)
    root = Path(__file__).resolve().parent.parent.parent
    script = root / "scripts" / "publish_description.py"
    data_dir = Path(os.environ.get("NAKAMA_DATA_DIR") or get_db_path().parent)
    log_dir = data_dir / "description_progress"
    log_dir.mkdir(parents=True, exist_ok=True)
    safe = f"{episode}_{cut_id}".replace("/", "_").replace("\\", "_")
    log_file = open(log_dir / f"{safe}.log", "a", encoding="utf-8")  # noqa: SIM115
    try:
        process = subprocess.Popen(
            [
                sys.executable,
                str(script),
                str(episode_dir),
                "--cut",
                cut_id,
                "--auto",
                "--job-receipt",
                str(receipt),
                "--attempt-id",
                str(job["attempt_id"]),
            ],
            cwd=str(root),
            env=os.environ.copy(),
            stdout=log_file,
            stderr=subprocess.STDOUT,
        )
        _DESCRIPTION_PROCESSES[(episode, cut_id)] = process
        atomic_job_write(receipt, {**job, "pid": process.pid})
    except OSError as exc:
        atomic_job_write(
            receipt,
            {**job, "status": "failed", "exit_code": None, "error": f"OSError: {exc}"},
        )
        update_target(target_id, error=f"{_DESCRIPTION_INTERRUPTED} OSError: {exc}")
        raise HTTPException(status_code=503, detail=f"無法啟動 description draft：{exc}") from exc
    finally:
        # Popen duplicates/inherits the handle it needs; the web worker must not
        # retain one descriptor per description attempt for its entire lifetime.
        log_file.close()


def _ensure_description_handoff(episode: str, cut_id: str, release: dict) -> str:
    state, _ = _description_state(release, episode, cut_id)
    if state == "ready" or state == "generating":
        return state
    target = _youtube_target(release)
    _start_description_draft(episode, cut_id, int(target["id"]))
    return "generating"


def _publish_prep_state(episode_dir: Path, cut_id: str, *, write: bool = True) -> dict | None:
    """讀這一支的輸出 receipt；寫著 rendering 但程式已經不在（結束或逾時）就算失敗。

    ``write=False`` 給打開頁面用：只回報失敗，不改檔（2026-12-21：打開頁面不做任何事）。
    """
    receipt = episode_dir / "highlights" / "exports" / f".publish_prep_{cut_id}.json"
    payload = load_job(receipt)
    if not payload or payload.get("status") != "rendering":
        return payload
    key = (str(episode_dir.resolve()), cut_id)
    process = _PUBLISH_PREP_PROCESSES.get(key)
    exit_code = process.poll() if process is not None else None
    if (process is not None and exit_code is not None) or job_expired(payload):
        reason = (
            f"background child exited ({exit_code})"
            if process is not None and exit_code is not None
            else "background attempt exceeded its deadline"
        )
        payload = {**payload, "status": "failed", "exit_code": exit_code, "error": reason}
        if write:
            atomic_job_write(receipt, payload)
    return payload


FULL_CUT_ID = "full"


def _require_editorial_master(episode: str) -> None:
    """完整版能不能發，取決於這一集封存了沒——這件事要在寫核准之前問。

    訊息要講得出**下一步是什麼**。修修 2026-09-18 對舊訊息的評語：「文法正確，
    對我沒用」——他要的是「我現在要幹嘛」，不是「為什麼不行」。封存不是他的工作，
    所以這句話要指向那個會幫他跑的人。
    """
    from agents.brook.script_video.editorial_master import editorial_master_timeline

    if editorial_master_timeline(_episode_dir(episode)) is not None:
        return
    raise HTTPException(
        status_code=409,
        detail=(
            f"「{episode}」還沒有封存 Editorial Master，完整版無法發布。"
            "在 Resolve 確認完整版定稿（含 intro／outro）之後，跟 Claude 說"
            "「我完成 Editorial Master 了」，封存跑完這裡就會通。"
        ),
    )


def _ensure_publish_prep(episode: str, cut_id: str) -> None:
    """Start or resume the full-resolution export for an approved package."""
    acceptance.refuse("用 Resolve 輸出影片")
    root_value = os.environ.get("PODCAST_EPISODES_ROOT", "").strip()
    if not root_value:
        raise HTTPException(status_code=503, detail="PODCAST_EPISODES_ROOT 未設定")
    root = Path(root_value).resolve()
    episode_dir = (root / episode).resolve()
    try:
        episode_dir.relative_to(root)
    except ValueError as exc:
        raise HTTPException(
            status_code=403, detail="episode 路徑超出 PODCAST_EPISODES_ROOT"
        ) from exc
    if not episode_dir.is_dir():
        raise HTTPException(status_code=404, detail=f"episode 不存在: {episode}")
    key = (str(episode_dir.resolve()), cut_id)
    running = _PUBLISH_PREP_PROCESSES.get(key)
    root_path = Path(__file__).resolve().parent.parent.parent
    script = root_path / "scripts" / "publish_prep.py"
    data_dir = Path(os.environ.get("NAKAMA_DATA_DIR") or get_db_path().parent)
    log_dir = data_dir / "publish_prep"
    log_dir.mkdir(parents=True, exist_ok=True)
    receipt = episode_dir / "highlights" / "exports" / f".publish_prep_{cut_id}.json"
    current = _publish_prep_state(episode_dir, cut_id)
    if (
        current
        and current.get("status") == "rendered"
        and export_matches_plan_record(episode_dir, cut_id, current)
    ):
        return
    if running is not None and running.poll() is None:
        return
    if current and current.get("status") == "rendering" and not job_expired(current):
        return
    job = new_job(
        status="rendering",
        timeout_seconds=_PUBLISH_PREP_TIMEOUT_SECONDS,
        episode=episode_dir.name,
        cut_id=cut_id,
    )
    atomic_job_write(receipt, job)
    safe_episode = episode_dir.name.replace("/", "_").replace("\\", "_")
    log_file = open(  # noqa: SIM115 -- Popen duplicates the descriptor
        log_dir / f"{safe_episode}_{cut_id}.log", "a", encoding="utf-8"
    )
    configured = os.environ.get("NAKAMA_RESOLVE_PYTHON", "").strip()
    command = [configured, str(script)] if configured else [sys.executable, str(script)]
    try:
        process = subprocess.Popen(
            [
                *command,
                str(episode_dir),
                "--cut",
                cut_id,
                "--render-only",
                "--receipt",
                str(receipt),
                "--attempt-id",
                str(job["attempt_id"]),
            ],
            cwd=str(root_path),
            stdout=log_file,
            stderr=subprocess.STDOUT,
        )
    except OSError as exc:
        log_file.close()
        atomic_job_write(
            receipt,
            {**job, "status": "failed", "exit_code": None, "error": f"OSError: {exc}"},
        )
        raise HTTPException(status_code=503, detail=f"無法啟動最終成品匯出：{exc}") from exc
    _PUBLISH_PREP_PROCESSES[key] = process
    atomic_job_write(receipt, {**job, "pid": process.pid})
    log_file.close()


def _release_from_receipt(episode: str, cut_id: str) -> dict | None:
    """Validate a Resolve receipt and register it with the Web runtime."""
    release = get_release(episode, cut_id)
    if release is not None:
        return release
    root_value = os.environ.get("PODCAST_EPISODES_ROOT", "").strip()
    if not root_value:
        return None
    root = Path(root_value).resolve()
    episode_dir = (root / episode).resolve()
    try:
        episode_dir.relative_to(root)
    except ValueError:
        return None
    receipt = episode_dir / "highlights" / "exports" / f".publish_prep_{cut_id}.json"
    if not receipt.is_file():
        return None
    _publish_prep_state(episode_dir, cut_id)
    try:
        payload = json.loads(receipt.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if payload.get("status") != "rendered" or payload.get("episode") != episode:
        return None
    if not export_matches_plan_record(episode_dir, cut_id, payload):
        # 這份 receipt 出的是別版 Release 的畫面。登錄它等於把舊內容掛上已核准的
        # 標題與縮圖推進上傳流程——2026-08-29 amendment 重封 long3 時就差這一道。
        raise HTTPException(
            status_code=409,
            detail=f"{cut_id} 的成品不是現行 Release 的內容，請重新 render",
        )
    rows = [row for row in payload.get("cuts", []) if row.get("cut_id") == cut_id]
    if len(rows) != 1:
        raise HTTPException(status_code=409, detail="publish_prep receipt 缺少唯一 cut")
    row = rows[0]
    file_path = Path(str(row.get("file", ""))).resolve()
    roots = [root.resolve() for root in export_roots(episode_dir)]
    if not any(file_path.is_relative_to(root) for root in roots):
        raise HTTPException(status_code=409, detail="publish_prep receipt 成品路徑越界")
    if not file_path.is_file() or file_path.stat().st_size != int(row.get("file_bytes", -1)):
        raise HTTPException(status_code=409, detail="publish_prep receipt 與成品檔不一致")
    # 這是**發布資料庫**的 release 身分，跟 ADR-069 的 plan record id 是兩個識別
    # 空間（同一個 cut 兩者都有，值不一樣）。`export_matches_plan_record` 講的才是
    # plan record；這裡沿用 release 這個名字，才不會有人把兩者接起來。
    release_id = register_release(
        episode,
        cut_id,
        str(row.get("format", "")),
        str(file_path),
        work_title=str(row.get("work_title", "")),
        file_bytes=file_path.stat().st_size,
        duration_sec=float(row.get("duration_sec", 0)),
    )
    ensure_target(release_id, "youtube")
    logger.info("publish_prep receipt registered: %s/%s", episode, cut_id)
    return get_release(episode, cut_id)


def _apply_packaging_to_release(
    pkg: PackagesFileV1,
    cut_id: str,
    primary_package: int,
    release: dict,
    title_rank: int | None = None,
) -> None:
    target = next((row for row in release["targets"] if row["platform"] == "youtube"), None)
    if target is None:
        raise HTTPException(status_code=409, detail="youtube release target 不存在")
    if target["status"] in {"uploading", "uploaded", "published"}:
        raise HTTPException(status_code=409, detail="影片已進入上傳流程，不能更換 Packaging")
    update_target(target["id"], **_packaging_fields(pkg, cut_id, primary_package, title_rank))


def _packaging_fields(
    pkg: PackagesFileV1,
    cut_id: str,
    primary_package: int,
    title_rank: int | None = None,
) -> dict:
    """修修選的那一組，落到 release target 上是哪個標題、哪張封面（只算，不寫）。"""
    cut = next((row for row in pkg.cuts if row.cut_id == cut_id), None)
    if cut is None:
        raise HTTPException(status_code=404, detail=f"cut not found: {cut_id}")
    title_by_rank = {row.rank: row.text for row in cut.titles}
    selected_package = None
    if cut.format == "long":
        selected_package = next(
            (row for row in cut.packages if row.title_rank == primary_package), None
        )
        if selected_package is None:
            raise HTTPException(status_code=409, detail="primary package 不存在")
    # 修修在標題封面頁直接挑的那條優先（2026-12-21 起標題與封面分開挑）；沒挑過的
    # 舊核准才照舊以封面配方裡選的那條為準（package 編號只是封面 1／2／3）。
    if title_rank is None:
        title_rank = (
            _package_title_rank(selected_package, selected_package.render_recipe)
            if selected_package is not None
            else primary_package
        )
    if title_rank not in title_by_rank:
        raise HTTPException(status_code=409, detail="primary package 的標題不存在")
    fields = {"title": title_by_rank[title_rank]}
    if selected_package is not None:
        fields["thumbnail_path"] = selected_package.thumbnail_png
    return fields


_PRIVACY_TEXT = {"private": "私人", "unlisted": "不公開", "public": "公開"}


def _youtube_view(pkg: PackagesFileV1, view: dict) -> dict | None:
    """這一支已經在 YouTube 上了嗎？在的話，YouTube 上的標題封面跟修修現在選的一不一樣。

    只讀。上傳之後再按「用這組標題和封面」只會記下來；要換到 YouTube 是另一顆鈕
    （`packaging_push_youtube`），按了先確認。
    """
    cut_id = view["cut"].cut_id
    release = get_release(pkg.episode, cut_id)
    target = next(
        (row for row in (release or {}).get("targets") or [] if row.get("platform") == "youtube"),
        None,
    )
    if not target or not target.get("video_id"):
        return None
    if target.get("status") not in {"uploaded", "published"}:
        return None
    public = (
        target.get("status") == "published" or target.get("platform_privacy_status") == "public"
    )
    info = {
        "public": public,
        "privacy": _PRIVACY_TEXT.get(target.get("platform_privacy_status") or "", "私人"),
        "studio_url": youtube_status.studio_url(str(target["video_id"])),
        "new_title": None,
        "new_cover": None,
    }
    approval = view.get("approval")
    if approval is None or not approval.approved:
        return info
    try:
        fields = _packaging_fields(pkg, cut_id, approval.primary_package, approval.title_rank)
    except HTTPException:
        return info
    if fields.get("title") and fields["title"] != target.get("title"):
        info["new_title"] = fields["title"]
    if fields.get("thumbnail_path") and fields["thumbnail_path"] != target.get("thumbnail_path"):
        info["new_cover"] = fields["thumbnail_path"]
    return info


def _package_title_rank(package, recipe) -> int:
    """這包封面配的是哪一條標題：配方有選就用配方的，沒有才退回 package 編號。"""
    if recipe is not None and getattr(recipe, "title_rank", None):
        return int(recipe.title_rank)
    return int(package.title_rank)


@page_router.get("", response_class=HTMLResponse)
def packaging_list(request: Request, nakama_auth: str | None = Cookie(None)):
    if not check_auth(nakama_auth):
        return RedirectResponse("/login?next=/bridge/packaging", status_code=302)
    return _templates.TemplateResponse(
        request,
        "packaging_list.html",
        {"rows": _scan_episodes(), "asset_version": _SHOSHO_ASSET_VERSION},
    )


@page_router.get("/{episode_slug}/thumbnail/{filename}")
async def packaging_thumbnail(
    episode_slug: str,
    filename: str,
    nakama_auth: str | None = Cookie(None),
) -> FileResponse:
    if not check_auth(nakama_auth):
        raise HTTPException(status_code=401, detail="unauthorized")
    if filename != Path(filename).name or not filename.lower().endswith(".png"):
        raise HTTPException(status_code=403, detail="僅限 Packaging PNG")
    ctx = _board_context(episode_slug)
    refs = {
        package.thumbnail_png
        for cut in ctx["pkg"].cuts
        for package in cut.packages
        if Path(package.thumbnail_png).name == filename
    }
    if len(refs) != 1:
        raise HTTPException(status_code=404, detail="Packaging 縮圖不存在或不唯一")
    path = get_vault_path() / refs.pop()
    try:
        path.resolve().relative_to((_packaging_root() / episode_slug).resolve())
    except ValueError as exc:
        raise HTTPException(status_code=403, detail="Packaging 縮圖超出 episode 目錄") from exc
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Packaging 縮圖檔不存在")
    return FileResponse(path, media_type="image/png")


@page_router.get("/{episode_slug}/cutout/{filename}")
async def packaging_cutout(
    episode_slug: str,
    filename: str,
    nakama_auth: str | None = Cookie(None),
) -> FileResponse:
    """Serve a registered episode cutout through the mounted Packaging router."""
    if not check_auth(nakama_auth):
        raise HTTPException(status_code=401, detail="unauthorized")
    if filename != Path(filename).name or not filename.lower().endswith(".png"):
        raise HTTPException(status_code=403, detail="僅限 Packaging cutout PNG")
    choices = _load_cutout_choices(episode_slug)
    allowed = {row["file"] for rows in choices.values() for row in rows}
    if filename not in allowed:
        raise HTTPException(status_code=404, detail="Packaging cutout 不存在或未登記")
    path = get_vault_path() / "Attachments" / "cutouts" / "podcast" / episode_slug / filename
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Packaging cutout 檔不存在")
    return FileResponse(path, media_type="image/png")


@page_router.get("/{episode_slug}/candidate/{filename}")
async def packaging_candidate(
    episode_slug: str,
    filename: str,
    nakama_auth: str | None = Cookie(None),
) -> FileResponse:
    """Serve a pre-manifest thumbnail candidate PNG from ``Attachments/packaging/{ep}/``.

    S7 gate 的變體候選圖（thumbnail-brainstorm variant 流）還沒進 manifest，
    走這條；已登記的正式縮圖走上面的 manifest-gated ``/thumbnail/``。
    （原 ``/bridge/projects/gate/thumbnail/packaging/…`` — ADR-068 隨 project
    workspace 退役搬入本 router，去掉假 slug hack。）
    """
    if not check_auth(nakama_auth):
        raise HTTPException(status_code=401, detail="unauthorized")
    if filename != Path(filename).name or not filename.lower().endswith(".png"):
        raise HTTPException(status_code=403, detail="僅限 Packaging PNG")
    path = _packaging_root() / episode_slug / filename
    try:
        path.resolve().relative_to(_packaging_root().resolve())
    except ValueError as exc:
        raise HTTPException(status_code=403, detail="候選圖超出 packaging 目錄") from exc
    if not path.is_file():
        raise HTTPException(status_code=404, detail=f"packaging candidate missing: {filename}")
    return FileResponse(path, media_type="image/png")


# N1 卡型的固定素材（背景圖、頻道 logo）。packaging gate 的排版預覽要它們才畫得
# 出跟成品一樣的東西。**白名單，不吃任意路徑**——這兩支是 composition 寫死的。
_STILL_ASSETS = {
    "bg": Path(r"E:/data/podcast thumbnail background.png"),
    "logo": Path(r"E:/data/podcast thumbnail props/channel_logo_face_white.png"),
}


@page_router.get("/still-asset/{name}")
async def packaging_still_asset(name: str, nakama_auth: str | None = Cookie(None)) -> FileResponse:
    """Serve a fixed N1 composition asset by whitelist key (``bg`` / ``logo``)."""
    if not check_auth(nakama_auth):
        raise HTTPException(status_code=401, detail="unauthorized")
    path = _STILL_ASSETS.get(name)
    if path is None:
        raise HTTPException(status_code=404, detail=f"unknown asset: {name}")
    if not path.is_file():
        raise HTTPException(status_code=404, detail=f"asset missing on disk: {path.name}")
    return FileResponse(path, media_type="image/png")


@page_router.get("/{episode_slug}/recipe-asset/{filename}")
async def packaging_recipe_asset(
    episode_slug: str,
    filename: str,
    nakama_auth: str | None = Cookie(None),
) -> FileResponse:
    """Serve only an episode-local PNG explicitly referenced by a package recipe."""
    if not check_auth(nakama_auth):
        raise HTTPException(status_code=401, detail="unauthorized")
    if filename != Path(filename).name or not filename.lower().endswith(".png"):
        raise HTTPException(status_code=403, detail="僅限 Packaging recipe PNG")
    ctx = _board_context(episode_slug)
    refs = {
        package.render_recipe.book_cover
        for cut in ctx["pkg"].cuts
        for package in cut.packages
        if package.render_recipe
        and package.render_recipe.book_cover
        and Path(package.render_recipe.book_cover).name == filename
    }
    if len(refs) != 1:
        raise HTTPException(status_code=404, detail="Recipe asset 不存在或不唯一")
    path = get_vault_path() / refs.pop()
    try:
        path.resolve().relative_to((_packaging_root() / episode_slug).resolve())
    except ValueError as exc:
        raise HTTPException(status_code=403, detail="Recipe asset 超出 episode 目錄") from exc
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Recipe asset 檔不存在")
    return FileResponse(path, media_type="image/png")


@page_router.get("/{episode_slug}/center-visual/{cut_id}/{package_rank}")
async def packaging_center_visual(
    episode_slug: str,
    cut_id: str,
    package_rank: int,
    nakama_auth: str | None = Cookie(None),
) -> FileResponse:
    """Serve the center visual bound to exactly one package rank."""
    if not check_auth(nakama_auth):
        raise HTTPException(status_code=401, detail="unauthorized")
    ep_dir = _packaging_root() / episode_slug
    pkg = parse_packages(ep_dir / "packages.json")
    cut = next((row for row in pkg.cuts if row.cut_id == cut_id), None)
    package = next(
        (row for row in (cut.packages if cut else []) if row.title_rank == package_rank),
        None,
    )
    if package is None:
        raise HTTPException(status_code=404, detail="package 不存在")
    recipe = package.render_recipe or _legacy_reaction_recipe(
        ep_dir,
        episode=pkg.episode,
        cut_id=cut_id,
        package=package,
    )
    if (
        recipe is None
        or recipe.composition != "thumbnail_reaction"
        or not recipe.center_visual_asset
    ):
        raise HTTPException(status_code=404, detail="package 沒有中央主圖")
    path = (get_vault_path() / recipe.center_visual_asset).resolve()
    try:
        path.relative_to(ep_dir.resolve())
    except ValueError as exc:
        raise HTTPException(status_code=403, detail="中央主圖超出 episode 目錄") from exc
    if path.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"} or not path.is_file():
        raise HTTPException(status_code=404, detail="中央主圖不存在")
    return FileResponse(path)


_WATCHER_STALE_SEC = 120


def _host_has_run_a_watcher(state: dict) -> bool:
    """這台機器的狀態檔裡有沒有任何 watcher 回報過（不管現在還活不活著）。

    有＝這台是出圖機，watcher 沒回報就是掛了，要講「沒有人在出圖」。
    沒有＝這台只是 gate（VPS），進度記在別台，這裡本來就看不到。
    """
    watchers = state.get("_watchers")
    return isinstance(watchers, dict) and bool(watchers)


def _watcher_covering(state: dict, episode_slug: str, cut_id: str, package_rank: int) -> str | None:
    """有沒有一支還活著的 watcher 守備這個 package？回它最後回報的時間，或 None。

    watcher 每一圈把守備範圍寫進 state（`_watchers`）；`None` 的欄位代表不設限。
    超過 _WATCHER_STALE_SEC 沒回報就當它不在了——寧可說「沒人在聽」也不要讓修修
    對著一條永遠不動的進度條等。
    """
    watchers = state.get("_watchers")
    if not isinstance(watchers, dict):
        return None
    now = datetime.now(timezone.utc)
    for row in watchers.values():
        if not isinstance(row, dict):
            continue
        if row.get("episode_slug") not in (None, episode_slug):
            continue
        if row.get("cut_id") not in (None, cut_id):
            continue
        if row.get("package_rank") not in (None, package_rank):
            continue
        try:
            seen = datetime.fromisoformat(str(row.get("seen_at")))
        except (TypeError, ValueError):
            continue
        if seen.tzinfo is None:
            seen = seen.replace(tzinfo=timezone.utc)
        if (now - seen).total_seconds() <= _WATCHER_STALE_SEC:
            return seen.astimezone().strftime("%H:%M:%S")
    return None


def _center_candidates(ep_dir: Path, cut_id: str) -> CenterCandidatesFileV1 | None:
    """這支 cut 的中央卡候選池——gate 上那排可以點的圖庫縮圖。

    修修 2026-08-29：「來源的圖要多一點，要不然很難選，這些都需要上圖庫去找。」
    在此之前 gate 只能挑臉、挑標題、打大字；中央圖是 hidden field，只能原樣帶回。
    池子由桌機端的 stage_center_candidates.py 從 Envato 搜出來、下浮水印預覽，
    正式授權檔等修修選定後才下——挑十張下十張授權檔，九張是白下的。

    檔案壞掉時回 None 而不是 500：候選池是錦上添花，沒有它 gate 仍然要能核准。
    """
    path = ep_dir / "center-candidates" / f"{cut_id}.json"
    if not path.is_file():
        return None
    try:
        return CenterCandidatesFileV1.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValidationError) as exc:
        logger.warning("center candidates unreadable for %s/%s: %s", ep_dir.name, cut_id, exc)
        return None


@page_router.get("/{episode_slug}/center-candidate/{cut_id}/{candidate_id}")
async def packaging_center_candidate(
    episode_slug: str,
    cut_id: str,
    candidate_id: str,
    nakama_auth: str | None = Cookie(None),
) -> FileResponse:
    """Serve one staged center-card candidate preview."""
    if not check_auth(nakama_auth):
        raise HTTPException(status_code=401, detail="unauthorized")
    ep_dir = _packaging_root() / episode_slug
    pool = _center_candidates(ep_dir, cut_id)
    candidate = next(
        (row for row in (pool.candidates if pool else []) if row.candidate_id == candidate_id),
        None,
    )
    if candidate is None:
        raise HTTPException(status_code=404, detail="候選圖不存在")
    path = (get_vault_path() / candidate.preview_png).resolve()
    try:
        path.relative_to(ep_dir.resolve())
    except ValueError as exc:
        raise HTTPException(status_code=403, detail="候選圖超出 episode 目錄") from exc
    if path.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"} or not path.is_file():
        raise HTTPException(status_code=404, detail="候選圖檔不存在")
    return FileResponse(path)


@page_router.get("/{episode_slug}/render-status/{cut_id}/{package_rank}")
async def packaging_render_status(
    episode_slug: str,
    cut_id: str,
    package_rank: int,
    requested_at: str,
    nakama_auth: str | None = Cookie(None),
) -> JSONResponse:
    """Return the exact desktop-render state for one saved package recipe.

    The client must present the recipe timestamp it just saved.  A stale tab therefore
    cannot accidentally display another package or a newer revision as its own result.
    """
    if not check_auth(nakama_auth):
        raise HTTPException(status_code=401, detail="unauthorized")
    if package_rank < 1 or package_rank > 3:
        raise HTTPException(status_code=404, detail="package 不存在")

    ep_dir = _packaging_root() / episode_slug
    try:
        packages = parse_packages(ep_dir / "packages.json")
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="packaging episode 不存在") from exc
    cut = next((row for row in packages.cuts if row.cut_id == cut_id), None)
    if cut is None:
        raise HTTPException(status_code=404, detail="cut 不存在")
    package = next((row for row in cut.packages if row.title_rank == package_rank), None)
    if package is None:
        raise HTTPException(status_code=404, detail="package 不存在")
    recipe = package.render_recipe
    if recipe is None:
        raise HTTPException(status_code=409, detail="這個 package 尚未儲存 render 配方")
    expected = recipe.requested_at.isoformat()
    if not _same_requested_at(requested_at, expected):
        raise HTTPException(status_code=409, detail="這份 render 狀態不屬於目前配方")

    key = f"{episode_slug}/{cut_id}/r{package_rank}"
    state: dict = {}
    state_path = _render_watcher_state_path()
    if state_path.is_file():
        try:
            loaded = json.loads(state_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                state = loaded
        except (json.JSONDecodeError, OSError):
            # A partial/corrupt state file cannot be trusted as success or failure.
            state = {}
    row = state.get(key) if isinstance(state.get(key), dict) else None
    row_matches = row is not None and _same_requested_at(str(row.get("requested_at", "")), expected)
    if not row_matches and getattr(recipe, "rendered_png", None):
        # attach 交付的配方本來就帶著成品 PNG，watcher 刻意跳過、永遠不會寫 state 列。
        # 不在這裡判 done，進度條會永遠「排隊中」，旁邊的配方狀態卻是「已出圖」。
        row = None
        status = "done"
        message = "封面已交付"
        error = None
        error_detail = None
        attended = True
    elif not row_matches:
        status = "queued"
        # 「排隊中」和「根本沒人在聽」在畫面上長得一模一樣——一條不停跳動的進度條。
        # 修修 2026-08-29 連續三次對著它等，三次都是後者：跑著的 watcher 綁死在
        # 別的 cut 上，這支永遠不會被撿走。動畫還讓人以為正在處理。
        watching = _watcher_covering(state, episode_slug, cut_id, package_rank)
        attended = watching is not None
        if watching is None and not _host_has_run_a_watcher(state):
            # 這台從來沒有 watcher 回報過＝它只是 gate，出圖在別台（桌機）。出圖進度只記在
            # 跑 watcher 那台的 logs/ 裡，這台讀不到——所以「沒有人在出圖」是這台不知道，
            # 不是真的沒人。2026-12-11 修修存完配方就是對著那句話等，桌機其實 13 秒後就
            # 接手了。不知道就說不知道：attended 給 None，前端不放會動的進度條。
            attended = None
            message = "配方已存。出圖在桌機進行，這裡看不到進度；出完圖同步回來，下面的封面會自己換"
            error_detail = (
                f"這台的 render watcher 狀態檔沒有任何 watcher 回報過（{state_path}）。"
                "出圖進度只記在跑 scripts/render_watcher.py 的那台機器上。"
            )
        elif watching is None:
            # 警告本身要留——它在說「你按了也不會有事發生」。但「去起一支 watcher」
            # 的對象不是站在 gate 前面的修修，指令搬進技術細節（2026-09-14 盤點）。
            message = "配方已存，但現在沒有人在出圖——這支不會自己動起來"
            error_detail = (
                "沒有 render watcher 覆蓋這支。桌機端起一支："
                "scripts/render_watcher.py --render-requests-only "
                f"--episode-slug {episode_slug} --cut-id {cut_id}"
            )
        else:
            message = "配方已存，排隊等出圖"
            error_detail = f"watcher 最後回報 {watching}"
        error = None
    else:
        raw_status = row.get("status")
        if raw_status not in {"running", "done", "failed"}:
            # Backward-compatible read of watcher state written before explicit statuses.
            raw_status = "done" if row.get("ok") is True else "failed"
        status = raw_status
        raw_error = str(row.get("last_error") or "")[:2000] or None
        streak = _timeout_streak(state)
        message = {
            "running": "正在 render 新封面",
            "done": "新封面已完成",
            "failed": _render_failure_sentence(raw_error, timeout_streak=streak),
        }[status]
        # 原文留著，但不再直接印在進度條上——2026-09-14 修修看到的是一整段
        # `subprocess.TimeoutExpired: Command '[...]'`，那是給工程師追查用的，
        # 不是給站在 gate 前面的人判斷用的。前端收進可展開的細節裡。
        error = None
        error_detail = raw_error
        if status == "failed" and streak >= 2 and looks_like_render_timeout(raw_error):
            # 重啟指令給工程師看，不印在進度條上——但它必須在畫面上拿得到，否則
            # 「要重啟」這句話沒有下一步。
            error_detail = (
                f"桌機端 render watcher 連續 {streak} 次逾時。在桌機的 PowerShell "
                r"執行 scripts\restart_thousand_sunny.ps1 重啟"
                "（Bridge 與兩支 watcher 一起重啟，不會多開一份）。\n\n"
                f"{raw_error or ''}"
            )
        attended = True

    thumbnail_url = None
    if status == "done":
        # 版本跟著圖檔走，不跟著配方走（見 _thumbnail_url）。配方說出完了、圖檔還沒同步到
        # 這台時，這裡回的網址會跟頁面上那張一樣——前端據此知道「還沒換」，繼續等。
        thumbnail_url = _thumbnail_url(episode_slug, package.thumbnail_png)
    # 進度（queued/running/done/failed）講的是「桌機端這一輪做到哪」，配方三態講的
    # 是「現有封面配不配得上這份配方」。兩者必須由同一次讀檔算出來，否則進度條寫著
    # 「新封面已完成」、旁邊的狀態卻還停在「尚未出圖」，人不知道要信哪一個。
    recipe_state = _recipe_render_state(package.render_recipe, package.thumbnail_png)
    return JSONResponse(
        {
            "status": status,
            # 有沒有人在做。false 時前端要停掉進度條動畫——會動的條就是在說
            # 「正在處理」，而那時候其實沒有任何人在處理。
            "attended": attended,
            "recipe_state": recipe_state,
            "message": message,
            "error": error,
            # 原始 stderr。前端收進 <details>，預設不展開——它是追查用的證物，
            # 不是裁決用的資訊。
            "error_detail": error_detail,
            "episode_slug": episode_slug,
            "cut_id": cut_id,
            "package_rank": package_rank,
            "requested_at": requested_at,
            "thumbnail_url": thumbnail_url,
        },
        headers={"Cache-Control": "no-store"},
    )


@page_router.get("/{episode_slug}", response_class=HTMLResponse)
def packaging_board(
    request: Request,
    episode_slug: str,
    edited: str | None = None,
    composed: str | None = None,
    package_rank: int | None = None,
    cut: str | None = None,
    saved: str | None = None,
    nakama_auth: str | None = Cookie(None),
):
    """標題與封面頁。**打開它不做任何事**——只讀。

    2026-12-21 之前，帶 `release_pending=1` 打開會登錄 release、叫 Claude 寫描述，
    Approve 在成品還沒輸出時會開 Resolve 輸出。那天驗收站拿舊資料庫，以為完整版
    還沒輸出，按下 Approve 就把 G 槽上的完整版蓋掉了。現在這頁只記錄修修的決定；
    輸出影片在「看成片」那一頁、按鈕上寫明「用 Resolve 輸出」，另外按。
    舊網址帶的 `release_pending`／`description_pending` 參數一律忽略。
    """
    if not check_auth(nakama_auth):
        return RedirectResponse(f"/login?next=/bridge/packaging/{episode_slug}", status_code=302)
    from thousand_sunny.routers.youtube_packaging import is_youtube_episode

    ep_dir = _packaging_root() / episode_slug
    if ep_dir.is_dir() and is_youtube_episode(ep_dir):
        return RedirectResponse(f"/bridge/youtube-packaging/{episode_slug}", status_code=303)
    ctx = _board_context(episode_slug)
    focused_cut = cut
    pending_cut = None
    if ctx["cut_tabs"]:
        focused_cut = focused_cut or ctx["cut_tabs"][0]["cut_id"]
        selected_tab = next((tab for tab in ctx["cut_tabs"] if tab["cut_id"] == focused_cut), None)
        if selected_tab is None:
            raise HTTPException(status_code=404, detail=f"cut not found: {focused_cut}")
        focused = [view for view in ctx["cuts"] if view["cut"].cut_id == focused_cut]
        ctx["cuts"] = focused
        if not focused:
            pending_cut = selected_tab
    elif cut:
        focused = [view for view in ctx["cuts"] if view["cut"].cut_id == cut]
        if not focused:
            raise HTTPException(status_code=404, detail=f"cut not found: {cut}")
        ctx["cuts"] = focused
    for view in ctx["cuts"]:
        view["export"] = _export_view(ctx["pkg"].episode, view["cut"].cut_id)
        view["chosen_title_rank"] = _chosen_title_rank(view)
        view["chosen_package_rank"] = _chosen_package_rank(view, package_rank)
        view["youtube"] = _youtube_view(ctx["pkg"], view)
    ctx["asset_version"] = _SHOSHO_ASSET_VERSION
    # 剛存完配方那支：組封面區保持展開（<details> 會因重載收起）
    ctx["composed_cut"] = composed
    ctx["edited_cut"] = edited
    ctx["editor_package_rank"] = package_rank
    ctx["focused_cut"] = focused_cut
    ctx["pending_cut"] = pending_cut
    ctx["saved"] = bool(saved)
    ctx["ebar"] = build_episode_bar(ctx["pkg"].episode, here_of(request))
    return _templates.TemplateResponse(request, "packaging_board.html", ctx)


def _chosen_title_rank(view: dict) -> int | None:
    """頁面上預選哪一條標題：核准過就用核准的；否則用第一組封面配方裡選的那條。"""
    approval = view.get("approval")
    if approval is not None and approval.approved:
        if approval.title_rank:
            return approval.title_rank
        item = next(
            (p for p in view["packages"] if p["pkg"].title_rank == approval.primary_package),
            None,
        )
        if item is not None and item["title"] is not None:
            return item["title"].rank
    if view["packages"] and view["packages"][0]["title"] is not None:
        return view["packages"][0]["title"].rank
    titles = sorted(view["cut"].titles, key=lambda t: t.rank)
    return titles[0].rank if titles else None


def _chosen_package_rank(view: dict, composed_rank: int | None) -> int | None:
    """頁面上預選哪一張封面：剛組完的那張 → 核准過的那張 → 第一張。

    修修 2026-12-24（20261222 洪元建）：他在〈組封面〉重做封面 3，存完回來選項還停在
    封面 1，按下「用這組標題和封面」就把封面 1 送進上傳資料。
    """
    ranks = [item["pkg"].title_rank for item in view["packages"]]
    if composed_rank in ranks:
        return composed_rank
    approval = view.get("approval")
    if approval is not None and approval.approved and approval.primary_package in ranks:
        return approval.primary_package
    return ranks[0] if ranks else None


def _export_view(episode: str, cut_id: str) -> dict:
    """這一支的成品輸出到哪了——只讀，給頁面上那一行狀態用。

    - ``ready``：輸出好了（有 release，或 receipt 寫著 rendered）
    - ``rendering``：Resolve 正在輸出
    - ``failed``：上一次輸出失敗（附原因）
    - ``none``：還沒輸出
    """
    release = get_release(episode, cut_id)
    if release is not None:
        return {
            "state": "ready",
            "at": _taipei_minute(release.get("rendered_at") or release.get("created_at")),
            "minutes": round(float(release.get("duration_sec") or 0) / 60),
        }
    try:
        payload = _publish_prep_state(_episode_dir(episode), cut_id, write=False)
    except (HTTPException, OSError):
        return {"state": "none"}
    if not payload:
        return {"state": "none"}
    status = payload.get("status")
    if status == "rendering":
        return {"state": "rendering", "at": _taipei_minute(payload.get("started_at"))}
    if status == "failed":
        return {"state": "failed", "error": str(payload.get("error") or "")}
    if status == "rendered":
        row = next((r for r in payload.get("cuts", []) if r.get("cut_id") == cut_id), {})
        return {
            "state": "ready",
            "at": None,
            "minutes": round(float(row.get("duration_sec") or 0) / 60),
        }
    return {"state": "none"}


def _taipei_minute(value: object) -> str | None:
    """ISO 時間 → 台北時間「12/18 22:02」；讀不懂就不顯示。"""
    if not value:
        return None
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    local = moment.astimezone(_TAIPEI)
    return f"{local.month}/{local.day} {local:%H:%M}"


def finish_export(episode: str, cut_id: str) -> None:
    """一支成品輸出完之後要接的事：登錄、套上已核准的標題封面、開始寫描述。

    由輸出那支背景程式結束時呼叫（看成片頁的「用 Resolve 輸出」、工作台的完整版
    輸出）。標題封面還沒核准就只登錄——描述要等標題定了才寫得出來
    （`publish_description.py` 讀的是核准的那一組）。
    """
    release = _release_from_receipt(episode, cut_id)
    if release is None:
        return
    slug = _packaging_slug_for(episode)
    if slug is None:
        return
    ctx = _board_context(slug)
    approval = next((row["approval"] for row in ctx["cuts"] if row["cut"].cut_id == cut_id), None)
    if approval is None or not approval.approved:
        return
    _apply_packaging_to_release(
        ctx["pkg"], cut_id, approval.primary_package, release, approval.title_rank
    )
    _ensure_description_handoff(episode, cut_id, release)


def _packaging_slug_for(episode: str) -> str | None:
    """集數資料夾名 → vault packaging 目錄名（看 packages.json 的 episode 欄位）。"""
    root = _packaging_root()
    if not root.is_dir():
        return None
    for child in sorted(root.iterdir()):
        path = child / "packages.json"
        if not path.is_file():
            continue
        try:
            if json.loads(path.read_text(encoding="utf-8")).get("episode") == episode:
                return child.name
        except (OSError, json.JSONDecodeError):
            continue
    return None


def _save_title_text(episode_slug: str, cut_id: str, rank: int, text: str) -> bool:
    """改一條標題的字並落盤；字沒變就什麼都不做。回傳有沒有改。

    首次改字把原文存進 `original_text` 並蓋 `edited_at`——archetype_id /
    angle_combo / cite / payoff 描述的是**原句**，沒有這欄推導鏈就會謊稱手改後
    的文字是 panel 跑出來的。重複改字保留最初的 original_text。
    """
    path = _packaging_root() / episode_slug / "packages.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    edited = False
    for raw_cut in data["cuts"]:
        if raw_cut["cut_id"] != cut_id:
            continue
        target = next((t for t in raw_cut["titles"] if t.get("rank") == rank), None)
        if target is None:
            raise HTTPException(status_code=404, detail=f"{cut_id} 沒有 rank {rank} 的標題")
        if target["text"] != text:
            # setdefault 不夠：TitleV1 序列化後 original_text 這個 key 是存在的
            # （值 null），setdefault 看到 key 就不寫 → 推導鏈斷掉（2026-08-14
            # browser UAT 抓到：改完字 original_text 還是 null）。
            if not target.get("original_text"):
                target["original_text"] = target["text"]
            target["edited_at"] = datetime.now(timezone.utc).isoformat()
            target["text"] = text
            edited = True
        break
    if edited:
        PackagesFileV1.model_validate(data)  # 驗證失敗即不落盤
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        logger.info("packaging title edit: %s/%s rank=%s", episode_slug, cut_id, rank)
    return edited


@page_router.post("/{episode_slug}/approve")
def packaging_approve(
    episode_slug: str,
    cut_id: str = Form(..., max_length=_EP_SLUG_MAX),
    primary_package: int | None = Form(None),
    title_rank: int | None = Form(None, ge=1, le=5),
    title_text_1: str | None = Form(None, max_length=_TITLE_MAX),
    title_text_2: str | None = Form(None, max_length=_TITLE_MAX),
    title_text_3: str | None = Form(None, max_length=_TITLE_MAX),
    title_text_4: str | None = Form(None, max_length=_TITLE_MAX),
    title_text_5: str | None = Form(None, max_length=_TITLE_MAX),
    nakama_auth: str | None = Cookie(None),
):
    """「用這組標題和封面」：寫 approval.json——**只記錄修修的決定**。

    2026-12-21 起這顆鈕永遠不輸出影片（理由見 `packaging_board`）。成品已經輸出、
    登錄過的話，順手把標題與封面填進那一支的上傳資料，並開始寫描述草稿；還沒輸出
    就只記錄，等輸出完由 `finish_export` 接上。

    標題與封面分開挑：`title_rank` 是上架標題用第幾條；`title_text_N` 是頁面上
    第 N 條標題現在的字——修修直接在列表上改，改過的每一條都存（跟 `/title` 同一套
    寫法，原句會留下來）。
    """
    if not check_auth(nakama_auth):
        return RedirectResponse("/login?next=/bridge/packaging", status_code=302)
    if primary_package is None:
        raise HTTPException(status_code=400, detail="approve 需要指定 primary_package (1–3)")

    ctx = _board_context(episode_slug)  # 同時擋 conflict / 壞檔
    pkg: PackagesFileV1 = ctx["pkg"]
    cut = next((c for c in pkg.cuts if c.cut_id == cut_id), None)
    if cut is None:
        raise HTTPException(status_code=404, detail=f"cut not found: {cut_id}")
    if cut.format == "long" and not any(p.title_rank for p in cut.packages):
        raise HTTPException(status_code=409, detail="長片尚無 package，先跑 thumbnail-brainstorm")
    if cut.format == "long" and not any(row.title_rank == primary_package for row in cut.packages):
        raise HTTPException(status_code=409, detail="primary package 不存在")
    if title_rank is not None and not any(t.rank == title_rank for t in cut.titles):
        raise HTTPException(status_code=409, detail=f"{cut_id} 沒有第 {title_rank} 條標題")
    texts = {
        1: title_text_1,
        2: title_text_2,
        3: title_text_3,
        4: title_text_4,
        5: title_text_5,
    }
    current = {t.rank: t.text for t in cut.titles}
    edits = {
        rank: raw.strip()
        for rank, raw in texts.items()
        if raw is not None and rank in current and raw.strip() != current[rank]
    }
    if any(not text for text in edits.values()):
        raise HTTPException(status_code=400, detail="標題不可為空")
    for rank, text in edits.items():
        _save_title_text(episode_slug, cut_id, rank, text)
    if edits:
        ctx = _board_context(episode_slug)
        pkg = ctx["pkg"]

    ep_dir = _packaging_root() / episode_slug
    existing = _load_approvals(ep_dir, pkg.episode)
    prev = next((a for a in existing.approvals if a.cut_id == cut_id), None)
    entry = ApprovalV1(
        cut_id=cut_id,
        approved=True,
        primary_package=primary_package,
        title_rank=title_rank,
        # 兩個欄位只為讀得動舊檔而留在 schema 裡；Reject 拿掉後永遠不再寫入，
        # 但已經有值的舊集數（例如 20260805 林之晨 full）要原樣保留，不去覆寫歷史。
        reject_note=prev.reject_note if prev else None,
        decided_at=datetime.now(timezone.utc),
        decision="approve",
        # 挑臉／打大字是另一支 form 寫的，approve 不可以把它們洗掉
        # （2026-08-14 browser UAT 抓到：勾完變體再 approve，選擇整個不見）。
        selected_variant=prev.selected_variant if prev else None,
        bigtext_request=prev.bigtext_request if prev else None,
        center_search_request=prev.center_search_request if prev else None,
        render_request=prev.render_request if prev else None,
        revision_job=prev.revision_job if prev else None,
    )
    others = [a for a in existing.approvals if a.cut_id != cut_id]
    updated = ApprovalFileV1(episode=pkg.episode, approvals=[*others, entry])
    (ep_dir / "approval.json").write_text(
        updated.model_dump_json(indent=2) + "\n", encoding="utf-8"
    )
    logger.info("packaging approve: %s/%s", episode_slug, cut_id)

    release = get_release(pkg.episode, cut_id)
    if release is None:
        try:
            release = _release_from_receipt(pkg.episode, cut_id)
        except HTTPException:
            release = None  # 成品對不上現行版本：只記錄決定，輸出那一步會再處理
    if release is not None:
        target = _youtube_target(release)
        if target["status"] not in {"uploading", "uploaded", "published"}:
            _apply_packaging_to_release(pkg, cut_id, primary_package, release, title_rank)
            _ensure_description_handoff(pkg.episode, cut_id, release)
    return RedirectResponse(
        f"/bridge/packaging/{quote(episode_slug, safe='')}?cut={quote(cut_id, safe='')}&saved=1",
        status_code=303,
    )


@page_router.post("/{episode_slug}/youtube")
def packaging_push_youtube(
    episode_slug: str,
    cut_id: str = Form(...),
    nakama_auth: str | None = Cookie(None),
):
    """影片已經上傳之後，把修修新選的標題／封面換到 YouTube 上那支影片。

    唯一會改 YouTube 上影片的按鈕；描述、標籤、公開設定都不動。按了先確認（頁面上的視窗）。
    """
    if not check_auth(nakama_auth):
        return RedirectResponse("/login?next=/bridge/packaging", status_code=302)
    acceptance.refuse("改 YouTube 上的影片")
    ctx = _board_context(episode_slug)
    view = next((row for row in ctx["cuts"] if row["cut"].cut_id == cut_id), None)
    if view is None:
        raise HTTPException(status_code=404, detail=f"cut not found: {cut_id}")
    approval = view.get("approval")
    if approval is None or not approval.approved:
        raise HTTPException(status_code=409, detail="先選好標題和封面")
    info = _youtube_view(ctx["pkg"], view)
    if info is None:
        raise HTTPException(status_code=409, detail="這一支還沒傳到 YouTube")
    if info["new_title"] or info["new_cover"]:
        target = _youtube_target(get_release(ctx["pkg"].episode, cut_id))
        try:
            youtube_status.push_title_and_cover(
                target,
                title=info["new_title"],
                thumbnail_ref=info["new_cover"],
                vault=get_vault_path(),
            )
        except Exception as exc:  # noqa: BLE001 — 憑證、配額、檔案太大都要讓他看得到
            raise HTTPException(
                status_code=502, detail=f"YouTube 沒有接受：{str(exc)[:300]}"
            ) from exc
    return RedirectResponse(
        f"/bridge/packaging/{quote(episode_slug, safe='')}?cut={quote(cut_id, safe='')}",
        status_code=303,
    )


@page_router.post("/{episode_slug}/description/retry")
async def packaging_retry_description(
    episode_slug: str,
    cut_id: str = Form(..., max_length=_EP_SLUG_MAX),
    nakama_auth: str | None = Cookie(None),
):
    if not check_auth(nakama_auth):
        return RedirectResponse("/login?next=/bridge/packaging", status_code=302)
    ctx = _board_context(episode_slug)
    approval = next((row["approval"] for row in ctx["cuts"] if row["cut"].cut_id == cut_id), None)
    if approval is None or not approval.approved:
        raise HTTPException(status_code=409, detail="Packaging 尚未核准")
    release = get_release(ctx["pkg"].episode, cut_id)
    if release is None:
        raise HTTPException(status_code=409, detail="publish_prep 尚未完成")
    state, _ = _description_state(release, ctx["pkg"].episode, cut_id)
    if state not in {"ready", "generating"}:
        target = _youtube_target(release)
        _start_description_draft(ctx["pkg"].episode, cut_id, int(target["id"]))
    return RedirectResponse(
        f"/bridge/packaging/{quote(episode_slug, safe='')}?cut={quote(cut_id, safe='')}"
        f"#desc-edit-{quote(cut_id, safe='')}",
        status_code=303,
    )


@page_router.post("/{episode_slug}/variant")
def packaging_select_variant(
    episode_slug: str,
    cut_id: str = Form(..., max_length=_EP_SLUG_MAX),
    selected_variant: str = Form("", max_length=_EP_SLUG_MAX),
    bigtext_request: str = Form("", max_length=_NOTE_MAX),
    nakama_auth: str | None = Cookie(None),
):
    """勾封面變體／打封面大字（修修 2026-08-14）— 只寫 approval.json，不動 packages.json。

    勾選是即時生效的（變體 PNG 桌機端已經 render 完，gate 純挑）；打字則是**請求**
    ——VPS 叫不到桌機的 render（ADR-054 D11），桌機端 thumbnail-brainstorm 讀到
    `bigtext_request` 後才重出一張新變體。UI 上要講清楚這個時間差，不要讓修修
    以為打完字圖就變了。

    不改 approved／primary_package／reject_note：挑臉跟拍板是兩件事，挑到一半
    不該被當成已核准。
    """
    if not check_auth(nakama_auth):
        return RedirectResponse("/login?next=/bridge/packaging", status_code=302)

    ctx = _board_context(episode_slug)
    pkg: PackagesFileV1 = ctx["pkg"]
    cut = next((c for c in pkg.cuts if c.cut_id == cut_id), None)
    if cut is None:
        raise HTTPException(status_code=404, detail=f"cut not found: {cut_id}")

    variant = selected_variant.strip() or None
    if variant is not None:
        known = {v.variant_id for p in cut.packages for v in p.variants}
        if variant not in known:
            raise HTTPException(
                status_code=404,
                detail=f"{cut_id} 沒有 variant {variant!r}（已知：{sorted(known)}）",
            )

    ep_dir = _packaging_root() / episode_slug
    existing = _load_approvals(ep_dir, pkg.episode)
    prev = next((a for a in existing.approvals if a.cut_id == cut_id), None)
    entry = ApprovalV1(
        cut_id=cut_id,
        approved=prev.approved if prev else False,
        primary_package=prev.primary_package if prev else 1,
        title_rank=prev.title_rank if prev else None,
        reject_note=prev.reject_note if prev else None,
        decided_at=datetime.now(timezone.utc),
        # 挑變體不是裁決：沒按過 Approve/Reject 就維持 None，board 才不會把
        # 「挑到一半」顯示成 REJECTED（2026-08-14 browser UAT 抓到）。
        decision=prev.decision if prev else None,
        selected_variant=(
            variant if variant is not None else (prev.selected_variant if prev else None)
        ),
        bigtext_request=bigtext_request.strip() or None,
        center_search_request=prev.center_search_request if prev else None,
        render_request=prev.render_request if prev else None,
        revision_job=prev.revision_job if prev else None,
    )
    others = [a for a in existing.approvals if a.cut_id != cut_id]
    updated = ApprovalFileV1(episode=pkg.episode, approvals=[*others, entry])
    (ep_dir / "approval.json").write_text(
        updated.model_dump_json(indent=2) + "\n", encoding="utf-8"
    )
    logger.info(
        "packaging variant: %s/%s variant=%s bigtext=%s",
        episode_slug,
        cut_id,
        entry.selected_variant,
        bool(entry.bigtext_request),
    )
    return RedirectResponse(
        f"/bridge/packaging/{quote(episode_slug, safe='')}?cut={quote(cut_id, safe='')}"
        f"#cut-{cut_id}",
        status_code=303,
    )


def _center_provenance_for(
    *,
    pool: CenterCandidatesFileV1 | None,
    chosen_center: str,
    previous: RenderRequestV1 | None,
    search_request: str | None,
) -> CenterProvenanceV1 | None:
    """挑中的那張圖的來歷——供給管道、出處、搜尋詞、為什麼。

    來歷必須跟著配方走：gate 挑的是浮水印預覽，桌機端換成正式授權檔之後，光看檔名
    已經回溯不到是哪一筆候選（2026-08-29 實際踩到）。

    `why` 取修修自己打的找圖需求——那就是他要這張圖的理由，用他的原話最誠實。沒打過
    需求時記「親自挑選、未附理由」：那是事實，不是編一個理由出來。挑的是原本那張圖
    就沿用舊配方的來歷，不無中生有。
    """
    row = next(
        (item for item in (pool.candidates if pool else []) if item.preview_png == chosen_center),
        None,
    )
    if row is None:
        return previous.center_provenance if previous else None
    wanted = (search_request or "").strip()
    return CenterProvenanceV1(
        supply=row.supply,
        source=row.source,
        query=row.query,
        why=wanted or f"修修在 gate 上親自挑選（未附理由）：{row.title}",
    )


@page_router.post("/{episode_slug}/center-search")
async def packaging_center_search(
    episode_slug: str,
    cut_id: str = Form(..., max_length=_EP_SLUG_MAX),
    center_search_request: str = Form("", max_length=_NOTE_MAX),
    nakama_auth: str | None = Cookie(None),
):
    """候選池都不滿意時，把「我要什麼」寫下來（修修 2026-08-29）。

    跟 `bigtext_request` 同一個道理：Bridge 叫不到圖庫——repo 裡沒有 Elements API
    client，搜尋在 agent 那一端（ADR-054 D11：gate 零 render 零 LLM）。所以按下去
    是**排一個請求**，不是當場換一批圖；桌機端 thumbnail-brainstorm 讀到之後重搜
    回填候選池。UI 上要講清楚這個時間差。

    只寫 approval.json，不動 packages.json——跟挑變體一樣不是裁決。
    """
    if not check_auth(nakama_auth):
        return RedirectResponse("/login?next=/bridge/packaging", status_code=302)
    ctx = _board_context(episode_slug)
    pkg: PackagesFileV1 = ctx["pkg"]
    if not any(row.cut_id == cut_id for row in pkg.cuts):
        raise HTTPException(status_code=404, detail=f"cut not found: {cut_id}")
    wanted = center_search_request.strip()
    if not wanted:
        raise HTTPException(status_code=400, detail="要寫下你想要什麼樣的圖，桌機端才知道怎麼搜")

    ep_dir = _packaging_root() / episode_slug
    existing = _load_approvals(ep_dir, pkg.episode)
    prev = next((a for a in existing.approvals if a.cut_id == cut_id), None)
    entry = ApprovalV1(
        cut_id=cut_id,
        approved=prev.approved if prev else False,
        primary_package=prev.primary_package if prev else 1,
        title_rank=prev.title_rank if prev else None,
        reject_note=prev.reject_note if prev else None,
        decided_at=datetime.now(timezone.utc),
        decision=prev.decision if prev else None,
        selected_variant=prev.selected_variant if prev else None,
        bigtext_request=prev.bigtext_request if prev else None,
        center_search_request=wanted,
        render_request=prev.render_request if prev else None,
        revision_job=prev.revision_job if prev else None,
    )
    others = [a for a in existing.approvals if a.cut_id != cut_id]
    updated = ApprovalFileV1(episode=pkg.episode, approvals=[*others, entry])
    (ep_dir / "approval.json").write_text(
        updated.model_dump_json(indent=2) + "\n", encoding="utf-8"
    )
    logger.info("packaging center search: %s/%s %r", episode_slug, cut_id, wanted[:80])
    return RedirectResponse(
        f"/bridge/packaging/{quote(episode_slug, safe='')}?cut={quote(cut_id, safe='')}"
        f"&composed={quote(cut_id, safe='')}#compose-{cut_id}",
        status_code=303,
    )


@page_router.post("/{episode_slug}/compose")
def packaging_compose(
    episode_slug: str,
    cut_id: str = Form(..., max_length=_EP_SLUG_MAX),
    package_rank: int | None = Form(None, ge=1, le=3),
    title_rank: int = Form(..., ge=1, le=5),
    host_cutout: str = Form(..., max_length=_EP_SLUG_MAX * 4),
    guest_cutout: str = Form(..., max_length=_EP_SLUG_MAX * 4),
    composition: Literal["thumbnail_full", "thumbnail_reaction"] = Form("thumbnail_full"),
    big_text_1: str = Form("", max_length=40),
    big_text_2: str = Form("", max_length=40),
    big_text_3: str = Form("", max_length=40),
    highlight_text: str = Form("", max_length=40),
    title_max_width: int = Form(580, ge=300, le=1000),
    title_font_px: int = Form(100, ge=60, le=200),
    title_font_weight: Literal["thin", "regular", "bold", "extrabold"] = Form("bold"),
    guest_credit: str = Form("", max_length=40),
    book_cover: str = Form("", max_length=_EP_SLUG_MAX * 4),
    book_cover_opacity: float = Form(0.42, ge=0, le=1),
    book_cover_brightness: float = Form(0.38, ge=0, le=1),
    book_cover_height_pct: float = Form(100, ge=20, le=150),
    book_cover_x_pct: float = Form(50.0, ge=0, le=100),
    book_cover_y_pct: float = Form(50.0, ge=0, le=100),
    center_visual_asset: str = Form("", max_length=_EP_SLUG_MAX * 4),
    center_width_pct: float | None = Form(None),
    center_height_px: float | None = Form(None),
    center_x_pct: float | None = Form(None),
    center_y_pct: float | None = Form(None),
    geometry_mode: str = Form("auto", max_length=8),
    # 字塊位置與它自己的 manual 旗標。跟人物的 geometry_mode 分開：只挪字不該連帶
    # 鎖住人物的自動解算，反之亦然。
    text_center_pct: float = Form(50.0, ge=0, le=100),
    text_top_pct: float = Form(44.0, ge=0, le=100),
    text_position_mode: str = Form("auto", max_length=8),
    host_height_pct: float = Form(0.0),
    host_x_pct: float = Form(0.0),
    host_y_pct: float = Form(0.0),
    guest_height_pct: float = Form(0.0),
    guest_x_pct: float = Form(0.0),
    guest_y_pct: float = Form(0.0),
    nakama_auth: str | None = Cookie(None),
):
    """存「封面配方」：哪張臉、什麼大字、哪個詞加橘框（修修 2026-08-14 裁決）。

    **gate 不 render**（D11 不變）——這裡只寫配方，桌機端 thumbnail-brainstorm
    讀 `render_request` 後**出圖一次**。這比預先窮舉變體省：cutout × 大字的組合
    數是乘法，而他真正想要的那一組往往不在預先 render 的清單裡。
    """
    if not check_auth(nakama_auth):
        return RedirectResponse("/login?next=/bridge/packaging", status_code=302)

    ctx = _board_context(episode_slug)
    pkg: PackagesFileV1 = ctx["pkg"]
    cut = next((c for c in pkg.cuts if c.cut_id == cut_id), None)
    if cut is None:
        raise HTTPException(status_code=404, detail=f"cut not found: {cut_id}")
    target_rank = package_rank or title_rank  # legacy forms used title_rank as the package id
    target_package = next((p for p in cut.packages if p.title_rank == target_rank), None)
    if target_package is None:
        raise HTTPException(status_code=404, detail=f"package not found: rank {target_rank}")

    choices = ctx["cutouts"]
    known = {c["vault_path"] for c in choices["host"]} | {c["vault_path"] for c in choices["guest"]}
    for label, val in (("host_cutout", host_cutout), ("guest_cutout", guest_cutout)):
        if val not in known:
            raise HTTPException(status_code=404, detail=f"{label} 不在本集 cutout 清單：{val}")

    ep_dir = _packaging_root() / episode_slug
    if book_cover:
        book_path = get_vault_path() / book_cover
        try:
            book_path.resolve().relative_to(ep_dir.resolve())
        except ValueError as exc:
            raise HTTPException(
                status_code=403, detail="book_cover 必須位於本集 episode 目錄"
            ) from exc
        if book_path.suffix.lower() != ".png" or not book_path.is_file():
            raise HTTPException(status_code=404, detail="本集 book_cover PNG 不存在")

    lines = [ln.strip() for ln in (big_text_1, big_text_2, big_text_3) if ln.strip()]
    if composition == "thumbnail_full" and not lines:
        raise HTTPException(status_code=400, detail="封面大字不可為空")
    if composition == "thumbnail_reaction" and lines:
        raise HTTPException(status_code=400, detail="N2 中央圖卡不使用封面大字")
    hl = highlight_text.strip()
    if hl and hl not in "".join(lines):
        raise HTTPException(
            status_code=400, detail=f"橘框詞「{hl}」不在大字裡，render 出來不會有框"
        )

    # geometry_mode=manual → 用他在預覽上拖出來的位置；auto → 交還給 solver
    # （auto 時保留上一份 geometry 當拖曳介面的起點，但不鎖住 render）
    geometry = None
    manual = geometry_mode == "manual"
    if manual:
        try:
            geometry = GeometryV1(
                host_height_pct=host_height_pct,
                host_x_pct=host_x_pct,
                host_y_pct=host_y_pct,
                guest_height_pct=guest_height_pct,
                guest_x_pct=guest_x_pct,
                guest_y_pct=guest_y_pct,
            )
        except ValidationError as exc:
            # 高度是 0＝前端根本沒送這個角色的欄位（Form 預設 0.0），不是他拖到超界。
            # 舊訊息一律報「位置/大小超出範圍」，把 client 沒填值誤導成使用者調錯，
            # 2026-09-04 修修存封面卡在這裡查很久：預覽用 STAGE_DEFAULT 畫得好好的，
            # 送出的卻是空字串。訊息要能分辨「沒送」跟「超界」。
            missing = [
                role
                for role, value in (("host", host_height_pct), ("guest", guest_height_pct))
                if value <= 0
            ]
            if missing:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"{'／'.join(missing)} 的位置尺寸沒有送出（高度 0）——"
                        "請在預覽上拖動或縮放該人物一次再存檔；"
                        "若這是重整後第一次編輯，重新整理頁面即可帶出預設值。"
                    ),
                ) from exc
            raise HTTPException(
                status_code=400, detail=f"位置/大小超出範圍：{str(exc)[:300]}"
            ) from exc

    existing = _load_approvals(ep_dir, pkg.episode)
    prev = next((a for a in existing.approvals if a.cut_id == cut_id), None)
    source_recipe = target_package.render_recipe or _legacy_reaction_recipe(
        ep_dir,
        episode=pkg.episode,
        cut_id=cut_id,
        package=target_package,
    )
    center_geometry = None
    center_provenance = None
    if composition == "thumbnail_reaction":
        expected_center = (
            source_recipe.center_visual_asset
            if source_recipe and source_recipe.composition == "thumbnail_reaction"
            else None
        )
        chosen_center = center_visual_asset.strip()
        # 合法值是「自己那一張」或「這支 cut 的候選池裡的一張」。放寬到候選池是
        # 為了讓修修能在 gate 上換圖（2026-08-29）；池子以外仍然一律拒絕，
        # 否則這個欄位就變成任意讀取 vault 的路徑輸入。
        pool = _center_candidates(ep_dir, cut_id)
        allowed = {row.preview_png for row in (pool.candidates if pool else [])}
        if expected_center:
            allowed.add(expected_center)
        if not chosen_center or chosen_center not in allowed:
            raise HTTPException(
                status_code=409,
                detail="center_visual_asset 必須是這個 package 自己的中央圖或候選池裡的一張",
            )
        center_provenance = _center_provenance_for(
            pool=pool,
            chosen_center=chosen_center,
            previous=source_recipe,
            search_request=prev.center_search_request if prev else None,
        )
        values = (center_width_pct, center_height_px, center_x_pct, center_y_pct)
        if any(value is None for value in values):
            center_geometry = source_recipe.center_geometry if source_recipe else None
        else:
            try:
                center_geometry = CenterGeometryV1(
                    width_pct=center_width_pct,
                    height_px=center_height_px,
                    x_pct=center_x_pct,
                    y_pct=center_y_pct,
                )
            except ValidationError as exc:
                raise HTTPException(
                    status_code=400, detail=f"中央圖卡位置/大小超出範圍：{str(exc)[:300]}"
                ) from exc
        if center_geometry is None:
            raise HTTPException(status_code=400, detail="中央圖卡缺少可還原的幾何資料")
    if geometry is None and source_recipe:
        geometry = source_recipe.geometry
    elif geometry is None and prev and prev.render_request:
        # Backward compatibility for pre-recipe approval files.  It is only an
        # initial seed; the board never presents it as another package's state.
        geometry = prev.render_request.geometry

    try:
        req = RenderRequestV1(
            composition=composition,
            title_rank=title_rank,
            host_cutout=host_cutout,
            guest_cutout=guest_cutout,
            big_text=lines,
            highlight_text=hl,
            title_max_width=title_max_width,
            title_font_px=title_font_px,
            title_font_weight=title_font_weight,
            guest_credit=guest_credit.strip(),
            book_cover=book_cover.strip() or None,
            book_cover_opacity=book_cover_opacity,
            book_cover_brightness=book_cover_brightness,
            book_cover_height_pct=book_cover_height_pct,
            book_cover_x_pct=book_cover_x_pct,
            book_cover_y_pct=book_cover_y_pct,
            center_visual_asset=center_visual_asset.strip() or None,
            center_provenance=center_provenance,
            center_geometry=center_geometry,
            requested_at=datetime.now(timezone.utc),
            geometry=geometry,
            geometry_manual=manual,
            text_center_pct=text_center_pct,
            text_top_pct=text_top_pct,
            text_position_manual=text_position_mode == "manual",
        )
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail=f"配方驗證失敗：{str(exc)[:300]}") from exc

    entry = ApprovalV1(
        cut_id=cut_id,
        approved=prev.approved if prev else False,
        primary_package=prev.primary_package if prev else 1,
        title_rank=prev.title_rank if prev else None,
        reject_note=prev.reject_note if prev else None,
        decided_at=datetime.now(timezone.utc),
        decision=prev.decision if prev else None,
        selected_variant=prev.selected_variant if prev else None,
        bigtext_request=prev.bigtext_request if prev else None,
        center_search_request=prev.center_search_request if prev else None,
        render_request=req,
        revision_job=prev.revision_job if prev else None,
    )
    others = [a for a in existing.approvals if a.cut_id != cut_id]
    updated = ApprovalFileV1(episode=pkg.episode, approvals=[*others, entry])
    (ep_dir / "approval.json").write_text(
        updated.model_dump_json(indent=2) + "\n", encoding="utf-8"
    )
    # Persist the recipe on the package it actually renders.  approval.render_request
    # remains a temporary dispatch envelope for old desktop watchers, not UI state.
    packages_path = ep_dir / "packages.json"
    packages_data = json.loads(packages_path.read_text(encoding="utf-8"))
    for raw_cut in packages_data["cuts"]:
        if raw_cut["cut_id"] != cut_id:
            continue
        for raw_package in raw_cut["packages"]:
            if raw_package["title_rank"] == target_rank:
                raw_package["render_recipe"] = req.model_dump(mode="json")
                break
        break
    PackagesFileV1.model_validate(packages_data)
    packages_path.write_text(
        json.dumps(packages_data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    logger.info(
        "packaging compose: %s/%s rank=%s host=%s guest=%s text=%s",
        episode_slug,
        cut_id,
        target_rank,
        Path(host_cutout).name,
        Path(guest_cutout).name,
        lines,
    )
    # `composed` 只負責把組封面區保持展開；決定顯示哪個 cut 的是 `cut`。少了它，
    # board 會退回第一個 tab（Full），修修存完配方只看到畫面跳掉、像是什麼都沒發生
    # ——2026-08-29 他換完中央圖按存配方時就是這樣（配方其實有寫進去）。
    return RedirectResponse(
        f"/bridge/packaging/{quote(episode_slug, safe='')}"
        f"?cut={quote(cut_id, safe='')}&composed={quote(cut_id, safe='')}"
        f"&package_rank={target_rank}#compose-{cut_id}",
        status_code=303,
    )


@page_router.post("/{episode_slug}/description")
def packaging_edit_description(
    episode_slug: str,
    cut_id: str = Form(..., max_length=_EP_SLUG_MAX),
    description: str = Form("", max_length=_DESCRIPTION_MAX + 500),
    nakama_auth: str | None = Cookie(None),
):
    """描述手改字：寫進 release target（同 /bridge/publish 那一欄），不碰 packages.json。"""
    if not check_auth(nakama_auth):
        return RedirectResponse("/login?next=/bridge/packaging", status_code=302)
    ctx = _board_context(episode_slug)
    if not any(view["cut"].cut_id == cut_id for view in ctx["cuts"]):
        raise HTTPException(status_code=404, detail=f"cut not found: {cut_id}")
    target = _release_youtube_target(ctx["pkg"].episode, cut_id)
    if target is None:
        raise HTTPException(status_code=409, detail="成品還沒匯出（publish_prep），沒有地方存描述")
    if target.get("status") in _DESCRIPTION_LOCKED_STATUSES:
        raise HTTPException(status_code=409, detail="已上傳／上傳中——描述鎖定")
    text = description.replace("\r\n", "\n").strip()
    if len(text) > _DESCRIPTION_MAX:
        raise HTTPException(status_code=422, detail=f"描述 ≤{_DESCRIPTION_MAX} 字")
    if "{{TODO_" in text:
        raise HTTPException(status_code=422, detail="描述還有 {{TODO_*}} 佔位符——先填掉")
    update_target(target["id"], description=text)
    logger.info("packaging description edit: %s/%s", episode_slug, cut_id)
    return RedirectResponse(
        f"/bridge/packaging/{quote(episode_slug, safe='')}?cut={quote(cut_id, safe='')}"
        f"#desc-edit-{quote(cut_id, safe='')}",
        status_code=303,
    )


@page_router.post("/{episode_slug}/title")
def packaging_edit_title(
    episode_slug: str,
    cut_id: str = Form(..., max_length=_EP_SLUG_MAX),
    title_text: str = Form(..., max_length=_TITLE_MAX),
    rank: int = Form(1, ge=1, le=5),
    nakama_auth: str | None = Cookie(None),
):
    """標題手改字 — **長短片皆可**（修修 2026-07-30 裁決）。整檔重驗後才落盤。

    ADR-054 D11 的「UI 零 LLM」硬約束原文是「VPS FastAPI 呼叫不到桌機 Cowork」，
    禁的是 LLM **生成**（所以沒有重抽按鈕），不禁人工編輯。舊版把長片擋掉是實作
    時自己加的限制，ADR 無此決定；修修是品味的最終裁決者
    （feedback_hitl_gate_serves_subjective_taste），為一個用字繞回 Cowork 是純
    摩擦（feedback_minimize_manual_friction）。

    首次改字把原文存進 `original_text` 並蓋 `edited_at`——archetype_id /
    angle_combo / cite / payoff 描述的是**原句**，沒有這欄推導鏈就會謊稱手改後
    的文字是 panel 跑出來的。重複改字保留最初的 original_text。
    """
    if not check_auth(nakama_auth):
        return RedirectResponse("/login?next=/bridge/packaging", status_code=302)
    text = title_text.strip()
    if not text:
        raise HTTPException(status_code=400, detail="標題不可為空")

    ctx = _board_context(episode_slug)
    pkg: PackagesFileV1 = ctx["pkg"]
    cut = next((c for c in pkg.cuts if c.cut_id == cut_id), None)
    if cut is None:
        raise HTTPException(status_code=404, detail=f"cut not found: {cut_id}")
    if cut.format == "short":
        rank = 1  # 短片只有一條標題，忽略傳入的 rank

    _save_title_text(episode_slug, cut_id, rank, text)
    # 帶回 `?edited=<cut_id>`：改完一條後 <details> 會因為重載而收起，要再點一次
    # 才能改下一條（2026-07-30 browser UAT 抓到）。template 靠這個把該支的改字區
    # 保持展開並 scroll 回來。
    return RedirectResponse(
        f"/bridge/packaging/{episode_slug}?edited={cut_id}#title-edit-{cut_id}",
        status_code=303,
    )
