"""Tests for thousand_sunny.routers.bridge — memory CRUD + cost API."""

from __future__ import annotations

import importlib
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from shared import agent_memory, approval_queue, gutenberg_builder, state
from shared.schemas.approval import PublishWpPostV1
from shared.schemas.publishing import (
    BlockNodeV1,
    DraftComplianceV1,
    DraftV1,
    PublishComplianceGateV1,
)
from thousand_sunny.routers.bridge import AGENT_ROSTER


@pytest.fixture
def client(monkeypatch, tmp_path):
    """Bridge router with dev-mode auth (WEB_SECRET unset → check_key returns True)."""
    monkeypatch.delenv("WEB_PASSWORD", raising=False)
    monkeypatch.delenv("WEB_SECRET", raising=False)
    monkeypatch.setenv("DISABLE_ROBIN", "1")
    # `_default_user_id()` 先讀 SLACK_USER_ID_SHOSHO、再讀 NAKAMA_DEFAULT_USER_ID。
    # 桌機的 .env 有前者，於是 fixture 設的後者被蓋掉，這條測試在本機必紅、在 CI
    # （沒有 .env）必綠——最難查的那種 flake，而且會訓練人忽略本機紅燈。
    monkeypatch.delenv("SLACK_USER_ID_SHOSHO", raising=False)
    monkeypatch.setenv("NAKAMA_DEFAULT_USER_ID", "shosho")
    # Phase 9 doc_index uses NAKAMA_DOC_INDEX_DB_PATH for test isolation
    monkeypatch.setenv("NAKAMA_DOC_INDEX_DB_PATH", str(tmp_path / "doc_index.db"))

    import thousand_sunny.app as app_module
    import thousand_sunny.auth as auth_module
    import thousand_sunny.routers.bridge as bridge_module

    importlib.reload(auth_module)
    importlib.reload(bridge_module)
    importlib.reload(app_module)
    return TestClient(app_module.app)


@pytest.fixture
def seed_memories():
    """Insert three memories for nami + one for zoro."""
    agent_memory.add(
        agent="nami",
        user_id="shosho",
        type="preference",
        subject="work_hours",
        content="修修偏好早上深度工作",
    )
    agent_memory.add(
        agent="nami", user_id="shosho", type="fact", subject="location", content="修修在台灣"
    )
    agent_memory.add(
        agent="nami",
        user_id="shosho",
        type="decision",
        subject="project_choice",
        content="先做 Bridge UI",
    )
    agent_memory.add(
        agent="zoro",
        user_id="shosho",
        type="preference",
        subject="keyword_channel",
        content="偏好 YouTube 關鍵字",
    )


# ---------------------------------------------------------------------------
# HTML pages
# ---------------------------------------------------------------------------


def test_bridge_index_redirects_to_weekly(client):
    # #806: /bridge landing = weekly dashboard. The old hub index is retired —
    # every link it carried now lives in the chassis nav (Fleet / direct / Ops).
    r = client.get("/bridge", follow_redirects=False)
    assert r.status_code == 302
    assert r.headers["location"] == "/bridge/weekly"


def test_memory_page_renders_html(client):
    r = client.get("/bridge/memory")
    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]
    body = r.text
    assert "Bridge · Memory" in body
    assert "/bridge/api/memory" in body


def test_cost_page_renders_html(client):
    r = client.get("/bridge/cost")
    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]
    body = r.text
    assert "Bridge · Cost" in body
    assert "/bridge/api/cost" in body


def test_health_page_redirects_to_franky(client):
    # /bridge/health 301-redirects to /bridge/franky#health (ADR-029 §3 PR-3)
    r = client.get("/bridge/health", follow_redirects=False)
    assert r.status_code == 301
    assert r.headers["location"] == "/bridge/franky#health"


def test_health_section_empty_state_on_franky(client):
    # Franky page shows HEALTH section with empty-state when no heartbeats recorded
    r = client.get("/bridge/franky")
    assert r.status_code == 200
    body = r.text
    assert "NO HEARTBEATS RECORDED YET" in body
    assert 'id="health"' in body


def test_health_section_renders_recorded_heartbeats_on_franky(client):
    from shared import heartbeat

    heartbeat.record_success("nakama-backup")
    heartbeat.record_failure("flaky-cron", "ConnectionError: timed out")

    r = client.get("/bridge/franky")
    assert r.status_code == 200
    body = r.text
    assert "nakama-backup" in body
    assert "flaky-cron" in body
    # Failure row surfaces error text + consecutive_failures non-zero
    assert "ConnectionError" in body
    # Status chip rendered
    assert (
        "chip green" in body or "chip yellow" in body or "chip orange" in body or "chip red" in body
    )


def test_docs_page_renders_search_form_when_no_query(client):
    r = client.get("/bridge/docs")
    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]
    body = r.text
    assert "Bridge · Docs" in body
    # Help text shown when q is empty
    assert "Enter a query" in body
    # Search form present
    assert 'name="q"' in body


def test_docs_page_with_query_returns_results(client):
    """Query against the real repo's docs/ + memory/ — at least 1 hit for 'memory'."""
    r = client.get("/bridge/docs?q=memory")
    assert r.status_code == 200
    body = r.text
    # FTS5 highlight or "no matches" — both are valid; we just want no 500
    assert ("<mark>" in body) or ("No matches" in body)


# ── Phase 5C /bridge/logs ────────────────────────────────────────────────────


def test_logs_page_renders_form_when_empty(client):
    r = client.get("/bridge/logs")
    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]
    body = r.text
    assert "Bridge · Logs" in body
    assert 'name="q"' in body
    assert 'name="level"' in body
    assert 'name="logger"' in body
    assert 'name="since"' in body


def test_logs_page_with_query_does_not_500(client):
    """Empty index is OK; just want a clean 200 with no FTS5 syntax crash."""
    r = client.get("/bridge/logs?q=hello")
    assert r.status_code == 200
    body = r.text
    assert ("<mark>" in body) or ("No log records" in body) or ("Empty filters" in body)


def test_logs_page_relative_time_filter_does_not_500(client):
    r = client.get("/bridge/logs?since=24h ago&until=1h")
    assert r.status_code == 200


def test_logs_page_bad_fts5_syntax_soft_fails(client):
    """Unbalanced quote — FTS5 raises OperationalError; we soft-fail to empty list."""
    r = client.get('/bridge/logs?q="unbalanced')
    assert r.status_code == 200
    assert "No log records" in r.text or "Empty filters" in r.text


# ── chassis-nav v2 regression (ADR-029) ─────────────────────────────────────
# Validates the dual-axis nav: wordmark + Fleet▾ + PACKAGING + SEO + Ops▾.
# DRAFTS left the nav 2026-12-05 (修修: the queue sat empty); the route stays.
# Replaces the old flat-12-item canonical check (pre-ADR-029).
def _assert_canonical_chassis_nav(body: str, path: str, active_label: str | None) -> None:
    """Verify v2 nav entries present and active item highlighted correctly."""
    import re

    # Top-level direct links must be present
    for label, zh in [
        # packaging gate（ADR-054 S7）2026-07-30 補進 nav — 在此之前 gate 做好了
        # 卻沒有入口，修修只能記網址
        ("PACKAGING", "封面標題"),
        ("SEO", "優化"),
    ]:
        assert f'{label} <span class="zh">{zh}' in body, f"{path} missing top-level {label}"
    assert 'DRAFTS <span class="zh">' not in body, f"{path} nav still lists DRAFTS"

    # Fleet dropdown agents (8, no Sunny — ADR-029 §2)
    for label, zh in [
        ("ROBIN", "知識"),
        ("NAMI", "秘書"),
        ("ZORO", "偵察"),
        ("BROOK", "撰寫"),
        ("SANJI", "社群"),
        ("FRANKY", "系統"),
        ("USOPP", "發布"),
        ("CHOPPER", "顧問"),
    ]:
        assert f'{label} <span class="zh">{zh}' in body, f"{path} Fleet dropdown missing {label}"

    # Ops dropdown (4 items)
    for label, zh in [
        ("COST", "成本"),
        ("LOGS", "日誌"),
        ("MEMORY", "記憶"),
        ("DOCS", "文件搜尋"),
    ]:
        assert f'{label} <span class="zh">{zh}' in body, f"{path} Ops dropdown missing {label}"

    # Legacy items removed from nav
    assert "VAULT" not in re.findall(r">([A-Z]+)<", body), (
        f"{path} VAULT should not appear as a nav item"
    )
    assert "is-current" not in body, f"{path} still uses is-current taxonomy"

    # Active-state check
    if active_label is None:
        return  # page reachable by URL only — nothing in the nav to highlight
    if active_label == "BRIDGE":
        # Wordmark link is active — not a <label zh> pattern
        assert "chassis-wordmark" in body and 'aria-current="page"' in body, (
            f"{path} wordmark not active"
        )
    else:
        # Active item: <a ...>LABEL <span class="zh">
        pattern = rf'(<a [^>]*>){active_label} <span class="zh">'
        match = re.search(pattern, body)
        assert match, f"{path} no link matches {active_label}"
        active_tag = match.group(1)
        assert 'class="active"' in active_tag, (
            f"{path} active link missing class=active: {active_tag}"
        )
        assert 'aria-current="page"' in active_tag, (
            f"{path} active link missing aria-current=page: {active_tag}"
        )


@pytest.mark.parametrize(
    "path,active_label",
    [
        ("/bridge", "BRIDGE"),
        ("/bridge/drafts", None),
        ("/bridge/seo", "SEO"),
        ("/bridge/memory", "MEMORY"),
        ("/bridge/cost", "COST"),
        ("/bridge/franky", "FRANKY"),
        ("/bridge/health", "FRANKY"),  # nav_active='health' normalizes → 'franky' (ADR-029 §6)
        ("/bridge/docs", "DOCS"),
        ("/bridge/logs", "LOGS"),
        ("/bridge/podcast-pipeline", "PIPELINE"),
    ],
)
def test_chassis_nav_v2_dual_axis(client, path, active_label):
    r = client.get(path)
    assert r.status_code == 200
    _assert_canonical_chassis_nav(r.text, path, active_label)


def test_chassis_nav_on_draft_detail_page(client):
    """Draft detail (/bridge/drafts/{id}) shares the chassis with the list page."""
    qid = _enqueue_draft(slug="nav-test", op_id="op_a1b2c3d4")
    r = client.get(f"/bridge/drafts/{qid}")
    assert r.status_code == 200
    _assert_canonical_chassis_nav(r.text, f"/bridge/drafts/{qid}", None)


def test_list_agents_returns_distinct_agents(client, seed_memories):
    r = client.get("/bridge/api/memory/agents")
    assert r.status_code == 200
    body = r.json()
    assert set(body["agents"]) == {"nami", "zoro"}


def test_memory_list_filters_by_agent(client, seed_memories):
    r = client.get("/bridge/api/memory?agent=nami")
    assert r.status_code == 200
    body = r.json()
    assert body["agent"] == "nami"
    assert body["user_id"] == "shosho"
    assert len(body["memories"]) == 3
    assert {m["subject"] for m in body["memories"]} == {"work_hours", "location", "project_choice"}


def test_memory_list_empty_for_unknown_agent(client, seed_memories):
    r = client.get("/bridge/api/memory?agent=robin")
    assert r.status_code == 200
    assert r.json()["memories"] == []


def test_memory_patch_content_only(client, seed_memories):
    target = agent_memory.list_all(agent="nami", user_id="shosho")[0]
    r = client.patch(
        f"/bridge/api/memory/{target.id}",
        json={"content": "改過的內容"},
    )
    assert r.status_code == 200
    assert r.json()["content"] == "改過的內容"
    # Untouched fields preserved
    assert r.json()["type"] == target.type
    assert r.json()["subject"] == target.subject


def test_memory_patch_type_and_confidence(client, seed_memories):
    target = agent_memory.list_all(agent="nami", user_id="shosho")[0]
    r = client.patch(
        f"/bridge/api/memory/{target.id}",
        json={"type": "fact", "confidence": 0.5},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["type"] == "fact"
    assert body["confidence"] == 0.5


def test_memory_patch_rejects_bad_confidence(client, seed_memories):
    target = agent_memory.list_all(agent="nami", user_id="shosho")[0]
    r = client.patch(
        f"/bridge/api/memory/{target.id}",
        json={"confidence": 1.5},
    )
    assert r.status_code == 422  # Pydantic validation


def test_memory_patch_404_on_unknown_id(client, seed_memories):
    r = client.patch("/bridge/api/memory/99999", json={"content": "x"})
    assert r.status_code == 404


def test_memory_delete(client, seed_memories):
    target = agent_memory.list_all(agent="nami", user_id="shosho")[0]
    r = client.delete(f"/bridge/api/memory/{target.id}")
    assert r.status_code == 200
    assert r.json()["ok"] is True

    remaining = agent_memory.list_all(agent="nami", user_id="shosho")
    assert target.id not in {m.id for m in remaining}


def test_memory_delete_404_on_unknown_id(client, seed_memories):
    r = client.delete("/bridge/api/memory/99999")
    assert r.status_code == 404


# ---------------------------------------------------------------------------
# Cost endpoint
# ---------------------------------------------------------------------------


def _seed_api_calls():
    state.record_api_call(
        agent="nami",
        model="claude-sonnet-4-6",
        input_tokens=1000,
        output_tokens=500,
        cache_read_tokens=200,
        cache_write_tokens=100,
    )
    state.record_api_call(
        agent="nami",
        model="claude-haiku-4-5",
        input_tokens=500,
        output_tokens=100,
    )
    state.record_api_call(
        agent="zoro",
        model="claude-sonnet-4-6",
        input_tokens=2000,
        output_tokens=1000,
    )


def test_cost_overview_7d_summary_shape(client):
    _seed_api_calls()
    r = client.get("/bridge/api/cost?range=7d")
    assert r.status_code == 200
    body = r.json()

    assert body["range"] == "7d"
    assert body["days"] == 7
    assert body["bucket"] == "day"
    assert body["agent_filter"] is None

    summary = {(row["agent"], row["model"]): row for row in body["summary"]}
    assert ("nami", "claude-sonnet-4-6") in summary
    assert ("nami", "claude-haiku-4-5") in summary
    assert ("zoro", "claude-sonnet-4-6") in summary

    nami_sonnet = summary[("nami", "claude-sonnet-4-6")]
    assert nami_sonnet["input_tokens"] == 1000
    assert nami_sonnet["output_tokens"] == 500
    assert nami_sonnet["cache_read_tokens"] == 200
    assert nami_sonnet["cache_write_tokens"] == 100
    # (1000*3 + 500*15 + 200*0.30 + 100*3.75) / 1e6 = 10935 / 1e6 = 0.010935
    assert nami_sonnet["cost_usd"] == pytest.approx(0.010935, abs=1e-6)


def test_cost_overview_filters_by_agent(client):
    _seed_api_calls()
    r = client.get("/bridge/api/cost?range=7d&agent=nami")
    assert r.status_code == 200
    body = r.json()
    assert body["agent_filter"] == "nami"
    agents_in_summary = {row["agent"] for row in body["summary"]}
    assert agents_in_summary == {"nami"}


def test_cost_overview_24h_uses_hour_bucket(client):
    _seed_api_calls()
    r = client.get("/bridge/api/cost?range=24h")
    assert r.status_code == 200
    body = r.json()
    assert body["bucket"] == "hour"
    # Each bucket should look like 'YYYY-MM-DDTHH:00'
    for row in body["timeseries"]:
        assert len(row["bucket"]) == 16
        assert row["bucket"][13:] == ":00"


def test_cost_overview_rejects_unknown_range(client):
    r = client.get("/bridge/api/cost?range=1y")
    assert r.status_code == 400


def test_cost_overview_empty_when_no_calls(client):
    r = client.get("/bridge/api/cost?range=7d")
    assert r.status_code == 200
    body = r.json()
    assert body["summary"] == []
    assert body["timeseries"] == []
    assert body["total_cost_usd"] == 0.0


def test_cost_overview_pricing_map_includes_seen_models(client):
    _seed_api_calls()
    r = client.get("/bridge/api/cost?range=7d")
    body = r.json()
    assert set(body["pricing"].keys()) == {"claude-sonnet-4-6", "claude-haiku-4-5"}
    assert body["pricing"]["claude-sonnet-4-6"]["input_usd_per_mtok"] == 3.0


# ---------------------------------------------------------------------------
# Drafts pages — read-only HITL approval queue UI
# ---------------------------------------------------------------------------


def _make_draft(slug: str = "test-article", op_id: str = "op_12345678") -> DraftV1:
    ast = [BlockNodeV1(block_type="paragraph", content=f"Body for {slug}")]
    return DraftV1(
        draft_id=f"draft_20260425T210000_{op_id[-6:]}",
        created_at=datetime.now(timezone.utc),
        agent="brook",
        operation_id=op_id,
        title=f"Title for {slug}",
        slug_candidates=[slug],
        content=gutenberg_builder.build(ast),
        excerpt="An excerpt of at least twenty characters present here.",
        primary_category="blog",
        focus_keyword=slug,
        meta_description=(
            "A meta description that is at least fifty chars long to pass validator."
        ),
        compliance=DraftComplianceV1(
            schema_version=1,
            claims_no_therapeutic_effect=True,
            has_disclaimer=False,
        ),
        style_profile_id="blog@0.1.0",
    )


def _enqueue_draft(
    *,
    slug: str = "test-article",
    op_id: str = "op_12345678",
    compliance_flag: bool = False,
    ack: bool = False,
    initial_status: str = "pending",
) -> int:
    payload = PublishWpPostV1(
        action_type="publish_post",
        target_site="wp_shosho",
        draft=_make_draft(slug=slug, op_id=op_id),
        compliance_flags=PublishComplianceGateV1(medical_claim=compliance_flag),
        reviewer_compliance_ack=ack,
    )
    return approval_queue.enqueue(
        source_agent="brook",
        payload_model=payload,
        operation_id=op_id,
        initial_status=initial_status,
    )


# ── Drafts list page ────────────────────────────────────────────────────────


def test_drafts_page_renders_when_empty(client):
    r = client.get("/bridge/drafts")
    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]
    body = r.text
    assert "Bridge · Drafts" in body
    # Empty state copy is intentional, not "No drafts found"
    assert "沒有草稿等你" in body
    assert "list_by_status" in body  # keeps the empty hint pointing reviewers somewhere useful


def test_drafts_page_lists_pending_row(client):
    qid = _enqueue_draft(slug="my-article", op_id="op_aaaa1111")
    r = client.get("/bridge/drafts")
    assert r.status_code == 200
    body = r.text
    assert f"DR-{qid:04d}" in body
    assert "Title for my-article"[:40] in body
    assert "wp_shosho" in body
    assert ">PENDING<" in body
    assert "op_aaaa1111" in body


def test_drafts_page_separates_pending_and_in_review(client):
    pending_id = _enqueue_draft(slug="pending-one", op_id="op_eee11111")
    in_review_id = _enqueue_draft(
        slug="review-one", op_id="op_eee22222", initial_status="in_review"
    )
    r = client.get("/bridge/drafts")
    assert r.status_code == 200
    body = r.text
    assert f"DR-{pending_id:04d}" in body
    assert f"DR-{in_review_id:04d}" in body
    assert ">IN REVIEW<" in body
    assert ">PENDING<" in body


def test_drafts_page_marks_compliance_flag_without_ack(client):
    _enqueue_draft(slug="flagged-one", op_id="op_fff33333", compliance_flag=True, ack=False)
    r = client.get("/bridge/drafts")
    assert "compliance ack required" in r.text


def test_drafts_page_handles_corrupt_payload(client):
    # Insert a row with deliberately broken payload JSON to verify the
    # parse-fail path renders without crashing the whole list.
    qid = _enqueue_draft(slug="broken", op_id="op_bad44444")
    conn = state._get_conn()
    conn.execute(
        "UPDATE approval_queue SET payload = ? WHERE id = ?",
        ("{this is not valid json", qid),
    )
    conn.commit()

    r = client.get("/bridge/drafts")
    assert r.status_code == 200
    body = r.text
    assert ">BROKEN<" in body
    assert "payload parse failed" in body


# ── Drafts detail page ──────────────────────────────────────────────────────


def test_drafts_detail_renders_for_existing_id(client):
    qid = _enqueue_draft(slug="detail-one", op_id="op_dee55555")
    r = client.get(f"/bridge/drafts/{qid}")
    assert r.status_code == 200
    body = r.text
    assert f"DR-{qid:04d}" in body
    assert "Title for detail-one" in body
    assert "publish_post" in body
    assert "wp_shosho" in body
    # Mutation buttons (Phase 2): forms post to the new endpoints, no `disabled` stub
    assert "APPROVE" in body
    assert "REJECT" in body
    assert "EDIT PAYLOAD" in body
    assert f'action="/bridge/drafts/{qid}/approve"' in body
    assert "Phase 2 待實作" not in body


def test_drafts_detail_404_on_unknown_id(client):
    r = client.get("/bridge/drafts/99999")
    assert r.status_code == 404


def test_drafts_detail_renders_compliance_warning(client):
    qid = _enqueue_draft(slug="warn-one", op_id="op_eee66666", compliance_flag=True, ack=False)
    r = client.get(f"/bridge/drafts/{qid}")
    assert r.status_code == 200
    assert "COMPLIANCE" in r.text
    assert "reviewer_compliance_ack" in r.text


def test_drafts_detail_handles_corrupt_payload(client):
    qid = _enqueue_draft(slug="bad-detail", op_id="op_bad77777")
    conn = state._get_conn()
    conn.execute(
        "UPDATE approval_queue SET payload = ? WHERE id = ?",
        ("{not json", qid),
    )
    conn.commit()

    r = client.get(f"/bridge/drafts/{qid}")
    assert r.status_code == 200
    body = r.text
    assert "PARSE ERROR" in body
    assert "manual triage" in body


# ── Hub badge / nav wiring ──────────────────────────────────────────────────
# (The hub index page was retired in #806 — /bridge now redirects to the weekly
# dashboard; the drafts pending count lives on /bridge/drafts. The former
# hub-badge tests are dropped with it; the DRAFTS nav link is covered by the
# chassis nav. See test_bridge_index_redirects_to_weekly above.)


def test_drafts_page_shows_truncate_banner_above_list_limit(client):
    # Seed 51 pending rows; list_by_status caps at 50, count_by_status returns 51
    for i in range(51):
        _enqueue_draft(slug=f"trunc-{i}", op_id=f"op_eeee{i:04d}")
    r = client.get("/bridge/drafts")
    assert r.status_code == 200
    body = r.text
    # Header stat is the *true* count (not the capped row count)
    assert "pending" in body
    assert ">51<" in body
    # Banner appears explaining truncation
    assert "顯示前" in body
    assert "每組上限" in body


def test_drafts_page_no_truncate_banner_when_under_limit(client):
    _enqueue_draft(slug="under-1", op_id="op_ffff0001")
    r = client.get("/bridge/drafts")
    assert r.status_code == 200
    body = r.text
    # No truncate banner copy
    assert "顯示前" not in body
    assert "每組上限" not in body


# ---------------------------------------------------------------------------
# Drafts mutation endpoints (Phase 2)
# ---------------------------------------------------------------------------


def _drive_to_failed(qid: int) -> None:
    """approve → claim → mark_failed, leaving row in 'failed' status.

    _enqueue_draft() creates rows in 'pending', so approve must use
    from_status='pending' (the helper's default targets 'in_review')."""
    approval_queue.approve(qid, reviewer="shosho", from_status="pending")
    approval_queue.claim_approved_drafts(worker_id="usopp-1", source_agent="brook", batch=5)
    approval_queue.mark_failed(qid, "WP 500 error")


# ── /approve ───────────────────────────────────────────────────────────────


def test_draft_approve_pending_redirects_and_marks_approved(client):
    qid = _enqueue_draft(slug="ap-1", op_id="op_b0010001")
    r = client.post(f"/bridge/drafts/{qid}/approve", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/bridge/drafts"
    row = approval_queue.get_by_id(qid)
    assert row["status"] == "approved"
    assert row["reviewer"] == "shosho"


def test_draft_approve_in_review_also_works(client):
    qid = _enqueue_draft(slug="ap-2", op_id="op_b0010002", initial_status="in_review")
    r = client.post(f"/bridge/drafts/{qid}/approve", follow_redirects=False)
    assert r.status_code == 303
    assert approval_queue.get_by_id(qid)["status"] == "approved"


def test_draft_approve_404_on_unknown_id(client):
    r = client.post("/bridge/drafts/99999/approve", follow_redirects=False)
    assert r.status_code == 404


def test_draft_approve_409_when_status_not_reviewable(client):
    qid = _enqueue_draft(slug="ap-3", op_id="op_b0010003")
    approval_queue.approve(qid, reviewer="shosho", from_status="pending")
    # Now in 'approved' — second approve must fail with 409
    r = client.post(f"/bridge/drafts/{qid}/approve", follow_redirects=False)
    assert r.status_code == 409
    assert "approved" in r.json()["detail"]


# ── /reject ────────────────────────────────────────────────────────────────


def test_draft_reject_records_reason_and_redirects(client):
    qid = _enqueue_draft(slug="rj-1", op_id="op_b0020001")
    r = client.post(
        f"/bridge/drafts/{qid}/reject",
        data={"reason": "off-brand"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert r.headers["location"] == "/bridge/drafts"
    row = approval_queue.get_by_id(qid)
    assert row["status"] == "rejected"
    assert row["review_note"] == "off-brand"
    assert row["reviewer"] == "shosho"


def test_draft_reject_requires_reason(client):
    qid = _enqueue_draft(slug="rj-2", op_id="op_b0020002")
    r = client.post(f"/bridge/drafts/{qid}/reject", data={}, follow_redirects=False)
    assert r.status_code == 422
    # Row untouched
    assert approval_queue.get_by_id(qid)["status"] == "pending"


def test_draft_reject_409_when_status_not_reviewable(client):
    qid = _enqueue_draft(slug="rj-3", op_id="op_b0020003")
    approval_queue.approve(qid, reviewer="shosho", from_status="pending")
    r = client.post(
        f"/bridge/drafts/{qid}/reject",
        data={"reason": "too late"},
        follow_redirects=False,
    )
    assert r.status_code == 409


# ── /edit ──────────────────────────────────────────────────────────────────


def test_draft_edit_overwrites_payload_preserving_status(client):
    qid = _enqueue_draft(slug="ed-original", op_id="op_b0030001")
    new_payload = PublishWpPostV1(
        action_type="publish_post",
        target_site="wp_shosho",
        draft=_make_draft(slug="ed-rewritten", op_id="op_b0030001"),
        compliance_flags=PublishComplianceGateV1(),
        reviewer_compliance_ack=False,
    )
    r = client.post(
        f"/bridge/drafts/{qid}/edit",
        data={"payload": new_payload.model_dump_json()},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert r.headers["location"] == f"/bridge/drafts/{qid}"
    row = approval_queue.get_by_id(qid)
    assert row["status"] == "pending"  # status preserved
    assert "ed-rewritten" in row["title_snippet"]


def test_draft_edit_400_on_invalid_json(client):
    qid = _enqueue_draft(slug="ed-bad", op_id="op_b0030002")
    r = client.post(
        f"/bridge/drafts/{qid}/edit",
        data={"payload": "{not valid json"},
        follow_redirects=False,
    )
    assert r.status_code == 400
    assert "JSONDecodeError" in r.json()["detail"]
    # Row untouched
    assert "ed-bad" in approval_queue.get_by_id(qid)["title_snippet"]


def test_draft_edit_400_on_schema_validation_failure(client):
    qid = _enqueue_draft(slug="ed-schema", op_id="op_b0030003")
    r = client.post(
        f"/bridge/drafts/{qid}/edit",
        data={"payload": '{"action_type":"publish_post"}'},  # missing required fields
        follow_redirects=False,
    )
    assert r.status_code == 400
    assert "ValidationError" in r.json()["detail"]


def test_draft_edit_422_on_payload_above_max_length(client):
    """Form field max_length guards against accidental paste of huge artifacts —
    FastAPI returns 422 (validation error) before the route body runs."""
    qid = _enqueue_draft(slug="ed-too-big", op_id="op_b0030004")
    huge = "x" * 200_001  # 1 byte over 200 KB cap
    r = client.post(
        f"/bridge/drafts/{qid}/edit",
        data={"payload": huge},
        follow_redirects=False,
    )
    assert r.status_code == 422
    # Row untouched
    assert "ed-too-big" in approval_queue.get_by_id(qid)["title_snippet"]


# ── /requeue ───────────────────────────────────────────────────────────────


def test_draft_requeue_failed_to_pending_clears_metadata(client):
    qid = _enqueue_draft(slug="rq-1", op_id="op_b0040001")
    _drive_to_failed(qid)
    assert approval_queue.get_by_id(qid)["status"] == "failed"

    r = client.post(f"/bridge/drafts/{qid}/requeue", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/bridge/drafts"
    row = approval_queue.get_by_id(qid)
    assert row["status"] == "pending"
    assert row["retry_count"] == 0
    assert row["error_log"] is None


def test_draft_requeue_409_when_not_failed(client):
    qid = _enqueue_draft(slug="rq-2", op_id="op_b0040002")
    r = client.post(f"/bridge/drafts/{qid}/requeue", follow_redirects=False)
    assert r.status_code == 409
    assert "failed" in r.json()["detail"]


# ── Detail page UI: button enable + error_log + status chips ───────────────


def test_drafts_detail_buttons_enabled_for_pending(client):
    qid = _enqueue_draft(slug="ui-1", op_id="op_b0050001")
    r = client.get(f"/bridge/drafts/{qid}")
    body = r.text
    # Approve / reject / edit forms target the new endpoints
    assert f'action="/bridge/drafts/{qid}/approve"' in body
    assert "showModal" in body  # reject + edit modals
    # Disabled stub note from Phase 1 must be gone
    assert "Phase 2 待實作" not in body


def test_drafts_detail_shows_requeue_for_failed_status(client):
    qid = _enqueue_draft(slug="ui-2", op_id="op_b0050002")
    _drive_to_failed(qid)
    r = client.get(f"/bridge/drafts/{qid}")
    body = r.text
    assert f'action="/bridge/drafts/{qid}/requeue"' in body
    assert "REQUEUE" in body
    # Error log box visible
    assert "ERROR LOG" in body
    assert "WP 500 error" in body
    # Approve/reject/edit must NOT show for failed status
    assert f'action="/bridge/drafts/{qid}/approve"' not in body


# ── /api/agents ─────────────────────────────────────────────────────────────


def test_api_agents_returns_full_roster_with_state_derivation(client, monkeypatch):
    """`/bridge/api/agents` 回傳 9 個 agent + 三條 state path（online / idle / hold / offline）"""
    fake_today = [
        {
            "agent": "robin",
            "model": "claude-sonnet-4-6",
            "calls": 5,
            "input_tokens": 1000,
            "output_tokens": 500,
            "cache_read_tokens": 200,
            "cache_write_tokens": 100,
        },
        {
            "agent": "robin",  # 同 agent 跨 model 要 sum
            "model": "claude-haiku-4-5",
            "calls": 3,
            "input_tokens": 600,
            "output_tokens": 300,
            "cache_read_tokens": 0,
            "cache_write_tokens": 0,
        },
    ]

    import shared.state as state_module

    def fake_get_cost_summary(agent: str | None = None, days: int = 7) -> list[dict]:
        return fake_today

    monkeypatch.setattr(state_module, "get_cost_summary", fake_get_cost_summary)

    r = client.get("/bridge/api/agents")
    assert r.status_code == 200
    payload = r.json()
    assert "agents" in payload
    agents = {a["key"]: a for a in payload["agents"]}

    # 全 roster 都到（依 AGENT_ROSTER 的真實內容，不硬寫 9 個）
    assert set(agents.keys()) == {a["key"] for a in AGENT_ROSTER}

    # robin: 有 today usage → online；input+output 跨 model 累加
    assert agents["robin"]["state"] == "online"
    assert agents["robin"]["runs_today"] == 8  # 5+3
    assert agents["robin"]["tok_today"] == 2400  # (1000+600)+(500+300)
    assert agents["robin"]["cost_today"] > 0

    # nami: default_state="online" 但無 today usage → idle
    assert agents["nami"]["state"] == "idle"
    assert agents["nami"]["runs_today"] == 0
    assert agents["nami"]["tok_today"] == 0

    # usopp: default_state="hold" → 永遠 hold（即使無 usage）
    assert agents["usopp"]["state"] == "hold"

    # chopper: default_state="offline" → 永遠 offline
    assert agents["chopper"]["state"] == "offline"

    # 結構完整：每個 agent 必含 9 欄
    for a in payload["agents"]:
        assert set(a.keys()) == {
            "code",
            "key",
            "role",
            "en",
            "model",
            "state",
            "tok_today",
            "runs_today",
            "cost_today",
        }


def test_api_agents_handles_none_token_fields(client, monkeypatch):
    """get_cost_summary 回傳 None 欄位（SQLite SUM(NULL) 情境）— 不能炸"""
    fake_today = [
        {
            "agent": "brook",
            "model": "claude-opus-4-7",
            "calls": None,
            "input_tokens": None,
            "output_tokens": None,
            "cache_read_tokens": None,
            "cache_write_tokens": None,
        },
    ]

    import shared.state as state_module

    def fake_get_cost_summary(agent: str | None = None, days: int = 7) -> list[dict]:
        return fake_today

    monkeypatch.setattr(state_module, "get_cost_summary", fake_get_cost_summary)

    r = client.get("/bridge/api/agents")
    assert r.status_code == 200
    agents = {a["key"]: a for a in r.json()["agents"]}
    # calls=None → runs_today=0 → idle
    assert agents["brook"]["state"] == "idle"
    assert agents["brook"]["runs_today"] == 0
    assert agents["brook"]["tok_today"] == 0
    assert agents["brook"]["cost_today"] == 0


def test_build_endpoint_reports_running_version_and_staleness(client):
    """chassis header 每頁都 fetch 這個端點，所以它壞掉等於全站 header 壞掉。"""
    payload = client.get("/bridge/build").json()

    assert set(payload) >= {
        "commit",
        "commit_short",
        "branch",
        "current_commit",
        "stale",
        "known",
        "started_at",
        "uptime_seconds",
    }
    assert isinstance(payload["stale"], bool)
    assert isinstance(payload["known"], bool)
    assert payload["uptime_seconds"] >= 0
    # 不含祕密：這支是給 header 用的診斷資訊，不該回傳路徑或設定值。
    assert "path" not in payload
    assert "token" not in repr(payload).lower()
