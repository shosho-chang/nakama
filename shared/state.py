"""SQLite 狀態管理：追蹤已處理檔案、agent 執行紀錄、記憶搜尋。"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from shared.config import get_db_path

_conn: Optional[sqlite3.Connection] = None


def _get_conn() -> sqlite3.Connection:
    global _conn
    if _conn is None:
        db_path = get_db_path()
        db_path.parent.mkdir(parents=True, exist_ok=True)
        # cached_statements=0 —— 這條連線整個 process 共用（check_same_thread=False），
        # 而 Python 的 sqlite3 會依 SQL 字串快取預備好的 statement。兩個執行緒同時執行
        # 同一句 SQL（例如 get_book 的 SELECT）會拿到「同一個」statement，bind／step／
        # 讀欄位互相穿插：查得到的列變成查不到、欄位讀成 None、或丟 InterfaceError
        # ("bad parameter or other API misuse")。SQLite 的 serialized 模式
        # （sqlite3.threadsafety == 3）保護的是單一 C API 呼叫，不是一個 statement 從
        # bind 到讀完的整段使用。關掉快取後每次 execute 各自 prepare，執行緒之間就沒有
        # 共用的 statement。代價是每次查詢多一次 prepare：單執行緒實測每次約多 2–3 微秒。
        # 事件迴圈之外確實有別的執行緒在用這條連線：同步的路由函式、asyncio.to_thread、
        # BackgroundTasks 都跑在執行緒池。回歸測試：tests/shared/test_state_thread_safety.py。
        _conn = sqlite3.connect(str(db_path), check_same_thread=False, cached_statements=0)
        _conn.row_factory = sqlite3.Row
        _conn.execute("PRAGMA journal_mode=WAL")
        _conn.execute("PRAGMA synchronous=NORMAL")
        _conn.execute("PRAGMA busy_timeout=30000")
        _conn.execute("PRAGMA foreign_keys=ON")
        _init_tables(_conn)
    return _conn


def _init_tables(conn: sqlite3.Connection) -> None:
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS files_processed (
            file_path   TEXT PRIMARY KEY,
            file_hash   TEXT NOT NULL,
            agent       TEXT NOT NULL,
            processed_at TEXT NOT NULL,
            status      TEXT NOT NULL DEFAULT 'done'
        );

        CREATE TABLE IF NOT EXISTS agent_runs (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            agent       TEXT NOT NULL,
            started_at  TEXT NOT NULL,
            finished_at TEXT,
            status      TEXT NOT NULL DEFAULT 'running',
            summary     TEXT,
            input_tokens  INTEGER NOT NULL DEFAULT 0,
            output_tokens INTEGER NOT NULL DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS api_calls (
            id                  INTEGER PRIMARY KEY AUTOINCREMENT,
            agent               TEXT NOT NULL,
            run_id              INTEGER,
            model               TEXT NOT NULL,
            input_tokens        INTEGER NOT NULL,
            output_tokens       INTEGER NOT NULL,
            cache_read_tokens   INTEGER NOT NULL DEFAULT 0,
            cache_write_tokens  INTEGER NOT NULL DEFAULT 0,
            latency_ms          INTEGER NOT NULL DEFAULT 0,
            -- ADR-026 三 col：requested 是 router 解析出的 policy，actual 是
            -- 實際 dispatch 的 path（softlink/hard-lock fallback 後可能不同），
            -- fallback_reason 是 enum string（NO_OAUTH_TOKEN / PROVIDER_NOT_SUPPORTED
            -- / CLI_BINARY_NOT_FOUND / CLI_SUBPROCESS_ERROR / CLI_AUTH_EXPIRED
            -- / TOOL_USE_NOT_SUPPORTED_VIA_CLI）。三欄都 nullable 支援 migration 期間
            -- 既有 caller 沒寫。
            auth_requested      TEXT,
            auth_actual         TEXT,
            fallback_reason     TEXT,
            called_at           TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_api_calls_agent_time
            ON api_calls(agent, called_at);
        CREATE INDEX IF NOT EXISTS idx_api_calls_time
            ON api_calls(called_at);

        CREATE TABLE IF NOT EXISTS scout_seen (
            source      TEXT NOT NULL,
            item_id     TEXT NOT NULL,
            url         TEXT,
            first_seen  TEXT NOT NULL,
            PRIMARY KEY (source, item_id)
        );

        CREATE TABLE IF NOT EXISTS community_alerts (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            post_id     TEXT,
            alert_type  TEXT NOT NULL,
            severity    TEXT NOT NULL DEFAULT 'info',
            created_at  TEXT NOT NULL,
            resolved    INTEGER NOT NULL DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS files_read (
            file_path   TEXT NOT NULL PRIMARY KEY,
            read_at     TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS agent_events (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            source      TEXT NOT NULL,
            event_type  TEXT NOT NULL,
            payload     TEXT NOT NULL DEFAULT '{}',
            created_at  TEXT NOT NULL,
            consumed_by TEXT,
            consumed_at TEXT
        );

        CREATE TABLE IF NOT EXISTS event_consumptions (
            event_id    INTEGER NOT NULL,
            consumer    TEXT NOT NULL,
            consumed_at TEXT NOT NULL,
            PRIMARY KEY (event_id, consumer),
            FOREIGN KEY (event_id) REFERENCES agent_events(id)
        );

        -- ADR-002 Tier 3: 記憶搜尋層
        CREATE TABLE IF NOT EXISTS memories (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            agent       TEXT NOT NULL,
            type        TEXT NOT NULL,
            title       TEXT NOT NULL,
            content     TEXT NOT NULL,
            tags        TEXT NOT NULL DEFAULT '[]',
            confidence  TEXT NOT NULL DEFAULT 'medium',
            source      TEXT,
            created_at  TEXT NOT NULL,
            updated_at  TEXT NOT NULL,
            expires_at  TEXT
        );

        CREATE INDEX IF NOT EXISTS idx_memories_agent ON memories(agent);
        CREATE INDEX IF NOT EXISTS idx_memories_type ON memories(type);

        -- ADR-006: HITL approval queue（Brook / Usopp / Chopper / Sanji 共用）
        -- Status FSM SoT 在 shared/approval_queue.ALLOWED_TRANSITIONS；
        -- CHECK 列表必與 ALL_STATUSES 相等，由 FSM 測試斷言
        CREATE TABLE IF NOT EXISTS approval_queue (
            id                      INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at              TEXT NOT NULL
                                    DEFAULT (strftime('%Y-%m-%dT%H:%M:%S+00:00', 'now')),
            updated_at              TEXT NOT NULL
                                    DEFAULT (strftime('%Y-%m-%dT%H:%M:%S+00:00', 'now')),

            source_agent            TEXT NOT NULL,
            target_platform         TEXT NOT NULL,
            target_site             TEXT,
            action_type             TEXT NOT NULL,
            priority                INTEGER NOT NULL DEFAULT 50 CHECK (priority BETWEEN 0 AND 100),

            payload_version         INTEGER NOT NULL,
            payload                 TEXT NOT NULL,
            title_snippet           TEXT NOT NULL,
            diff_target_id          TEXT,

            status                  TEXT NOT NULL
                                    CHECK (status IN ('pending','in_review','approved','rejected',
                                                      'claimed','published','failed','archived')),

            reviewer                TEXT,
            review_note             TEXT,
            reviewed_at             TEXT,

            -- ADR-005b §10 compliance gate
            reviewer_compliance_ack INTEGER NOT NULL DEFAULT 0,

            worker_id               TEXT,
            claimed_at              TEXT,
            published_at            TEXT,
            execution_result        TEXT,
            retry_count             INTEGER NOT NULL DEFAULT 0,
            error_log               TEXT,

            operation_id            TEXT NOT NULL,
            cost_usd_compose        REAL
        );

        CREATE INDEX IF NOT EXISTS idx_queue_status_priority
            ON approval_queue(status, priority DESC, created_at ASC);
        CREATE INDEX IF NOT EXISTS idx_queue_agent_status
            ON approval_queue(source_agent, status);
        CREATE INDEX IF NOT EXISTS idx_queue_operation
            ON approval_queue(operation_id);

        -- ADR-005b §1 / §2 / §10 Usopp publish_jobs state machine
        -- (canonical DDL: migrations/002_publish_jobs.sql)
        CREATE TABLE IF NOT EXISTS publish_jobs (
            id                  INTEGER PRIMARY KEY AUTOINCREMENT,
            draft_id            TEXT    NOT NULL UNIQUE,
            approval_queue_id   INTEGER NOT NULL,
            operation_id        TEXT    NOT NULL,
            state               TEXT    NOT NULL
                                CHECK (state IN ('claimed', 'media_ready', 'post_draft',
                                                 'seo_ready', 'validated', 'published',
                                                 'cache_purged', 'done', 'failed')),
            state_updated_at    TEXT    NOT NULL,
            featured_media_id   INTEGER,
            post_id             INTEGER,
            permalink           TEXT,
            seo_status          TEXT
                                CHECK (seo_status IS NULL OR
                                       seo_status IN ('written', 'fallback_meta', 'skipped')),
            cache_purged        INTEGER NOT NULL DEFAULT 0,
            compliance_flags    TEXT,
            claimed_at          TEXT    NOT NULL,
            completed_at        TEXT,
            failure_reason      TEXT,
            retry_count         INTEGER NOT NULL DEFAULT 0
        );

        CREATE INDEX IF NOT EXISTS idx_publish_jobs_state
            ON publish_jobs(state, state_updated_at);
        CREATE INDEX IF NOT EXISTS idx_publish_jobs_approval_queue
            ON publish_jobs(approval_queue_id);
        CREATE INDEX IF NOT EXISTS idx_publish_jobs_operation
            ON publish_jobs(operation_id);

        -- ADR-007 §4 Franky monitoring（canonical DDL: migrations/003_franky_tables.sql）
        -- Slice 1 scope: alert_state + health_probe_state.
        -- cron_runs / vps_metrics / r2_backup_checks deferred to Slice 2/3.
        CREATE TABLE IF NOT EXISTS alert_state (
            dedup_key       TEXT PRIMARY KEY,
            rule_id         TEXT NOT NULL,
            last_fired_at   TEXT NOT NULL,
            suppress_until  TEXT NOT NULL,
            state           TEXT NOT NULL CHECK (state IN ('firing', 'resolved')),
            last_message    TEXT NOT NULL,
            fire_count      INTEGER NOT NULL DEFAULT 1
        );

        CREATE INDEX IF NOT EXISTS idx_alert_state_suppress
            ON alert_state(suppress_until);
        CREATE INDEX IF NOT EXISTS idx_alert_state_rule
            ON alert_state(rule_id, last_fired_at DESC);

        CREATE TABLE IF NOT EXISTS health_probe_state (
            target              TEXT PRIMARY KEY,
            consecutive_fails   INTEGER NOT NULL DEFAULT 0,
            last_check_at       TEXT NOT NULL,
            last_status         TEXT NOT NULL CHECK (last_status IN ('ok', 'fail')),
            last_error          TEXT
        );

        CREATE INDEX IF NOT EXISTS idx_health_probe_status
            ON health_probe_state(last_status, last_check_at DESC);

        -- ADR-007 §5 R2 backup verification history.
        -- Canonical DDL lives in migrations/004_r2_backup_checks.sql
        -- + migrations/008_r2_backup_checks_prefix.sql (added `prefix` column).
        CREATE TABLE IF NOT EXISTS r2_backup_checks (
            id                  INTEGER PRIMARY KEY AUTOINCREMENT,
            checked_at          TEXT NOT NULL,
            latest_object_key   TEXT,
            latest_object_size  INTEGER,
            latest_object_mtime TEXT,
            status              TEXT NOT NULL
                                CHECK (status IN ('ok', 'stale', 'missing', 'too_small')),
            detail              TEXT,
            prefix              TEXT NOT NULL DEFAULT ''
        );

        CREATE INDEX IF NOT EXISTS idx_r2_backup_time
            ON r2_backup_checks(checked_at DESC);

        -- NOTE: idx_r2_backup_prefix_time references the `prefix` column
        -- added by migration 008. On a pre-migration DB the column does not
        -- yet exist, so the CREATE INDEX is deferred to the post-migration
        -- phase below (after the ALTER TABLE try/except loop runs).

        -- ADR-008 §2 — Phase 2a-min GSC rows store.
        -- Canonical DDL: migrations/005_gsc_rows.sql.
        -- Owned by `shared/gsc_rows_store.py`; written by `agents/franky` GSC daily cron.
        CREATE TABLE IF NOT EXISTS gsc_rows (
            site         TEXT NOT NULL,
            date         TEXT NOT NULL,
            query        TEXT NOT NULL,
            page         TEXT NOT NULL,
            country      TEXT NOT NULL,
            device       TEXT NOT NULL
                         CHECK (device IN ('desktop', 'mobile', 'tablet')),
            clicks       INTEGER NOT NULL,
            impressions  INTEGER NOT NULL,
            ctr          REAL    NOT NULL,
            position     REAL    NOT NULL,
            fetched_at   TEXT    NOT NULL,
            PRIMARY KEY (site, date, query, page, country, device)
        );

        CREATE INDEX IF NOT EXISTS idx_gsc_site_date
            ON gsc_rows(site, date DESC);

        CREATE INDEX IF NOT EXISTS idx_gsc_query
            ON gsc_rows(query);

        -- PRD #226 §"Audit result schema" — SEO 中控台 v1 audit_results table.
        -- Canonical DDL: migrations/006_audit_results.sql.
        -- Owned by `shared/audit_results_store.py`; written by
        -- `agents/brook/audit_runner` after each subprocess audit run.
        CREATE TABLE IF NOT EXISTS audit_results (
            id                INTEGER PRIMARY KEY AUTOINCREMENT,
            target_site       TEXT,
            wp_post_id        INTEGER,
            url               TEXT NOT NULL,
            focus_keyword     TEXT NOT NULL DEFAULT '',
            audited_at        TEXT NOT NULL,
            overall_grade     TEXT NOT NULL
                              CHECK (overall_grade IN ('A','B+','B','C+','C','D','F')),
            pass_count        INTEGER NOT NULL DEFAULT 0,
            warn_count        INTEGER NOT NULL DEFAULT 0,
            fail_count        INTEGER NOT NULL DEFAULT 0,
            skip_count        INTEGER NOT NULL DEFAULT 0,
            suggestions_json  TEXT NOT NULL DEFAULT '[]',
            raw_markdown      TEXT NOT NULL DEFAULT '',
            review_status     TEXT NOT NULL DEFAULT 'fresh'
                              CHECK (review_status IN
                                     ('fresh','in_review','exported','archived')),
            approval_queue_id INTEGER
        );

        CREATE INDEX IF NOT EXISTS idx_audit_results_post_audited_at
            ON audit_results(target_site, wp_post_id, audited_at DESC);

        CREATE INDEX IF NOT EXISTS idx_audit_results_url
            ON audit_results(url, audited_at DESC);

        CREATE INDEX IF NOT EXISTS idx_audit_results_review_status
            ON audit_results(review_status, audited_at DESC);

        -- PRD #255 §"Schema" — keyword_research_runs table for Slice 2 (#258 / A′).
        -- Canonical DDL: migrations/007_keyword_research_runs.sql.
        -- Owned by `shared/keyword_research_history_store.py`; written by
        -- `thousand_sunny/routers/bridge_zoro.py` after a successful research run.
        CREATE TABLE IF NOT EXISTS keyword_research_runs (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            topic        TEXT NOT NULL,
            en_topic     TEXT,
            content_type TEXT NOT NULL CHECK (content_type IN ('blog', 'youtube')),
            report_md    TEXT NOT NULL,
            created_at   TEXT NOT NULL,
            triggered_by TEXT NOT NULL CHECK (triggered_by IN ('web', 'lifeos'))
        );

        CREATE INDEX IF NOT EXISTS idx_keyword_research_created_at
            ON keyword_research_runs(created_at DESC);

        CREATE INDEX IF NOT EXISTS idx_keyword_research_topic
            ON keyword_research_runs(topic, created_at DESC);

        -- Phase 3 observability: per-job heartbeat (last-success + consecutive failure
        -- counter). Owned by `shared/heartbeat.py`; consumed by `/bridge/health`.
        CREATE TABLE IF NOT EXISTS heartbeats (
            job_name             TEXT PRIMARY KEY,
            last_success_at      TEXT,
            last_run_at          TEXT NOT NULL,
            last_status          TEXT NOT NULL CHECK (last_status IN ('success', 'fail')),
            last_error           TEXT,
            consecutive_failures INTEGER NOT NULL DEFAULT 0,
            updated_at           TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_heartbeats_status
            ON heartbeats(last_status, last_run_at DESC);

        -- Slice 1C: bilingual EPUB book library.
        -- Canonical DDL: migrations/009_books.sql.
        -- Owned by shared/book_storage.py; written by the Reader /books/upload route.
        CREATE TABLE IF NOT EXISTS books (
            book_id           TEXT PRIMARY KEY,
            title             TEXT NOT NULL,
            author            TEXT,
            lang_pair         TEXT NOT NULL,
            genre             TEXT,
            isbn              TEXT,
            published_year    INTEGER,
            has_original      INTEGER NOT NULL DEFAULT 0,
            book_version_hash TEXT NOT NULL,
            created_at        TEXT NOT NULL,
            -- Phase 1 monolingual-zh pilot — see migrations/016_book_mode.sql.
            mode              TEXT NOT NULL DEFAULT 'bilingual-en-zh'
        );

        -- Slice 3A: per-book reading position.
        -- Canonical DDL: migrations/010_book_progress.sql.
        -- Owned by thousand_sunny/routers/books.py (GET/PUT /api/books/{id}/progress).
        CREATE TABLE IF NOT EXISTS book_progress (
            book_id               TEXT PRIMARY KEY,
            last_cfi              TEXT,
            last_chapter_ref      TEXT,
            last_spread_idx       INTEGER NOT NULL DEFAULT 0,
            percent               REAL    NOT NULL DEFAULT 0.0,
            total_reading_seconds INTEGER NOT NULL DEFAULT 0,
            updated_at            TEXT    NOT NULL,
            FOREIGN KEY (book_id) REFERENCES books(book_id) ON DELETE CASCADE
        );

        -- DEPRECATED (route B v2): 書本 ingest 改走同步 /start-book → /processing，
        -- 與文章/影片同一條；佇列碼（shared/book_queue.py + book_ingest consumer）已移除。
        -- 此表保留供既有 DB 的歷史列，books FK CASCADE 在刪書時自動清理；新流程不寫入。
        -- Canonical DDL: migrations/011_book_ingest_queue.sql.
        CREATE TABLE IF NOT EXISTS book_ingest_queue (
            book_id        TEXT PRIMARY KEY,
            status         TEXT NOT NULL DEFAULT 'queued'
                           CHECK (status IN ('queued','ingesting','ingested','partial','failed')),
            requested_at   TEXT NOT NULL,
            started_at     TEXT,
            completed_at   TEXT,
            chapters_done  INTEGER NOT NULL DEFAULT 0,
            error          TEXT,
            FOREIGN KEY (book_id) REFERENCES books(book_id) ON DELETE CASCADE
        );

        -- S4: 👍/👎 ground truth signals parsed from digest.md checkboxes.
        -- Canonical DDL: migrations/013_kb_search_feedback.sql.
        -- Owned by shared/kb_search_feedback_store.py; written by
        -- agents.robin.book_digest_writer.write_digest() on each sync.
        -- Dual-use: future Chopper retrieval QA dataset.
        CREATE TABLE IF NOT EXISTS kb_search_feedback (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            book_id    TEXT    NOT NULL,
            item_cfi   TEXT    NOT NULL,
            query_text TEXT    NOT NULL DEFAULT '',
            hit_path   TEXT    NOT NULL,
            signal     TEXT    NOT NULL CHECK (signal IN ('up', 'down')),
            marked_at  TEXT    NOT NULL,
            source     TEXT    NOT NULL DEFAULT 'digest',
            UNIQUE (book_id, item_cfi, hit_path)
        );

        CREATE INDEX IF NOT EXISTS idx_kb_search_feedback_book
            ON kb_search_feedback(book_id, marked_at DESC);

        -- ADR-023 §6 Franky evolution-loop proposal lifecycle.
        -- Canonical DDL: migrations/014_proposal_metrics.sql.
        -- Owned by agents/franky/state/proposal_metrics.py (CRUD + FSM).
        -- Schema is frozen at v1; future columns use `__v2` suffix.
        CREATE TABLE IF NOT EXISTS proposal_metrics (
            id                  INTEGER PRIMARY KEY AUTOINCREMENT,
            proposal_id         TEXT NOT NULL UNIQUE,
            issue_number        INTEGER,
            week_iso            TEXT NOT NULL,
            related_adr         TEXT,
            related_issues      TEXT,
            metric_type         TEXT NOT NULL
                                CHECK (metric_type IN ('quantitative','checklist','human_judged')),
            success_metric      TEXT NOT NULL,
            baseline_source     TEXT,
            baseline_value      TEXT,
            post_ship_value     TEXT,
            verification_owner  TEXT,
            try_cost_estimate   TEXT,
            panel_recommended   INTEGER NOT NULL CHECK (panel_recommended IN (0,1)),
            status              TEXT NOT NULL
                                CHECK (status IN ('candidate','promoted','triaged','ready',
                                                  'wontfix','shipped','verified','rejected')),
            created_at          TEXT NOT NULL,
            promoted_at         TEXT,
            triaged_at          TEXT,
            shipped_at          TEXT,
            verified_at         TEXT,
            related_pr          TEXT,
            related_commit      TEXT,
            source_item_ids     TEXT
        );

        CREATE INDEX IF NOT EXISTS idx_proposal_metrics_status
            ON proposal_metrics(status, created_at DESC);

        CREATE INDEX IF NOT EXISTS idx_proposal_metrics_week
            ON proposal_metrics(week_iso, created_at DESC);

        -- ADR-023 §7 S2b: 5-dim shadow scoring table.
        -- Canonical DDL: migrations/015_news_score_shadow.sql.
        -- Owned by agents/franky/news_digest.py._write_shadow_score().
        CREATE TABLE IF NOT EXISTS news_score_shadow (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            operation_id    TEXT    NOT NULL,
            item_id         TEXT    NOT NULL,
            scored_at       TEXT    NOT NULL,
            signal          REAL    NOT NULL,
            novelty         REAL    NOT NULL,
            actionability   REAL    NOT NULL,
            noise           REAL    NOT NULL,
            relevance       REAL    NOT NULL,
            overall_v1      REAL    NOT NULL,
            overall_v2      REAL    NOT NULL,
            pick_shadow     INTEGER NOT NULL CHECK (pick_shadow IN (0, 1)),
            relevance_ref   TEXT,
            UNIQUE (operation_id, item_id)
        );

        CREATE INDEX IF NOT EXISTS idx_news_score_shadow_op
            ON news_score_shadow(operation_id, scored_at DESC);

        CREATE INDEX IF NOT EXISTS idx_news_score_shadow_item
            ON news_score_shadow(item_id, scored_at DESC);

        -- Bridge digest study-detail: cached PubMed abstract + zh-TW translation.
        -- Owned by shared/pubmed_abstract_store.py; written on cache-miss by the
        -- /bridge/digests/pubmed/{date}/{pmid} detail route. State layer (not vault):
        -- machine-fetched operational data, keyed by stable PMID, translated once.
        -- Bridge stays read-only against vault (Issue #231) — this never touches KB.
        CREATE TABLE IF NOT EXISTS pubmed_abstract_cache (
            pmid            TEXT PRIMARY KEY,
            title           TEXT NOT NULL DEFAULT '',
            journal         TEXT NOT NULL DEFAULT '',
            authors         TEXT NOT NULL DEFAULT '',
            pub_date        TEXT NOT NULL DEFAULT '',
            issn            TEXT NOT NULL DEFAULT '',
            doi             TEXT NOT NULL DEFAULT '',
            pmcid           TEXT NOT NULL DEFAULT '',
            abstract        TEXT NOT NULL DEFAULT '',
            abstract_zh     TEXT,
            translate_model TEXT,
            fetched_at      TEXT NOT NULL,
            translated_at   TEXT
        );

        -- 發布線（migration 018 / ADR-055）：Episode → Cut → Release Target
        -- 三層模型。DB 是 release plan + 執行狀態的 SoT。
        CREATE TABLE IF NOT EXISTS releases (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            episode      TEXT NOT NULL,
            cut_id       TEXT NOT NULL,
            format       TEXT NOT NULL,
            work_title   TEXT NOT NULL DEFAULT '',
            file_path    TEXT NOT NULL,
            file_bytes   INTEGER NOT NULL DEFAULT 0,
            duration_sec REAL NOT NULL DEFAULT 0,
            rendered_at  TEXT NOT NULL,
            created_at   TEXT NOT NULL,
            UNIQUE (episode, cut_id)
        );

        CREATE TABLE IF NOT EXISTS release_targets (
            id                 INTEGER PRIMARY KEY AUTOINCREMENT,
            release_id         INTEGER NOT NULL REFERENCES releases(id),
            platform           TEXT NOT NULL,
            status             TEXT NOT NULL DEFAULT 'draft',
            title              TEXT,
            description        TEXT,
            thumbnail_path     TEXT,
            publish_at         TEXT,
            video_id           TEXT,
            url                TEXT,
            error              TEXT,
            upload_session_uri TEXT,
            thumbnail_status   TEXT,
            caption_id         TEXT,
            video_processing_status TEXT,
            platform_privacy_status TEXT,
            platform_publish_at TEXT,
            caption_status TEXT,
            reconciliation_error TEXT,
            last_reconciled_at TEXT,
            adapter            TEXT,
            idempotency_key    TEXT,
            checkpoint_json    TEXT,
            ineligibility_reason TEXT,
            updated_at         TEXT NOT NULL,
            UNIQUE (release_id, platform)
        );

        CREATE INDEX IF NOT EXISTS idx_release_targets_status
            ON release_targets (status, publish_at);

        -- ADR-070 D2 第 5 項：L1（Claude 訂閱 / Agent SDK）機器層級併發租約。
        -- Canonical DDL: migrations/020_llm_l1_leases.sql。
        -- 每一列 = 一個正在跑的 CLI 子進程名額。gateway、Bridge、cron 是各自獨立的
        -- process，只有放在 state.db 才能整台機器共用一個上限。expires_at（epoch 秒）
        -- 是 TTL：process 掛掉沒 release 的名額，過期後由下一次 acquire 清掉。
        CREATE TABLE IF NOT EXISTS llm_l1_leases (
            lease_id    TEXT PRIMARY KEY,
            pid         INTEGER NOT NULL,
            agent       TEXT,
            call_class  TEXT,
            acquired_at TEXT NOT NULL,
            expires_at  REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_llm_l1_leases_expires
            ON llm_l1_leases(expires_at);

        -- ADR-070 D5（S2a）：訂閱額度用完的狀態機，單列全域狀態（id=1），
        -- interactive / batch 各自一份欄位。Canonical DDL: migrations/021_llm_lane.sql。
        -- version 是樂觀鎖 CAS 用的欄位（見 shared/llm_lane.py::_cas_update）。
        CREATE TABLE IF NOT EXISTS llm_lane_state (
            id                          INTEGER PRIMARY KEY CHECK (id = 1),
            version                     INTEGER NOT NULL DEFAULT 0,
            updated_at                  TEXT NOT NULL,
            interactive_status          TEXT NOT NULL DEFAULT 'subscription',
            interactive_blocked_family  TEXT,
            interactive_rate_limit_type TEXT,
            interactive_resets_at       INTEGER,
            interactive_spend_usd       REAL NOT NULL DEFAULT 0,
            interactive_spend_day       TEXT,
            interactive_switched_at     TEXT,
            batch_status                TEXT NOT NULL DEFAULT 'subscription',
            batch_blocked_family        TEXT,
            batch_rate_limit_type       TEXT,
            batch_resets_at             INTEGER,
            batch_spend_usd             REAL NOT NULL DEFAULT 0,
            batch_cap_usd               REAL,
            batch_switched_at           TEXT
        );

        -- 發布排程的預定時間（修修 2026-12-21：排時間搬進 /bridge/publish）。
        -- 還沒有成品紀錄的內容（短片還沒選段、圖卡、FB 貼文、MP3）先在這裡記一個時間；
        -- 有了 Release 之後以 release_targets.publish_at 為準。
        -- Canonical DDL: migrations/022_publish_plans.sql。
        CREATE TABLE IF NOT EXISTS publish_plans (
            episode    TEXT NOT NULL,
            piece      TEXT NOT NULL,
            planned_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (episode, piece)
        );
    """)

    # Migration: api_calls 曾經沒有 cache token 欄位（Phase 4 前）。
    # r2_backup_checks 曾經沒有 prefix 欄位（migration 008 前）。
    # ALTER TABLE ADD COLUMN 沒有 IF NOT EXISTS 語法，用 try/except 補。
    for col_ddl in (
        # agent_runs 最早沒有 token 累計欄位。`CREATE TABLE IF NOT EXISTS` 不會替既有的表
        # 補欄位，所以 2026-04 就建好的 DB（VPS）一直缺這兩欄，record_api_call 的
        # `UPDATE agent_runs SET input_tokens = ...` 每次都 `no such column`
        # （2026-12-13 事故：交易卡在共用連線上，state.db 被鎖到 agent run 結束）。
        "ALTER TABLE agent_runs ADD COLUMN input_tokens INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE agent_runs ADD COLUMN output_tokens INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE api_calls ADD COLUMN cache_read_tokens INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE api_calls ADD COLUMN cache_write_tokens INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE api_calls ADD COLUMN latency_ms INTEGER NOT NULL DEFAULT 0",
        # ADR-026 / migration 008: auth dimension. Nullable — 既有 row + 還沒升級
        # 的 caller 維持 NULL，dashboard 顯示「unknown」即可。
        "ALTER TABLE api_calls ADD COLUMN auth_requested TEXT",
        "ALTER TABLE api_calls ADD COLUMN auth_actual TEXT",
        "ALTER TABLE api_calls ADD COLUMN fallback_reason TEXT",
        # ADR-030 follow-up #700: per-call scope for LLM-over-vault calls.
        # NULL for non-scoped calls (most callers); JSON object for digest_ask
        # and any future surface that wants per-call audit transparency.
        "ALTER TABLE api_calls ADD COLUMN scope_json TEXT",
        # OpenRouter transport (Slice 3): 實際 cost（OpenRouter usage accounting 回報）。
        # NULL = 沒有實際 cost（原生呼叫 / OpenRouter 沒回 cost / 歷史 row）→ cost panel
        # 對這些 row 用 calc_cost 估算，有實際值的直接採用。Nullable 刻意區分「未知」與「$0」。
        "ALTER TABLE api_calls ADD COLUMN cost_usd REAL",
        # ADR-070 D2 第 6 項（migration 020）：L1 / L2 用量紀錄。全部 nullable —
        # 舊 row 與舊路徑的 caller 維持 NULL。lane_actual ∈ {subscription, openrouter}；
        # model_actual 是 AssistantMessage.model（別名實際解析成的 id）；rate_limit_*
        # 是該次呼叫最後一個 RateLimitEvent.rate_limit_info（resets_at 為 epoch 秒）。
        "ALTER TABLE api_calls ADD COLUMN lane_actual TEXT",
        "ALTER TABLE api_calls ADD COLUMN model_actual TEXT",
        "ALTER TABLE api_calls ADD COLUMN rate_limit_status TEXT",
        "ALTER TABLE api_calls ADD COLUMN rate_limit_type TEXT",
        "ALTER TABLE api_calls ADD COLUMN rate_limit_resets_at INTEGER",
        "ALTER TABLE r2_backup_checks ADD COLUMN prefix TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE release_targets ADD COLUMN thumbnail_status TEXT",
        "ALTER TABLE release_targets ADD COLUMN caption_id TEXT",
        "ALTER TABLE release_targets ADD COLUMN video_processing_status TEXT",
        "ALTER TABLE release_targets ADD COLUMN platform_privacy_status TEXT",
        "ALTER TABLE release_targets ADD COLUMN platform_publish_at TEXT",
        "ALTER TABLE release_targets ADD COLUMN caption_status TEXT",
        "ALTER TABLE release_targets ADD COLUMN reconciliation_error TEXT",
        "ALTER TABLE release_targets ADD COLUMN last_reconciled_at TEXT",
        # Stage 6 multi-platform publishing: adapter-owned durable checkpoints.
        # Nullable keeps existing YouTube rows backward-compatible.
        "ALTER TABLE release_targets ADD COLUMN adapter TEXT",
        "ALTER TABLE release_targets ADD COLUMN idempotency_key TEXT",
        "ALTER TABLE release_targets ADD COLUMN checkpoint_json TEXT",
        "ALTER TABLE release_targets ADD COLUMN ineligibility_reason TEXT",
    ):
        try:
            conn.execute(col_ddl)
        except sqlite3.OperationalError:
            pass  # 欄位已存在

    # Indexes that depend on columns added by the ALTER TABLE block above
    # MUST be created here, after the migrations have run. On a pre-migration
    # DB the column does not exist yet, so this CREATE INDEX cannot live in
    # the executescript() block at the top of this function — it would die
    # with `sqlite3.OperationalError: no such column: prefix`.
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_r2_backup_prefix_time "
        "ON r2_backup_checks(prefix, checked_at DESC)"
    )

    # FTS5 虛擬表需要獨立建立（不支援 IF NOT EXISTS 語法）
    try:
        conn.execute("""
            CREATE VIRTUAL TABLE memories_fts USING fts5(
                title, content, tags,
                content='memories',
                content_rowid='id'
            )
        """)
    except sqlite3.OperationalError:
        pass  # 已存在

    # FTS5 同步觸發器
    for trigger_sql in [
        """CREATE TRIGGER IF NOT EXISTS memories_ai AFTER INSERT ON memories BEGIN
            INSERT INTO memories_fts(rowid, title, content, tags)
            VALUES (new.id, new.title, new.content, new.tags);
        END""",
        """CREATE TRIGGER IF NOT EXISTS memories_ad AFTER DELETE ON memories BEGIN
            INSERT INTO memories_fts(memories_fts, rowid, title, content, tags)
            VALUES ('delete', old.id, old.title, old.content, old.tags);
        END""",
        """CREATE TRIGGER IF NOT EXISTS memories_au AFTER UPDATE ON memories BEGIN
            INSERT INTO memories_fts(memories_fts, rowid, title, content, tags)
            VALUES ('delete', old.id, old.title, old.content, old.tags);
            INSERT INTO memories_fts(rowid, title, content, tags)
            VALUES (new.id, new.title, new.content, new.tags);
        END""",
    ]:
        try:
            conn.execute(trigger_sql)
        except sqlite3.OperationalError:
            pass  # 已存在

    conn.commit()


def file_hash(path: Path) -> str:
    """計算檔案的 SHA-256 hash。"""
    h = hashlib.sha256()
    h.update(path.read_bytes())
    return h.hexdigest()


def is_file_processed(path: Path, agent: str) -> bool:
    """檢查檔案是否已被指定 agent 處理過（且內容未變）。"""
    conn = _get_conn()
    row = conn.execute(
        "SELECT file_hash FROM files_processed WHERE file_path = ? AND agent = ?",
        (str(path), agent),
    ).fetchone()
    if row is None:
        return False
    return row["file_hash"] == file_hash(path)


def mark_file_processed(path: Path, agent: str) -> None:
    """標記檔案已處理。"""
    conn = _get_conn()
    now = datetime.now(timezone.utc).isoformat()
    conn.execute(
        """INSERT OR REPLACE INTO files_processed
           (file_path, file_hash, agent, processed_at, status)
           VALUES (?, ?, ?, ?, 'done')""",
        (str(path), file_hash(path), agent, now),
    )
    conn.commit()


def is_file_read(path: Path) -> bool:
    """檢查檔案是否已被標記為已閱讀。"""
    conn = _get_conn()
    row = conn.execute(
        "SELECT 1 FROM files_read WHERE file_path = ?",
        (str(path),),
    ).fetchone()
    return row is not None


def mark_file_read(path: Path) -> None:
    """標記檔案為已閱讀。"""
    conn = _get_conn()
    now = datetime.now(timezone.utc).isoformat()
    conn.execute(
        "INSERT OR REPLACE INTO files_read (file_path, read_at) VALUES (?, ?)",
        (str(path), now),
    )
    conn.commit()


def is_seen(source: str, item_id: str) -> bool:
    """檢查某 source 的 item（PMID、tweet id、url hash 等）是否已見過。"""
    conn = _get_conn()
    row = conn.execute(
        "SELECT 1 FROM scout_seen WHERE source = ? AND item_id = ?",
        (source, item_id),
    ).fetchone()
    return row is not None


def mark_seen(source: str, item_id: str, url: Optional[str] = None) -> None:
    """標記某 source 的 item 已見過（冪等：重複呼叫安全）。"""
    conn = _get_conn()
    now = datetime.now(timezone.utc).isoformat()
    conn.execute(
        """INSERT OR IGNORE INTO scout_seen (source, item_id, url, first_seen)
           VALUES (?, ?, ?, ?)""",
        (source, item_id, url, now),
    )
    conn.commit()


def start_run(agent: str) -> int:
    """記錄 agent 開始執行，回傳 run_id。"""
    conn = _get_conn()
    now = datetime.now(timezone.utc).isoformat()
    cur = conn.execute(
        "INSERT INTO agent_runs (agent, started_at, status) VALUES (?, ?, 'running')",
        (agent, now),
    )
    conn.commit()
    return cur.lastrowid


def finish_run(run_id: int, *, status: str = "done", summary: str = "") -> None:
    """記錄 agent 執行結束。"""
    conn = _get_conn()
    now = datetime.now(timezone.utc).isoformat()
    conn.execute(
        "UPDATE agent_runs SET finished_at = ?, status = ?, summary = ? WHERE id = ?",
        (now, status, summary, run_id),
    )
    conn.commit()


def record_api_call(
    agent: str,
    model: str,
    input_tokens: int,
    output_tokens: int,
    run_id: Optional[int] = None,
    *,
    cache_read_tokens: int = 0,
    cache_write_tokens: int = 0,
    latency_ms: int = 0,
    auth_requested: Optional[str] = None,
    auth_actual: Optional[str] = None,
    fallback_reason: Optional[str] = None,
    scope_json: Optional[str] = None,
    cost_usd: Optional[float] = None,
    lane_actual: Optional[str] = None,
    model_actual: Optional[str] = None,
    rate_limit_status: Optional[str] = None,
    rate_limit_type: Optional[str] = None,
    rate_limit_resets_at: Optional[int] = None,
) -> None:
    """記錄一次 LLM API 呼叫的 token 用量 + 延遲。

    ``cost_usd`` 為 provider 回報的『實際』花費（目前只有 OpenRouter transport 帶值）；
    ``None`` 表示沒有實際 cost，cost panel 對這類 row 改用 ``pricing.calc_cost`` 估算。

    ADR-070 D2 第 6 項的欄位（``lane_actual`` / ``model_actual`` / ``rate_limit_*``）
    只有 L1 / L2 路徑會帶值，其餘 caller 維持 NULL。

    ``input_tokens`` / ``output_tokens`` 對應 provider response.usage 的
    input_tokens / output_tokens（Anthropic：thinking tokens 已含在 output）。
    Cache tokens 來自 ``cache_read_input_tokens`` / ``cache_creation_input_tokens``。
    ``latency_ms`` 包含 retry 時間（end-to-end caller 視角的 wall-clock）；0 表示
    呼叫端未測量（既有 callers 升級前），p50/p95/p99 聚合會 filter 掉。
    """
    conn = _get_conn()
    now = datetime.now(timezone.utc).isoformat()
    try:
        conn.execute(
            """INSERT INTO api_calls
                  (agent, run_id, model, input_tokens, output_tokens,
                   cache_read_tokens, cache_write_tokens, latency_ms,
                   auth_requested, auth_actual, fallback_reason, scope_json,
                   cost_usd, lane_actual, model_actual, rate_limit_status,
                   rate_limit_type, rate_limit_resets_at, called_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                agent,
                run_id,
                model,
                input_tokens,
                output_tokens,
                cache_read_tokens,
                cache_write_tokens,
                latency_ms,
                auth_requested,
                auth_actual,
                fallback_reason,
                scope_json,
                cost_usd,
                lane_actual,
                model_actual,
                rate_limit_status,
                rate_limit_type,
                rate_limit_resets_at,
                now,
            ),
        )
        # 同步累加到 agent_runs（只累計 input/output，cache 統計查 api_calls 即可）
        if run_id is not None:
            conn.execute(
                """UPDATE agent_runs
                   SET input_tokens  = input_tokens  + ?,
                       output_tokens = output_tokens + ?
                   WHERE id = ?""",
                (input_tokens, output_tokens, run_id),
            )
        conn.commit()
    except BaseException:
        # 呼叫端（shared.llm_observability.record_call 等）會把這裡的例外吞掉。
        # 不 rollback 的話，已經 INSERT 的那筆交易就一直開在共用連線上，寫鎖握到
        # 下一次有人在這條連線上 commit 為止——其他 process 全部 `database is locked`。
        conn.rollback()
        raise


# ── ADR-070 D2 第 5 項：L1 機器層級併發租約 ─────────────────────────────


def _lease_conn() -> sqlite3.Connection:
    """租約專用的短命連線（autocommit 模式，交易由呼叫端明確 BEGIN IMMEDIATE）。

    不用共用的 ``_conn``：它跨 thread 共用、走 Python sqlite3 的隱式交易，
    在上面 ``BEGIN IMMEDIATE`` / ``COMMIT`` 會把別的 thread 寫到一半的東西一起提交。
    """
    _get_conn()  # 確保 schema 已建立（llm_l1_leases 由 _init_tables 建）
    conn = sqlite3.connect(str(get_db_path()), timeout=30, isolation_level=None)
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def try_acquire_l1_lease(
    lease_id: str,
    *,
    limit: int,
    ttl_s: float,
    pid: int,
    agent: Optional[str] = None,
    call_class: Optional[str] = None,
    now: Optional[float] = None,
) -> bool:
    """嘗試拿一個 L1 名額；拿到回 ``True``，機器已滿回 ``False``（不等待）。

    整段在 ``BEGIN IMMEDIATE`` 交易裡：先清掉過期租約（掛掉的 process 留下的），
    再數目前有效的租約數，未滿才插入。IMMEDIATE 一開始就拿寫鎖，所以跨 process
    同時 acquire 也不會超過 ``limit``。``now`` 只給測試注入時間用（epoch 秒）。
    """
    now_ts = time.time() if now is None else now
    conn = _lease_conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute("DELETE FROM llm_l1_leases WHERE expires_at <= ?", (now_ts,))
            (active,) = conn.execute("SELECT COUNT(*) FROM llm_l1_leases").fetchone()
            if active >= limit:
                conn.execute("COMMIT")
                return False
            conn.execute(
                """INSERT INTO llm_l1_leases
                      (lease_id, pid, agent, call_class, acquired_at, expires_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    lease_id,
                    pid,
                    agent,
                    call_class,
                    datetime.fromtimestamp(now_ts, tz=timezone.utc).isoformat(),
                    now_ts + ttl_s,
                ),
            )
            conn.execute("COMMIT")
            return True
        except BaseException:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.close()


def release_l1_lease(lease_id: str) -> None:
    """歸還名額。已經過期被別人清掉的租約，刪不到也不算錯。"""
    conn = _lease_conn()
    try:
        conn.execute("DELETE FROM llm_l1_leases WHERE lease_id = ?", (lease_id,))
    finally:
        conn.close()


def count_active_l1_leases(*, now: Optional[float] = None) -> int:
    """目前沒過期的 L1 租約數（觀察 / 測試用，不清資料）。"""
    now_ts = time.time() if now is None else now
    conn = _lease_conn()
    try:
        (active,) = conn.execute(
            "SELECT COUNT(*) FROM llm_l1_leases WHERE expires_at > ?", (now_ts,)
        ).fetchone()
        return int(active)
    finally:
        conn.close()


def record_score_shadow(
    operation_id: str,
    item_id: str,
    signal: float,
    novelty: float,
    actionability: float,
    noise: float,
    relevance: float,
    overall_v1: float,
    overall_v2: float,
    pick_shadow: bool,
    relevance_ref: Optional[str] = None,
) -> None:
    """記錄一筆 5-dim shadow score（ADR-023 §7 S2b）。

    UNIQUE (operation_id, item_id) — 重複 upsert 視為 no-op（INSERT OR IGNORE）。
    shadow mode 期間此表純記錄，不影響 pick gate 主路徑。
    """
    conn = _get_conn()
    now = datetime.now(timezone.utc).isoformat()
    conn.execute(
        """INSERT OR IGNORE INTO news_score_shadow
               (operation_id, item_id, scored_at,
                signal, novelty, actionability, noise, relevance,
                overall_v1, overall_v2, pick_shadow, relevance_ref)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            operation_id,
            item_id,
            now,
            signal,
            novelty,
            actionability,
            noise,
            relevance,
            overall_v1,
            overall_v2,
            int(pick_shadow),
            relevance_ref,
        ),
    )
    conn.commit()


def get_cost_summary(agent: Optional[str] = None, days: int = 7) -> list[dict]:
    """回傳最近 N 天的 token 用量統計，依 agent 分組。

    Args:
        agent: 過濾特定 agent，None 表示全部
        days:  統計最近幾天

    Returns:
        列表，每筆含 agent, model, calls, input_tokens, output_tokens
    """
    conn = _get_conn()
    from datetime import timedelta

    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()

    select = """SELECT agent, model,
                       COUNT(*) as calls,
                       SUM(input_tokens) as input_tokens,
                       SUM(output_tokens) as output_tokens,
                       SUM(cache_read_tokens) as cache_read_tokens,
                       SUM(cache_write_tokens) as cache_write_tokens,
                       SUM(COALESCE(cost_usd, 0)) as actual_cost_usd,
                       SUM(CASE WHEN cost_usd IS NULL THEN input_tokens ELSE 0 END)
                           as est_input_tokens,
                       SUM(CASE WHEN cost_usd IS NULL THEN output_tokens ELSE 0 END)
                           as est_output_tokens,
                       SUM(CASE WHEN cost_usd IS NULL THEN cache_read_tokens ELSE 0 END)
                           as est_cache_read_tokens,
                       SUM(CASE WHEN cost_usd IS NULL THEN cache_write_tokens ELSE 0 END)
                           as est_cache_write_tokens
                FROM api_calls"""
    if agent:
        rows = conn.execute(
            f"""{select}
                WHERE agent = ? AND called_at >= ?
                GROUP BY agent, model
                ORDER BY calls DESC""",
            (agent, since),
        ).fetchall()
    else:
        rows = conn.execute(
            f"""{select}
                WHERE called_at >= ?
                GROUP BY agent, model
                ORDER BY calls DESC""",
            (since,),
        ).fetchall()

    return [dict(row) for row in rows]


def get_cost_timeseries(
    *,
    agent: Optional[str] = None,
    days: int = 7,
    bucket: str = "day",
) -> list[dict]:
    """回傳時間序列的 token 用量，按 agent × model × bucket 聚合。

    Args:
        agent:  過濾特定 agent，None 表示全部
        days:   統計最近幾天
        bucket: "day" 或 "hour"

    Returns:
        列表，每筆含 bucket (ISO str)、agent、model、tokens 欄位
    """
    if bucket not in ("day", "hour"):
        raise ValueError(f"bucket must be 'day' or 'hour', got {bucket!r}")

    conn = _get_conn()
    from datetime import timedelta

    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    # SQLite substr 切 ISO8601：'2026-04-19T03:15:22...' → day 取前 10 碼、hour 取前 13 碼 + ':00'
    bucket_expr = (
        "substr(called_at, 1, 10)" if bucket == "day" else "substr(called_at, 1, 13) || ':00'"
    )

    params: list = [since]
    where = "called_at >= ?"
    if agent:
        where += " AND agent = ?"
        params.append(agent)

    rows = conn.execute(
        f"""SELECT {bucket_expr} as bucket,
                   agent, model,
                   COUNT(*) as calls,
                   SUM(input_tokens) as input_tokens,
                   SUM(output_tokens) as output_tokens,
                   SUM(cache_read_tokens) as cache_read_tokens,
                   SUM(cache_write_tokens) as cache_write_tokens,
                   SUM(COALESCE(cost_usd, 0)) as actual_cost_usd,
                   SUM(CASE WHEN cost_usd IS NULL THEN input_tokens ELSE 0 END)
                       as est_input_tokens,
                   SUM(CASE WHEN cost_usd IS NULL THEN output_tokens ELSE 0 END)
                       as est_output_tokens,
                   SUM(CASE WHEN cost_usd IS NULL THEN cache_read_tokens ELSE 0 END)
                       as est_cache_read_tokens,
                   SUM(CASE WHEN cost_usd IS NULL THEN cache_write_tokens ELSE 0 END)
                       as est_cache_write_tokens
            FROM api_calls
            WHERE {where}
            GROUP BY bucket, agent, model
            ORDER BY bucket ASC, agent ASC""",
        params,
    ).fetchall()

    return [dict(row) for row in rows]


def get_latency_summary(agent: Optional[str] = None, days: int = 7) -> list[dict]:
    """回傳最近 N 天 LLM call 的延遲分布，依 agent × model 分組。

    p50/p95/p99 用 Python 算（SQLite 沒 PERCENTILE_CONT）。只看 ``latency_ms > 0``
    的 row（既有資料 default 0 表示未測量，會被略過避免拉低分位）。

    Args:
        agent: 過濾特定 agent，None 表示全部
        days:  統計最近幾天

    Returns:
        列表，每筆含 agent, model, calls, latency_p50_ms, latency_p95_ms,
        latency_p99_ms, latency_max_ms（若該 group 全 0 則不入榜）
    """
    conn = _get_conn()
    from datetime import timedelta

    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()

    params: list = [since]
    where = "called_at >= ? AND latency_ms > 0"
    if agent:
        where += " AND agent = ?"
        params.append(agent)

    rows = conn.execute(
        f"""SELECT agent, model, latency_ms
            FROM api_calls
            WHERE {where}
            ORDER BY agent, model""",
        params,
    ).fetchall()

    # 在 Python 端做 group + percentile（SQLite 缺 PERCENTILE_CONT）
    from collections import defaultdict

    buckets: dict[tuple[str, str], list[int]] = defaultdict(list)
    for row in rows:
        buckets[(row["agent"], row["model"])].append(row["latency_ms"])

    import math

    def _percentile(sorted_vals: list[int], p: float) -> int:
        if not sorted_vals:
            return 0
        # Nearest-rank: index = ceil(p * n) - 1（標準離散分位定義）
        n = len(sorted_vals)
        k = max(0, min(n - 1, math.ceil(p * n) - 1))
        return sorted_vals[k]

    out: list[dict] = []
    for (agent_name, model), vals in buckets.items():
        vals.sort()
        out.append(
            {
                "agent": agent_name,
                "model": model,
                "calls": len(vals),
                "latency_p50_ms": _percentile(vals, 0.50),
                "latency_p95_ms": _percentile(vals, 0.95),
                "latency_p99_ms": _percentile(vals, 0.99),
                "latency_max_ms": vals[-1],
            }
        )
    out.sort(key=lambda r: r["calls"], reverse=True)
    return out


# ---------------------------------------------------------------------------
# ADR-002 Tier 3: 記憶搜尋層
# ---------------------------------------------------------------------------


def remember(
    agent: str,
    type: str,
    title: str,
    content: str,
    tags: Optional[list[str]] = None,
    confidence: str = "medium",
    source: Optional[str] = None,
    ttl_days: Optional[int] = None,
) -> int:
    """記錄一筆新記憶到 Tier 3（SQLite + FTS5）。

    Args:
        agent:      記錄者（robin, franky, claude, ...）
        type:       記憶類型（semantic, episodic, procedural, user）
        title:      簡短標題
        content:    記憶內容
        tags:       標籤列表
        confidence: 信心度（high, medium, low）
        source:     來源（session_id, run_id, file_path, ...）
        ttl_days:   幾天後過期（None 表示永久）

    Returns:
        新記憶的 id
    """
    conn = _get_conn()
    now = datetime.now(timezone.utc).isoformat()
    expires_at = None
    if ttl_days is not None:
        from datetime import timedelta

        expires_at = (datetime.now(timezone.utc) + timedelta(days=ttl_days)).isoformat()

    cur = conn.execute(
        """INSERT INTO memories
           (agent, type, title, content, tags, confidence, source,
            created_at, updated_at, expires_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            agent,
            type,
            title,
            content,
            json.dumps(tags or [], ensure_ascii=False),
            confidence,
            source,
            now,
            now,
            expires_at,
        ),
    )
    conn.commit()
    return cur.lastrowid


def search_memory(
    query: str,
    agent: Optional[str] = None,
    type: Optional[str] = None,
    limit: int = 5,
) -> list[dict]:
    """FTS5 全文搜尋記憶。

    Args:
        query:  搜尋關鍵字（支援 FTS5 語法：AND, OR, NOT, "phrase"）
        agent:  過濾特定 agent（None 表示全部）
        type:   過濾特定類型（None 表示全部）
        limit:  最多回傳幾筆

    Returns:
        列表，每筆含 id, agent, type, title, content, tags, confidence, created_at
        依相關度排序。
    """
    conn = _get_conn()
    now = datetime.now(timezone.utc).isoformat()

    # 建構 WHERE 子句
    conditions = ["m.id IN (SELECT rowid FROM memories_fts WHERE memories_fts MATCH ?)"]
    params: list = [query]

    # 排除過期記憶
    conditions.append("(m.expires_at IS NULL OR m.expires_at > ?)")
    params.append(now)

    if agent:
        conditions.append("m.agent = ?")
        params.append(agent)
    if type:
        conditions.append("m.type = ?")
        params.append(type)

    where = " AND ".join(conditions)
    params.append(limit)

    rows = conn.execute(
        f"""SELECT m.id, m.agent, m.type, m.title, m.content,
                   m.tags, m.confidence, m.source, m.created_at
            FROM memories m
            WHERE {where}
            ORDER BY m.created_at DESC
            LIMIT ?""",
        params,
    ).fetchall()

    results = []
    for row in rows:
        d = dict(row)
        d["tags"] = json.loads(d["tags"]) if d["tags"] else []
        results.append(d)
    return results


def list_memories(
    agent: Optional[str] = None,
    type: Optional[str] = None,
    limit: int = 20,
) -> list[dict]:
    """列出記憶（不需搜尋關鍵字）。

    Args:
        agent:  過濾特定 agent（None 表示全部）
        type:   過濾特定類型（None 表示全部）
        limit:  最多回傳幾筆

    Returns:
        列表，依建立時間倒序。
    """
    conn = _get_conn()
    now = datetime.now(timezone.utc).isoformat()

    conditions = ["(expires_at IS NULL OR expires_at > ?)"]
    params: list = [now]

    if agent:
        conditions.append("agent = ?")
        params.append(agent)
    if type:
        conditions.append("type = ?")
        params.append(type)

    where = " AND ".join(conditions)
    params.append(limit)

    rows = conn.execute(
        f"""SELECT id, agent, type, title, content, tags, confidence, source, created_at
            FROM memories
            WHERE {where}
            ORDER BY created_at DESC
            LIMIT ?""",
        params,
    ).fetchall()

    results = []
    for row in rows:
        d = dict(row)
        d["tags"] = json.loads(d["tags"]) if d["tags"] else []
        results.append(d)
    return results
