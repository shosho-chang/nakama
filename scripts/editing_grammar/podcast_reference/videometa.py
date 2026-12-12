# -*- coding: utf-8 -*-
"""Frame rate and frame size read from the video itself; shared by the podcast_reference scripts.

The pipeline was written for DOAC (24 fps, 1920x1080). Everything that depends on the frame rate
or the aspect ratio goes through this module, so a 23.976 fps explainer (24000/1001) or a
1080x1920 30 fps short gets correct times and undistorted thumbnails, while 24 fps 16:9 input
gives exactly the numbers it always did.

Not a CLI. The scripts run as `python -I <script>`; isolated mode leaves the script's own directory
out of sys.path, so every script that imports this module starts with

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import videometa  # noqa: E402

Pure helpers (no ffprobe; covered by tests/scripts/test_editing_grammar_videometa.py):
  parse_rate, rate_is_vfr, display_size, orientation, fit_long_side, sec_to_frames,
  shot_keyframes, sample_frames, build_meta, Rate
I/O:
  probe(video) -> meta dict (ffprobe, CPU)
  write_meta / read_meta: <analysis_dir>/video_meta.json
  load_meta(video, analysis_dir) -> (meta, source); resolve_rate(...) -> Rate: which fps a
  script should use and where it came from; size_of(meta) -> (width, height)

video_meta.json keys: schema, video, fps_num, fps_den, fps, r_frame_rate, avg_frame_rate, vfr,
  width, height (as decoded: a 90/270 rotation tag is applied), coded_width, coded_height,
  rotation, sample_aspect_ratio, orientation (landscape|portrait|square), portrait, duration,
  nb_frames (null when the container does not store it), nb_frames_est;
  extract_features.py adds thumbs {file, width, height, n_frames} and fps1 {width, height}.
"""

import json
import subprocess
import sys
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

META_NAME = "video_meta.json"
SCHEMA = "editing_grammar.video_meta.v1"
DEFAULT_FPS = 24.0

# shot_frames.py / prep_review.py key frames, written in seconds so that 24 fps gives the
# frame counts the scripts always used (18 and 3)
KEY_MIN_SHOT_S = Fraction(3, 4)  # shots shorter than this get only the middle frame "b"
KEY_EDGE_S = Fraction(1, 8)  # "a" / "c" sit this far inside the shot, clear of the cut


def parse_rate(text):
    """ffprobe rate string -> (num, den) in lowest terms, or None when unknown.

    "24000/1001" -> (24000, 1001); "30/1" -> (30, 1); "25" -> (25, 1); "29.97" -> (2997, 100);
    "0/0", "N/A", "", None -> None.
    """
    if text is None:
        return None
    s = str(text).strip()
    if not s or s.upper() == "N/A":
        return None
    try:
        if "/" in s:
            a, b = s.split("/", 1)
            if Fraction(b) == 0:
                return None
            f = Fraction(a) / Fraction(b)
        else:
            f = Fraction(s)
    except (ValueError, ZeroDivisionError):
        return None
    if f <= 0:
        return None
    return f.numerator, f.denominator


def rate_is_vfr(r_frame_rate, avg_frame_rate):
    """True when r_frame_rate and avg_frame_rate are both known and are not the same number."""
    r, a = parse_rate(r_frame_rate), parse_rate(avg_frame_rate)
    if r is None or a is None:
        return False
    return Fraction(*r) != Fraction(*a)


def display_size(width, height, rotation=0):
    """Frame size as decoded: ffmpeg and OpenCV apply the rotation tag, so 90/270 swaps w and h."""
    if int(round(float(rotation or 0))) % 180 == 90:
        return int(height), int(width)
    return int(width), int(height)


def orientation(width, height):
    if height > width:
        return "portrait"
    return "landscape" if width > height else "square"


def fit_long_side(width, height, long_side, floor=False):
    """(w, h) with the longer side == long_side and the aspect ratio kept.

    16:9 -> 64x36, 384x216, 480x270, 240x135; 9:16 -> 36x64, 216x384, 270x480.
    The shorter side is rounded half up (floor=True: rounded down, what `tile * 9 // 16` did).
    """
    width, height, long_side = int(width), int(height), int(long_side)
    if width <= 0 or height <= 0 or long_side <= 0:
        raise ValueError(f"bad size {width}x{height} long_side={long_side}")
    big, small = max(width, height), min(width, height)
    if floor:
        short = long_side * small // big
    else:
        short = (2 * long_side * small + big) // (2 * big)
    short = max(1, short)
    return (long_side, short) if width >= height else (short, long_side)


def _fraction(fps):
    if hasattr(fps, "num") and hasattr(fps, "den"):  # a Rate
        return Fraction(fps.num, fps.den)
    if isinstance(fps, (tuple, list)):
        return Fraction(int(fps[0]), int(fps[1]))
    return Fraction(fps)


def sec_to_frames(seconds, fps, minimum=0):
    """Whole frames in `seconds` at `fps`, rounded half up, computed with rationals.

    The scripts' frame-count constants are written in seconds as n/24 (Fraction), so at 24 fps
    this returns exactly n; at 30 fps the same constant covers the same time.
    fps: Rate, (num, den), Fraction, int or float.
    """
    v = Fraction(seconds) * _fraction(fps)
    return max(int(minimum), int((v + Fraction(1, 2)) // 1))


@dataclass(frozen=True)
class Rate:
    """Frame rate as an exact fraction; source = where it came from (video, video_meta.json...)."""

    num: int
    den: int = 1
    source: str = ""

    @classmethod
    def from_float(cls, fps, source=""):
        f = Fraction(float(fps)).limit_denominator(1001)
        if f <= 0:
            raise ValueError(f"bad fps {fps!r}")
        return cls(f.numerator, f.denominator, source)

    @property
    def fps(self):
        return self.num / self.den

    def t(self, frame):
        """Seconds at the start of frame `frame` (may be fractional, e.g. base - 0.5)."""
        return frame * self.den / self.num

    def seek_s(self, frame):
        """The ffmpeg `-ss` value (before `-i`) that makes `frame` the first frame decoded: the
        middle of the frame before it. Seeking to the frame's own start time rounded to ms
        returns the next frame whenever the rounding goes up (a third of the positions at
        24 fps). Checked bit-exact against a sequential decode at 24, 23.976 and 30 fps.
        """
        return max(0.0, self.t(frame - 0.5))

    def frames(self, seconds, minimum=0):
        return sec_to_frames(seconds, self, minimum)

    def frame_at(self, seconds):
        """Index of the frame on screen at `seconds` (exact when seconds is a Fraction or str)."""
        return int(Fraction(seconds) * Fraction(self.num, self.den) // 1)

    def __str__(self):
        return f"{self.num}/{self.den} ({self.fps:.6g} fps, from {self.source or '?'})"


def shot_keyframes(f0, f1, fps):
    """Frames to grab for the shot [f0, f1): {"b": middle} plus "a" / "c" near the two ends
    when the shot is long enough. Key order b, a, c is what shots.json has always stored.
    At 24 fps: a = f0 + 3, c = f1 - 4, only for shots of 18 frames or more.
    """
    length = f1 - f0
    pts = {"b": f0 + length // 2}
    edge = sec_to_frames(KEY_EDGE_S, fps, 1)
    if length >= sec_to_frames(KEY_MIN_SHOT_S, fps, 1) and length >= 2 * edge + 2:
        pts["a"] = f0 + edge
        pts["c"] = f1 - 1 - edge
    return pts


def sample_frames(t0, t1, step, rate, n_frames=None):
    """Frame numbers on screen at t0, t0 + step, ... <= t1, for contact.py --video.

    Pass the times as str or Fraction ("0.1", not 0.1): the sums are then exact, so 0.8..5.0 by
    0.1 is 43 samples at any frame rate. Times past the last frame are dropped when n_frames is
    known. A step shorter than one frame repeats frames.
    """
    t0, t1, step = Fraction(t0), Fraction(t1), Fraction(step)
    if step <= 0 or t1 < t0 or t0 < 0:
        raise ValueError("need 0 <= t0 <= t1 and step > 0")
    frames = [rate.frame_at(t0 + i * step) for i in range(int((t1 - t0) // step) + 1)]
    if n_frames is not None:
        frames = [f for f in frames if f < n_frames]
    return frames


def _num(x, cast):
    try:
        return cast(x)
    except (TypeError, ValueError):
        return None


def build_meta(ffprobe_json, video=""):
    """ffprobe -of json output (first video stream + format) -> the video_meta.json dict."""
    streams = ffprobe_json.get("streams") or []
    if not streams:
        raise ValueError(f"no video stream in {video}")
    st = streams[0]
    fmt = ffprobe_json.get("format") or {}
    r, a = parse_rate(st.get("r_frame_rate")), parse_rate(st.get("avg_frame_rate"))
    vfr = rate_is_vfr(st.get("r_frame_rate"), st.get("avg_frame_rate"))
    # constant rate: r == avg. Variable: avg (frames / duration) is the better frame -> time map.
    rate = (a if vfr else r) or r or a
    if rate is None:
        raise ValueError(f"no frame rate in {video}")
    rotation = 0
    tag = (st.get("tags") or {}).get("rotate")
    if tag is not None:
        rotation = _num(tag, float) or 0
    for sd in st.get("side_data_list") or []:
        if sd.get("rotation") is not None:
            rotation = _num(sd["rotation"], float) or 0
    rotation = int(round(rotation)) % 360
    cw, ch = int(st["width"]), int(st["height"])
    w, h = display_size(cw, ch, rotation)
    duration = _num(st.get("duration"), float)
    if duration is None:
        duration = _num(fmt.get("duration"), float)
    nb = _num(st.get("nb_frames"), int)
    fps = rate[0] / rate[1]
    return {
        "schema": SCHEMA,
        "video": str(video),
        "fps_num": rate[0],
        "fps_den": rate[1],
        "fps": fps,
        "r_frame_rate": st.get("r_frame_rate"),
        "avg_frame_rate": st.get("avg_frame_rate"),
        "vfr": vfr,
        "width": w,
        "height": h,
        "coded_width": cw,
        "coded_height": ch,
        "rotation": rotation,
        "sample_aspect_ratio": st.get("sample_aspect_ratio"),
        "orientation": orientation(w, h),
        "portrait": h > w,
        "duration": duration,
        "nb_frames": nb,
        "nb_frames_est": nb if nb is not None else (round(duration * fps) if duration else None),
    }


def probe(video):
    """Read fps, size, duration and frame count of the first video stream with ffprobe (CPU)."""
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-select_streams",
        "v:0",
        "-show_entries",
        "stream=codec_name,width,height,r_frame_rate,avg_frame_rate,nb_frames,duration,"
        "sample_aspect_ratio:stream_tags=rotate:stream_side_data=rotation:format=duration",
        "-of",
        "json",
        str(video),
    ]
    out = subprocess.run(cmd, capture_output=True, check=True).stdout
    return build_meta(json.loads(out), video)


def write_meta(analysis_dir, meta):
    path = Path(analysis_dir) / META_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=1)
    return path


def read_meta(analysis_dir):
    """The dict in <analysis_dir>/video_meta.json, or None when the file is not there."""
    if analysis_dir is None:
        return None
    path = Path(analysis_dir) / META_NAME
    if not path.exists():
        return None
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def rate_of(meta, source=""):
    return Rate(int(meta["fps_num"]), int(meta["fps_den"]), source)


def _warn(msg):
    print(f"WARNING: {msg}", file=sys.stderr, flush=True)


def load_meta(video=None, analysis_dir=None, warn=_warn):
    """(meta, source): from the video itself (ffprobe) when a video is given, else from
    <analysis_dir>/video_meta.json. (None, "") when neither is available.
    """
    if video is not None:
        try:
            return probe(video), "video"
        except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as e:
            warn(f"ffprobe failed on {video} ({e.__class__.__name__}); trying {META_NAME}")
    meta = read_meta(analysis_dir)
    return (meta, META_NAME) if meta is not None else (None, "")


def resolve_rate(meta=None, source="", cuts_fps=None, cli_fps=None, warn=_warn):
    """The frame rate a script should use. First hit wins:

    1. meta from load_meta(): the video itself, or video_meta.json (extract_features.py)
    2. cuts_fps: the fps stored in cuts.json
    3. cli_fps: --fps
    4. 24.0, with a warning
    A lower-priority value that disagrees with the one used also gets a warning.
    """
    rate = rate_of(meta, source or META_NAME) if meta is not None else None
    for value, name in ((cuts_fps, "cuts.json"), (cli_fps, "--fps")):
        if value is None:
            continue
        if rate is None:
            rate = Rate.from_float(value, name)
        elif abs(float(value) - rate.fps) > 1e-3:
            warn(f"{name} says {float(value):g} fps, {rate.source} says {rate.fps:g}: using latter")
    if rate is None:
        warn(
            f"no {META_NAME} and no --fps: assuming {DEFAULT_FPS:g} fps. Times are wrong if the "
            "video is not 24 fps; run extract_features.py (or preflight.py) first."
        )
        rate = Rate.from_float(DEFAULT_FPS, "default")
    return rate


def size_of(meta):
    """(width, height) as decoded, or None when there is no meta."""
    return (int(meta["width"]), int(meta["height"])) if meta is not None else None
