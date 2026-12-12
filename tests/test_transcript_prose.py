# ruff: noqa: E501  — 斷言含 CJK 長行，折行反而更難讀。
"""run_transcript_prose 純函數測試（SRT → 分講者人讀逐字稿）。

音檔相關（mic 偵測 / Viterbi 判定）由 shared/speaker_assign 自己的測試涵蓋；
本檔測的是「拿到詞級講者之後，怎麼把 cue 併成段落、停頓怎麼變標點」。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from run_transcript_prose import (  # noqa: E402
    CUE_PAUSES,
    CUE_PERIOD_SILENCE,
    _binds,
    _cue_speaker,
    _cue_word_ranges,
    _drop_intro_outro_cues,
    _finish,
    _forward_fill,
    _parse_srt,
    _separator,
    _spaces_to_commas,
    _timing_mode,
    build_paragraphs,
    cue_boundary_silences,
    cue_margins_db,
    cue_source_spans,
    cue_tokens,
    render_markdown,
    trust_decisive_cues,
)


def _w(word, start, end):
    return {"word": word, "start": start, "end": end}


def _cues_from(specs):
    """[(t0, t1, text)] 原樣回傳（可讀性用）。"""
    return list(specs)


# --- SRT 解析 ---------------------------------------------------------------


def test_parse_srt_basic():
    text = "1\n00:00:04,658 --> 00:00:08,679\n我也常 常聽老師\n\n2\n00:00:08,679 --> 00:00:10,859\n去上節目\n"
    assert _parse_srt(text) == [
        (4.658, 8.679, "我也常 常聽老師"),
        (8.679, 10.859, "去上節目"),
    ]


def test_parse_srt_multiline_cue_joined():
    text = "1\n00:00:00,000 --> 00:00:02,000\n第一行\n第二行\n"
    assert _parse_srt(text)[0][2] == "第一行 第二行"


# --- cue ↔ 詞對應 -----------------------------------------------------------


def test_cue_word_ranges_by_time_containment():
    words = [_w("甲", 0.0, 0.5), _w("乙", 0.6, 1.0), _w("丙", 2.0, 2.5)]
    cues = _cues_from([(0.0, 1.0, "甲乙"), (2.0, 2.5, "丙")])
    assert _cue_word_ranges(cues, words) == [[0, 1], [2]]


def test_cue_word_ranges_skips_words_without_timestamps():
    words = [_w("甲", 0.0, 0.5), {"word": "乙", "start": None, "end": None}, _w("丙", 0.6, 1.0)]
    cues = _cues_from([(0.0, 1.0, "甲丙")])
    assert _cue_word_ranges(cues, words) == [[0, 2]]


def test_cue_word_ranges_empty_when_no_word_fits():
    words = [_w("甲", 10.0, 10.5)]
    assert _cue_word_ranges(_cues_from([(0.0, 1.0, "無聲")]), words) == [[]]


# --- 講者判定（時長加權多數決）----------------------------------------------


def test_cue_speaker_duration_weighted_not_word_count():
    # 三個短詞是 speaker1、一個長詞是 speaker0 → 講的時間長的贏
    words = [_w("啊", 0.0, 0.1), _w("嗯", 0.1, 0.2), _w("喔", 0.2, 0.3), _w("長句", 0.3, 3.0)]
    assert _cue_speaker([0, 1, 2, 3], [1, 1, 1, 0], words) == 0


def test_cue_speaker_none_when_no_evidence():
    words = [_w("甲", 0.0, 0.5)]
    assert _cue_speaker([0], [None], words) is None


# --- 停頓 → 標點 -------------------------------------------------------------


def test_spaces_to_commas_only_between_cjk():
    assert _spaces_to_commas("今天很好 明天也不錯") == "今天很好，明天也不錯"
    assert _spaces_to_commas("用 AI 工具") == "用 AI 工具"  # 中英交界的空格留著
    assert _spaces_to_commas("machine learning") == "machine learning"


def test_spaces_inside_a_word_get_no_comma():
    """停頓 ≠ 句讀：0.3s 換氣常落在詞中間，下逗號會讓讀者卡住甚至讀反。

    這四個都是 2026-07-28 三份 review 報告實際抓到的句子。
    """
    assert _spaces_to_commas("反方的意 見") == "反方的意見"
    assert _spaces_to_commas("認知儲 備") == "認知儲備"
    assert _spaces_to_commas("不 過這個有機會") == "不過這個有機會"  # 曾被讀成否定
    assert _spaces_to_commas("我也常 常聽") == "我也常常聽"


def test_period_demoted_after_connective():
    # 換氣停頓落在連接詞後面 → 句號會把句子腰斬成殘句，降級成逗號
    assert _separator("我們會因為", "想說你只聽了", 1.0) == "，"
    assert _separator("大家都很關心但", "我想要聊", 1.0) == "，"
    # 正常結尾照給句號；停頓不夠長就給逗號／不給
    assert _separator("這樣就好了", "然後呢", 1.0) == "。"
    assert _separator("這樣就好了", "然後呢", 0.4) == "，"
    assert _separator("這樣就好了", "然後呢", 0.1) == ""


def test_no_punctuation_inside_a_bound_phrase():
    # jieba 認為「生命的｜起源」是合法邊界，但「的」黏著後面的名詞
    assert _separator("你是對生命的", "起源很有興趣", 1.0) == ""
    assert _separator("這些都是蠻高階", "的認知能力", 1.0) == ""
    assert _separator("你還是比", "認真做當下的事情", 0.4) == ""
    assert _binds("有空閒的", "時候") is True
    assert _binds("這樣就好了", "然後呢") is False
    # 「對」既是介詞也是應答詞，刻意不收——收了會吃掉「對，我兒子喜歡騎」
    assert _binds("對", "我兒子喜歡騎") is False


def test_period_floor_prevents_endless_comma_run():
    # 連接詞降級規則不能無限降——太久沒句號就強制留一個
    short_tail = "話" * 20 + "還有"
    long_tail = "話" * 200 + "還有"
    assert _separator(short_tail, "下一句", 1.0) == "，"
    assert _separator(long_tail, "下一句", 1.0) == "。"


def test_finish_adds_period_and_question_mark():
    assert _finish("今天很好") == "今天很好。"
    assert _finish("你懂我意思嗎") == "你懂我意思嗎？"
    assert _finish("是這樣呢") == "是這樣呢？"
    assert _finish("結尾有逗號，") == "結尾有逗號。"
    assert _finish("   ") == ""


def test_finish_detects_question_word_not_only_final_particle():
    # 實跑抓到的漏網：「今天是講什麼書」沒有語氣詞但是問句
    assert _finish("今天是講什麼書") == "今天是講什麼書？"
    assert _finish("小孩怎麼辦") == "小孩怎麼辦？"


def test_finish_ignores_question_word_far_from_the_end():
    # 疑問詞在段落前段、結尾是陳述 → 不能誤判成問句（窗口只看最後 8 字）
    assert (
        _finish("我不知道他在說什麼那件事後來就這樣結束了")
        == "我不知道他在說什麼那件事後來就這樣結束了。"
    )


def _two_cue_case(next_start):
    """一位講者、兩個 cue，第二個 cue 起始時間可調 → 驗停頓門檻。"""
    words = [_w("甲", 0.0, 0.3), _w("乙", next_start, next_start + 0.3)]
    cues = _cues_from([(0.0, 0.3, "前段"), (next_start, next_start + 0.3, "後段")])
    ranges = _cue_word_ranges(cues, words)
    return build_paragraphs(cues, [0, 0], ranges, words)


def test_long_pause_between_cues_becomes_period():
    # est_gap: speak_end = 0.0 + min(0.3, 0.28+0.12) = 0.3 → gap = 1.0-0.3 = 0.7 ≥ 0.6
    assert _two_cue_case(1.0) == [(0, "前段。後段。")]


def test_medium_pause_between_cues_becomes_comma():
    # gap = 0.7 - 0.3 = 0.4 → 落在 0.3–0.6
    assert _two_cue_case(0.7) == [(0, "前段，後段。")]


def test_short_pause_between_cues_joins_directly():
    # gap = 0.35 - 0.3 = 0.05 → cue 是字數上限切的，不是停頓，直接相連
    assert _two_cue_case(0.35) == [(0, "前段後段。")]


# --- 段落結構 ---------------------------------------------------------------


def test_speaker_change_always_starts_new_paragraph():
    words = [_w("問", 0.0, 0.3), _w("答", 0.35, 0.65)]
    cues = _cues_from([(0.0, 0.3, "今天是講什麼書"), (0.35, 0.65, "講 AI 對大腦的影響")])
    ranges = _cue_word_ranges(cues, words)
    # 停頓極短，但換人一定換段（不會被「直接相連」規則併掉）
    assert build_paragraphs(cues, [0, 1], ranges, words) == [
        (0, "今天是講什麼書？"),
        (1, "講 AI 對大腦的影響。"),
    ]


def test_cue_without_speaker_evidence_inherits_previous():
    words = [_w("甲", 0.0, 0.3), _w("乙", 0.35, 0.65)]
    cues = _cues_from([(0.0, 0.3, "有證據"), (0.35, 0.65, "沒證據")])
    ranges = _cue_word_ranges(cues, words)
    assert build_paragraphs(cues, [1, None], ranges, words) == [(1, "有證據沒證據。")]


def test_leading_cue_without_speaker_is_dropped():
    # 第一個 cue 就沒有講者證據（純環境音）→ 沒有人可以掛，跳過而非亂猜
    words = [_w("甲", 0.0, 0.3), _w("乙", 0.35, 0.65)]
    cues = _cues_from([(0.0, 0.3, "環境音"), (0.35, 0.65, "真的話")])
    ranges = _cue_word_ranges(cues, words)
    assert build_paragraphs(cues, [None, 0], ranges, words) == [(0, "真的話。")]


def test_long_turn_splits_on_long_pause_only_when_paragraph_is_thick():
    long_text = "話" * 300
    words = [_w("甲", 0.0, 0.3), _w("乙", 0.5, 0.8), _w("丙", 3.0, 3.3)]
    cues = _cues_from([(0.0, 0.3, long_text), (0.5, 0.8, long_text), (3.0, 3.3, "新段")])
    ranges = _cue_word_ranges(cues, words)
    paras = build_paragraphs(cues, [0, 0, 0], ranges, words)
    # 前兩 cue 併成一段（停頓 0.2s 不夠長），第三個 cue 停頓 2.4s 且前段已 600 字 → 另起
    assert len(paras) == 2
    assert paras[1] == (0, "新段。")


def test_short_paragraph_not_split_even_on_long_pause():
    words = [_w("甲", 0.0, 0.3), _w("乙", 5.0, 5.3)]
    cues = _cues_from([(0.0, 0.3, "短段"), (5.0, 5.3, "後面")])
    ranges = _cue_word_ranges(cues, words)
    # 停頓很長但段落才 2 字 → 用句號接，不碎成兩段
    assert build_paragraphs(cues, [0, 0], ranges, words) == [(0, "短段。後面。")]


def test_empty_cue_text_ignored():
    words = [_w("甲", 0.0, 0.3), _w("乙", 0.35, 0.65)]
    cues = _cues_from([(0.0, 0.3, ""), (0.35, 0.65, "有字")])
    ranges = _cue_word_ranges(cues, words)
    assert build_paragraphs(cues, [0, 0], ranges, words) == [(0, "有字。")]


def test_keep_spaces_leaves_pause_spaces_alone():
    words = [_w("甲", 0.0, 0.3)]
    cues = _cues_from([(0.0, 0.3, "今天很好 明天也不錯")])
    ranges = _cue_word_ranges(cues, words)
    assert build_paragraphs(cues, [0], ranges, words, keep_spaces=True) == [
        (0, "今天很好 明天也不錯。")
    ]
    assert build_paragraphs(cues, [0], ranges, words) == [(0, "今天很好，明天也不錯。")]


# --- 輸出 -------------------------------------------------------------------


def test_render_markdown_labels_speakers():
    md = render_markdown([(0, "問句。"), (1, "答句。")], {0: "張修修", 1: "謝伯讓"})
    assert md == "**張修修**：問句。\n\n**謝伯讓**：答句。"


def test_render_markdown_falls_back_for_unknown_speaker():
    assert render_markdown([(2, "話。")], {0: "A", 1: "B"}) == "**講者2**：話。"


# --- vault 防護 -------------------------------------------------------------


def test_write_vault_refuses_when_vault_root_missing(tmp_path, monkeypatch):
    """vault 路徑不存在 → 停，不能讓 mkdir(parents=True) 生出影子目錄。

    在 sibling worktree 跑時 .env 讀不到（VAULT_PATH 只在主倉庫），vault_path
    會退回 config.yaml 的 VPS 路徑，Windows 上就變成 E:/home/... 這種影子目錄。
    """
    import run_transcript_prose as rtp

    import shared.config
    import shared.obsidian_writer

    ghost = tmp_path / "home" / "Shosho LifeOS"
    monkeypatch.setattr(shared.config, "get_vault_path", lambda: ghost)

    def _boom(*a, **kw):  # write_page 不該被呼叫到
        raise AssertionError("vault root 不存在時不可以動手寫檔")

    monkeypatch.setattr(shared.obsidian_writer, "write_page", _boom)

    with pytest.raises(SystemExit) as exc:
        rtp._write_vault("body", episode_dir=tmp_path / "ep", host="H", guest="G", slug=None)
    assert "vault 路徑不存在" in str(exc.value)
    assert not ghost.exists()


def test_forward_fill_carries_speaker_across_gaps():
    assert _forward_fill([0, None, None, 1, None]) == [0, 0, 0, 1, 1]


def test_forward_fill_leaves_leading_unknowns_alone():
    # 開頭就沒有證據 → 沒有人可承接，維持 None（由 build_paragraphs 丟棄）
    assert _forward_fill([None, None, 1]) == [None, None, 1]


# --- 片頭片尾不得併入鄰近段落 -------------------------------------------------
#
# 片頭片尾沒有機位也沒有 mic 分軌，投影之後那些詞全部被丟掉，於是那幾個 cue 沒有
# 任何講者證據——`_forward_fill` 與 `build_paragraphs` 都會讓它承接**前一個** cue
# 的講者。片頭僥倖沒事（前面沒有「前一位」），片尾就把主持人錄的 outro 掛到來賓
# 名下：2026-09-12 20260721 呂冠緯 的最後一段是「…以上就是冠緯以及均一教育平台的
# 故事希望對你有幫助推薦大家可以…」，整段旁白都不是來賓講的。


def _cmap(intro_outro: list[tuple[float, float]]) -> dict:
    return {
        "segments": [{"master_start_sec": 0.0, "master_end_sec": 1000.0, "source_start_sec": 0.0}],
        "unconformable": [
            {"master_start_sec": t0, "master_end_sec": t1, "origin": "intro_outro"}
            for t0, t1 in intro_outro
        ],
    }


def test_outro_cues_are_dropped_not_absorbed():
    cues = [
        (10.0, 12.0, "謝謝修修"),
        (12.0, 14.0, "感謝"),
        (14.0, 16.0, "以上就是冠緯以及均一教育平台的故事"),
        (16.0, 18.0, "希望對你有幫助"),
    ]
    kept, numbers = _drop_intro_outro_cues(_cmap([(0.0, 5.0), (14.0, 30.0)]), cues)

    # 主體收在「謝謝修修 感謝」，後面兩句 outro 旁白整段不見——不是改掛主持人，
    # 是根本不屬於逐字稿（片頭片尾沒有機位，講者判定對它不成立）。
    assert [text for _t0, _t1, text in kept] == ["謝謝修修", "感謝"]
    assert numbers == [1, 2]


def test_a_cue_straddling_the_cut_stays_when_most_of_it_is_body():
    """判準是過半，不是碰到就丟——成品字幕可能剛好跨在剪接點上。"""
    cues = [(10.0, 14.0, "主體最後一句")]
    kept, numbers = _drop_intro_outro_cues(_cmap([(13.0, 30.0)]), cues)

    assert kept == cues
    assert numbers == [1]


def test_cue_numbers_stay_addressable_to_the_original_srt():
    """可疑 cue 報告指的是原始 SRT 的編號；拿掉片頭之後位置索引就不等於編號了。"""
    cues = [
        (0.0, 4.0, "片頭旁白"),
        (10.0, 12.0, "第一句"),
        (12.0, 14.0, "第二句"),
    ]
    kept, numbers = _drop_intro_outro_cues(_cmap([(0.0, 5.0)]), cues)

    assert [text for _t0, _t1, text in kept] == ["第一句", "第二句"]
    assert numbers == [2, 3]


def test_without_any_intro_outro_every_cue_is_kept():
    cues = [(0.0, 2.0, "一"), (2.0, 4.0, "二")]
    kept, numbers = _drop_intro_outro_cues(_cmap([]), cues)

    assert kept == cues
    assert numbers == [1, 2]


def test_the_outro_would_otherwise_land_on_the_previous_speaker():
    """對照組：不先拿掉，片尾就是會被掛到最後一位講者身上。"""
    cues = [
        (10.0, 12.0, "謝謝修修"),
        (14.0, 16.0, "以上就是冠緯以及均一教育平台的故事"),
    ]
    words = [{"start": 10.0, "end": 12.0, "word": "謝謝修修"}]
    ranges = _cue_word_ranges(cues, words)
    speakers = _forward_fill([_cue_speaker(idx, [1], words) for idx in ranges])
    paragraphs = build_paragraphs(cues, speakers, ranges, words)

    assert "均一教育平台" in paragraphs[-1][1]

    kept, _numbers = _drop_intro_outro_cues(_cmap([(13.0, 30.0)]), cues)
    kept_ranges = _cue_word_ranges(kept, words)
    kept_speakers = _forward_fill([_cue_speaker(idx, [1], words) for idx in kept_ranges])
    cleaned = build_paragraphs(kept, kept_speakers, kept_ranges, words)

    assert all("均一教育平台" not in text for _spk, text in cleaned)


# --- 句級模式：沒有 words.json，cue 自己當時間單位 ------------------------------
#
# ADR-063 之後字幕只釋出句級時間，`subs/words.json` 不再產生。這支腳本原本硬性
# 要求它，9 月以後的集數全部洗不出逐字稿（2026-12-06 20261128 毛巾）。


def _env(seconds: float, loud: list[tuple[int, float, float]]):
    """合成兩軌 mic 的能量包絡：`loud` 是 (軌, 起, 迄)，其餘時間趴在噪音底。"""
    import numpy as np

    from shared.speaker_assign import FRAME_SEC

    env = np.full((2, int(round(seconds / FRAME_SEC))), 1e-4)
    for mic, t0, t1 in loud:
        env[mic, int(round(t0 / FRAME_SEC)) : int(round(t1 / FRAME_SEC))] = 0.1
    return env


def _cut_cmap(segments, *, offset=0.0, intro_outro=()):
    """segments: [(成品起, 成品迄, 來源起)]。"""
    return {
        "sources": {"audio": {"path": "normalized.wav", "offset_sec": offset}},
        "segments": [
            {"master_start_sec": m0, "master_end_sec": m1, "source_start_sec": src}
            for m0, m1, src in segments
        ],
        "unconformable": [
            {"master_start_sec": t0, "master_end_sec": t1, "origin": "intro_outro"}
            for t0, t1 in intro_outro
        ],
    }


def test_cue_mode_puts_a_comma_at_every_cue_boundary():
    """句級時間戳首尾相接，量不到停頓——但句級 cue 多半就是一個子句。"""
    cues = [(0.0, 1.0, "今天很開心"), (1.0, 2.0, "我們來聊聊")]
    paras = build_paragraphs(cues, [0, 0], [[], []], [], gaps=[0.0, 0.0], scale=CUE_PAUSES)
    assert paras == [(0, "今天很開心，我們來聊聊。")]


def test_cue_mode_measured_silence_turns_the_comma_into_a_period():
    cues = [(0.0, 1.0, "今天很開心"), (1.0, 2.0, "我們來聊聊")]
    paras = build_paragraphs(
        cues, [0, 0], [[], []], [], gaps=[0.0, CUE_PERIOD_SILENCE], scale=CUE_PAUSES
    )
    assert paras == [(0, "今天很開心。我們來聊聊。")]


def test_cue_mode_still_keeps_a_bound_phrase_together():
    """邊界預設給逗號，但字數上限切出來的 cue 會把詞組腰斬——黏著詞閘照樣要過。"""
    cues = [(0.0, 1.0, "這是我的"), (1.0, 2.0, "朋友")]
    paras = build_paragraphs(cues, [0, 0], [[], []], [], gaps=[0.0, 0.0], scale=CUE_PAUSES)
    assert paras == [(0, "這是我的朋友。")]


def test_word_mode_thresholds_are_untouched_by_the_cue_scale():
    # 同一組資料、不給 gaps → 仍走詞級 est_gap（0.05s 直接相連）
    assert _two_cue_case(0.35) == [(0, "前段後段。")]


def test_cue_spans_without_a_conform_map_are_the_cue_times():
    cues = [(1.0, 2.5, "一"), (2.5, 4.0, "二")]
    assert cue_source_spans(cues) == [[(1.0, 2.5)], [(2.5, 4.0)]]


def test_cue_spans_follow_the_cut_back_to_the_source_clock():
    # 成品 0–10 來自來源 100 起，10–20 來自來源 200 起（中間被剪掉 90 秒）
    cmap = _cut_cmap([(0.0, 10.0, 100.0), (10.0, 20.0, 200.0)], offset=0.5)
    spans = cue_source_spans([(2.0, 4.0, "刀口前"), (9.0, 11.0, "跨刀口")], cmap)

    assert spans[0] == [(101.5, 103.5)]  # 100 + 2 − 音檔偏移 0.5
    assert spans[1] == [(108.5, 109.5), (199.5, 200.5)]


def test_a_cue_straddling_the_outro_keeps_only_its_body_part():
    """片尾沒有 mic 分軌：跨過去的那半句不能拿來量聲音，也不能因此整個 cue 沒證據。"""
    cmap = _cut_cmap([(0.0, 10.0, 100.0)], intro_outro=[(10.0, 20.0)])
    spans = cue_source_spans([(9.0, 11.0, "主體最後一句"), (12.0, 14.0, "片尾旁白")], cmap)

    assert spans == [[(109.0, 110.0)], []]


def test_cue_tokens_use_the_longest_piece_and_leave_spanless_cues_untimed():
    cues = [(9.0, 11.5, "跨刀口"), (12.0, 14.0, "沒有來源")]
    tokens = cue_tokens(cues, [[(109.0, 110.0), (200.0, 201.5)], []])

    assert tokens == [
        {"word": "跨刀口", "start": 200.0, "end": 201.5},
        {"word": "沒有來源", "start": None, "end": None},
    ]


def test_margins_are_measured_on_the_source_clock_not_the_cue_clock():
    """cue 在成品時鐘、mic 分軌在來源時鐘——不換算就量，量到的是別的時間點的聲音。

    2026-12-06 實測兩集：直接拿成品時鐘去量，能量差的正負號與講者判定只有
    63%／65% 一致（接近亂猜），換回來源時鐘是 98%。
    """
    # 成品 0–2 秒這句話，來源在 100–102 秒，是 mic 0 講的；
    # 來源 0–2 秒剛好是 mic 1 在講別的事。
    env = _env(110.0, [(1, 0.0, 2.0), (0, 100.0, 102.0)])
    cues = [(0.0, 2.0, "這句是主持人講的")]

    wrong_clock = cue_margins_db(cues, env)
    right_clock = cue_margins_db(cues, env, [[(100.0, 102.0)]])

    assert wrong_clock[0] < 0  # 指向 mic 1：錯的人
    assert right_clock[0] > 0  # 指向 mic 0：對的人


def test_margin_is_none_for_a_cue_with_no_source_audio():
    env = _env(10.0, [(0, 0.0, 2.0)])
    assert cue_margins_db([(0.0, 2.0, "片尾")], env, [[]]) == [None]


def test_boundary_silence_is_found_even_when_the_timestamp_is_a_little_late():
    """句級 cue 的邊界不是停頓發生的時間點——20260721 呂冠緯實測常差 ±0.15s。"""
    # 講到 1.0 停、1.6 再開口，但字幕的 cue 邊界標在 1.75
    env = _env(4.0, [(0, 0.0, 1.0), (0, 1.6, 4.0), (1, 3.5, 4.0)])
    cues = [(0.0, 1.75, "前一句"), (1.75, 3.0, "後一句")]

    silences = cue_boundary_silences(cues, cue_source_spans(cues), env)

    assert silences[0] == 0.0
    assert silences[1] == pytest.approx(0.6, abs=0.06)


def test_no_silence_between_cues_spoken_back_to_back():
    env = _env(4.0, [(0, 0.0, 3.0), (1, 3.5, 4.0)])
    cues = [(0.0, 1.5, "前一句"), (1.5, 3.0, "後一句")]

    assert cue_boundary_silences(cues, cue_source_spans(cues), env) == [0.0, 0.0]


def test_silence_that_was_cut_out_does_not_count_as_a_pause():
    """兩個 cue 之間被剪了一刀：被剪掉的那 4 秒安靜，聽眾根本沒聽到。"""
    env = _env(7.0, [(0, 0.0, 1.0), (0, 5.0, 6.0), (1, 6.5, 7.0)])
    cues = [(0.0, 1.0, "刀口前"), (1.0, 2.0, "刀口後")]

    cut = cue_boundary_silences(cues, [[(0.0, 1.0)], [(5.0, 6.0)]], env)
    assert cut[1] < CUE_PERIOD_SILENCE

    # 對照：同一段聲音如果沒被剪（成品上也隔了 4 秒），那就是一個真的停頓。
    uncut_cues = [(0.0, 1.0, "前"), (5.0, 6.0, "後")]
    uncut = cue_boundary_silences(uncut_cues, cue_source_spans(uncut_cues), env)
    assert uncut[1] == pytest.approx(4.0, abs=0.06)


def test_a_whole_sentence_is_not_swallowed_by_the_surrounding_speaker():
    """夾在對方長段落中間的一整句話，能量差明確就要還給講的人。

    20260722 李海碩：主持人的「而且我知道裡面有很多很硬的書」（3.0 秒、+9.3dB）
    被平滑掉、掛到來賓名下——替來賓講了他沒講的話，是逐字稿最不能犯的錯。
    """
    smoothed = [1, 1, 1]
    margins = [-20.0, 9.3, -20.0]
    spans = [[(0.0, 2.0)], [(2.0, 5.0)], [(5.0, 7.0)]]

    assert trust_decisive_cues(smoothed, margins, spans) == [1, 0, 1]


def test_a_short_backchannel_stays_inside_the_speakers_paragraph():
    # 0.4 秒的「對」付不起兩次切換成本——不讓它把對方的段落切成三段
    assert trust_decisive_cues(
        [1, 1, 1], [-20.0, 12.0, -20.0], [[(0, 2)], [(2, 2.4)], [(3, 5)]]
    ) == [
        1,
        1,
        1,
    ]


def test_an_ambiguous_cue_is_left_to_the_smoothing():
    # 兩軌差不到 7dB = 兩個人同時出聲，能量差不能當證據（那是可疑清單的事）
    assert trust_decisive_cues([1, 1, 1], [-20.0, 5.0, -20.0], [[(0, 2)], [(2, 6)], [(6, 8)]]) == [
        1,
        1,
        1,
    ]


def test_timing_mode_falls_back_to_cues_when_there_is_no_words_file(tmp_path):
    missing = tmp_path / "subs" / "words.json"
    assert _timing_mode("auto", missing) == "cues"
    assert _timing_mode("cues", missing) == "cues"
    with pytest.raises(FileNotFoundError):
        _timing_mode("words", missing)

    missing.parent.mkdir()
    missing.write_text('{"words": []}', encoding="utf-8")
    assert _timing_mode("auto", missing) == "words"
    assert _timing_mode("words", missing) == "words"
    assert _timing_mode("cues", missing) == "cues"  # 有詞級檔也可以指定用句級


def test_run_writes_a_transcript_for_an_episode_without_words_json(tmp_path, monkeypatch):
    """整條路走一次：只有字幕與 mic 分軌、沒有 subs/words.json，也要洗得出逐字稿。"""
    import run_transcript_prose as rtp

    episode = tmp_path / "20261128 測試"
    episode.mkdir()
    (episode / "transcript.srt").write_text(
        "1\n00:00:00,000 --> 00:00:02,000\n今天想請你聊聊創業\n\n"
        "2\n00:00:02,000 --> 00:00:04,000\n你當初為什麼開始\n\n"
        "3\n00:00:04,000 --> 00:00:06,000\n因為我想解決一個問題\n\n"
        "4\n00:00:06,000 --> 00:00:08,000\n後來就一路做到今天\n",
        encoding="utf-8",
    )
    # mic 0 = 主持人（前兩句），mic 1 = 來賓（後兩句，中間停了 0.6 秒）
    env = _env(8.0, [(0, 0.0, 1.8), (0, 2.0, 3.9), (1, 4.3, 5.4), (1, 6.0, 7.9)])
    monkeypatch.setattr(rtp, "_load_envelopes", lambda _episode_dir: env)

    result = rtp.run(episode, host="張修修", guest="來賓", write_vault=False)

    assert result["timing"] == "cues"
    assert result["suspect_cues"] == 0
    assert (episode / "transcript_prose.md").read_text(encoding="utf-8") == (
        "**張修修**：今天想請你聊聊創業，你當初為什麼開始？\n\n"
        "**來賓**：因為我想解決一個問題。後來就一路做到今天。\n"
    )
