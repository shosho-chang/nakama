"""IG 限時動態的對話框：從節目裡挑來賓的原話，配他正在講那句話的畫面。

修修 2026-12-29 選的版型（A2）：YouTube 和 Apple Podcasts 那兩張，來賓旁邊有一個漫畫對話框，
YouTube 和 Spotify 的標題上再圈一個詞。

模型只回**第幾句到第幾句**，框裡的字由程式照字幕原文抄，所以框裡不會有節目裡沒講過的話。
畫面從 Editorial Master 抓（沒有燒字幕），只留鏡頭上只有來賓的：跟做封面時從來賓機位挑的
那幾格比背景，像來賓機位、不像主持人機位才算。
"""

from __future__ import annotations

import json
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

from agents.brook.podcast_carousel_agent import HOST, guest_name
from agents.brook.podcast_carousel_copy import _parse_srt, build_transcript_index
from shared.episode_transcript import EpisodeTranscriptError, resolve_transcript_srt
from shared.ig_stories import NotReady

MODEL = "claude-opus-5-6"
ASK_TIMEOUT = 300.0
WANTED = 12  # 請模型給幾句；畫面不能用的會剔掉
KEEP = 6  # 留幾句給他換
MAX_CUES, MAX_CHARS, MAX_LINE = 3, 27, 14
SAME_CAMERA = 0.75  # 同一個機位實測 0.80–0.98，不同機位 0.13–0.47
FACE_MODEL = Path(os.environ.get("FACE_LANDMARKER_MODEL", r"E:\data\models\face_landmarker.task"))


@dataclass(frozen=True)
class Cue:
    n: int  # 1 起算，字幕檔裡的第幾句
    t0: float
    t1: float
    text: str


def guest_cues(episode_dir: Path) -> list[Cue]:
    """整句都是來賓講的字幕。跟主持人的話疊在同一句裡的不算。"""
    episode_dir = Path(episode_dir)
    try:
        srt = resolve_transcript_srt(episode_dir).srt_path
        index = build_transcript_index(episode_dir / "transcript_prose.md", srt)
    except (OSError, ValueError, EpisodeTranscriptError) as error:
        raise NotReady("逐字稿和字幕對不起來，挑不了台詞") from error
    speakers = {b.speaker for b in index.blocks}
    guest = guest_name(episode_dir)
    if guest not in speakers:
        others = speakers - {HOST}
        if len(others) != 1:
            raise NotReady(f"逐字稿裡找不到來賓「{guest}」")
        guest = others.pop()
    out = []
    for n, (t0, t1, text) in enumerate(_parse_srt(Path(srt).read_text(encoding="utf-8-sig")), 1):
        owners = {b.speaker for b in index.blocks if b.t0 < t1 - 0.01 and b.t1 > t0 + 0.01}
        if owners == {guest}:
            out.append(Cue(n, t0, t1, " ".join(text.split())))
    if not out:
        raise NotReady("逐字稿裡沒有來賓講的話")
    return out


# ── 挑哪幾句 ─────────────────────────────────────────────────────────────────

SYSTEM = """你在幫一個華語訪談 podcast 挑 IG 限時動態上的對話框台詞。
讀者滑過去只看兩秒：看到來賓的臉、旁邊一句他說的話，想知道後面發生什麼事，才會點連結。

挑台詞：
- 來賓自己的話，單獨看就懂，不需要前後文；有轉折、有情緒、有畫面，或講出一般人不敢講的話。
- 跟這集標題問的事有關的優先，其他有意思的也可以，彼此不要重複同一件事。
- 從一句話的開頭開始，在講完的地方結束。不要半句話，不要以「然後」「就是」「對」「所以」開頭。
- 單獨看會讓人誤會來賓意思的、講別人壞話的、講到家人難堪或隱私的，不要挑。
- 一段是連續的 1 到 3 句字幕，合起來 6 到 26 個字；每一句字幕最多 14 個字。

再從標題裡挑一個最抓人的詞圈起來：2 到 6 個字，要跟標題原文一字不差。"""

SCHEMA = {
    "type": "object",
    "properties": {
        "quotes": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"first": {"type": "integer"}, "last": {"type": "integer"}},
                "required": ["first", "last"],
                "additionalProperties": False,
            },
        },
        "ring": {"type": "string"},
    },
    "required": ["quotes", "ring"],
    "additionalProperties": False,
}


def _ask(prompt: str) -> dict[str, Any]:
    from shared.agent_sdk import run_text

    return run_text(
        prompt,
        system=SYSTEM,
        model=MODEL,
        output_schema=SCHEMA,
        timeout_s=ASK_TIMEOUT,
        call_class="batch",
    )


def prompt_for(title: str, guest: str, cues: list[Cue]) -> str:
    lines, previous = [], 0
    for cue in cues:
        if cue.n != previous + 1:
            lines.append("")  # 中間是主持人在講
        lines.append(f"{cue.n} {cue.text}")
        previous = cue.n
    return (
        f"標題：{title}\n來賓：{guest}\n\n"
        f"以下是來賓講的每一句字幕，前面是編號，空行代表中間換主持人講話。\n"
        + "\n".join(lines)
        + f"\n\n照吸引人的程度由高到低給 {WANTED} 段。"
    )


def checked(answer: object, cues: list[Cue], title: str) -> tuple[list[list[Cue]], str]:
    """模型給的編號逐一核對：真的是來賓連續的幾句、沒有太長、互相不重疊。"""
    answer = answer if isinstance(answer, dict) else {}
    by_n, used, out = {c.n: c for c in cues}, set(), []
    for row in answer.get("quotes") or []:
        try:
            first, last = int(row["first"]), int(row["last"])
        except (KeyError, TypeError, ValueError):
            continue
        numbers = range(first, last + 1)
        if not 1 <= len(numbers) <= MAX_CUES or any(n not in by_n or n in used for n in numbers):
            continue
        picked = [by_n[n] for n in numbers]
        lengths = [len(c.text.replace(" ", "")) for c in picked]
        if max(lengths) > MAX_LINE or sum(lengths) > MAX_CHARS:
            continue
        used.update(numbers)
        out.append(picked)
    ring = str(answer.get("ring") or "").strip()
    return out, ring if 2 <= len(ring) <= 8 and ring in title else ""


# ── 配畫面 ───────────────────────────────────────────────────────────────────


def _look(image) -> Any:
    """縮到很小、去掉整體亮度的樣子：比的是背景和構圖，也就是哪一台機器。"""
    import numpy as np

    small = np.asarray(image.convert("RGB").resize((48, 27)), dtype=float).reshape(-1)
    small = small - small.mean()
    return small / (float(np.linalg.norm(small)) or 1.0)


def camera_references(episode_dir: Path) -> dict[str, list]:
    """做封面時從兩台機器挑過的原始畫面。"""
    from PIL import Image

    root = Path(episode_dir)
    try:
        rows = json.loads(
            (root / "packaging" / "cutouts" / "cutouts_manifest.json").read_text(encoding="utf-8")
        ).get("records")
    except (OSError, ValueError, AttributeError):
        rows = None
    out: dict[str, list] = {"guest": [], "host": []}
    for row in rows or []:
        if not isinstance(row, dict) or row.get("role") not in out:
            continue
        name = str(row.get("source_frame") or "")
        for base in (root, root / "packaging" / "_work" / "frames", root / "packaging" / "_work"):
            if name and (base / name).is_file():
                with Image.open(base / name) as image:
                    out[row["role"]].append(_look(image))
                break
    return out


def only_guest(image, references: dict[str, list]) -> bool:
    look = _look(image)
    score = {k: max((float(look @ r) for r in v), default=0.0) for k, v in references.items()}
    return score["guest"] >= SAME_CAMERA and score["guest"] > score["host"]


def _landmarker():
    if not FACE_MODEL.is_file():
        raise NotReady(f"找不到臉部模型 {FACE_MODEL}")
    import mediapipe as mp
    from mediapipe.tasks import python as mp_python
    from mediapipe.tasks.python import vision

    options = vision.FaceLandmarkerOptions(
        base_options=mp_python.BaseOptions(model_asset_path=str(FACE_MODEL)),
        num_faces=2,
        min_face_detection_confidence=0.4,
        output_face_blendshapes=True,
    )
    return mp, vision.FaceLandmarker.create_from_options(options)


def read_face(image, tools) -> Optional[dict[str, Any]]:
    """臉在畫面的哪裡（比例）與這一格好不好看；沒有臉就 None。"""
    import numpy as np

    mp, landmarker = tools
    rgb = np.ascontiguousarray(np.asarray(image.convert("RGB")))
    found = landmarker.detect(mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb))
    if not found.face_landmarks:
        return None
    sizes = [max(p.y for p in f) - min(p.y for p in f) for f in found.face_landmarks]
    at = sizes.index(max(sizes))
    face = found.face_landmarks[at]
    shape = {c.category_name: c.score for c in found.face_blendshapes[at]}
    blink = max(shape.get("eyeBlinkLeft", 0), shape.get("eyeBlinkRight", 0))
    jaw = shape.get("jawOpen", 0)
    return {
        "box": [
            round(min(p.x for p in face), 4),
            round(min(p.y for p in face), 4),
            round(max(p.x for p in face), 4),
            round(max(p.y for p in face), 4),
        ],
        "mouth": [
            round((face[13].x + face[14].x) / 2, 4),
            round((face[13].y + face[14].y) / 2, 4),
        ],
        # 眼睛睜著最重要；嘴巴微張（正在講話）比閉著或張很大好
        "score": round(1 - blink - abs(jaw - 0.18), 3),
    }


def _grab(video: Path, second: float, out: Path) -> bool:
    done = subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-ss", f"{second:.2f}", "-i", str(video)]
        + ["-frames:v", "1", "-q:v", "2", str(out)],
        capture_output=True,
        timeout=120,
    )
    return done.returncode == 0 and out.is_file()


def moments(cues: list[Cue]) -> list[float]:
    """一段台詞裡抓幾格：每 0.4 秒一格，頭尾各留一點。"""
    start, end = cues[0].t0 + 0.15, cues[-1].t1 - 0.1
    steps = max(1, min(10, int((end - start) / 0.4) + 1))
    return [round(start + (end - start) * i / max(1, steps - 1), 2) for i in range(steps)]


def best_frame(
    video: Path, cues: list[Cue], references, tools, tmp: Path, *, grab=_grab
) -> Optional[tuple[Path, float, dict[str, Any]]]:
    from PIL import Image

    times = moments(cues)
    paths = [tmp / f"{cues[0].n}-{i}.jpg" for i in range(len(times))]
    with ThreadPoolExecutor(4) as pool:
        ok = list(pool.map(lambda pair: grab(video, *pair), zip(times, paths)))
    best = None
    for path, second, good in zip(paths, times, ok):
        if not good:
            continue
        with Image.open(path) as image:
            image.load()
            if not only_guest(image, references):
                continue
            face = read_face(image, tools)
        if face and (best is None or face["score"] > best[2]["score"]):
            best = (path, second, face)
    return best


def pick(
    episode_dir: Path,
    title: str,
    frames_dir: Path,
    tmp: Path,
    *,
    ask: Callable[[str], object] = _ask,
    on_step: Callable[[str], None] = lambda _step: None,
) -> dict[str, Any]:
    """挑好的台詞與畫面。``lines`` 照吸引人的程度排，圖存在 ``frames_dir``。"""
    episode_dir = Path(episode_dir)
    video = episode_dir / "editorial-master" / "v1" / "master.mp4"
    if not video.is_file():
        raise NotReady("等完整節目剪好")
    references = camera_references(episode_dir)
    if not references["guest"]:
        raise NotReady("找不到做封面時的來賓畫面，認不出哪個鏡頭是來賓")
    cues = guest_cues(episode_dir)
    on_step("挑台詞")
    quotes, ring = checked(ask(prompt_for(title, guest_name(episode_dir), cues)), cues, title)
    on_step("配畫面")
    tools = _landmarker()
    lines = []
    for quote in quotes:
        found = best_frame(video, quote, references, tools, tmp)
        if found is None:
            continue
        path, second, face = found
        key = f"q{quote[0].n}"
        frames_dir.mkdir(parents=True, exist_ok=True)
        os.replace(path, frames_dir / f"{key}.jpg")
        lines.append(
            {
                "id": key,
                "text": [c.text for c in quote],
                "at": second,
                "face": face["box"],
                "mouth": face["mouth"],
            }
        )
        if len(lines) == KEEP:
            break
    if len(lines) < 2:
        raise NotReady("挑到的台詞都沒有來賓單獨入鏡的畫面")
    return {"ring": ring, "lines": lines}
