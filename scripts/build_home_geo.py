"""產生 ``config/home-geo.yaml``：買屋追蹤算「離捷運多遠、離河濱多遠」用的座標。

修修 2026-12-03：要在木柵一帶買獨棟／透天，條件是走路到得了捷運、靠近河濱。
物件座標來自 591 詳細頁 JSON-LD 與信義列表；這裡準備另一半——

- 捷運站：OpenStreetMap ``railway=station`` + ``station=subway|light_rail``
- 河道：OSM ``waterway=river`` 名為景美溪、新店溪的線段
- 河濱公園：OSM ``leisure=park`` 名稱含「河濱」的範圍（存邊界點）

資料都是 Overpass API 實際回傳的，不手打座標。範圍是文山區外擴一圈的方框；
要換區域就改 ``BBOX`` 重跑：

    python scripts/build_home_geo.py
"""

from __future__ import annotations

import sys
import time
from datetime import date
from pathlib import Path

import httpx
import yaml

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "config" / "home-geo.yaml"
OVERPASS = "https://overpass-api.de/api/interpreter"

# (south, west, north, east)：文山區＋周邊（景美、新店北端、大安南端、信義南端）。
BBOX = (24.95, 121.50, 25.04, 121.63)
RIVERS = ("景美溪", "新店溪")


def _query(q: str) -> dict:
    """Overpass 公用伺服器忙的時候會回 502/504，等一下重試。"""
    last: Exception | None = None
    for attempt in range(4):
        try:
            r = httpx.post(
                OVERPASS,
                data={"data": q},
                timeout=120,
                headers={"User-Agent": "nakama-home-geo/1.0"},
            )
            r.raise_for_status()
            return r.json()
        except httpx.HTTPError as exc:
            last = exc
            time.sleep(10 * (attempt + 1))
    assert last is not None
    raise last


def _bbox() -> str:
    return ",".join(str(x) for x in BBOX)


def fetch_stations() -> dict[str, list[float]]:
    q = f"""[out:json][timeout:60];
(
 node["railway"="station"]["station"="subway"]({_bbox()});
 node["railway"="station"]["station"="light_rail"]({_bbox()});
);
out body;"""
    out: dict[str, list[float]] = {}
    for e in _query(q)["elements"]:
        name = e.get("tags", {}).get("name")
        if name and name not in out:
            out[name] = [round(e["lat"], 6), round(e["lon"], 6)]
    return dict(sorted(out.items()))


def fetch_rivers_and_parks() -> tuple[dict[str, list[list[list[float]]]], dict[str, list]]:
    names = "|".join(RIVERS)
    q = f"""[out:json][timeout:90];
(
 way["waterway"="river"]["name"~"{names}"]({_bbox()});
 way["leisure"="park"]["name"~"河濱"]({_bbox()});
 relation["leisure"="park"]["name"~"河濱"]({_bbox()});
);
out geom;"""
    rivers: dict[str, list[list[list[float]]]] = {}
    parks: dict[str, list[list[float]]] = {}
    for e in _query(q)["elements"]:
        tags = e.get("tags", {})
        name = tags.get("name", "")
        if e["type"] == "way":
            pts = [[round(p["lat"], 6), round(p["lon"], 6)] for p in e.get("geometry", [])]
        else:  # relation：把 outer 成員的點攤平
            pts = [
                [round(p["lat"], 6), round(p["lon"], 6)]
                for m in e.get("members", [])
                for p in m.get("geometry", []) or []
            ]
        if not pts:
            continue
        if tags.get("waterway") == "river":
            rivers.setdefault(name, []).append(pts)
        else:
            parks.setdefault(name, []).extend(pts)
    return dict(sorted(rivers.items())), dict(sorted(parks.items()))


def main() -> int:
    stations = fetch_stations()
    rivers, parks = fetch_rivers_and_parks()
    if not stations or not rivers:
        print("Overpass 沒回資料，不覆寫", file=sys.stderr)
        return 1
    doc = {
        "source": "OpenStreetMap（Overpass API），© OpenStreetMap contributors",
        "fetched": date.today().isoformat(),
        "bbox": list(BBOX),
        "stations": stations,
        "rivers": rivers,
        "river_parks": parks,
    }
    header = (
        "# 由 scripts/build_home_geo.py 產生，別手改；換區域改 BBOX 重跑。\n"
        "# 買屋追蹤（agents/franky/jobs/home_watch.py）用來算離捷運站、河道、河濱公園的直線距離。\n"
    )
    OUT.write_text(
        header + yaml.safe_dump(doc, allow_unicode=True, sort_keys=False, default_flow_style=None),
        encoding="utf-8",
    )
    print(
        f"wrote {OUT.relative_to(ROOT)}: {len(stations)} stations, "
        f"{sum(len(v) for v in rivers.values())} river ways, {len(parks)} parks"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
