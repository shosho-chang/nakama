-- 發布排程的預定時間（修修 2026-12-21：排時間搬進 /bridge/publish，發布月曆拿掉）。
-- 還沒有成品紀錄的內容先在這裡記一個時間；有了 Release 之後以 release_targets.publish_at 為準。
-- piece：排程頁一列的 key——full-youtube、podcast-audio、carousel、fb-post、
-- long:<cut>、short:<cut>，或還沒選段的 long-plan:<n>、short-plan:<n>。
-- planned_at：UTC ISO 8601。
-- Canonical mirror: shared/state.py（_init_tables 會自動建立，這支只做文件鏡像）。
CREATE TABLE IF NOT EXISTS publish_plans (
    episode    TEXT NOT NULL,
    piece      TEXT NOT NULL,
    planned_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (episode, piece)
);
