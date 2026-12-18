"""買屋追蹤（修修 2026-12-03：明年或後年要買新家）。

條件讀 ``config/home-watch.yaml``：文山區（木柵一帶）、透天厝／別墅、3,000–5,000 萬，
要走路到得了捷運、靠近河濱；「敦南山林」社區一律列出。每天掃兩輪，有新物件或降價就
Slack DM 修修；Bridge ``/bridge/rental/home`` 是「租屋追蹤」頁的第二個分頁。

資料來源（2026-12-03 實際打開確認的，不是推測）：

- **591 售屋**：``bff-house.591.com.tw/v1/web/sale/list`` 回 JSON，不需登入；必帶
  ``type=2&category=1``（網站 JS 自己這樣帶），``shape`` 3＝透天厝、4＝別墅，每頁 30 筆、
  ``firstRow`` 翻頁。列表沒有座標 → 詳細頁的 JSON-LD ``geo`` 有，新物件補抓一次存起來。
  列表會夾「新建案」廣告（``is_newhouse``），丟掉。
- **信義房屋**：``/buy/list/<min>-<max>-price/townhouse-villa-type/Taipei-city/<zip>-zip/
  default-desc/<index|N>`` 是 Next.js SSR，``__NEXT_DATA__`` 的 ``buyReducer.list`` 直接
  有經緯度、建坪、地坪、屋齡、社區名；每頁 18 筆。

沒接的：永慶的篩選結果是瀏覽器端用加密 API 載入的（``/api/v2/list`` 回加密字串），
公開 HTML 裡沒有篩過的清單——不破解它，所以不追。樂屋網整站在 Cloudflare 機器人驗證後面。

距離都是直線距離：捷運站、景美溪／新店溪河道、河濱公園的座標在 ``config/home-geo.yaml``
（OpenStreetMap，``scripts/build_home_geo.py`` 產生）。

狀態存在 runtime data dir 下獨立的 ``home_watch.db``，跟租屋的 ``rental_watch.db`` 分開。
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
import time
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

import httpx
import yaml
from bs4 import BeautifulSoup

from agents.franky.jobs.rental_watch import (
    _591_SECTION_IDS,
    _SINYI_ZIPS,
    _UA,
    Http,
    _clean_photos,
    _lookup_codes,
    _ssl_context,
)
from shared.log import get_logger

logger = get_logger("nakama.franky.home_watch")

_ROOT = Path(__file__).resolve().parent.parent.parent.parent
DEFAULT_CONFIG_PATH = _ROOT / "config" / "home-watch.yaml"
DEFAULT_GEO_PATH = _ROOT / "config" / "home-geo.yaml"

SOURCE_LABELS = {
    "591": "591",
    "sinyi": "信義",
    "hbhousing": "住商",
    "housefun": "好房網",
    "cthouse": "中信",
    "etwarm": "東森",
}
SOURCE_FAILURE_ALERT_THRESHOLD = 2  # 一天兩輪 → 連續兩輪（一整天）抓不到才警告
MAX_ITEMS_PER_MESSAGE = 15

BRIDGE_URL = "https://nakama.shosho.tw/bridge/rental/home"

# 步行時間估算：直線距離 × 1.3（巷弄繞路）÷ 每分鐘 80 公尺。
_WALK_DETOUR = 1.3
_WALK_M_PER_MIN = 80


# ---------------------------------------------------------------------------
# 條件
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class WatchArea:
    """關注區域：中心點半徑內、或地址／標題含關鍵字的物件，跟關注社區一樣優先追蹤。"""

    name: str
    center: tuple[float, float]
    radius_m: int
    keywords: tuple[str, ...] = ()


@dataclass(frozen=True)
class HomeCriteria:
    districts: tuple[str, ...]
    shapes: tuple[str, ...]
    price_min: int  # 萬
    price_max: int
    watch_communities: tuple[str, ...]
    watch_price_max: int
    watch_areas: tuple[WatchArea, ...]
    mrt_walk_m: int
    river_near_m: int
    focus_stations: tuple[str, ...]
    config_hash: str

    @property
    def fetch_price_max(self) -> int:
        """抓資料時的價格上限：有關注社區／區域就抓到 watch_price_max，回來再篩。"""
        has_watch = self.watch_communities or self.watch_areas
        return max(self.price_max, self.watch_price_max if has_watch else 0)


def load_criteria(path: Path = DEFAULT_CONFIG_PATH) -> HomeCriteria:
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    price = raw.get("price") or {}
    crit = HomeCriteria(
        districts=tuple(raw.get("districts") or ["文山區"]),
        shapes=tuple(raw.get("shapes") or ["透天厝", "別墅"]),
        price_min=int(price.get("min", 0)),
        price_max=int(price.get("max", 999999)),
        watch_communities=tuple(raw.get("watch_communities") or ()),
        watch_price_max=int(raw.get("watch_price_max") or price.get("max", 999999)),
        watch_areas=tuple(
            WatchArea(
                name=str(a["name"]),
                center=(float(a["center"][0]), float(a["center"][1])),
                radius_m=int(a.get("radius_m", 500)),
                keywords=tuple(a.get("keywords") or ()),
            )
            for a in raw.get("watch_areas") or ()
        ),
        mrt_walk_m=int(raw.get("mrt_walk_m", 800)),
        river_near_m=int(raw.get("river_near_m", 600)),
        focus_stations=tuple(raw.get("focus_stations") or ()),
        config_hash="",
    )
    digest = hashlib.sha1(
        json.dumps(asdict(crit), ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()[:12]
    return replace(crit, config_hash=digest)


# ---------------------------------------------------------------------------
# 座標與距離
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Geo:
    stations: dict[str, tuple[float, float]]
    rivers: dict[str, tuple[tuple[tuple[float, float], ...], ...]]  # 名稱 → 多條折線
    parks: dict[str, tuple[tuple[float, float], ...]]  # 名稱 → 邊界點


def load_geo(path: Path = DEFAULT_GEO_PATH) -> Geo:
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return Geo(
        stations={k: (v[0], v[1]) for k, v in (raw.get("stations") or {}).items()},
        rivers={
            k: tuple(tuple((p[0], p[1]) for p in line) for line in lines)
            for k, lines in (raw.get("rivers") or {}).items()
        },
        parks={
            k: tuple((p[0], p[1]) for p in pts) for k, pts in (raw.get("river_parks") or {}).items()
        },
    )


_M_PER_DEG_LAT = 110_574.0


def _xy(lat: float, lng: float, lat0: float) -> tuple[float, float]:
    """等距圓柱投影（公尺）；台北這種尺度誤差 < 0.1%。"""
    return (lng * 111_320.0 * math.cos(math.radians(lat0)), lat * _M_PER_DEG_LAT)


def distance_m(a: tuple[float, float], b: tuple[float, float]) -> float:
    ax, ay = _xy(a[0], a[1], a[0])
    bx, by = _xy(b[0], b[1], a[0])
    return math.hypot(ax - bx, ay - by)


def _point_segment_m(
    p: tuple[float, float], a: tuple[float, float], b: tuple[float, float]
) -> float:
    lat0 = p[0]
    px, py = _xy(*p, lat0)
    ax, ay = _xy(*a, lat0)
    bx, by = _xy(*b, lat0)
    dx, dy = bx - ax, by - ay
    seg2 = dx * dx + dy * dy
    t = 0.0 if seg2 == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / seg2))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def nearest_station(geo: Geo, at: tuple[float, float]) -> tuple[str, int]:
    name, d = min(((n, distance_m(at, c)) for n, c in geo.stations.items()), key=lambda x: x[1])
    return name, round(d)


def nearest_river(geo: Geo, at: tuple[float, float]) -> tuple[str, int]:
    best = ("", math.inf)
    for name, lines in geo.rivers.items():
        for line in lines:
            for a, b in zip(line, line[1:]):
                d = _point_segment_m(at, a, b)
                if d < best[1]:
                    best = (name, d)
    return best[0], round(best[1])


def nearest_park(geo: Geo, at: tuple[float, float]) -> tuple[str, int]:
    best = ("", math.inf)
    for name, pts in geo.parks.items():
        for p in pts:
            d = distance_m(at, p)
            if d < best[1]:
                best = (name, d)
    return best[0], round(best[1])


def walk_minutes(straight_m: int) -> int:
    return max(1, round(straight_m * _WALK_DETOUR / _WALK_M_PER_MIN))


# ---------------------------------------------------------------------------
# 資料模型
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class HomeListing:
    source: str
    listing_id: str
    title: str
    url: str
    district: str
    price: int  # 總價（萬）
    area: Optional[float] = None  # 建物權狀坪數
    land_area: Optional[float] = None  # 土地坪數（信義有）
    main_area: Optional[float] = None  # 主建物（591 有）
    age: Optional[float] = None  # 屋齡（年）
    shape: str = ""  # 透天厝 / 別墅
    floors: str = ""  # 591「整棟/4F」、信義「1-4/4」
    layout: str = ""  # 4房2廳4衛
    address: str = ""
    community: str = ""
    brand: str = ""  # 好房網卡片上的經紀品牌（永慶房屋、有巢氏…）
    lat: Optional[float] = None
    lng: Optional[float] = None
    photos: tuple[str, ...] = ()
    list_price: Optional[int] = None  # 網站標的原價（信義 priceFirst），比現價高 = 網站自己標的降價
    detail_checked: bool = False

    @property
    def key(self) -> str:
        return f"{self.source}:{self.listing_id}"

    @property
    def coords(self) -> Optional[tuple[float, float]]:
        if self.lat is None or self.lng is None:
            return None
        return (self.lat, self.lng)

    @property
    def unit_price(self) -> Optional[float]:
        """每坪單價（萬）。透天是房地一起賣，這個數字只能同類比較。"""
        return round(self.price / self.area, 1) if self.area else None


def _to_float(v: Any) -> Optional[float]:
    if v is None:
        return None
    m = re.search(r"-?\d+(?:\.\d+)?", str(v).replace(",", ""))
    return float(m.group()) if m else None


def _nonzero(v: Any) -> Optional[float]:
    f = _to_float(v)
    return round(f, 2) if f else None


def _coord(v: Any) -> Optional[float]:
    """經緯度不能像坪數一樣四捨五入到 2 位。"""
    f = _to_float(v)
    return f if f else None


# ---------------------------------------------------------------------------
# 591 售屋
# ---------------------------------------------------------------------------

_591_SALE_API = "https://bff-house.591.com.tw/v1/web/sale/list"
_591_SALE_DETAIL = "https://sale.591.com.tw/home/house/detail/2/{id}.html"
_591_PAGE_SIZE = 30
_591_MAX_PAGES = 10
_591_SHAPE_IDS = {"透天厝": 3, "別墅": 4}
_591_GEO_RE = re.compile(
    r'"geo"\s*:\s*\{[^{}]*?"latitude"\s*:\s*(-?\d+\.\d+)[^{}]*?"longitude"\s*:\s*(-?\d+\.\d+)'
)


def parse_591_sale_item(item: dict[str, Any]) -> Optional[HomeListing]:
    """列表的一筆；新建案廣告或沒有 houseid 的回 None。"""
    if item.get("is_newhouse") or not item.get("houseid"):
        return None
    photo = str(item.get("photo_url") or "")
    return HomeListing(
        source="591",
        listing_id=str(item["houseid"]),
        title=str(item.get("title") or "").strip(),
        url=_591_SALE_DETAIL.format(id=item["houseid"]),
        district=str(item.get("section_name") or ""),
        price=int(_to_float(item.get("price")) or 0),
        area=_nonzero(item.get("area")),
        main_area=_nonzero(item.get("mainarea")),
        age=_nonzero(item.get("houseage")),
        shape=str(item.get("shape_name") or ""),
        floors=str(item.get("floor") or ""),
        layout=str(item.get("room") or ""),
        address=str(item.get("address") or item.get("street_name") or ""),
        community=str(item.get("community_name") or ""),
        photos=_clean_photos([photo]),
    )


def parse_591_sale_geo(html: str) -> Optional[tuple[float, float]]:
    m = _591_GEO_RE.search(html)
    return (float(m.group(1)), float(m.group(2))) if m else None


def fetch_591_sale(http: Http, criteria: HomeCriteria) -> list[HomeListing]:
    sections = ",".join(str(s) for s in _lookup_codes(criteria.districts, _591_SECTION_IDS, "591"))
    shapes = ",".join(str(_591_SHAPE_IDS[s]) for s in criteria.shapes if s in _591_SHAPE_IDS)
    out: dict[str, HomeListing] = {}
    for page in range(_591_MAX_PAGES):
        params = {
            "type": 2,
            "category": 1,
            "regionid": 1,
            "section": sections,
            "shape": shapes,
            "firstRow": page * _591_PAGE_SIZE,
            "timestamp": int(datetime.now().timestamp() * 1000),
        }
        resp = http.request(
            "GET", _591_SALE_API, params=params, headers={"Referer": "https://sale.591.com.tw/"}
        )
        data = (resp.json() or {}).get("data") or {}
        if data.get("is_recommend"):  # 沒有符合的 → 591 改回推薦清單，不能當結果
            break
        items = data.get("house_list") or []
        for raw in items:
            it = parse_591_sale_item(raw)
            if it is not None:
                out.setdefault(it.key, it)
        total = int(_to_float(data.get("total")) or 0)
        if not items or (page + 1) * _591_PAGE_SIZE >= total:
            break
    return drop_591_decoys(out.values())


def drop_591_decoys(listings: Iterable[HomeListing]) -> list[HomeListing]:
    """591 對程式請求會在列表裡混進假編號的重複物件。

    2026-12-03 實測：同一份查詢連抓兩次，約 3 筆真物件會各多出一個「同標題、同總價、
    同坪數」、編號 25xxxxxx 而且每次都不同的複本，詳細頁 404。真編號是穩定的、比較小
    → 同一次抓取裡標題＋總價＋坪數完全相同的，只留編號最小的那筆。
    """
    best: dict[tuple, HomeListing] = {}
    for it in listings:
        sig = (it.title, it.price, it.area)
        cur = best.get(sig)
        if cur is None or int(it.listing_id) < int(cur.listing_id):
            best[sig] = it
    return list(best.values())


# ---------------------------------------------------------------------------
# 信義房屋
# ---------------------------------------------------------------------------

_SINYI_BUY_BASE = "https://www.sinyi.com.tw/buy/list"
_SINYI_TYPE_SLUG = "townhouse-villa-type"  # 網站「透天/別墅」類
_SINYI_MAX_PAGES = 10
_NEXT_DATA_RE = re.compile(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.S)


def sinyi_buy_url(criteria: HomeCriteria, page: int = 1) -> str:
    zips = "-".join(_lookup_codes(criteria.districts, _SINYI_ZIPS, "信義"))
    leaf = "index" if page == 1 else str(page)
    return (
        f"{_SINYI_BUY_BASE}/{criteria.price_min}-{criteria.fetch_price_max}-price/"
        f"{_SINYI_TYPE_SLUG}/Taipei-city/{zips}-zip/default-desc/{leaf}"
    )


def parse_sinyi_buy_page(html: str) -> tuple[int, list[HomeListing]]:
    """回傳 (總筆數, 本頁物件)。"""
    m = _NEXT_DATA_RE.search(html)
    if not m:
        raise ValueError("信義列表頁沒有 __NEXT_DATA__（版面改了？）")
    buy = json.loads(m.group(1))["props"]["initialReduxState"]["buyReducer"]
    out = []
    for h in buy.get("list") or []:
        hid = h.get("houseNo")
        if not hid:
            continue
        address = str(h.get("address") or "")
        dm = re.search(r"[市縣]([一-鿿]{1,3}區)", address)
        floor, total = str(h.get("floor") or ""), str(h.get("totalfloor") or "")
        price = int(_to_float(h.get("totalPrice")) or 0)
        first = int(_to_float(h.get("priceFirst")) or 0)
        out.append(
            HomeListing(
                source="sinyi",
                listing_id=str(hid),
                title=str(h.get("name") or hid).strip(),
                url=f"https://www.sinyi.com.tw/buy/house/{hid}",
                district=dm.group(1) if dm else "",
                price=price,
                area=_nonzero(h.get("areaBuilding")),
                land_area=_nonzero(h.get("areaLand")),
                age=_nonzero(h.get("age")),
                shape="透天/別墅",
                floors=f"{floor}/{total}F" if total else floor,
                layout=str(h.get("layout") or ""),
                address=address,
                community=str(h.get("commName") or ""),
                lat=_coord(h.get("latitude")),
                lng=_coord(h.get("longitude")),
                photos=_clean_photos([h.get("largeImage"), *(h.get("image") or [])]),
                list_price=first if first > price else None,
                detail_checked=True,  # 列表就有座標，不用抓詳細頁
            )
        )
    return int(buy.get("totalCnt") or 0), out


def fetch_sinyi_buy(http: Http, criteria: HomeCriteria) -> list[HomeListing]:
    out: dict[str, HomeListing] = {}
    for page in range(1, _SINYI_MAX_PAGES + 1):
        total, items = parse_sinyi_buy_page(http.request("GET", sinyi_buy_url(criteria, page)).text)
        fresh = [i for i in items if i.key not in out]
        out.update((i.key, i) for i in fresh)
        if not fresh or len(out) >= total:
            break
    return list(out.values())


# ---------------------------------------------------------------------------
# 住商不動產
# ---------------------------------------------------------------------------

_HB_BASE = "https://www.hbhousing.com.tw/buyhouse/台北市"
_HB_MAX_PAGES = 10
_NUXT_DATA_RE = re.compile(r'<script[^>]*id="__NUXT_DATA__"[^>]*>(.*?)</script>', re.S)
_DEVALUE_WRAPPERS = {"Reactive", "ShallowReactive", "Ref", "ShallowRef"}


def devalue_hydrate(arr: list[Any]) -> Any:
    """Nuxt 3 ``__NUXT_DATA__``（devalue 格式）還原成一般 JSON：陣列／物件裡的整數是索引。"""

    def hyd(i: Any, depth: int = 0) -> Any:
        if not isinstance(i, int) or i < 0 or i >= len(arr) or depth > 200:
            return None
        v = arr[i]
        if isinstance(v, list):
            if v and isinstance(v[0], str):  # ["Reactive", idx] 之類的包裝；其他特殊型別不需要
                return hyd(v[1], depth + 1) if v[0] in _DEVALUE_WRAPPERS and len(v) > 1 else None
            return [hyd(x, depth + 1) for x in v]
        if isinstance(v, dict):
            return {k: hyd(x, depth + 1) for k, x in v.items()}
        return v

    return hyd(0)


def hbhousing_url(criteria: HomeCriteria, page: int = 1) -> str:
    zips = "-".join(_lookup_codes(criteria.districts, _SINYI_ZIPS, "住商"))  # 郵遞區號，同信義
    tail = "" if page == 1 else f"/{page}-page"
    return (
        f"{_HB_BASE}/{zips}/villa-style/{criteria.price_min}-{criteria.fetch_price_max}-price{tail}"
    )


def parse_hbhousing_page(html: str) -> tuple[int, list[HomeListing]]:
    m = _NUXT_DATA_RE.search(html)
    if not m:
        raise ValueError("住商列表頁沒有 __NUXT_DATA__（版面改了？）")
    root = devalue_hydrate(json.loads(m.group(1))) or {}
    block = next(
        (
            v
            for v in (root.get("data") or {}).values()
            if isinstance(v, dict) and "buyHouseListDatas" in v
        ),
        None,
    )
    if block is None:
        raise ValueError("住商 __NUXT_DATA__ 裡沒有 buyHouseListDatas")
    out = []
    for h in block.get("buyHouseListDatas") or []:
        sn = h.get("sn")
        if not sn:
            continue
        price = int(_to_float(h.get("price")) or 0)
        orig = int(_to_float(h.get("originalPrice")) or 0)
        floor, total = str(h.get("floor") or ""), str(h.get("floorTotal") or "")
        doorplate = str(h.get("doorplate") or "")
        dm = re.match(r"([一-鿿]{1,3}區)", doorplate)
        out.append(
            HomeListing(
                source="hbhousing",
                listing_id=str(sn),
                title=str(h.get("objName") or sn).strip(),
                url=f"https://www.hbhousing.com.tw/detail?sn={sn}",
                district=dm.group(1) if dm else "",
                price=price,
                area=_nonzero(h.get("area")),
                land_area=_nonzero(h.get("landArea")),
                main_area=_nonzero(h.get("mainArea")),
                age=_nonzero(h.get("age")),
                shape=str(h.get("style") or ""),
                floors=f"{floor}/{total}F" if total else floor,
                layout=str(h.get("special") or ""),
                address=doorplate,
                lat=_coord(h.get("lat")),
                lng=_coord(h.get("lon")),
                photos=_clean_photos([h.get("photo1"), h.get("photo2")]),
                list_price=orig if orig > price else None,
                detail_checked=True,
            )
        )
    return int(_to_float(block.get("cnts")) or 0), out


def fetch_hbhousing(http: Http, criteria: HomeCriteria) -> list[HomeListing]:
    out: dict[str, HomeListing] = {}
    for page in range(1, _HB_MAX_PAGES + 1):
        total, items = parse_hbhousing_page(http.request("GET", hbhousing_url(criteria, page)).text)
        fresh = [i for i in items if i.key not in out]
        out.update((i.key, i) for i in fresh)
        if not fresh or len(out) >= total:
            break
    return list(out.values())


# ---------------------------------------------------------------------------
# 好房網（結果幾乎都是永慶體系：永慶房屋、有巢氏、永慶不動產）
# ---------------------------------------------------------------------------

_HF_BASE = "https://buy.housefun.com.tw/region"
_HF_MAX_PAGES = 10
_HF_PAGE_SIZE = 30


def housefun_buy_url(criteria: HomeCriteria, district: str, page: int = 1) -> str:
    return (
        f"{_HF_BASE}/台北市-{district}_c/{criteria.price_min}-{criteria.fetch_price_max}_price/"
        f"別墅,透天厝_type/?pg={page}"
    )


def parse_housefun_buy_page(html: str) -> tuple[int, list[HomeListing]]:
    soup = BeautifulSoup(html, "html.parser")
    cnt = soup.select_one("i.count")
    total = int(_to_float(cnt.get_text()) or 0) if cnt else 0
    out = []
    for card in soup.select("section.m-list-obj"):
        link = card.select_one(".casename a[href]")
        if link is None:
            continue
        m = re.search(r"/buy/house/(\d+)", link["href"])
        if not m:
            continue
        hid = m.group(1)
        addr_el = card.select_one("address.address")
        address = addr_el.get_text(strip=True) if addr_el else ""
        dm = re.search(r"[市縣]([一-鿿]{1,3}區)", address)
        geo_el = card.select_one("[data-latitude]")
        price_el = card.select_one(".discount-price .number")
        orig_el = card.select_one(".original-price .number")
        ping_el = card.select_one(".ping-number .number")
        layout_el = card.select_one(".pattern")
        floor_el = card.select_one(".floor")
        brand_el = card.select_one(".broker .brand")
        img = card.select_one("img[src]")
        price = int(_to_float(price_el.get_text()) or 0) if price_el else 0
        orig = int(_to_float(orig_el.get_text()) or 0) if orig_el else 0
        out.append(
            HomeListing(
                source="housefun",
                listing_id=hid,
                title=link.get_text(strip=True),
                url=f"https://buy.housefun.com.tw/buy/house/{hid}",
                district=dm.group(1) if dm else "",
                price=price,
                area=_nonzero(ping_el.get_text()) if ping_el else None,
                shape="透天/別墅",
                floors=floor_el.get_text("", strip=True) if floor_el else "",
                layout=layout_el.get_text(strip=True) if layout_el else "",
                address=address,
                brand=brand_el.get_text(strip=True).replace("(股)公司", "") if brand_el else "",
                lat=_coord(geo_el.get("data-latitude")) if geo_el else None,
                lng=_coord(geo_el.get("data-longitude")) if geo_el else None,
                photos=_clean_photos([img["src"]] if img else []),
                list_price=orig if orig > price else None,
                detail_checked=True,
            )
        )
    return total, out


class BotChallengeError(RuntimeError):
    """網站丟 bot 驗證頁（不是真的沒物件）——要讓 source_health 記成失敗、連續失敗發警報。"""


def _raise_if_bot_challenge(resp: httpx.Response, site: str) -> None:
    # 2026-12-03 實測：好房網（CloudFront + AWS WAF）對 VPS 機房 IP 回 202 空 body、
    # header ``x-amzn-waf-action: challenge``；桌機住宅 IP 同一個網址是 200。
    # 不去破解驗證，只是不要把它當成「0 筆」默默吞掉。
    if resp.status_code == 202 or "x-amzn-waf-action" in resp.headers:
        raise BotChallengeError(
            f"{site}回 bot 驗證頁（HTTP {resp.status_code}，AWS WAF），"
            "這台機器的 IP 被擋、抓不到物件"
        )


def fetch_housefun_buy(http: Http, criteria: HomeCriteria) -> list[HomeListing]:
    out: dict[str, HomeListing] = {}
    for district in criteria.districts:
        for page in range(1, _HF_MAX_PAGES + 1):
            resp = http.request("GET", housefun_buy_url(criteria, district, page))
            _raise_if_bot_challenge(resp, "好房網")
            html = resp.text
            total, items = parse_housefun_buy_page(html)
            fresh = [i for i in items if i.key not in out]
            out.update((i.key, i) for i in fresh)
            if not fresh or page * _HF_PAGE_SIZE >= total:
                break
    return list(out.values())


# ---------------------------------------------------------------------------
# 中信房屋
# ---------------------------------------------------------------------------

_CT_API = "https://buy.cthouse.com.tw/api/house_list.ashx"
_CT_MAX_PAGES = 10
_CT_HOUSE_CLASS = {5: "透天"}  # 2026-12-03 實測透天＝5；其他值照原數字顯示，不猜


def cthouse_arg(criteria: HomeCriteria, district: str) -> str:
    return (
        f"臺北市-city/{district}-town/{criteria.price_min}-{criteria.fetch_price_max}-price/"
        f"別墅-透天-type/"
    )


def parse_cthouse(payload: dict[str, Any]) -> tuple[int, list[HomeListing]]:
    out = []
    for h in payload.get("houses") or []:
        hid = h.get("id")
        if not hid:
            continue
        address = str(h.get("address") or "")
        dm = re.search(r"[市縣]([一-鿿]{1,3}區)", address)
        url = str(h.get("url") or f"/house/{hid}.html")
        cls = h.get("house_type_class")
        out.append(
            HomeListing(
                source="cthouse",
                listing_id=str(hid),
                title=str(h.get("case_name") or hid).strip(),
                url=url if url.startswith("http") else f"https://buy.cthouse.com.tw{url}",
                district=dm.group(1) if dm else "",
                price=int(_to_float(h.get("sell_price")) or 0),
                area=_nonzero(h.get("house_area")),
                land_area=_nonzero(h.get("land_area")),
                main_area=_nonzero(h.get("main_build")),
                age=_nonzero(h.get("age")),
                shape=_CT_HOUSE_CLASS.get(cls, "透天/別墅"),
                floors=str(h.get("floor_val") or ""),
                address=address,
                lat=_coord(h.get("latitude")),
                lng=_coord(h.get("longitude")),
                photos=_clean_photos(h.get("s_imgs") or []),
                detail_checked=True,
            )
        )
    return int(_to_float(payload.get("totalpage")) or 1), out


def fetch_cthouse(http: Http, criteria: HomeCriteria) -> list[HomeListing]:
    out: dict[str, HomeListing] = {}
    for district in criteria.districts:
        arg = cthouse_arg(criteria, district)
        for page in range(1, _CT_MAX_PAGES + 1):
            resp = http.request(
                "POST",
                _CT_API,
                json={"arg": arg, "page": page},
                headers={"Referer": "https://buy.cthouse.com.tw/"},
            )
            pages, items = parse_cthouse(resp.json())
            out.update((i.key, i) for i in items)
            if page >= pages:
                break
    return list(out.values())


# ---------------------------------------------------------------------------
# 東森房屋（Laravel：先拿 CSRF token 再 POST；沒有經緯度）
# ---------------------------------------------------------------------------

_ET_SEARCH_PAGE = "https://www.etwarm.com.tw/houses?searchKind=buy"
_ET_API = "https://www.etwarm.com.tw/houses/buy-list-json"
_ET_TYPE_TOWNHOUSE = "4"  # 2026-12-03 實測：type=4 回「物件類別：透天」
_ET_MAX_PAGES = 10


def parse_etwarm(payload: dict[str, Any]) -> tuple[int, list[HomeListing]]:
    out = []
    for h in payload.get("data") or []:
        hid = h.get("編號")
        if not hid:
            continue
        photos = (h.get("多媒體") or {}).get("照片") or []
        url = str(h.get("物件詳細頁") or f"https://www.etwarm.com.tw/houses/buy/{hid}")
        out.append(
            HomeListing(
                source="etwarm",
                listing_id=str(hid),
                title=str(h.get("案名") or hid).strip(),
                url=url if url.startswith("http") else f"https://www.etwarm.com.tw{url}",
                district=str(h.get("鄉鎮市區") or ""),
                price=int(_to_float(h.get("刊登售價")) or 0),
                area=_nonzero(h.get("建物坪數")),
                land_area=_nonzero(h.get("土地坪數")),
                age=_nonzero(h.get("屋齡")),
                shape=str(h.get("物件類別") or ""),
                layout="".join(h.get("格局") or []),
                address=str(h.get("地址") or ""),
                photos=_clean_photos([p.split("?", 1)[0] for p in photos]),
                detail_checked=True,
            )
        )
    return int(_to_float(payload.get("last_page")) or 1), out


def fetch_etwarm(http: Http, criteria: HomeCriteria) -> list[HomeListing]:
    page_html = http.request("GET", _ET_SEARCH_PAGE).text
    m = re.search(r'<meta name="csrf-token" content="([^"]+)"', page_html)
    if not m:
        raise ValueError("東森搜尋頁沒有 csrf-token")
    headers = {
        "X-CSRF-TOKEN": m.group(1),
        "X-Requested-With": "XMLHttpRequest",
        "Referer": _ET_SEARCH_PAGE,
    }
    out: dict[str, HomeListing] = {}
    for district in criteria.districts:
        for page in range(1, _ET_MAX_PAGES + 1):
            body = {
                "area": f"台北市{district}",
                "type": _ET_TYPE_TOWNHOUSE,
                "price1": str(criteria.price_min),
                "price2": str(criteria.fetch_price_max),
                "sort": "DEFAULT",
                "page": page,
            }
            resp = http.request("POST", _ET_API, json=body, headers=headers)
            pages, items = parse_etwarm(resp.json())
            out.update((i.key, i) for i in items)
            if page >= pages:
                break
    return list(out.values())


DEFAULT_FETCHERS: dict[str, Callable[[Http, HomeCriteria], list[HomeListing]]] = {
    "591": fetch_591_sale,
    "sinyi": fetch_sinyi_buy,
    "hbhousing": fetch_hbhousing,
    "housefun": fetch_housefun_buy,
    "cthouse": fetch_cthouse,
    "etwarm": fetch_etwarm,
}


# ---------------------------------------------------------------------------
# 篩選與評估
# ---------------------------------------------------------------------------


def watched_community(listing: HomeListing, criteria: HomeCriteria) -> Optional[str]:
    """命中的關注社區名稱（社區名或標題含關鍵字）。"""
    text = f"{listing.community} {listing.title}"
    return next((w for w in criteria.watch_communities if w in text), None)


def watched_area(listing: HomeListing, criteria: HomeCriteria) -> Optional[str]:
    """命中的關注區域：座標在半徑內；沒座標才看地址／標題關鍵字。"""
    for area in criteria.watch_areas:
        if listing.coords is not None:
            if distance_m(listing.coords, area.center) <= area.radius_m:
                return area.name
        elif any(k in f"{listing.address} {listing.title}" for k in area.keywords):
            return area.name
    return None


def is_watched(listing: HomeListing, criteria: HomeCriteria) -> Optional[str]:
    """優先追蹤：關注社區或關注區域，回傳名稱。"""
    return watched_community(listing, criteria) or watched_area(listing, criteria)


def passes(listing: HomeListing, criteria: HomeCriteria) -> bool:
    if listing.district and listing.district not in criteria.districts:
        return False
    if listing.price < criteria.price_min:
        return False
    if listing.price <= criteria.price_max:
        return True
    return bool(is_watched(listing, criteria)) and listing.price <= criteria.watch_price_max


@dataclass(frozen=True)
class Chip:
    text: str
    tone: str  # good | warn | bad | info


TIER_WATCH = "watch"  # 關注社區
TIER_MATCH = "match"  # 捷運走得到＋靠河濱
TIER_PARTIAL = "partial"  # 只符合其中一項
TIER_FAR = "far"  # 兩項都不符合
TIER_CHECK = "check"  # 沒座標，判斷不了

_TIER_ORDER = {TIER_WATCH: 0, TIER_MATCH: 1, TIER_PARTIAL: 2, TIER_CHECK: 3, TIER_FAR: 4}


@dataclass(frozen=True)
class Assessment:
    tier: str
    score: int
    chips: tuple[Chip, ...]
    station: str = ""
    station_m: Optional[int] = None
    river: str = ""
    river_m: Optional[int] = None
    park: str = ""
    park_m: Optional[int] = None
    watched: Optional[str] = None
    over_budget: int = 0  # 超出預算上限多少萬


_COORD_OUTLIER_M = 1000  # 跟同社區其他刊登的中位位置差超過這麼多 → 視為仲介定位錯


def community_name(listing: HomeListing) -> str:
    """社區名正規化：591 會寫「敦南山林-透天區」，信義寫「夏木漱石-樹海區」→ 取「-」前。"""
    return re.split(r"[-－–(（]", listing.community or "", maxsplit=1)[0].strip()


@dataclass(frozen=True)
class CoordFix:
    coords: tuple[float, float]  # 改用的位置（同社區其他刊登的中位數）
    off_m: Optional[int]  # 原座標差多遠；None = 原本沒有座標


def community_coord_fixes(listings: Iterable[HomeListing]) -> dict[str, CoordFix]:
    """用同社區其他刊登的位置，補沒座標的、修明顯定位錯的。

    同社區至少要有 2 筆有座標的刊登才算得出中位位置；原座標離中位位置超過
    ``_COORD_OUTLIER_M`` 才換（社區本身可能很大，近一點的差距不動）。
    """
    by_comm: dict[str, list[HomeListing]] = {}
    for it in listings:
        name = community_name(it)
        if name:
            by_comm.setdefault(name, []).append(it)
    fixes: dict[str, CoordFix] = {}
    for members in by_comm.values():
        located = [it.coords for it in members if it.coords]
        if len(located) < 2:
            continue
        lats = sorted(c[0] for c in located)
        lngs = sorted(c[1] for c in located)
        mid = (lats[len(lats) // 2], lngs[len(lngs) // 2])
        # 中位數本身要有其他刊登支持（不能只是兩個互相矛盾的點）
        support = sum(1 for c in located if distance_m(c, mid) <= _COORD_OUTLIER_M)
        if support < 2:
            continue
        for it in members:
            if it.coords is None:
                fixes[it.key] = CoordFix(mid, None)
            else:
                off = round(distance_m(it.coords, mid))
                if off > _COORD_OUTLIER_M:
                    fixes[it.key] = CoordFix(mid, off)
    return fixes


_WATCH_NEAR_M = 250  # 沒寫社區名、但離關注社區中心這麼近 → 「可能是」該社區


def watch_centers(
    listings: Iterable[HomeListing], criteria: HomeCriteria
) -> dict[str, tuple[float, float]]:
    """關注社區的中心：明確寫了社區名、有座標的刊登取中位數（至少 2 筆）。"""
    pts: dict[str, list[tuple[float, float]]] = {}
    for it in listings:
        w = watched_community(it, criteria)
        if w and it.coords:
            pts.setdefault(w, []).append(it.coords)
    out = {}
    for w, cs in pts.items():
        if len(cs) >= 2:
            lats, lngs = sorted(c[0] for c in cs), sorted(c[1] for c in cs)
            out[w] = (lats[len(lats) // 2], lngs[len(lngs) // 2])
    return out


def assess_all(
    listings: Iterable[HomeListing], criteria: HomeCriteria, geo: Geo
) -> dict[str, Assessment]:
    items = list(listings)
    fixes = community_coord_fixes(items)
    centers = watch_centers(items, criteria)
    out = {}
    for it in items:
        guess = None
        # 標題、社區名都沒寫（寫了別的社區名的不算），但位置緊貼關注社區
        if centers and it.coords and not is_watched(it, criteria) and not community_name(it):
            near = [
                (w, round(distance_m(it.coords, c)))
                for w, c in centers.items()
                if distance_m(it.coords, c) <= _WATCH_NEAR_M
            ]
            guess = min(near, key=lambda x: x[1]) if near else None
        out[it.key] = assess(it, criteria, geo, fix=fixes.get(it.key), watch_guess=guess)
    return out


def assess(
    listing: HomeListing,
    criteria: HomeCriteria,
    geo: Geo,
    *,
    fix: Optional[CoordFix] = None,
    watch_guess: Optional[tuple[str, int]] = None,
) -> Assessment:
    chips: list[Chip] = []
    score = 0
    watched = is_watched(listing, criteria)
    over = max(0, listing.price - criteria.price_max)
    if watched:
        kind = "關注社區" if watched in criteria.watch_communities else "關注區域"
        chips.append(Chip(f"{kind}：{watched}", "good"))
        score += 3
    elif watch_guess is not None:
        watched = watch_guess[0]
        chips.append(
            Chip(f"可能是{watched}：沒寫社區名，但離其他{watched}刊登 {watch_guess[1]}m", "good")
        )
        score += 2
    if over:
        chips.append(Chip(f"超預算 {over:,} 萬", "warn"))

    at = listing.coords
    if fix is not None:
        at = fix.coords
        if fix.off_m is None:
            chips.append(Chip(f"位置用同社區（{community_name(listing)}）其他刊登", "info"))
        else:
            off_km = f"{fix.off_m / 1000:.1f}km"
            chips.append(
                Chip(f"刊登座標離同社區其他刊登 {off_km}，可能定位錯；改用社區位置", "warn")
            )
    station = river = park = ""
    station_m = river_m = park_m = None
    mrt_ok = river_ok = None
    if at is not None:
        station, station_m = nearest_station(geo, at)
        river, river_m = nearest_river(geo, at)
        park, park_m = nearest_park(geo, at)
        mrt_ok = station_m <= criteria.mrt_walk_m
        river_ok = river_m <= criteria.river_near_m
        walk = f"{station}站直線 {station_m}m（步行約 {walk_minutes(station_m)} 分）"
        if mrt_ok:
            chips.append(Chip(walk, "good"))
            score += 2 if station_m <= criteria.mrt_walk_m * 0.6 else 1
        else:
            chips.append(Chip(f"離捷運遠：{walk}", "bad"))
        if river_ok:
            chips.append(Chip(f"離{river} {river_m}m", "good"))
            score += 2 if river_m <= criteria.river_near_m / 2 else 1
        else:
            chips.append(Chip(f"離河遠：{river} {river_m:,}m", "bad"))
        if park and park_m is not None and park_m <= 1000:
            chips.append(Chip(f"{park} {park_m}m", "info"))
        if station in criteria.focus_stations:
            chips.append(Chip("木柵一帶", "good"))
            score += 1
    else:
        if listing.source == "591":
            chips.append(Chip("還沒有座標（下一輪補抓詳細頁）", "warn"))
        else:
            chips.append(Chip("這家網站沒給座標，距離要點進去看地址", "warn"))

    if listing.land_area:
        chips.append(Chip(f"土地 {listing.land_area:g} 坪", "info"))
    if listing.age:
        chips.append(Chip(f"屋齡 {listing.age:g} 年", "info"))

    if watched:
        tier = TIER_WATCH
    elif at is None:
        tier = TIER_CHECK
    elif mrt_ok and river_ok:
        tier = TIER_MATCH
    elif mrt_ok or river_ok:
        tier = TIER_PARTIAL
    else:
        tier = TIER_FAR
    return Assessment(
        tier=tier,
        score=score,
        chips=tuple(chips),
        station=station,
        station_m=station_m,
        river=river,
        river_m=river_m,
        park=park,
        park_m=park_m,
        watched=watched,
        over_budget=over,
    )


def sort_key(listing: HomeListing, a: Assessment) -> tuple:
    return (_TIER_ORDER[a.tier], -a.score, listing.price, listing.key)


# ---------------------------------------------------------------------------
# 同一間、多家刊登
# ---------------------------------------------------------------------------

_SAME_UNIT_DIST_M = 80
_SAME_UNIT_AREA_TOL = 0.03
_SAME_UNIT_PRICE_TOL = 0.10


def same_unit(a: HomeListing, b: HomeListing) -> bool:
    if not a.area or not b.area:
        return False
    if abs(a.area - b.area) > max(a.area, b.area) * _SAME_UNIT_AREA_TOL:
        return False
    if abs(a.price - b.price) > max(a.price, b.price) * _SAME_UNIT_PRICE_TOL:
        return False
    if a.coords and b.coords:
        return distance_m(a.coords, b.coords) <= _SAME_UNIT_DIST_M
    # 沒座標：社區名一樣（且有填）才算
    return bool(a.community) and a.community == b.community


def unit_groups(listings: Iterable[HomeListing]) -> dict[str, str]:
    """key → 群組 id（群裡最小的 key）。union-find，同一間的多筆刊登歸一群。"""
    items = list(listings)
    parent = {it.key: it.key for it in items}

    def find(k: str) -> str:
        while parent[k] != k:
            parent[k] = parent[parent[k]]
            k = parent[k]
        return k

    for i, a in enumerate(items):
        for b in items[i + 1 :]:
            if same_unit(a, b):
                ra, rb = find(a.key), find(b.key)
                if ra != rb:
                    parent[max(ra, rb)] = min(ra, rb)
    return {it.key: find(it.key) for it in items}


# ---------------------------------------------------------------------------
# State
# ---------------------------------------------------------------------------

_SCHEMA = """
CREATE TABLE IF NOT EXISTS listings (
    key TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    data TEXT NOT NULL,
    price INTEGER NOT NULL,
    prev_price INTEGER,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS source_health (
    source TEXT PRIMARY KEY,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    alerted INTEGER NOT NULL DEFAULT 0,
    last_success_at TEXT
);
CREATE TABLE IF NOT EXISTS feedback (
    key TEXT PRIMARY KEY,
    verdict TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

VERDICTS = {"interested": "有興趣", "pass": "不考慮"}


def default_db_path() -> Path:
    """runtime data dir 下的 ``home_watch.db``；``HOME_WATCH_DB`` 可覆寫（dev server 用）。"""
    override = os.environ.get("HOME_WATCH_DB", "").strip()
    if override:
        return Path(override)
    from shared.config import get_runtime_data_dir

    return get_runtime_data_dir() / "home_watch.db"


def _connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.executescript(_SCHEMA)
    return conn


def _dump(it: HomeListing) -> str:
    d = asdict(it)
    d["photos"] = list(it.photos)
    return json.dumps(d, ensure_ascii=False)


def _load(data: str) -> HomeListing:
    d = json.loads(data)
    d["photos"] = tuple(d.get("photos") or ())
    known = HomeListing.__dataclass_fields__
    return HomeListing(**{k: v for k, v in d.items() if k in known})


# ---------------------------------------------------------------------------
# Bridge 讀寫
# ---------------------------------------------------------------------------


@dataclass
class SourceStatus:
    source: str
    label: str
    ok: bool
    consecutive_failures: int
    last_error: Optional[str]
    last_success_at: Optional[str]


@dataclass
class BoardItem:
    listing: HomeListing
    assessment: Assessment
    first_seen: str
    is_new: bool
    prev_price: Optional[int]
    verdict: Optional[str]
    reason: str
    group: str = ""


@dataclass
class Board:
    items: list[BoardItem]
    sources: list[SourceStatus]
    last_scan_at: Optional[str]
    baseline_at: Optional[str]


def load_board(
    db_path: Path,
    criteria: HomeCriteria,
    geo: Geo,
    *,
    now: Optional[datetime] = None,
) -> Optional[Board]:
    """目前在架（最後一次被看到 ≥ 該站最後成功掃描）的物件＋評估＋標記。DB 不存在回 None。"""
    if not db_path.exists():
        return None
    now = now or datetime.now(timezone.utc)
    conn = _connect(db_path)
    try:
        health = {r["source"]: r for r in conn.execute("SELECT * FROM source_health")}
        rows = conn.execute("SELECT * FROM listings").fetchall()
        fb = {r["key"]: r for r in conn.execute("SELECT * FROM feedback")}
        meta = {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM meta")}
    finally:
        conn.close()

    active: list[tuple[sqlite3.Row, HomeListing]] = []
    for r in rows:
        h = health.get(r["source"])
        last_ok = h["last_success_at"] if h else None
        if last_ok and r["last_seen"] < last_ok:
            continue
        it = _load(r["data"])
        if passes(it, criteria):
            active.append((r, it))
    groups = unit_groups(it for _, it in active)
    assessments = assess_all((it for _, it in active), criteria, geo)
    group_fb: dict[str, sqlite3.Row] = {}
    for _, it in active:
        f = fb.get(it.key)
        g = groups[it.key]
        if f and (g not in group_fb or f["updated_at"] > group_fb[g]["updated_at"]):
            group_fb[g] = f
    baseline_at = meta.get("baseline_done")
    items = []
    for r, it in active:
        first_seen = r["first_seen"]
        is_new = bool(
            baseline_at
            and first_seen > baseline_at
            and (now - datetime.fromisoformat(first_seen)).total_seconds() < 72 * 3600
        )
        f = group_fb.get(groups[it.key])
        items.append(
            BoardItem(
                listing=it,
                assessment=assessments[it.key],
                first_seen=first_seen,
                is_new=is_new,
                prev_price=r["prev_price"],
                verdict=f["verdict"] if f else None,
                reason=f["reason"] if f else "",
                group=groups[it.key],
            )
        )
    sources = []
    for src in DEFAULT_FETCHERS:
        h = health.get(src)
        sources.append(
            SourceStatus(
                source=src,
                label=SOURCE_LABELS.get(src, src),
                ok=bool(h) and h["consecutive_failures"] == 0,
                consecutive_failures=h["consecutive_failures"] if h else 0,
                last_error=h["last_error"] if h else None,
                last_success_at=h["last_success_at"] if h else None,
            )
        )
    return Board(items, sources, meta.get("last_scan_at"), baseline_at)


def set_feedback(
    db_path: Path,
    key: str | Iterable[str],
    verdict: Optional[str],
    reason: str = "",
    *,
    now: Optional[datetime] = None,
) -> None:
    """標「有興趣／不考慮」（verdict=None 清掉）。``key`` 可以是同一間的所有刊登。"""
    if verdict is not None and verdict not in VERDICTS:
        raise ValueError(f"unknown verdict {verdict!r}")
    keys = [key] if isinstance(key, str) else list(key)
    now_iso = (now or datetime.now(timezone.utc)).isoformat()
    conn = _connect(db_path)
    try:
        with conn:
            for k in keys:
                if verdict is None:
                    conn.execute("DELETE FROM feedback WHERE key = ?", (k,))
                else:
                    conn.execute(
                        "INSERT INTO feedback (key, verdict, reason, updated_at) "
                        "VALUES (?, ?, ?, ?) ON CONFLICT(key) DO UPDATE SET "
                        "verdict = excluded.verdict, reason = excluded.reason, "
                        "updated_at = excluded.updated_at",
                        (k, verdict, reason.strip()[:500], now_iso),
                    )
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Slack
# ---------------------------------------------------------------------------


def _esc(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("|", "｜")


def listing_facts(it: HomeListing) -> list[str]:
    label = SOURCE_LABELS.get(it.source, it.source)
    facts = [f"{label}（{it.brand}）" if it.brand else label]
    if it.community:
        facts.append(it.community)
    if it.address:
        facts.append(it.address)
    if it.area:
        facts.append(f"建坪 {it.area:g}")
    if it.layout:
        facts.append(it.layout)
    if it.floors:
        facts.append(it.floors)
    return facts


def format_listing(it: HomeListing, a: Assessment, *, old_price: Optional[int] = None) -> str:
    price = f"{it.price:,} 萬"
    if old_price:
        price = f"~{old_price:,}~ → {price}"
    where = []
    if a.station_m is not None:
        where.append(f"{a.station}站 {a.station_m}m")
    if a.river_m is not None:
        where.append(f"{a.river} {a.river_m}m")
    line = f"• <{it.url}|{_esc(it.title)}>　*{price}*"
    detail = " · ".join([*listing_facts(it), *where])
    return f"{line}\n   {_esc(detail)}"


def _message(header: str, lines: list[str], extra: int) -> str:
    body = "\n".join(lines)
    more = f"\n…還有 {extra} 筆" if extra > 0 else ""
    return f"{header}\n{body}{more}\n<{BRIDGE_URL}|到 Bridge 看全部>"


def format_update_message(
    new: list[HomeListing],
    drops: list[tuple[HomeListing, int]],
    assessments: dict[str, Assessment],
) -> Optional[str]:
    if not new and not drops:
        return None
    parts = []
    if new:
        ordered = sorted(new, key=lambda it: sort_key(it, assessments[it.key]))
        shown = ordered[:MAX_ITEMS_PER_MESSAGE]
        parts.append(
            _message(
                f"🏡 買屋追蹤：{len(new)} 筆新物件",
                [format_listing(it, assessments[it.key]) for it in shown],
                len(new) - len(shown),
            )
        )
    if drops:
        shown_d = drops[:MAX_ITEMS_PER_MESSAGE]
        parts.append(
            _message(
                f"📉 買屋追蹤：{len(drops)} 筆降價",
                [format_listing(it, assessments[it.key], old_price=old) for it, old in shown_d],
                len(drops) - len(shown_d),
            )
        )
    return "\n\n".join(parts)


def format_baseline_message(
    listings: list[HomeListing],
    assessments: dict[str, Assessment],
    source_counts: dict[str, int],
    criteria: HomeCriteria,
) -> str:
    counts = "、".join(f"{SOURCE_LABELS.get(s, s)} {n}" for s, n in source_counts.items())
    groups = unit_groups(listings)
    reps: dict[str, HomeListing] = {}
    for it in sorted(listings, key=lambda it: sort_key(it, assessments[it.key])):
        reps.setdefault(groups[it.key], it)
    top = [it for it in reps.values() if assessments[it.key].tier in (TIER_WATCH, TIER_MATCH)][
        :MAX_ITEMS_PER_MESSAGE
    ]
    head = (
        f"🏡 買屋追蹤開始了：{'、'.join(criteria.districts)} {'／'.join(criteria.shapes)}，"
        f"{criteria.price_min:,}–{criteria.price_max:,} 萬。目前在架 {len(reps)} 間（{counts}）。"
    )
    if not top:
        return f"{head}\n<{BRIDGE_URL}|到 Bridge 看全部>"
    return _message(
        f"{head}\n優先追蹤與「捷運走得到＋靠河濱」的：",
        [format_listing(it, assessments[it.key]) for it in top],
        0,
    )


def _post(slack_bot: Any, text: str, context: str) -> None:
    try:
        slack_bot.post_plain(text, context=context)
    except Exception as exc:  # noqa: BLE001 — Slack 出錯不能讓 cron 掛掉
        logger.warning("home_watch Slack post failed (%s): %s", context, exc)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


@dataclass
class HomeWatchResult:
    status: str  # ok | notified | baseline | error
    seen: int
    new: int
    price_drops: int
    source_counts: dict[str, int] = field(default_factory=dict)
    source_errors: dict[str, str] = field(default_factory=dict)

    def to_summary_dict(self) -> dict[str, Any]:
        return asdict(self)


_DETAIL_BUDGET = 60  # 每輪最多抓幾筆 591 詳細頁（第一輪文山區透天＋別墅約 40 筆）
# 591 詳細頁連抓約 10 筆、間隔 0.5 秒就回 429（2026-12-03 實測）→ 每筆多等幾秒；
# 一旦 429 這輪就不再抓，剩下的下一輪補。
_DETAIL_PAUSE_S = 4.0


def _enrich_591_geo(
    http: Http,
    listings: list[HomeListing],
    existing: dict[str, sqlite3.Row],
    *,
    sleep: Callable[[float], None] = time.sleep,
) -> list[HomeListing]:
    """591 列表沒座標：沿用 DB 存過的；沒有的抓詳細頁 JSON-LD（每筆只抓一次）。"""
    budget = int(os.environ.get("HOME_WATCH_DETAIL_BUDGET", "") or _DETAIL_BUDGET)
    out = []
    for it in listings:
        if it.source != "591" or it.detail_checked:
            out.append(it)
            continue
        row = existing.get(it.key)
        if row is not None:
            old = _load(row["data"])
            if old.detail_checked:
                out.append(replace(it, lat=old.lat, lng=old.lng, detail_checked=True))
                continue
        if budget <= 0:
            out.append(it)
            continue
        budget -= 1
        sleep(_DETAIL_PAUSE_S)
        try:
            geo = parse_591_sale_geo(http.request("GET", it.url).text)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                # 假編號複本（見 drop_591_decoys）沒被去重到的漏網之魚，或剛下架 → 不列
                logger.info("home_watch %s detail 404; dropped", it.key)
                continue
            if exc.response.status_code == 429:
                logger.info("home_watch 591 detail rate-limited; rest next run")
                budget = 0
            else:
                logger.warning("home_watch %s detail failed: %s", it.key, exc)
            out.append(it)
            continue
        except Exception as exc:  # noqa: BLE001 — 下一輪再試
            logger.warning("home_watch %s detail failed: %s", it.key, exc)
            out.append(it)
            continue
        lat, lng = geo if geo else (None, None)
        out.append(replace(it, lat=lat, lng=lng, detail_checked=True))
    return out


def _update_source_health(
    conn: sqlite3.Connection, source: str, error: Optional[str], slack_bot: Any, now_iso: str
) -> None:
    row = conn.execute(
        "SELECT consecutive_failures, alerted FROM source_health WHERE source = ?", (source,)
    ).fetchone()
    failures = row["consecutive_failures"] if row else 0
    alerted = bool(row["alerted"]) if row else False
    label = SOURCE_LABELS.get(source, source)
    if error is None:
        if alerted and slack_bot is not None:
            _post(slack_bot, f"✅ 買屋追蹤：{label} 恢復正常了。", "home_watch_source")
        failures, alerted = 0, False
    else:
        failures += 1
        if failures >= SOURCE_FAILURE_ALERT_THRESHOLD and not alerted and slack_bot is not None:
            _post(
                slack_bot,
                f"⚠️ 買屋追蹤：{label} 已連續 {failures} 輪抓取失敗。\n最後的錯誤：{error[:300]}",
                "home_watch_source",
            )
            alerted = True
    conn.execute(
        "INSERT INTO source_health (source, consecutive_failures, last_error, alerted, "
        "last_success_at) VALUES (?, ?, ?, ?, ?) ON CONFLICT(source) DO UPDATE SET "
        "consecutive_failures = excluded.consecutive_failures, "
        "last_error = excluded.last_error, alerted = excluded.alerted, "
        "last_success_at = COALESCE(excluded.last_success_at, source_health.last_success_at)",
        (source, failures, error, int(alerted), None if error else now_iso),
    )


# 個別網站走代理（修修 2026-12-03）：好房網的 AWS WAF 擋 VPS 機房 IP，改從家裡 NAS 的
# 反向 SOCKS 通道（住宅 IP，YouTube 字幕也走這條）出去。只在 cron 那行設環境變數，
# 本機開發不設＝直連。通道斷了 → 連線錯誤記成來源失敗，連續 2 輪 Slack 警報。
_PROXY_ENV = {"housefun": "HOME_WATCH_HOUSEFUN_PROXY"}


def source_proxy(source: str) -> Optional[str]:
    env = _PROXY_ENV.get(source)
    return (os.environ.get(env, "").strip() or None) if env else None


def _make_http(proxy: Optional[str] = None) -> Http:
    if not proxy:
        return Http()
    client = httpx.Client(
        headers={"User-Agent": _UA, "Accept-Language": "zh-TW,zh;q=0.9"},
        timeout=30.0,
        verify=_ssl_context(),
        follow_redirects=True,
        proxy=proxy,
    )
    return Http(client=client)


def run_once(
    *,
    dry_run: bool = False,
    slack_bot: Optional[Any] = None,
    db_path: Optional[Path] = None,
    config_path: Path = DEFAULT_CONFIG_PATH,
    geo_path: Path = DEFAULT_GEO_PATH,
    fetchers: Optional[dict[str, Callable[[Http, HomeCriteria], list[HomeListing]]]] = None,
    http: Optional[Http] = None,
    now: Optional[datetime] = None,
) -> HomeWatchResult:
    """掃一輪。``dry_run`` 只抓列表、印出，不寫 DB、不發 Slack、不抓詳細頁。"""
    db_path = db_path or default_db_path()
    criteria = load_criteria(config_path)
    geo = load_geo(geo_path)
    fetchers = fetchers if fetchers is not None else DEFAULT_FETCHERS
    now_iso = (now or datetime.now(timezone.utc)).isoformat()
    own_http = http is None
    http = http or _make_http()
    # 只有自己建的連線才換代理；測試注入的 http 一律照用
    proxied: dict[str, Http] = {}
    if own_http:
        for source in fetchers:
            proxy = source_proxy(source)
            if proxy:
                proxied[source] = _make_http(proxy)

    found: dict[str, HomeListing] = {}
    source_counts: dict[str, int] = {}
    source_errors: dict[str, str] = {}
    try:
        for source, fetch in fetchers.items():
            try:
                src_http = proxied.get(source, http)
                kept = [it for it in fetch(src_http, criteria) if passes(it, criteria)]
            except Exception as exc:  # noqa: BLE001 — 一站壞掉不影響其他站
                source_errors[source] = f"{type(exc).__name__}: {exc}"
                logger.warning("home_watch %s fetch failed: %s", source, exc)
                continue
            for it in kept:
                found.setdefault(it.key, it)
            source_counts[source] = len(kept)
        listings = list(found.values())
        if dry_run:
            dry = assess_all(listings, criteria, geo)
            for it in sorted(listings, key=lambda i: sort_key(i, dry[i.key])):
                a = dry[it.key]
                logger.info("dry-run [%s] %s", a.tier, format_listing(it, a).replace("\n", " "))
            return HomeWatchResult("ok", len(listings), 0, 0, source_counts, source_errors)
        conn = _connect(db_path)
        try:
            existing = {r["key"]: r for r in conn.execute("SELECT * FROM listings").fetchall()}
        finally:
            conn.close()
        listings = _enrich_591_geo(http, listings, existing)
    finally:
        if own_http:
            http.close()
        for h in proxied.values():
            h.close()

    conn = _connect(db_path)
    try:
        with conn:
            for source in fetchers:
                _update_source_health(conn, source, source_errors.get(source), slack_bot, now_iso)
            conn.execute(
                "INSERT OR REPLACE INTO meta (key, value) VALUES ('last_scan_at', ?)", (now_iso,)
            )
            meta = {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM meta")}
            feedback = {
                r["key"]: r["verdict"] for r in conn.execute("SELECT key, verdict FROM feedback")
            }
            is_baseline = (
                "baseline_done" not in meta or meta.get("criteria_hash") != criteria.config_hash
            )
            new = [it for it in listings if it.key not in existing]
            drops = [
                (it, existing[it.key]["price"])
                for it in listings
                if it.key in existing and it.price < existing[it.key]["price"]
            ]
            dropped = {it.key: old for it, old in drops}
            for it in listings:
                old = existing.get(it.key)
                prev = dropped.get(it.key, old["prev_price"] if old else None)
                conn.execute(
                    "INSERT INTO listings (key, source, data, price, prev_price, first_seen, "
                    "last_seen) VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(key) DO UPDATE SET "
                    "data = excluded.data, price = excluded.price, "
                    "prev_price = excluded.prev_price, last_seen = excluded.last_seen",
                    (it.key, it.source, _dump(it), it.price, prev, now_iso, now_iso),
                )
            if is_baseline and source_counts:
                conn.execute(
                    "INSERT OR REPLACE INTO meta (key, value) VALUES ('baseline_done', ?)",
                    (now_iso,),
                )
                conn.execute(
                    "INSERT OR REPLACE INTO meta (key, value) VALUES ('criteria_hash', ?)",
                    (criteria.config_hash,),
                )
    finally:
        conn.close()

    assessments = assess_all(listings, criteria, geo)
    if is_baseline:
        if source_counts and slack_bot is not None:
            _post(
                slack_bot,
                format_baseline_message(listings, assessments, source_counts, criteria),
                "home_watch_baseline",
            )
        status = "baseline" if source_counts else "error"
        return HomeWatchResult(status, len(listings), 0, 0, source_counts, source_errors)

    # 同一間換一家仲介再刊：之前就在架的不算新；整群標過不考慮的不推（含降價）。
    groups = unit_groups(listings)
    known = {groups[it.key] for it in listings if it.key in existing}
    passed = {groups[it.key] for it in listings if feedback.get(it.key) == "pass"}
    notify_new: list[HomeListing] = []
    seen_groups: set[str] = set()
    for it in sorted(new, key=lambda i: sort_key(i, assessments[i.key])):
        g = groups[it.key]
        if g in known or g in passed or g in seen_groups:
            continue
        seen_groups.add(g)
        notify_new.append(it)
    notify_drops = [(it, old) for it, old in drops if groups[it.key] not in passed]
    message = format_update_message(notify_new, notify_drops, assessments)
    if message and slack_bot is not None:
        _post(slack_bot, message, "home_watch_update")
    status = "notified" if message else ("error" if not source_counts else "ok")
    logger.info(
        "home_watch %s seen=%d new=%d drops=%d errors=%s",
        status,
        len(listings),
        len(new),
        len(drops),
        list(source_errors),
    )
    return HomeWatchResult(
        status, len(listings), len(new), len(drops), source_counts, source_errors
    )
