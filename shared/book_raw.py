"""Book → KB/Raw text prep — shared by the synchronous ingest entry (`/start-book`).

Reads a book's EPUB blob → flattens to spine-ordered text (:mod:`shared.epub_text`)
→ writes ``KB/Raw/Books/{slug}.md`` with frontmatter. The web ingest flow then drives
the **same** ``/processing`` SSE pipeline articles/videos use (摘要 → 概念 → 寫入 →
開卡建議), so a book converges on the one ingest spine (ADR-043 Stage-3).

Which blob: a bilingual book (``has_original``) reads the EN ``original.epub`` — clean
single-language; bilingual EPUBs interleave EN+ZH and summarize poorly. A 中譯-only book
(mode ``monolingual-zh``, no original) reads its ``bilingual.epub`` blob, which for that
mode IS the Chinese text (修修 回饋 item 5).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from shared.book_storage import get_book, read_book_blob
from shared.config import get_vault_path
from shared.epub_text import EPUBTextError, extract_text
from shared.log import get_logger
from shared.utils import slugify

logger = get_logger("nakama.book_raw")

# 書本文字的防呆上限。摘要本來就走 map-reduce 分段（agents/robin/ingest.py
# LARGE_DOC_THRESHOLD + chunker），長度本身不是問題；品質 > 速度 > 省錢，所以正常
# 書（英文原檔 30 萬字元級、中英對照本 40 多萬級）一律整本讀完。舊值 24 萬會把
# 《花錢的藝術》英文原檔截在 77%、對照本截在 56%，而且是靜默截斷。100 萬只擋
# 異常巨檔；真的碰到時 warning log + estimate 回 truncated 讓使用者看得到。
_MAX_BOOK_CHARS = 1_000_000

# Where the flattened book text lands (KB/Raw is source material; mirrors
# Articles/ Papers/ Videos/). The ingest summarizer reads this file's frontmatter
# for title/author, then summarizes the body.
_RAW_SUBDIR = ("KB", "Raw", "Books")


def _write_raw(vault: Path, slug: str, title: str, author: str, text: str) -> Path:
    """Write flattened book text → KB/Raw/Books/{slug}.md with frontmatter."""
    raw_dir = vault.joinpath(*_RAW_SUBDIR)
    raw_dir.mkdir(parents=True, exist_ok=True)
    path = raw_dir / f"{slug}.md"
    fm = ["---", f"title: {title}"]
    if author:
        fm.append(f"author: {author}")
    fm += ["source_type: book", "---", ""]
    path.write_text("\n".join(fm) + text, encoding="utf-8")
    return path


@dataclass(frozen=True)
class BookTextInfo:
    """整本書抽字結果 + 截斷資訊（給 ``/robin/estimate`` 顯示「只讀前 N%」）。

    ``text`` 是摘要實際會吃到的文字（已套上限）；``full_char_count`` 是截斷前的
    原長度；``truncated`` = 原長度超過 :data:`_MAX_BOOK_CHARS`。
    """

    title: str
    author: str
    text: str
    full_char_count: int
    truncated: bool


def extract_book_text_info(book_id: str) -> BookTextInfo:
    """抽整本書文字（不寫 ``KB/Raw``）並回報是否被上限截斷。

    先不設上限抽完整本取得原長度，再自行截到 :data:`_MAX_BOOK_CHARS`——截斷時記
    warning（book_id、原長度、截斷後長度），不再靜默。Raises ``LookupError``（書不
    存在）/ ``EPUBTextError``（抽不出字），與 :func:`extract_book_text` 同契約。
    """
    book = get_book(book_id)
    if book is None:
        raise LookupError(f"book {book_id!r} not in books table")

    lang = "en" if book.has_original else "bilingual"
    blob = read_book_blob(book_id, lang=lang)
    full = extract_text(blob)
    if not full.strip():
        raise EPUBTextError(f"book {book_id!r} produced no extractable text")

    text = full
    truncated = len(full) > _MAX_BOOK_CHARS
    if truncated:
        text = full[:_MAX_BOOK_CHARS].rstrip()
        logger.warning(
            "book text truncated: %s 原長度 %d 字元 → 截斷後 %d 字元（上限 %d）",
            book_id,
            len(full),
            len(text),
            _MAX_BOOK_CHARS,
        )
    return BookTextInfo(
        title=book.title,
        author=book.author or "",
        text=text,
        full_char_count=len(full),
        truncated=truncated,
    )


def extract_book_text(book_id: str) -> tuple[str, str, str]:
    """Extract a book's flattened text **without** writing ``KB/Raw`` — for the
    pre-ingest time estimate, which needs the char count (and chunk count) the
    summarizer will see but should not create a raw file for an ingest the user
    might still cancel.

    Returns ``(title, author, text)``. Raises ``LookupError`` if the book is
    unknown, ``EPUBTextError`` if it yields no text — same contract as
    :func:`prepare_book_raw`, which is implemented on top of this.

    超過 :data:`_MAX_BOOK_CHARS` 時截斷並記 warning；需要截斷資訊用
    :func:`extract_book_text_info`。
    """
    info = extract_book_text_info(book_id)
    return info.title, info.author, info.text


def prepare_book_raw(book_id: str, *, vault: Path | None = None) -> Path:
    """Read book ``book_id``'s EPUB → flatten → write ``KB/Raw/Books/{slug}.md``.

    Returns the raw_path (fed to the ingest summarizer as ``raw_path``). Raises
    ``LookupError`` if the book is unknown, ``EPUBTextError`` if it yields no text —
    the caller maps these to an HTTP error so the user sees why it didn't start.
    """
    vault = vault or get_vault_path()
    title, author, text = extract_book_text(book_id)
    slug = slugify(title) or book_id
    raw_path = _write_raw(vault, slug, title, author, text)
    logger.info("book raw written: %s (%s) → %s", book_id, title, raw_path)
    return raw_path
