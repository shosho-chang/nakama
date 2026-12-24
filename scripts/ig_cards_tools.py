"""背景做 IG 圖卡時，代理能跑的小工具（另一個是出圖的 run_podcast_carousel.py）。

``materialise``：把代理寫的 ``editorial/rNNN/draft.json``（每頁只填 evidence block ID）
變成帶完整證據的 ``copy_spec.v1.json``。證據的時間碼、行號、雜湊都由程式從逐字稿算，
代理不用、也不能自己抄——抄錯一個數字出圖就會被擋。

EP 編號從定稿貼文讀（他在 Bridge 按定稿時填的），來賓名從集數資料夾名讀，
結尾卡的大字是他定的節目標題（``final/title-full.txt``）一字不改，
主持人固定張修修；代理只決定頭銜（``--guest-title``，要對得上逐字稿或貼文的原話）。

寫出之前先跑 ``agents/brook/podcast_carousel_lint.py``：有 FAIL 就不寫 copy_spec，
把每一條印出來讓代理改 draft.json 再跑；WARN 照樣印，由代理判斷。

``panel``：把查出處的審稿檔、代理的 ``decisions.json`` 與改過的卡的覆核，組成
``panel_result.v1.json``（``agents/brook/podcast_carousel_review.py``）。還差什麼會一次列完。

``caption``：檢查代理寫的 IG 文案（``editorial/rNNN/caption.txt``），可以就放到
``ig-carousel/caption.txt``，發布頁會帶入。

用法（Bridge 背景代理照抄，見 agents/brook/podcast_carousel_agent.py 的工作說明）::

    python scripts/ig_cards_tools.py materialise "<episode>" --revision r001 --guest-title "<頭銜>"
    python scripts/ig_cards_tools.py panel "<episode>" --revision r001
    python scripts/ig_cards_tools.py caption "<episode>" --revision r001
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pydantic import ValidationError  # noqa: E402

from agents.brook.podcast_carousel_agent import (  # noqa: E402
    FINAL_POST,
    HOST,
    ep_number,
    episode_title,
    guest_name,
    review_edits,
)
from agents.brook.podcast_carousel_copy import (  # noqa: E402
    TranscriptIndex,
    _DraftResponse,
    _materialise_page,
    build_transcript_index,
)
from agents.brook.podcast_carousel_lint import (  # noqa: E402
    LintFinding,
    failures,
    lint_pages,
    lint_source,
)
from agents.brook.podcast_carousel_panel import PanelResult  # noqa: E402
from agents.brook.podcast_carousel_review import build_panel, track  # noqa: E402
from shared.carousel_caption import CAPTION_FILE, own_sentences, problems, tidy  # noqa: E402
from shared.comment_keyword import comment_keyword  # noqa: E402
from shared.episode_transcript import resolve_transcript_srt  # noqa: E402
from shared.schemas.podcast_carousel import (  # noqa: E402
    EpisodeMetadata,
    PodcastCarouselCopySpecV1,
)


class LintFailed(ValueError):
    def __init__(self, findings: list[LintFinding]) -> None:
        self.findings = findings
        lines = "\n".join(f"  {f}" for f in findings)
        super().__init__(f"文案檢查沒過，改 draft.json 再跑：\n{lines}")


#: 修修自己寫的片頭講稿，放在 YouTube 描述的開頭
SCRIPT = Path("final") / "description-full.txt"
_SENTENCE = re.compile(r"[^。！？]+(?:[。！？]+[」』）]*|$)")


def one_sentence_per_paragraph(text: str) -> str:
    """一句一段，手機上才不會擠成一團（修修 2026-12-24）。"""
    return "\n".join(s.strip() for s in _SENTENCE.findall(text) if s.strip())


def split_paragraphs(pages: Iterable[Any], his_edits: Iterable[str]) -> None:
    """修修在審核頁改過的字，連同他分的段原樣放回去；其他重點卡一句一段。"""
    his = {"".join(text.split()): text for text in his_edits}
    for page in pages:
        if page.role == "point" and page.body:
            typed = his.get("".join(page.body.split()))
            page.body = typed or one_sentence_per_paragraph(page.body)
        elif page.role == "hook" and page.bridge:
            page.bridge = his.get("".join(page.bridge.split()), page.bridge)


def _work(episode_dir: Path, revision: str) -> Path:
    return episode_dir / "ig-carousel" / "editorial" / revision


def _transcript(episode_dir: Path) -> TranscriptIndex:
    return build_transcript_index(
        episode_dir / "transcript_prose.md", resolve_transcript_srt(episode_dir).srt_path
    )


def panel(episode_dir: Path, revision: str) -> PanelResult:
    episode_dir = episode_dir.resolve()
    work = _work(episode_dir, revision)
    spec = PodcastCarouselCopySpecV1.model_validate_json(
        (work / "copy_spec.v1.json").read_text(encoding="utf-8")
    )
    return build_panel(work, spec, _transcript(episode_dir))


def materialise(episode_dir: Path, revision: str, guest_title: str) -> tuple[Path, list[str]]:
    """回 (copy_spec 路徑, 要印給代理看的事：WARN 與改過、還沒覆核的卡)。"""
    episode_dir = episode_dir.resolve()
    work = _work(episode_dir, revision)
    final = episode_dir / FINAL_POST
    post = final.read_text(encoding="utf-8") if final.is_file() else ""
    number = ep_number(post)
    if number is None:
        raise ValueError("定稿的貼文裡沒有 EP 編號")
    if not guest_title.strip():
        raise ValueError("--guest-title 不能是空的")
    draft = _DraftResponse.model_validate_json((work / "draft.json").read_text(encoding="utf-8"))
    hand_edits = review_edits(episode_dir)
    split_paragraphs(draft.pages, hand_edits.values())
    findings = lint_pages(draft.pages) + lint_source(
        draft.pages,
        post,
        guest_name(episode_dir),
        extra=[text for (_, field), text in hand_edits.items() if field == "body"],
    )
    if failures(findings):
        raise LintFailed(findings)
    cutouts = {p.name for p in (episode_dir / "packaging" / "cutouts").glob("*.png")}
    for page in draft.pages:
        for name in (page.cutout, page.host_cutout):
            if name and name not in cutouts:
                raise ValueError(f"{page.page_id}：packaging/cutouts/ 裡沒有 {name}")
    transcript = _transcript(episode_dir)
    episode = EpisodeMetadata(
        number=number,
        topic=episode_title(episode_dir),
        guest_name=guest_name(episode_dir),
        guest_title=guest_title.strip(),
    )
    pages = [
        _materialise_page(page, transcript=transcript, episode=episode, host=HOST)
        for page in draft.pages
    ]
    keyword = comment_keyword(post)
    pages = [
        page.model_copy(update={"comment_keyword": keyword})
        if keyword and page.role == "cta"
        else page
        for page in pages
    ]
    spec = PodcastCarouselCopySpecV1(
        episode_id=episode_dir.name,
        revision=revision,
        episode=episode,
        editorial_direction_path=str(final),
        pages=pages,
        publish_compatibility="api_compatible" if len(pages) <= 10 else "manual_only",
        variant_override_reason=draft.variant_override_reason,
    )
    out = work / "copy_spec.v1.json"
    out.write_text(spec.model_dump_json(indent=2) + "\n", encoding="utf-8", newline="\n")
    return out, [*map(str, findings), *track(work, spec, transcript)]


def caption(episode_dir: Path, revision: str) -> list[str]:
    """放上 IG 文案；回講稿與貼文裡找不到的句子。不能放丟 ValueError。"""
    episode_dir = episode_dir.resolve()
    text = tidy((_work(episode_dir, revision) / CAPTION_FILE).read_text(encoding="utf-8"))
    post = (episode_dir / FINAL_POST).read_text(encoding="utf-8")
    if found := problems(text, post):
        raise ValueError("\n  " + "\n  ".join(found))
    out = episode_dir / "ig-carousel" / CAPTION_FILE
    out.write_text(text + "\n", encoding="utf-8", newline="\n")
    script = episode_dir / SCRIPT
    return own_sentences(text, [post, script.read_text("utf-8") if script.is_file() else ""])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    mat = sub.add_parser("materialise", help="draft.json → copy_spec.v1.json")
    mat.add_argument("episode_dir", type=Path)
    mat.add_argument("--revision", required=True)
    mat.add_argument("--guest-title", required=True)
    pan = sub.add_parser("panel", help="審稿＋decisions.json＋覆核 → panel_result.v1.json")
    pan.add_argument("episode_dir", type=Path)
    pan.add_argument("--revision", required=True)
    cap = sub.add_parser("caption", help="caption.txt → 發布頁帶入的 IG 文案")
    cap.add_argument("episode_dir", type=Path)
    cap.add_argument("--revision", required=True)
    args = parser.parse_args(argv)
    if args.command == "caption":
        try:
            own = caption(args.episode_dir, args.revision)
        except (OSError, ValueError) as exc:
            print(f"文案沒有放上去：{exc}")
            return 1
        print("已放上 ig-carousel/caption.txt")
        for sentence in own:
            print(f"  講稿和貼文裡找不到：{sentence}")
        return 0
    if args.command == "panel":
        try:
            result = panel(args.episode_dir, args.revision)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            print(f"沒有寫出 panel_result：{exc}")
            return 1
        print(f"已寫出 panel_result.v1.json（{result.status}）")
        return 0
    try:
        out, notes = materialise(args.episode_dir, args.revision, args.guest_title)
    except (OSError, ValueError, ValidationError, json.JSONDecodeError) as exc:
        print(f"沒有寫出 copy_spec：{exc}")
        return 1
    print(f"已寫出 {out}")
    for note in notes:
        print(f"  {note}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
