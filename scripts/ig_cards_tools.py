"""背景做 IG 圖卡時，代理唯一能跑的小工具（另一個是出圖的 run_podcast_carousel.py）。

``materialise``：把代理寫的 ``editorial/rNNN/draft.json``（每頁只填 evidence block ID）
變成帶完整證據的 ``copy_spec.v1.json``。證據的時間碼、行號、雜湊都由程式從逐字稿算，
代理不用、也不能自己抄——抄錯一個數字出圖就會被擋。

EP 編號從定稿貼文讀（他在 Bridge 按定稿時填的），來賓名從集數資料夾名讀，
主持人固定張修修；代理只決定頭銜（``--guest-title``，要對得上逐字稿或貼文的原話）。

寫出之前先跑 ``agents/brook/podcast_carousel_lint.py``：有 FAIL 就不寫 copy_spec，
把每一條印出來讓代理改 draft.json 再跑；WARN 照樣印，由代理判斷。

用法（Bridge 背景代理照抄，見 agents/brook/podcast_carousel_agent.py 的工作說明）::

    python scripts/ig_cards_tools.py materialise "<episode>" --revision r001 --guest-title "<頭銜>"
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pydantic import ValidationError  # noqa: E402

from agents.brook.podcast_carousel_agent import (  # noqa: E402
    FINAL_POST,
    HOST,
    ep_number,
    guest_name,
)
from agents.brook.podcast_carousel_copy import (  # noqa: E402
    _DraftResponse,
    _materialise_page,
    build_transcript_index,
)
from agents.brook.podcast_carousel_lint import (  # noqa: E402
    LintFinding,
    failures,
    lint_pages,
)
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


def materialise(
    episode_dir: Path, revision: str, guest_title: str
) -> tuple[Path, list[LintFinding]]:
    episode_dir = episode_dir.resolve()
    work = episode_dir / "ig-carousel" / "editorial" / revision
    final = episode_dir / FINAL_POST
    number = ep_number(final.read_text(encoding="utf-8")) if final.is_file() else None
    if number is None:
        raise ValueError("定稿的貼文裡沒有 EP 編號")
    if not guest_title.strip():
        raise ValueError("--guest-title 不能是空的")
    draft = _DraftResponse.model_validate_json((work / "draft.json").read_text(encoding="utf-8"))
    findings = lint_pages(draft.pages)
    if failures(findings):
        raise LintFailed(findings)
    cutouts = {p.name for p in (episode_dir / "packaging" / "cutouts").glob("*.png")}
    for page in draft.pages:
        for name in (page.cutout, page.host_cutout):
            if name and name not in cutouts:
                raise ValueError(f"{page.page_id}：packaging/cutouts/ 裡沒有 {name}")
    transcript = build_transcript_index(
        episode_dir / "transcript_prose.md", resolve_transcript_srt(episode_dir).srt_path
    )
    episode = EpisodeMetadata(
        number=number,
        topic=draft.episode_topic,
        guest_name=guest_name(episode_dir),
        guest_title=guest_title.strip(),
    )
    pages = [
        _materialise_page(page, transcript=transcript, episode=episode, host=HOST)
        for page in draft.pages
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
    return out, findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    mat = sub.add_parser("materialise", help="draft.json → copy_spec.v1.json")
    mat.add_argument("episode_dir", type=Path)
    mat.add_argument("--revision", required=True)
    mat.add_argument("--guest-title", required=True)
    args = parser.parse_args(argv)
    try:
        out, findings = materialise(args.episode_dir, args.revision, args.guest_title)
    except (OSError, ValueError, ValidationError, json.JSONDecodeError) as exc:
        print(f"沒有寫出 copy_spec：{exc}")
        return 1
    print(f"已寫出 {out}")
    for finding in findings:
        print(f"  {finding}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
