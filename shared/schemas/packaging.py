"""Packaging pipeline schema — packages.json + approval.json (ADR-054 §附錄C/D15).

Two JSON files form the contract between skill (writer) and Bridge/publish layer (reader):
- packages.json  — title candidates + thumbnail packages per cut  → PackagesFileV1
- approval.json  — gate decisions, one per cut                    → ApprovalFileV1

附錄 C 草案的 approval.json 是單 cut 物件（ApprovalV1）；一集有多支長片要各自
approve，S7 落地時升級為 ApprovalFileV1 容器（approvals list，cut_id 唯一）。
ApprovalV1 保留為單筆 entry 模型。
"""

from __future__ import annotations

import json
import re
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_serializer, model_validator

_PNG_SLUG_RE = re.compile(r"^[A-Za-z0-9._-]+\.png$")
_WIN_ABS_RE = re.compile(r"^[A-Za-z]:[/\\]")
_VARIANT_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def _is_abs_path(s: str) -> bool:
    return bool(_WIN_ABS_RE.match(s)) or s.startswith("/")


def _png_basename(vault_relative_path: str) -> str:
    return PurePosixPath(vault_relative_path).name


class TitleV1(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    text: str
    archetype_id: str
    angle_combo: list[str]
    payoff: str
    cite: str
    rank: int = Field(ge=1, le=5)
    panel_note: str | None = None
    # 修修在 gate 手改字後填這兩欄。ADR-054 D11 的「UI 零 LLM」硬約束只是
    # 「VPS FastAPI 呼叫不到桌機 Cowork」——禁的是 LLM **生成**，不禁人工編輯；
    # 品味的最終裁決權永遠在他身上（feedback_hitl_gate_serves_subjective_taste）。
    # 留 original_text 是為了讓 archetype_id / angle_combo / cite / payoff 仍能
    # 溯源到它們實際描述的那句話——否則推導鏈會謊稱手改後的文字是 panel 跑出來的。
    original_text: str | None = None
    edited_at: AwareDatetime | None = None

    @model_validator(mode="after")
    def _rank_gate_needs_panel_note(self) -> "TitleV1":
        if self.rank >= 4 and not self.panel_note:
            raise ValueError(
                f"rank {self.rank} title requires panel_note "
                "(gate display for rejected titles; VPS cannot read G: title_trace)"
            )
        return self


class VariantV1(BaseModel):
    """同一條標題的一個封面變體 — 差在臉（cutout 表情）與封面大字。

    修修 2026-08-14 裁決：gate 上要能勾臉、能改封面大字。render 只能在桌機跑
    （Chrome/hyperframes/字型都在那），VPS 的 Bridge 叫不到，所以走「桌機先把
    變體 render 完 → gate 純勾選」的變體板路線（v2.5「感知量收斂 = 變體板」的
    延伸）。gate 端零 render、零 LLM，不違反 ADR-054 D11。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    variant_id: str
    thumbnail_png: str
    host_cutout: str
    guest_cutout: str
    big_text: list[str] = Field(min_length=1, max_length=3)
    highlight_text: str = ""

    @model_validator(mode="after")
    def _validate(self) -> "VariantV1":
        if not _VARIANT_ID_RE.match(self.variant_id):
            raise ValueError(
                f"variant_id must match [A-Za-z0-9._-]+, got {self.variant_id!r} "
                "(進檔名與 form value，CJK/空白會壞掉)"
            )
        for name in ("thumbnail_png", "host_cutout", "guest_cutout"):
            val: str = getattr(self, name)
            if _is_abs_path(val):
                raise ValueError(f"{name} must be vault-relative path, got absolute: {val!r}")
            if val.lower().endswith(".png") and not _PNG_SLUG_RE.match(_png_basename(val)):
                raise ValueError(f"PNG filename must match [A-Za-z0-9._-]+\\.png, got {val!r}")
        if self.highlight_text and self.highlight_text not in "".join(self.big_text):
            raise ValueError(
                f"highlight_text {self.highlight_text!r} 不在 big_text 內 "
                "（橘框詞必須是大字的子字串，否則 render 出來不會有框）"
            )
        return self


class PackageV1(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    title_rank: int = Field(ge=1, le=5)
    thumbnail_png: str
    thumb_archetype_id: str
    joint_pairing_id: str
    host_cutout: str
    guest_cutout: str
    # The recipe belongs to the package it renders.  Older packages predate the
    # editor and remain readable with an explicit None (the UI must show that
    # absence instead of borrowing another package/cut-level request).
    render_recipe: "RenderRequestV1 | None" = None
    # 空 list = 這支還沒產變體（舊集數／短片）；gate 就退化成單張顯示。
    variants: list[VariantV1] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_variant_ids(self) -> "PackageV1":
        ids = [v.variant_id for v in self.variants]
        if len(ids) != len(set(ids)):
            raise ValueError(f"duplicate variant_id in package rank {self.title_rank}: {ids}")
        return self

    @model_validator(mode="after")
    def _validate_path_fields(self) -> "PackageV1":
        for name in ("thumbnail_png", "host_cutout", "guest_cutout"):
            val: str = getattr(self, name)
            if _is_abs_path(val):
                raise ValueError(
                    f"{name} must be vault-relative path, got absolute: {val!r} "
                    "(set VAULT_PATH env; paths like E:\\ or /home break cross-machine reads)"
                )
            if val.lower().endswith(".png"):
                basename = _png_basename(val)
                if not _PNG_SLUG_RE.match(basename):
                    raise ValueError(
                        f"PNG filename must match [A-Za-z0-9._-]+\\.png, "
                        f"got {basename!r} in {name}={val!r} (CJK/spaces break Syncthing + S3)"
                    )
        return self


class BrainstormTitleV1(BaseModel):
    """gate 候選池裡的一條標題（display-only，不佔 packages 的 5 條 rank）。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    text: str
    angle: str = ""
    note: str = ""


class BrainstormBigTextV1(BaseModel):
    """gate 候選池裡的一組封面大字。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    lines: list[str] = Field(min_length=1, max_length=3)
    highlight: str = ""
    angle: str = ""

    @model_validator(mode="after")
    def _highlight_in_lines(self) -> "BrainstormBigTextV1":
        if self.highlight and self.highlight not in "".join(self.lines):
            raise ValueError(f"highlight {self.highlight!r} 不在 lines 內")
        return self


class BrainstormV1(BaseModel):
    """標題／大字候選池 — 修修 2026-08-14：「把好幾個方向都列出來讓我挑，挑完填到格子裡」。

    這是 **display-only** 的池子：不動 `titles`（長片固定 5 條、帶推導鏈）也不動
    packages。gate 上每條旁邊一個「填入」把文字塞進〈組封面〉的格子，全部在瀏覽器
    端做，沒有 LLM 呼叫（D11 不變）。內容由桌機端 brainstorm 後寫入。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    titles: list[BrainstormTitleV1] = Field(default_factory=list)
    bigtexts: list[BrainstormBigTextV1] = Field(default_factory=list)


class CutV1(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    cut_id: str
    format: Literal["long", "short"]
    information_origin: Literal["full_text", "one_liner"]
    # youtube_book／youtube_explanation：主頻道書籍介紹／主題介紹影片，封面走
    # `/bridge/youtube-packaging`（shared/schemas/youtube_packaging.py），不走 podcast 的 packages
    visual_recipe: Literal["podcast", "youtube_host", "youtube_book", "youtube_explanation"]
    aspect: Literal["16:9"]
    titles: list[TitleV1]
    packages: list[PackageV1]
    citations: list[str] = Field(default_factory=list)
    brand_flags: list[str] = Field(default_factory=list)
    # Only field exempt from absolute-path rejection (D10 硬規則①): working-set relative,桌機 only.
    title_trace_ref: str | None = None
    # 標題／大字候選池（display-only；gate 上「填入」用）
    brainstorm: BrainstormV1 | None = None
    # Long cuts must NOT set this; short cuts MUST explicitly set null.
    # model_fields_set tells apart "explicitly null" from "omitted/defaulted".
    thumbnail: None = None

    @model_validator(mode="after")
    def _thumbnail_asymmetry(self) -> "CutV1":
        has_thumbnail = "thumbnail" in self.model_fields_set
        if self.format == "long" and has_thumbnail:
            raise ValueError(
                "long format cut must NOT include thumbnail field "
                "(thumbnail resolved via packages[approval.primary_package].thumbnail_png)"
            )
        if self.format == "short" and not has_thumbnail:
            raise ValueError(
                "short format cut must explicitly set thumbnail: null "
                "(omitting is ambiguous — cannot distinguish 'not needed' from 'not yet done')"
            )
        return self

    @model_serializer(mode="wrap")
    def _serialize(self, handler: Any) -> dict:
        d = handler(self)
        # Omit thumbnail from serialized output for long cuts — the field is only meaningful
        # as an explicit null on short cuts; including it as null on long cuts breaks round-trip
        # because deserialization would see it as explicitly set and trigger the validator.
        if self.format == "long" and "thumbnail" not in self.model_fields_set:
            d.pop("thumbnail", None)
        return d

    @model_validator(mode="after")
    def _count_constraints(self) -> "CutV1":
        if self.format == "long":
            if len(self.titles) != 5:
                raise ValueError(
                    f"long format cut requires exactly 5 titles, got {len(self.titles)}"
                )
            # 「剛好 3 個」是**完工**的樣子，不是這個檔每一刻都要成立的樣子。
            # 標題階段（`emit_packages`）先寫 titles-only 草稿，封面由
            # thumbnail-brainstorm 一個一個補上——中間必然經過 0/1/2 個。舊規則讓
            # 那段中間態把**整個 packaging 頁** 422 掉（連同已經配好的別支）。
            # 「approve 之前要湊滿」由 gate 守（`packaging_approve` 擋沒有 package
            # 的長片，也擋選一個不存在的 rank），那才是該擋的地方。
            if len(self.packages) > 3:
                raise ValueError(
                    f"long format cut allows at most 3 packages, got {len(self.packages)}"
                )
        else:
            if len(self.titles) != 1:
                raise ValueError(
                    "short format cut requires exactly 1 title "
                    f"(LLM direct output), got {len(self.titles)}"
                )
            if self.packages:
                raise ValueError(
                    f"short format cut must have empty packages [], got {len(self.packages)}"
                )
        return self


class PackagesFileV1(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    episode: str
    generated_at: str
    cuts: list[CutV1]


class GeometryV1(BaseModel):
    """兩張臉的位置與大小（%，直接對應 composition 的 CSS 變數）。

    修修 2026-08-15：「cutout 的位置跟大小都沒有很確定……有辦法讓我直接在 web UI
    去做調整嗎？」——solver 只保證參數自洽，看起來對不對是他的眼睛說了算。
    這六個數字由 gate 的拖曳/縮放介面寫進來；`None`（整個 geometry 不存在）＝
    照舊跑 solver。桌機端 render 完會把實際用的值寫回來當下次的起點。

    座標系跟 composition 一致：x 是離該側邊界的 %（負值＝往畫布外推），
    y 是離底部的 %，height 是佔畫布高的 %。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    host_height_pct: float = Field(gt=0, le=400)
    host_x_pct: float = Field(ge=-200, le=200)
    host_y_pct: float = Field(ge=-200, le=200)
    guest_height_pct: float = Field(gt=0, le=400)
    guest_x_pct: float = Field(ge=-200, le=200)
    guest_y_pct: float = Field(ge=-200, le=200)


class CenterGeometryV1(BaseModel):
    """N2 中央實拍卡的位置與大小，直接對應 thumbnail_reaction。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    width_pct: float = Field(ge=50, le=100)
    height_px: float = Field(ge=120, le=720)
    x_pct: float = Field(ge=-50, le=150)
    y_pct: float = Field(ge=-50, le=150)

    @model_validator(mode="after")
    def _horizontal_card(self) -> "CenterGeometryV1":
        if self.width_pct / 100 * 1280 <= self.height_px:
            raise ValueError("N2 center card 必須是橫向長方形")
        half_w = self.width_pct / 2
        half_h = self.height_px / 720 * 50
        if not (half_w <= self.x_pct <= 100 - half_w):
            raise ValueError("N2 center card 左右不可超出畫布")
        if not (half_h <= self.y_pct <= 100 - half_h):
            raise ValueError("N2 center card 上下不可超出畫布")
        return self


class CenterProvenanceV1(BaseModel):
    """中央卡的來歷——這張圖哪來的、為什麼是它。

    2026-08-29：修修問「這封面中間的圖是怎麼挑的？」，整條線翻完只查得到幾何與
    SHA-256，配對理由沒有任何地方記過。推得回去不等於交代過，所以變成必填。

    它必須跟著**配方**走，不能只留在候選池裡：gate 挑的是浮水印預覽，桌機端會把
    它換成正式授權檔，一換檔名，回溯那筆候選的線索就斷了。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    supply: Literal["envato", "public_domain", "redrawn"]
    source: str = Field(min_length=1)
    query: str = Field(min_length=1)
    why: str = Field(min_length=12)


CENTER_CANDIDATES_SCHEMA = "nakama.center_card_candidates.v1"


class CenterCandidateV1(BaseModel):
    """一張可以拿來當中央卡的候選圖，連同它的來歷。

    `preview_png` 是圖庫的**浮水印預覽**——gate 上只是拿來挑，正式授權檔要等
    修修選定後才由桌機端下載。挑十張下十張的授權檔，九張是白下的。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    candidate_id: str = Field(min_length=1, max_length=64)
    preview_png: str = Field(min_length=1)
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    title: str = Field(min_length=1, max_length=200)
    author: str = Field(default="", max_length=120)
    supply: Literal["envato", "public_domain", "redrawn"] = "envato"
    source: str = Field(min_length=1)
    query: str = Field(min_length=1, max_length=200)

    @model_validator(mode="after")
    def _landscape_only(self) -> "CenterCandidateV1":
        # 中央卡是橫的（見 CenterGeometryV1._horizontal_card）。直式素材進 gate
        # 只會浪費修修的一次點擊——它在 attach 那一關本來就會被擋下來。
        if self.width <= self.height:
            raise ValueError(
                f"中央卡候選必須是橫式：{self.candidate_id} 是 {self.width}×{self.height}"
            )
        return self


class CenterCandidatesFileV1(BaseModel):
    """一支 cut 的中央卡候選池——gate 的圖庫就是這一份。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_: Literal["nakama.center_card_candidates.v1"] = Field(alias="schema")
    episode: str = Field(min_length=1)
    cut_id: str = Field(min_length=1)
    generated_at: AwareDatetime
    candidates: list[CenterCandidateV1] = Field(default_factory=list, max_length=120)

    @model_validator(mode="after")
    def _ids_are_unique(self) -> "CenterCandidatesFileV1":
        seen = [row.candidate_id for row in self.candidates]
        if len(set(seen)) != len(seen):
            raise ValueError("候選 id 重複")
        return self


class RenderRequestV1(BaseModel):
    """修修在 gate 上組好的封面配方 — 桌機端據此 **render 一次**（2026-08-14 裁決）。

    他原話：「比較好的方式是，先把標題、大字跟 cutout 選定之後，你再去做 render，
    這樣 render 一次就好了。」預先窮舉變體會爆炸（cutout 對 × 大字 = N×M 張），
    而且他要的組合往往不在裡面。gate 端只寫「配方」，不 render（D11 不變）。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    composition: Literal["thumbnail_full", "thumbnail_reaction"] = "thumbnail_full"
    title_rank: int = Field(ge=1, le=5)
    host_cutout: str
    guest_cutout: str
    big_text: list[str] = Field(default_factory=list, max_length=3)
    highlight_text: str = ""
    # 大字的寬度預算（px @1280 畫布）。composition 是「整塊縮字不換行」：
    # 行寬超出就 fontSize = title_font_px * title_max_width / 實際行寬。
    title_max_width: int = Field(default=580, ge=300, le=1000)
    # 大字字級（px @1280 畫布），只縮不放的那個上限。以前寫死 100px，寬度是唯一
    # 旋鈕：短大字本來就放得下，撐寬框字也不會變大（修修 2026-10-27：「我想要像
    # Cutout 一樣，可以用上下滾動來調大小」）。預設 100 ＝舊規則，舊配方出圖不變。
    title_font_px: int = Field(default=100, ge=60, le=200)
    # 大字字重。設計系統只有一個字族 LINE Seed TW、四個 cut（Th／Rg／Bd／Eb，見
    # docs/design-system.md），所以「字型可以改」（修修 2026-11-06）＝在這四個裡挑。
    # 預設 bold：2026-07-29 修修嫌 ExtraBold 太粗，封面定在 Bold。
    title_font_weight: Literal["thin", "regular", "bold", "extrabold"] = "bold"
    # 來賓抬頭（「泛科學知識長 鄭國威」）。以前只活在桌機端的 spec 檔裡，靠 glob
    # 上一份 spec 撈——2026-08-15 把中間產物搬進 _work/ 就撈不到，整行從封面消失。
    # 收進配方後 gate 看得到也改得動，不再靠檔案系統的巧合。
    guest_credit: str = Field(default="", max_length=40)
    # 字塊位置。水平本來就是 composition 變數，只是由 render 端的遮蔽平衡自動收斂，
    # gate 上碰不到；垂直在 composition 裡根本寫死成 top: 44%。2026-09-14 修修要
    # 自己挪：「我希望也能調整這一整個中間的文字區塊的位置以及大小」（大小早就有
    # title_max_width，位置沒有）。
    #
    # text_position_manual 的用意跟 geometry_manual 完全一樣：沒拖過就維持今天的
    # 自動平衡（換臉後重解才有意義），拖過就照抄他的值、不再自動收斂。少了這個
    # 旗標，收斂迴圈第一次寫回值就等於把自己鎖死。
    text_center_pct: float = Field(default=50.0, ge=0, le=100)
    text_top_pct: float = Field(default=44.0, ge=0, le=100)
    text_position_manual: bool = False
    # N1 author interviews use the book as a dark, full-height background.
    # Keeping these values in the package recipe makes a Web rerender lossless;
    # previously render_request.py silently fell back to a plain background.
    book_cover: str | None = None
    book_cover_opacity: float = Field(default=0.42, ge=0, le=1)
    book_cover_brightness: float = Field(default=0.38, ge=0, le=1)
    book_cover_height_pct: float = Field(default=100, ge=20, le=150)
    # 書封中心點（% of 畫布）。以前書封只能置中，大小也只有桌機端改得到；
    # 2026-10-11 修修要跟來賓、大字一樣在 gate 上拖、滾輪縮放。書封沒有 solver
    # 會動它，所以不需要 manual 旗標——存什麼就出什麼。
    book_cover_x_pct: float = Field(default=50.0, ge=0, le=100)
    book_cover_y_pct: float = Field(default=50.0, ge=0, le=100)
    # N2 only: the image and orange frame are one editable layer behind both people.
    # The path stays vault-relative so the desktop renderer can reproduce the exact package.
    center_visual_asset: str | None = None
    # 中央圖的來歷。跟著配方走，才能在浮水印預覽被換成正式授權檔之後仍然追得回
    # 是哪一筆候選、依據什麼搜出來的、為什麼選它。
    center_provenance: CenterProvenanceV1 | None = None
    center_geometry: CenterGeometryV1 | None = None
    requested_at: AwareDatetime
    # geometry 兩種來源，靠 geometry_manual 分辨：
    #   False（預設）— solver 解完寫回來的，只當 gate 拖曳介面的起點，下次照樣重解
    #   True          — 修修自己拖的，render 端照抄不解算
    # 沒有這個旗標的話，solver 第一次寫回值就等於把自己鎖死（換臉也不會重解）。
    geometry: GeometryV1 | None = None
    geometry_manual: bool = False
    # 桌機端 render 完把成品 PNG 檔名寫回來，gate 才知道這份配方已經出圖。
    rendered_png: str | None = None

    @model_validator(mode="after")
    def _validate(self) -> "RenderRequestV1":
        for name in ("host_cutout", "guest_cutout"):
            val: str = getattr(self, name)
            if _is_abs_path(val):
                raise ValueError(f"{name} must be vault-relative path, got absolute: {val!r}")
            if not _PNG_SLUG_RE.match(_png_basename(val)):
                raise ValueError(f"cutout 檔名必須是 ASCII PNG，got {val!r}")
        if self.composition == "thumbnail_full" and not any(line.strip() for line in self.big_text):
            raise ValueError("big_text 不可全為空白——封面大字是 N1 卡型的主體")
        if self.composition == "thumbnail_reaction" and any(line.strip() for line in self.big_text):
            raise ValueError("thumbnail_reaction 是零文字 N2 卡型，big_text 必須為空")
        if self.highlight_text and self.highlight_text not in "".join(self.big_text):
            raise ValueError(
                f"highlight_text {self.highlight_text!r} 不在 big_text 內"
                "（橘框詞必須是大字的子字串，否則 render 出來不會有框）"
            )
        if self.book_cover is not None:
            if _is_abs_path(self.book_cover):
                raise ValueError("book_cover must be a vault-relative path")
            parts = PurePosixPath(self.book_cover).parts
            if "\\" in self.book_cover or ".." in parts:
                raise ValueError("book_cover must be a safe vault-relative path")
        if self.composition == "thumbnail_reaction":
            if not self.center_visual_asset or self.center_geometry is None:
                raise ValueError("thumbnail_reaction 必須帶 center_visual_asset 與 center_geometry")
        if self.center_visual_asset is not None:
            if _is_abs_path(self.center_visual_asset):
                raise ValueError("center_visual_asset must be a vault-relative path")
            parts = PurePosixPath(self.center_visual_asset).parts
            if "\\" in self.center_visual_asset or ".." in parts:
                raise ValueError("center_visual_asset must be a safe vault-relative path")
        return self


# PackageV1 is declared before RenderRequestV1 because it is the long-standing
# public schema order.  Resolve the single forward reference after the recipe
# contract exists instead of duplicating its fields in another model.
PackageV1.model_rebuild()


class PackagingRevisionJobV1(BaseModel):
    """A human rejection queued for a desktop packaging revision agent.

    Retired 2026-09-15 along with the Reject button; nothing creates these any more.
    The model stays so existing approval.json files still validate — see ApprovalV1.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    contract: Literal["packaging-revision-job-v1"] = "packaging-revision-job-v1"
    request_id: str = Field(pattern=r"^revision-[a-f0-9]{16}$")
    feedback: str = Field(min_length=1, max_length=2000)
    requested_at: AwareDatetime
    source_packages_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    source_assets: dict[str, str]
    status: Literal["queued", "running", "ready_for_review", "failed"] = "queued"
    attempt: int = Field(default=0, ge=0)
    started_at: AwareDatetime | None = None
    finished_at: AwareDatetime | None = None
    result_receipt: str | None = None
    error: str | None = None

    @model_validator(mode="after")
    def _validate_paths_and_hashes(self) -> "PackagingRevisionJobV1":
        for path, digest in self.source_assets.items():
            parts = PurePosixPath(path).parts
            if (
                _is_abs_path(path)
                or "\\" in path
                or ".." in parts
                or not path.startswith("Attachments/packaging/")
                or not re.fullmatch(r"[a-f0-9]{64}", digest)
            ):
                raise ValueError(f"source_assets contains unsafe path/hash: {path!r}")
        if self.result_receipt is not None:
            parts = PurePosixPath(self.result_receipt).parts
            if (
                _is_abs_path(self.result_receipt)
                or "\\" in self.result_receipt
                or ".." in parts
                or not self.result_receipt.startswith(f"revisions/{self.request_id}/")
            ):
                raise ValueError("result_receipt must stay inside this revision directory")
        return self


class ApprovalV1(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    cut_id: str
    approved: bool
    primary_package: int = Field(ge=1, le=3)
    # 上架標題用第幾條（2026-12-21 新版標題封面頁：標題與封面分開挑）。None = 舊檔／
    # 沒挑過，照舊由封面那組的配方決定（`_package_title_rank`）。
    title_rank: int | None = Field(default=None, ge=1, le=5)
    # 同 revision_job：Reject 拿掉之後只讀不寫，既有值原樣保留不覆寫。
    reject_note: str | None = None
    decided_at: AwareDatetime
    # 真的按了 Approve／Reject 才有值；None = 只是挑了變體或打了大字，還沒裁決。
    # 舊檔沒這欄 → None，template 以 approved 回退判讀（見 packaging_board.html）。
    decision: Literal["approve", "reject"] | None = None
    # 修修在 gate 勾的封面變體（`VariantV1.variant_id`）。None = 還沒挑／該支沒變體。
    selected_variant: str | None = None
    # 變體都不滿意時打的字：`第一行／第二[橘框詞]` — VPS 不能 render，桌機端
    # thumbnail-brainstorm 讀到後重出一張新變體，不是即時生效。
    bigtext_request: str | None = None
    # 候選池裡的圖都不滿意時打的字（例如「我要拉布拉多，不要鸚鵡」）。同 bigtext
    # 的道理：Bridge 叫不到圖庫（沒有 Elements API client，搜尋在 agent 那一端），
    # 所以這裡只是**請求**——桌機端 thumbnail-brainstorm 讀到後重搜一批候選回填。
    center_search_request: str | None = None
    # 「先選好、再 render 一次」的配方（每支最多一份；要換就覆蓋）。
    render_request: RenderRequestV1 | None = None
    # 2026-09-15 起不再寫入：Reject 整條拿掉（修修裁決——他實際的工作方式是自己改
    # 標題、自己組封面，不是打回去叫機器重做）。欄位留著純粹是為了讀得動舊檔：
    # extra="forbid" 之下，拔掉欄位會讓帶著它的既有 approval.json 直接驗證失敗，
    # 整個 board 422（20260805 林之晨 full 就有一筆 ready_for_review 的舊紀錄）。
    revision_job: PackagingRevisionJobV1 | None = None


def parse_packages(path: "Path | str") -> PackagesFileV1:
    """Load and validate packages.json. Raises pydantic.ValidationError on bad shape."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return PackagesFileV1.model_validate(data)


class ApprovalFileV1(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    episode: str
    approvals: list[ApprovalV1]

    @model_validator(mode="after")
    def _unique_cut_ids(self) -> "ApprovalFileV1":
        ids = [a.cut_id for a in self.approvals]
        if len(ids) != len(set(ids)):
            raise ValueError(f"duplicate cut_id in approvals: {ids}")
        return self


def parse_approval(path: "Path | str") -> ApprovalV1:
    """Load and validate a single-cut approval object. Raises pydantic.ValidationError."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return ApprovalV1.model_validate(data)


def parse_approval_file(path: "Path | str") -> ApprovalFileV1:
    """Load and validate approval.json (multi-cut container). Raises pydantic.ValidationError."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return ApprovalFileV1.model_validate(data)
