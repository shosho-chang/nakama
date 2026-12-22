"""圖卡審稿的紀錄與覆核：一輪審稿，改過的卡再查一次出處，總結檔由程式寫。

修修 2026-12-22 看了傑克飛 r004 的時間表（55 分鐘，盲審 10 輪佔 45 分）之後要刪的四件事
裡，三件在這裡：

- **只審一輪。** 兩位審稿人各看一次；之後只有改過的卡再請出處審稿人查，讀的是那幾張卡
  和它們引用的前後文，不是整份逐字稿。
- **出圖條件**是沒有未解的高、中出處問題，不是「最後一輪零意見」。
- **紀錄由程式寫。** 審稿人自己把意見存成檔案；代理只寫 ``decisions.json``（採用哪幾條、
  改了什麼、不採用的理由），``panel_result.v1.json`` 由 :func:`build_panel` 組出來。

工作夾 ``ig-carousel/editorial/rNNN/`` 裡的檔案::

    reviewed_spec.v1.json        審稿人看到的那一版（第一份審稿寫出來就凍結）
    review_ig_audience.json      審稿人寫的
    review_brand_evidence.json   審稿人寫的
    decisions.json               代理寫的
    recheck_1.input.json         程式寫的：改過的卡＋引用的前後文
    recheck_1.json               出處審稿人寫的；還有問題就改、再查，變成 recheck_2…
    panel_result.v1.json         程式寫的
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from agents.brook.podcast_carousel_copy import TranscriptIndex, format_time
from agents.brook.podcast_carousel_panel import (
    EvidenceRecheck,
    PanelResult,
    PanelReview,
    PanelSynthesis,
    RejectedFinding,
    verify_findings,
)
from shared.schemas.podcast_carousel import CAROUSEL_REQUIRED_REVIEWS, PodcastCarouselCopySpecV1

REVIEWED_SPEC = "reviewed_spec.v1.json"
DECISIONS = "decisions.json"
PANEL = "panel_result.v1.json"
CONTEXT_BLOCKS = 2
#: 換照片、換橘色重點不是改字，不用再查出處
_NOT_COPY = {"cutout", "guest_cutout", "host_cutout", "emphasis"}
_FINDING_FIELDS = {
    "finding_id",
    "severity",
    "page_id",
    "claim",
    "page_copy_quote",
    "evidence_ids",
    "suggested_change",
}
LOW_REASON = "低嚴重度，記下來，這一版不改"


class ReviewIncomplete(ValueError):
    """還不能出圖：缺審稿、缺決定、有改過的卡沒覆核，或出處問題還沒解。"""


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class AcceptedFinding(_Model):
    finding_id: str
    fix: str = Field(min_length=1)


class Decisions(_Model):
    accepted: list[AcceptedFinding] = Field(default_factory=list)
    rejected: list[RejectedFinding] = Field(default_factory=list)
    blockers: list[str] = Field(default_factory=list)


def review_file(lens: str) -> str:
    return f"review_{lens}.json"


def _recheck_input(work: Path, n: int) -> Path:
    return work / f"recheck_{n}.input.json"


def _recheck_output(work: Path, n: int) -> Path:
    return work / f"recheck_{n}.json"


def _write_json(path: Path, value: Any) -> None:
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n"
    )


def visible_copy(page: Any) -> dict[str, Any]:
    """一張卡看得到的字與它引用的段落。"""
    copy = page.model_dump(
        mode="json", exclude={"evidence", "host_question_evidence", *_NOT_COPY}, exclude_none=True
    )
    cited = [*page.evidence, *getattr(page, "host_question_evidence", [])]
    copy["evidence_ids"] = list(dict.fromkeys(item.evidence_id for item in cited))
    return copy


def _load_spec(path: Path) -> PodcastCarouselCopySpecV1:
    return PodcastCarouselCopySpecV1.model_validate_json(path.read_text(encoding="utf-8"))


def _finished_rechecks(work: Path) -> int:
    n = 0
    while _recheck_output(work, n + 1).is_file():
        n += 1
    return n


def _last_seen(work: Path) -> dict[str, dict[str, Any]]:
    """每一張卡，出處審稿人最後看到的是什麼字。"""
    seen = {p.page_id: visible_copy(p) for p in _load_spec(work / REVIEWED_SPEC).pages}
    for n in range(1, _finished_rechecks(work) + 1):
        pack = json.loads(_recheck_input(work, n).read_text(encoding="utf-8"))
        seen.update({page["page_id"]: page for page in pack["pages"]})
    return seen


def _excerpt(transcript: TranscriptIndex, ids: list[str]) -> str:
    """引用的段落加上前後各兩段——判斷有沒有斷章取義要看上下文，不用整份逐字稿。"""
    wanted: set[int] = set()
    for block_id in ids:
        center = transcript.blocks.index(transcript.by_id[block_id])
        wanted.update(range(center - CONTEXT_BLOCKS, center + CONTEXT_BLOCKS + 1))
    return "\n\n".join(
        f"[{b.block_id} {format_time(b.t0)}–{format_time(b.t1)}] {b.speaker}：{b.text}"
        for i, b in enumerate(transcript.blocks)
        if i in wanted
    )


def track(work: Path, spec: PodcastCarouselCopySpecV1, transcript: TranscriptIndex) -> list[str]:
    """每次寫出 copy_spec 之後呼叫；回傳要給代理看的下一步（沒有就空的）。

    還沒有任何審稿：這一版就是審稿人要看的那一版。已經審過：找出改過的卡，寫成覆核包。
    """
    if not any((work / review_file(lens)).is_file() for lens in CAROUSEL_REQUIRED_REVIEWS):
        (work / REVIEWED_SPEC).write_text(
            spec.model_dump_json(indent=2) + "\n", encoding="utf-8", newline="\n"
        )
        return []
    seen = _last_seen(work)
    changed = [copy for copy in map(visible_copy, spec.pages) if seen.get(copy["page_id"]) != copy]
    n = _finished_rechecks(work) + 1
    if not changed:
        return []
    ids = list(dict.fromkeys(i for copy in changed for i in copy["evidence_ids"]))
    pack = _recheck_input(work, n)
    _write_json(pack, {"pages": changed, "transcript_excerpt": _excerpt(transcript, ids)})
    pages = "、".join(copy["page_id"] for copy in changed)
    return [f"改過、還沒覆核出處的卡：{pages}", f"覆核包：{pack}（結果寫到 recheck_{n}.json）"]


def _load_review(path: Path, lens: str, evidence_of: dict[str, list[str]]) -> PanelReview:
    """讀審稿人寫的檔並整理成固定格式寫回去：verdict 由有沒有意見決定，多的欄位拿掉，
    沒附段號的就用那張卡自己引用的段落。意見的內容一個字都不動。"""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        findings = []
        for item in raw.get("findings") or []:
            finding = {k: v for k, v in item.items() if k in _FINDING_FIELDS}
            if not finding.get("evidence_ids"):
                finding["evidence_ids"] = evidence_of.get(str(finding.get("page_id")), [])
            findings.append(finding)
        review = PanelReview.model_validate(
            {"lens": lens, "verdict": "revise" if findings else "pass", "findings": findings}
        )
    except (OSError, AttributeError, json.JSONDecodeError, ValidationError) as exc:
        raise ReviewIncomplete(f"{path.name} 讀不懂，請同一位審稿人重寫：{exc}") from exc
    path.write_text(review.model_dump_json(indent=2) + "\n", encoding="utf-8", newline="\n")
    return review


def _evidence_of(pages: list[dict[str, Any]]) -> dict[str, list[str]]:
    return {page["page_id"]: page["evidence_ids"] for page in pages}


def build_panel(
    work: Path, spec: PodcastCarouselCopySpecV1, transcript: TranscriptIndex
) -> PanelResult:
    """把審稿、決定、覆核組成 ``PanelResult``；還差什麼就一次列完（:class:`ReviewIncomplete`）。"""
    missing = [
        review_file(lens)
        for lens in CAROUSEL_REQUIRED_REVIEWS
        if not (work / review_file(lens)).is_file()
    ]
    if missing:
        raise ReviewIncomplete(f"還沒有審稿：{'、'.join(missing)}")

    reviewed = _load_spec(work / REVIEWED_SPEC)
    before = {page.page_id: visible_copy(page) for page in reviewed.pages}
    after = {page.page_id: visible_copy(page) for page in spec.pages}
    evidence_of = _evidence_of(list(before.values()))
    reviews = {
        lens: _load_review(work / review_file(lens), lens, evidence_of)
        for lens in CAROUSEL_REQUIRED_REVIEWS
    }
    try:
        decisions = (
            Decisions.model_validate_json((work / DECISIONS).read_text(encoding="utf-8"))
            if (work / DECISIONS).is_file()
            else Decisions()
        )
    except ValidationError as exc:
        raise ReviewIncomplete(f"{DECISIONS} 格式不對：{exc}") from exc
    verified, not_verified = verify_findings(reviews, spec=reviewed, transcript=transcript)

    problems: list[str] = []
    accepted = {item.finding_id: item.fix for item in decisions.accepted}
    rejected = {item.finding_id: item for item in decisions.rejected}
    known = {finding.finding_id: finding for finding in verified}
    evidence_ids = {finding.finding_id for finding in reviews["brand_evidence"].findings}
    final_rejected: list[RejectedFinding] = []
    for fid, finding in known.items():
        if fid in accepted:
            if (
                fid in evidence_ids
                and finding.severity != "low"
                and finding.page_id is not None
                and after.get(finding.page_id) == before[finding.page_id]
            ):
                problems.append(f"{fid} 採用了，但 {finding.page_id} 沒有改")
        elif fid in rejected:
            final_rejected.append(rejected[fid])
            if (
                fid in evidence_ids
                and finding.severity == "high"
                and not rejected[fid].editor_decision
            ):
                problems.append(f"{fid} 是高嚴重度出處問題，不能不採用")
        elif finding.severity == "low":
            final_rejected.append(RejectedFinding(finding_id=fid, reason=LOW_REASON))
        else:
            problems.append(f"{fid}（{finding.severity}）還沒決定採不採用")

    # 引用的原字串抄錯一個字，程式就不認那條；但出處的高、中問題只審一輪，不能這樣漏掉
    severity = {f.finding_id: f.severity for f in reviews["brand_evidence"].findings}
    for item in not_verified:
        if severity.get(item.finding_id, "low") != "low" and not (
            item.finding_id in accepted or item.finding_id in rejected
        ):
            problems.append(f"{item.finding_id}（{item.reason}）還是要決定採不採用")

    rechecks: list[EvidenceRecheck] = []
    for n in range(1, _finished_rechecks(work) + 1):
        pages = json.loads(_recheck_input(work, n).read_text(encoding="utf-8"))["pages"]
        review = _load_review(_recheck_output(work, n), "brand_evidence", _evidence_of(pages))
        ids = {finding.finding_id for finding in review.findings}
        turned_down = [rejected[fid] for fid in rejected if fid in ids]
        high = {f.finding_id for f in review.findings if f.severity == "high"}
        for item in turned_down:
            if item.finding_id in high and not item.editor_decision:
                problems.append(f"{item.finding_id} 是高嚴重度出處問題，不能不採用")
        try:
            rechecks.append(
                EvidenceRecheck(
                    page_ids=[page["page_id"] for page in pages],
                    review=review,
                    rejected=turned_down,
                )
            )
        except ValidationError as exc:
            raise ReviewIncomplete(f"recheck_{n}.json：{exc}") from exc

    seen = _last_seen(work)
    unchecked = [pid for pid, copy in after.items() if seen.get(pid) != copy]
    if unchecked:
        problems.append(f"改過、還沒覆核出處的卡：{'、'.join(unchecked)}")

    removed = [pid for pid in before if pid not in after]
    synthesis = PanelSynthesis(
        accepted_finding_ids=[fid for fid in known if fid in accepted],
        rejected=final_rejected,
        revision_instructions=[accepted[fid] for fid in known if fid in accepted],
        blockers=decisions.blockers,
    )
    draft = PanelResult.model_construct(rechecks=rechecks, removed_page_ids=removed)
    for finding in draft.open_evidence_findings():
        problems.append(
            f"{finding.finding_id}（{finding.severity}）{finding.page_id} 的出處問題還沒解："
            f"{finding.claim}"
        )
    if synthesis.accepted_finding_ids and not rechecks and not removed and not unchecked:
        problems.append("採用了意見，但沒有任何一張卡改過")
    if problems:
        raise ReviewIncomplete("還不能出圖：\n" + "\n".join(f"  {p}" for p in problems))

    try:
        panel = PanelResult(
            episode_id=spec.episode_id,
            revision=spec.revision,
            status="blocked" if synthesis.blockers else "converged",
            reviews=reviews,
            verified_findings=verified,
            verification_rejections=not_verified,
            synthesis=synthesis,
            rechecks=rechecks,
            removed_page_ids=removed,
        )
    except ValidationError as exc:
        raise ReviewIncomplete(str(exc)) from exc
    (work / PANEL).write_text(
        panel.model_dump_json(indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    return panel
