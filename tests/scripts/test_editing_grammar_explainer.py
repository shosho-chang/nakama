"""單一講者解說片那條線的工具——只測純函式與不需要影片的命令列路徑。

`single_speaker.py`（單一講者的逐字檔）、`shot_sheets.py`（鏡頭拼圖的分批與子代理回收檢查）、
`contact.py --split`（拼圖分張）、`micro_scan.py` 選不到鏡頭時的說明。
這裡不呼叫 ffmpeg、不讀影片；要 OpenCV 的腳本在 CI（沒裝 OpenCV）會跳過。
"""

from __future__ import annotations

import importlib.util
import json
import random
import re
import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
_DIR = _REPO_ROOT / "scripts" / "editing_grammar" / "podcast_reference"
_BRIEF = _REPO_ROOT / ".claude/skills/editing-grammar/references/brief-explainer-shots.md"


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


word_sentences = _load("word_sentences")
single_speaker = _load("single_speaker")
shot_sheets = _load("shot_sheets")  # 不可以在 import 時就要 OpenCV：--check 在哪裡都要能跑


# ---------------------------------------------------------------- 斷句（兩支腳本共用）


def _legacy_sentences(words):
    """抽成共用函式之前，寫在 assign_speakers.py 裡的斷句（原樣照抄，多數決改成純 Python）。"""
    sents: list[dict] = []
    cur: list[int] = []

    def flush():
        if cur:
            votes = [words[t]["spk"] for t in cur]
            spk = max(sorted(set(votes)), key=votes.count)
            text = "".join(
                words[t]["w"] if t == cur[0] else " " + words[t]["w"] for t in cur
            ).strip()
            sents.append(
                {
                    "id": len(sents) + 1,
                    "s": round(words[cur[0]]["s"], 2),
                    "e": round(words[cur[-1]]["e"], 2),
                    "spk": int(spk),
                    "text": text,
                    "w0": cur[0],
                    "w1": cur[-1],
                }
            )
            cur.clear()

    for t, w in enumerate(words):
        if cur and (w["spk"] != words[cur[-1]]["spk"] or w["seg"] != words[cur[-1]]["seg"]):
            flush()
        cur.append(t)
        if re.search(r"[.?!]$", w["w"]) and len(cur) >= 3:
            flush()
    flush()
    return sents


def _random_words(seed, n=400, speakers=2):
    rng = random.Random(seed)
    words, t, seg, spk = [], 0.0, 0, 0
    for _ in range(n):
        if rng.random() < 0.08:
            seg += 1
        if rng.random() < 0.06:
            spk = rng.randrange(speakers)
        dur = rng.uniform(0.05, 0.6)
        end = rng.choice(["", "", "", "", ".", "?", "!", ","])
        words.append(
            {"w": rng.choice(["so", "the", "agent", "I", "3"]) + end, "s": t, "e": t + dur}
            | {"seg": seg, "spk": spk}
        )
        t += dur + rng.uniform(0.0, 0.4)
    return words


def test_shared_split_is_the_rule_assign_speakers_had_inline():
    for seed in range(20):
        words = _random_words(seed)
        got = word_sentences.split_sentences(words)
        assert got == _legacy_sentences(words)
        assert [list(s) for s in got[:1]] == [["id", "s", "e", "spk", "text", "w0", "w1"]]


def _w(text, s, seg=0, spk=0):
    return {"w": text, "s": s, "e": s + 0.2, "seg": seg, "spk": spk}


def test_sentence_ends_at_punctuation_only_from_the_third_word():
    words = [_w(x, i * 0.5) for i, x in enumerate("Yes. No. Maybe so. It works well.".split())]
    sents = word_sentences.split_sentences(words)
    # "Yes." 和 "No." 都不到三個字，不斷；到 "Maybe" 才滿三個字，但它不是句尾；"so." 斷
    assert [s["text"] for s in sents] == ["Yes. No. Maybe so.", "It works well."]
    assert [(s["w0"], s["w1"]) for s in sents] == [(0, 3), (4, 6)]
    assert [s["id"] for s in sents] == [1, 2]
    assert (sents[0]["s"], sents[0]["e"]) == (0.0, 1.7)


def test_sentence_ends_at_a_speaker_change_and_at_an_asr_segment_change():
    words = [
        _w("so", 0.0, seg=0, spk=0),
        _w("then", 0.3, seg=0, spk=1),  # 換人
        _w("we", 0.6, seg=0, spk=1),
        _w("go", 0.9, seg=1, spk=1),  # 換 ASR 段
    ]
    sents = word_sentences.split_sentences(words)
    assert [(s["w0"], s["w1"], s["spk"]) for s in sents] == [(0, 0, 0), (1, 2, 1), (3, 3, 1)]
    # 同一批字全標成同一人：換人那個斷點消失，換段的還在
    one = word_sentences.split_sentences([{**w, "spk": 0} for w in words])
    assert [(s["w0"], s["w1"]) for s in one] == [(0, 2), (3, 3)]


def test_words_from_asr_drops_words_without_a_time():
    asr = {
        "segments": [
            {"words": [{"word": "In", "start": 0.1, "end": 0.2}, {"word": "2026"}]},
            {"text": "no words key"},
            {"words": [{"word": "agents", "start": "1.5", "end": 2}]},
        ]
    }
    assert word_sentences.words_from_asr(asr) == [
        {"w": "In", "s": 0.1, "e": 0.2, "seg": 0},
        {"w": "agents", "s": 1.5, "e": 2.0, "seg": 2},
    ]


# ---------------------------------------------------------------- single_speaker.py


def _asr(n_seg=6, per=7):
    segs, t = [], 0.0
    for si in range(n_seg):
        ws = []
        for k in range(per):
            end = "." if k in (2, per - 1) else ""
            ws.append({"word": f"w{si}_{k}{end}", "start": round(t, 3), "end": round(t + 0.25, 3)})
            t += 0.3
        segs.append({"words": ws})
    return {"segments": segs}


def test_single_speaker_fields_match_what_assign_speakers_writes():
    words, sents = single_speaker.build(_asr())
    assert len(words) == 42
    assert {tuple(w) for w in words} == {("w", "s", "e", "seg", "spk", "conf")}
    assert {(w["spk"], w["conf"]) for w in words} == {(0, 1.0)}
    assert {tuple(s) for s in sents} == {("id", "s", "e", "spk", "text", "w0", "w1")}
    assert {s["spk"] for s in sents} == {0}
    # 每個字恰好屬於一句
    assert [s["w0"] for s in sents] == [0] + [s["w1"] + 1 for s in sents[:-1]]
    assert sents[-1]["w1"] == len(words) - 1


def test_single_speaker_equals_two_speaker_output_with_everyone_set_to_speaker_0():
    asr = _asr(n_seg=30)
    two = word_sentences.words_from_asr(asr)
    rng = random.Random(7)
    spk = 0
    for w in two:  # 假裝 assign_speakers 分出了兩個人
        if rng.random() < 0.1:
            spk = 1 - spk
        w["spk"] = spk
    assert {w["spk"] for w in two} == {0, 1}
    forced = [{**w, "spk": 0} for w in two]
    _, sents = single_speaker.build(asr)
    assert sents == word_sentences.split_sentences(forced) == _legacy_sentences(forced)
    # 兩人版多出來的句界都是換人的地方
    starts_two = {s["w0"] for s in word_sentences.split_sentences(two)}
    extra = starts_two - {s["w0"] for s in sents}
    assert extra and all(two[i]["spk"] != two[i - 1]["spk"] for i in extra)


def _run(mod, monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", [f"{mod.__name__}.py", *map(str, args)])
    mod.main()


def test_single_speaker_cli_writes_both_files(tmp_path, monkeypatch, capsys):
    (tmp_path / "asr_aligned.json").write_text(json.dumps(_asr()), encoding="utf-8")
    _run(single_speaker, monkeypatch, tmp_path)
    words = json.loads((tmp_path / "words.json").read_text(encoding="utf-8"))
    sents = json.loads((tmp_path / "sentences.json").read_text(encoding="utf-8"))
    assert (words, sents) == single_speaker.build(_asr())
    assert "all speaker 0" in capsys.readouterr().out
    _run(single_speaker, monkeypatch, tmp_path)  # 重跑自己的輸出不算覆蓋別人的


def test_single_speaker_cli_stops_without_a_transcript(tmp_path, monkeypatch):
    with pytest.raises(SystemExit) as exc:
        _run(single_speaker, monkeypatch, tmp_path)
    assert "asr_aligned.json" in str(exc.value) and "asr_from_captions.py" in str(exc.value)
    assert not (tmp_path / "words.json").exists()


def test_single_speaker_cli_will_not_flatten_a_two_speaker_file_by_accident(tmp_path, monkeypatch):
    (tmp_path / "asr_aligned.json").write_text(json.dumps(_asr()), encoding="utf-8")
    diarized = json.dumps([{"w": "hi", "s": 0, "e": 1, "seg": 0, "spk": 1, "conf": 0.9}])
    (tmp_path / "words.json").write_text(diarized, encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        _run(single_speaker, monkeypatch, tmp_path)
    assert "--force" in str(exc.value)
    assert (tmp_path / "words.json").read_text(encoding="utf-8") == diarized
    _run(single_speaker, monkeypatch, tmp_path, "--force")
    assert len(json.loads((tmp_path / "words.json").read_text(encoding="utf-8"))) == 42


def test_assign_speakers_k1_points_to_single_speaker(tmp_path, monkeypatch):
    pytest.importorskip("sklearn")  # assign_speakers.py 一開頭就 import KMeans
    assign_speakers = _load("assign_speakers")
    with pytest.raises(SystemExit) as exc:
        _run(assign_speakers, monkeypatch, tmp_path, "--k", "1")  # 以前是 IndexError
    assert "single_speaker.py" in str(exc.value) and "at least 2" in str(exc.value)
    assert "w0" in assign_speakers.__doc__ and "words:[i0,i1]" not in assign_speakers.__doc__


# ---------------------------------------------------------------- shot_sheets.py：分批


def _shots(n, short=()):
    out, t = [], 0.0
    for i in range(1, n + 1):
        dur = 0.5 if i in short else 2.0
        frames = {"b": f"s{i:04d}_b.jpg"}
        if i not in short:
            frames = {k: f"s{i:04d}_{k}.jpg" for k in "abc"}
        out.append({"id": i, "start": t, "end": t + dur, "dur": dur, "frames": frames})
        t += dur
    return out


def test_batches_keep_order_and_size():
    parts = shot_sheets.batches(_shots(45), 20)
    assert [len(p) for p in parts] == [20, 20, 5]
    assert [s["id"] for p in parts for s in p] == list(range(1, 46))
    with pytest.raises(ValueError):
        shot_sheets.batches(_shots(3), 0)


def test_batch_record_lists_the_frames_each_shot_has():
    words = [{"w": " Hello", "s": 0.1, "e": 0.4}, {"w": "there", "s": 1.9, "e": 2.2}]
    rec = shot_sheets.batch_record(3, _shots(3, short={2}), Path("out/dir"), words)
    assert rec["batch"] == 3
    assert rec["sheet"] == "out/dir/sheet_03.jpg" and rec["answer"] == "out/dir/out_batch3.yaml"
    assert [s["frames"] for s in rec["shots"]] == [["a", "b", "c"], ["b"], ["a", "b", "c"]]
    assert rec["shots"][0] == {
        "id": 1,
        "start": 0.0,
        "end": 2.0,
        "dur": 2.0,
        "frames": ["a", "b", "c"],
        "speech": "Hello there",
    }
    # 跨過切點的字兩邊都算；鏡頭裡沒人講話是空字串
    assert [s["speech"] for s in rec["shots"]] == ["Hello there", "there", ""]
    # 沒有 words.json：不附 speech，也不報錯
    assert "speech" not in shot_sheets.batch_record(0, _shots(2), "x")["shots"][0]


def test_tall_sheets_are_cut_into_side_by_side_blocks():
    assert shot_sheets.block_layout(20, 151) == (2, 10)  # 16:9，20 列：3020 px 太高
    assert shot_sheets.block_layout(20, 256) == (2, 10)  # 9:16，20 列：5120 px
    assert shot_sheets.block_layout(10, 151) == (1, 10)
    assert shot_sheets.block_layout(1, 151) == (1, 1)
    assert shot_sheets.block_layout(5, 1000) == (3, 2)
    assert shot_sheets.block_layout(3, 5000) == (3, 1)  # 一列就超過上限：一列一塊
    for n in range(1, 60):
        for row_h in (84, 151, 256, 336):
            blocks, per_block = shot_sheets.block_layout(n, row_h)
            assert blocks * per_block >= n > (blocks - 1) * per_block
            assert per_block * row_h <= shot_sheets.MAX_SHEET_H


# ---------------------------------------------------------------- shot_sheets.py：回收檢查


def _rec(i, **over):
    rec = {
        "shot": i,
        "layout": "canvas_pip",
        "host": "pip",
        "elements": ["chart"],
        "text_amount": "line",
        "description_zh": "米白底折線圖，左下角主講者小窗",
        "motion": "builds",
        "continues_prev": False,
        "confidence": "high",
    }
    rec.update(over)
    return rec


def _problems(answers, n=6):
    return shot_sheets.check_records(answers, range(1, n + 1))


def test_check_passes_when_every_shot_has_one_valid_record():
    answers = [("out_batch0.yaml", [_rec(1), _rec(2), _rec(3)]), ("out_batch1.yaml", [_rec(6)])]
    answers[1][1].extend([_rec(5), _rec(4)])  # 順序不重要
    problems, records = _problems(answers)
    assert problems == {
        "structure": [],
        "invalid": [],
        "duplicate": [],
        "unknown": [],
        "missing": [],
    }
    assert sorted(records) == [1, 2, 3, 4, 5, 6]


def test_check_reports_missing_shots():
    problems, _ = _problems([("out_batch0.yaml", [_rec(1), _rec(2), _rec(6)])])
    assert problems["missing"] == [3, 4, 5]
    assert shot_sheets.id_ranges(problems["missing"]) == "3-5"
    assert shot_sheets.id_ranges([9, 3, 4, 5, 12, 11]) == "3-5, 9, 11-12"


def test_check_reports_duplicates_within_and_across_files():
    answers = [
        ("out_batch0.yaml", [_rec(1), _rec(2), _rec(1)]),
        ("out_batch1.yaml", [_rec(2), _rec(3), _rec(4), _rec(5), _rec(6)]),
    ]
    problems, _ = _problems(answers)
    assert len(problems["duplicate"]) == 2
    assert "out_batch0.yaml #1" in problems["duplicate"][0]
    assert "out_batch0.yaml #3" in problems["duplicate"][0]
    assert "out_batch0.yaml #2" in problems["duplicate"][1]
    assert "out_batch1.yaml #1" in problems["duplicate"][1]
    assert problems["missing"] == []


def test_check_reports_shots_that_are_not_in_shots_json():
    problems, records = _problems([("out_batch0.yaml", [_rec(i) for i in range(1, 8)])])
    assert len(problems["unknown"]) == 1 and "shot 7" in problems["unknown"][0]
    assert 7 not in records and problems["missing"] == []


@pytest.mark.parametrize(
    ("field", "value", "expect"),
    [
        ("layout", "pip", "layout 'pip' is not one of host_full"),
        ("layout", "HOST_FULL", "layout 'HOST_FULL' is not one of"),
        ("host", "half", "host 'half' is not one of full, pip, none"),
        ("host", None, "host is empty"),  # YAML 寫 `host:` 或 `host: ~`
        ("text_amount", "lines", "text_amount 'lines' is not one of"),
        ("text_amount", 2, "text_amount 2 is not one of"),
        ("motion", "zoom", "motion 'zoom' is not one of"),
        ("confidence", "medium", "confidence 'medium' is not one of high, mid, low"),
        ("continues_prev", "false", "continues_prev must be true or false"),
        ("continues_prev", 0, "continues_prev must be true or false"),
        ("elements", "chart", "elements must be a list"),
        ("elements", None, "elements must be a list"),
        ("description_zh", "", "description_zh must be a sentence"),
        ("description_zh", ["a"], "description_zh must be a sentence"),
    ],
)
def test_check_reports_each_illegal_value(field, value, expect):
    errs = shot_sheets.record_errors(_rec(1, **{field: value}))
    assert len(errs) == 1 and expect in errs[0]


@pytest.mark.parametrize(
    "field",
    [
        "layout",
        "host",
        "text_amount",
        "motion",
        "confidence",
        "continues_prev",
        "elements",
        "description_zh",
    ],
)
def test_check_reports_each_missing_field(field):
    rec = _rec(1)
    del rec[field]
    assert shot_sheets.record_errors(rec) == [f"{field} is missing"]


def test_every_legal_value_is_accepted():
    for field, legal in shot_sheets.ENUM_FIELDS.items():
        for value in legal:
            assert shot_sheets.record_errors(_rec(1, **{field: value})) == []
    assert shot_sheets.record_errors(_rec(1, elements=[], continues_prev=True)) == []


def test_an_invalid_record_is_reported_once_not_also_as_missing():
    problems, records = _problems([("out_batch0.yaml", [_rec(i) for i in range(1, 7)])])
    assert problems["invalid"] == []
    answers = [("out_batch0.yaml", [_rec(1, layout="pip")] + [_rec(i) for i in range(2, 7)])]
    problems, records = _problems(answers)
    assert len(problems["invalid"]) == 1
    assert problems["invalid"][0].startswith("out_batch0.yaml #1 (shot 1): layout")
    assert problems["missing"] == []


def test_check_reports_records_it_cannot_use():
    answers = [
        ("out_batch0.yaml", [_rec(1), "shot 2 host_full", _rec("3"), _rec(True), _rec(5.0)]),
        ("out_batch1.yaml", {"shots": [_rec(6)]}),  # 最外層不是清單
        ("out_batch2.yaml", None),  # 空檔
        ("out_batch3.yaml", [{k: v for k, v in _rec(4).items() if k != "shot"}]),
    ]
    problems, records = _problems(answers)
    text = "\n".join(problems["structure"])
    assert len(problems["structure"]) == 7
    assert "out_batch0.yaml #2: not a mapping" in text
    assert "out_batch0.yaml #3: shot must be an integer, got '3'" in text
    assert "out_batch0.yaml #4: shot must be an integer, got True" in text
    assert "out_batch0.yaml #5: shot must be an integer, got 5.0" in text
    assert "out_batch1.yaml: the file must be a YAML list of records, got dict" in text
    assert "out_batch2.yaml: the file must be a YAML list of records, got NoneType" in text
    assert "out_batch3.yaml #1: no `shot` key" in text
    assert sorted(records) == [1] and problems["missing"] == [2, 3, 4, 5, 6]


def test_merge_orders_by_shot_and_adds_times():
    shots = _shots(3)
    records = {3: _rec(3), 1: _rec(1, start=99, note="extra"), 2: _rec(2)}
    merged = shot_sheets.merge(records, shots)
    assert [m["shot"] for m in merged] == [1, 2, 3]
    assert list(merged[0])[:4] == ["shot", "start", "end", "dur"]
    # 起訖以鏡頭表為準，紀錄裡自己帶的 start 不算
    assert (merged[0]["start"], merged[0]["end"], merged[0]["dur"]) == (0.0, 2.0, 2.0)
    assert merged[0]["note"] == "extra" and merged[2]["layout"] == "canvas_pip"


def _write_answers(folder, batches):
    yaml = pytest.importorskip("yaml")
    for k, records in enumerate(batches):
        text = (
            records
            if isinstance(records, str)
            else yaml.safe_dump(records, allow_unicode=True, sort_keys=False)
        )
        (folder / f"out_batch{k}.yaml").write_text(text, encoding="utf-8")


def _episode(tmp_path, n=6):
    a, rev = tmp_path / "analysis", tmp_path / "analysis" / "explainer_shots"
    rev.mkdir(parents=True)
    (a / "shots.json").write_text(json.dumps(_shots(n)), encoding="utf-8")
    return a, rev


def test_check_cli_writes_the_merged_file_only_when_everything_passes(tmp_path, capsys):
    a, rev = _episode(tmp_path)
    _write_answers(rev, [[_rec(4), _rec(5), _rec(6)], [_rec(1), _rec(2), _rec(3)]])
    shot_sheets.check(a, rev)  # 通過：不丟 SystemExit
    merged = json.loads((rev / "explainer_shots.json").read_text(encoding="utf-8"))
    assert [m["shot"] for m in merged] == [1, 2, 3, 4, 5, 6]
    assert merged[5]["end"] == 12.0 and merged[0]["description_zh"].startswith("米白底")
    assert "OK: 6 shots" in capsys.readouterr().out


def test_check_cli_fails_and_writes_nothing(tmp_path, capsys):
    a, rev = _episode(tmp_path)
    broken = "- shot: 6\n  layout: [unclosed\n"
    _write_answers(rev, [[_rec(1), _rec(2, motion="zoom"), _rec(2), _rec(9)], broken])
    with pytest.raises(SystemExit) as exc:
        shot_sheets.check(a, rev)
    assert exc.value.code == 1
    assert not (rev / "explainer_shots.json").exists()
    out = capsys.readouterr().out
    assert "MISSING (shots without a record): 4: 3-6" in out
    assert "DUPLICATE (shots with more than one record): 1" in out
    assert "NOT IN shots.json: 1" in out
    assert "INVALID VALUE: 1" in out and "motion 'zoom'" in out
    assert "out_batch1.yaml: cannot be read as YAML" in out
    assert "FAILED" in out


def test_check_cli_needs_answer_files(tmp_path):
    a, rev = _episode(tmp_path)
    with pytest.raises(SystemExit) as exc:
        shot_sheets.check(a, rev)
    assert "no out_batch" in str(exc.value)
    (rev / "batch0.json").write_text("{}", encoding="utf-8")  # 派工檔不是答案
    (rev / "out_batch0.yaml.bak").write_text("- shot: 1", encoding="utf-8")
    with pytest.raises(SystemExit):
        shot_sheets.check(a, rev)


def test_answer_files_are_read_in_batch_order(tmp_path):
    a, rev = _episode(tmp_path, n=12)
    _write_answers(rev, [[_rec(k + 1)] for k in range(12)])
    answers, broken = shot_sheets.load_answers(rev)
    assert broken == []
    assert [name for name, _ in answers] == [f"out_batch{k}.yaml" for k in range(12)]  # 2 在 10 前


def test_legal_values_are_the_ones_in_the_brief():
    """合法值清單要跟子代理拿到的說明書一致。說明書還沒進 repo 的環境就跳過。"""
    if not _BRIEF.exists():
        pytest.skip("brief-explainer-shots.md 不在這個工作樹")
    rows = {}
    for line in _BRIEF.read_text(encoding="utf-8").splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) == 2 and re.fullmatch(r"`\w+`", cells[0]):
            rows[cells[0].strip("`")] = set(re.findall(r"`(\w+)`", cells[1]))
    for field, legal in shot_sheets.ENUM_FIELDS.items():
        assert rows[field] == set(legal), field
    for field in ("elements", "continues_prev", "description_zh"):
        assert field in rows


# ---------------------------------------------------------------- contact.py --split


def test_contact_split_names_and_groups():
    pytest.importorskip("cv2")  # contact.py 一開頭就 import OpenCV；CI 沒裝就跳過
    contact = _load("contact")
    assert contact.split_outputs("E:/a b/overview.jpg", 130) == [("E:/a b/overview.jpg", 0, 130)]
    # 不超過 N 格：一張，檔名照給的
    assert contact.split_outputs("o.jpg", 60, 60) == [("o.jpg", 0, 60)]
    assert contact.split_outputs("o.jpg", 0, 60) == [("o.jpg", 0, 0)]
    # 超過：每張最多 N 格，三位數流水號，資料夾與副檔名不變
    assert contact.split_outputs("E:/a b/overview.jpg", 130, 60) == [
        ("E:/a b/overview_001.jpg", 0, 60),
        ("E:/a b/overview_002.jpg", 60, 120),
        ("E:/a b/overview_003.jpg", 120, 130),
    ]
    assert contact.split_outputs("sheets\\v1.2.png", 61, 60) == [
        ("sheets\\v1.2_001.png", 0, 60),
        ("sheets\\v1.2_002.png", 60, 61),
    ]
    parts = contact.split_outputs("x.jpg", 921, 60)
    assert len(parts) == 16 and parts[-1] == ("x_016.jpg", 900, 921)
    assert [b - a for _, a, b in parts] == [60] * 15 + [21]
    with pytest.raises(ValueError):
        contact.split_outputs("x.jpg", 10, 0)


# ---------------------------------------------------------------- micro_scan.py：選不到鏡頭


def test_micro_scan_selection_and_the_reason_when_it_is_empty():
    pytest.importorskip("cv2")  # micro_scan.py 一開頭就 import OpenCV
    micro_scan = _load("micro_scan")
    plain = [{"id": i, "start": i, "end": i + 1} for i in range(1, 6)]  # shot_frames.py 的輸出
    annotated = [
        {"id": 1, "start": 0, "end": 1, "layout": "STUDIO_PLAIN", "segment": "cold_open"},
        {"id": 2, "start": 1, "end": 2, "layout": "FULL_GRAPHIC", "segment": "main"},
        {"id": 3, "start": 2, "end": 3, "layout": "STUDIO_PLAIN", "overlays": [{"t0": 2.1}]},
        {"id": 4, "start": 3, "end": 4, "layout": "SPLIT_GRAPHIC", "segment": "ads"},
        {"id": 5, "start": 4, "end": 5, "layout": "STUDIO_PLAIN", "segment": "main"},
    ]

    def ids(shots, **kw):
        return [s["id"] for s in micro_scan.select_targets(shots, **kw)]

    # 既有的選法不變
    assert ids(annotated) == [2, 3]
    assert ids(annotated, cold=True) == [1, 2, 3]
    assert ids(annotated, with_ads=True) == [2, 3, 4]
    assert ids(annotated, everything=True) == [1, 2, 3, 5]
    assert ids(annotated, only={2, 5}) == [2]  # --only 只縮小，不會把純棚內的 5 加進來
    # 沒有 layout 的鏡頭表：預設一個都選不到，--only 也救不了，要 --all
    assert ids(plain) == [] and ids(plain, only={2, 3}) == []
    assert ids(plain, everything=True, only={2, 3}) == [2, 3]

    msg = micro_scan.no_target_message(plain, "shots.json")
    assert "no shot selected" in msg and "None of the shots has a `layout`" in msg
    assert "--all" in msg
    msg = micro_scan.no_target_message(plain, "shots.json", only={2, 3})
    assert "[2, 3]" in msg and "--all --only" in msg
    msg = micro_scan.no_target_message(plain, "shots.json", everything=True, only={99})
    assert "not in the shot list: [99]" in msg
    only_plain = [s for s in annotated if s["id"] in (1, 5)]
    assert "none is a target" in micro_scan.no_target_message(only_plain, "a.json")
    assert micro_scan.dropped_only(annotated, micro_scan.select_targets(annotated), None) is None
    note = micro_scan.dropped_only(annotated, [annotated[1]], {2, 5, 77})
    assert "not in the shot list: [77]" in note and "[5]" in note
