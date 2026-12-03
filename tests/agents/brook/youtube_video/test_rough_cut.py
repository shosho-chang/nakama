"""初剪：稿切段、Memo 逐字結果、拍手、切段、剪點、縮停頓、報告、聲音對齊、讀回。

不跑 Memo、不連 Auphonic、不開 Resolve。
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest

from agents.brook.youtube_video import timeline as tl
from agents.brook.youtube_video.rough_cut import (
    audio,
    chunks,
    claps,
    cuts,
    memo,
    repeats,
    run,
    script,
)
from agents.brook.youtube_video.rough_cut.chunks import Chunk, Heard
from agents.brook.youtube_video.rough_cut.claps import Clap
from agents.brook.youtube_video.rough_cut.memo import Token

SCRIPT = """標題:攀爬財富階梯

我猜在看這集的你，
很可能把財富自由當成夢想。

## 六個財富階層
第 1 階叫月光族。
第 2 階・雜貨店自由。

### 策略一：1% 法則
別讓小錢偷走你的注意力。

---

## Outro
我們下次見，掰掰!

## Reference
- Naval：nav.al
"""


# ── 稿 ─────────────────────────────────────────────────────────────────


def test_script_paragraphs_follow_blank_lines_and_skip_headings_and_reference():
    paras = script.parse(SCRIPT)
    assert [p.chars for p in paras] == [
        "我猜在看這集的你很可能把財富自由當成夢想",
        "第1階叫月光族第2階雜貨店自由",  # 段內換行不分段
        "別讓小錢偷走你的注意力",
        "我們下次見掰掰",
    ]
    assert [p.heading for p in paras] == ["", "六個財富階層", "策略一：1% 法則", "Outro"]
    assert [p.outro for p in paras] == [False, False, False, True]
    assert script.headings(SCRIPT) == ["六個財富階層", "策略一：1% 法則"]


def test_script_snapshot_is_kept_once_taken(tmp_path):
    src = tmp_path / "vault.md"
    src.write_text(SCRIPT, encoding="utf-8")
    ep = tmp_path / "ep"
    ep.mkdir()
    script.snapshot(src, ep)
    src.write_text("改過了", encoding="utf-8")
    script.snapshot(src, ep)  # 已經有快照：不覆蓋
    assert (ep / script.SNAPSHOT_FILE).read_text(encoding="utf-8") == SCRIPT
    receipt = json.loads((ep / script.SNAPSHOT_RECEIPT).read_text(encoding="utf-8"))
    assert receipt["source"] == str(src) and len(receipt["sha256"]) == 64


def test_empty_script_is_refused():
    with pytest.raises(script.ScriptError):
        script.parse("## 只有標題\n\n## Reference\n- x\n")


# ── Memo ───────────────────────────────────────────────────────────────


def _srt(entries: list[tuple[float, float, bytes]]) -> bytes:
    def stamp(sec: float) -> bytes:
        ms = int(round(sec * 1000))
        h, ms = divmod(ms, 3600_000)
        m, ms = divmod(ms, 60_000)
        s, ms = divmod(ms, 1000)
        return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}".encode()

    out = b""
    for i, (a, b, text) in enumerate(entries, start=1):
        out += str(i).encode() + b"\n" + stamp(a) + b" --> " + stamp(b) + b"\n" + text + b"\n\n"
    return out


def test_split_utf8_tokens_are_joined():
    jie = "階".encode()  # 3 bytes，Memo -ml 1 會拆成兩筆
    raw = _srt([(0.0, 0.2, "第".encode()), (0.2, 0.3, jie[:2]), (0.3, 0.5, jie[2:])])
    assert memo.parse_tokens(raw) == [Token("第", 0.0, 0.2), Token("階", 0.2, 0.5)]


def test_hallucinated_brackets_are_dropped():
    toks = [
        Token(t, i, i + 1) for i, t in enumerate(["好", "(", "CC", "字幕", ":", "貝爾", ")", "的"])
    ]
    assert [t.text for t in memo.strip_hallucinations(toks)] == ["好", "的"]


# ── 拍手 ───────────────────────────────────────────────────────────────


def _speechy(sec: float, sr: int = claps.SR, seed: int = 0) -> np.ndarray:
    """像講話的聲音：低頻、音量慢慢變化。"""
    t = np.arange(int(sec * sr)) / sr
    rng = np.random.default_rng(seed)
    env = 0.5 + 0.5 * np.sin(2 * np.pi * 3 * t) ** 2
    return (0.1 * env * np.sin(2 * np.pi * 180 * t) + 0.001 * rng.standard_normal(len(t))).astype(
        np.float32
    )


def _clap(sr: int = claps.SR, seed: int = 1) -> np.ndarray:
    rng = np.random.default_rng(seed)
    n = int(0.08 * sr)
    return (0.9 * rng.standard_normal(n) * np.exp(-np.arange(n) / (0.012 * sr))).astype(np.float32)


def test_clap_is_found_and_speech_is_not():
    sr = claps.SR
    quiet = np.zeros(int(1.0 * sr), dtype=np.float32) + 0.0005
    signal = np.concatenate([_speechy(3), quiet, _clap(), quiet, _speechy(3, seed=2)])
    found = claps.detect(signal)
    assert len(found) == 1
    assert found[0].sec == pytest.approx(4.0, abs=0.02)
    assert found[0].end_sec > found[0].sec
    assert claps.detect(_speechy(6)) == []


# ── 切段 ───────────────────────────────────────────────────────────────


def _mask(spans: list[tuple[float, float]], total: float) -> np.ndarray:
    m = np.zeros(int(total / cuts.FRAME_SEC), dtype=bool)
    for a, b in spans:
        m[int(a / cuts.FRAME_SEC) : int(b / cuts.FRAME_SEC)] = True
    return m


def test_chunks_split_at_claps_and_long_pauses_only():
    speech = _mask([(1.0, 3.0), (3.3, 5.0), (6.0, 8.0), (8.4, 10.0)], 12.0)
    clap = Clap(sec=8.2, end_sec=8.3, peak_db=50, rise_db=50)
    plan = chunks.plan(speech, [clap])
    # 3.0–3.3 短停頓不切；5.0–6.0 長停頓切；拍手前後一定切
    assert [(round(c.start, 2), round(c.end, 2)) for c in plan] == [
        (0.9, 5.1),
        (5.9, 8.1),
        (8.3, 10.1),
    ]


def test_long_chunks_are_split_at_their_longest_pause():
    spans = [(i * 2.0, i * 2.0 + 1.7) for i in range(20)]  # 40 秒、中間都是 0.3 秒停頓
    spans[9] = (18.0, 19.5)  # 19.5–20.0 這個停頓最長
    plan = chunks.plan(_mask(spans, 41.0), [])
    assert len(plan) == 2
    assert all(c.end - c.start <= chunks.MAX_CHUNK_SEC + 2 * chunks.PAD_SEC for c in plan)
    assert plan[0].end == pytest.approx(19.75 + chunks.PAD_SEC, abs=0.02)


# ── 剪點 ───────────────────────────────────────────────────────────────


def _heard(start: float, end: float, text: str, index: int = 0) -> Heard:
    step = (end - start - 0.2) / max(1, len(text))
    toks = tuple(
        Token(c, round(start + 0.1 + k * step, 3), round(start + 0.1 + (k + 1) * step, 3))
        for k, c in enumerate(text)
    )
    return Heard(Chunk(index, start, end), toks)


def _clapat(sec: float) -> Clap:
    return Clap(sec=sec, end_sec=sec + 0.08, peak_db=50, rise_db=50)


def test_restart_after_clap_cuts_back_to_the_same_sentence():
    heard = [
        _heard(0.0, 4.0, "大家好歡迎回到我的頻道"),
        _heard(4.5, 9.0, "第五階叫做住宅制"),
        _heard(10.5, 16.0, "第五階叫做住宅自由約台幣三億"),
    ]
    speech = _mask([(0.1, 3.9), (4.6, 8.9), (10.6, 15.9)], 17.0)
    redos, unresolved = cuts.find_redos(heard, [_clapat(10.0)], speech)
    assert unresolved == []
    assert redos == [cuts.Redo(10.0, 4.5, 10.08, "第五階叫做住宅自由約")]


def test_restart_from_the_middle_of_a_chunk_snaps_to_the_pause_before_it():
    heard = [
        _heard(0.0, 8.0, "這個階層去餐廳都不太需要看價格第三階叫做餐廳"),
        _heard(9.0, 14.0, "第三階叫做餐廳自由大約是"),
    ]
    # 「第三階」前面有一小段停頓（5.0–5.2）
    speech = _mask([(0.1, 5.0), (5.2, 7.9), (9.1, 13.9)], 15.0)
    redos, _ = cuts.find_redos(heard, [_clapat(8.5)], speech)
    assert redos[0].cut_in == pytest.approx(5.0, abs=0.01)


def test_short_failed_attempt_and_misheard_word_still_match():
    heard = [
        _heard(0.0, 5.0, "第三階叫做餐廳自由有台幣"),
        _heard(6.0, 7.0, "第三題"),  # 講兩三個字就拍手，Memo 還聽錯
        _heard(8.0, 13.0, "第三階叫做餐廳自由大約是"),
    ]
    speech = _mask([(0.1, 4.9), (6.1, 6.9), (8.1, 12.9)], 14.0)
    redos, unresolved = cuts.find_redos(heard, [_clapat(5.5), _clapat(7.5)], speech)
    assert unresolved == []
    assert [(r.cut_in, r.cut_out) for r in redos] == [(0.0, 5.58), (6.0, 7.58)]


def test_unrecognised_fragment_before_clap_is_cut():
    heard = [
        _heard(0.0, 5.0, "通常是成功的企業家才有辦法"),
        _heard(5.5, 6.3, ""),  # 剛開口就拍手，Memo 聽不出字
        _heard(7.0, 12.0, "對我這個理工仔來說"),
    ]
    speech = _mask([(0.1, 4.9), (5.6, 6.2), (7.1, 11.9)], 13.0)
    redos, unresolved = cuts.find_redos(heard, [_clapat(6.6)], speech)
    assert unresolved == []
    assert (redos[0].cut_in, redos[0].restart) == (5.5, "（聽不出字）")


def test_no_match_keeps_content_and_cuts_only_the_clap():
    heard = [
        _heard(0.0, 5.0, "所以我想用遊戲來做比喻"),
        _heard(6.0, 11.0, "錢只是角色面板上的數值"),
    ]
    speech = _mask([(0.1, 4.9), (6.1, 10.9)], 12.0)
    redos, unresolved = cuts.find_redos(heard, [_clapat(5.5)], speech)
    assert [u.clap for u in unresolved] == [5.5]
    assert redos == [cuts.Redo(5.5, 5.45, 5.58, "")]  # 只剪拍手聲


def test_simplified_chinese_from_memo_still_matches():
    heard = [_heard(0.0, 3.0, "但是他们却还"), _heard(4.0, 9.0, "但是他們卻還背著負債")]
    speech = _mask([(0.1, 2.9), (4.1, 8.9)], 10.0)
    redos, unresolved = cuts.find_redos(heard, [_clapat(3.5)], speech)
    assert unresolved == [] and redos[0].cut_in == 0.0


def test_pauses_longer_than_half_a_second_shrink_to_a_quarter():
    speech = _mask([(0.0, 1.0), (1.4, 2.0), (3.0, 4.0)], 4.0)  # 0.4 秒不動、1.0 秒縮
    keep, shortened = cuts.keep_mask(len(speech), [], speech)
    assert shortened == 1
    assert keep.sum() * cuts.FRAME_SEC == pytest.approx(4.0 - 0.75, abs=0.011)


def test_pauses_on_both_sides_of_a_cut_are_measured_together():
    speech = _mask([(0.0, 1.0), (1.3, 2.0), (2.7, 4.0)], 4.0)
    redo = cuts.Redo(1.5, 1.2, 2.1, "x")  # 剪掉之後 1.0–1.2 跟 2.1–2.7 的停頓接起來＝0.8 秒
    keep, shortened = cuts.keep_mask(len(speech), [redo], speech)
    assert shortened == 1
    assert keep.sum() * cuts.FRAME_SEC == pytest.approx(1.0 + 0.25 + 1.3, abs=0.011)


def test_segments_are_29_97_frames():
    keep = np.zeros(300, dtype=bool)
    keep[0:100] = True  # 0–1 秒
    keep[200:300] = True  # 2–3 秒
    assert cuts.to_segments(keep) == [(0, 30), (60, 90)]


# ── 沒拍手的重講 ───────────────────────────────────────────────────────


def test_unclapped_repeats_and_spoken_headings_are_reported_not_cut():
    heard = [
        _heard(0.0, 3.0, "第二階叫做茶", 0),
        _heard(3.5, 8.0, "第二階叫做雜貨店自由", 1),
        _heard(9.0, 14.0, "但這不是要大家可以好但這不是要大家可以好", 2),
        _heard(15.0, 18.0, "策略四建立屬於自己的事業", 3),
    ]
    script_chars = "第二階叫做雜貨店自由但這不是要大家可以毫無節制"
    found = repeats.find(
        heard, [], script_chars, ["策略四：建立屬於自己的事業，是躍升第 5 階的門票"]
    )
    assert [(s.start, s.kind) for s in found] == [
        (0.0, "疑似重講"),
        (9.0, "疑似重講"),
        (15.0, "唸到小標題"),
    ]


# ── 報告時間 ───────────────────────────────────────────────────────────


def test_source_seconds_become_v1_timeline_seconds():
    segs = [(0, 300), (600, 900)]  # 留 0–10 秒、20–30 秒
    fps = 30000 / 1001
    assert run.to_timeline_sec(5.0, segs) == pytest.approx(5.0)
    assert run.to_timeline_sec(15.0, segs) == pytest.approx(300 / fps)  # 剪掉的地方＝接縫
    assert run.to_timeline_sec(600 / fps + 2.0, segs) == pytest.approx(300 / fps + 2.0)


def test_memo_prompt_takes_book_titles_and_english_names():
    prompt = run.memo_prompt("這本《財富階梯》的作者 Nick Maggiulli 也寫了《持續買進》，AI 很強")
    assert prompt.split(" ")[:2] == ["財富階梯", "持續買進"]
    assert "Nick Maggiulli" in prompt and "AI" in prompt


def test_media_must_be_a_single_video(tmp_path):
    with pytest.raises(run.RoughCutError, match="沒有"):
        run.find_media(tmp_path)
    (tmp_path / "a.MP4").write_bytes(b"")
    assert run.find_media(tmp_path).name == "a.MP4"
    (tmp_path / "b.mov").write_bytes(b"")
    with pytest.raises(run.RoughCutError, match="a.MP4、b.mov"):
        run.find_media(tmp_path)


# ── Auphonic 後的聲音對齊 ──────────────────────────────────────────────

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="沒有 ffmpeg")


def _wav(path: Path, samples: np.ndarray, sr: int = 48000) -> Path:
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "f32le", "-ar", str(sr), "-ac", "1", "-i", "-",
         "-c:a", "pcm_s16le", str(path)],
        input=samples.astype(np.float32).tobytes(),
        check=True,
    )  # fmt: skip
    return path


@needs_ffmpeg
def test_processed_audio_must_line_up_with_the_recording(tmp_path):
    rng = np.random.default_rng(3)
    sr = 48000
    base = (0.2 * rng.standard_normal(sr * 30)).astype(np.float32)
    src = _wav(tmp_path / "src.wav", base)
    same = _wav(tmp_path / "same.wav", base * 0.5)  # 音量變了沒關係
    checks = audio.verify_alignment(same, src)
    assert all(abs(c["offset_sec"]) < 0.002 for c in checks)
    shifted = np.concatenate([np.zeros(int(0.05 * sr), np.float32), base[: -int(0.05 * sr)]])
    late = _wav(tmp_path / "late.wav", shifted)
    with pytest.raises(audio.AudioError, match="差 \\+50ms"):
        audio.verify_alignment(late, src)
    short = _wav(tmp_path / "short.wav", base[: sr * 29])
    with pytest.raises(audio.AudioError, match="長度"):
        audio.verify_alignment(short, src)


# ── v1 時間軸：處理後的聲音放 A1 ───────────────────────────────────────


class _Placed:
    def __init__(self, start, duration):
        self.start, self.duration = start, duration

    def GetStart(self):  # noqa: N802
        return self.start

    def GetDuration(self):  # noqa: N802
        return self.duration


class _Pool:
    def __init__(self):
        self.calls = []

    def AppendToTimeline(self, infos):  # noqa: N802
        self.calls.append(infos)
        return [_Placed(i["recordFrame"], i["endFrame"] - i["startFrame"]) for i in infos]


def test_processed_audio_goes_on_a1_with_the_same_cuts(tmp_path):
    data = {
        "schema": tl.ROUGH_CUT_SCHEMA,
        "fps": "30000/1001",
        "media": str(tmp_path / "raw.mp4"),
        "audio": str(tmp_path / "audio_processed.wav"),
        "segments": [{"src_in": 0, "src_out": 30}, {"src_in": 90, "src_out": 120}],
    }
    (tmp_path / tl.ROUGH_CUT_FILE).write_text(json.dumps(data), encoding="utf-8")
    cut = tl.load_rough_cut(tmp_path)
    assert cut.audio == tmp_path / "audio_processed.wav"
    pool = _Pool()
    placed = tl.append_v1(pool, "wav", tl.clip_infos("mp4", cut, 1000))
    video, sound = pool.calls
    assert [i["mediaType"] for i in video] == [1, 1] and {i["mediaPoolItem"] for i in video} == {
        "mp4"
    }
    assert [i["mediaType"] for i in sound] == [2, 2] and {i["mediaPoolItem"] for i in sound} == {
        "wav"
    }
    assert [(i["startFrame"], i["recordFrame"]) for i in sound] == [(0, 1000), (90, 1030)]
    assert len(placed) == 2


def test_audio_out_of_step_with_video_is_caught(tmp_path):
    cut = tl.RoughCut(media=tmp_path / "a.mp4", segments=((0, 30),), audio=tmp_path / "a.wav")

    class _T:
        def __init__(self, v, a):
            self.v, self.a = v, a

        def GetItemListInTrack(self, kind, index):  # noqa: N802
            return self.v if kind == "video" else self.a

    tl.check_audio(_T([_Placed(0, 30)], [_Placed(0, 30)]), cut)
    with pytest.raises(tl.TimelineError, match="沒對齊"):
        tl.check_audio(_T([_Placed(0, 30)], [_Placed(1, 30)]), cut)
    with pytest.raises(tl.TimelineError, match="A1 放上 0 段"):
        tl.check_audio(_T([_Placed(0, 30)], []), cut)


# ── 補剪讀回 ───────────────────────────────────────────────────────────


class _PoolItem:
    def __init__(self, path):
        self.path = path

    def GetClipProperty(self, key):  # noqa: N802
        return self.path


class _Item:
    def __init__(self, start, src, dur, path, name="clip"):
        self.start, self.src, self.dur, self.path, self.name = start, src, dur, path, name

    def GetStart(self):  # noqa: N802
        return self.start

    def GetLeftOffset(self):  # noqa: N802
        return self.src

    def GetSourceStartTime(self):  # noqa: N802 — 實際秒數（從錄影的時間碼起算）
        return 32656.624 + self.src * 1001 / 30000

    def GetDuration(self):  # noqa: N802
        return self.dur

    def GetMediaPoolItem(self):  # noqa: N802
        return _PoolItem(self.path)

    def GetName(self):  # noqa: N802
        return self.name


class _TL:
    def __init__(self, items, name="v1 初剪"):
        self.items, self.name = items, name

    def GetItemListInTrack(self, kind, index):  # noqa: N802
        return self.items

    def GetName(self):  # noqa: N802
        return self.name


def test_readback_takes_recording_segments_in_timeline_order(tmp_path):
    from agents.brook.youtube_video.rough_cut import readback

    media = tmp_path / "C0001.MP4"
    other = str(tmp_path / "broll.mov")
    tl_ = _TL([
        _Item(1030, 900, 40, str(media)),
        _Item(1000, 100, 30, str(media)),
        _Item(1070, 0, 50, other, "broll"),
    ])  # fmt: skip
    back = readback.read_segments(tl_, media)
    assert back.segments == [(100, 130), (900, 940)]
    assert back.others == [{"name": "broll", "start": 1070, "path": other}]
    cut = tl.RoughCut(media=media, segments=((0, 10),), audio=tmp_path / "a.wav")
    first = readback.save(tmp_path, cut, back)
    second = readback.save(tmp_path, cut, back)
    assert (first.name, second.name) == ("v2.json", "v3.json")
    data = json.loads(first.read_text(encoding="utf-8"))
    assert data["segments"] == [{"src_in": 100, "src_out": 130}, {"src_in": 900, "src_out": 940}]
    with pytest.raises(readback.ReadbackError, match="沒有原始錄影"):
        readback.read_segments(_TL([_Item(0, 0, 5, other)]), media)
    wrong = _Item(1030, 900, 40, str(media))
    wrong.GetLeftOffset = lambda: 899  # 格數跟秒數對不上
    with pytest.raises(readback.ReadbackError, match="對不上"):
        readback.read_segments(_TL([_Item(1000, 100, 30, str(media)), wrong]), media)


def test_redos_at_the_same_seam_are_reported_once():
    r = cuts.Redo
    groups = run.group_redos([r(5, 0, 5, "a"), r(9, 5.1, 9, "a"), r(30, 20, 30, "b")])
    assert [len(g) for g in groups] == [2, 1]


# ── 字幕校對 ───────────────────────────────────────────────────────────


def _proof(heard_text: str, script_text: str):
    from agents.brook.youtube_video.rough_cut import proofread as pf

    al = pf.align(pf.units(heard_text, 0.0, float(len(heard_text))), pf.units(script_text))
    return pf, al, pf.diffs(al)


def test_numbers_are_read_both_ways():
    from agents.brook.youtube_video.rough_cut.proofread import cn_number

    assert cn_number("三百") == 300 and cn_number("300") == 300
    assert cn_number("三十億") == 3_000_000_000 and cn_number("3,000") == 3000
    assert cn_number("財富") is None


def test_misheard_words_go_to_the_agent_and_fillers_are_dropped():
    pf, al, items = _proof("這本財富接替啊作者用數學", "這本《財富階梯》，作者用數學")
    todo = [d for d in items if d.decision is None]
    assert [(d.heard, d.script) for d in todo] == [("接替", "階梯")]
    auto = [d for d in items if d.decision is not None]
    assert [(d.heard, d.reason) for d in auto] == [("啊", "稿上沒寫的語助詞，拿掉")]
    out = pf.apply(al, {todo[0].id: "script"}, items)
    assert "".join(u.text for u in out) == "這本《財富階梯》作者用數學"
    out = pf.apply(al, {todo[0].id: "heard"}, items)
    assert "".join(u.text for u in out) == "這本財富接替作者用數學"  # 括號裡沒講對：不加《》


def test_rewording_and_adlibs_are_kept_and_unspoken_script_is_dropped():
    pf, al, items = _proof("這次要介紹這本書真的很棒", "今天要介紹這本書。")
    adlib = [d for d in items if d.reason == "臨場加講，保留"]
    assert [d.heard for d in adlib] == ["真的很棒"]
    todo = [d for d in items if d.decision is None]
    assert [(d.heard, d.script) for d in todo] == [("這次", "今天")]
    text = "".join(u.text for u in pf.apply(al, {todo[0].id: "heard"}, items))
    assert text == "這次要介紹這本書真的很棒"
    _, al, items = _proof("要介紹這本書", "要介紹這本書。這一段沒唸。")
    assert items == []  # 稿上有、沒講：不出字幕，也不用判斷


def test_numbers_follow_the_script_and_english_follows_script_case():
    pf, al, items = _proof("台幣三百萬用ai agent", "台幣 300 萬，用 AI Agent")
    assert all(d.decision is not None for d in items)
    assert [d.reason for d in items] == ["數字照稿上的寫法"]
    out = pf.apply(al, {}, items)
    assert [u.text for u in out] == ["台", "幣", "300", "萬", "用", "AI", "Agent"]


def test_undecided_diff_stops_apply():
    pf, al, items = _proof("財富接替", "財富階梯")
    with pytest.raises(ValueError, match="還沒判斷"):
        pf.apply(al, {}, items)


def test_disagreements_list_only_agent_items_that_differ():
    from agents.brook.youtube_video.rough_cut import proofread as pf

    items = [
        pf.Diff("d001", 1.0, "接替", "階梯", "", ""),
        pf.Diff("d002", 2.0, "這次", "今天", "", ""),
        pf.Diff("d003", 3.0, "啊", "", "", "", decision="script", reason="語助詞"),
    ]
    rows = pf.disagreements(
        items, {"d001": "script", "d002": "heard"}, {"d001": "script", "d002": "script"}
    )
    assert [(d.id, a, b) for d, a, b in rows] == [("d002", "heard", "script")]


# ── 接聲音 ─────────────────────────────────────────────────────────────


def test_splice_follows_the_cuts_without_drift():
    from agents.brook.youtube_video.rough_cut import export

    sr = export.SR
    source = np.arange(sr * 60, dtype=np.float32)  # 每個樣本的值＝它的位置
    segs = [(0, 30), (60, 90), (600, 630)]  # 每段 30 格（約 1 秒）
    out = export.splice(source, segs)
    assert len(out) == export._sample(90)
    second = export._sample(30)
    assert out[second] == pytest.approx(export._sample(60), abs=1)  # 第二段從原始第 60 格開始


# ── 舊版時間軸收進 bin ─────────────────────────────────────────────────


class _Clip:
    def __init__(self, name):
        self.name = name

    def GetName(self):  # noqa: N802
        return self.name

    def GetUniqueId(self):  # noqa: N802
        return "id-" + self.name


class _Folder:
    def __init__(self, name, clips=(), subs=()):
        self.name, self.clips, self.subs = name, list(clips), list(subs)

    def GetName(self):  # noqa: N802
        return self.name

    def GetClipList(self):  # noqa: N802
        return self.clips

    def GetSubFolderList(self):  # noqa: N802
        return self.subs


class _ArchivePool:
    def __init__(self, root):
        self.root, self.moved = root, []

    def GetRootFolder(self):  # noqa: N802
        return self.root

    def AddSubFolder(self, parent, name):  # noqa: N802
        folder = _Folder(name)
        parent.subs.append(folder)
        return folder

    def MoveClips(self, clips, folder):  # noqa: N802
        self.moved += [(c.GetName(), folder.GetName()) for c in clips]
        return True


class _NamedTimeline:
    def __init__(self, name):
        self.name = name

    def GetName(self):  # noqa: N802
        return self.name

    def GetMediaPoolItem(self):  # noqa: N802
        return _Clip(self.name)


class _ArchiveProject:
    def __init__(self, names):
        self.timelines = [_NamedTimeline(n) for n in names]

    def GetTimelineCount(self):  # noqa: N802
        return len(self.timelines)

    def GetTimelineByIndex(self, i):  # noqa: N802
        return self.timelines[i - 1]


def test_old_versions_move_into_the_archive_bin():
    names = ["v1 初剪", "v2 字幕", "修修自己的", "v3 畫面"]
    root = _Folder("Master", [_Clip(n) for n in names])
    pool = _ArchivePool(root)
    moved = tl.archive_old(_ArchiveProject(names), pool, keep="v3 畫面")
    assert moved == ["v1 初剪", "v2 字幕"]
    assert pool.moved == [("v1 初剪", "舊版時間軸"), ("v2 字幕", "舊版時間軸")]
    assert [f.GetName() for f in root.subs] == ["舊版時間軸"]


def test_latest_version_prefers_readbacks(tmp_path):
    from agents.brook.youtube_video.rough_cut import subtitles

    (tmp_path / tl.ROUGH_CUT_FILE).write_text("{}", encoding="utf-8")
    assert subtitles.latest_version(tmp_path) == (1, tmp_path / tl.ROUGH_CUT_FILE)
    (tmp_path / "versions").mkdir()
    for n in (2, 10):
        (tmp_path / "versions" / f"v{n}.json").write_text("{}", encoding="utf-8")
    assert subtitles.latest_version(tmp_path)[0] == 10


def test_split_numbers_and_words_from_memo_are_joined():
    from agents.brook.youtube_video.rough_cut import proofread as pf

    words = ["到", "300", "0", "萬", "E", "lon", "Musk", "AI", "Agent", "30", "、", "40"]
    heard = [
        Heard(Chunk(0, 0, 2), tuple(Token(w, i / 10, i / 10 + 0.1) for i, w in enumerate(words)))
    ]
    got = [u.text for u in pf.heard_units(heard, pf.latin_vocab(["Elon Musk 的 AI Agent"]))]
    assert got == ["到", "3000", "萬", "Elon", "Musk", "AI", "Agent", "30", "、", "40"]


def test_fillers_inside_an_adlib_are_dropped():
    pf, al, items = _proof("要介紹這本書啊真的啦很棒", "要介紹這本書。")
    text = "".join(u.text for u in pf.apply(al, {}, items))
    assert text == "要介紹這本書真的很棒"


# ── 斷句 ───────────────────────────────────────────────────────────────


def test_cues_break_at_script_punctuation_first():
    from agents.brook.youtube_video.rough_cut import cues

    heard = "你能夠在超市想買什麼就買什麼不用看價格大家常聽到的鹽酥雞自由或者是滷味自由都算在這一階"
    script = (
        "你能在超市想買甚麼就買甚麼，不用看價錢。大家常聽到的鹽酥雞自由或者滷味自由都算在這一階。"
    )
    pf, al, items = _proof(heard, script)
    decided = {
        d.id: ("heard" if d.script == "錢" else "script") for d in items if d.decision is None
    }
    out = cues.build(pf.apply(al, decided, items))
    texts = [c[2] for c in out]
    assert texts[0] == "你能夠在超市想買甚麼就買甚麼 不用看價格"
    assert all(len(t.replace(" ", "")) <= cues.HARD for t in texts)
    assert "鹽酥雞自由" in "".join(texts)
    assert not any(t.endswith("鹽酥雞") for t in texts)
