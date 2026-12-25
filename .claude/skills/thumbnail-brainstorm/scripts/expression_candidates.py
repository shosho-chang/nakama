"""Per-emotion expression candidates for one podcast role (host or guest).

修修 2026-12-18（20261218 傑克飛）：「serious 跟 thoughtful 看起來很像，surprised 也一點都不像
surprise，反而比較像 explaining。」舊做法用該角色自己的麥克風音量找段落，再用一個共用分數排
表情，所以：

1. **驚訝挑到的是講話中的臉**——強調語氣時眉毛也會揚，數字分不出來。真正的驚訝多半是在
   **聽對方講**的時候。
2. **嚴肅與思考沒有各自的判準**——兩張都是表情分數接近零的平常臉，只是貼了不同標籤。
3. **每秒 1 格**會漏掉不到半秒的表情峰值。

這支腳本的做法：

1. 整集（或只在 Editorial Master 保留段內）每秒 1 格抽 960px 縮圖，mediapipe 量完整的
   blendshape，並用 Memo 詞時間＋分軌麥克風判斷這一秒是誰在講話。
   `--measure-only` 只做這一步的量表情、快取到 `measured.json`（S0.1 開工時說話者時間還沒有）。
2. 每種表情各自的條件（見 `score()`），排出前 N 個彼此相隔 ≥8 秒的時段。
3. 每個時段前後 1.2 秒改用每秒 5 格、原解析度重抽，重新量，挑該時段最好的一格。
4. 輸出 `candidates.json`＋每種表情一張候選板 `sheet_<emotion>.jpg`。

**誰來挑**：agent 看候選板直接挑定（修修 2026-12-18：「我不想再自己挑了，你可以自己判斷」），
每種表情兩張，不再出候選板給修修。挑完照 SKILL.md Step 3 `finalize`。

側拍機位（約 30°）下 `eyeWide` 幾乎量不到（20261218 主持人整集最高 0.05），所以驚訝改看
揚眉＋張嘴，不看睜眼。

usage:
  python expression_candidates.py --episode-dir "<ep>" --role host \
      --cam-video "<ep>/Video/1_CAMERA 1.mp4" --out-dir "<ep>/packaging/_work/expr_host" \
      [--kept-ranges <json>] [--per-emotion 10]
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
import subprocess
import sys
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")
    except Exception:
        pass

sys.path.insert(0, str(Path(__file__).resolve().parents[4]))

EMOTIONS = ("surprised", "serious", "thoughtful", "laughing", "excited", "explaining")
SPEAKER_INDEX = {"host": 0, "guest": 1}  # COMBO-1 = 主持人、COMBO-2 = 來賓（podcast-pipeline 固定）
REJECT = -9.0
MIN_GAP_SEC = 8.0
REFINE_HALF_SEC = 1.2
REFINE_FPS = 5
# 嘴張多大因人而異：20261218 主持人 jawOpen 第 97 百分位 0.25、來賓只有 0.023（同一集、同一套燈）。
# 門檻是照主持人調的，所以先把每個人自己的 p97 縮放到 0.25 再判斷。
JAW_REF_P97 = 0.25


def features(bs: dict[str, float]) -> dict[str, float]:
    """mediapipe blendshapes → 判表情用的幾個量（左右取平均）。

    `h` 是水平視線，正值＝往受訪者自己的左邊看；單看絕對值沒有意義，要跟同一人聽對方講話時的
    中位數比（機位角度不同，「看著對方」的 h 也不同）。
    """

    def pair(k: str) -> float:
        return (bs[k + "Left"] + bs[k + "Right"]) / 2

    return {
        "smile": pair("mouthSmile"),
        "jaw": bs["jawOpen"],
        "browDown": pair("browDown"),
        "browUp": bs["browInnerUp"] + pair("browOuterUp"),
        "blink": pair("eyeBlink"),
        "press": pair("mouthPress"),
        "lookUp": pair("eyeLookUp"),
        "lookDown": pair("eyeLookDown"),
        "h": (
            (bs["eyeLookOutLeft"] + bs["eyeLookInRight"])
            - (bs["eyeLookInLeft"] + bs["eyeLookOutRight"])
        )
        / 2,
    }


def gaze_off(f: dict[str, float], baseline: dict[str, float]) -> float:
    """視線離開「聽對方講話時的平常視線」多遠（水平偏移＋往上飄）。"""
    return abs(f["h"] - baseline["h"]) + max(0.0, f["lookUp"] - baseline["lookUp"])


def score(
    emotion: str,
    f: dict[str, float],
    *,
    self_talk: bool,
    other_talk: bool,
    baseline: dict[str, float],
) -> float:
    """每種表情各自的條件；不符合回 REJECT。分數只在同一種表情內比大小。"""
    if f["blink"] > 0.45:
        return REJECT
    off = gaze_off(f, baseline)
    if emotion == "surprised":
        # 聽對方講話時的反應：自己沒在講、對方在講；揚眉＋嘴張開但不是笑。
        if self_talk or not other_talk or f["smile"] > 0.2 or not (0.04 <= f["jaw"] <= 0.55):
            return REJECT
        return f["browUp"] + 0.6 * f["jaw"]
    if emotion == "serious":
        # 專心聽：眉頭下壓、嘴閉、看著對方。
        if self_talk or f["smile"] > 0.05 or f["jaw"] > 0.05 or off > 0.25:
            return REJECT
        return f["browDown"] + 0.5 * f["press"] - 0.5 * off
    if emotion == "thoughtful":
        # 在想：視線離開對方（往旁邊或往上），嘴閉或抿；往下看多半是眨眼，排除。
        if self_talk or f["smile"] > 0.08 or f["jaw"] > 0.06 or f["lookDown"] > 0.45:
            return REJECT
        return off + 0.5 * f["press"]
    if emotion == "laughing":
        return f["smile"] + f["jaw"] if f["smile"] > 0.55 and f["jaw"] > 0.15 else REJECT
    if emotion == "excited":
        if f["smile"] < 0.45 or not (0.03 <= f["jaw"] <= 0.35):
            return REJECT
        return f["smile"] + 0.8 * f["browUp"] + 0.5 * f["jaw"]
    if emotion == "explaining":
        if not self_talk or f["smile"] > 0.25 or not (0.08 <= f["jaw"] <= 0.4):
            return REJECT
        return f["jaw"] + 0.8 * f["browUp"] - 0.3 * off
    raise ValueError(f"unknown emotion {emotion!r}")


def jaw_scale(measured: list[dict]) -> float:
    """把這個人的 jawOpen 第 97 百分位縮放到 JAW_REF_P97 的倍率（只放大不縮小上限 20 倍）。"""
    v = sorted(r["f"]["jaw"] for r in measured)
    p97 = v[min(len(v) - 1, int(len(v) * 0.97))] if v else JAW_REF_P97
    return min(20.0, JAW_REF_P97 / max(p97, 0.005))


def scaled(f: dict[str, float], k: float) -> dict[str, float]:
    return {**f, "jaw": f["jaw"] * k}


def listening_baseline(rows: list[dict]) -> dict[str, float]:
    """自己沒講、對方在講的秒數裡，視線的中位數＝「看著對方」的樣子。"""
    listen = [r for r in rows if not r["self_talk"] and r["other_talk"]] or rows
    return {
        "h": statistics.median(r["f"]["h"] for r in listen),
        "lookUp": statistics.median(r["f"]["lookUp"] for r in listen),
    }


def top_windows(rows: list[dict], emotion: str, baseline: dict[str, float], n: int) -> list[float]:
    """該表情分數最高、彼此相隔 ≥ MIN_GAP_SEC 的前 n 個時間點。"""
    scored = [
        (
            score(
                emotion,
                r["f"],
                self_talk=r["self_talk"],
                other_talk=r["other_talk"],
                baseline=baseline,
            ),
            r["t"],
        )
        for r in rows
    ]
    out: list[float] = []
    for s, t in sorted(scored, key=lambda x: -x[0]):
        if s <= REJECT:
            break
        if any(abs(t - x) < MIN_GAP_SEC for x in out):
            continue
        out.append(t)
        if len(out) == n:
            break
    return out


def talking(spans: list[tuple[float, float, int]], t0: float, t1: float, who: int) -> bool:
    return any(s == who and b > t0 and a < t1 for a, b, s in spans)


def in_kept(t: float, kept: list[tuple[float, float]] | None) -> bool:
    return kept is None or any(a + 2 <= t <= b - 2 for a, b in kept)


# ---------------------------------------------------------------- measuring (needs mediapipe)


class _Landmarker:
    def __init__(self) -> None:
        from importlib.util import module_from_spec, spec_from_file_location

        import mediapipe as mp
        from mediapipe.tasks import python as mp_python
        from mediapipe.tasks.python import vision

        spec = spec_from_file_location("face_measure", Path(__file__).with_name("face_measure.py"))
        fm = module_from_spec(spec)
        spec.loader.exec_module(fm)
        self._mp = mp
        self._lmk = vision.FaceLandmarker.create_from_options(
            vision.FaceLandmarkerOptions(
                base_options=mp_python.BaseOptions(model_asset_path=str(fm.MODEL_PATH)),
                num_faces=2,
                min_face_detection_confidence=0.4,
                output_face_blendshapes=True,
            )
        )

    def measure(self, path: Path) -> tuple[dict[str, float], tuple[int, int, int, int]] | None:
        import numpy as np
        from PIL import Image

        arr = np.array(Image.open(path).convert("RGB"))
        res = self._lmk.detect(
            self._mp.Image(image_format=self._mp.ImageFormat.SRGB, data=np.ascontiguousarray(arr))
        )
        if not res.face_landmarks:
            return None
        h, w = arr.shape[:2]
        boxes = [
            (
                min(p.x for p in f) * w,
                min(p.y for p in f) * h,
                max(p.x for p in f) * w,
                max(p.y for p in f) * h,
            )
            for f in res.face_landmarks
        ]
        i = max(
            range(len(boxes)),
            key=lambda k: (boxes[k][2] - boxes[k][0]) * (boxes[k][3] - boxes[k][1]),
        )
        bs = {c.category_name: c.score for c in res.face_blendshapes[i]}
        return bs, tuple(int(v) for v in boxes[i])


def _sharpness(path: Path, box: tuple[int, int, int, int]) -> float:
    import numpy as np
    from PIL import Image, ImageFilter

    face = Image.open(path).convert("L").crop(box)
    return float(np.var(np.asarray(face.filter(ImageFilter.FIND_EDGES), dtype=np.float32)))


def _speech_spans(episode_dir: Path) -> list[tuple[float, float, int]]:
    from importlib.util import module_from_spec, spec_from_file_location

    spec = spec_from_file_location("guest_cutout", Path(__file__).with_name("guest_cutout.py"))
    gc = module_from_spec(spec)
    spec.loader.exec_module(gc)
    words, spk = gc.load_word_speakers(episode_dir)
    return [
        (float(w["start"]), float(w["end"]), s)
        for w, s in zip(words, spk)
        if s is not None and w.get("start") is not None
    ]


def _scan(cam: Path, out: Path) -> list[Path]:
    out.mkdir(parents=True, exist_ok=True)
    frames = sorted(out.glob("*.jpg"))
    if not frames:
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-y",
                "-i",
                str(cam),
                "-vf",
                "fps=1,scale=960:-2",
                "-q:v",
                "3",
                str(out / "%05d.jpg"),
            ],
            check=True,
        )
        frames = sorted(out.glob("*.jpg"))
    return frames


def _contact_sheet(cands: list[dict], emotion: str, out: Path) -> None:
    from PIL import Image, ImageDraw, ImageFont

    try:
        font = ImageFont.truetype(r"C:\Windows\Fonts\msjh.ttc", 22)
    except OSError:
        font = ImageFont.load_default()
    tiles = []
    for n, c in enumerate(cands, 1):
        im = Image.open(c["frame_path"]).convert("RGB")
        x0, y0, x1, y1 = c["face_box"]
        cx, cy, half = (x0 + x1) / 2, (y0 + y1) / 2, max(x1 - x0, y1 - y0) * 1.6
        im = im.crop(
            (int(cx - half), int(cy - half * 0.9), int(cx + half), int(cy + half * 1.1))
        ).resize((480, 480))
        d = ImageDraw.Draw(im)
        d.rectangle((0, 0, 480, 30), fill=(0, 0, 0))
        d.text((6, 3), f"#{n} t={c['t']}s {emotion} {c['score']}", fill=(255, 210, 80), font=font)
        tiles.append(im)
    cols = 4
    sheet = Image.new("RGB", (cols * 480, max(1, math.ceil(len(tiles) / cols)) * 480), (20, 20, 20))
    for n, im in enumerate(tiles):
        sheet.paste(im, ((n % cols) * 480, (n // cols) * 480))
    sheet.save(out / f"sheet_{emotion}.jpg", quality=88)


def run(
    episode_dir: Path,
    role: str,
    cam: Path,
    out_dir: Path,
    *,
    kept: list[tuple[float, float]] | None,
    per_emotion: int,
    measure_only: bool = False,
) -> dict:
    """measure_only：只抽格＋量表情並快取到 `measured.json`，不需要說話者時間。

    podcast-pipeline S0.1 開工時 release ledger 還不存在（說話者時間要等 S6），所以分兩段：
    開工先 `--measure-only` 把最花時間的掃描做掉；S6 之後再跑一次（讀快取）判誰在講話、排表情。
    """
    lmk = _Landmarker()
    cache = out_dir / "measured.json"
    measured = json.loads(cache.read_text(encoding="utf-8")) if cache.is_file() else []
    if not measured:
        for p in _scan(cam, out_dir / "scan"):
            t = float(int(p.stem) - 1)  # ffmpeg fps=1 第 n 張 ≈ 第 n-1 秒
            m = lmk.measure(p)
            if m is not None:
                measured.append({"t": t, "f": features(m[0])})
        if not measured:
            raise SystemExit("掃描不到任何臉：確認 --cam-video 是這個角色的機位")
        cache.write_text(json.dumps(measured), encoding="utf-8")
    print(f"[{role}] {len(measured)} 秒有臉（{cache}）", file=sys.stderr)
    if measure_only:
        return {"role": role, "measured": len(measured)}

    k = jaw_scale(measured)
    print(f"[{role}] jawOpen 縮放 ×{k:.2f}（本人 p97 → {JAW_REF_P97}）", file=sys.stderr)
    me, other = SPEAKER_INDEX[role], 1 - SPEAKER_INDEX[role]
    spans = _speech_spans(episode_dir)
    rows = [
        {
            **r,
            "f": scaled(r["f"], k),
            "self_talk": talking(spans, r["t"] - 1.0, r["t"] + 0.6, me),
            "other_talk": talking(spans, r["t"] - 2.0, r["t"] + 0.5, other),
        }
        for r in measured
        if in_kept(r["t"], kept)
    ]
    if not rows:
        raise SystemExit("保留段內沒有任何有臉的秒數：確認 --kept-ranges 是原始錄音秒數")
    base = listening_baseline(rows)
    print(
        f"[{role}] {len(rows)} 秒有臉；聽對方講話時的視線基準 "
        f"h={base['h']:.3f} lookUp={base['lookUp']:.3f}",
        file=sys.stderr,
    )

    result: dict[str, list[dict]] = {}
    for emo in EMOTIONS:
        result[emo] = []
        for t in top_windows(rows, emo, base, per_emotion):
            d = out_dir / "refine" / f"t{int(t):05d}"
            d.mkdir(parents=True, exist_ok=True)
            t0 = max(0.0, t - REFINE_HALF_SEC)
            if not list(d.glob("f_*.png")):
                subprocess.run(
                    [
                        "ffmpeg",
                        "-v",
                        "error",
                        "-y",
                        "-ss",
                        f"{t0:.2f}",
                        "-t",
                        f"{2 * REFINE_HALF_SEC:.2f}",
                        "-i",
                        str(cam),
                        "-vf",
                        f"fps={REFINE_FPS}",
                        str(d / "f_%02d.png"),
                    ],
                    check=True,
                )
            best = None
            for p in sorted(d.glob("f_*.png")):
                tt = round(t0 + (int(p.stem.split("_")[1]) - 1) / REFINE_FPS, 2)
                m = lmk.measure(p)
                if m is None:
                    continue
                f = scaled(features(m[0]), k)
                s = score(
                    emo,
                    f,
                    self_talk=talking(spans, tt - 1.0, tt + 0.6, me),
                    other_talk=talking(spans, tt - 2.0, tt + 0.5, other),
                    baseline=base,
                )
                if s <= REJECT:
                    continue
                sh = _sharpness(p, m[1])
                rank = s + 0.0005 * min(sh, 400.0)  # 分數相近時偏好清楚的格
                if best is None or rank > best["_rank"]:
                    best = {
                        "t": tt,
                        "frame_path": str(p),
                        "face_box": list(m[1]),
                        "score": round(s, 3),
                        "sharpness": round(sh, 1),
                        "features": {k: round(v, 3) for k, v in f.items()},
                        "_rank": rank,
                    }
            if best:
                best.pop("_rank")
                result[emo].append(best)
        result[emo].sort(key=lambda c: -c["score"])
        _contact_sheet(result[emo], emo, out_dir)
        print(f"[{role}] {emo}: {[(c['t'], c['score']) for c in result[emo]]}", file=sys.stderr)
    payload = {
        "role": role,
        "cam_video": str(cam),
        "baseline": base,
        "jaw_scale": k,
        "candidates": result,
    }
    (out_dir / "candidates.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    return payload


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--episode-dir", type=Path, required=True)
    ap.add_argument("--role", choices=tuple(SPEAKER_INDEX), required=True)
    ap.add_argument("--cam-video", type=Path, required=True)
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument(
        "--kept-ranges",
        type=Path,
        help="JSON list of {start_sec, end_sec}（原始錄音秒數）；只在保留段內找",
    )
    ap.add_argument("--per-emotion", type=int, default=10)
    ap.add_argument(
        "--measure-only",
        action="store_true",
        help="只抽格＋量表情（S0.1 開工時用；說話者時間要等 S6 release）",
    )
    a = ap.parse_args()
    kept = None
    if a.kept_ranges:
        kept = [
            (float(r["start_sec"]), float(r["end_sec"]))
            for r in json.loads(a.kept_ranges.read_text(encoding="utf-8"))
        ]
    run(
        a.episode_dir,
        a.role,
        a.cam_video,
        a.out_dir,
        kept=kept,
        per_emotion=a.per_emotion,
        measure_only=a.measure_only,
    )
    print(a.out_dir / "candidates.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
