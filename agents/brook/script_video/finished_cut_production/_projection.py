"""視覺詞彙的**唯一**宣告（ADR-069 階段 1）。

## 為什麼是一份

同一套詞彙本來在 9 個地方各自宣告一次：這裡、`_release.allowed_projection`、
`_resolve_fusion._LANE_TRACKS`、`_derived_assets` 的 generated／passthrough 兩個
frozenset、`_visual_assets` 的兩張 `expected_kind` 對照、`_worker_packet`、`_policy`、
`_long_visual_renderer._RECIPES` 的 key、`_persistence._component_from_payload` 的
lane 集合。任何一份漏改就是一批測試紅，而且錯誤訊息指向的是「渲染器對不上版位」
這種離根因很遠的地方。

2026-09-09 版位版本就是這樣裂成兩個真相來源，害 27 個測試一起紅（6d464d19 把
`LAYOUT_VERSIONS` 收進來，是這條路的第一步）。2026-09-12 一個三行規則能講清楚的
brand badge 撞上四道各自封閉的契約，兩個回合、零行可用程式碼——那四道門並不是
四個不同的檢查，是同一張表的四份副本。

所以：**`VOCABULARY` 是唯一宣告，其餘全部從它推導。** 新增一種視覺元素只改這個檔。

## 退役詞彙

`retired=True` 的條目**不可被 worker 提案、不進現役投影集合**，只為了讓既有的
Release receipt 與已完結的 run JSON 讀得回來。ADR-069 階段 2 會在歸檔那些 run
之後把它們整批刪掉。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, get_args

from ._assets import AssetKind
from ._brand_badge import BRAND_BADGE_TRACK_INDEX

#: 型別層的 lane 白名單。**這是型別不是資料**，所以無法從 `VOCABULARY` 推導；
#: `test_finished_cut_layout_versions.py` 鎖住它與 `VOCABULARY` 一致。
ComponentLane = Literal[
    "b_roll",
    "identity_card",
    "hero_title",
    "fullscreen_transition",
    "quote_card",
    "concept_title",
    # core-only 的結構性覆蓋層：不是 component，但要有 lane 才查得到 track。
    "brand_badge",
    # 已退役，僅為既有 receipt／run 保留（見模組 docstring）。
    "visual_effect",
]


@dataclass(frozen=True, slots=True)
class ImplementationSpec:
    """一種視覺實作的全部屬性。每個欄位都是某個下游本來自己宣告一份的東西。"""

    #: Director 提案時用的語意類別。
    semantic_kind: str
    #: 投影到哪一條 lane（`_records.ProjectedComponent.lane`）。
    lane: str
    #: Resolve 上的 video track。V1 是 owner 的剪輯，機器只用 2–7。
    track_index: int
    #: True = 由 core 依配方算出來的（字卡、轉場卡）；False = 直接用取得的素材。
    generated: bool
    #: 成品資產發佈進 Active Store 時的類別；`camera_correction` 不產資產所以是 None。
    asset_kind: AssetKind | None
    #: 版位版本。只有 `generated` 的才有；renderer 與指令兩邊都讀這一份。
    layout_version: str | None
    #: 產出的檔案後綴。字卡都要 alpha，所以是 mov（滿版轉場卡的結尾也是透明的）。
    media_suffix: str | None
    #: worker（Director／DP）可以提案嗎？`camera_correction` 只有 core 能鑄。
    worker_selectable: bool
    #: 已退役：不進現役集合，只為讀得回既有 receipt。
    retired: bool = False

    @property
    def projection(self) -> tuple[str, str, str]:
        """`(semantic_kind, implementation_kind, lane)` 三元組裡的頭尾。"""
        return (self.semantic_kind, "", self.lane)


VOCABULARY: dict[str, ImplementationSpec] = {
    # fullscreen_transition v5：2026-12-29 起直接用 YouTube 照稿影片的章節卡元件
    #   （`video/compositions/chapter_card`）；蓋在畫面上 2 秒，不插入時間。
    "fullscreen_transition": ImplementationSpec(
        semantic_kind="chapter",
        lane="fullscreen_transition",
        track_index=6,
        generated=True,
        asset_kind=AssetKind.CHAPTER_RENDER,
        layout_version="v5",
        media_suffix=".mov",
        worker_selectable=True,
    ),
    # hero_title v2：2026-09-08 從 44px 無底字卡改回定版 punch_card_wide tier1
    #   ＋ paper 配方（紙卡、96px、只在標點斷行）。
    "hero_title": ImplementationSpec(
        semantic_kind="hero_title",
        lane="hero_title",
        track_index=3,
        generated=True,
        asset_kind=AssetKind.TITLE_RENDER,
        layout_version="v2",
        media_suffix=".mov",
        worker_selectable=True,
    ),
    # identity_card v3：2026-12-29 修修選定「白字牌加橘色頭銜條」
    #   （`video/compositions/name_card`），取代半透明紙卡＋手繪橘筆觸。
    "identity_card": ImplementationSpec(
        semantic_kind="identity_card",
        lane="identity_card",
        track_index=4,
        generated=True,
        asset_kind=AssetKind.CONCEPT_RENDER,
        layout_version="v3",
        media_suffix=".mov",
        worker_selectable=True,
    ),
    # quote_card v1：2026-12-30 直接用 YouTube 照稿影片的金句卡元件
    #   （`video/compositions/quote_dim`）：整個畫面壓暗、白字、橘色出處。放在最上面那一軌，
    #   才不會被 badge 或 B-roll 蓋住。
    "quote_card": ImplementationSpec(
        semantic_kind="quote_card",
        lane="quote_card",
        track_index=7,
        generated=True,
        asset_kind=AssetKind.CONCEPT_RENDER,
        layout_version="v1",
        media_suffix=".mov",
        worker_selectable=True,
    ),
    # concept_title v1：2026-12-30 直接用 YouTube 照稿影片的重點概念 title
    #   （`video/compositions/concept_title`）。
    "concept_title": ImplementationSpec(
        semantic_kind="concept_title",
        lane="concept_title",
        track_index=3,
        generated=True,
        asset_kind=AssetKind.CONCEPT_RENDER,
        layout_version="v1",
        media_suffix=".mov",
        worker_selectable=True,
    ),
    "stock_video": ImplementationSpec(
        semantic_kind="b_roll",
        lane="b_roll",
        track_index=2,
        generated=False,
        asset_kind=AssetKind.STOCK,
        layout_version=None,
        media_suffix=None,
        worker_selectable=True,
    ),
    "photo": ImplementationSpec(
        semantic_kind="b_roll",
        lane="b_roll",
        track_index=2,
        generated=False,
        asset_kind=AssetKind.PHOTO,
        layout_version=None,
        media_suffix=None,
        worker_selectable=True,
    ),
    "non_editorial_clip": ImplementationSpec(
        semantic_kind="b_roll",
        lane="b_roll",
        track_index=2,
        generated=False,
        asset_kind=AssetKind.NON_EDITORIAL_CLIP,
        layout_version=None,
        media_suffix=None,
        worker_selectable=True,
    ),
    # core-only：worker 提案不出來，由 core 鑄。
    "camera_correction": ImplementationSpec(
        semantic_kind="b_roll",
        lane="b_roll",
        track_index=2,
        generated=False,
        asset_kind=None,
        layout_version=None,
        media_suffix=None,
        worker_selectable=False,
    ),
    # core-only：品牌 badge。落點由 `_brand_badge.derive_brand_badge_overlays` 依規則
    # 推導（開場 ＋ 每張滿版轉場卡之後），worker 提案不出來——讓 Director／DP 去提案
    # 一個規則算得出來的東西，只會多一個它可以做錯的地方（`_brand_badge` 模組
    # docstring）。素材是每集 `assets/broll/<slug>.mov` 的品牌資產，不經 Active Store、
    # 不是 content-addressed，所以 `asset_kind=None`（比照 `camera_correction`）；
    # 也不由 core 渲染，所以 `generated=False`、沒有版位版本。後綴由
    # `_timeline_apply.BRAND_BADGE_MEDIA_SUFFIX` 管——`MEDIA_SUFFIX_BY_IMPLEMENTATION`
    # 的語意是「core 產出的檔案後綴」，badge 沒有產出物可言。
    "brand_badge": ImplementationSpec(
        semantic_kind="brand_badge",
        lane="brand_badge",
        # 「badge 在第幾軌」的唯一宣告在 `_brand_badge`——鑄 overlay 的那一支也讀它，
        # 這裡抄一份 5 就是第二個真相來源。
        track_index=BRAND_BADGE_TRACK_INDEX,
        generated=False,
        asset_kind=None,
        layout_version=None,
        media_suffix=None,
        worker_selectable=False,
    ),
    # ⛔ 2026-09-08 退役，比照 supporting_title。它是 ADR-066 第一個 commit
    # （2a5edf12）憑空造出來的第六個語意類別，用來頂替同日退役的 supporting_title。
    # 頻道的創意手冊列的長片視覺語彙裡沒有這一項，整個 `.claude/skills/` grep 不到
    # 一次。沒有設計就沒有規格：它在 `_PLACEMENT_DURATION_CEILINGS_SEC` 裡連條目都
    # 沒有，所以一張卡可以掛 9.77 秒，渲染成 44px 無底字卡看起來像跑掉的字幕。
    "visual_effect": ImplementationSpec(
        semantic_kind="visual_effect",
        lane="visual_effect",
        track_index=7,
        generated=True,
        asset_kind=AssetKind.CONCEPT_RENDER,
        layout_version="v1",
        media_suffix=".mov",
        worker_selectable=False,
        retired=True,
    ),
}

#: 只存在於既有 Release receipt 裡的投影三元組（沒有 lane track、不在 `VOCABULARY`）。
#: reader 要寬鬆、writer 要嚴格——這是刻意的不對稱。
RETIRED_RELEASE_PROJECTIONS: frozenset[tuple[str, str, str]] = frozenset(
    {("supporting_title", "supporting_title", "supporting_title")}
)

#: 不投影成 component 的語意類別（Director 刻意不配畫面）。
_INTENTIONAL_AROLL = "intentional_aroll"


def _spec_items(*, retired: bool | None = None) -> tuple[tuple[str, ImplementationSpec], ...]:
    return tuple(
        (kind, spec)
        for kind, spec in VOCABULARY.items()
        if retired is None or spec.retired is retired
    )


# --------------------------------------------------------------------------
# 以下全部從 VOCABULARY 推導。**不要在任何下游另外宣告一份。**
# --------------------------------------------------------------------------

#: worker（Director／DP）可以提案的投影三元組。
_WORKER_PROJECTION_COMBINATIONS: tuple[tuple[str, str, str], ...] = tuple(
    (spec.semantic_kind, kind, spec.lane)
    for kind, spec in _spec_items(retired=False)
    if spec.worker_selectable
)

#: 現役的全部投影三元組（worker 可提案的 ＋ core-only）。
_ACTIVE_PROJECTION_COMBINATIONS: frozenset[tuple[str, str, str]] = frozenset(
    (spec.semantic_kind, kind, spec.lane) for kind, spec in _spec_items(retired=False)
)

#: 鑄得出來的投影三元組（現役 ＋ `VOCABULARY` 裡的退役）。見 `_is_mintable_projection`。
_MINTABLE_PROJECTION_COMBINATIONS: frozenset[tuple[str, str, str]] = frozenset(
    (spec.semantic_kind, kind, spec.lane) for kind, spec in VOCABULARY.items()
)

#: Release reader 接受的投影三元組（現役 ＋ 退役，含只在 receipt 裡的）。
RELEASE_PROJECTIONS: frozenset[tuple[str, str, str]] = (
    frozenset((spec.semantic_kind, kind, spec.lane) for kind, spec in VOCABULARY.items())
    | RETIRED_RELEASE_PROJECTIONS
)

#: worker 提案端看得到的語意類別。core-only 的不在裡面——`camera_correction` 的
#: `b_roll` 本來就跟 `stock_video` 同名所以看不出差別，`brand_badge` 是第一個自己
#: 一種的：它進了這個 enum，worker 就可以提案一個規則已經算得出來的東西。
_ACTIVE_SEMANTIC_KINDS: frozenset[str] = frozenset(
    {spec.semantic_kind for _kind, spec in _spec_items(retired=False) if spec.worker_selectable}
    | {_INTENTIONAL_AROLL}
)

#: 順序取自 `ComponentLane` 的宣告順序，不是 `VOCABULARY` 的——它會被寫進 worker
#: 的 response schema enum（`_codex_semantic.py:789`），順序變了 schema bytes 就變了。
#: 同上，只收 worker 提得出來的 lane：`brand_badge` 是 core 鋪的覆蓋層，不是提案項。
_ACTIVE_LANES = frozenset(
    spec.lane for _kind, spec in _spec_items(retired=False) if spec.worker_selectable
)
_ACTIVE_COMPONENT_LANES: tuple[str, ...] = tuple(
    lane for lane in get_args(ComponentLane) if lane in _ACTIVE_LANES
)

#: 持久化 reader 接受的 lane（含退役——既有 run JSON 還帶著）。
PERSISTED_COMPONENT_LANES: frozenset[str] = frozenset(
    spec.lane for _kind, spec in VOCABULARY.items()
)

#: lane → Resolve video track。V1 是 owner 的剪輯，機器只寫 2–7。
LANE_TRACKS: dict[str, int] = {spec.lane: spec.track_index for _kind, spec in VOCABULARY.items()}

#: 由 core 依配方算出來的實作（字卡、轉場卡、person inset composite）。
GENERATED_IMPLEMENTATIONS: frozenset[str] = frozenset(
    kind for kind, spec in VOCABULARY.items() if spec.generated
)

#: 直接使用取得素材、不經渲染的實作。
NEUTRAL_PASSTHROUGH_IMPLEMENTATIONS: frozenset[str] = frozenset(
    kind for kind, spec in VOCABULARY.items() if not spec.generated and spec.asset_kind is not None
)

#: 實作 → Active Store 資產類別。`camera_correction` 不產資產，不在表裡。
ASSET_KIND_BY_IMPLEMENTATION: dict[str, AssetKind] = {
    kind: spec.asset_kind for kind, spec in VOCABULARY.items() if spec.asset_kind is not None
}

#: 實作 → worker 挑進來的**來源**素材類別。
#:
#: person_inset（挑一張 PHOTO、算出一支 COMPOSITE）在 ADR-069 階段 2 退役之後，
#: 「吃取得素材」與「不經渲染直接用」這兩個概念就重合了——現在來源類別就是成品
#: 類別，所以這張表是 passthrough 那幾種各自的 `asset_kind`，不需要獨立欄位。
#: 哪天又出現「吃素材但要再算一次」的實作，這裡就要分回兩個欄位。
SOURCE_ASSET_KIND_BY_IMPLEMENTATION: dict[str, AssetKind] = {
    kind: spec.asset_kind
    for kind, spec in VOCABULARY.items()
    if not spec.generated and spec.asset_kind is not None
}

#: 實作 → 產出檔案後綴（只有 generated 的才有）。
MEDIA_SUFFIX_BY_IMPLEMENTATION: dict[str, str] = {
    kind: spec.media_suffix
    for kind, spec in VOCABULARY.items()
    if spec.generated and spec.media_suffix is not None
}

#: 實作 → 瀏覽器渲染角色。渲染器的配方表與 identity 的文件雜湊都讀這一份。
#:
#: 原本只有 `_visual_assets._BROWSER_ROLES` 一份，`_long_visual_renderer` 要用就得
#: 自己再寫一份——今天修的兩個 bug（字級階梯、底線寬度）都是「一張卡兩份實作」，
#: 不再多造一個。
BROWSER_ROLE_BY_IMPLEMENTATION: dict[str, str] = {
    "fullscreen_transition": "chapter",
    "hero_title": "hero_title",
    "identity_card": "identity_card",
    "quote_card": "quote_card",
    "concept_title": "concept_title",
    "visual_effect": "visual_effect",
}

#: 每個渲染實作目前的版位版本。指令的 geometry 與渲染器接受的配方都讀這一份。
LAYOUT_VERSIONS: dict[str, str] = {
    kind: spec.layout_version
    for kind, spec in VOCABULARY.items()
    if spec.layout_version is not None
}


def layout_identity(implementation_kind: str) -> str:
    """回傳這個實作的 canonical layout identity（例如 `hero_title:v2`）。"""
    return f"{implementation_kind}:{LAYOUT_VERSIONS.get(implementation_kind, 'v1')}"


def _is_active_semantic_kind(value: str) -> bool:
    return value in _ACTIVE_SEMANTIC_KINDS


def _is_mintable_projection(
    semantic_kind: str,
    implementation_kind: str,
    lane: str,
) -> bool:
    """鑄得出來的投影——含退役，只要 `VOCABULARY` 還描述得出它怎麼上片。

    退役的意思是**不能被新提案選中**，不是「既有的不能再存在」。那道真正的鎖在
    worker 提案端（`_engine._ALLOWED_PROJECTION` 與丟給 worker 的 response schema
    enum，兩者都由 `_WORKER_PROJECTION_COMBINATIONS` 推導，退役的不在裡面）。

    鑄造端跟著 writer 端一起嚴格的代價：一支含退役卡的成品**整份不能修訂**——
    修訂會把整份 events 重鑄一次（`_engine._project_event_components`），於是那張
    沒有被動到的舊卡把整條路擋死。而系統其實做得到：`visual_effect` 在
    `VOCABULARY` 裡有 track、版位與 renderer recipe，原封不動再鋪一次完全正常。

    `RETIRED_RELEASE_PROJECTIONS`（只存在於既有收據裡的 `supporting_title`）**不在**
    這一組——它不在 `VOCABULARY`，沒有 lane track 也沒有 renderer，鑄出來會死在更
    下游。讀得回來（`_plan_record`）但鑄不出來，那個不對稱是對的。
    """

    return (semantic_kind, implementation_kind, lane) in _MINTABLE_PROJECTION_COMBINATIONS


def _event_has_mintable_projection(
    *,
    semantic_kind: str,
    implementation_kind: str,
    lane: str | None,
    intentional_aroll: bool,
) -> bool:
    """一個 event 的投影鑄不鑄得出來（含 `intentional_aroll`）。見 `_is_mintable_projection`。"""

    if intentional_aroll:
        return (
            semantic_kind == _INTENTIONAL_AROLL
            and implementation_kind == _INTENTIONAL_AROLL
            and lane is None
        )
    return lane is not None and _is_mintable_projection(semantic_kind, implementation_kind, lane)
