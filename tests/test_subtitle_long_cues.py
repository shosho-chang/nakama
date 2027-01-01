"""太長字幕的偵測與切分（修修 2027-01-01，20261229 王梓沅）。"""

from __future__ import annotations

import json
import re

import pytest

from scripts import build_resolve_project, podcast_editorial_master
from shared.subtitle_finalize import format_srt, parse_srt_text
from shared.subtitle_long_cues import (
    MIN_PART_SEC,
    Unit,
    cue_width,
    find_long_cues,
    read_manual_splits,
    split_cue,
    split_cue_at,
    split_long_cues,
)

REPORTED = "那社會語言學之父是一個叫 William Labov 的一個語言學家"


def _units(cue, pause_after: str | None = None, pause: float = 0.0) -> list[Unit]:
    """每個漢字／英文詞等長；可在某段文字之後插一段停頓。"""
    start, end, text = cue
    words = re.findall(r"[A-Za-z0-9']+|[^\W_]", text)
    step = (end - start - pause) / len(words)
    units, at, seen = [], start, ""
    for word in words:
        units.append(Unit(word, at, at + step))
        at += step
        seen += word
        if seen == pause_after:
            at += pause
    return units


def _align(cues):
    return [_units(cue) for cue in cues]


def _texts(cues):
    return [cue[2] for cue in cues]


def test_width_counts_latin_as_half_and_ignores_spaces():
    assert cue_width("用 AI 到極致") == 5.0
    assert find_long_cues([(0, 1, "一" * 16), (1, 2, "一" * 17), (2, 3, "a b" * 16)]) == [1]


def test_reported_sentence_is_split_without_changing_text_or_span():
    cue = (10.0, 14.0, REPORTED)
    parts = split_cue(cue, _units(cue))
    assert _texts(parts) == ["那社會語言學之父", "是一個叫 William Labov 的一個語言學家"]
    assert "".join("".join(_texts(parts)).split()) == "".join(REPORTED.split())
    assert (parts[0][0], parts[-1][1]) == (10.0, 14.0)
    assert all(a[1] == b[0] for a, b in zip(parts, parts[1:]))
    assert all(end - start >= MIN_PART_SEC for start, end, _ in parts)


def test_cut_follows_the_pause_in_the_recording():
    cue = (0.0, 5.0, "然後就講到了很多科學的第二語言的習得的方法")
    parts = split_cue(cue, _units(cue, pause_after="然後就講到了很多", pause=0.4))
    assert _texts(parts)[0] == "然後就講到了很多"


def test_speaker_change_dash_stays_with_the_second_speaker():
    cue = (0.0, 4.0, "你才有機會去上 - 你才要去申請什麼許可啊")
    assert _texts(split_cue(cue, _units(cue))) == ["你才有機會去上", "- 你才要去申請什麼許可啊"]


def test_never_cuts_a_verb_from_its_complement():
    cue = (0.0, 5.0, "然後就講到了很多科學的第二語言的習得的方法")
    for text in _texts(split_cue(cue, _units(cue))):
        assert not text.startswith(("得", "到", "了"))


def test_never_cuts_inside_a_book_title():
    cue = (0.0, 6.0, "我最近讀的那本《一個人的社會語言學入門與實踐》非常好看")
    for text in _texts(split_cue(cue, _units(cue))):
        assert text.count("《") == text.count("》")


def test_unalignable_or_too_short_cue_is_left_and_reported():
    good, fast = (0.0, 4.0, REPORTED), (4.0, 4.8, "你查的字所有都能夠存在這個單字本裡頭沒錯")
    out, stats = split_long_cues([good, fast], _align)
    assert fast in out and stats["left"] == [fast]
    assert (stats["long"], stats["split"]) == (2, 1)
    out, stats = split_long_cues([good], lambda cues: [[Unit("不同的字", 0, 1)]])
    assert out == [good] and stats["left"] == [good]


def test_aligner_is_not_called_without_long_cues():
    def boom(cues):
        raise AssertionError("must not load the model")

    assert split_long_cues([(0, 1, "很短")], boom)[0] == [(0, 1, "很短")]


def test_manual_splits_win_and_reject_changed_text(tmp_path):
    path = tmp_path / "long-cues.txt"
    path.write_text("# 說明\n那社會語言學之父 | 是一個叫 William Labov 的一個語言學家\n", "utf-8")
    cue = (0.0, 4.0, REPORTED)
    out, stats = split_long_cues([cue], _align, manual=read_manual_splits(path))
    assert _texts(out) == ["那社會語言學之父", "是一個叫 William Labov 的一個語言學家"]
    assert stats["left"] == []
    with pytest.raises(ValueError):
        split_cue_at(cue, _units(cue), ["那社會語言學之父", "改了字"])


def test_display_copy_gets_split_and_failures_keep_the_original(tmp_path, monkeypatch, caplog):
    srt = tmp_path / "copy.srt"
    original = format_srt([(0.0, 4.0, REPORTED), (4.0, 5.0, "短句")])
    srt.write_text(original, "utf-8")

    build_resolve_project._split_long_cues_file(tmp_path, srt)
    assert srt.read_text("utf-8") == original and "normalized.wav" in caplog.text

    (tmp_path / "normalized.wav").write_bytes(b"")

    def broken(cues):
        raise RuntimeError("no gpu")

    monkeypatch.setattr(build_resolve_project, "qwen_aligner", lambda audio: broken)
    build_resolve_project._split_long_cues_file(tmp_path, srt)
    assert srt.read_text("utf-8") == original and "對齊失敗" in caplog.text

    monkeypatch.setattr(build_resolve_project, "qwen_aligner", lambda audio: _align)
    build_resolve_project._split_long_cues_file(tmp_path, srt)
    cues = parse_srt_text(srt.read_text("utf-8"))
    assert len(cues) == 3 and cues[-1][2] == "短句"


def test_review_file_keeps_edited_lines(tmp_path, monkeypatch):
    (tmp_path / "normalized.wav").write_bytes(b"")
    monkeypatch.setattr(build_resolve_project, "qwen_aligner", lambda audio: _align)
    monkeypatch.setattr(
        build_resolve_project, "_display_cues", lambda *a: [(0.0, 4.0, REPORTED), (4.0, 5.0, "短")]
    )
    first = build_resolve_project.review_long_cues(tmp_path, None)
    assert (first["long"], first["added"]) == (1, 1)
    path = tmp_path / "subs/resolve_subs/long-cues.txt"
    edited = "那社會語言學之父 | 是一個叫 William Labov 的一個語言學家\n"
    path.write_text(edited, "utf-8")
    assert build_resolve_project.review_long_cues(tmp_path, None)["added"] == 0
    assert path.read_text("utf-8") == edited


def test_inspect_reports_long_cues():
    srt = format_srt([(0.0, 1.0, "短句"), (1.0, 5.0, REPORTED)])
    report = podcast_editorial_master._long_cues(srt)
    assert json.loads(json.dumps(report)) == [{"start_sec": 1.0, "text": REPORTED}]
