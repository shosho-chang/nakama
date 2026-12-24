"""社群直播字幕顯示層（shared/livestream_subtitles.py）與燒字幕指令。"""

from __future__ import annotations

from pathlib import Path

from scripts import livestream_subtitle_burn as burn
from shared.livestream_subtitles import (
    build_display_cues,
    build_display_srt,
    clean_punctuation,
    display_width,
    strip_annotations,
    wrap_line,
)


def _same(text: str) -> str:
    return text


def test_clean_punctuation_keeps_book_and_term_marks_and_word_joiners() -> None:
    assert (
        clean_punctuation("他寫了《原子習慣》，講「Agent Skill」。")
        == "他寫了《原子習慣》 講「Agent Skill」"
    )
    assert clean_punctuation("哈囉~聽得到嗎?") == "哈囉 聽得到嗎"
    assert clean_punctuation("Claude 3.5 跟 Q&A，有 50% 的人") == "Claude 3.5 跟 Q&A 有 50% 的人"
    assert clean_punctuation("co-pilot 很好用!") == "co-pilot 很好用"


def test_clean_punctuation_is_idempotent() -> None:
    once = clean_punctuation("好，我們來看：第一個、第二個……")
    assert clean_punctuation(once) == once


def test_strip_annotations() -> None:
    assert strip_annotations("(音量注意)") == ""
    assert strip_annotations("( 字幕組:我現在在看的就是我自己的影片,所以我不會翻譯)") == ""
    assert strip_annotations("好(笑)我們開始") == "好 我們開始"


def test_wrap_line_prefers_space_and_never_splits_marks_or_latin() -> None:
    text = "所以我們今天要講的就是 「Context Engineering」到底是什麼東西以及它怎麼用"
    wrapped = wrap_line(text, 20)
    lines = wrapped.split("\n")
    assert len(lines) >= 2
    assert all(display_width(line) <= 20 for line in lines)
    assert "「Context Engineering」" in wrapped.replace("\n", "")
    assert "Context\nEngineering" not in wrapped


def test_wrap_line_short_text_untouched() -> None:
    assert wrap_line("今天天氣很好", 24) == "今天天氣很好"


def test_build_display_cues_window_drop_and_shift() -> None:
    cues = [
        (0.0, 2.0, "(音量注意)"),
        (2.0, 4.0, "哈囉~聽得到嗎?"),
        (10.0, 12.0, "我們開始，今天講 AI Agent。"),
        (20.0, 22.0, "在這裏,我們可以看到一座古老的建築物"),
        (30.0, 33.0, "呃"),
        (40.0, 45.0, "最後一句"),
    ]
    out, stats = build_display_cues(
        cues, start=8.0, end=42.0, drop_ranges=[(19.0, 23.0)], to_traditional=_same
    )
    assert out == [(2.0, 4.0, "我們開始 今天講 AI Agent"), (32.0, 34.0, "最後一句")]
    assert stats.dropped_in_ranges == 1
    assert stats.dropped_filler == 1
    assert stats.outside_window == 2  # (音量注意)、哈囉 在剪接點之前（括號那條先被 window 擋掉）
    assert stats.output_cues == 2


def test_build_display_srt_converts_simplified() -> None:
    srt = "1\n00:00:01,000 --> 00:00:02,000\n你没有开麦\n"
    text, _ = build_display_srt(srt)
    assert "你沒有開麥" in text


def test_burn_command_shape(tmp_path: Path) -> None:
    cmd = burn.burn_command(
        video=tmp_path / "v.mp4",
        srt_name="display.srt",
        start=373.0,
        end=7700.0,
        out=tmp_path / "o.mp4",
        fonts_dir=Path("C:/Users/x/Fonts"),
    )
    assert cmd[cmd.index("-ss") + 1] == "373.000"
    assert cmd[cmd.index("-to") + 1] == "7700.000"
    vf = cmd[cmd.index("-vf") + 1]
    assert vf.startswith(r"subtitles=display.srt:fontsdir='C\:/Users/x/Fonts'")
    assert "LINE Seed TW_TTF Bold" in vf
    assert cmd[cmd.index("-c:a") + 1] == "copy"


def test_wrap_line_avoids_splitting_measure_words() -> None:
    wrapped = wrap_line("讓他們大概一半以上的人都做出一個馬上幫他們解決問題的 AI agent", 24)
    assert "一\n個" not in wrapped
    assert all(display_width(line) <= 24 for line in wrapped.split("\n"))


def test_wrap_line_keeps_traditional_words_whole() -> None:
    wrapped = wrap_line("這個怎麼辦 所以這個我們在釋出的時候還是要經過人工先看一次", 24)
    assert "釋\n出" not in wrapped


def test_apply_fixes_matches_start_and_exact_original() -> None:
    from shared.livestream_subtitles import FixError, apply_fixes

    cues = [(1.0, 2.0, "像阿默應該會用到嘛"), (3.0, 4.0, "阿默也有做嘛")]
    fixed = apply_fixes(
        cues, [{"start": "00:00:03,000", "original": "阿默也有做嘛", "replacement": "阿莫也有做嘛"}]
    )
    assert fixed == [(1.0, 2.0, "像阿默應該會用到嘛"), (3.0, 4.0, "阿莫也有做嘛")]
    import pytest

    with pytest.raises(FixError):
        apply_fixes(cues, [{"start": "00:00:03,000", "original": "不對", "replacement": "x"}])


def test_mark_terms_every_occurrence_but_not_twice() -> None:
    from shared.livestream_subtitles import mark_terms

    terms = ["Agent Skill", "文字接龍"]
    assert mark_terms("他只會做文字接龍", terms) == "他只會做「文字接龍」"
    assert mark_terms("他只會做「文字接龍」", terms) == "他只會做「文字接龍」"
    assert (
        mark_terms("用 Agent Skill 跟 Agent Skills", terms) == "用 「Agent Skill」 跟 Agent Skills"
    )


def test_tidy_mark_spacing() -> None:
    from shared.livestream_subtitles import tidy_mark_spacing

    assert (
        tidy_mark_spacing("就是 「Agent Skills」 跟《書》 好") == "就是「Agent Skills」跟《書》好"
    )


def test_burn_command_with_cut_removes_segment_after_subtitles(tmp_path: Path) -> None:
    cmd = burn.burn_command(
        video=tmp_path / "v.mp4",
        srt_name="display.srt",
        start=597.3,
        end=7647.3,
        out=tmp_path / "o.mp4",
        fonts_dir=Path("C:/f"),
        cuts=[(5240.4, 5536.8)],
    )
    graph = cmd[cmd.index("-filter_complex") + 1]
    # 字幕先燒、再剪：subtitles 在 select 前面；時間是相對剪接起點
    assert graph.index("subtitles=") < graph.index("select=")
    assert "between(t,4643.100,4939.500)" in graph
    assert "atrim=start=0.000:end=4643.100" in graph
    assert "atrim=start=4939.500," in graph
    assert "concat=n=2:v=0:a=1[a]" in graph
    assert cmd[cmd.index("-c:a") + 1] == "aac"


# ── 成片時間軸字幕（final-vN.srt）──────────────────────────────────────────


def test_retime_for_cuts_maps_display_time_to_final_video_time() -> None:
    from shared.livestream_subtitles import retime_for_cuts

    # 剪接起點 100；影片中間剪掉原始錄影 150–180（display 時間軸的 50–80）
    cues = [
        (10.0, 12.0, "休息前"),
        (48.0, 52.0, "跨進休息"),
        (60.0, 70.0, "整條在休息裡"),
        (78.0, 83.0, "跨出休息"),
        (90.0, 95.0, "休息後"),
    ]
    out = retime_for_cuts(cues, start=100.0, end=None, cuts=[(150.0, 180.0)])
    assert out == [
        (10.0, 12.0, "休息前"),
        (48.0, 50.0, "跨進休息"),
        (50.0, 53.0, "跨出休息"),
        (60.0, 65.0, "休息後"),
    ]


def test_retime_for_cuts_accumulates_multiple_cuts_in_any_order() -> None:
    from shared.livestream_subtitles import retime_for_cuts

    cues = [(5.0, 6.0, "a"), (25.0, 26.0, "b"), (45.0, 46.0, "c")]
    out = retime_for_cuts(cues, start=0.0, end=None, cuts=[(30.0, 40.0), (10.0, 20.0)])
    assert out == [(5.0, 6.0, "a"), (15.0, 16.0, "b"), (25.0, 26.0, "c")]


def test_retime_for_cuts_ignores_cuts_the_burn_would_skip() -> None:
    from shared.livestream_subtitles import retime_for_cuts

    # burn 只剪完整落在 [start, end] 內的段落（90 秒試片時範圍外的 --cut 自動略過）
    cues = [(10.0, 12.0, "a"), (80.0, 85.0, "b")]
    assert retime_for_cuts(cues, start=100.0, end=190.0, cuts=[(150.0, 200.0)]) == cues
    assert retime_for_cuts(cues, start=100.0, end=None, cuts=[(50.0, 120.0)]) == cues


def test_build_final_srt_renumbers_and_reports() -> None:
    from shared.livestream_subtitles import build_final_srt

    # 2026-11-19 那場的實際剪接參數：display 時間軸上的中場休息是 4643.1–4939.5
    display = (
        "1\n01:17:20,000 --> 01:17:23,000\n好 我就停止\n\n"
        "2\n01:20:00,000 --> 01:20:03,000\n休息中的幻覺\n\n"
        "3\n01:22:20,500 --> 01:22:24,500\n大家陸陸續續\n都回來了\n"
    )
    text, stats = build_final_srt(display, start=597.3, end=7647.3, cuts=[(5240.4, 5536.8)])
    assert text == (
        "1\n01:17:20,000 --> 01:17:23,000\n好 我就停止\n\n"
        "2\n01:17:24,100 --> 01:17:28,100\n大家陸陸續續\n都回來了\n"
    )
    assert stats.source_cues == 3
    assert stats.dropped_in_cuts == 1
    assert stats.output_cues == 2
    assert round(stats.removed_seconds, 3) == 296.4


def test_default_final_srt_name() -> None:
    assert burn.default_final_srt(Path("b/display-v3.srt")) == Path("b/final-v3.srt")
    assert burn.default_final_srt(Path("b/字幕.srt")) == Path("b/final-字幕.srt")


_DISPLAY_TWO_CUES = "1\n00:00:10,000 --> 00:00:12,000\na\n\n2\n00:01:30,000 --> 00:01:35,000\nb\n"
_FINAL_TWO_CUES = "1\n00:00:10,000 --> 00:00:12,000\na\n\n2\n00:01:00,000 --> 00:01:05,000\nb\n"


def test_final_srt_subcommand_writes_next_to_display_by_default(tmp_path: Path) -> None:
    display = tmp_path / "display-v1.srt"
    display.write_text(_DISPLAY_TWO_CUES, encoding="utf-8")
    args = ["final-srt", "--srt", str(display), "--start", "100", "--cut", "150-180"]
    assert burn.main(args) == 0
    assert (tmp_path / "final-v1.srt").read_text(encoding="utf-8") == _FINAL_TWO_CUES


def _fake_ffmpeg(monkeypatch) -> list[list[str]]:
    calls: list[list[str]] = []
    monkeypatch.setattr(burn.shutil, "which", lambda _name: "ffmpeg")
    monkeypatch.setattr(burn.subprocess, "run", lambda cmd, **_kw: calls.append(cmd))
    return calls


def test_burn_full_run_also_writes_final_srt(tmp_path: Path, monkeypatch) -> None:
    calls = _fake_ffmpeg(monkeypatch)
    display = tmp_path / "display-v2.srt"
    display.write_text(_DISPLAY_TWO_CUES, encoding="utf-8")
    args = ["burn", "--video", str(tmp_path / "v.mp4"), "--srt", str(display)]
    args += ["--start", "100", "--cut", "150-180", "--out", str(tmp_path / "o.mp4")]
    assert burn.main(args) == 0
    assert len(calls) == 1
    assert (tmp_path / "final-v2.srt").read_text(encoding="utf-8") == _FINAL_TWO_CUES


def test_burn_preview_does_not_write_final_srt(tmp_path: Path, monkeypatch) -> None:
    calls = _fake_ffmpeg(monkeypatch)
    display = tmp_path / "display-v2.srt"
    display.write_text(_DISPLAY_TWO_CUES, encoding="utf-8")
    args = ["burn", "--video", str(tmp_path / "v.mp4"), "--srt", str(display)]
    args += ["--start", "100", "--cut", "150-180", "--preview-seconds", "90"]
    args += ["--out", str(tmp_path / "preview.mp4")]
    assert burn.main(args) == 0
    assert len(calls) == 1
    assert not (tmp_path / "final-v2.srt").exists()
