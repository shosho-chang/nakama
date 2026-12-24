"""Bridge 在背景開的那個行程：把一集定稿的 FB 貼文連同選好的圖發到粉專。

由 ``thousand_sunny/fb_post_publish.py`` 在他按下「發到粉專」並確認之後啟動。會真的對外發文，
所以送出貼文之後的每一種失敗都當作「不確定」，不當作「沒發」——重試多發一則比少發一則難收拾。

順序：圖轉成 JPG → 暫存到 R2（Meta 只收網址）→ 傳成粉專上不公開的相片 → 用這些相片發一則
貼文 → 刪掉暫存 → 標記已發布。前三步失敗，粉專上什麼都看不到，可以放心重來。

receipt 裡有 ``scheduled_at`` 時，那一則是交給 FB 排程：做完是 ``scheduled``，不標記發布
（到點之後由 ``fb_post_publish.recheck`` 確認）。
"""

from __future__ import annotations

import argparse
import logging
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agents.usopp.meta_graph import MetaGraphRejectedError  # noqa: E402
from shared.background_job import atomic_job_write, load_job  # noqa: E402
from thousand_sunny import episode_deliverables  # noqa: E402
from thousand_sunny import fb_post_publish as fbp  # noqa: E402
from thousand_sunny import social_post_images as spi  # noqa: E402

logger = logging.getLogger("nakama.fb_post")

MARK_KEY = "fb_post"
LONG_EDGE = 2048  # FB 最大就存這個尺寸，再大只是白傳


class Superseded(RuntimeError):
    """receipt 已經是別次的了，這一支不能再送出任何東西。"""


def _now() -> str:
    return datetime.now(UTC).isoformat()


class Receipt:
    def __init__(self, path: Path, attempt_id: str):
        self.path = path
        self.attempt_id = attempt_id

    def job(self) -> dict:
        current = load_job(self.path) or {}
        if current.get("attempt_id") != self.attempt_id:
            raise Superseded("receipt belongs to another attempt")
        return current

    def update(self, **fields: object) -> None:
        atomic_job_write(self.path, {**self.job(), **fields, "updated_at": _now()})


def to_jpegs(images: list[spi.Image], folder: Path) -> list[Path]:
    """照順序轉成 JPG：依 EXIF 轉正、透明底補白。FB 不收 WebP，太大的 PNG 會被壓糊。"""
    from PIL import Image, ImageOps

    out: list[Path] = []
    for position, image in enumerate(images, 1):
        with Image.open(image.path) as im:
            im = ImageOps.exif_transpose(im).convert("RGBA")
            flat = Image.new("RGB", im.size, "white")
            flat.paste(im, mask=im.getchannel("A"))
        flat.thumbnail((LONG_EDGE, LONG_EDGE))
        path = folder / f"{position:02d}.jpg"
        flat.save(path, "JPEG", quality=95, subsampling=0)
        out.append(path)
    return out


def _link(post_id: str, permalink: Optional[str]) -> str:
    """貼文網址。讀不到 permalink 時，``粉專id_貼文id`` 這個網址也會轉到同一則。"""
    return permalink or f"https://www.facebook.com/{post_id}"


def _reason(error: Exception) -> str:
    """給他看的原因：Meta 拒絕時只留它講的那句話，前面的請求路徑拿掉。"""
    if isinstance(error, MetaGraphRejectedError):
        return "FB 沒有收：" + str(error).split(" failed: ", 1)[-1]
    return str(error) or type(error).__name__


def _may_have_posted(error: Exception) -> bool:
    """送出貼文之後的這個錯，貼文有沒有可能已經在粉專上了。Meta 明講拒絕才算沒有。"""
    return not (isinstance(error, MetaGraphRejectedError) and error.is_transient is not True)


def run(
    episode_dir: Path,
    receipt: Receipt,
    *,
    client_factory: Callable[[], Any],
    stager_factory: Callable[[], Any],
) -> int:
    checkpoint: dict[str, Any] = {}
    posting = False
    at: Optional[datetime] = None

    def fail(message: str) -> int:
        receipt.update(
            status=fbp.FAILED, error=message[:400], exit_code=1, finished_at=_now(), step=""
        )
        return 1

    try:
        job = receipt.job()
        at = fbp.scheduled_at(job)
        text, images = fbp.check_ready(
            episode_dir, marked=MARK_KEY in episode_deliverables.read_marks(episode_dir)
        )
        from thousand_sunny import social_post_review as spr

        if spr.sha(text) != job.get("final_sha") or [i.id for i in images] != job.get("images"):
            return fail("貼文或圖片在發出去之前換過了，重新按一次。")
        client, stager = client_factory(), stager_factory()
    except Superseded:
        logger.warning("superseded before start: %s", episode_dir)
        return 1
    except Exception as exc:  # noqa: BLE001 — 原因直接給他看
        return fail(_reason(exc))

    total = len(images)

    def save(value: Mapping[str, Any]) -> None:
        """client 每傳好一張圖、每拿到貼文編號就會叫一次。最後一張傳好＝下一步就是送出貼文。"""
        nonlocal posting
        checkpoint.update(value)
        done = len(checkpoint.get("photo_ids") or [])
        if checkpoint.get("post_id"):
            try:
                receipt.update(post_id=checkpoint["post_id"])
            except Superseded:  # 已經發出去了，下面照樣要標記
                logger.warning("superseded after posting: %s", episode_dir)
        elif done == total:
            receipt.update(phase=fbp.POSTING, step="排定" if at else "發布")
            posting = True
        else:
            receipt.update(step=f"傳圖 {done}/{total}")

    staged: list[Any] = []
    try:
        with tempfile.TemporaryDirectory(prefix="nakama-fb-post-") as tmp:
            files = to_jpegs(list(images), Path(tmp))
            receipt.update(phase="uploading", step=f"傳圖 0/{total}")
            staged = stager.stage_files(files)
            result = client.publish_facebook_multi_photo(
                image_urls=[item.url for item in staged],
                message=text.strip(),
                checkpoint={},
                save_checkpoint=save,
                scheduled_at=at,
            )
            post_id, permalink = result.external_id, result.permalink
    except Superseded:
        logger.warning("superseded, nothing posted: %s", episode_dir)
        return 1
    except Exception as exc:  # noqa: BLE001
        logger.exception("fb post failed: %s", episode_dir)
        post_id, permalink = str(checkpoint.get("post_id") or ""), None
        if not post_id:
            if posting and _may_have_posted(exc):
                receipt.update(
                    status=fbp.UNKNOWN,
                    error=fbp.unsure_text(job),
                    detail=str(exc)[:400],
                    exit_code=1,
                    finished_at=_now(),
                    step="",
                )
                return 1
            return fail(_reason(exc))
        # 貼文已經有編號，只是之後讀網址那一步出錯：貼文是發出去了的
    finally:
        try:
            stager.cleanup(item.key for item in staged)
        except Exception:  # noqa: BLE001 — 暫存沒刪掉不影響貼文，網址 15 分鐘就過期
            logger.exception("staging cleanup failed: %s", episode_dir)

    if at:
        try:
            receipt.update(
                status=fbp.SCHEDULED,
                post_id=post_id,
                error=None,
                exit_code=0,
                finished_at=_now(),
                step="",
            )
        except Superseded:
            logger.warning("superseded after scheduling: %s %s", episode_dir, post_id)
        return 0

    url = _link(post_id, permalink)
    done_fields = {
        "post_id": post_id,
        "url": url,
        "exit_code": 0,
        "finished_at": _now(),
        "step": "",
    }
    try:
        episode_deliverables.write_mark(episode_dir, MARK_KEY, True, url=url)
        marked = True
    except Exception:  # noqa: BLE001
        logger.exception("posted but mark failed: %s", episode_dir)
        marked = False
    try:
        if marked:
            receipt.update(status=fbp.DONE, error=None, **done_fields)
        else:
            receipt.update(
                status=fbp.UNKNOWN, error="貼文已經發出去了，但沒有標記成功。", **done_fields
            )
    except Superseded:
        logger.warning("superseded after posting: %s %s", episode_dir, url)
    return 0 if marked else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("episode_dir", type=Path)
    parser.add_argument("--receipt", type=Path, required=True)
    parser.add_argument("--attempt-id", required=True)
    args = parser.parse_args(argv)
    from agents.usopp.media_staging import MediaStager, MediaStagingConfig
    from scripts.publish_dispatch import build_meta_client

    return run(
        args.episode_dir.resolve(),
        Receipt(args.receipt, args.attempt_id),
        client_factory=build_meta_client,
        stager_factory=lambda: MediaStager(MediaStagingConfig.from_env()),
    )


# .env 只在 CLI 進入點載，理由見 publish_dispatch.py 結尾
if __name__ == "__main__":
    from shared.config import load_config

    load_config()
    raise SystemExit(main())
