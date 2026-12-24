"""social_lint.py 的人稱、敘事距離、長度與小標檢查（SKILL.md〈格式〉〈句子〉）。

禁用詞黑名單來自 gitignored 的風格側寫，CI 上沒有——這裡把它換成空清單，
只測這支自己的規則。
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[3]
_SCRIPT = _REPO_ROOT / ".claude" / "skills" / "social-post" / "scripts" / "social_lint.py"
ZWSP = "\u200b"


def _load():
    spec = importlib.util.spec_from_file_location("social_lint_under_test", _SCRIPT)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


lint = _load()


@pytest.fixture(autouse=True)
def _no_profile(monkeypatch):
    monkeypatch.setattr(lint, "_load_zeros", lambda: [])


def _post(paragraphs: list[str]) -> str:
    return f"\n{ZWSP}\n".join(paragraphs) + "\n"


def _messages(text: str, level: str) -> list[str]:
    return [m for lv, m in lint.check(text, platform="fb", source=None) if lv == level]


def _filler(n: int, sentence: str) -> list[str]:
    return [sentence] * n


FIRST_PERSON = "我在訪談裡問了他這個問題，聽完之後我覺得這件事其實比我原本想的還要更深入一些。"
THIRD_PERSON = "來賓在節目裡分享了他這幾年的轉變，還有他們夫妻一路走過來遇到的各種困難與選擇。"


def test_post_without_singular_i_fails():
    fails = _messages(_post(_filler(24, THIRD_PERSON)), "FAIL")
    assert any("第一人稱" in m for m in fails)


def test_we_does_not_count_as_i():
    text = _post(_filler(24, THIRD_PERSON.replace("來賓", "我們")))
    assert any("第一人稱" in m for m in _messages(text, "FAIL"))


def test_i_inside_quotes_does_not_count():
    quoted = (
        "來賓在節目裡說：「我以前完全沒有想過這件事會變成現在這個樣子」，然後他就繼續往下講了。"
    )
    assert any("第一人稱" in m for m in _messages(_post(_filler(24, quoted)), "FAIL"))


def test_first_person_post_passes_the_person_check():
    results = lint.check(_post(_filler(24, FIRST_PERSON)), platform="fb", source=None)
    assert not any("第一人稱" in m or "／千字" in m for _lv, m in results)


def test_sparse_i_is_not_flagged():
    """修修 2026-12-20：貼文裡的「我」只有開頭的關係與他問的問題，比他的真貼文少是對的。
    所以只擋「全篇沒有我」，不再對密度發 WARN。"""
    once = FIRST_PERSON.replace("我覺得", "覺得").replace("比我", "比")
    results = lint.check(_post([once] + _filler(23, THIRD_PERSON)), platform="fb", source=None)
    assert not any("第一人稱" in m or "／千字" in m for _lv, m in results)


def test_dialogue_replay_warns():
    replay = "他說這個時代就是要創業，我當場接了一句，他後來也把話收斂了一下才繼續往下講這件事。"
    warns = _messages(_post(_filler(23, FIRST_PERSON) + [replay]), "WARN")
    assert any("對話轉播" in m for m in warns)


def test_retelling_does_not_trip_the_replay_check():
    retold = "他們那時候其實很迷惘，於是到處探索，我聽完之後覺得這個轉變其實是更深入了一層。"
    warns = _messages(_post(_filler(24, retold)), "WARN")
    assert not any("對話轉播" in m for m in warns)


def test_too_many_long_quotes_warns():
    quote = "他說：「這是一句超過八個中文字的來賓原話引句」，我聽了之後也覺得這句話講得很有道理。"
    warns = _messages(_post(_filler(24, quote)), "WARN")
    assert any("引句" in m for m in warns)


def test_person_checks_do_not_apply_to_ig():
    results = lint.check(_post(_filler(24, THIRD_PERSON)), platform="ig", source=None)
    assert not any("第一人稱" in m for _lv, m in results)


def test_long_quote_may_come_from_any_source(tmp_path):
    quote = "要好好呵護自己愛跑步的心"
    text = _post(
        _filler(23, FIRST_PERSON) + [f"我最喜歡他講的一句話是「{quote}」，這句話我記了很久。"]
    )
    transcript = tmp_path / "transcript_prose.md"
    transcript.write_text("**來賓**：今天聊的是別的事情。\n", encoding="utf-8")
    narration = tmp_path / "description-full.txt"
    narration.write_text(f"他常說{quote}。\n", encoding="utf-8")

    def quote_fails(source):
        results = lint.check(text, platform="fb", source=source)
        return [m for lv, m in results if lv == "FAIL" and "引號內容" in m]

    assert quote_fails(str(transcript))
    assert not quote_fails([str(transcript), str(narration)])


def test_a_short_post_is_not_padded():
    """修修 2026-12-23：重點講完就好，不設字數與段數下限。"""
    fails = _messages(_post(_filler(12, FIRST_PERSON)), "FAIL")
    assert not any("字數" in m or "段落數" in m for m in fails)


def test_a_post_longer_than_his_longest_fails():
    text = _post(_filler(30, FIRST_PERSON + "所以我們又多聊了一些他在這段時間裡遇到的事情。"))
    assert any("中文字數" in m for m in _messages(text, "FAIL"))


# --- 小標（▍）-------------------------------------------------------------


def _with_headings(body: list[str], headings: dict[int, str]) -> str:
    """在 body 的第 i 段前面插一個小標。"""
    out: list[str] = []
    for i, para in enumerate(body):
        if i in headings:
            out.append(headings[i])
        out.append(para)
    return _post(out)


def test_headings_do_not_count_as_paragraphs():
    body = _filler(lint.PARAS_MAX, "我在訪談裡問了他這個問題，聽完之後我覺得很有收穫。")
    text = _with_headings(body, {3: "▍他原本的路", 9: "▍我想問他的事", 15: "▍這集還聊了什麼"})
    assert not any("段落數" in m for m in _messages(text, "FAIL"))
    assert any("段落數" in m for m in _messages(_post(body + body[:1]), "FAIL"))


def test_clean_headings_pass():
    text = _with_headings(
        _filler(24, FIRST_PERSON), {4: "▍從研華副理到全家搬回台南", 10: "▍我想問他的事"}
    )
    assert not any("小標" in m or "▍" in m for m in _messages(text, "FAIL"))


def test_heading_longer_than_one_claim_fails():
    text = _with_headings(
        _filler(24, FIRST_PERSON), {4: "▍他是怎麼從一個上班族一步一步走到現在這個樣子的整個過程"}
    )
    assert any("小標超過" in m for m in _messages(text, "FAIL"))


def test_heading_must_be_followed_by_body():
    stacked = _post(
        _filler(12, FIRST_PERSON) + ["▍第一個小標", "▍第二個小標"] + _filler(12, FIRST_PERSON)
    )
    assert any("底下沒有內文" in m for m in _messages(stacked, "FAIL"))
    last = _post(_filler(24, FIRST_PERSON) + ["▍結尾的小標"])
    assert any("底下沒有內文" in m for m in _messages(last, "FAIL"))


def test_heading_takes_no_trailing_punctuation_or_leading_space():
    period = _with_headings(_filler(24, FIRST_PERSON), {4: "▍我想問他的事。"})
    assert any("結尾不加標點" in m for m in _messages(period, "FAIL"))
    spaced = _with_headings(_filler(24, FIRST_PERSON), {4: "▍ 我想問他的事"})
    assert any("不空格" in m for m in _messages(spaced, "FAIL"))


def test_too_many_headings_fail():
    heads = {i: f"▍第{i}個小標" for i in range(1, 2 * (lint.HEADINGS_MAX + 1), 2)}
    assert any(
        "小標" in m and "超過" in m
        for m in _messages(_with_headings(_filler(24, FIRST_PERSON), heads), "FAIL")
    )


def test_heading_mark_is_not_used_inside_body():
    text = _post(_filler(23, FIRST_PERSON) + ["我覺得這一段▍很重要，所以我多講了一次。"])
    assert any("只放在小標" in m for m in _messages(text, "FAIL"))


def test_the_post_must_ask_for_a_keyword_no_other_episode_uses(tmp_path):
    mine, other = tmp_path / "20261225 乙", tmp_path / "20261218 甲"
    for episode in (mine, other):
        (episode / "repurpose").mkdir(parents=True)
    line = "想聽完整節目的話，在底下留言「第二曲線」，我把連結傳給你。"
    assert "沒有請讀者留言" in lint.check_keyword("我們下次見。", mine)[0][1]
    assert lint.check_keyword(line, mine) == []
    (other / "repurpose" / "fb.md").write_text(line, encoding="utf-8")
    assert "20261218 甲" in lint.check_keyword(line, mine)[0][1]
