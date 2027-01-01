# ruff: noqa: E501  — 中文註解與 docstring 長行。
"""expression_candidates.py 的表情判準（修修 2026-12-18，20261218 傑克飛）。

每一條都對應那一集實際挑錯的樣子：驚訝挑到講話中的臉、嚴肅與思考都是平常臉。
只測純函式，不需要 mediapipe 或影片。
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_SCRIPT = (
    Path(__file__).resolve().parents[3]
    / ".claude"
    / "skills"
    / "thumbnail-brainstorm"
    / "scripts"
    / "expression_candidates.py"
)
_spec = importlib.util.spec_from_file_location("expression_candidates", _SCRIPT)
ec = importlib.util.module_from_spec(_spec)
sys.modules["expression_candidates"] = ec
_spec.loader.exec_module(ec)

BASE = {"h": 0.12, "lookUp": 0.09}


def _f(**kw) -> dict:
    f = {
        "smile": 0.0,
        "jaw": 0.0,
        "browDown": 0.1,
        "browUp": 0.03,
        "blink": 0.2,
        "press": 0.05,
        "lookUp": 0.09,
        "lookDown": 0.1,
        "h": 0.12,
    }
    f.update(kw)
    return f


def _s(emo: str, f: dict, *, self_talk: bool = False, other_talk: bool = True) -> float:
    return ec.score(emo, f, self_talk=self_talk, other_talk=other_talk, baseline=BASE)


def test_features_average_left_right_and_signed_gaze():
    bs = {
        k: 0.0
        for k in (
            "mouthSmileLeft",
            "mouthSmileRight",
            "jawOpen",
            "browDownLeft",
            "browDownRight",
            "browInnerUp",
            "browOuterUpLeft",
            "browOuterUpRight",
            "eyeBlinkLeft",
            "eyeBlinkRight",
            "mouthPressLeft",
            "mouthPressRight",
            "eyeLookUpLeft",
            "eyeLookUpRight",
            "eyeLookDownLeft",
            "eyeLookDownRight",
            "eyeLookOutLeft",
            "eyeLookInRight",
            "eyeLookInLeft",
            "eyeLookOutRight",
        )
    }
    bs.update(mouthSmileLeft=0.8, mouthSmileRight=0.4, eyeLookOutLeft=0.6, eyeLookInRight=0.4)
    f = ec.features(bs)
    assert f["smile"] == pytest.approx(0.6)
    assert f["h"] == pytest.approx(0.5)  # 兩眼都往受訪者自己的左邊看


def test_surprised_rejects_the_talking_face():
    """20261218：揚眉、嘴開——但那是在講話。驚訝只在聽對方講時才算。"""
    raised = _f(browUp=0.8, jaw=0.3)
    assert _s("surprised", raised, self_talk=True) == ec.REJECT
    assert _s("surprised", raised, self_talk=False, other_talk=False) == ec.REJECT
    assert _s("surprised", raised) > 0


def test_surprised_needs_more_than_a_neutral_face():
    assert _s("surprised", _f(browUp=0.03, jaw=0.0)) == ec.REJECT  # 嘴沒開
    assert _s("surprised", _f(browUp=0.8, jaw=0.3)) > _s("surprised", _f(browUp=0.2, jaw=0.3))
    assert _s("surprised", _f(browUp=0.8, jaw=0.3, smile=0.5)) == ec.REJECT  # 是在笑


def test_serious_and_thoughtful_are_told_apart_by_gaze():
    """20261218：兩張都是分數接近零的平常臉。嚴肅看著對方、思考視線離開。"""
    on_guest = _f(browDown=0.45, press=0.15)
    looking_away = _f(browDown=0.45, press=0.15, h=-0.7, lookUp=0.2)
    assert _s("serious", on_guest) > 0
    assert _s("serious", looking_away) == ec.REJECT
    assert _s("thoughtful", looking_away) > _s("thoughtful", on_guest)


def test_thoughtful_ignores_looking_down_which_is_mostly_blinking():
    assert _s("thoughtful", _f(h=-0.7, lookDown=0.6)) == ec.REJECT


def test_serious_and_thoughtful_exclude_speaking_and_smiling():
    for emo in ("serious", "thoughtful"):
        assert _s(emo, _f(browDown=0.45, h=-0.7), self_talk=True) == ec.REJECT
        assert _s(emo, _f(browDown=0.45, h=-0.7, smile=0.3)) == ec.REJECT


def test_explaining_only_while_talking():
    f = _f(jaw=0.25, browUp=0.2)
    assert _s("explaining", f, self_talk=False) == ec.REJECT
    assert _s("explaining", f, self_talk=True) > 0


def test_laughing_and_excited_thresholds():
    assert _s("laughing", _f(smile=0.9, jaw=0.4)) > 0
    assert _s("laughing", _f(smile=0.9, jaw=0.05)) == ec.REJECT  # 抿嘴笑不是大笑
    assert _s("excited", _f(smile=0.8, jaw=0.1)) > 0
    assert _s("excited", _f(smile=0.8, jaw=0.6)) == ec.REJECT  # 嘴張太大＝大笑


def test_blinking_frames_are_never_picked():
    for emo in ec.EMOTIONS:
        assert (
            _s(
                emo,
                _f(smile=0.9, jaw=0.3, browUp=0.8, browDown=0.5, blink=0.6),
                self_talk=emo == "explaining",
            )
            == ec.REJECT
        )


def test_unknown_emotion_fails_loud():
    with pytest.raises(ValueError):
        _s("bored", _f())


def test_baseline_comes_from_listening_seconds():
    rows = [
        {"t": 1, "f": _f(h=0.5), "self_talk": True, "other_talk": False},
        {"t": 2, "f": _f(h=0.1), "self_talk": False, "other_talk": True},
        {"t": 3, "f": _f(h=0.2), "self_talk": False, "other_talk": True},
    ]
    assert ec.listening_baseline(rows)["h"] == pytest.approx(0.15)


def test_top_windows_are_spread_apart():
    rows = [
        {
            "t": float(t),
            "f": _f(smile=0.9, jaw=0.2 + t / 1000),
            "self_talk": False,
            "other_talk": True,
        }
        for t in range(0, 30)
    ]
    ts = ec.top_windows(rows, "laughing", BASE, 5)
    assert all(abs(a - b) >= ec.MIN_GAP_SEC for i, a in enumerate(ts) for b in ts[i + 1 :])
    assert ts[0] == 29.0


def test_kept_ranges_keep_a_margin():
    kept = [(10.0, 20.0)]
    assert ec.in_kept(15.0, kept)
    assert not ec.in_kept(10.5, kept)  # 太靠近剪點，±1.2 秒重抽會跨進剪掉的段落
    assert ec.in_kept(99.0, None)


def test_talking_checks_the_right_speaker():
    spans = [(10.0, 11.0, 0), (20.0, 21.0, 1)]
    assert ec.talking(spans, 10.5, 10.6, 0)
    assert not ec.talking(spans, 10.5, 10.6, 1)


def test_jaw_is_scaled_per_person():
    """20261218：來賓整集 jawOpen p97 只有 0.023，照主持人調的門檻一張大笑都挑不到。"""
    host = [{"f": _f(jaw=j / 100)} for j in range(0, 26)]  # p97 ≈ 0.25
    guest = [{"f": _f(jaw=j / 1000)} for j in range(0, 24)]  # p97 ≈ 0.023
    assert ec.jaw_scale(host) == pytest.approx(1.0, abs=0.05)
    k = ec.jaw_scale(guest)
    assert k > 9
    wide_smile = ec.scaled(_f(smile=0.9, jaw=0.02), k)
    assert _s("laughing", wide_smile) > 0
    assert ec.jaw_scale([]) == pytest.approx(1.0)
