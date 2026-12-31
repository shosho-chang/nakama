"""shared/auphonic.py 單元測試。

所有 HTTP 呼叫和 subprocess 都用 mock，不需要真實 API key 或 ffmpeg。
"""

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from shared import auphonic
from shared.auphonic import (
    AuphonicAlignmentError,
    _align_trim,
    _download_result,
    _find_available_account,
    _get_audio_duration,
    _load_accounts,
    _load_env_defaults,
    normalize,
)


@pytest.fixture(autouse=True)
def clear_auphonic_env(monkeypatch):
    """避免開發機 .env 的 AUPHONIC_ACCOUNT_* 污染 mock 測試。"""
    for i in range(1, 6):
        monkeypatch.delenv(f"AUPHONIC_ACCOUNT_{i}", raising=False)


# ── 帳號載入 ──


def test_load_accounts_success(monkeypatch):
    monkeypatch.setenv("AUPHONIC_ACCOUNT_1", "a@test.com,key1")
    monkeypatch.setenv("AUPHONIC_ACCOUNT_2", "b@test.com,key2")
    accounts = _load_accounts()
    assert len(accounts) == 2
    assert accounts[0].email == "a@test.com"
    assert accounts[0].api_key == "key1"
    assert accounts[1].email == "b@test.com"


def test_load_accounts_with_spaces(monkeypatch):
    monkeypatch.setenv("AUPHONIC_ACCOUNT_1", " a@test.com , key1 ")
    accounts = _load_accounts()
    assert accounts[0].email == "a@test.com"
    assert accounts[0].api_key == "key1"


def test_load_accounts_skip_empty(monkeypatch):
    monkeypatch.setenv("AUPHONIC_ACCOUNT_1", "a@test.com,key1")
    monkeypatch.setenv("AUPHONIC_ACCOUNT_2", "")
    monkeypatch.setenv("AUPHONIC_ACCOUNT_3", "c@test.com,key3")
    accounts = _load_accounts()
    assert len(accounts) == 2


def test_load_accounts_skip_malformed(monkeypatch):
    monkeypatch.setenv("AUPHONIC_ACCOUNT_1", "no_comma_here")
    monkeypatch.setenv("AUPHONIC_ACCOUNT_2", "ok@test.com,key2")
    accounts = _load_accounts()
    assert len(accounts) == 1
    assert accounts[0].email == "ok@test.com"


def test_load_accounts_none_set(monkeypatch):
    for i in range(1, 6):
        monkeypatch.delenv(f"AUPHONIC_ACCOUNT_{i}", raising=False)
    with pytest.raises(ValueError, match="未設定"):
        _load_accounts()


# ── .env 參數讀取 ──


def test_load_env_defaults_uses_defaults(monkeypatch):
    """未設定任何環境變數時，使用程式碼預設值。"""
    for key in [
        "AUPHONIC_LOUDNESS",
        "AUPHONIC_DENOISE",
        "AUPHONIC_DENOISE_METHOD",
        "AUPHONIC_TRIM_JINGLE",
    ]:
        monkeypatch.delenv(key, raising=False)

    defaults = _load_env_defaults()
    assert defaults["loudness_target"] == -16.0
    assert defaults["denoise"] is True
    assert defaults["denoise_method"] == "dynamic"
    assert defaults["trim_jingle"] is True


def test_load_env_defaults_reads_env(monkeypatch):
    monkeypatch.setenv("AUPHONIC_LOUDNESS", "-14")
    monkeypatch.setenv("AUPHONIC_DENOISE", "false")
    monkeypatch.setenv("AUPHONIC_DENOISE_METHOD", "speech_isolation")
    monkeypatch.setenv("AUPHONIC_TRIM_JINGLE", "false")

    defaults = _load_env_defaults()
    assert defaults["loudness_target"] == -14.0
    assert defaults["denoise"] is False
    assert defaults["denoise_method"] == "speech_isolation"
    assert defaults["trim_jingle"] is False


# ── Audio Duration ──


def test_get_audio_duration():
    ffprobe_output = json.dumps({"format": {"duration": "123.456"}})
    mock_result = MagicMock(stdout=ffprobe_output)

    with patch("shared.auphonic.subprocess.run", return_value=mock_result) as mock_run:
        duration = _get_audio_duration(Path("/fake/audio.mp3"))

    assert duration == pytest.approx(123.456)
    mock_run.assert_called_once()
    assert mock_run.call_args[0][0][0] == "ffprobe"


# ── Find Available Account ──


def test_find_available_account_first_has_credits(monkeypatch):
    monkeypatch.setenv("AUPHONIC_ACCOUNT_1", "a@test.com,key1")
    monkeypatch.setenv("AUPHONIC_ACCOUNT_2", "b@test.com,key2")

    mock_resp = MagicMock()
    mock_resp.json.return_value = {"data": {"credits": 2.0}}
    mock_resp.raise_for_status = MagicMock()

    with patch("shared.auphonic.httpx.get", return_value=mock_resp):
        account = _find_available_account(3600)

    assert account.email == "a@test.com"
    assert account.api_key == "key1"


def test_find_available_account_fallback_to_second(monkeypatch):
    monkeypatch.setenv("AUPHONIC_ACCOUNT_1", "a@test.com,key1")
    monkeypatch.setenv("AUPHONIC_ACCOUNT_2", "b@test.com,key2")

    responses = [
        {"data": {"credits": 0.01}},  # key1: 不夠
        {"data": {"credits": 2.0}},  # key2: 夠
    ]
    call_count = 0

    def mock_get(*args, **kwargs):
        nonlocal call_count
        resp = MagicMock()
        resp.json.return_value = responses[call_count]
        resp.raise_for_status = MagicMock()
        call_count += 1
        return resp

    with patch("shared.auphonic.httpx.get", side_effect=mock_get):
        account = _find_available_account(3600)

    assert account.email == "b@test.com"


def test_find_available_account_all_empty(monkeypatch):
    monkeypatch.setenv("AUPHONIC_ACCOUNT_1", "a@test.com,key1")
    monkeypatch.setenv("AUPHONIC_ACCOUNT_2", "b@test.com,key2")

    mock_resp = MagicMock()
    mock_resp.json.return_value = {"data": {"credits": 0.0}}
    mock_resp.raise_for_status = MagicMock()

    with patch("shared.auphonic.httpx.get", return_value=mock_resp):
        with pytest.raises(ValueError, match="餘額不足"):
            _find_available_account(3600)


def test_find_available_account_api_error_skips(monkeypatch):
    monkeypatch.setenv("AUPHONIC_ACCOUNT_1", "bad@test.com,bad_key")
    monkeypatch.setenv("AUPHONIC_ACCOUNT_2", "good@test.com,good_key")

    call_count = 0

    def mock_get(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            raise Exception("API error")
        resp = MagicMock()
        resp.json.return_value = {"data": {"credits": 2.0}}
        resp.raise_for_status = MagicMock()
        return resp

    with patch("shared.auphonic.httpx.get", side_effect=mock_get):
        account = _find_available_account(60)

    assert account.email == "good@test.com"


# ── Jingle 對齊裁切 ──

np = pytest.importorskip("numpy")
SR = 200  # 測試用低取樣率，整支運算才快


def _run_align(monkeypatch, source, output) -> tuple[Path, list[str]]:
    """用記憶體裡的聲音跑 _align_trim，回傳 (結果路徑, ffmpeg 指令)。"""
    audio = {"source.wav": source, "out_normalized.wav": output}

    def decode(path, duration, start=0.0):
        first = int(round(start * SR))
        return audio[path.name][first : first + int(round(duration * SR))]

    monkeypatch.setattr(auphonic, "_ALIGN_SR", SR)
    monkeypatch.setattr(auphonic, "_decode_mono", decode)
    monkeypatch.setattr(auphonic, "_get_audio_duration", lambda p: len(audio[p.name]) / SR)
    with patch("shared.auphonic.subprocess.run") as run:
        result = _align_trim(Path("/fake/out_normalized.wav"), Path("/fake/source.wav"))
    return result, run.call_args[0][0]


def _noise(seconds: float, seed: int):
    return np.random.default_rng(seed).normal(size=int(seconds * SR)).astype(np.float32)


def _with_quiet_opening(source, seed: int = 9):
    """開頭 25 秒降噪後跟原始檔不相關（2026-12-31 高見龍、王梓沅的狀況）。"""
    processed = source.copy()
    processed[: 25 * SR] = _noise(25, seed) * 0.01
    return processed


@pytest.mark.parametrize("head", [0.0, 6.41])
def test_align_trim_ignores_uncorrelated_opening(monkeypatch, head):
    source = _noise(600, 1)
    output = np.concatenate([_noise(head, 2), _with_quiet_opening(source), _noise(3.44, 3)])

    result, cmd = _run_align(monkeypatch, source, output)

    assert result.stem == "out_normalized_trimmed"
    assert float(cmd[cmd.index("-ss") + 1]) == pytest.approx(head, abs=0.01)
    assert float(cmd[cmd.index("-t") + 1]) == pytest.approx(600.0)


def test_align_trim_short_recording(monkeypatch):
    source = _noise(12, 4)
    _, cmd = _run_align(monkeypatch, source, np.concatenate([_noise(6.41, 5), source]))
    assert float(cmd[cmd.index("-ss") + 1]) == pytest.approx(6.41, abs=0.01)


def test_align_trim_refuses_to_guess(monkeypatch):
    """整支都對不起來時停下來，不能退回固定裁 6 秒。"""
    with pytest.raises(AuphonicAlignmentError, match="對不齊"):
        _run_align(monkeypatch, _noise(600, 6), _noise(612, 7))


def test_align_trim_refuses_when_offset_changes_midway(monkeypatch):
    source = _noise(600, 8)
    output = np.concatenate([source[: 300 * SR], _noise(2, 10), source[300 * SR :]])
    with pytest.raises(AuphonicAlignmentError):
        _run_align(monkeypatch, source, output)


# ── normalize 整合測試（全 mock）──


def test_normalize_full_flow(tmp_path, monkeypatch):
    """測試 normalize 的完整流程（所有外部呼叫都 mock）。"""
    monkeypatch.setenv("AUPHONIC_ACCOUNT_1", "test@test.com,test_key")

    audio = tmp_path / "test.mp3"
    audio.write_bytes(b"fake audio data")

    from shared.auphonic import AuphonicAccount

    mock_account = AuphonicAccount(email="test@test.com", api_key="test_key")

    with (
        patch("shared.auphonic._get_audio_duration", return_value=300.0),
        patch("shared.auphonic._find_available_account", return_value=mock_account),
        patch("shared.auphonic._create_production", return_value="uuid-123"),
        patch("shared.auphonic._upload_file"),
        patch(
            "shared.auphonic._start_and_wait",
            return_value={
                "uuid": "uuid-123",
                "status": 3,
                "output_files": [
                    {
                        "format": "wav",
                        "ending": "wav",
                        "filename": "test.wav",
                        "download_url": (
                            "https://auphonic.com/api/download/audio-result/uuid-123/test.wav"
                        ),
                    }
                ],
                "output_basename": "test",
            },
        ),
        patch("shared.auphonic._download_result") as mock_download,
        patch("shared.auphonic._align_trim") as mock_trim,
    ):
        normalized = tmp_path / "test_normalized.wav"
        mock_download.return_value = normalized
        normalized.write_bytes(b"normalized audio")

        trimmed = tmp_path / "test_normalized_trimmed.wav"
        mock_trim.return_value = trimmed
        trimmed.write_bytes(b"trimmed audio")

        result = normalize(str(audio), output_dir=str(tmp_path))

    assert result == trimmed
    mock_trim.assert_called_once()


def test_normalize_skip_jingle_trim(tmp_path, monkeypatch):
    """trim_jingle=False 覆寫時不裁切。"""
    monkeypatch.setenv("AUPHONIC_ACCOUNT_1", "test@test.com,test_key")

    audio = tmp_path / "test.mp3"
    audio.write_bytes(b"fake audio data")

    from shared.auphonic import AuphonicAccount

    mock_account = AuphonicAccount(email="test@test.com", api_key="test_key")

    with (
        patch("shared.auphonic._get_audio_duration", return_value=300.0),
        patch("shared.auphonic._find_available_account", return_value=mock_account),
        patch("shared.auphonic._create_production", return_value="uuid-123"),
        patch("shared.auphonic._upload_file"),
        patch(
            "shared.auphonic._start_and_wait",
            return_value={
                "uuid": "uuid-123",
                "status": 3,
                "output_files": [
                    {
                        "format": "wav",
                        "ending": "wav",
                        "filename": "test.wav",
                        "download_url": (
                            "https://auphonic.com/api/download/audio-result/uuid-123/test.wav"
                        ),
                    }
                ],
                "output_basename": "test",
            },
        ),
        patch("shared.auphonic._download_result") as mock_download,
        patch("shared.auphonic._align_trim") as mock_trim,
    ):
        normalized = tmp_path / "test_normalized.wav"
        mock_download.return_value = normalized
        normalized.write_bytes(b"normalized audio")

        result = normalize(str(audio), output_dir=str(tmp_path), trim_jingle=False)

    mock_trim.assert_not_called()
    assert result == normalized


def test_normalize_override_params(tmp_path, monkeypatch):
    """keyword args 可覆寫 .env 預設值。"""
    monkeypatch.setenv("AUPHONIC_ACCOUNT_1", "test@test.com,test_key")
    monkeypatch.setenv("AUPHONIC_LOUDNESS", "-16")

    audio = tmp_path / "test.mp3"
    audio.write_bytes(b"fake audio data")

    from shared.auphonic import AuphonicAccount

    mock_account = AuphonicAccount(email="test@test.com", api_key="test_key")

    with (
        patch("shared.auphonic._get_audio_duration", return_value=300.0),
        patch("shared.auphonic._find_available_account", return_value=mock_account),
        patch("shared.auphonic._create_production", return_value="uuid-123") as mock_create,
        patch("shared.auphonic._upload_file"),
        patch(
            "shared.auphonic._start_and_wait",
            return_value={
                "uuid": "uuid-123",
                "status": 3,
                "output_files": [
                    {
                        "format": "wav",
                        "ending": "wav",
                        "filename": "test.wav",
                        "download_url": (
                            "https://auphonic.com/api/download/audio-result/uuid-123/test.wav"
                        ),
                    }
                ],
                "output_basename": "test",
            },
        ),
        patch("shared.auphonic._download_result") as mock_download,
        patch("shared.auphonic._align_trim") as mock_trim,
    ):
        normalized = tmp_path / "test_normalized.wav"
        mock_download.return_value = normalized
        normalized.write_bytes(b"normalized audio")
        mock_trim.return_value = normalized

        normalize(str(audio), output_dir=str(tmp_path), loudness_target=-14)

    # 確認傳給 _create_production 的 params 用了覆寫值
    call_kwargs = mock_create.call_args
    assert call_kwargs.kwargs["params"]["loudness_target"] == -14


def test_normalize_file_not_found():
    with pytest.raises(FileNotFoundError, match="音檔不存在"):
        normalize("/nonexistent/audio.mp3")


def test_normalize_persists_bound_uuid_before_upload(tmp_path, monkeypatch):
    monkeypatch.setenv("AUPHONIC_ACCOUNT_1", "test@test.com,test_key")
    audio = tmp_path / "large.wav"
    audio.write_bytes(b"source bytes")

    from shared.auphonic import AuphonicAccount

    account = AuphonicAccount(email="test@test.com", api_key="test_key")
    with (
        patch("shared.auphonic._get_audio_duration", return_value=4257.238),
        patch("shared.auphonic._find_available_account", return_value=account),
        patch("shared.auphonic._create_production", return_value="uuid-resumable"),
        patch("shared.auphonic._upload_file", side_effect=RuntimeError("connection lost")),
    ):
        with pytest.raises(RuntimeError, match="connection lost"):
            normalize(audio, output_dir=tmp_path, trim_jingle=False)

    receipt = json.loads((tmp_path / "auphonic-production.v1.json").read_text())
    assert receipt["schema"] == "nakama.auphonic-production.v1"
    assert receipt["production_uuid"] == "uuid-resumable"
    assert receipt["stage"] == "created"
    assert receipt["source_size_bytes"] == len(b"source bytes")


def test_normalize_resumes_remote_processing_without_duplicate_create(tmp_path, monkeypatch):
    monkeypatch.setenv("AUPHONIC_ACCOUNT_1", "test@test.com,test_key")
    audio = tmp_path / "large.wav"
    audio.write_bytes(b"source bytes")

    from shared.auphonic import AuphonicAccount

    account = AuphonicAccount(email="test@test.com", api_key="test_key")
    with (
        patch("shared.auphonic._get_audio_duration", return_value=4257.238),
        patch("shared.auphonic._find_available_account", return_value=account),
        patch("shared.auphonic._create_production", return_value="uuid-resumable"),
        patch("shared.auphonic._upload_file", side_effect=RuntimeError("connection lost")),
    ):
        with pytest.raises(RuntimeError):
            normalize(audio, output_dir=tmp_path, trim_jingle=False)

    finished = {
        "uuid": "uuid-resumable",
        "status": 3,
        "output_files": [{"download_url": "https://example.test/result.wav"}],
    }
    normalized = tmp_path / "large_normalized.wav"

    def fake_download(_key, _data, path):
        path.write_bytes(b"normalized")
        return path

    with (
        patch("shared.auphonic._get_audio_duration", return_value=4257.238),
        patch("shared.auphonic._create_production") as create,
        patch("shared.auphonic._upload_file") as upload,
        patch(
            "shared.auphonic._get_production_data",
            return_value={"uuid": "uuid-resumable", "status": 4},
        ),
        patch("shared.auphonic._start_and_wait", return_value=finished) as wait,
        patch("shared.auphonic._download_result", side_effect=fake_download),
    ):
        result = normalize(audio, output_dir=tmp_path, trim_jingle=False)

    assert result == normalized
    create.assert_not_called()
    upload.assert_not_called()
    assert wait.call_args.kwargs["start"] is False
    assert wait.call_args.kwargs["timeout"] >= 4257
    receipt = json.loads((tmp_path / "auphonic-production.v1.json").read_text())
    assert receipt["stage"] == "downloaded"


def test_download_result_streams_to_atomic_partial_file(tmp_path):
    response = MagicMock()
    response.__enter__.return_value = response
    response.__exit__.return_value = False
    response.iter_bytes.return_value = [b"first", b"second"]
    output = tmp_path / "normalized.wav"

    with patch("shared.auphonic.httpx.stream", return_value=response) as stream:
        result = _download_result(
            "secret",
            {"output_files": [{"download_url": "https://example.test/result.wav"}]},
            output,
        )

    assert result == output
    assert output.read_bytes() == b"firstsecond"
    assert not output.with_suffix(".wav.part").exists()
    response.raise_for_status.assert_called_once()
    stream.assert_called_once()
