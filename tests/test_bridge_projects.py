"""Tests for thousand_sunny.routers.bridge_projects — ADR-068 戰線 surface.

Mirrors the bridge_weekly harness: no auth when WEB_PASSWORD/WEB_SECRET are
unset, VAULT_PATH → tmp_path, reload modules, drive with TestClient.
"""

from __future__ import annotations

import importlib
from urllib.parse import quote

import pytest
import yaml
from fastapi.testclient import TestClient


def _write_project(tmp_path, name, status="active", body=""):
    d = tmp_path / "Projects"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{name}.md").write_text(
        f"---\ntype: project\nstatus: {status}\ncreated: 2026-08-01T00:00:00Z\n---\n{body}",
        encoding="utf-8",
    )


def _write_task(tmp_path, basename, *, project=None, done=False, est=4, entries=""):
    d = tmp_path / "TaskNotes" / "Tasks"
    d.mkdir(parents=True, exist_ok=True)
    fm = [f"title: {basename}", f"status: {'done' if done else 'to-do'}", f"預估🍅: {est}"]
    if project:
        fm.append(f'projects: ["[[{project}]]"]')
    fm.append(f"timeEntries: [{entries}]")
    (d / f"{basename}.md").write_text("---\n" + "\n".join(fm) + "\n---\n", encoding="utf-8")


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.delenv("WEB_PASSWORD", raising=False)
    monkeypatch.delenv("WEB_SECRET", raising=False)
    monkeypatch.setenv("DISABLE_ROBIN", "1")
    monkeypatch.setenv("VAULT_PATH", str(tmp_path))
    monkeypatch.setenv("NAKAMA_DOC_INDEX_DB_PATH", str(tmp_path / "doc_index.db"))

    import thousand_sunny.app as app_module
    import thousand_sunny.auth as auth_module
    import thousand_sunny.routers.bridge_projects as bp_module

    importlib.reload(auth_module)
    importlib.reload(bp_module)
    importlib.reload(app_module)
    return TestClient(app_module.app)


class TestIndex:
    def test_renders_active_with_live_rollup(self, client, tmp_path):
        _write_project(tmp_path, "自由艦隊")
        _write_task(tmp_path, "自由艦隊 - 社群文章", project="自由艦隊", est=5)
        _write_task(tmp_path, "自由艦隊 - 完成的事", project="自由艦隊", done=True, est=3)
        r = client.get("/bridge/projects")
        assert r.status_code == 200
        html = r.text
        assert "自由艦隊" in html
        assert "✓ 1" in html  # 1 done / 2 total
        assert "/2" in html
        assert "/8" in html  # est total 5+3

    def test_archived_collapsed_separately(self, client, tmp_path):
        _write_project(tmp_path, "現役戰線")
        _write_project(tmp_path, "舊戰線", status="archived")
        html = client.get("/bridge/projects").text
        assert "現役戰線" in html
        assert "已封存" in html
        assert "舊戰線" in html

    def test_non_project_files_ignored(self, client, tmp_path):
        (tmp_path / "Projects").mkdir()
        (tmp_path / "Projects" / "Brook 風格訓練.md").write_text(
            "---\ntype: agent-workspace\n---\n", encoding="utf-8"
        )
        html = client.get("/bridge/projects").text
        assert "Brook 風格訓練" not in html


class TestCreate:
    def test_create_redirects_to_detail_and_writes_stub(self, client, tmp_path):
        r = client.post("/bridge/projects/new", data={"name": "電子報"}, follow_redirects=False)
        assert r.status_code == 303
        assert r.headers["location"] == "/bridge/projects/%E9%9B%BB%E5%AD%90%E5%A0%B1"
        raw = (tmp_path / "Projects" / "電子報.md").read_text(encoding="utf-8")
        fm = yaml.safe_load(raw.split("---", 2)[1])
        assert fm == {"type": "project", "status": "active", "created": fm["created"]}

    def test_invalid_name_errs(self, client, tmp_path):
        r = client.post("/bridge/projects/new", data={"name": "  "}, follow_redirects=False)
        assert r.status_code == 303
        assert r.headers["location"] == "/bridge/projects?err=invalid"

    def test_bracketed_name_rejected_with_guidance(self, client, tmp_path):
        """修修 2026-09-10: [Pod] 前綴曾寫出 [[[Pod] …]] 這種壞連結。"""
        r = client.post(
            "/bridge/projects/new", data={"name": "[Pod] 蘇予昕"}, follow_redirects=False
        )
        assert r.status_code == 303
        assert r.headers["location"] == "/bridge/projects?err=bracket"
        assert not (tmp_path / "Projects").exists() or not list((tmp_path / "Projects").iterdir())
        html = client.get("/bridge/projects?err=bracket").text
        assert "全形" in html and "【Pod】" in html

    def test_fullwidth_brackets_accepted(self, client, tmp_path):
        r = client.post(
            "/bridge/projects/new", data={"name": "【Pod】蘇予昕"}, follow_redirects=False
        )
        assert r.status_code == 303
        assert (tmp_path / "Projects" / "【Pod】蘇予昕.md").is_file()

    def test_duplicate_errs(self, client, tmp_path):
        _write_project(tmp_path, "電子報")
        r = client.post("/bridge/projects/new", data={"name": "電子報"}, follow_redirects=False)
        assert r.headers["location"] == "/bridge/projects?err=exists"


class TestDetail:
    def test_lists_members_fm_and_legacy_prefix(self, client, tmp_path):
        _write_project(tmp_path, "自由艦隊", body="戰線目標：百人社群。")
        _write_task(tmp_path, "自由艦隊 - 社群文章", project="自由艦隊")
        _write_task(tmp_path, "自由艦隊 - 舊任務")  # legacy: prefix only
        _write_task(tmp_path, "別的事")
        html = client.get("/bridge/projects/自由艦隊").text
        listing = html.split('data-pane="list"', 1)[1].split("pjd-attach", 1)[0]
        assert "社群文章" in listing
        assert "舊任務" in listing
        # non-members stay out of the task list (they DO appear in the attach picker)
        assert "別的事" not in listing
        assert "百人社群" in html  # body notes rendered
        # task rows deep-link into the weekly task page
        assert "/bridge/weekly/task/" in html

    def test_missing_redirects_with_err(self, client, tmp_path):
        r = client.get("/bridge/projects/不存在", follow_redirects=False)
        assert r.status_code == 303
        assert r.headers["location"] == "/bridge/projects?err=missing"

    def test_actual_pomodoros_from_time_entries(self, client, tmp_path):
        _write_project(tmp_path, "自由艦隊")
        _write_task(
            tmp_path,
            "自由艦隊 - 社群文章",
            project="自由艦隊",
            est=4,
            entries=(
                '{startTime: "2026-08-25T09:00:00+08:00", endTime: "2026-08-25T09:50:00+08:00"}'
            ),
        )
        html = client.get("/bridge/projects/自由艦隊").text
        assert "🍅 2" in html  # 50 min // 25 = 2


class TestStatusToggle:
    def test_archive_then_restore(self, client, tmp_path):
        _write_project(tmp_path, "自由艦隊")
        r = client.post(
            "/bridge/projects/自由艦隊/status",
            data={"status": "archived"},
            follow_redirects=False,
        )
        assert r.status_code == 303
        raw = (tmp_path / "Projects" / "自由艦隊.md").read_text(encoding="utf-8")
        assert "status: archived" in raw
        client.post("/bridge/projects/自由艦隊/status", data={"status": "active"})
        raw = (tmp_path / "Projects" / "自由艦隊.md").read_text(encoding="utf-8")
        assert "status: active" in raw

    def test_missing_project_errs(self, client, tmp_path):
        r = client.post(
            "/bridge/projects/不存在/status",
            data={"status": "archived"},
            follow_redirects=False,
        )
        assert r.headers["location"] == "/bridge/projects?err=missing"


# Codepoint order for these three is 後製與上架 < 節目錄製 < 訪綱撰寫 — the exact
# REVERSE of the template order, so an ordering test on them is meaningful (the
# vault scan sorts filenames).
TEMPLATE_YAML = """
templates:
  podcast:
    label: Podcast · 訪談集
    stages:
      - { name: 訪綱撰寫, pomodoros: 3 }
      - { name: 節目錄製, pomodoros: 4 }
      - { name: 後製與上架, pomodoros: 8 }
"""


@pytest.fixture
def tclient(monkeypatch, tmp_path):
    """Same harness as ``client`` plus a controlled project-templates.yaml."""
    cfg = tmp_path / "project-templates.yaml"
    cfg.write_text(TEMPLATE_YAML, encoding="utf-8")
    monkeypatch.setenv("NAKAMA_PROJECT_TEMPLATES", str(cfg))
    monkeypatch.delenv("WEB_PASSWORD", raising=False)
    monkeypatch.delenv("WEB_SECRET", raising=False)
    monkeypatch.setenv("DISABLE_ROBIN", "1")
    monkeypatch.setenv("VAULT_PATH", str(tmp_path))
    monkeypatch.setenv("NAKAMA_DOC_INDEX_DB_PATH", str(tmp_path / "doc_index.db"))

    import thousand_sunny.app as app_module
    import thousand_sunny.auth as auth_module
    import thousand_sunny.routers.bridge_projects as bp_module

    importlib.reload(auth_module)
    importlib.reload(bp_module)
    importlib.reload(app_module)
    return TestClient(app_module.app)


class TestCreateWithTemplate:
    """修修 2026-09-10: 建立時選類型 → 樣板任務一次開好。"""

    def test_picker_lists_the_kinds(self, tclient):
        html = tclient.get("/bridge/projects").text
        assert 'name="kind"' in html
        assert 'value="podcast"' in html
        assert "Podcast · 訪談集" in html
        assert "空專案" in html  # the no-template option

    def test_creates_every_stage_task(self, tclient, tmp_path):
        r = tclient.post(
            "/bridge/projects/new",
            data={"name": "【Pod】蘇予昕", "kind": "podcast"},
            follow_redirects=False,
        )
        assert r.status_code == 303
        tasks = tmp_path / "TaskNotes" / "Tasks"
        assert (tasks / "【Pod】蘇予昕 - 訪綱撰寫.md").is_file()
        assert (tasks / "【Pod】蘇予昕 - 節目錄製.md").is_file()
        fm = yaml.safe_load(
            (tmp_path / "Projects" / "【Pod】蘇予昕.md").read_text(encoding="utf-8").split("---")[1]
        )
        assert fm["kind"] == "podcast"

    def test_blank_kind_creates_no_tasks(self, tclient, tmp_path):
        tclient.post("/bridge/projects/new", data={"name": "自由專案", "kind": ""})
        assert not list((tmp_path / "TaskNotes" / "Tasks").glob("自由專案*"))

    def test_unknown_kind_errs_without_writing(self, tclient, tmp_path):
        r = tclient.post(
            "/bridge/projects/new", data={"name": "X", "kind": "nope"}, follow_redirects=False
        )
        assert r.headers["location"] == "/bridge/projects?err=template"
        assert not (tmp_path / "Projects" / "X.md").exists()

    def test_list_is_flat_and_in_template_order(self, tclient, tmp_path):
        """修修 2026-09-11:「已經重複了…我只需要乾淨的任務列表」— no per-stage
        headers, but the ORDER still follows the template (the vault scan is
        alphabetical, which would list 後製與上架 before 訪綱撰寫)."""
        tclient.post("/bridge/projects/new", data={"name": "P", "kind": "podcast"})
        html = tclient.get("/bridge/projects/P").text
        listing = html.split('data-pane="list"', 1)[1].split("pjd-attach", 1)[0]
        assert "pjd-group-t" not in listing  # no group headings at all
        assert "其他任務" not in listing
        assert listing.index("訪綱撰寫") < listing.index("節目錄製") < listing.index("後製與上架")

    def test_attached_tasks_sort_after_the_template_ones(self, tclient, tmp_path):
        tclient.post("/bridge/projects/new", data={"name": "P", "kind": "podcast"})
        _write_task(tmp_path, "散裝任務")
        tclient.post("/bridge/projects/P/attach", data={"task": ["散裝任務"]})
        listing = (tclient.get("/bridge/projects/P").text.split('data-pane="list"', 1)[1]).split(
            "pjd-attach", 1
        )[0]
        assert listing.index("後製與上架") < listing.index("散裝任務")

    def test_no_progress_rail_is_rendered(self, tclient, tmp_path):
        """修修 2026-09-11:「這一列我沒有跟你講說我要做」— the stage rail was my
        own addition to the mockup, never a requirement. Pinned so it does not
        creep back in."""
        tclient.post("/bridge/projects/new", data={"name": "P", "kind": "podcast"})
        html = tclient.get("/bridge/projects/P").text
        assert "pjd-rail" not in html
        assert "pjd-stage" not in html


class TestDashboardReadouts:
    """還剩多少 / 還差多久 — every figure computed on read."""

    def test_remaining_eta_and_unscheduled(self, tclient, tmp_path):
        _write_project(tmp_path, "P")
        _write_task(tmp_path, "P - 已排的", project="P", est=6)
        _write_task(tmp_path, "P - 沒排的", project="P", est=4)
        sched = tmp_path / "TaskNotes" / "Tasks" / "P - 已排的.md"
        sched.write_text(
            sched.read_text(encoding="utf-8").replace(
                "timeEntries: []", "plan:\n- {date: 2099-01-05, pomodoros: 6}\ntimeEntries: []"
            ),
            encoding="utf-8",
        )
        html = tclient.get("/bridge/projects/P").text
        stats = html.split('class="pjd-stats"', 1)[1].split("</div>\n    </div>", 1)[0]
        assert "10" in stats  # 6 + 4 remaining 🍅
        assert "01-05" in stats  # ETA = last planned day
        assert "未排時間" in stats

    def test_three_views_all_render(self, tclient, tmp_path):
        _write_project(tmp_path, "P")
        _write_task(tmp_path, "P - 任務", project="P")
        html = tclient.get("/bridge/projects/P").text
        for pane in ("list", "kanban", "sched"):
            assert f'data-pane="{pane}"' in html
        assert "待辦" in html and "進行中" in html and "完成" in html


class TestAttachTasks:
    """複選加入既有任務 — 走既有 reassign 路徑，不另造 bulk-only 邏輯。"""

    def test_attaches_multiple_including_one_owned_elsewhere(self, tclient, tmp_path):
        _write_project(tmp_path, "目標")
        _write_project(tmp_path, "別條線")
        _write_task(tmp_path, "散裝任務")
        _write_task(tmp_path, "別條線 - 借調任務", project="別條線")
        r = tclient.post(
            "/bridge/projects/目標/attach",
            data={"task": ["散裝任務", "別條線 - 借調任務"]},
            follow_redirects=False,
        )
        assert r.status_code == 303
        assert "saved=attached&n=2&failed=0" in r.headers["location"]
        tasks = tmp_path / "TaskNotes" / "Tasks"
        assert (tasks / "目標 - 散裝任務.md").is_file()
        assert (tasks / "目標 - 借調任務.md").is_file()
        fm = yaml.safe_load(
            (tasks / "目標 - 借調任務.md").read_text(encoding="utf-8").split("---")[1]
        )
        assert fm["projects"] == ["[[目標]]"]

    def test_no_selection_errs(self, tclient, tmp_path):
        _write_project(tmp_path, "目標")
        r = tclient.post("/bridge/projects/目標/attach", data={}, follow_redirects=False)
        assert r.headers["location"].endswith("?err=attach_none")

    def test_partial_failure_reports_both_counts(self, tclient, tmp_path):
        _write_project(tmp_path, "目標")
        _write_task(tmp_path, "真的有")
        r = tclient.post(
            "/bridge/projects/目標/attach",
            data={"task": ["真的有", "根本不存在"]},
            follow_redirects=False,
        )
        assert "saved=attached&n=1&failed=1" in r.headers["location"]
        assert (tmp_path / "TaskNotes" / "Tasks" / "目標 - 真的有.md").is_file()
        html = tclient.get("/bridge/projects/目標?saved=attached&n=1&failed=1").text
        assert "已加入 1 個任務" in html and "1 個失敗" in html

    def test_all_failed_is_never_reported_as_partial_success(self, tclient, tmp_path):
        """review 2026-09-10: ok=0 used to render 「部分成功…其餘已完成」."""
        _write_project(tmp_path, "目標")
        r = tclient.post(
            "/bridge/projects/目標/attach",
            data={"task": ["不存在A", "不存在B"]},
            follow_redirects=False,
        )
        assert "saved=attached&n=0&failed=2" in r.headers["location"]
        html = tclient.get("/bridge/projects/目標?saved=attached&n=0&failed=2").text
        assert "都沒有加入成功" in html
        assert "已加入" not in html
        assert "其餘已完成" not in html

    def test_picker_excludes_members_and_done_tasks(self, tclient, tmp_path):
        _write_project(tmp_path, "目標")
        _write_task(tmp_path, "目標 - 已是成員", project="目標")
        _write_task(tmp_path, "已完成的", done=True)
        _write_task(tmp_path, "可以加的")
        html = tclient.get("/bridge/projects/目標").text
        picker = html.split('class="pjd-attach-list"', 1)[1].split("</div>", 1)[0]
        assert "可以加的" in picker
        assert "已完成的" not in picker
        assert "已是成員" not in picker

    def test_missing_project_redirects(self, tclient, tmp_path):
        r = tclient.post(
            "/bridge/projects/不存在/attach",
            data={"task": ["x"]},
            follow_redirects=False,
        )
        assert r.headers["location"] == "/bridge/projects?err=missing"


class TestTaskCheckbox:
    """修修 2026-09-10：「我希望也跟在 Weekly Dashboard 那邊一樣，有一個可以 check
    掉的格子」。走的是 Weekly 同一個 set_task_done writer，不是專案頁專用的變體。"""

    def _fm(self, tmp_path, basename):
        raw = (tmp_path / "TaskNotes" / "Tasks" / f"{basename}.md").read_text(encoding="utf-8")
        return yaml.safe_load(raw.split("---", 2)[1])

    def test_tick_marks_done_and_mirrors_plan_slices(self, client, tmp_path):
        _write_project(tmp_path, "P")
        p = tmp_path / "TaskNotes" / "Tasks"
        p.mkdir(parents=True, exist_ok=True)
        (p / "P - 任務.md").write_text(
            '---\ntitle: P - 任務\nstatus: to-do\nprojects: ["[[P]]"]\n預估🍅: 2\n'
            "plan:\n- {date: 2026-09-12, pomodoros: 2}\ntimeEntries: []\n---\n",
            encoding="utf-8",
        )
        r = client.post(
            "/bridge/projects/P/task/P - 任務/done", data={"done": "1"}, follow_redirects=False
        )
        assert r.status_code == 303
        assert r.headers["location"].startswith("/bridge/projects/P")
        fm = self._fm(tmp_path, "P - 任務")
        assert fm["status"] == "done"
        # the whole-task checkbox finishes every day it was scheduled on
        assert fm["plan"][0]["done"] is True

    def test_untick_reopens_task_and_slices(self, client, tmp_path):
        _write_project(tmp_path, "P")
        p = tmp_path / "TaskNotes" / "Tasks"
        p.mkdir(parents=True, exist_ok=True)
        (p / "P - 任務.md").write_text(
            '---\ntitle: P - 任務\nstatus: done\n✅: true\nprojects: ["[[P]]"]\n預估🍅: 2\n'
            "plan:\n- {date: 2026-09-12, pomodoros: 2, done: true}\ntimeEntries: []\n---\n",
            encoding="utf-8",
        )
        client.post("/bridge/projects/P/task/P - 任務/done", data={"done": "0"})
        fm = self._fm(tmp_path, "P - 任務")
        assert fm["status"] == "to-do"
        assert not fm.get("✅")
        assert not fm["plan"][0].get("done")

    def test_missing_task_redirects_with_err(self, client, tmp_path):
        _write_project(tmp_path, "P")
        r = client.post(
            "/bridge/projects/P/task/不存在/done", data={"done": "1"}, follow_redirects=False
        )
        assert r.headers["location"] == "/bridge/projects/P?err=task"

    def test_box_is_a_sibling_form_never_nested_in_the_row_link(self, client, tmp_path):
        """A <button> inside an <a> is invalid HTML and the click would navigate
        instead of submitting."""
        _write_project(tmp_path, "P")
        _write_task(tmp_path, "P - 任務", project="P")
        html = client.get("/bridge/projects/P").text
        assert 'class="sho-box' in html
        assert "/task/P%20-%20%E4%BB%BB%E5%8B%99/done" in html
        # no anchor may contain a tick-box form
        for chunk in html.split("<a ")[1:]:
            assert "sho-box" not in chunk.split("</a>")[0]

    def test_uses_the_shared_box_not_a_page_local_copy(self, client, tmp_path):
        """修修 2026-09-10:「這裡你為什麼要重新發明一個？」— the tick box is
        bridge.css's .sho-box, the same one the Weekly dashboard renders."""
        _write_project(tmp_path, "P")
        _write_task(tmp_path, "P - 任務", project="P")
        html = client.get("/bridge/projects/P").text
        assert "pjd-box" not in html
        assert 'class="sho-box-form"' in html

    def test_pomodoro_readout_shows_actual_over_estimate(self, client, tmp_path):
        """修修: 剩餘工作要用預估🍅與實際🍅表示。"""
        _write_project(tmp_path, "P")
        _write_task(
            tmp_path,
            "P - 任務",
            project="P",
            est=4,
            entries=(
                '{startTime: "2026-08-25T09:00:00+08:00", endTime: "2026-08-25T09:50:00+08:00"}'
            ),
        )
        html = client.get("/bridge/projects/P").text
        stats = html.split('class="pjd-stats"', 1)[1].split('class="pjd-secbar"', 1)[0]
        assert "番茄 實際 / 預估" in stats
        assert "2" in stats and "/ 4" in stats  # actual 2 (50min//25) over est 4
        assert "剩 2" in stats  # remaining still shown, demoted to the sub-line


class TestDeleteProject:
    """修修 2026-11-12：建錯的專案要能刪——連同成員任務一起進資源回收筒。"""

    @pytest.fixture
    def recycle(self, monkeypatch):
        """Stand-in recycle bin (unlink) + recorded calendar deletions, so tests
        never shell out to PowerShell or touch Google."""
        import shared.discard_service as ds
        import shared.google_calendar as gc

        binned: list = []
        cancelled: list = []

        def fake_bin(path):
            binned.append(path.name)
            path.unlink()

        monkeypatch.setattr(ds, "_send_to_recycle_bin", fake_bin)
        monkeypatch.setattr(gc, "delete_event", lambda eid: cancelled.append(eid))
        return binned, cancelled

    def test_empty_project_is_deleted(self, client, tmp_path, recycle):
        _write_project(tmp_path, "【Pod】建錯的")
        r = client.post("/bridge/projects/【Pod】建錯的/delete", follow_redirects=False)
        assert r.status_code == 303
        assert r.headers["location"].startswith("/bridge/projects?deleted=")
        assert not (tmp_path / "Projects" / "【Pod】建錯的.md").exists()
        assert recycle[0] == ["【Pod】建錯的.md"]
        html = client.get(r.headers["location"]).text
        assert "已刪除「【Pod】建錯的」" in html
        assert "【Pod】建錯的</a>" not in html  # gone from the list itself

    def test_member_tasks_go_too_and_linked_events_are_cancelled(self, client, tmp_path, recycle):
        _write_project(tmp_path, "P")
        _write_task(tmp_path, "P - 一", project="P")
        _write_task(tmp_path, "舊式前綴任務", project="P")
        _write_task(tmp_path, "別人的任務", project="Q")
        task = tmp_path / "TaskNotes" / "Tasks" / "P - 一.md"
        task.write_text(
            task.read_text(encoding="utf-8").replace(
                "timeEntries", 'plan: [{date: 2026-11-20, calendar_event_id: "evt-1"}]\ntimeEntries'
            ),
            encoding="utf-8",
        )
        r = client.post("/bridge/projects/P/delete", follow_redirects=False)
        assert r.status_code == 303
        assert "n=2" in r.headers["location"]
        binned, cancelled = recycle
        assert sorted(binned) == sorted(["P - 一.md", "舊式前綴任務.md", "P.md"])
        assert binned[-1] == "P.md"  # project file last
        assert cancelled == ["evt-1"]
        assert (tmp_path / "TaskNotes" / "Tasks" / "別人的任務.md").exists()
        assert "底下 2 個任務" in client.get(r.headers["location"]).text

    def test_project_kept_when_a_task_cannot_be_removed(self, client, tmp_path, monkeypatch):
        import shared.discard_service as ds

        _write_project(tmp_path, "P")
        _write_task(tmp_path, "P - 鎖住", project="P")
        monkeypatch.setattr(ds, "_send_to_recycle_bin", lambda path: None)  # file stays
        r = client.post("/bridge/projects/P/delete", follow_redirects=False)
        assert r.headers["location"] == "/bridge/projects/P?err=delete_failed"
        assert (tmp_path / "Projects" / "P.md").exists()
        assert "沒有刪除成功" in client.get(r.headers["location"]).text

    def test_missing_project_bounces_to_index(self, client, recycle):
        r = client.post("/bridge/projects/不存在/delete", follow_redirects=False)
        assert r.headers["location"] == "/bridge/projects?err=missing"

    def test_non_project_file_is_never_deleted(self, client, tmp_path, recycle):
        (tmp_path / "Projects").mkdir()
        f = tmp_path / "Projects" / "Brook 風格訓練.md"
        f.write_text("---\ntype: agent-workspace\n---\n", encoding="utf-8")
        r = client.post("/bridge/projects/Brook 風格訓練/delete", follow_redirects=False)
        assert r.headers["location"] == "/bridge/projects?err=missing"
        assert f.exists()

    def test_detail_page_has_confirmed_delete_button(self, client, tmp_path):
        _write_project(tmp_path, "P")
        _write_task(tmp_path, "P - 一", project="P")
        html = client.get("/bridge/projects/P").text
        assert 'action="/bridge/projects/P/delete"' in html
        assert "刪除專案</button>" in html
        assert "底下 1 個任務會一起刪除" in html
        assert "onclick=" not in html  # confirm text lives in data-confirm, not inline JS


class TestDeliverables:
    """產出區（修修 2026-12-05）：podcast 專案連到集數資料夾後列出每一樣產出。"""

    EP = "20261128 毛巾"

    def _podcast(self, tmp_path, name="【Pod】毛巾", episode=None):
        d = tmp_path / "Projects"
        d.mkdir(parents=True, exist_ok=True)
        extra = f"episode: {self.EP}\n" if episode else ""
        (d / f"{name}.md").write_text(
            "---\ntype: project\nstatus: active\ncreated: 2026-12-04T05:53:12Z\n"
            f"kind: podcast\n{extra}---\n筆記\n",
            encoding="utf-8",
        )
        return name

    def _root(self, monkeypatch, tmp_path):
        root = tmp_path / "Footages"
        (root / self.EP / "editorial-master" / "v1").mkdir(parents=True)
        (root / self.EP / "editorial-master" / "v1" / "EDITORIAL-MASTER.json").write_text("{}")
        (root / "20260721 呂冠緯").mkdir()
        monkeypatch.setenv("PODCAST_EPISODES_ROOT", str(root))
        return root

    def test_unlinked_podcast_project_offers_episode_folders(self, client, tmp_path, monkeypatch):
        self._root(monkeypatch, tmp_path)
        name = self._podcast(tmp_path, name="【Pod】新來賓")  # 對不到任何資料夾 → 手動選
        html = client.get(f"/bridge/projects/{name}").text
        assert 'id="deliverables"' in html
        assert f"<option>{self.EP}</option>" in html
        assert "<option>20260721 呂冠緯</option>" in html
        assert html.index(self.EP) < html.index("20260721 呂冠緯")  # 新的在前

    def test_plain_project_has_no_deliverables(self, client, tmp_path):
        _write_project(tmp_path, "自由艦隊")
        html = client.get("/bridge/projects/自由艦隊").text
        assert 'id="deliverables"' not in html
        assert "[ 001 ]</span> 專案筆記" in html or "專案筆記" not in html

    def test_link_episode_writes_frontmatter_and_lists_rows(self, client, tmp_path, monkeypatch):
        self._root(monkeypatch, tmp_path)
        name = self._podcast(tmp_path)
        r = client.post(
            f"/bridge/projects/{name}/episode", data={"episode": self.EP}, follow_redirects=False
        )
        assert r.status_code == 303 and "saved=episode" in r.headers["location"]
        fm = yaml.safe_load(
            (tmp_path / "Projects" / f"{name}.md").read_text(encoding="utf-8").split("---")[1]
        )
        assert fm["episode"] == self.EP and fm["kind"] == "podcast"
        html = client.get(f"/bridge/projects/{name}").text
        for key in ("full-youtube", "podcast-audio", "long-pick", "short-pick", "carousel"):
            assert f'id="dl-{key}"' in html
        # FB 宣傳貼文有審核頁了（/bridge/social-post/<集數>）；這集還沒有方向也沒有草稿，
        # 所以這一列在、但還不是連結
        assert 'id="dl-fb-post"' in html and "審核頁：尚無" not in html
        assert "/bridge/social-post/" not in html
        assert "筆記" in html  # body survives the frontmatter rewrite
        # 2026-12-21 工作台：這一集要做的事在最上面，任務與筆記收到下面；
        # 連好之後不在頁面上換集數
        assert html.index('id="deliverables"') < html.index('class="pjd-stats"')
        assert html.index('id="deliverables"') < html.index('<details class="pjd-more">')
        assert 'name="episode"' not in html
        # 自動私訊放在「社群」那一組最上面（修修 2026-12-24）
        order = (">社群</p>", 'aria-label="自動私訊"', 'id="dl-fb-post"')
        assert [html.index(x) for x in order] == sorted(html.index(x) for x in order)

    def test_link_rejects_a_folder_that_is_not_there(self, client, tmp_path, monkeypatch):
        self._root(monkeypatch, tmp_path)
        name = self._podcast(tmp_path)
        r = client.post(
            f"/bridge/projects/{name}/episode",
            data={"episode": "20990101 沒有"},
            follow_redirects=False,
        )
        assert r.headers["location"].endswith("?err=episode")
        assert "episode" not in (tmp_path / "Projects" / f"{name}.md").read_text(encoding="utf-8")

    def test_unlink_with_empty_value(self, client, tmp_path, monkeypatch):
        self._root(monkeypatch, tmp_path)
        name = self._podcast(tmp_path, episode=True)
        client.post(f"/bridge/projects/{name}/episode", data={"episode": ""})
        assert "episode:" not in (tmp_path / "Projects" / f"{name}.md").read_text(encoding="utf-8")

    def test_mark_spotify_uploaded(self, client, tmp_path, monkeypatch):
        root = self._root(monkeypatch, tmp_path)
        (root / self.EP / "final").mkdir()
        (root / self.EP / "final" / f"{self.EP}.mp3").write_bytes(b"")
        (root / self.EP / "final" / "description-full.txt").write_text("d", encoding="utf-8")
        name = self._podcast(tmp_path, episode=True)
        html = client.get(f"/bridge/projects/{name}").text
        assert 'name="key" value="spotify"' in html
        r = client.post(
            f"/bridge/projects/{name}/mark",
            data={"key": "spotify", "done": "1"},
            follow_redirects=False,
        )
        assert r.headers["location"].endswith("#deliverables")
        marks = (root / self.EP / "publish" / "manual-marks.v1.json").read_text(encoding="utf-8")
        assert '"spotify"' in marks
        assert "取消標記" in client.get(f"/bridge/projects/{name}").text

    def test_mark_refuses_unknown_key(self, client, tmp_path, monkeypatch):
        self._root(monkeypatch, tmp_path)
        name = self._podcast(tmp_path, episode=True)
        r = client.post(
            f"/bridge/projects/{name}/mark", data={"key": "tiktok"}, follow_redirects=False
        )
        assert r.headers["location"].endswith("?err=mark")

    def test_workbench_shows_the_machine_line_and_the_export_button(
        self, client, tmp_path, monkeypatch
    ):
        """2026-12-21 工作台：定稿了但完整版還沒輸出 → 那一列給「用 Resolve 輸出完整版」，
        按了先跳確認視窗；最上面一行寫機器現在在做什麼。"""
        self._root(monkeypatch, tmp_path)
        name = self._podcast(tmp_path, episode=True)
        html = client.get(f"/bridge/projects/{name}").text
        assert '<span class="pjd-run-k">機器</span><span>沒有在跑的工作</span>' in html
        assert 'data-open-dialog="export-full-dialog">用 Resolve 輸出完整版</button>' in html
        assert '<dialog class="pjd-dlg" id="export-full-dialog"' in html
        assert f'action="/bridge/projects/{quote(name)}/export-full"' in html
        # MP3 沒有發布 API，修修傳完在這一列按「傳好了」
        assert "傳好了" in html or 'value="spotify"' not in html

    def test_export_full_starts_one_background_export(self, client, tmp_path, monkeypatch):
        from thousand_sunny.routers import highlight_review

        root = self._root(monkeypatch, tmp_path)
        name = self._podcast(tmp_path, episode=True)
        started: list[tuple] = []
        monkeypatch.setattr(
            highlight_review,
            "start_export_batch",
            lambda episode_dir, kind, cut_ids: started.append((episode_dir, kind, cut_ids)),
        )
        r = client.post(f"/bridge/projects/{name}/export-full", follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"].endswith("#dl-full-youtube")
        assert started == [(root / self.EP, "full", ["full"])]

    def test_export_full_needs_a_sealed_master(self, client, tmp_path, monkeypatch):
        from thousand_sunny.routers import highlight_review

        root = self._root(monkeypatch, tmp_path)
        (root / self.EP / "editorial-master" / "v1" / "EDITORIAL-MASTER.json").unlink()
        name = self._podcast(tmp_path, episode=True)
        monkeypatch.setattr(
            highlight_review,
            "start_export_batch",
            lambda *a: (_ for _ in ()).throw(AssertionError("還沒定稿不該輸出")),
        )
        r = client.post(f"/bridge/projects/{name}/export-full", follow_redirects=False)
        assert r.status_code == 409

    def test_export_full_is_refused_on_the_acceptance_site(self, client, tmp_path, monkeypatch):
        self._root(monkeypatch, tmp_path)
        name = self._podcast(tmp_path, episode=True)
        monkeypatch.setenv("NAKAMA_ACCEPTANCE", "1")
        r = client.post(f"/bridge/projects/{name}/export-full", follow_redirects=False)
        assert r.status_code == 409 and "驗收站" in r.text

    def test_without_episode_root_the_page_still_renders(self, client, tmp_path, monkeypatch):
        """VPS：沒有 G 槽。產出區照實說讀不到，任務區照常。"""
        monkeypatch.delenv("PODCAST_EPISODES_ROOT", raising=False)
        name = self._podcast(tmp_path, episode=True)
        _write_task(tmp_path, f"{name} - 後製與上架", project=name)
        html = client.get(f"/bridge/projects/{name}").text
        assert "PODCAST_EPISODES_ROOT" in html
        assert "後製與上架" in html


class TestOverview:
    """專案總覽（修修 2026-12-05）：連好集數的 podcast 專案一列一集、一欄一種產出；
    還沒連結的、其他專案照舊一行一個。"""

    EP = "20261128 毛巾"

    def _project(self, tmp_path, name, *, kind="podcast", episode=""):
        d = tmp_path / "Projects"
        d.mkdir(parents=True, exist_ok=True)
        extra = (f"kind: {kind}\n" if kind else "") + (f"episode: {episode}\n" if episode else "")
        (d / f"{name}.md").write_text(
            f"---\ntype: project\nstatus: active\ncreated: 2026-12-04T05:53:12Z\n{extra}---\n",
            encoding="utf-8",
        )

    def _root(self, monkeypatch, tmp_path):
        root = tmp_path / "Footages"
        (root / self.EP / "editorial-master" / "v1").mkdir(parents=True)
        (root / self.EP / "editorial-master" / "v1" / "EDITORIAL-MASTER.json").write_text("{}")
        (root / "20261118 何翩翩").mkdir()
        monkeypatch.setenv("PODCAST_EPISODES_ROOT", str(root))

    def test_linked_episode_is_a_matrix_row_and_the_rest_stay_lists(
        self, client, tmp_path, monkeypatch
    ):
        self._root(monkeypatch, tmp_path)
        self._project(tmp_path, "【Pod】毛巾", episode=self.EP)
        self._project(tmp_path, "【Pod】何翩翩")
        self._project(tmp_path, "何翩翩")  # 兩個專案搶同一個資料夾 → 都不自動連
        self._project(tmp_path, "【Pod】Manny")
        self._project(tmp_path, "【Pod】蘇予昕", kind="")  # 沒有 kind，名字標了【Pod】
        _write_project(tmp_path, "自由艦隊")
        _write_task(tmp_path, "【Pod】毛巾 - 後製與上架", project="【Pod】毛巾", done=True)
        html = client.get("/bridge/projects").text

        table = html.index('role="table"')
        unlinked = html.index("還沒連結集數")
        others = html.index("其他專案")
        assert table < unlinked < others
        matrix = html[table:unlinked]
        for label in ("完整影片", "Podcast", "知識型圖卡", "社群貼文", "精華影片", "短影片"):
            assert label in matrix
        assert "【Pod】毛巾" in matrix and "2026-11-28" in matrix and "任務 1/1" in matrix
        assert matrix.count('role="cell"') == 6
        # FB 宣傳貼文沒有審核頁 → 回專案頁的那一列
        assert "/bridge/projects/%E3%80%90Pod%E3%80%91%E6%AF%9B%E5%B7%BE#dl-fb-post" in matrix
        lists = html[unlinked:]
        assert lists.count("有資料夾「20261118 何翩翩」，還沒連結") == 2
        assert lists.count("還沒有對得上的集數資料夾") == 2  # Manny、蘇予昕
        assert "自由艦隊" in html[others:]
        assert 'data-f="you"' in html and 'data-f="done"' in html

    def test_broken_link_is_listed_with_the_reason(self, client, tmp_path, monkeypatch):
        self._root(monkeypatch, tmp_path)
        self._project(tmp_path, "【Pod】打錯", episode="20990101 沒有")
        html = client.get("/bridge/projects").text
        assert 'role="table"' not in html
        assert "找不到集數資料夾「20990101 沒有」" in html

    def test_without_episode_root_says_so_and_still_lists(self, client, tmp_path, monkeypatch):
        """VPS：沒有 G 槽。照實說算不出產出，podcast 專案照舊一行一個。"""
        monkeypatch.delenv("PODCAST_EPISODES_ROOT", raising=False)
        self._project(tmp_path, "【Pod】毛巾", episode=self.EP)
        html = client.get("/bridge/projects").text
        assert "PODCAST_EPISODES_ROOT" in html
        assert 'role="table"' not in html
        assert "【Pod】毛巾" in html and self.EP in html

    def test_plain_projects_only_has_no_matrix(self, client, tmp_path):
        _write_project(tmp_path, "自由艦隊")
        html = client.get("/bridge/projects").text
        assert 'role="table"' not in html
        assert "Podcast 訪談集" not in html
        assert "自由艦隊" in html


class TestAutoLink:
    """名字剛好對到唯一一個集數資料夾 → 開頁就連上（修修 2026-12-30）。"""

    EP = "20261222 謝東霖"
    NAME = "【Pod】謝東霖"

    @pytest.fixture
    def root(self, tmp_path, monkeypatch):
        root = tmp_path / "Footages"
        (root / self.EP).mkdir(parents=True)
        monkeypatch.setenv("PODCAST_EPISODES_ROOT", str(root))
        monkeypatch.delenv("NAKAMA_ACCEPTANCE", raising=False)
        return root

    def _project(self, tmp_path, name=NAME, *, status="active", extra=""):
        d = tmp_path / "Projects"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{name}.md").write_text(
            f"---\ntype: project\nstatus: {status}\ncreated: 2026-12-04T05:53:12Z\n"
            f"kind: podcast\n{extra}---\n\n我的筆記\n",
            encoding="utf-8",
        )

    def _fm(self, tmp_path, name=NAME):
        raw = (tmp_path / "Projects" / f"{name}.md").read_text(encoding="utf-8")
        assert "我的筆記" in raw
        return yaml.safe_load(raw.split("---")[1])

    @pytest.mark.parametrize("url", ["/bridge/projects", f"/bridge/projects/{NAME}"])
    def test_unique_match_links_and_says_so(self, client, tmp_path, root, url):
        self._project(tmp_path)
        html = client.get(url).text
        assert "自動連結" in html and "還沒連結集數" not in html
        fm = self._fm(tmp_path)
        assert fm["episode"] == self.EP and fm["episode_link"] == "auto"

    def test_unlink_sticks_and_manual_pick_still_works(self, client, tmp_path, root):
        self._project(tmp_path)
        url = f"/bridge/projects/{self.NAME}"
        assert ">解除</button>" in client.get(url).text
        client.post(f"{url}/episode", data={"episode": ""})
        for _ in range(2):
            client.get("/bridge/projects")
            html = client.get(url).text
        fm = self._fm(tmp_path)
        assert "episode" not in fm and fm["episode_link"] == "off"
        assert f"<option>{self.EP}</option>" in html  # 選單還在，但不預選

        client.post(f"{url}/episode", data={"episode": self.EP})
        fm = self._fm(tmp_path)
        assert fm["episode"] == self.EP and "episode_link" not in fm
        html = client.get(url).text
        assert "自動連結" not in html and ">解除</button>" not in html

    def test_hand_written_off_is_respected(self, client, tmp_path, root):
        self._project(tmp_path, extra="episode_link: off\n")  # YAML 讀成 False
        client.get("/bridge/projects")
        assert "episode" not in self._fm(tmp_path)

    def test_episode_line_removed_in_obsidian_is_not_relinked(self, client, tmp_path, root):
        self._project(tmp_path, extra="episode_link: auto\n")
        client.get("/bridge/projects")
        assert "episode" not in self._fm(tmp_path)

    @pytest.mark.parametrize("status", ["active", "archived"])
    def test_folder_taken_by_another_project(self, client, tmp_path, root, status):
        self._project(tmp_path, "舊專案", status=status, extra=f"episode: {self.EP}\n")
        self._project(tmp_path)
        client.get("/bridge/projects")
        client.get(f"/bridge/projects/{self.NAME}")
        assert "episode" not in self._fm(tmp_path)

    def test_two_folders_with_the_same_name(self, client, tmp_path, root):
        (root / "20250101 謝東霖").mkdir()
        # 很多集之後，舊的那個排在選單 60 筆之外也要算進去
        for i in range(70):
            (root / f"20260101 來賓{i}").mkdir()
        self._project(tmp_path)
        client.get(f"/bridge/projects/{self.NAME}")
        assert "episode" not in self._fm(tmp_path)

    def test_archived_project_is_left_alone(self, client, tmp_path, root):
        self._project(tmp_path, status="archived")
        client.get("/bridge/projects")
        client.get(f"/bridge/projects/{self.NAME}")
        assert "episode" not in self._fm(tmp_path)

    def test_acceptance_site_does_not_write(self, client, tmp_path, root, monkeypatch):
        monkeypatch.setenv("NAKAMA_ACCEPTANCE", "1")
        self._project(tmp_path)
        assert "還沒連結" in client.get("/bridge/projects").text
        assert "episode" not in self._fm(tmp_path)

    def test_write_failure_still_renders(self, client, tmp_path, root, monkeypatch):
        from thousand_sunny.routers import bridge_projects

        def locked(*a, **k):
            raise PermissionError("locked")

        monkeypatch.setattr(bridge_projects, "set_project_episode", locked)
        self._project(tmp_path)
        assert client.get("/bridge/projects").status_code == 200
        assert client.get(f"/bridge/projects/{self.NAME}").status_code == 200
