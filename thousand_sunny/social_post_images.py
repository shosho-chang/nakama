"""FB 宣傳貼文審核頁的「圖片」區：這一集有哪些圖可以發、要發哪幾張、照什麼順序。

修修 2026-12-12：「我需要在這個 social post 也可以一起 review 要發上去的圖。其中一張圖
可以用我們定稿的 podcast 封面，還有我跟來賓的合照等等。」

圖從哪裡來（都只在桌機的集數資料夾裡）：

- podcast 封面    ``final/cover-full.png``          定稿的封面，自動帶入
- 方形封面        ``social-cover/cover.png``        封面調整頁出過圖才有
- 修修與來賓的全圖 ``packaging/cutouts/cutouts_manifest.json`` 指到的原始機位畫面，自動帶入
- 合照            集數資料夾最上層的照片檔          他自己放進去的，自動帶入
- 上傳的照片、訪談截圖 ``repurpose/images/*``        頁面上傳，或直接把檔案放進這個資料夾
- 來賓的照片      上面兩個地方都可以             他寄來的，或從他公開的帳號找的

照片的說明        ``repurpose/images/.notes.json`` ``{檔名: {"label", "note", "source", …}}``
                                                  圖下面顯示 label 與 note（配的是哪個重點），
                                                  沒有寫說明的照片照舊顯示「合照」與檔名

要發哪幾張、順序  ``repurpose/images.json``         ``{"selected": [id, …]}``
                                                  （清單的順序就是發文順序）

修修 2026-12-19：「去原始影片中截幾張我跟來賓的全圖（各 3 張好了），讓我挑選放進貼文
裡面。」封面那條線開工時就從原始機位挑過表情格（podcast-pipeline S0.1：麥克風能量找表情
窗 → 量表情 → 看圖挑格），去背前的整張畫面還留著。這裡直接拿那幾格當候選，不另外再挑
一次，也不複製檔案。

合照只認集數資料夾的**最上層**（修修 2026-12-20：合照是他另外拍的，他會放進資料夾）。
不往子資料夾找：流程自己產的子資料夾有二十幾種（packaging、refs、assets、visuals…），
裡面也都有圖，分不出哪些是他放的。檔名以 ``.`` 或 ``_`` 開頭的是機器留下的，跳過。

訪談截圖是瀏覽器把播放中的那一格存成 JPG 傳回來的，所以跟合照走同一條上傳路；差別只在
檔名（``shot-<秒>s.jpg``），頁面靠檔名認出它是哪個時間點截的。

這一層不碰 FastAPI，路由在 ``routers/social_post_review.py``。
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import tempfile
import zipfile
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Optional

from shared.export_paths import find_export_media
from shared.log import get_logger

logger = get_logger("nakama.web.social_post_images")

IMAGES_DIR = Path("repurpose") / "images"
REMOVED_DIR = IMAGES_DIR / ".removed"
STATE_PATH = Path("repurpose") / "images.json"
NOTES_PATH = IMAGES_DIR / ".notes.json"
PODCAST_COVER = Path("final") / "cover-full.png"
SQUARE_COVER = Path("social-cover") / "cover.png"
CHAPTER_PATHS = (
    Path("publish") / "chapters" / "full.json",
    Path("publish") / "chapters-draft.full.json",
)

CUTOUTS_MANIFEST = Path("packaging") / "cutouts" / "cutouts_manifest.json"

PODCAST_ID = "podcast-cover"
SQUARE_ID = "square-cover"
FILE_PREFIX = "file:"
FRAME_PREFIX = "frame:"
PHOTO_PREFIX = "photo:"

FRAMES_PER_PERSON = 3
# 封面要的是誇張的臉，貼文配圖要的是自然的，所以從笑、講話的那幾格先拿
FRAME_ORDER = ("laughing", "explaining", "excited", "thoughtful", "surprised", "serious")
FRAME_ROLES = (("host", "修修"), ("guest", "來賓"))

MAX_BYTES = 40 * 1024 * 1024  # 手機原檔約 3–12 MB；再大多半是放錯檔
FORMATS = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp"}
EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
HEIC = {".heic", ".heif"}  # 手機原檔常是這個；這裡看不了，要講出來而不是當作沒看到
THUMB_BOX = (720, 360)

_SHOT_NAME = re.compile(r"^shot-(\d+)s(?:-\d+)?\.jpe?g$", re.I)
_UNSAFE = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
_THUMB_CACHE = Path(tempfile.gettempdir()) / "nakama-social-post-thumbs"


class ImageError(Exception):
    """這張圖收不進來或這個操作做不了；``str(error)`` 是給修修看的話。"""


@dataclass(frozen=True)
class Image:
    id: str
    kind: str  # podcast / square / frame / photo / shot
    label: str
    meta: str
    path: Path
    width: int
    height: int
    version: int
    removable: bool
    selected: bool = False

    @property
    def filename(self) -> str:
        return self.path.name

    def as_json(self) -> dict:
        return {
            "id": self.id,
            "kind": self.kind,
            "label": self.label,
            "meta": self.meta,
            "w": self.width,
            "h": self.height,
            "v": self.version,
            "removable": self.removable,
            "selected": self.selected,
        }


@dataclass(frozen=True)
class Gallery:
    """``images`` 先是要發的（照發文順序），再是沒選的。"""

    images: tuple[Image, ...] = ()
    unsupported: tuple[str, ...] = ()

    @property
    def selected(self) -> tuple[Image, ...]:
        return tuple(i for i in self.images if i.selected)

    def find(self, image_id: str) -> Optional[Image]:
        return next((i for i in self.images if i.id == image_id), None)

    def as_json(self) -> dict:
        return {
            "images": [i.as_json() for i in self.images],
            "unsupported": list(self.unsupported),
        }


def timecode(seconds: float) -> str:
    total = int(seconds)
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def _probe(path: Path) -> Optional[tuple[int, int]]:
    """圖的寬高；打不開（壞檔、不是圖）回 None。照片依 EXIF 轉正之後的寬高。"""
    from PIL import Image as PILImage
    from PIL import UnidentifiedImageError

    try:
        with PILImage.open(path) as im:
            width, height = im.size
            orientation = im.getexif().get(0x0112)
    except (OSError, UnidentifiedImageError, ValueError):
        return None
    return (height, width) if orientation in (5, 6, 7, 8) else (width, height)


def _image(image_id: str, kind: str, label: str, meta: str, path: Path) -> Optional[Image]:
    size = _probe(path)
    if size is None:
        return None
    return Image(
        id=image_id,
        kind=kind,
        label=label,
        meta=meta,
        path=path,
        width=size[0],
        height=size[1],
        version=int(path.stat().st_mtime),
        removable=image_id.startswith(FILE_PREFIX),
    )


def _frames(episode_dir: Path) -> list[Image]:
    """修修與來賓各幾張原始機位的整張畫面。還沒做封面素材的集數就沒有。"""
    try:
        data = json.loads((episode_dir / CUTOUTS_MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    records = data.get("records") if isinstance(data, dict) else None
    if not isinstance(records, list):
        return []
    root = episode_dir.resolve()
    found: list[Image] = []
    for role, label in FRAME_ROLES:
        picks: dict[str, Path] = {}
        for record in records:
            if not isinstance(record, dict) or record.get("role") != role:
                continue
            emotion, rel = record.get("emotion"), record.get("source_frame")
            if emotion not in FRAME_ORDER or not isinstance(rel, str) or emotion in picks:
                continue
            path = (episode_dir / rel).resolve()
            # manifest 是資料夾裡的一個檔，它指到哪裡不能照單全收：只認集數資料夾裡的圖檔
            if path.is_relative_to(root) and path.suffix.lower() in EXTENSIONS and path.is_file():
                picks[emotion] = path
        for emotion in sorted(picks, key=FRAME_ORDER.index)[:FRAMES_PER_PERSON]:
            image = _image(f"{FRAME_PREFIX}{role}:{emotion}", "frame", label, "", picks[emotion])
            if image is not None:
                found.append(_with_size_meta(image))
    return found


def _notes(episode_dir: Path) -> dict[str, tuple[str, str]]:
    """照片說明：檔名 → (label, note)。說明壞了只是少了字，照片照樣要看得到。"""
    try:
        data = json.loads((episode_dir / NOTES_PATH).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        logger.exception("photo notes unreadable: %s", episode_dir)
        return {}
    found: dict[str, tuple[str, str]] = {}
    for name, entry in data.items() if isinstance(data, dict) else ():
        if isinstance(entry, dict):
            label, note = (entry.get(key) for key in ("label", "note"))
            found[name] = (
                label if isinstance(label, str) and label else "合照",
                note if isinstance(note, str) and note else name,
            )
    return found


def _own_photos(
    episode_dir: Path, notes: dict[str, tuple[str, str]]
) -> tuple[list[Image], list[str]]:
    """他自己放進集數資料夾最上層的照片。只是指過去，不搬、不改名，也不能從頁面移除。"""
    found: list[Image] = []
    unsupported: list[str] = []
    files = [p for p in episode_dir.iterdir() if p.is_file()] if episode_dir.is_dir() else []
    for path in sorted(files, key=lambda p: (p.stat().st_mtime, p.name)):
        suffix = path.suffix.lower()
        if path.name.startswith((".", "_")) or suffix not in EXTENSIONS | HEIC:
            continue
        image = None
        if suffix in EXTENSIONS:
            label, note = notes.get(path.name, ("合照", path.name))
            image = _image(PHOTO_PREFIX + path.name, "photo", label, note, path)
        if image is None:
            unsupported.append(path.name)
        else:
            found.append(image)
    return found, unsupported


def _available(episode_dir: Path) -> tuple[list[Image], list[str]]:
    found: list[Image] = []
    for image_id, label, rel in (
        (PODCAST_ID, "podcast 封面", PODCAST_COVER),
        (SQUARE_ID, "方形封面", SQUARE_COVER),
    ):
        path = episode_dir / rel
        if path.is_file():
            image = _image(image_id, image_id.split("-")[0], label, "", path)
            if image is not None:
                found.append(_with_size_meta(image))
    found.extend(_frames(episode_dir))
    notes = _notes(episode_dir)
    photos, unsupported = _own_photos(episode_dir, notes)
    found.extend(photos)

    folder = episode_dir / IMAGES_DIR
    files = [p for p in folder.iterdir() if p.is_file()] if folder.is_dir() else []
    for path in sorted(files, key=lambda p: (p.stat().st_mtime, p.name)):
        if path.name.startswith("."):
            continue
        shot = _SHOT_NAME.match(path.name)
        image = None
        if path.suffix.lower() in EXTENSIONS:
            label, note = notes.get(path.name, ("合照", path.name))
            if shot:
                label, note = "截圖", timecode(int(shot.group(1)))
            image = _image(FILE_PREFIX + path.name, "shot" if shot else "photo", label, note, path)
        if image is None:
            unsupported.append(path.name)
        else:
            found.append(image)
    return found, unsupported


def _with_size_meta(image: Image) -> Image:
    return replace(image, meta=f"{image.width}×{image.height}")


def _read_state(episode_dir: Path) -> Optional[list[str]]:
    """存過的順序；沒存過回 None（跟「存過、一張都沒選」不一樣）。"""
    try:
        data = json.loads((episode_dir / STATE_PATH).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        logger.exception("images.json unreadable: %s", episode_dir)
        return None
    selected = data.get("selected") if isinstance(data, dict) else None
    if not isinstance(selected, list):
        return None
    return [s for s in selected if isinstance(s, str)]


def gallery(episode_dir: Path) -> Gallery:
    found, unsupported = _available(episode_dir)
    by_id = {image.id: image for image in found}
    order = _read_state(episode_dir)
    if order is None:
        # 還沒選過：定稿的 podcast 封面先勾起來，他說過其中一張可以用它
        order = [PODCAST_ID]
    chosen: list[Image] = []
    for image_id in order:
        image = by_id.pop(image_id, None)  # 檔案被拿走的 id 就跳過
        if image is not None:
            chosen.append(replace(image, selected=True))
    rest = [image for image in found if image.id in by_id]
    return Gallery(images=tuple(chosen + rest), unsupported=tuple(unsupported))


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def save_selection(episode_dir: Path, selected: list[str]) -> Gallery:
    """記下要發哪幾張、順序。不認得的 id 直接拒絕，免得存進一份對不上檔案的清單。"""
    known = {image.id for image in gallery(episode_dir).images}
    order: list[str] = []
    for image_id in selected:
        if image_id not in known:
            raise ImageError("有一張圖已經不在資料夾裡了，重新整理後再試一次。")
        if image_id not in order:
            order.append(image_id)
    _write_json(episode_dir / STATE_PATH, {"selected": order})
    return gallery(episode_dir)


def _clean_stem(name: str) -> str:
    stem = _UNSAFE.sub("", Path(name.replace("\\", "/")).name)
    stem = Path(stem).stem.strip(" .")
    return stem[:80] or "image"


def _free_path(folder: Path, stem: str, suffix: str) -> Path:
    path = folder / f"{stem}{suffix}"
    n = 2
    while path.exists():
        path = folder / f"{stem}-{n}{suffix}"
        n += 1
    return path


def add_image(
    episode_dir: Path, filename: str, data: bytes, *, shot_at: Optional[float] = None
) -> Image:
    """收一張圖進 ``repurpose/images/``。原檔照存，不重新壓縮。

    ``shot_at`` 有值代表這是訪談截圖（成片的第幾秒），檔名由這裡決定。
    """
    from PIL import Image as PILImage
    from PIL import UnidentifiedImageError

    if not data:
        raise ImageError("檔案是空的。")
    if len(data) > MAX_BYTES:
        raise ImageError(f"「{filename}」超過 {MAX_BYTES // (1024 * 1024)} MB，沒有收。")
    try:
        with PILImage.open(io.BytesIO(data)) as im:
            fmt = im.format
            im.verify()
    except (OSError, UnidentifiedImageError, ValueError, SyntaxError) as error:
        if Path(filename).suffix.lower() in {".heic", ".heif"}:
            raise ImageError(f"「{filename}」是 HEIC，這裡看不了，請先轉成 JPG。") from error
        raise ImageError(f"「{filename}」不是看得懂的圖檔，沒有收。") from error
    if fmt not in FORMATS:
        raise ImageError(f"「{filename}」是 {fmt} 格式，只收 JPG、PNG、WebP。")

    folder = episode_dir / IMAGES_DIR
    folder.mkdir(parents=True, exist_ok=True)
    if shot_at is not None:
        if not 0 <= shot_at < 24 * 3600:
            raise ImageError("截圖的時間點不對，沒有收。")
        path = _free_path(folder, f"shot-{int(shot_at)}s", ".jpg")
    else:
        path = _free_path(folder, _clean_stem(filename), FORMATS[fmt])
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)
    image = gallery(episode_dir).find(FILE_PREFIX + path.name)
    if image is None:  # 剛寫進去卻讀不到：不該發生，講清楚而不是回一個 None
        raise ImageError(f"「{filename}」存進去了但讀不回來，請重新整理。")
    return image


def remove_image(episode_dir: Path, image_id: str) -> Gallery:
    """把上傳的圖或截圖移出清單。檔案搬到 ``repurpose/images/.removed/``，不真的刪。"""
    current = gallery(episode_dir)
    image = current.find(image_id)
    if image is None or not image.removable:
        raise ImageError("這張圖不能從這裡移除。")
    removed = episode_dir / REMOVED_DIR
    removed.mkdir(parents=True, exist_ok=True)
    os.replace(image.path, _free_path(removed, image.path.stem, image.path.suffix))
    if _read_state(episode_dir) is not None:
        keep = [i.id for i in current.selected if i.id != image_id]
        _write_json(episode_dir / STATE_PATH, {"selected": keep})
    return gallery(episode_dir)


def thumbnail(image: Image) -> Path:
    """清單用的小圖。快取在暫存資料夾（key 含 mtime），不往集數資料夾多寫檔。"""
    from PIL import Image as PILImage
    from PIL import ImageOps

    _THUMB_CACHE.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha1(f"{image.path}|{image.path.stat().st_mtime_ns}".encode()).hexdigest()
    out = _THUMB_CACHE / f"{key}.jpg"
    if not out.is_file():
        with PILImage.open(image.path) as im:
            im = ImageOps.exif_transpose(im)
            im.thumbnail(THUMB_BOX)
            im.convert("RGB").save(out, "JPEG", quality=85)
    return out


def download_name(image: Image, position: Optional[int] = None) -> str:
    """下載時的檔名：封面給看得懂的名字，要發的圖前面加發文順序。"""
    name = {
        PODCAST_ID: f"podcast-cover{image.path.suffix}",
        SQUARE_ID: f"square-cover{image.path.suffix}",
    }.get(image.id, image.filename)
    if image.id.startswith(FRAME_PREFIX):
        # 原檔名是 frame_010.png 這種，修修與來賓會撞名，下載時換成看得懂的
        name = image.id.removeprefix(FRAME_PREFIX).replace(":", "-") + image.path.suffix
    return f"{position:02d}-{name}" if position else name


def zip_selected(episode_dir: Path) -> bytes:
    """要發的那幾張打成一包，檔名照發文順序編號。圖檔本來就壓過，只打包不再壓。"""
    chosen = gallery(episode_dir).selected
    if not chosen:
        raise ImageError("還沒有選要發的圖。")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as archive:
        for position, image in enumerate(chosen, 1):
            archive.write(image.path, download_name(image, position))
    return buffer.getvalue()


# ── 訪談截圖用的成片 ─────────────────────────────────────────────────────────


def video_sources(episode_dir: Path) -> dict[str, Path]:
    """截圖可以用的影片。``clean`` 是 Editorial Master（沒有字幕），``subs`` 是 ``final/``
    的成片（字幕壓在畫面上）。兩份時間軸相同，哪一份不在就不列。

    這裡只看檔案在不在，不做 Editorial Master 的雜湊驗證：驗證要把整支 master 讀一遍
    （毛巾那集 8 GB，實測 6 秒），而播放器每拖一下時間軸就會再來要一次檔案。截圖只是從
    畫面挑一格，不產生任何要對回 master 的東西。
    """
    from agents.brook.script_video.editorial_master import (
        CANONICAL_ARTIFACTS,
        RECEIPT_NAME,
        VERSION_RELATIVE,
    )

    sources: dict[str, Path] = {}
    version_dir = episode_dir / VERSION_RELATIVE
    master = version_dir / CANONICAL_ARTIFACTS["media"]
    # 有 receipt 才算發行過的 master；只有影片沒有 receipt 是做到一半留下來的
    if (version_dir / RECEIPT_NAME).is_file() and master.is_file():
        sources["clean"] = master
    final = find_export_media(episode_dir, "full")
    if final is not None:
        sources["subs"] = final
    return sources


def chapters(episode_dir: Path) -> list[dict]:
    """成片的章節（跳轉用）。讀不到就沒有，截圖視窗照樣能用。"""
    for rel in CHAPTER_PATHS:
        try:
            data = json.loads((episode_dir / rel).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        rows = data.get("chapters") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            continue
        out = []
        for row in rows:
            try:
                start = float(row["t0"])
                title = str(row["title"]).strip()
            except (KeyError, TypeError, ValueError):
                continue
            if title and start >= 0:
                out.append({"t": start, "title": title, "at": timecode(start)})
        if out:
            return out
    return []
