"""`scripts/editing_grammar/podcast_reference/` 的幀率與尺寸一般化——只測純函式。

這套工具原本寫死「每秒 24 格、橫式 16:9」（DOAC）。一般化之後兩件事必須同時成立：
24 fps、16:9 算出來的數字一格都不能變；23.976 fps 的說書片與 30 fps 的直式短片要算對。
這裡不呼叫 ffmpeg／ffprobe、不讀任何影片（CI 沒有），ffprobe 的輸出用寫死的 dict 代替。
"""

from __future__ import annotations

import importlib.util
import sys
from fractions import Fraction
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
_DIR = _REPO_ROOT / "scripts" / "editing_grammar" / "podcast_reference"


def _load(name: str):
    """照 `python -I <script>` 的方式載入：腳本自己把所在目錄塞進 sys.path 才 import 得到
    videometa。載完把 sys.path 還原，不留給其他測試。"""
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


vm = _load("videometa")
detect_cuts = _load("detect_cuts")
preflight = _load("preflight")
episode_files = _load("episode_files")
micro_summary = _load("micro_summary")

NTSC_FILM = Fraction(24000, 1001)


def _ffprobe(**stream) -> dict:
    base = {
        "codec_name": "h264",
        "width": 1920,
        "height": 1080,
        "sample_aspect_ratio": "1:1",
        "r_frame_rate": "24/1",
        "avg_frame_rate": "24/1",
        "duration": "7379.375000",
        "nb_frames": "177105",
    }
    base.update(stream)
    return {"streams": [base], "format": {"duration": "7379.440907"}}


# ---------------------------------------------------------------- 尺寸


@pytest.mark.parametrize(
    ("src", "long_side", "expected"),
    [
        ((1920, 1080), 64, (64, 36)),
        ((1080, 1920), 64, (36, 64)),
        ((1920, 1080), 384, (384, 216)),
        ((1080, 1920), 384, (216, 384)),
        ((1920, 1080), 480, (480, 270)),
        ((3840, 2160), 480, (480, 270)),
        ((1080, 1920), 480, (270, 480)),
        ((1920, 1080), 240, (240, 135)),
        ((1920, 1080), 640, (640, 360)),
        ((1920, 1080), 960, (960, 540)),
        ((480, 270), 384, (384, 216)),
        ((1080, 1080), 64, (64, 64)),
        ((1920, 804), 64, (64, 27)),
        ((2560, 1080), 480, (480, 203)),
    ],
)
def test_fit_long_side_keeps_the_aspect_ratio(src, long_side, expected):
    assert vm.fit_long_side(*src, long_side) == expected


@pytest.mark.parametrize("tile", [240, 250, 384, 399, 400, 512])
def test_fit_long_side_floor_matches_the_old_16_9_formula(tile):
    # triage_sheets.py 原本寫 th = tw * 9 // 16
    assert vm.fit_long_side(1920, 1080, tile, floor=True) == (tile, tile * 9 // 16)
    assert vm.fit_long_side(480, 270, tile, floor=True) == (tile, tile * 9 // 16)
    assert vm.fit_long_side(1080, 1920, tile, floor=True) == (tile * 9 // 16, tile)


def test_fit_long_side_rejects_nonsense():
    with pytest.raises(ValueError):
        vm.fit_long_side(0, 1080, 64)
    with pytest.raises(ValueError):
        vm.fit_long_side(1920, 1080, 0)


def test_display_size_applies_the_rotation_tag():
    assert vm.display_size(1920, 1080, 0) == (1920, 1080)
    assert vm.display_size(1920, 1080, 90) == (1080, 1920)
    assert vm.display_size(1920, 1080, -90) == (1080, 1920)
    assert vm.display_size(1920, 1080, 270) == (1080, 1920)
    assert vm.display_size(1920, 1080, 180) == (1920, 1080)


def test_orientation():
    assert vm.orientation(1920, 1080) == "landscape"
    assert vm.orientation(1080, 1920) == "portrait"
    assert vm.orientation(1080, 1080) == "square"


# ---------------------------------------------------------------- 幀率


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("24/1", (24, 1)),
        ("30/1", (30, 1)),
        ("24000/1001", (24000, 1001)),
        ("30000/1001", (30000, 1001)),
        ("48/2", (24, 1)),
        ("25", (25, 1)),
        ("29.97", (2997, 100)),
        ("0/0", None),
        ("24/0", None),
        ("N/A", None),
        ("", None),
        (None, None),
        ("abc", None),
    ],
)
def test_parse_rate(text, expected):
    assert vm.parse_rate(text) == expected


def test_rate_is_vfr_only_when_both_rates_are_known_and_differ():
    assert vm.rate_is_vfr("30/1", "30/1") is False
    assert vm.rate_is_vfr("48/2", "24/1") is False
    assert vm.rate_is_vfr("30/1", "2997/100") is True
    assert vm.rate_is_vfr("60/1", "30/1") is True
    assert vm.rate_is_vfr("30/1", "0/0") is False


def test_frame_time_at_24fps_is_bit_identical_to_the_old_division():
    rate = vm.Rate(24, 1)
    for f in range(0, 200_000, 7):
        assert rate.t(f) == f / 24.0
        assert rate.t(f - 0.5) == (f - 0.5) / 24  # micro_scan 的半格 seek


def test_ntsc_film_does_not_drift():
    # 專注力協定：26494 格、1105.020583 秒。用 24.0 算會差 1.1 秒。
    rate = vm.Rate(24000, 1001)
    assert rate.t(26494) == pytest.approx(1105.020583, abs=1e-5)
    assert rate.t(26494) - 26494 / 24.0 == pytest.approx(1.104, abs=1e-3)


def test_seek_point_is_the_middle_of_the_previous_frame():
    # 用格起點四捨五入到毫秒去 seek，24 fps 有三分之一的位置會拿到下一格
    rate = vm.Rate(24, 1)
    assert rate.seek_s(0) == 0.0
    assert rate.seek_s(1) == 0.5 / 24
    for f in (1, 7, 13, 12808, 100003):
        assert rate.t(f - 1) < rate.seek_s(f) < rate.t(f)
        assert float(f"{rate.seek_s(f):.5f}") < rate.t(f)  # 印成五位小數後仍在那一格之前
        assert float(f"{rate.t(f):.3f}") > rate.t(f)  # 舊寫法：進位後落在那一格之後
    ntsc = vm.Rate(24000, 1001)
    assert ntsc.t(599) < ntsc.seek_s(600) < ntsc.t(600)


def test_rate_from_float():
    assert vm.Rate.from_float(24.0) == vm.Rate(24, 1)
    assert vm.Rate.from_float(23.976023976023978) == vm.Rate(24000, 1001)
    assert vm.Rate.from_float(29.97002997002997) == vm.Rate(30000, 1001)
    assert vm.Rate.from_float(30) == vm.Rate(30, 1)
    with pytest.raises(ValueError):
        vm.Rate.from_float(0)


def test_frame_at_is_exact_for_decimal_strings():
    rate = vm.Rate(30, 1)
    assert 4.1 * 30 < 123  # 浮點數會掉到 122 格
    assert rate.frame_at("4.1") == 123
    assert rate.frame_at(Fraction(4, 5)) == 24
    assert vm.Rate(24000, 1001).frame_at("0.8") == 19


# 腳本裡「其實是時間」的格數常數：(秒, 24 fps 時原本寫死的格數)
_LEGACY_24 = [
    (Fraction(1), 24),
    (Fraction(5, 24), 5),
    (Fraction(1, 2), 12),
    (Fraction(1, 8), 3),
    (Fraction(1, 12), 2),
    (Fraction(15, 24), 15),
    (Fraction(3, 4), 18),
    (Fraction(1, 4), 6),
    (Fraction(2, 24), 2),
]


@pytest.mark.parametrize("fps", [24, 24.0, Fraction(24), (24, 1), vm.Rate(24, 1)])
def test_sec_to_frames_gives_back_the_legacy_counts_at_24fps(fps):
    for seconds, frames in _LEGACY_24:
        assert vm.sec_to_frames(seconds, fps) == frames


def test_sec_to_frames_at_23_976_matches_24():
    for seconds, frames in _LEGACY_24:
        assert vm.sec_to_frames(seconds, NTSC_FILM) == frames
        assert vm.sec_to_frames(seconds, 23.976023976023978) == frames


def test_sec_to_frames_scales_with_the_frame_rate():
    assert vm.sec_to_frames(1, 30) == 30
    assert vm.sec_to_frames(Fraction(1, 2), 30) == 15
    assert vm.sec_to_frames(Fraction(5, 24), 30) == 6  # 6.25
    assert vm.sec_to_frames(Fraction(1, 12), 30) == 3  # 2.5 進位
    assert vm.sec_to_frames(Fraction(1, 2), 60) == 30
    assert vm.sec_to_frames(Fraction(1, 100), 24) == 0
    assert vm.sec_to_frames(Fraction(1, 100), 24, 1) == 1


def test_detect_cuts_windows_are_unchanged_at_24fps():
    legacy = {"base": 24, "debounce": 5, "span": 12, "merge": 3, "min_run": 2}
    assert detect_cuts.windows(vm.Rate(24, 1)) == legacy
    assert detect_cuts.windows(24.0) == legacy
    assert detect_cuts.windows(vm.Rate(24000, 1001)) == legacy
    assert detect_cuts.windows(vm.Rate(30, 1)) == {
        "base": 30,
        "debounce": 6,
        "span": 15,
        "merge": 4,
        "min_run": 3,
    }


def test_shot_keyframes_at_24fps_are_the_old_ones():
    for f0 in (0, 7, 1000):
        for length in range(1, 80):
            f1 = f0 + length
            old = {"b": f0 + length // 2}
            if length >= 18:
                old["a"] = f0 + 3
                old["c"] = f1 - 4
            new = vm.shot_keyframes(f0, f1, vm.Rate(24, 1))
            assert new == old
            assert list(new) == list(old)  # shots.json 的鍵順序是 b, a, c


def test_shot_keyframes_at_30fps_stay_inside_the_shot():
    rate = vm.Rate(30, 1)
    assert vm.shot_keyframes(0, 22, rate) == {"b": 11}  # 不到 0.75 秒只取中間格
    assert vm.shot_keyframes(0, 23, rate) == {"b": 11, "a": 4, "c": 18}
    for length in range(1, 200):
        pts = vm.shot_keyframes(100, 100 + length, rate)
        assert all(100 <= f < 100 + length for f in pts.values())


def test_sample_frames_for_the_contact_sheet():
    rate = vm.Rate(30, 1)
    frames = vm.sample_frames("0.8", "5.0", "0.1", rate)
    assert len(frames) == 43
    assert frames[0] == 24 and frames[-1] == 150
    assert frames == list(range(24, 151, 3))
    assert len(vm.sample_frames("0.8", "5.0", "0.1", vm.Rate(24000, 1001))) == 43
    assert vm.sample_frames("0", "10", "1", rate, n_frames=91) == [0, 30, 60, 90]
    with pytest.raises(ValueError):
        vm.sample_frames("1", "2", "0", rate)


# ---------------------------------------------------------------- video_meta.json


def test_build_meta_doac_landscape_24fps():
    meta = vm.build_meta(_ffprobe(), "video.mp4")
    assert (meta["fps_num"], meta["fps_den"], meta["fps"]) == (24, 1, 24.0)
    assert (meta["width"], meta["height"]) == (1920, 1080)
    assert meta["orientation"] == "landscape" and meta["portrait"] is False
    assert meta["vfr"] is False
    assert meta["nb_frames"] == 177105
    assert meta["duration"] == pytest.approx(7379.375)
    assert meta["rotation"] == 0


def test_build_meta_portrait_30fps():
    meta = vm.build_meta(
        _ffprobe(
            width=1080,
            height=1920,
            r_frame_rate="30/1",
            avg_frame_rate="30/1",
            duration="67.566667",
            nb_frames="2027",
        )
    )
    assert (meta["fps_num"], meta["fps_den"]) == (30, 1)
    assert meta["portrait"] is True and meta["orientation"] == "portrait"
    assert vm.fit_long_side(meta["width"], meta["height"], 64) == (36, 64)


def test_build_meta_ntsc_film_4k():
    meta = vm.build_meta(
        _ffprobe(
            width=3840,
            height=2160,
            r_frame_rate="24000/1001",
            avg_frame_rate="24000/1001",
            duration="1105.020583",
            nb_frames="26494",
        )
    )
    assert (meta["fps_num"], meta["fps_den"]) == (24000, 1001)
    assert meta["nb_frames"] / meta["fps"] == pytest.approx(meta["duration"], abs=0.05)
    assert vm.fit_long_side(meta["width"], meta["height"], 480) == (480, 270)


def test_build_meta_rotation_swaps_width_and_height():
    rotated = _ffprobe(side_data_list=[{"side_data_type": "Display Matrix", "rotation": -90}])
    meta = vm.build_meta(rotated)
    assert (meta["width"], meta["height"]) == (1080, 1920)
    assert (meta["coded_width"], meta["coded_height"]) == (1920, 1080)
    assert meta["rotation"] == 270 and meta["portrait"] is True
    assert vm.build_meta(_ffprobe(tags={"rotate": "90"}))["portrait"] is True


def test_build_meta_vfr_uses_the_average_rate():
    meta = vm.build_meta(_ffprobe(r_frame_rate="60/1", avg_frame_rate="2997/100"))
    assert meta["vfr"] is True
    assert (meta["fps_num"], meta["fps_den"]) == (2997, 100)


def test_build_meta_without_frame_count_or_stream_duration():
    probe = _ffprobe(nb_frames="N/A", duration="N/A")
    meta = vm.build_meta(probe)
    assert meta["nb_frames"] is None
    assert meta["duration"] == pytest.approx(7379.440907)  # 退回容器長度
    assert meta["nb_frames_est"] == round(7379.440907 * 24)


def test_build_meta_needs_a_video_stream_and_a_rate():
    with pytest.raises(ValueError):
        vm.build_meta({"streams": []})
    with pytest.raises(ValueError):
        vm.build_meta(_ffprobe(r_frame_rate="0/0", avg_frame_rate="0/0"))


def test_meta_round_trip(tmp_path):
    assert vm.read_meta(tmp_path) is None
    meta = vm.build_meta(_ffprobe(), "影片.mp4")
    path = vm.write_meta(tmp_path / "analysis", meta)
    assert path == tmp_path / "analysis" / "video_meta.json"
    assert vm.read_meta(tmp_path / "analysis") == meta
    assert vm.size_of(meta) == (1920, 1080)
    assert vm.size_of(None) is None


def test_load_meta_without_a_video_reads_the_file(tmp_path):
    assert vm.load_meta(analysis_dir=tmp_path) == (None, "")
    meta = vm.build_meta(_ffprobe())
    vm.write_meta(tmp_path, meta)
    assert vm.load_meta(analysis_dir=tmp_path) == (meta, "video_meta.json")


def test_resolve_rate_precedence():
    warnings: list[str] = []
    meta = vm.build_meta(_ffprobe(r_frame_rate="30/1", avg_frame_rate="30/1"))

    # 影片／video_meta.json 最優先；cuts.json、--fps 不一致只警告
    rate = vm.resolve_rate(meta, "video_meta.json", cuts_fps=24.0, cli_fps=25, warn=warnings.append)
    assert (rate.num, rate.den, rate.source) == (30, 1, "video_meta.json")
    assert len(warnings) == 2

    warnings.clear()
    rate = vm.resolve_rate(None, "", cuts_fps=23.976023976023978, cli_fps=24, warn=warnings.append)
    assert (rate.num, rate.den, rate.source) == (24000, 1001, "cuts.json")

    warnings.clear()
    rate = vm.resolve_rate(None, "", cli_fps=30, warn=warnings.append)
    assert (rate.num, rate.den, rate.source) == (30, 1, "--fps")
    assert warnings == []


def test_resolve_rate_falls_back_to_24_with_a_warning():
    warnings: list[str] = []
    rate = vm.resolve_rate(None, "", warn=warnings.append)
    assert (rate.num, rate.den, rate.fps, rate.source) == (24, 1, 24.0, "default")
    assert len(warnings) == 1 and "24" in warnings[0]


# ---------------------------------------------------------------- preflight


def test_preflight_wants_cuda_visible_devices_minus_one():
    assert preflight.cuda_disabled({"CUDA_VISIBLE_DEVICES": "-1"}) is True
    assert preflight.cuda_disabled({"CUDA_VISIBLE_DEVICES": " -1 "}) is True
    assert preflight.cuda_disabled({}) is False
    assert preflight.cuda_disabled({"CUDA_VISIBLE_DEVICES": ""}) is False
    assert preflight.cuda_disabled({"CUDA_VISIBLE_DEVICES": "0"}) is False
    assert preflight.cuda_disabled({"CUDA_VISIBLE_DEVICES": "0,-1"}) is False


def test_preflight_finds_the_git_tree_above_the_episode_dir(tmp_path):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    (worktree / ".git").write_text(
        "gitdir: elsewhere\n", encoding="utf-8"
    )  # worktree 的 .git 是檔案

    assert preflight.git_root(repo) == repo.resolve()
    assert preflight.git_root(repo / "data" / "episode" / "analysis") == repo.resolve()  # 還不存在
    assert preflight.git_root(worktree / "x") == worktree.resolve()
    outside = preflight.git_root(tmp_path / "plain" / "episode")
    assert outside == preflight.git_root(tmp_path)  # tmp 本身在不在 repo 裡都成立
    assert outside not in (repo.resolve(), worktree.resolve())


def test_preflight_blocks_a_non_ascii_episode_dir_on_windows():
    # Windows 上 cv2.imwrite 對非英數路徑回 False、不丟例外，抽出來的圖會無聲消失
    assert len(preflight.path_errors("E:/video example/專注力協定", "nt")) == 1
    assert preflight.path_errors("E:/video example/focus-protocol", "nt") == []
    assert preflight.path_errors("E:/video example/_regress_skill/zhong", "nt") == []
    assert preflight.path_errors("/data/專注力協定", "posix") == []
    assert preflight.EXIT_PATH == 5
    assert len({preflight.EXIT_GPU, preflight.EXIT_GIT, preflight.EXIT_VIDEO, 5}) == 4


def test_preflight_warnings():
    assert preflight.video_warnings(vm.build_meta(_ffprobe())) == []
    vfr = preflight.video_warnings(vm.build_meta(_ffprobe(avg_frame_rate="2997/125")))
    assert len(vfr) == 1 and "幀率不固定" in vfr[0]
    rot = preflight.video_warnings(vm.build_meta(_ffprobe(tags={"rotate": "90"})))
    assert len(rot) == 1 and "旋轉" in rot[0]
    assert len(preflight.video_warnings(vm.build_meta(_ffprobe(nb_frames="N/A")))) == 1
    assert len(preflight.video_warnings(vm.build_meta(_ffprobe(sample_aspect_ratio="4:3")))) == 1


# ---------------------------------------------------------------- 缺檔不可以默默用主樣本的值


def test_missing_segments_json_stops_with_instructions(tmp_path):
    with pytest.raises(SystemExit) as exc:
        episode_files.load_segments(tmp_path)
    msg = str(exc.value)
    assert "missing segments.json" in msg
    assert '"cold_open_end"' in msg and '"host_ask_end"' in msg  # 印出需要的格式
    assert "find_segments.py" in msg and "--doac-nate-segments" in msg


def test_nate_segments_only_when_asked(tmp_path):
    notes: list[str] = []
    seg = episode_files.load_segments(tmp_path, use_nate=True, note=notes.append)
    assert seg == {"cold_open_end": 106.0, "host_ask_end": 131.0}
    assert len(notes) == 1


def test_segments_json_wins_over_the_flag(tmp_path):
    (tmp_path / "segments.json").write_text(
        '{"cold_open_end": 102.292, "host_ask_end": 128.708, "source": "triage"}', encoding="utf-8"
    )
    notes: list[str] = []
    assert episode_files.load_segments(tmp_path, note=notes.append)["cold_open_end"] == 102.292
    assert notes == []
    seg = episode_files.load_segments(tmp_path, use_nate=True, note=notes.append)
    assert seg["host_ask_end"] == 128.708 and seg["source"] == "triage"
    assert len(notes) == 1 and "ignored" in notes[0]


def test_segments_json_without_the_two_numbers_stops(tmp_path):
    (tmp_path / "segments.json").write_text('{"cold_open_end": 100}', encoding="utf-8")
    with pytest.raises(SystemExit):
        episode_files.load_segments(tmp_path, use_nate=True)


def test_missing_speakers_json_stops_unless_asked_for_nate(tmp_path):
    with pytest.raises(SystemExit) as exc:
        episode_files.load_speakers(tmp_path)
    assert "missing speakers.json" in str(exc.value) and "--doac-nate-speakers" in str(exc.value)
    notes: list[str] = []
    names = episode_files.load_speakers(tmp_path, use_nate=True, note=notes.append)
    assert names == {"0": "NATE", "1": "STEVEN"}
    (tmp_path / "speakers.json").write_text('{"0": "鐘穎", "1": "修修"}', encoding="utf-8")
    assert episode_files.load_speakers(tmp_path) == {"0": "鐘穎", "1": "修修"}
    (tmp_path / "speakers.json").write_text('{"0": "MICHAEL"}', encoding="utf-8")
    with pytest.raises(SystemExit):
        episode_files.load_speakers(tmp_path)


def test_pop_flag_keeps_positional_arguments_in_place():
    argv = ["stats_timing.py", "--doac-nate-segments", "ep", "out.json"]
    assert episode_files.pop_flag(argv, "--doac-nate-segments") is True
    assert argv == ["stats_timing.py", "ep", "out.json"]
    assert episode_files.pop_flag(argv, "--doac-nate-segments") is False
    assert argv == ["stats_timing.py", "ep", "out.json"]


# ---------------------------------------------------------------- 逐格統計換成秒


def test_micro_summary_seconds_follow_the_frame_rate():
    frames = [10, 12, 9, 10, None]
    assert micro_summary.q(frames) == [9.75, 10.0, 10.5]  # 既有的格數統計不變
    assert micro_summary.q_seconds(frames, 24.0) == [0.406, 0.417, 0.438]
    assert micro_summary.q_seconds(frames, 30.0) == [0.325, 0.333, 0.35]
    assert micro_summary.q_seconds([], 24.0) is None
    assert micro_summary.q_seconds([None], 24.0) is None


# ---------------------------------------------------------------- prep_review 的說話者標籤


def test_prep_review_speaker_labels(tmp_path):
    pytest.importorskip("cv2")  # prep_review.py 會 import OpenCV；CI 沒裝就跳過
    prep_review = _load("prep_review")
    assert prep_review.load_names(tmp_path) == {}
    assert prep_review.speaker_label({}, 0) == "SPK0"
    assert prep_review.speaker_label({}, 2) == "SPK2"
    # 只有 speakers.json（build_transcript／stats_edit 讀的那一份）時就用它
    (tmp_path / "speakers.json").write_text('{"0": "NATE", "1": "STEVEN"}', encoding="utf-8")
    names = prep_review.load_names(tmp_path)
    assert prep_review.speaker_label(names, 0) == "NATE"
    assert prep_review.speaker_label(names, 3) == "SPK3"
    # speaker_names.json 存在時優先
    (tmp_path / "speaker_names.json").write_text(
        '{"0": "NATE(guest)", "1": "STEVEN(host)"}', encoding="utf-8"
    )
    names = prep_review.load_names(tmp_path)
    assert prep_review.speaker_label(names, 0) == "NATE(guest)"
    assert prep_review.speaker_label(names, 1) == "STEVEN(host)"
    assert prep_review.speaker_label(names, 2) == "SPK2"  # 名單沒列到的不可以 KeyError
