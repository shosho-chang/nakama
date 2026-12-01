"""跑 Memo（本機 whisper large-v2，修修：「就直接用 Memo.ai 了」）。

兩種模式：
- 逐字（`-ml 1`，規格 §2.3 第 3 步）：每個 token 一筆時間，用來找剪點。
- 整句（`-ml 0`，第 7 步）：從補剪好的時間軸輸出的聲音辨識，出字幕。

`-ml 1` 的 SRT 會把一個中文字切成兩三個 token（UTF-8 位元組被拆開），單筆解不出來；
這裡把相鄰幾筆的位元組接起來，直到解得出字為止，時間取第一筆的開始到最後一筆的結束。
"""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

RUNNER = Path(
    os.environ.get(
        "MEMO_RUNNER",
        r"C:\Users\Shosho\AppData\Local\Programs\Memo\resources\addon\whisper\bin\gpu\main.exe",
    )
)
MODEL = Path(
    os.environ.get("MEMO_MODEL", r"C:\Users\Shosho\AppData\Roaming\Memo\models\ggml-large-v2.bin")
)

_STAMP = re.compile(rb"(\d+):(\d+):(\d+)[,.](\d+)\s*-->\s*(\d+):(\d+):(\d+)[,.](\d+)")


class MemoError(RuntimeError):
    """Memo 跑不起來或結果讀不懂；訊息直接給修修看。"""


@dataclass(frozen=True)
class Token:
    text: str
    start: float
    end: float


def _sec(h: bytes, m: bytes, s: bytes, ms: bytes) -> float:
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms) / 10 ** len(ms)


def _entries(raw: bytes) -> list[tuple[float, float, bytes]]:
    """SRT 的每一筆（開始、結束、文字位元組）；文字位元組不解碼。"""
    out = []
    for block in re.split(rb"\r?\n\r?\n", raw):
        lines = block.strip(b"\r\n").splitlines()
        for i, line in enumerate(lines):
            m = _STAMP.search(line)
            if m:
                g = m.groups()
                text = b"\n".join(lines[i + 1 :])
                out.append((_sec(*g[:4]), _sec(*g[4:]), text))
                break
    return out


def parse_tokens(raw: bytes) -> list[Token]:
    tokens: list[Token] = []
    pending: bytes = b""
    start = 0.0
    for a, b, text in _entries(raw):
        if not pending:
            start = a
        pending += text
        try:
            decoded = pending.decode("utf-8")
        except UnicodeDecodeError:
            if len(pending) > 16:  # 接了很多筆還是解不出來：丟掉，不要卡住後面
                pending = b""
            continue
        pending = b""
        if decoded.strip():
            tokens.append(Token(decoded.strip(), round(start, 3), round(b, 3)))
    return tokens


def run(wav: Path, out_srt: Path, *, word_level: bool, prompt: str = "") -> Path:
    """跑一次 Memo；`out_srt` 已經存在就直接沿用（Memo 跑一次要好幾分鐘）。

    Memo 的輸出檔名固定是「輸入檔名去掉 .wav、加 .srt」（2026-12-01 實測），跑完再搬到 `out_srt`。
    """
    wav, out_srt = Path(wav), Path(out_srt)
    if out_srt.is_file():
        return out_srt
    for path, what in ((RUNNER, "Memo 程式"), (MODEL, "Memo 模型"), (wav, "要辨識的聲音")):
        if not path.is_file():
            raise MemoError(f"找不到{what} {path}")
    argv = [
        str(RUNNER),
        "-m",
        str(MODEL),
        "-l",
        "zh",
        "--no-colors",
        "--use-gpu",
        "0",
        "-osrt",
        "-mc",
        "0",
        "-ml",
        "1" if word_level else "0",
        "-f",
        str(wav),
    ]
    if prompt:
        argv[1:1] = ["--prompt", prompt]
    result = subprocess.run(argv, capture_output=True)
    produced = wav.with_suffix(".srt")
    if result.returncode != 0 or not produced.is_file():
        tail = result.stderr.decode("utf-8", "replace")[-500:]
        raise MemoError(f"Memo 辨識失敗（exit {result.returncode}）：{tail}")
    out_srt.parent.mkdir(parents=True, exist_ok=True)
    produced.replace(out_srt)
    return out_srt


def run_batch(wavs: list[Path], *, word_level: bool, prompt: str = "") -> list[Path]:
    """一次跑很多個小檔（模型只載一次）；每個檔旁邊出一個同名 .srt。已經有 .srt 的跳過。"""
    todo = [Path(w) for w in wavs if not Path(w).with_suffix(".srt").is_file()]
    for path, what in ((RUNNER, "Memo 程式"), (MODEL, "Memo 模型")):
        if not path.is_file():
            raise MemoError(f"找不到{what} {path}")
    batch = 40  # 命令列長度有上限
    for k in range(0, len(todo), batch):
        part = todo[k : k + batch]
        argv = [
            str(RUNNER),
            "-m",
            str(MODEL),
            "-l",
            "zh",
            "--no-colors",
            "--use-gpu",
            "0",
            "-osrt",
            "-mc",
            "0",
            "-ml",
            "1" if word_level else "0",
        ]
        if prompt:
            argv += ["--prompt", prompt]
        result = subprocess.run(argv + [str(w) for w in part], capture_output=True)
        missing = [w for w in part if not w.with_suffix(".srt").is_file()]
        if result.returncode != 0 or missing:
            tail = result.stderr.decode("utf-8", "replace")[-500:]
            raise MemoError(
                f"Memo 辨識失敗（exit {result.returncode}，{len(missing)} 個檔沒結果）：{tail}"
            )
    return [Path(w).with_suffix(".srt") for w in wavs]


def strip_hallucinations(tokens: list[Token]) -> list[Token]:
    """拿掉括號裡的東西：Memo 在靜音處會自己編「(CC字幕製作:貝爾)」，也會標「(嘆氣)」「(啪)」。"""
    out, depth = [], 0
    for t in tokens:
        opens = t.text.count("(") + t.text.count("（")
        closes = t.text.count(")") + t.text.count("）")
        if depth == 0 and not opens:
            out.append(t)
        depth = max(0, depth + opens - closes)
    return out


def load_tokens(srt: Path) -> list[Token]:
    tokens = parse_tokens(Path(srt).read_bytes())
    if not tokens:
        raise MemoError(f"{srt} 讀不到任何字")
    return tokens
