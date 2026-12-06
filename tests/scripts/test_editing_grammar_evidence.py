"""跨片比對的證據等級（`xep_compare.py`）與對齊的隨機基準（`align_baseline.py`）——只用合成資料。

規則寫在 `.claude/skills/editing-grammar/references/evidence.md` 一、二、三節，這裡驗程式照做了沒：
一個數字的三種狀態（數值／0／null）、照指標種類用原單位判容許差、最低事件數、貼線、`without`、寫成界線；
以及「整串切點一起平移」的隨機基準。不呼叫 ffmpeg、不讀影片；有一段拿 repo 裡的 DOAC 統計檔做回歸。
"""

from __future__ import annotations

import importlib.util
import json
import random
import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
_DIR = _REPO_ROOT / "scripts" / "editing_grammar" / "podcast_reference"
_DATA = _REPO_ROOT / "docs" / "research" / "editing-grammar" / "data"


def _load(name: str):
    """照 `python -I <script>` 的方式載入（腳本自己把所在目錄塞進 sys.path），載完還原。"""
    saved = list(sys.path)
    try:
        spec = importlib.util.spec_from_file_location(
            f"editing_grammar_{name}_under_test", _DIR / f"{name}.py"
        )
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod
        spec.loader.exec_module(mod)
        return mod
    finally:
        sys.path[:] = saved


xc = _load("xep_compare")
find_segments = _load("find_segments")
micro_prep = _load("micro_prep")

LABELS = "abcdefgh"


def _ev(kind, vals, events=None, **rules):
    """一個指標的 evidence：各集依序叫 a、b、c…；events 不給就是「統計檔裡沒有事件數」。"""
    values = dict(zip(LABELS, vals))
    counts = None if events is None else dict(zip(LABELS, events))
    return xc.evidence(kind, values, counts, xc.default_rules(**rules))


# ---------------------------------------------------------------- 各種類的 constant／varies／貼線


def test_default_tolerances_are_the_ones_in_the_spec():
    assert xc.TOLERANCE_VERSION == "2026-12-06"
    assert (xc.TOL_RATIO, xc.TOL_SHARE, xc.TOL_FRAMES, xc.TOL_DB) == (1.3, 0.10, 3, 3.0)
    assert (xc.MIN_EVENTS, xc.MIN_EVENTS_SHARE) == (20, 30)
    assert xc.BORDERLINE == (0.8, 1.2)
    assert xc.default_rules()["fps"] is None
    with pytest.raises(KeyError):
        xc.default_rules(const_spread=0.25)


@pytest.mark.parametrize("kind", ["duration", "rate"])
def test_ratio_kinds(kind):
    same = _ev(kind, [5.0, 5.5, 6.0], [300, 300, 300])  # 6.0 / 5.0 = 1.2
    assert (same["tier"], same["spread_basis"], same["kind"]) == ("constant", "ratio", kind)
    assert (same["spread"], same["tolerance"], same["borderline"]) == (1.2, 1.3, False)
    assert same["n"] == 3 and same["min_events_checked"] is True

    apart = _ev(kind, [5.0, 8.0, 6.0], [300, 300, 300])  # 1.6
    assert (apart["tier"], apart["spread"], apart["borderline"]) == ("varies", 1.6, False)

    # 貼線：(最大÷最小 − 1) 落在 (容許差 − 1) 的 0.8–1.2 倍，照 varies
    for top, ratio in ((6.4, 1.28), (6.6, 1.32), (6.2, 1.24), (6.8, 1.36)):
        ev = _ev(kind, [5.0, top, 5.5], [300, 300, 300])
        assert (ev["tier"], ev["spread"], ev["borderline"]) == ("varies", ratio, True)
    assert _ev(kind, [5.0, 6.15, 5.5], [300, 300, 300])["tier"] == "constant"  # 0.77 倍
    far = _ev(kind, [5.0, 6.85, 5.5], [300, 300, 300])  # 1.23 倍：超出，但不算貼線
    assert (far["tier"], far["borderline"]) == ("varies", False)


def test_ratio_with_zeros():
    none_anywhere = _ev("rate", [0.0, 0.0, 0.0, 0.0], [0, 0, 0, 0])
    assert none_anywhere["tier"] == "constant" and none_anywhere["n"] == 4
    assert none_anywhere["spread"] is None and none_anywhere["excluded_low_events"] == []
    mixed = _ev("rate", [0.0, 0.5, 0.7], [0, 40, 60])
    assert (mixed["tier"], mixed["spread"], mixed["borderline"]) == ("varies", None, False)
    assert mixed["n"] == 3


def test_share_kind():
    same = _ev("share", [0.50, 0.55, 0.57], [200, 200, 200])
    assert (same["tier"], same["spread_basis"]) == ("constant", "abs_share")
    assert (same["spread"], same["tolerance"], same["borderline"]) == (0.07, 0.1, False)
    apart = _ev("share", [0.5, 0.7, 0.6], [200, 200, 200])
    assert (apart["tier"], apart["spread"], apart["borderline"]) == ("varies", 0.2, False)
    for top in (0.58, 0.59, 0.61, 0.62):  # 差 8、9、11、12 個百分點：貼線，兩端都算
        ev = _ev("share", [0.50, top, 0.55], [200, 200, 200])
        assert (ev["tier"], ev["borderline"]) == ("varies", True), top
    assert _ev("share", [0.50, 0.57, 0.55], [200, 200, 200])["tier"] == "constant"
    assert _ev("share", [0.50, 0.63, 0.55], [200, 200, 200])["borderline"] is False
    # DOAC 純棚內時間佔比：0.907 − 0.827 剛好 0.08，浮點誤差不可以讓它掉到帶子外面
    plain = _ev("share", [0.8865, 0.907, 0.8967, 0.827], ["time_share"] * 4)
    assert (plain["tier"], plain["spread"], plain["borderline"]) == ("varies", 0.08, True)


def test_offset_kind_uses_frames_at_the_given_frame_rate():
    same = _ev("offset", [-0.20, -0.22, -0.15], [200, 200, 200], fps=24)
    assert (same["tier"], same["spread_basis"]) == ("constant", "abs_frames")
    assert (same["spread"], same["tolerance"]) == (0.07, 0.125)  # 3 格 ÷ 24
    apart = _ev("offset", [-0.3, 0.0, -0.1], [200, 200, 200], fps=24)
    assert (apart["tier"], apart["borderline"]) == ("varies", False)
    # DOAC 換人切點的各集中位數：差 0.12 秒、容許差 0.125 秒，貼線；拿掉第三集就一致
    doac = _ev("offset", [-0.22, -0.22, -0.10, -0.15], [200, 230, 190, 220], fps=24)
    assert (doac["tier"], doac["spread"], doac["borderline"]) == ("varies", 0.12, True)
    assert doac["without"] == ["c"]
    # 同一組數字，幀率不同容許差就不同：30 fps 是 0.1 秒（0.12 是 1.2 倍，貼線），12 fps 是 0.25 秒
    assert _ev("offset", [-0.22, -0.10, -0.15], [200] * 3, fps=30)["tolerance"] == 0.1
    assert _ev("offset", [-0.22, -0.10, -0.15], [200] * 3, fps=30)["borderline"] is True
    assert _ev("offset", [-0.22, -0.10, -0.15], [200] * 3, fps=12)["tier"] == "constant"
    more_frames = _ev("offset", [-0.3, 0.0, -0.1], [200] * 3, fps=24, tol_frames=12)
    assert (more_frames["tier"], more_frames["tolerance"]) == ("constant", 0.5)


def test_offset_without_fps_is_not_rated():
    ev = _ev("offset", [-0.20, -0.22, -0.15], [200, 200, 200])
    assert ev["tier"] is None and ev["spread_basis"] == "abs_frames_needs_fps"
    assert ev["kind"] == "offset" and ev["n"] == 3
    assert ev["spread"] is None and ev["tolerance"] is None and ev["borderline"] is False


def test_level_kind():
    same = _ev("level", [-14.0, -15.0, -16.0])
    assert (same["tier"], same["spread_basis"]) == ("constant", "abs_db")
    assert (same["spread"], same["tolerance"]) == (2.0, 3.0)
    assert _ev("level", [-14.0, -18.5, -16.0])["tier"] == "varies"
    near = _ev("level", [-14.0, -16.9, -15.0])
    assert (near["tier"], near["borderline"]) == ("varies", True)


def test_count_kind_has_to_be_equal():
    same = _ev("count", [2, 2, 2])
    assert (same["tier"], same["spread_basis"]) == ("constant", "exact")
    assert (same["spread"], same["borderline"]) == (0, False)
    assert _ev("count", [2, 3, 2])["tier"] == "varies"
    assert _ev("count", [0, 0, 0], [0, 0, 0])["tier"] == "constant"  # 都沒有也是一致


# ---------------------------------------------------------------- 數值、0、null


def test_zero_counts_as_an_episode_and_null_does_not():
    ev = _ev("rate", [0.0, None, 0.0, 0.0], [0, None, 0, 0])
    assert (ev["tier"], ev["n"], ev["not_measured"]) == ("constant", 3, ["b"])
    nothing = _ev("rate", [None, None], [None, None])
    assert (nothing["tier"], nothing["n"], nothing["not_measured"]) == (None, 0, ["a", "b"])
    one = _ev("offset", [-0.41, None, None, None], [40, None, None, None], fps=24)
    assert (one["tier"], one["n"], one["not_measured"]) == ("single", 1, ["b", "c", "d"])
    assert one["spread"] is None and one["tolerance"] == 0.125
    two = _ev("duration", [5.0, None, 5.0], [300, None, 300])
    assert (two["tier"], two["n"]) == ("pair", 2)  # 兩集一樣也不叫 constant
    assert two["spread"] == 1.0
    assert _ev("share", [True, 0.5, 0.5], [99, 99, 99])["not_measured"] == ["a"]  # 布林不是數值


def test_tier_follows_the_number_of_qualified_episodes():
    assert _ev("duration", [5.0], [300])["tier"] == "single"
    assert _ev("duration", [5.0, 5.1], [300, 300])["tier"] == "pair"
    assert _ev("duration", [5.0, 9.0], [300, 300])["tier"] == "pair"
    assert _ev("duration", [5.0, 5.1, 5.2], [300, 300, 300])["tier"] == "constant"


# ---------------------------------------------------------------- 最低事件數


def test_episodes_below_the_minimum_do_not_count():
    ev = _ev("duration", [5.0, 5.1, 5.2, 9.0], [19, 20, 25, 30])
    assert ev["excluded_low_events"] == ["a"] and ev["n"] == 3
    assert ev["tier"] == "varies" and ev["n_events"] == {"a": 19, "b": 20, "c": 25, "d": 30}
    share = _ev("share", [0.50, 0.52, 0.51], [29, 30, 31])  # 比例類的下限是 30
    assert share["excluded_low_events"] == ["a"] and (share["tier"], share["n"]) == ("pair", 2)
    assert _ev("duration", [5.0, 5.1, 5.2], [29, 30, 31])["n"] == 3  # 一般指標 20 就夠
    loose = _ev("share", [0.50, 0.52, 0.51], [29, 30, 31], min_events_share=10)
    assert (loose["tier"], loose["n"], loose["excluded_low_events"]) == ("constant", 3, [])


def test_no_qualified_episode_is_insufficient():
    ev = _ev("share", [0.5, 0.6, 0.7], [3, 8, 29])
    assert (ev["tier"], ev["n"]) == ("insufficient", 0)
    assert ev["excluded_low_events"] == ["a", "b", "c"] and ev["not_measured"] == []
    assert ev["spread"] is None and ev["tolerance"] is None


def test_a_rate_of_zero_qualifies_without_events():
    # DOAC 的 SPLIT_GRAPHIC：三集各只有幾次（不到 20），一集是 0。0 是「量了、沒有」，算一集。
    ev = _ev("rate", [0.112, 0.063, 0.0, 0.138], [13, 7, 0, 12])
    assert (ev["tier"], ev["n"], ev["excluded_low_events"]) == ("single", 1, ["a", "b", "d"])
    # 比例的 0 要有分母才算量到
    assert _ev("share", [0.0, 0.0, 0.0], [0, 0, 0])["tier"] == "insufficient"


def test_time_shares_are_exempt_and_missing_counts_are_reported():
    ev = _ev("share", [0.19, 0.17, 0.18], ["time_share"] * 3)
    assert (ev["tier"], ev["n"], ev["min_events_checked"]) == ("constant", 3, True)
    assert ev["n_events"] == {"a": "time_share", "b": "time_share", "c": "time_share"}
    unchecked = _ev("duration", [104.5, 102.3, 121.0])  # 統計檔裡沒有事件數
    assert (unchecked["tier"], unchecked["n"]) == ("constant", 3)
    assert unchecked["min_events_checked"] is False
    assert unchecked["n_events"] == {"a": None, "b": None, "c": None}
    partly = _ev("duration", [5.0, 5.1, 5.2], [300, None, 300])
    assert partly["n"] == 3 and partly["min_events_checked"] is False


# ---------------------------------------------------------------- without、寫成界線


def test_without_lists_each_episode_whose_removal_restores_agreement():
    ev = _ev("duration", [5.0, 5.2, 5.1, 9.0], [300] * 4)
    assert (ev["tier"], ev["without"]) == ("varies", ["d"])
    two_ways = _ev("share", [0.40, 0.45, 0.47, 0.52], [200] * 4)  # 拿掉頭或尾都剩 7 個百分點
    assert (two_ways["tier"], two_ways["without"]) == ("varies", ["a", "d"])
    no_single_fix = _ev("share", [0.40, 0.42, 0.70, 0.72], [200] * 4)
    assert (no_single_fix["tier"], no_single_fix["without"]) == ("varies", [])
    # 拿掉之後還貼線的不算
    still_near = _ev("share", [0.40, 0.49, 0.50, 0.70], [200] * 4)
    assert still_near["without"] == []
    assert _ev("duration", [5.0, 5.2, 9.0], [300] * 3)["without"] == []  # 要四集以上
    assert _ev("duration", [5.0, 5.2, 5.1, 5.3], [300] * 4)["without"] == []  # 本來就一致
    # 不夠格的那一集不在名單裡，也不算進「四集」
    assert _ev("duration", [5.0, 5.2, 5.1, 9.0], [300, 300, 300, 5])["without"] == []


def test_shares_near_zero_or_one_are_a_bound_not_a_constant():
    # 十個百分點的容許差在 0 或 1 附近沒有意義：0.4% 與 3.4% 也「差不到十個百分點」
    low = _ev("share", [0.004, 0.0045, 0.0255, 0.0342], ["time_share"] * 4)
    assert (low["tier"], low["bound"]) == ("bound", {"max": 0.0342})
    high = _ev("share", [0.961, 0.996, 0.989, 0.996], [204, 236, 190, 228])
    assert (high["tier"], high["bound"]) == ("bound", {"min": 0.961})
    # 看中位數：有一集略高於 0.10 也一樣
    side = _ev("share", [0.1042, 0.0297, 0.1015, 0.0716], ["time_share"] * 4)
    assert (side["tier"], side["bound"], side["extreme_share"]) == ("bound", {"max": 0.1042}, False)
    # 中段的比例照常
    mid = _ev("share", [0.19, 0.17, 0.18, 0.20], ["time_share"] * 4)
    assert (mid["tier"], mid["bound"]) == ("constant", None)
    # 超出容許差的仍是 varies；兩集以下不給 bound；別的種類不給
    assert _ev("share", [0.01, 0.02, 0.30], ["time_share"] * 3)["tier"] == "varies"
    assert _ev("share", [0.01, 0.02], ["time_share"] * 2)["tier"] == "pair"
    assert _ev("rate", [0.01, 0.01, 0.01], [40, 40, 40])["tier"] == "constant"


def test_extreme_shares_are_flagged():
    high = _ev("share", [0.961, 0.996, 0.989, 0.996], [204, 236, 190, 228])
    assert (high["tier"], high["extreme_share"]) == ("bound", True)
    assert _ev("share", [0.02, 0.05, 0.10], ["time_share"] * 3)["extreme_share"] is True
    assert _ev("share", [0.85, 0.95, 0.99], [200] * 3)["extreme_share"] is False
    assert _ev("share", [0.05, 0.5, 0.95], [200] * 3)["extreme_share"] is False
    assert _ev("rate", [0.01, 0.01, 0.01], [40, 40, 40])["extreme_share"] is False  # 只看比例類
    assert _ev("share", [0.95, 0.5, 0.97], [200, 3, 200])["extreme_share"] is True  # 只看夠格的


# ---------------------------------------------------------------- 登記表、改名


def test_unregistered_metric_is_not_rated():
    ev = xc.evidence(None, {"a": 1.0, "b": 1.0, "c": None})
    assert (ev["kind"], ev["tier"], ev["spread_basis"]) == (None, None, "kind_not_registered")
    assert ev["n"] == 2 and ev["not_measured"] == ["c"]
    assert xc.evidence("made_up", {"a": 1.0})["spread_basis"] == "kind_not_registered"


def test_every_emitted_metric_is_registered():
    emitted = xc.metrics({}, {})
    assert list(emitted) == list(xc.REGISTRY)
    assert len(emitted) == 44
    # 兩個統計檔都是空的：全部是「沒量」，沒有編出來的 0
    assert all(v is None for v in emitted.values())
    assert {kind for kind, _ in xc.REGISTRY.values()} <= set(xc.KINDS)
    assert set(xc.event_counts({}, {})) == set(xc.REGISTRY)
    for name, (kind, events) in xc.REGISTRY.items():
        assert events is None or events == xc.TIME_SHARE or callable(events), name
        if events == xc.TIME_SHARE:
            assert kind == "share", name


def test_aliases_point_from_the_old_names_to_registered_names():
    assert len(xc.ALIASES) == 9
    for old, new in xc.ALIASES.items():
        assert old not in xc.REGISTRY and new in xc.REGISTRY
    assert xc.ALIASES["spk_change_share_with_cut"] == "spk_change_share_with_cut_m3_p6s"
    assert xc.ALIASES["reaction_shots_per_min"] == "reaction_shots_per_main_min"
    old = "host_reaction_while_guest_per_min"
    assert xc.ALIASES[old] == "host_reaction_while_guest_per_main_min"
    assert xc.ALIASES["graphic_events_per_min"] == "graphic_events_per_main_min"
    for layout in xc.LAYOUTS:
        assert xc.ALIASES[f"events_per_min_{layout}"] == f"events_per_main_min_{layout}"


def test_readme_documents_the_flags_and_the_renames():
    readme = (_DIR / "README.md").read_text(encoding="utf-8")
    for flag in xc.FLAGS:
        assert f"`{flag}" in readme, flag
    for old, new in xc.ALIASES.items():
        if old.startswith("events_per_min_"):
            continue
        assert f"`{old}`" in readme and f"`{new}`" in readme, old
    assert "`events_per_min_<版面>`" in readme and "`events_per_main_min_<版面>`" in readme
    assert "references/evidence.md" in readme
    assert "`align_baseline.py" in readme and "--with-context" in readme
    assert "[--const-spread" not in readme and "iqr" not in readme.lower()


# ---------------------------------------------------------------- 從統計檔取值


def _timing(median=5.5, p50=-0.2, shots=300):
    return {
        "by_segment": {
            "cold_open": {"n": 70, "total_s": 100.0, "asl": 1.4},
            "main": {
                "n": shots,
                "asl": 8.0,
                "median": median,
                "p10_p25_p75_p90": [2.0, 3.0, 9.0, 16.0],
                "cuts_per_min": 7.5,
            },
        },
        "speaker_change_vs_cut": {
            "n_boundaries": 200,
            "with_cut_within_-3..+6s": 190,
            "share_with_cut": 0.95,
            "offset_percentiles_p10_p25_p50_p75_p90": [-0.6, -0.3, p50, 0.0, 0.4],
            "share_cut_before_new_speaker(<-0.1s)": 0.7,
        },
        "main_cut_context": {
            "n_cuts": shots - 1,
            "share_in_pause>=0.15s": 0.8,
            "share_in_word": 0.15,
            "share_mid_turn": 0.78,
        },
    }


def _edit():
    return {
        "main_minutes": 100.0,
        "layout_share_main": {"STUDIO_PLAIN": {"share": 0.9}},
        "graphic_events_main": {
            "total": 40,
            "per_min": 0.4,
            "by_layout": {"FULL_BROLL": {"n": 40, "per_min": 0.4}},
        },
        "reaction_shots_main": {
            "n": 50,
            "host_reacting_while_guest_talks": 0,
            "dur_p25_p50_p75": [1.5, 2.4, 3.9],
        },
    }


def test_metrics_tell_none_from_not_measured():
    m = xc.metrics(_timing(), _edit())
    counts = xc.event_counts(_timing(), _edit())
    assert m["events_per_main_min_FULL_BROLL"] == 0.4
    assert counts["events_per_main_min_FULL_BROLL"] == 40
    # 有 graphic_events_main、但沒出現過這種版面：0.0，事件數也是 0
    assert m["events_per_main_min_SPLIT_GRAPHIC"] == 0.0
    assert counts["events_per_main_min_SPLIT_GRAPHIC"] == 0
    assert m["host_reaction_while_guest_per_main_min"] == 0.0  # 量了反應鏡頭，這一種沒有
    assert m["reaction_shots_per_main_min"] == 0.5
    assert m["graphic_minus_trigger_p50"] is None  # 沒做逐格比對：null，不是 0
    # 沒有機位統計
    assert m["studio_time_G_FRONT_MS"] is None and m["framing_OTS_TO_HOST"] is None
    assert (m["main_median"], m["main_p10"], m["spk_change_cut_offset_p50"]) == (5.5, 2.0, -0.2)
    assert counts["main_median"] == 300 and counts["spk_change_cut_offset_p50"] == 190
    assert counts["spk_change_share_with_cut_m3_p6s"] == 200
    assert counts["plain_time_share"] == "time_share" and counts["cold_open_s"] is None

    bare = xc.metrics(_timing(), {})  # 沒有 stats_edit 的內容：每一種版面都是「沒量」
    assert all(bare[f"events_per_main_min_{k}"] is None for k in xc.LAYOUTS)
    assert bare["reaction_shots_per_main_min"] is None
    with_cams = xc.metrics({}, {"camera_main": {"G_FRONT_MS": {"share_of_studio_time": 0.6}}})
    assert with_cams["studio_time_G_FRONT_MS"] == 0.6
    assert with_cams["studio_time_WIDE_MASTER"] == 0.0
    assert with_cams["framing_OTS_TO_GUEST"] == 0.0


def test_compare_rows_are_the_union_of_keys_in_order_of_first_appearance():
    values = {
        "a": {"main_median": 5.0, "made_up": 1.0},
        "b": {"cold_open_s": 100.0, "main_median": 5.2},
        "c": {"main_median": 5.1, "cold_open_s": 103.0, "extra": None},
    }
    events = {lab: {"main_median": 300, "cold_open_s": 999} for lab in values}
    rows = xc.compare(values, events, xc.default_rules())
    assert list(rows) == ["main_median", "made_up", "cold_open_s", "extra"]
    assert rows["made_up"]["values"] == {"a": 1.0, "b": None, "c": None}
    assert "min_max" not in rows["made_up"] and "min_max" not in rows["extra"]
    assert rows["made_up"]["evidence"]["spread_basis"] == "kind_not_registered"
    assert rows["extra"]["evidence"]["tier"] is None and rows["extra"]["evidence"]["n"] == 0
    assert rows["main_median"]["min_max"] == [5.0, 5.2]
    assert rows["main_median"]["evidence"]["tier"] == "constant"
    assert rows["main_median"]["evidence"]["n_events"] == {"a": 300, "b": 300, "c": 300}
    cold = rows["cold_open_s"]["evidence"]  # 登記成「沒有事件數」的指標不看 events
    assert (cold["tier"], cold["n"], cold["not_measured"]) == ("pair", 2, ["a"])
    assert cold["min_events_checked"] is False and cold["n_events"]["b"] is None
    assert all("spread_rel" not in row for row in rows.values())


# ---------------------------------------------------------------- xep_compare 的命令列


def _stats_dirs(tmp_path, medians=(5.5, 5.6, 5.4), p50s=(-0.20, -0.22, -0.15)):
    args = []
    for label, median, p50 in zip(LABELS, medians, p50s):
        d = tmp_path / label
        d.mkdir()
        (d / "stats_timing.json").write_text(json.dumps(_timing(median, p50)), encoding="utf-8")
        (d / "stats_edit.json").write_text(json.dumps(_edit()), encoding="utf-8")
        args.append(f"{label}={d}")
    return args


def _run_xep(tmp_path, monkeypatch, *flags, **kw):
    out = tmp_path / "xep.json"
    argv = ["xep_compare.py", str(out), *_stats_dirs(tmp_path, **kw), *flags]
    monkeypatch.setattr(sys, "argv", argv)
    xc.main()
    return json.loads(out.read_text(encoding="utf-8"))


def test_cli_writes_meta_and_rates_offsets_with_fps(tmp_path, monkeypatch, capsys):
    got = _run_xep(tmp_path, monkeypatch, "--fps", "24")
    meta = got.pop("_meta")
    assert meta == {
        "tolerance_version": "2026-12-06",
        "tol_ratio": 1.3,
        "tol_share": 0.1,
        "tol_frames": 3,
        "tol_db": 3.0,
        "min_events": 20,
        "min_events_share": 30,
        "fps": 24.0,
        "borderline_band": [0.8, 1.2],
        "episodes": ["a", "b", "c"],
    }
    assert list(got) == list(xc.REGISTRY)
    assert all(set(row) <= {"values", "min_max", "evidence"} for row in got.values())
    off = got["spk_change_cut_offset_p50"]["evidence"]
    assert (off["tier"], off["spread_basis"], off["tolerance"]) == ("constant", "abs_frames", 0.125)
    assert got["main_median"]["evidence"]["tier"] == "constant"
    caption = got["events_per_main_min_STUDIO_CAPTION"]
    assert caption["values"] == {"a": 0.0, "b": 0.0, "c": 0.0}
    assert caption["evidence"]["tier"] == "constant"  # 三集都沒有：一致，不是沒有證據
    trigger = got["graphic_minus_trigger_p50"]
    assert trigger["values"] == {"a": None, "b": None, "c": None}
    assert trigger["evidence"]["tier"] is None and trigger["evidence"]["n"] == 0
    assert "no --fps" not in capsys.readouterr().err


def test_cli_without_fps_leaves_offsets_unrated(tmp_path, monkeypatch, capsys):
    got = _run_xep(tmp_path, monkeypatch)
    assert got["_meta"]["fps"] is None
    for name, (kind, _) in xc.REGISTRY.items():
        ev = got[name]["evidence"]
        if kind == "offset":
            assert ev["tier"] is None and ev["spread_basis"] == "abs_frames_needs_fps", name
    assert got["main_median"]["evidence"]["tier"] == "constant"
    assert "no --fps" in capsys.readouterr().err


def test_cli_overrides_change_the_verdict(tmp_path, monkeypatch):
    kw = {"medians": (5.0, 6.5, 8.0), "p50s": (-0.30, -0.10, 0.0)}
    dirs = [tmp_path / name for name in ("base", "loose", "strict")]
    for d in dirs:
        d.mkdir()
    base = _run_xep(dirs[0], monkeypatch, "--fps", "24", **kw)
    assert base["main_median"]["evidence"]["tier"] == "varies"
    assert base["spk_change_cut_offset_p50"]["evidence"]["tier"] == "varies"
    flags = ("--fps", "24", "--tol-ratio", "2.0", "--tol-frames", "12")
    loose = _run_xep(dirs[1], monkeypatch, *flags, **kw)
    assert loose["main_median"]["evidence"]["tier"] == "constant"
    assert loose["spk_change_cut_offset_p50"]["evidence"]["tolerance"] == 0.5
    assert loose["spk_change_cut_offset_p50"]["evidence"]["tier"] == "constant"
    assert loose["_meta"]["tol_ratio"] == 2.0 and loose["_meta"]["tol_frames"] == 12.0
    flags = ("--min-events", "500", "--min-events-share", "500")
    strict = _run_xep(dirs[2], monkeypatch, *flags, **kw)
    assert strict["main_median"]["evidence"]["tier"] == "insufficient"
    assert strict["main_median"]["evidence"]["excluded_low_events"] == ["a", "b", "c"]
    # 時間佔比不受下限影響
    assert strict["plain_time_share"]["evidence"]["tier"] == "constant"


def test_cli_rejects_the_removed_and_unknown_options(tmp_path, monkeypatch):
    args = _stats_dirs(tmp_path)
    out = tmp_path / "xep.json"
    base = ["xep_compare.py", str(out), *args]
    monkeypatch.setattr(sys, "argv", [*base, "--const-spread", "0.25"])
    with pytest.raises(SystemExit) as stop:
        xc.main()
    message = str(stop.value)
    assert "--const-spread" in message
    assert all(flag in message for flag in xc.FLAGS)
    monkeypatch.setattr(sys, "argv", [*base, "--tol-ration", "1.5"])
    with pytest.raises(SystemExit) as stop:
        xc.main()
    assert "--tol-ration" in str(stop.value)
    monkeypatch.setattr(sys, "argv", [*base, "--fps"])
    with pytest.raises(SystemExit) as stop:
        xc.main()
    assert "--fps" in str(stop.value)
    assert not out.exists()


# ---------------------------------------------------------------- DOAC 四集的回歸

_DOAC = {
    "nate": _DATA / "doac-nate-soares",
    "cemb": _DATA / "doac-cross-episode" / "cembalest",
    "mont": _DATA / "doac-cross-episode" / "montgomery",
    "eis": _DATA / "doac-cross-episode" / "eisman",
}


def test_doac_values_match_the_stored_comparison_except_measured_zeros():
    stored_path = _DATA / "doac-cross-episode" / "xep_compare.json"
    have_all = all((d / "stats_edit.json").exists() for d in _DOAC.values())
    if not stored_path.exists() or not have_all:
        pytest.skip("DOAC statistics are not in this checkout")
    values, events = {}, {}
    for label, d in _DOAC.items():
        t = json.loads((d / "stats_timing.json").read_text(encoding="utf-8"))
        e = json.loads((d / "stats_edit.json").read_text(encoding="utf-8"))
        values[label], events[label] = xc.metrics(t, e), xc.event_counts(t, e)
    rows = xc.compare(values, events, xc.default_rules(fps=24))
    stored = json.loads(stored_path.read_text(encoding="utf-8"))
    stored.pop("_meta", None)
    stored = {xc.ALIASES.get(k, k): v for k, v in stored.items()}
    assert list(stored) == list(rows)
    zeros = []
    for name, row in rows.items():
        for label, now in row["values"].items():
            before = stored[name]["values"][label]
            if before is None and now == 0.0:
                zeros.append((name, label))
            else:
                assert now == before, (name, label)
    # 舊檔把「量了、沒有」寫成 null；現在是 0.0。只可能出現在各版面的每分鐘次數。
    assert all(name.startswith("events_per_main_min_") for name, _ in zeros)
    assert all(row["evidence"]["kind"] in xc.KINDS for row in rows.values())
    assert rows["events_per_main_min_STUDIO_CAPTION"]["evidence"]["tier"] == "constant"
    assert rows["spk_change_share_with_cut_m3_p6s"]["evidence"]["extreme_share"] is True
    p50 = rows["spk_change_cut_offset_p50"]["evidence"]
    assert (p50["tier"], p50["borderline"], p50["without"]) == ("varies", True, ["mont"])
    assert rows["main_median"]["evidence"]["tier"] == "constant"
    assert rows["main_cuts_per_min"]["evidence"]["tier"] == "varies"


# ---------------------------------------------------------------- 對齊的隨機基準（合成的一集）


@pytest.fixture(scope="module")
def ab():
    pytest.importorskip("numpy")  # align_baseline.py、stats_timing.py 都要 numpy
    return _load("align_baseline")


SJ = {"cold_open_end": 0.0, "host_ask_end": 0.0}  # 整支都是正片


def _speech(n_turns=200, seed=1, speakers=2):
    """輪流講話的合成逐字稿：每一輪 4–20 秒，字長 0.3 秒、每 0.4 秒一個字（字間 0.1 秒），每一輪最後
    留 0.6 秒以上不講話，一輪一句。回傳 (words, sents, 每一輪第一個字的起點, 總長)。"""
    rng = random.Random(seed)
    words, sents, starts = [], [], []
    t = 0.0
    for k in range(n_turns):
        dur = rng.uniform(4.0, 20.0)
        starts.append(t)
        first = len(words)
        spk = k % speakers
        s = t
        while s + 0.3 <= t + dur - 0.6:
            words.append({"w": "w", "s": round(s, 3), "e": round(s + 0.3, 3), "spk": spk})
            s += 0.4
        sent = {"id": k, "s": words[first]["s"], "e": words[-1]["e"], "spk": spk, "text": "x"}
        sents.append(sent)
        t = round(t + dur, 3)
    return words, sents, starts, t


def _shots(cuts, total):
    edges = [0.0, *cuts, total]
    return [
        {"id": i, "start": a, "end": b, "dur": round(b - a, 3)}
        for i, (a, b) in enumerate(zip(edges, edges[1:]))
    ]


def _random_cuts(total, n=250, seed=5):
    rng = random.Random(seed)
    return sorted(round(rng.uniform(1.0, total - 1.0), 3) for _ in range(n))


def _entries(family):
    return {k: v for k, v in family.items() if isinstance(v, dict)}


FAMILIES = ("speaker_change", "cut_in_pause", "cut_near_sentence_boundary")


def test_cuts_on_every_speaker_change_are_deliberate(ab):
    words, sents, starts, total = _speech()
    out = ab.baseline(_shots(starts[1:], total), words, sents, SJ, [], iters=300)
    assert out["method"] == "circular_shift" and (out["iters"], out["seed"]) == (300, 20261206)
    assert out["segment"] == [0.0, total] and out["main_intervals"] == [[0.0, total]]
    assert out["n_cuts"] == 199
    change = out["speaker_change"]
    assert change["n_changes"] == 199
    windows = ["within_-3.0_6.0", "within_-1.0_1.0", "within_-0.5_0.5", "within_-0.5_0.0"]
    assert list(_entries(change)) == windows
    assert change["within_-0.5_0.0"]["closed"] is True
    assert change["within_-1.0_1.0"]["window_s"] == [-1.0, 1.0]
    for name in FAMILIES:
        for key, stat in _entries(out[name]).items():
            assert stat["actual"] == 1.0, (name, key)
            assert stat["outside_interval"] is True and stat["deliberate"] is True, (name, key)
            assert stat["baseline_p2_5"] <= stat["baseline_mean"] <= stat["baseline_p97_5"] < 1.0
            assert stat["diff_from_mean"] == pytest.approx(1.0 - stat["baseline_mean"], abs=1e-4)
            assert stat["n_events"] == 199
        assert out[name]["deliberate_all"] is True
    assert list(_entries(out["cut_in_pause"])) == ["ge_0.15s", "ge_0.30s"]
    sentence_keys = ["end_0.35s_start_0.25s", "end_0.175s_start_0.125s"]
    assert list(_entries(out["cut_near_sentence_boundary"])) == sentence_keys
    # 窗愈寬，隨便放也愈容易對到
    means = [change[k]["baseline_mean"] for k in windows]
    assert means[0] > means[1] > means[2] > means[3]


def test_random_cuts_are_not_deliberate(ab):
    words, sents, _, total = _speech()
    out = ab.baseline(_shots(_random_cuts(total), total), words, sents, SJ, [], iters=300)
    assert out["n_cuts"] == 250
    for name in FAMILIES:
        for key, stat in _entries(out[name]).items():
            assert stat["deliberate"] is False, (name, key)
            assert abs(stat["diff_from_mean"]) < 0.10, (name, key)
        assert out[name]["deliberate_all"] is False


def test_single_speaker_skips_the_speaker_change_family(ab):
    words, sents, starts, total = _speech(speakers=1)
    out = ab.baseline(_shots(starts[1:], total), words, sents, SJ, [], iters=100)
    assert set(out["speaker_change"]) == {"skipped"}
    assert "one speaker" in out["speaker_change"]["skipped"]
    assert out["cut_in_pause"]["ge_0.15s"]["actual"] == 1.0  # 另外兩組照算
    assert out["cut_in_pause"]["deliberate_all"] is True
    assert out["cut_near_sentence_boundary"]["deliberate_all"] is True


def test_same_seed_gives_the_same_output(ab):
    words, sents, _, total = _speech(n_turns=60)
    shots = _shots(_random_cuts(total, n=80), total)
    first = ab.baseline(shots, words, sents, SJ, [], iters=120, seed=3)
    assert first == ab.baseline(shots, words, sents, SJ, [], iters=120, seed=3)
    other = ab.baseline(shots, words, sents, SJ, [], iters=120, seed=4)
    assert other != first and other["seed"] == 4
    for name in FAMILIES:  # 實際值不靠亂數
        for key, stat in _entries(first[name]).items():
            assert stat["actual"] == other[name][key]["actual"]


def test_no_cut_in_the_main_segment(ab):
    words, sents, _, total = _speech(n_turns=20)
    out = ab.baseline(_shots([], total), words, sents, SJ, [], iters=20)
    assert out["n_cuts"] == 0
    for name in FAMILIES:
        assert out[name] == {"skipped": "no cut in the main segment"}


def test_entry_needs_both_the_interval_and_ten_points(ab):
    np = ab.np
    spread = np.linspace(0.40, 0.50, 101)
    inside = ab.entry(0.45, spread, 80)
    assert (inside["outside_interval"], inside["deliberate"]) == (False, False)
    close = ab.entry(0.52, spread, 80)  # 在區間外，但只差 7 個百分點
    assert (close["outside_interval"], close["deliberate"]) == (True, False)
    assert close["diff_from_mean"] == 0.07 and close["baseline_mean"] == 0.45
    far = ab.entry(0.56, spread, 80)
    assert (far["outside_interval"], far["deliberate"]) == (True, True)
    below = ab.entry(0.30, spread, 80, window_s=[-1.0, 1.0])
    assert below["deliberate"] is True and below["diff_from_mean"] == -0.15
    assert below["window_s"] == [-1.0, 1.0] and below["n_events"] == 80
    assert (below["baseline_p2_5"], below["baseline_p97_5"]) == (0.4025, 0.4975)
    wide = ab.entry(0.60, np.linspace(0.2, 0.9, 101), 80)  # 差很多，但基準本身就散到那裡
    assert (wide["outside_interval"], wide["deliberate"]) == (False, False)


def test_speaker_change_windows_open_and_closed(ab):
    np = ab.np
    change = np.array([10.0, 50.0])

    def share(cuts, lo, hi, closed=False):
        return ab.share_changes_with_cut(np.array(cuts), change, lo, hi, closed)

    assert share([10.0], -1.0, 1.0) == 0.5  # 第二個換人處附近沒有切點
    assert share([10.0, 50.0], -0.5, 0.0, closed=True) == 1.0
    assert share([9.5, 49.5], -0.5, 0.5) == 0.0  # 開區間不含端點
    assert share([9.5, 49.5], -0.5, 0.0, closed=True) == 1.0
    assert share([10.2, 50.2], -0.5, 0.0, closed=True) == 0.0
    assert share([9.0, 51.0], -1.0, 1.0) == 0.0
    assert share([7.5, 55.5], -3.0, 6.0) == 1.0
    assert share([16.0, 47.0], -3.0, 6.0) == 0.0


def test_main_timeline_cuts_the_ad_breaks_out(ab):
    np = ab.np
    line = ab.MainTime(100.0, 1000.0, [(300.0, 400.0), (50.0, 120.0), (950.0, 2000.0)])
    assert line.intervals == [(120.0, 300.0), (400.0, 950.0)]
    assert line.span == 730.0
    probe = np.array([110.0, 120.0, 299.9, 300.0, 399.9, 400.0, 949.9, 950.0])
    expected = [False, True, True, False, False, True, True, False]
    assert list(line.inside(probe)) == expected
    assert list(line.to_main(np.array([120.0, 299.0, 400.0, 949.0]))) == [0.0, 179.0, 180.0, 729.0]
    assert list(line.to_real(np.array([0.0, 179.0, 180.0, 729.0]))) == [120.0, 299.0, 400.0, 949.0]
    cuts = np.array([130.0, 200.0, 290.0, 410.0, 700.0, 940.0])
    u = line.to_main(cuts)
    assert list(line.shifted(u, 0.0)) == list(cuts)
    gaps = np.sort(np.diff(np.concatenate([u, [u[0] + line.span]])))
    for s in (1.0, 15.0, 95.5, 300.0, 444.4, 729.0):
        moved = line.shifted(u, s)
        assert len(moved) == len(cuts) and line.inside(moved).all()  # 沒有一刀落進廣告
        v = np.sort(line.to_main(moved))
        again = np.sort(np.diff(np.concatenate([v, [v[0] + line.span]])))
        assert np.allclose(again, gaps)  # 鏡頭長度的分布照舊（頭尾相接地看）
    whole = ab.MainTime(0.0, 50.0, [])
    assert whole.intervals == [(0.0, 50.0)] and whole.span == 50.0
    assert ab.MainTime(10.0, 10.0, []).span == 0.0


def test_ad_chapters_are_left_out_of_the_baseline(ab):
    words, sents, _, total = _speech(n_turns=60)
    cuts = _random_cuts(total, n=120)
    chapters = [
        {"title": "Talk", "start_time": 0.0, "end_time": 200.0},
        {"title": "ADS", "start_time": 200.0, "end_time": 260.0},
        {"title": "More", "start_time": 260.0, "end_time": total},
    ]
    out = ab.baseline(_shots(cuts, total), words, sents, SJ, chapters, iters=50)
    assert out["main_intervals"] == [[0.0, 200.0], [260.0, total]]
    assert out["span_s"] == round(total - 60.0, 3)
    assert out["n_cuts"] == sum(not 200.0 <= c < 260.0 for c in cuts) < len(cuts)


def test_subset_is_shifted_on_its_own(ab):
    words, sents, starts, total = _speech(n_turns=80)
    shots = _shots(_random_cuts(total, n=150), total)
    picked = [*starts[1::2], -5.0, total + 5.0]  # 每隔一個換人處一刀，外加兩個不在正片裡的秒數
    plain = ab.baseline(shots, words, sents, SJ, [], iters=100)
    out = ab.baseline(shots, words, sents, SJ, [], iters=100, subsets={"on_change": picked})
    assert "subsets" not in plain
    for name in FAMILIES:
        assert out[name] == plain[name]  # 加了子集，整串切點的結果不變
    sub = out["subsets"]["on_change"]
    assert (sub["n_given"], sub["n_cuts"]) == (len(picked), len(picked) - 2)
    assert set(sub) == {"n_given", "n_cuts", "cut_in_pause", "cut_near_sentence_boundary"}
    assert sub["cut_in_pause"]["ge_0.30s"]["actual"] == 1.0
    assert sub["cut_in_pause"]["ge_0.30s"]["n_events"] == len(picked) - 2
    assert sub["cut_in_pause"]["deliberate_all"] is True
    assert out["cut_in_pause"]["deliberate_all"] is False  # 整串切點是隨機放的
    empty = ab.baseline(shots, words, sents, SJ, [], iters=10, subsets={"none": [-1.0]})
    assert empty["subsets"]["none"] == {
        "n_given": 1,
        "n_cuts": 0,
        "skipped": "none of these cuts is in the main segment",
    }


# ---------------------------------------------------------------- 兩支腳本的命令列


def _episode(tmp_path, cuts, words, sents, total, segments=SJ, chapters=None):
    ep = tmp_path / "ep"
    a = ep / "analysis"
    a.mkdir(parents=True)
    chapters = chapters or [{"title": "Talk", "start_time": 0.0, "end_time": total}]
    meta = {"id": "synthetic", "duration": total, "chapters": chapters}
    (ep / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    (a / "shots.json").write_text(json.dumps(_shots(cuts, total)), encoding="utf-8")
    (a / "words.json").write_text(json.dumps(words), encoding="utf-8")
    (a / "sentences.json").write_text(json.dumps(sents), encoding="utf-8")
    if segments is not None:
        (a / "segments.json").write_text(json.dumps(segments), encoding="utf-8")
    return ep


def test_align_baseline_cli_agrees_with_stats_timing(ab, tmp_path, monkeypatch, capsys):
    words, sents, starts, total = _speech(n_turns=80)
    cuts = sorted({*_random_cuts(total, n=120), *starts[1::3]})
    ep = _episode(tmp_path, cuts, words, sents, total)
    subset = tmp_path / "react.json"
    subset.write_text(json.dumps(starts[1::3]), encoding="utf-8")
    outs = [tmp_path / "align_a.json", tmp_path / "align_b.json"]
    flags = ["--iters", "60", "--seed", "9", "--subset", f"react={subset}"]
    for out in outs:
        monkeypatch.setattr(sys, "argv", ["align_baseline.py", str(ep), str(out), *flags])
        ab.main()
    assert outs[0].read_bytes() == outs[1].read_bytes()  # 同一個種子，同一份輸出
    got = json.loads(outs[0].read_text(encoding="utf-8"))
    assert (got["episode"], got["iters"], got["seed"]) == ("synthetic", 60, 9)
    assert got["n_cuts"] == len(cuts) and got["subsets"]["react"]["n_cuts"] == len(starts[1::3])
    assert "speaker_change.within_-1.0_1.0" in capsys.readouterr().out

    timing_out = tmp_path / "stats_timing.json"
    monkeypatch.setattr(sys, "argv", ["stats_timing.py", str(ep), str(timing_out)])
    ab.stats_timing.main()
    timing = json.loads(timing_out.read_text(encoding="utf-8"))
    context, change = timing["main_cut_context"], timing["speaker_change_vs_cut"]
    assert context["n_cuts"] == got["n_cuts"]
    assert change["n_boundaries"] == got["speaker_change"]["n_changes"]
    # 同一個定義：實際值跟 stats_timing.py 報的數字一樣（它取三位小數）
    pause = got["cut_in_pause"]["ge_0.15s"]["actual"]
    sentence = got["cut_near_sentence_boundary"]["end_0.35s_start_0.25s"]["actual"]
    with_cut = got["speaker_change"]["within_-3.0_6.0"]["actual"]
    assert context["share_in_pause>=0.15s"] == pytest.approx(pause, abs=6e-4)
    assert context["share_near_sentence_boundary"] == pytest.approx(sentence, abs=6e-4)
    assert change["share_with_cut"] == pytest.approx(with_cut, abs=6e-4)
    assert 0.0 < pause < 1.0 and 0.0 < sentence < 1.0


def test_align_baseline_cli_stops_on_bad_arguments(ab, tmp_path, monkeypatch):
    words, sents, _, total = _speech(n_turns=10)
    ep = _episode(tmp_path, _random_cuts(total, n=10), words, sents, total, segments=None)
    out = tmp_path / "align.json"
    monkeypatch.setattr(sys, "argv", ["align_baseline.py", str(ep), str(out)])
    with pytest.raises(SystemExit) as stop:  # 沒有 segments.json：不可以套用主樣本的值
        ab.main()
    assert stop.value.code not in (0, None) and not out.exists()
    monkeypatch.setattr(sys, "argv", ["align_baseline.py", str(ep), str(out), "--subset", "react"])
    with pytest.raises(SystemExit) as stop:
        ab.main()
    assert "--subset" in str(stop.value)
    monkeypatch.setattr(sys, "argv", ["align_baseline.py", str(ep)])
    with pytest.raises(SystemExit):
        ab.main()


def test_stats_timing_with_no_cut_in_the_main_segment(ab, tmp_path, monkeypatch, capsys):
    words, sents, _, total = _speech(n_turns=12)
    # 一刀在 10 秒，分段邊界設在 10.5 秒：那一刀算 host_ask，正片只有一個鏡頭、沒有切點
    segments = {"cold_open_end": 10.0, "host_ask_end": 10.5}
    ep = _episode(tmp_path, [10.0], words, sents, total, segments)
    out = tmp_path / "stats_timing.json"
    monkeypatch.setattr(sys, "argv", ["stats_timing.py", str(ep), str(out)])
    ab.stats_timing.main()
    capsys.readouterr()
    got = json.loads(out.read_text(encoding="utf-8"))
    context = got["main_cut_context"]
    assert context["n_cuts"] == 0 and got["main_cuts"] == []
    for key in (
        "share_near_speaker_change",
        "share_mid_turn",
        "share_in_word",
        "share_in_pause>=0.15s",
        "share_near_sentence_boundary",
        "mid_turn_cuts_near_sentence_boundary",
    ):
        assert context[key] is None, key  # 沒量到，不是 0
    assert got["by_segment"]["main"]["n"] == 1
    assert sum(x["time_share"] for x in got["main_hist"]) == 1.0


def test_stats_timing_with_no_shot_in_the_main_segment(ab, tmp_path, monkeypatch, capsys):
    words, sents, _, total = _speech(n_turns=12)
    segments = {"cold_open_end": 9e9, "host_ask_end": 9e9}
    ep = _episode(tmp_path, [10.0, 20.0], words, sents, total, segments)
    out = tmp_path / "stats_timing.json"
    monkeypatch.setattr(sys, "argv", ["stats_timing.py", str(ep), str(out)])
    ab.stats_timing.main()
    capsys.readouterr()
    got = json.loads(out.read_text(encoding="utf-8"))
    assert set(got["by_segment"]) == {"cold_open"}
    assert all(x["time_share"] is None and x["n"] == 0 for x in got["main_hist"])
    assert got["main_cut_context"]["n_cuts"] == 0
    assert got["main_cut_context"]["share_in_word"] is None


# ---------------------------------------------------------------- 其他小改動


def test_find_segments_explains_a_missing_intro_chapter(tmp_path, monkeypatch):
    ep = tmp_path / "ep"
    (ep / "analysis").mkdir(parents=True)
    chapters = [{"title": "Hook", "start_time": 0.0, "end_time": 40.0}]
    (ep / "meta.json").write_text(json.dumps({"chapters": chapters}), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["find_segments.py", str(ep)])
    with pytest.raises(SystemExit) as stop:
        find_segments.main()
    message = str(stop.value)
    assert '"Intro"' in message and "segments.json" in message and "README" in message
    assert "\n" not in message  # 一句話
    assert not (ep / "analysis" / "segments.json").exists()


def test_find_segments_still_finds_the_ask(tmp_path, monkeypatch, capsys):
    ep = tmp_path / "ep"
    a = ep / "analysis"
    a.mkdir(parents=True)
    chapters = [{"title": " intro ", "start_time": 0.0, "end_time": 131.2}]
    (ep / "meta.json").write_text(json.dumps({"chapters": chapters}), encoding="utf-8")
    shots = [
        {"id": 0, "start": 0.0, "end": 104.5},
        {"id": 1, "start": 104.5, "end": 131.0},
        {"id": 2, "start": 131.0, "end": 140.0},
    ]
    (a / "shots.json").write_text(json.dumps(shots), encoding="utf-8")
    sents = [
        {"s": 3.0, "e": 9.0, "spk": 0, "text": "A teaser line."},
        {"s": 105.2, "e": 112.0, "spk": 1, "text": "Before this episode starts, a small favour."},
    ]
    (a / "sentences.json").write_text(json.dumps(sents), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["find_segments.py", str(ep)])
    find_segments.main()
    seg = json.loads((a / "segments.json").read_text(encoding="utf-8"))
    assert (seg["cold_open_end"], seg["host_ask_end"]) == (104.5, 131.0)
    capsys.readouterr()

    (a / "sentences.json").write_text(json.dumps(sents[:1]), encoding="utf-8")
    with pytest.raises(SystemExit) as stop:
        find_segments.main()
    assert "no ask sentence" in str(stop.value)


def _micro_inputs(tmp_path):
    a, micro = tmp_path / "analysis", tmp_path / "micro"
    a.mkdir()
    micro.mkdir()
    shot = {
        "id": 3,
        "layout": "FULL_GRAPHIC",
        "elements": ["chart"],
        "description_zh": "滿版圖表",
        "on_screen_text": "47%",
    }
    (a / "shots_annotated.json").write_text(json.dumps([shot]), encoding="utf-8")
    words = [
        {"w": "half", "s": 10.1, "e": 10.4, "spk": 0},
        {"w": "late", "s": 30.0, "e": 30.2, "spk": 1},
    ]
    (a / "words.json").write_text(json.dumps(words), encoding="utf-8")
    event = {
        "shot": 3,
        "k": 0,
        "kind": "graphic_like",
        "layout": "FULL_GRAPHIC",
        "sheet": "s0003.jpg",
        "t0": 10.0,
        "t1": 10.5,
    }
    (micro / "events.json").write_text(json.dumps([event]), encoding="utf-8")
    return a, micro


def test_micro_prep_hides_the_earlier_review_by_default(tmp_path, monkeypatch, capsys):
    a, micro = _micro_inputs(tmp_path)
    blind, told = tmp_path / "blind", tmp_path / "told"
    monkeypatch.setattr(sys, "argv", ["micro_prep.py", str(a), str(micro), str(blind)])
    micro_prep.main()
    (event,) = json.loads((blind / "micro_batch0.json").read_text(encoding="utf-8"))
    assert "shot_description_zh" not in event and "shot_on_screen_text" not in event
    assert "滿版圖表" not in json.dumps(event, ensure_ascii=False)
    assert [w["w"] for w in event["words"]] == ["half"]  # 其餘欄位照舊

    argv = ["micro_prep.py", str(a), str(micro), str(told), "--with-context"]
    monkeypatch.setattr(sys, "argv", argv)
    micro_prep.main()
    (event,) = json.loads((told / "micro_batch0.json").read_text(encoding="utf-8"))
    assert event["shot_description_zh"] == "滿版圖表" and event["shot_on_screen_text"] == "47%"
    capsys.readouterr()


def test_briefs_allow_unknown_and_explain_the_blind_review():
    review = (_DIR / "review_brief.md").read_text(encoding="utf-8")
    assert "follows | n/a | unknown." in review
    assert "or unknown." in review and "instead of guessing" in review
    micro = (_DIR / "micro_brief.md").read_text(encoding="utf-8")
    assert "--with-context" in micro and "shot_description_zh" in micro
