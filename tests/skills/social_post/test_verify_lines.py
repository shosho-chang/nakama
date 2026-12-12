"""verify_lines.py：每一句原話在不在字幕裡、誰講的、有沒有落在可疑 cue 上。"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[3]
_SCRIPT = _REPO_ROOT / ".claude" / "skills" / "social-post" / "scripts" / "verify_lines.py"


def _load():
    spec = importlib.util.spec_from_file_location("verify_lines_under_test", _SCRIPT)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


vl = _load()

SRT = """1
00:00:01,000 --> 00:00:03,000
今天邀請到的來賓是我的老朋友

2
00:00:10,000 --> 00:00:12,000
我做超多功課的啊

3
00:00:12,000 --> 00:00:15,000
如果你是為了賺錢而賺錢的話

4
00:00:15,000 --> 00:00:17,000
你其實賺不了大錢

5
00:00:17,000 --> 00:00:19,000
對對對沒錯
"""

PROSE = """# 逐字稿

**張修修**：我做超多功課的啊。

**毛巾**：如果你是為了賺錢而賺錢的話。你其實賺不了大錢。對對對沒錯。
"""


@pytest.fixture
def episode(tmp_path: Path):
    ep = tmp_path / "20990101 測試"
    ep.mkdir()
    (ep / "transcript.srt").write_text(SRT, encoding="utf-8")
    (ep / "transcript_prose.md").write_text(PROSE, encoding="utf-8")
    (ep / "transcript_prose_suspect.json").write_text(
        json.dumps([{"cue": 5, "margin_db": -1.5}]), encoding="utf-8"
    )
    return vl.Episode(ep)


def test_host_line_is_found_and_attributed(episode):
    v = episode.check("我: 我做超多功課的啊")
    assert v.ok
    assert "P1·張修修" in v.where


def test_punctuation_and_cue_boundaries_are_ignored(episode):
    v = episode.check("賓: 如果你是為了賺錢而賺錢的話，你其實賺不了大錢")
    assert v.ok
    assert "cue#3–4" in v.where


def test_missing_line_is_reported(episode):
    v = episode.check("他從來沒有講過這一句")
    assert not v.ok
    assert v.problems == ("字幕裡找不到",)


def test_wrong_speaker_is_reported(episode):
    v = episode.check("我: 你其實賺不了大錢")
    assert not v.ok
    assert any("預期是張修修講的" in p for p in v.problems)
    v = episode.check("賓: 我做超多功課的啊")
    assert not v.ok
    assert any("預期是來賓講的" in p for p in v.problems)


def test_suspect_cue_is_reported(episode):
    v = episode.check("對對對沒錯")
    assert not v.ok
    assert any("兩人同時出聲" in p for p in v.problems)


def test_outside_body_lists_intro_narration(episode):
    assert [n for n, _ts, _text in episode.outside_body()] == [1]


def test_intro_narration_counts_as_the_host(episode):
    for line in ("今天邀請到的來賓是我的老朋友", "我: 今天邀請到的來賓是我的老朋友"):
        v = episode.check(line)
        assert v.ok
        assert v.where.endswith("旁白")


def test_intro_narration_is_not_the_guest(episode):
    v = episode.check("賓: 今天邀請到的來賓是我的老朋友")
    assert not v.ok
    assert any("片頭片尾旁白" in p for p in v.problems)


def test_line_spanning_two_speakers_is_not_the_hosts(episode):
    v = episode.check("我: 我做超多功課的啊如果你是為了賺錢")
    assert not v.ok
    assert "P1·張修修、P2·毛巾" in v.where


def test_repeated_line_passes_if_any_occurrence_fits(tmp_path):
    ep = tmp_path / "20990102 重複"
    ep.mkdir()
    srt = "\n\n".join(
        f"{n}\n00:00:0{n},000 --> 00:00:0{n},900\n{text}"
        for n, text in enumerate(["真的是這樣沒錯", "我覺得很有道理", "真的是這樣沒錯"], 1)
    )
    (ep / "transcript.srt").write_text(srt + "\n", encoding="utf-8")
    (ep / "transcript_prose.md").write_text(
        "**毛巾**：真的是這樣沒錯。\n\n**張修修**：我覺得很有道理。真的是這樣沒錯。\n",
        encoding="utf-8",
    )
    v = vl.Episode(ep).check("我: 真的是這樣沒錯")
    assert v.ok
    assert v.where.endswith("P2·張修修 ×2")


def test_too_short_to_verify(episode):
    v = episode.check("我: 對對")
    assert not v.ok
    assert "太短" in v.problems[0]


def test_stale_transcript_is_refused(tmp_path, capsys):
    ep = tmp_path / "20990103 舊稿"
    ep.mkdir()
    (ep / "transcript.srt").write_text(SRT, encoding="utf-8")
    (ep / "transcript_prose.md").write_text(
        "**張修修**：我做超多功課的啊。\n\n**毛巾**：這一句字幕裡後來改掉了。\n", encoding="utf-8"
    )
    with pytest.raises(vl.TranscriptMismatch, match="從 cue #3 開始不同"):
        vl.Episode(ep)
    lines = tmp_path / "lines.txt"
    lines.write_text("我: 我做超多功課的啊\n", encoding="utf-8")
    assert vl.main([str(ep), str(lines)]) == 2
    assert "對不上" in capsys.readouterr().out


def test_missing_transcript_exits_2_without_traceback(tmp_path, capsys):
    ep = tmp_path / "20990104 沒逐字稿"
    ep.mkdir()
    (ep / "transcript.srt").write_text(SRT, encoding="utf-8")
    lines = tmp_path / "lines.txt"
    lines.write_text("我: 我做超多功課的啊\n", encoding="utf-8")
    assert vl.main([str(ep), str(lines)]) == 2
    assert "查不了" in capsys.readouterr().out
    empty = tmp_path / "20990105 沒字幕"
    empty.mkdir()
    assert vl.main([str(empty), str(lines)]) == 2


def test_cli_exit_code(episode, tmp_path, capsys):
    ep = tmp_path / "20990101 測試"
    good = tmp_path / "good.txt"
    good.write_text("# 註解\n\n我: 我做超多功課的啊\n賓: 你其實賺不了大錢\n", encoding="utf-8")
    assert vl.main([str(ep), str(good)]) == 0
    bad = tmp_path / "bad.txt"
    bad.write_text("我: 你其實賺不了大錢\n", encoding="utf-8")
    assert vl.main([str(ep), str(bad)]) == 1
    assert "1 句要處理" in capsys.readouterr().out
