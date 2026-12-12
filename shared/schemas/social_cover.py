"""Podcast 集數的社群貼文封面（1080×1080）配方。

落點是集數資料夾，不是 vault——這張圖只在桌機產生、桌機使用：

- ``<episode>/social-cover/cover.v1.json`` — 配方（Bridge ``/bridge/social-cover/<集數>`` 存）
- ``<episode>/social-cover/cover.png``／``cover-320.png`` — 出圖
  （``scripts/render_social_cover.py``）

版型是修修 2026-12-06 選定的「斜對開＋塗鴉底」：左邊黑色斜塊放字，右邊研究所的灰色塗鴉花紋，
來賓去背壓在最上層。座標一律是 1080×1080 畫面上的 px；每個元素一組位置＋一個大小。
來賓去背只能是本集 ``packaging/cutouts/`` 裡的檔名（不含路徑）。

做法比照 YouTube 封面（``shared/schemas/youtube_packaging.py``）：配方是唯一真相，
Bridge 預覽與桌機出圖吃同一份 ``static/shosho/social-cover.{css,js}``。
"""

from __future__ import annotations

import re
from typing import Annotated, Literal

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field

CANVAS = 1080
COVER_DIR = "social-cover"
COVER_FILE = "cover.v1.json"
COVER_PNG = "cover.png"
COVER_SMALL_PNG = "cover-320.png"

_CUTOUT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}\.png$")


def _cutout_name(value: str) -> str:
    v = (value or "").strip()
    if v and not _CUTOUT.match(v):
        raise ValueError(f"去背檔只收本集 packaging/cutouts/ 裡的檔名：{value!r}")
    return v


CutoutName = Annotated[str, AfterValidator(_cutout_name)]
Coord = Annotated[float, Field(ge=-2000, le=3000)]
Line = Annotated[str, Field(max_length=40)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CoverPersonV1(_Strict):
    """來賓去背：左上角＋高（寬依圖片比例）。永遠在最上層。"""

    src: CutoutName = ""
    x: Coord = 214
    y: Coord = 170
    h: float = Field(910, gt=40, le=4000)
    flip: bool = False


class CoverTitleV1(_Strict):
    """標題：一行一個字串——斷行是編輯決定，不自動折。``hl`` 是要上橘色的那幾個字。"""

    x: Coord = 64
    y: Coord = 286
    size: float = Field(58, gt=8, le=300)
    lines: list[Line] = Field(default_factory=list, max_length=6)
    hl: str = Field("", max_length=40)


class CoverLabelV1(_Strict):
    """一塊單行標籤：EP 編號、來賓標。"""

    x: Coord
    y: Coord
    size: float = Field(gt=8, le=300)
    text: str = Field("", max_length=40)


class CoverTopicsV1(_Strict):
    x: Coord = 64
    y: Coord = 844
    size: float = Field(23, gt=8, le=120)
    items: list[Line] = Field(default_factory=list, max_length=5)


class CoverLogoV1(_Strict):
    """研究所標誌：左上角＋寬。"""

    x: Coord = 52
    y: Coord = 44
    w: float = Field(220, gt=20, le=1080)


class CoverSplitV1(_Strict):
    """黑色斜塊的右緣：在畫面最上緣與最下緣各落在哪個 x。"""

    top: float = Field(628, ge=0, le=CANVAS)
    bottom: float = Field(514, ge=0, le=CANVAS)


class SocialCoverRecipeV1(_Strict):
    person: CoverPersonV1 = CoverPersonV1()
    title: CoverTitleV1 = CoverTitleV1()
    guest: CoverLabelV1 = CoverLabelV1(x=64, y=634, size=30)
    ep: CoverLabelV1 = CoverLabelV1(x=798, y=56, size=72, text="EP__")
    topics: CoverTopicsV1 = CoverTopicsV1()
    logo: CoverLogoV1 = CoverLogoV1()
    split: CoverSplitV1 = CoverSplitV1()


class SocialCoverFileV1(_Strict):
    schema_: Literal["nakama.social_cover.v1"] = Field("nakama.social_cover.v1", alias="schema")
    episode: str
    recipe: SocialCoverRecipeV1
    requested_at: AwareDatetime | None = None  # Bridge 存配方時更新
    rendered_at: AwareDatetime | None = None  # 出圖成功時回填（記的是開始出圖的時間）
    render_error: str | None = None

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    def needs_render(self) -> bool:
        if self.requested_at is None:
            return False
        return self.rendered_at is None or self.rendered_at < self.requested_at
