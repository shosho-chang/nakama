"""agents.franky.jobs.home_watch — 買屋追蹤（修修 2026-12-03）。

解析器的輸入是照 2026-12-03 實際回應的欄位與結構縮小的樣本，不連網。
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

from agents.franky.jobs import home_watch as hw

NOW = datetime(2026, 12, 3, 1, 0, tzinfo=timezone.utc)

# 木柵站、動物園站實際座標（config/home-geo.yaml / OSM）
MUZHA = (24.998246, 121.573183)
ZOO = (24.998317, 121.579448)

GEO = hw.Geo(
    stations={"木柵": MUZHA, "動物園": ZOO, "景美": (24.992712, 121.540706)},
    # 一段東西向的「景美溪」：緯度 25.0060
    rivers={"景美溪": (((25.0060, 121.560), (25.0060, 121.590)),)},
    parks={"道南河濱公園左岸": ((25.0058, 121.575),)},
)


NCCU = hw.WatchArea("政大一街一帶", (24.9866, 121.5860), 700, ("政大一街", "政大二街"))


def _criteria(**over) -> hw.HomeCriteria:
    base = dict(
        districts=("文山區",),
        shapes=("透天厝", "別墅"),
        price_min=3000,
        price_max=5000,
        watch_communities=("敦南山林",),
        watch_price_max=6500,
        watch_areas=(NCCU,),
        mrt_walk_m=800,
        river_near_m=600,
        focus_stations=("木柵", "動物園"),
        config_hash="test",
    )
    base.update(over)
    return hw.HomeCriteria(**base)


def _listing(**over) -> hw.HomeListing:
    base = dict(
        source="sinyi",
        listing_id="A1",
        title="木柵透天",
        url="https://www.sinyi.com.tw/buy/house/A1",
        district="文山區",
        price=4500,
        area=80.0,
        lat=25.0030,
        lng=121.5760,
        detail_checked=True,
    )
    base.update(over)
    return hw.HomeListing(**base)


# ---------------------------------------------------------------------------
# 條件、距離
# ---------------------------------------------------------------------------


def test_load_criteria_from_repo_config():
    c = hw.load_criteria()
    assert c.districts == ("文山區",)
    assert c.price_min == 3000 and c.price_max == 5000
    assert "敦南山林" in c.watch_communities
    assert c.fetch_price_max == c.watch_price_max
    assert len(c.config_hash) == 12


def test_repo_geo_has_real_stations_and_rivers():
    geo = hw.load_geo()
    assert "木柵" in geo.stations and "動物園" in geo.stations
    assert {"景美溪", "新店溪"} <= set(geo.rivers)
    assert any("河濱" in p for p in geo.parks)


def test_distance_muzha_to_zoo_station():
    # 兩站直線約 630m（經度差 0.00627°）
    assert 600 < hw.distance_m(MUZHA, ZOO) < 660


def test_nearest_station_and_river():
    at = (25.0030, 121.5760)
    name, d = hw.nearest_station(GEO, at)
    assert name in ("木柵", "動物園")
    river, rd = hw.nearest_river(GEO, at)
    assert river == "景美溪"
    assert 320 < rd < 350  # 緯度差 0.003° ≈ 332m


def test_walk_minutes():
    assert hw.walk_minutes(640) == 10  # 640 × 1.3 / 80 = 10.4


# ---------------------------------------------------------------------------
# 篩選、評估
# ---------------------------------------------------------------------------


def test_passes_budget_and_watch_over_budget():
    c = _criteria()
    assert hw.passes(_listing(price=4500), c)
    assert not hw.passes(_listing(price=2900), c)
    assert not hw.passes(_listing(price=5500), c)
    assert hw.passes(_listing(price=5788, community="敦南山林"), c)
    assert hw.passes(_listing(price=5788, title="敦南山林至高點別墅"), c)
    assert not hw.passes(_listing(price=7000, community="敦南山林"), c)
    assert not hw.passes(_listing(district="大安區"), c)


def test_assess_match_partial_far_check():
    c = _criteria()
    near = hw.assess(_listing(), c, GEO)
    assert near.tier == hw.TIER_MATCH
    assert any("木柵一帶" == ch.text for ch in near.chips)

    far_river = hw.assess(_listing(lat=24.9990, lng=121.5735), c, GEO)  # 木柵站旁、離河 ~780m
    assert far_river.tier == hw.TIER_PARTIAL

    far = hw.assess(_listing(lat=24.9800, lng=121.6100), c, GEO)
    assert far.tier == hw.TIER_FAR
    assert any(ch.tone == "bad" for ch in far.chips)

    none = hw.assess(_listing(lat=None, lng=None), c, GEO)
    assert none.tier == hw.TIER_CHECK


def test_assess_watch_over_budget_chip():
    a = hw.assess(_listing(price=5788, community="敦南山林"), _criteria(), GEO)
    assert a.tier == hw.TIER_WATCH
    texts = [ch.text for ch in a.chips]
    assert "關注社區：敦南山林" in texts
    assert "超預算 788 萬" in texts


def test_sort_key_orders_tiers_then_score_then_price():
    c = _criteria()
    items = [
        _listing(listing_id="far", lat=24.98, lng=121.61),
        _listing(listing_id="watch", community="敦南山林"),
        _listing(listing_id="m2", price=4900),
        _listing(listing_id="m1", price=4100),
    ]
    a = hw.assess_all(items, c, GEO)
    ordered = [it.listing_id for it in sorted(items, key=lambda i: hw.sort_key(i, a[i.key]))]
    assert ordered == ["watch", "m1", "m2", "far"]


def test_community_coord_fix_outlier_and_missing():
    base = dict(community="敦南山林", area=103.42)
    items = [
        _listing(listing_id="a", lat=25.0030, lng=121.5766, **base),
        _listing(listing_id="b", lat=25.0029, lng=121.5768, **base),
        _listing(listing_id="c", lat=25.0031, lng=121.5765, **base),
        _listing(listing_id="bad", lat=25.0400, lng=121.5766, **base),  # 4km 外
        _listing(listing_id="none", lat=None, lng=None, community="敦南山林-透天區"),
    ]
    fixes = hw.community_coord_fixes(items)
    assert set(fixes) == {"sinyi:bad", "sinyi:none"}
    assert fixes["sinyi:bad"].off_m > 3000
    assert fixes["sinyi:none"].off_m is None
    a = hw.assess_all(items, _criteria(), GEO)
    assert any("可能定位錯" in ch.text for ch in a["sinyi:bad"].chips)
    assert a["sinyi:none"].station_m is not None


def test_watch_guess_by_location():
    items = [
        _listing(listing_id="a", community="敦南山林", lat=25.0030, lng=121.5766),
        _listing(listing_id="b", community="敦南山林", lat=25.0029, lng=121.5768),
        _listing(listing_id="unnamed", title="捷運旁平地別墅", lat=25.00299, lng=121.57683),
        _listing(listing_id="other", community="金石山莊", lat=25.00299, lng=121.57683),
        _listing(listing_id="away", title="遠方透天", lat=24.9900, lng=121.5600),
    ]
    a = hw.assess_all(items, _criteria(), GEO)
    assert a["sinyi:unnamed"].tier == hw.TIER_WATCH
    assert any(ch.text.startswith("可能是敦南山林") for ch in a["sinyi:unnamed"].chips)
    assert a["sinyi:other"].tier != hw.TIER_WATCH  # 寫了別的社區名的不算
    assert a["sinyi:away"].tier != hw.TIER_WATCH


def test_watch_area_by_coords_and_keywords():
    """修修 2026-12-04：政大一街附近的獨棟、別墅也進優先追蹤（座標半徑內，或沒座標看地址）。"""
    c = _criteria()
    # 好房網 6899168 政大質感車庫美墅（2026-12-04 實際座標），離中心約 510m
    near = _listing(
        source="housefun",
        listing_id="6899168",
        title="政大質感車庫美墅 政大附中美墅",
        address="台北市文山區政大一街",
        lat=24.9851639872201,
        lng=121.581213129523,
    )
    a = hw.assess(near, c, GEO)
    assert a.tier == hw.TIER_WATCH
    assert "關注區域：政大一街一帶" in [ch.text for ch in a.chips]
    # 沒座標（591 列表）但地址寫政大二街 → 也算；超預算到 watch_price_max 也照列
    no_geo = _listing(source="591", listing_id="1", address="政大二街", lat=None, lng=None)
    assert hw.is_watched(no_geo, c) == "政大一街一帶"
    assert hw.passes(replace(no_geo, price=5800), c)
    # 標題寫「政大」但在木新路河堤（離中心 1.5km）→ 不算
    river = _listing(title="政大河堤漂亮美居", lat=24.9839531161, lng=121.570633021)
    assert hw.is_watched(river, c) is None
    # 有座標就以座標為準，地址關鍵字不再救
    assert hw.is_watched(replace(river, address="政大一街"), c) is None
    assert c.fetch_price_max == 6500


def test_unit_groups_merge_same_house_across_sites():
    items = [
        _listing(source="sinyi", listing_id="4928PQ", price=4600, area=103.42),
        _listing(source="hbhousing", listing_id="YS155064", price=4600, area=103.42, lat=25.00295),
        _listing(source="591", listing_id="9", price=4600, area=60.0),  # 坪數差太多
    ]
    g = hw.unit_groups(items)
    assert g["sinyi:4928PQ"] == g["hbhousing:YS155064"]
    assert g["591:9"] != g["sinyi:4928PQ"]


# ---------------------------------------------------------------------------
# 解析器
# ---------------------------------------------------------------------------


def _591_item(**over) -> dict:
    base = {
        "type": "2",
        "houseid": 21282952,
        "kind_name": "住宅",
        "shape_name": "透天厝",
        "section_name": "文山區",
        "title": "急售✨看得到貓纜✨文山區別墅",
        "room": "4房2廳4衛",
        "floor": "整棟/4F",
        "mainarea": 66.44,
        "photo_url": "https://img2.591.com.tw/house/2024/01/13/1.jpg!400x300.jpg",
        "area": 103.42,
        "houseage": 34,
        "address": "木柵路四段159巷",
        "price": 4600,
        "community_name": "敦南山林-透天區",
    }
    base.update(over)
    return base


def test_parse_591_sale_item():
    it = hw.parse_591_sale_item(_591_item())
    assert it is not None
    assert it.key == "591:21282952"
    assert it.url == "https://sale.591.com.tw/home/house/detail/2/21282952.html"
    assert (it.price, it.area, it.main_area, it.age) == (4600, 103.42, 66.44, 34)
    assert it.community == "敦南山林-透天區"
    assert it.photos == ("https://img2.591.com.tw/house/2024/01/13/1.jpg",)
    assert hw.community_name(it) == "敦南山林"


def test_parse_591_sale_skips_newhouse_ads():
    assert hw.parse_591_sale_item({"is_newhouse": 1, "houseid": 139452, "title": "齊興_緻"}) is None


def test_drop_591_decoys_keeps_smallest_id():
    real = hw.parse_591_sale_item(_591_item(houseid=20913328, title="環境清幽，社區寧靜"))
    decoy = hw.parse_591_sale_item(_591_item(houseid=25632759, title="環境清幽，社區寧靜"))
    other = hw.parse_591_sale_item(_591_item(houseid=21000000, title="別的物件"))
    kept = {it.listing_id for it in hw.drop_591_decoys([decoy, real, other])}
    assert kept == {"20913328", "21000000"}


def test_parse_591_sale_geo():
    html = (
        '<script type="application/ld+json">{"address":{"streetAddress":"木柵路四段159巷"},'
        '"geo":{"@type":"GeoCoordinates","latitude":25.000714,"longitude":121.575185}}</script>'
    )
    assert hw.parse_591_sale_geo(html) == (25.000714, 121.575185)
    assert hw.parse_591_sale_geo("<html></html>") is None


def test_parse_sinyi_buy_page():
    data = {
        "props": {
            "initialReduxState": {
                "buyReducer": {
                    "totalCnt": 27,
                    "list": [
                        {
                            "houseNo": "4928PQ",
                            "name": "空屋！山巒遠景車庫別墅",
                            "latitude": 25.002897,
                            "longitude": 121.576625,
                            "image": ["https://res.sinyi.com.tw/buy/4928PQ/smallimg/A.JPG"],
                            "largeImage": "https://res.sinyi.com.tw/buy/4928PQ/bigimg/A.JPG",
                            "commName": "敦南山林",
                            "address": "台北市文山區木柵路四段",
                            "age": "34.4年",
                            "priceFirst": 4800,
                            "totalPrice": 4600,
                            "areaBuilding": 103.42,
                            "areaLand": 66.67,
                            "layout": "4房2廳4衛",
                            "floor": "B1-4",
                            "totalfloor": "4",
                        }
                    ],
                }
            }
        }
    }
    html = f'<script id="__NEXT_DATA__" type="application/json">{json.dumps(data)}</script>'
    total, items = hw.parse_sinyi_buy_page(html)
    assert total == 27
    it = items[0]
    assert it.url == "https://www.sinyi.com.tw/buy/house/4928PQ"
    assert (it.price, it.list_price, it.land_area, it.age) == (4600, 4800, 66.67, 34.4)
    assert it.district == "文山區" and it.community == "敦南山林"
    assert it.coords == (25.002897, 121.576625)
    assert it.floors == "B1-4/4F"


def test_sinyi_buy_url():
    url = hw.sinyi_buy_url(_criteria(), 2)
    assert url == (
        "https://www.sinyi.com.tw/buy/list/3000-6500-price/townhouse-villa-type/"
        "Taipei-city/116-zip/default-desc/2"
    )


def test_devalue_hydrate_and_hbhousing_page():
    # __NUXT_DATA__ devalue：整數是索引；["ShallowReactive", i] 是包裝
    arr = [
        ["ShallowReactive", 1],
        {"data": 2},
        ["ShallowReactive", 3],
        {"$fkey": 4},
        {"cnts": 5, "buyHouseListDatas": 6},
        18,
        [7],
        {
            "sn": 8,
            "objName": 9,
            "price": 10,
            "originalPrice": -1,
            "area": 11,
            "doorplate": 12,
            "style": 13,
            "lat": 14,
            "lon": 15,
            "photo1": 16,
            "landArea": 17,
        },
        "YS155064",
        "敦南山林景觀別墅",
        4600,
        103.42,
        "文山區木柵路四段",
        "透天",
        25.0028948686,
        121.576620377,
        "https://img.hbhousing.com.tw/pictures/A824%2fA824YS155064a.jpg?1796266692",
        66.67,
    ]
    html = f'<script type="application/json" id="__NUXT_DATA__">{json.dumps(arr)}</script>'
    total, items = hw.parse_hbhousing_page(html)
    assert total == 18
    it = items[0]
    assert it.url == "https://www.hbhousing.com.tw/detail?sn=YS155064"
    assert (it.price, it.area, it.land_area, it.district, it.shape) == (
        4600,
        103.42,
        66.67,
        "文山區",
        "透天",
    )
    assert it.list_price is None
    assert it.coords == (25.0028948686, 121.576620377)


def test_hbhousing_url_paging():
    assert hw.hbhousing_url(_criteria()).endswith("/116/villa-style/3000-6500-price")
    assert hw.hbhousing_url(_criteria(), 2).endswith("/3000-6500-price/2-page")


HOUSEFUN_CARD = """
<div class="m-list-tab">全部 <i class="count">(24)</i></div>
<section class="m-list-obj">
  <a href="/buy/house/5953299" class="m-list-figure"><figure><img src="https://cloudfps.hfcdn.com/v1/image/?key=x&amp;width=600"></figure></a>
  <div class="m-list-data">
    <div class="casename"><a href="/buy/house/5953299">捷運旁平地別墅｜信義區車程8分鐘</a></div>
    <div class="address-map"><address class="address">台北市文山區木柵路四段</address>
      <a href="javascript:;" data-id="5953299" data-latitude="25.0029866913869" data-longitude="121.576832126389">看地圖</a></div>
    <div class="ping-pattern"><span class="ping-number"><em class="number">93</em><em class="postfix">坪</em></span>
      <em class="pattern">4房3廳4衛</em><span class="floor">1~5/5<em class="postfix">樓</em></span></div>
    <div class="info"><span class="broker"><em class="brand">永慶房屋(股)公司</em></span></div>
  </div>
  <div class="price">
    <span class="original-price"><em class="percent">8.2%</em><del><em class="number">4,988</em><em class="postfix">萬</em></del></span>
    <a class="discount-price" href="/buy/house/5953299"><em class="number">4,580</em><em class="postfix">萬</em></a>
  </div>
</section>
"""  # noqa: E501


def test_parse_housefun_buy_page():
    total, items = hw.parse_housefun_buy_page(HOUSEFUN_CARD)
    assert total == 24
    it = items[0]
    assert it.url == "https://buy.housefun.com.tw/buy/house/5953299"
    assert (it.price, it.list_price, it.area) == (4580, 4988, 93.0)
    assert it.brand == "永慶房屋"
    assert it.district == "文山區"
    assert it.floors == "1~5/5樓"
    assert it.coords == (25.0029866913869, 121.576832126389)
    assert hw.listing_facts(it)[0] == "好房網（永慶房屋）"


def test_fetch_housefun_buy_raises_on_waf_challenge():
    """VPS 機房 IP 被 AWS WAF 擋時回 202 空 body——要報錯，不是默默當 0 筆。"""
    crit = hw.load_criteria()
    url = hw.housefun_buy_url(crit, crit.districts[0], 1)
    with pytest.raises(hw.BotChallengeError, match="好房網"):
        hw.fetch_housefun_buy(_FakeHttp({url: (202, "")}), crit)


def test_fetch_housefun_buy_ok_page():
    crit = hw.load_criteria()
    url = hw.housefun_buy_url(crit, crit.districts[0], 1)
    got = hw.fetch_housefun_buy(_FakeHttp({url: (200, HOUSEFUN_CARD)}), crit)
    assert [i.listing_id for i in got] == ["5953299"]


def test_run_once_routes_housefun_through_proxy(tmp_path, monkeypatch):
    """設了 HOME_WATCH_HOUSEFUN_PROXY → 只有好房網拿到走代理的連線，其他站照直連。"""
    monkeypatch.setenv("HOME_WATCH_HOUSEFUN_PROXY", "socks5://127.0.0.1:1080")
    made: list[object] = []

    class _Rec:
        def __init__(self, proxy):
            self.proxy = proxy
            made.append(self)

        def close(self):
            pass

    monkeypatch.setattr(hw, "_make_http", lambda proxy=None: _Rec(proxy))
    got: dict[str, object] = {}

    def grab(name):
        def _f(http, crit):
            got[name] = http.proxy
            return []

        return _f

    hw.run_once(
        db_path=tmp_path / "h.db",
        fetchers={"sinyi": grab("sinyi"), "housefun": grab("housefun")},
        now=NOW,
    )
    assert got == {"sinyi": None, "housefun": "socks5://127.0.0.1:1080"}


def test_source_proxy_unset_means_direct(monkeypatch):
    monkeypatch.delenv("HOME_WATCH_HOUSEFUN_PROXY", raising=False)
    assert hw.source_proxy("housefun") is None
    assert hw.source_proxy("sinyi") is None


def test_parse_cthouse():
    payload = {
        "total": 4,
        "totalpage": 1,
        "houses": [
            {
                "id": 2143127,
                "url": "/house/2143127.html",
                "case_name": "A18-1興隆國小稀有透天",
                "sell_price": "3380",
                "house_area": 51.79,
                "main_build": 18.33,
                "land_area": 24.42,
                "house_type_class": 5,
                "address": "臺北市文山區福興路",
                "latitude": 25.0036609582,
                "longitude": 121.551696179,
                "s_imgs": ["https://media.cthouse.com.tw/photo/x-1s_new.jpg"],
            }
        ],
    }
    pages, items = hw.parse_cthouse(payload)
    assert pages == 1
    it = items[0]
    assert it.url == "https://buy.cthouse.com.tw/house/2143127.html"
    assert (it.price, it.area, it.shape, it.district) == (3380, 51.79, "透天", "文山區")


def test_parse_etwarm():
    payload = {
        "last_page": 1,
        "data": [
            {
                "編號": "649087",
                "物件類別": "透天",
                "案名": "萬芳捷運透天店面",
                "建物坪數": 15.4003,
                "鄉鎮市區": "文山區",
                "地址": "台北市文山區興隆路三段",
                "土地坪數": "17.545000",
                "刊登售價": "4100.0000",
                "屋齡": "",
                "格局": ["開放空間"],
                "多媒體": {"照片": ["https://img.etwarm.com.tw/A0764/available/a.jpg?2026"]},
            }
        ],
    }
    pages, items = hw.parse_etwarm(payload)
    it = items[0]
    assert pages == 1
    assert (it.price, it.district, it.age, it.coords) == (4100, "文山區", None, None)
    assert it.photos == ("https://img.etwarm.com.tw/A0764/available/a.jpg",)
    assert it.url == "https://www.etwarm.com.tw/houses/buy/649087"


# ---------------------------------------------------------------------------
# 591 補座標
# ---------------------------------------------------------------------------


class _FakeHttp:
    def __init__(self, responses: dict[str, tuple[int, str]]):
        self.responses = responses
        self.calls: list[str] = []

    def request(self, method: str, url: str, **kw):
        self.calls.append(url)
        status, text = self.responses[url]
        req = httpx.Request(method, url)
        resp = httpx.Response(status, text=text, request=req)
        if status >= 400:
            raise httpx.HTTPStatusError(f"HTTP {status}", request=req, response=resp)
        return resp

    def close(self):
        pass


def _591(lid: str, **over) -> hw.HomeListing:
    return _listing(
        source="591",
        listing_id=lid,
        url=f"https://sale.591.com.tw/home/house/detail/2/{lid}.html",
        lat=None,
        lng=None,
        detail_checked=False,
        **over,
    )


GEO_HTML = '"geo":{"@type":"GeoCoordinates","latitude":25.0007,"longitude":121.5751}'


def test_enrich_591_geo_fetches_once_drops_404_stops_on_429():
    a, gone, limited, later = _591("1"), _591("25633235"), _591("3"), _591("4")
    http = _FakeHttp(
        {
            a.url: (200, GEO_HTML),
            gone.url: (404, ""),
            limited.url: (429, ""),
            later.url: (200, GEO_HTML),
        }
    )
    out = hw._enrich_591_geo(http, [a, gone, limited, later], {}, sleep=lambda s: None)
    keys = [it.key for it in out]
    assert "591:25633235" not in keys  # 404 → 假編號／下架，不列
    assert out[0].coords == (25.0007, 121.5751) and out[0].detail_checked
    assert later.url not in http.calls  # 429 之後這輪不再抓
    assert not next(it for it in out if it.listing_id == "4").detail_checked


# ---------------------------------------------------------------------------
# run_once／Bridge 讀寫
# ---------------------------------------------------------------------------


class _Slack:
    def __init__(self):
        self.posts: list[tuple[str, str]] = []

    def post_plain(self, text: str, *, context: str = "plain"):
        self.posts.append((context, text))


def _write_config(tmp_path: Path) -> tuple[Path, Path]:
    cfg = tmp_path / "home-watch.yaml"
    cfg.write_text(
        "districts: [文山區]\nshapes: [透天厝, 別墅]\nprice: {min: 3000, max: 5000}\n"
        "watch_communities: [敦南山林]\nwatch_price_max: 6500\nmrt_walk_m: 800\n"
        "river_near_m: 600\nfocus_stations: [木柵, 動物園]\n",
        encoding="utf-8",
    )
    geo = tmp_path / "home-geo.yaml"
    geo.write_text(
        "stations: {木柵: [24.998246, 121.573183], 動物園: [24.998317, 121.579448]}\n"
        "rivers: {景美溪: [[[25.006, 121.56], [25.006, 121.59]]]}\n"
        "river_parks: {道南河濱公園左岸: [[25.0058, 121.575]]}\n",
        encoding="utf-8",
    )
    return cfg, geo


def test_run_once_baseline_then_new_and_drop(tmp_path: Path):
    cfg, geo = _write_config(tmp_path)
    db = tmp_path / "home.db"
    state = {"items": [_listing(listing_id="A1", community="敦南山林")]}
    fetchers = {"sinyi": lambda h, c: list(state["items"])}
    slack = _Slack()
    kw = dict(db_path=db, config_path=cfg, geo_path=geo, fetchers=fetchers, http=object())

    r1 = hw.run_once(slack_bot=slack, now=NOW, **kw)
    assert r1.status == "baseline"
    assert slack.posts[-1][0] == "home_watch_baseline"
    assert "敦南山林" in slack.posts[-1][1]

    state["items"] = [
        _listing(listing_id="A1", community="敦南山林", price=4400),  # 降價
        _listing(listing_id="B2", title="景美溪旁透天", lat=25.0050, lng=121.5740),
        _listing(listing_id="C3", price=9000),  # 超預算、非關注 → 不列
    ]
    r2 = hw.run_once(slack_bot=slack, now=NOW + timedelta(hours=12), **kw)
    assert (r2.status, r2.new, r2.price_drops) == ("notified", 1, 1)
    msg = slack.posts[-1][1]
    assert "1 筆新物件" in msg and "景美溪旁透天" in msg
    assert "1 筆降價" in msg and "~4,500~ → 4,400 萬" in msg

    crit = hw.load_criteria(cfg)
    board = hw.load_board(db, crit, hw.load_geo(geo), now=NOW + timedelta(hours=13))
    assert board is not None
    by_id = {i.listing.listing_id: i for i in board.items}
    assert set(by_id) == {"A1", "B2"}
    assert by_id["A1"].prev_price == 4500
    assert by_id["B2"].is_new and not by_id["A1"].is_new


def test_run_once_source_error_counted(tmp_path: Path):
    cfg, geo = _write_config(tmp_path)

    def boom(h, c):
        raise RuntimeError("down")

    r = hw.run_once(
        db_path=tmp_path / "h.db",
        config_path=cfg,
        geo_path=geo,
        fetchers={"sinyi": boom},
        http=object(),
        now=NOW,
    )
    assert r.status == "error"
    assert "sinyi" in r.source_errors


def test_set_feedback_roundtrip(tmp_path: Path):
    cfg, geo = _write_config(tmp_path)
    db = tmp_path / "h.db"
    hw.run_once(
        db_path=db,
        config_path=cfg,
        geo_path=geo,
        fetchers={"sinyi": lambda h, c: [_listing()]},
        http=object(),
        now=NOW,
    )
    hw.set_feedback(db, "sinyi:A1", "interested", "想去看", now=NOW)
    board = hw.load_board(db, hw.load_criteria(cfg), hw.load_geo(geo), now=NOW)
    assert board.items[0].verdict == "interested" and board.items[0].reason == "想去看"
    hw.set_feedback(db, ["sinyi:A1"], None)
    board = hw.load_board(db, hw.load_criteria(cfg), hw.load_geo(geo), now=NOW)
    assert board.items[0].verdict is None
    with pytest.raises(ValueError):
        hw.set_feedback(db, "sinyi:A1", "maybe")
