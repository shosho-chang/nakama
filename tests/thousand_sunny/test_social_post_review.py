"""FB 宣傳貼文審核頁：資料層（thousand_sunny.social_post_review）＋路由。

fixture 照 2026-12-06 G 槽上真實的兩種狀況建：謝伯讓有草稿沒 brief、呂冠緯有 brief 沒草稿。
"""

from __future__ import annotations

import importlib
import json
from pathlib import Path
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from thousand_sunny import episode_deliverables as ed
from thousand_sunny import social_post_review as spr

Z = spr.ZWSP
EP = "20260723 謝伯讓"
DRAFT = f"EP??｜謝伯讓：標題\n{Z}\n你以為是手機把你滑到焦慮的。\n{Z}\n連結：【連結待補】\n"
BRIEF = """---
episode: 20260721 呂冠緯
brief_date: 2026-07-29
chosen_angle: 學不會的那群孩子
ending_angle: AI 拿不走的兩件事
backup_angles:
  - 分齡守則
  - 鷹架提問
---

## 選定角度

### 主軸：學不會的那群孩子

## 修修說的（原話）

> 我這一集訪問他，主要是想要知道 AI 對基礎教育的衝擊。

`只當背景` — 採訪動機。

## ⛔ 不要碰（查證後確認）

| 項目 | 狀態 | 理由 |
|---|---|---|
| 寫作外包 | 三處皆無 | 查無出處 |
| 台大醫科 | 只在訪綱 | 誠信紅線 |

## ✅ 可安全使用的事實（附段號）

1. 人類老師不會失業（段 98）
2. MCP（段 127）
3. 分齡守則（段 184）
"""


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def _render(md: str) -> str:
    from shared.markdown import render_markdown

    return render_markdown(md)


# ── 資料層 ───────────────────────────────────────────────────────────────────


class TestDraft:
    def test_counts_paragraphs_and_names_unfilled_placeholders(self):
        d = spr.draft_of(DRAFT)
        assert d.paras == 3
        assert d.missing == ("EP 編號", "連結")
        assert spr.draft_of("EP88｜標題\n").missing == ()

    def test_normalize_puts_one_zwsp_line_between_paragraphs(self):
        # 他在文字框裡按兩次 Enter 多出來的空行、瀏覽器送來的 CRLF，存檔前都整理掉
        messy = "第一段\r\n\r\n第二段\r\n" + Z + "\r\n\r\n第三段"
        assert spr.normalize(messy) == f"第一段\n{Z}\n第二段\n{Z}\n第三段\n"
        assert spr.normalize(DRAFT) == DRAFT


class TestDiff:
    def test_no_baseline_means_nothing_to_compare(self):
        d = spr.diff(None, DRAFT)
        assert not d.available and d.changed == 0

    def test_same_text_has_no_changes(self):
        d = spr.diff(DRAFT, DRAFT)
        assert d.available and d.changed == 0
        assert [p.kind for p in d.paras] == ["same", "same", "same"]

    def test_edit_within_a_paragraph_keeps_the_untouched_words(self):
        # 修修 2026-07-29 實際改的一句：「這種關係」→「雙向關係」
        before = "我是老師的大粉絲，他是開啟我對大腦跟身體這種關係好奇心的啟蒙者。"
        after = "我是老師的大粉絲，他是開啟我對大腦跟身體雙向關係好奇心的啟蒙者。"
        (para,) = spr.diff(before, after).paras
        assert para.kind == "edit"
        assert ("del", "這種") in para.segs and ("ins", "雙向") in para.segs
        assert "".join(t for k, t in para.segs if k != "del") == after
        assert "".join(t for k, t in para.segs if k != "ins") == before

    def test_added_and_removed_paragraphs(self):
        before = f"第一段留著\n{Z}\n這一段會被整段拿掉，跟其他段完全不像\n"
        after = f"第一段留著\n{Z}\n節目中我們問他腦科學的興趣是什麼時候開始的\n"
        kinds = [p.kind for p in spr.diff(before, after).paras]
        assert kinds == ["same", "del", "add"]

    def test_inserted_paragraph_does_not_shift_the_pairing(self):
        before = f"高中的時候他就一直在想同一組問題\n{Z}\n所以大學進了臺大植物系\n"
        after = (
            f"我在訪談中也問他為什麼去念哲學研究所\n{Z}\n"
            f"他說他高中的時候就一直在想那些大哉問\n{Z}\n所以大學進了臺大植物系\n"
        )
        kinds = [p.kind for p in spr.diff(before, after).paras]
        assert kinds == ["add", "edit", "same"]


class TestBrief:
    def test_frontmatter_and_sections(self):
        b = spr.parse_brief(BRIEF, _render)
        assert (b.date, b.chosen, b.ending) == (
            "2026-07-29",
            "學不會的那群孩子",
            "AI 拿不走的兩件事",
        )
        assert b.backups == ("分齡守則", "鷹架提問")
        titles = [s.title for s in b.sections]
        # 標題開頭的符號（⛔ ✅）不帶進畫面
        assert titles == [
            "選定角度",
            "修修說的（原話）",
            "不要碰（查證後確認）",
            "可安全使用的事實（附段號）",
        ]
        counts = {s.title: s.count for s in b.sections}
        assert counts["不要碰（查證後確認）"] == 2  # 表格列數
        assert counts["可安全使用的事實（附段號）"] == 3  # 清單項數
        assert counts["修修說的（原話）"] == 1  # 引言數
        assert [s.title for s in b.sections if s.open] == ["不要碰（查證後確認）"]

    def test_brief_without_frontmatter_still_lists_sections(self):
        b = spr.parse_brief("## 討論摘要\n\n第 1 輪……\n", _render)
        assert b.chosen == "" and [s.title for s in b.sections] == ["討論摘要"]


class TestSave:
    @pytest.fixture
    def episode(self, tmp_path: Path) -> Path:
        d = tmp_path / EP
        _write(d / "repurpose" / "fb.md", DRAFT)
        return d

    def test_first_save_keeps_the_machine_version_as_baseline(self, episode):
        edited = DRAFT.replace("滑到焦慮", "滑到很焦慮")
        saved = spr.save_draft(episode, edited.replace("\n", "\r\n"), spr.sha(DRAFT))
        raw = (episode / "repurpose" / "fb.md").read_bytes()
        assert raw.decode("utf-8") == edited and b"\r" not in raw
        assert saved.sha == spr.sha(edited)
        assert spr.read_baseline(episode) == DRAFT
        assert spr.diff(spr.read_baseline(episode), edited).changed == 1

    def test_existing_baseline_is_not_overwritten(self, episode):
        _write(episode / "repurpose" / ".baseline" / "fb.md", "機器交的那一版\n")
        spr.save_draft(episode, DRAFT + "多一段\n", spr.sha(DRAFT))
        assert spr.read_baseline(episode) == "機器交的那一版\n"

    def test_stale_page_does_not_overwrite_a_newer_draft(self, episode):
        _write(episode / "repurpose" / "fb.md", "skill 剛重寫的新版\n")
        with pytest.raises(spr.SaveError) as error:
            spr.save_draft(episode, "他在舊頁面上改的\n", spr.sha(DRAFT))
        assert error.value.code == "conflict"
        assert spr.read_draft(episode).text == "skill 剛重寫的新版\n"

    def test_empty_content_is_refused(self, episode):
        with pytest.raises(spr.SaveError) as error:
            spr.save_draft(episode, f"\n{Z}\n  \n", spr.sha(DRAFT))
        assert error.value.code == "empty"

    def test_unchanged_content_writes_nothing(self, episode):
        spr.save_draft(episode, DRAFT, spr.sha(DRAFT))
        assert spr.read_baseline(episode) is None


class TestFinal:
    """定稿：Carousel 從這一版做（修修 2026-12-20「Carousel 就等我看過貼文再做」）。"""

    @pytest.fixture
    def episode(self, tmp_path: Path) -> Path:
        d = tmp_path / EP
        _write(d / "repurpose" / "fb.md", DRAFT)
        return d

    def test_finalize_snapshots_the_draft_and_an_edit_reopens_it(self, episode):
        assert spr.final_state(episode) == spr.NOT_FINAL
        spr.finalize(episode, spr.sha(DRAFT))
        assert spr.read_final(episode) == DRAFT
        assert spr.final_state(episode) == spr.FINAL
        spr.save_draft(episode, DRAFT + "多一段\n", spr.sha(DRAFT))
        assert spr.final_state(episode) == spr.CHANGED
        assert spr.read_final(episode) == DRAFT  # 舊的定稿留著，直到他再按一次

    def test_stale_page_cannot_finalize_a_version_he_did_not_see(self, episode):
        _write(episode / "repurpose" / "fb.md", "skill 剛重寫的新版\n")
        with pytest.raises(spr.SaveError) as error:
            spr.finalize(episode, spr.sha(DRAFT))
        assert error.value.code == "conflict"
        assert spr.read_final(episode) is None

    def test_no_draft_no_final(self, tmp_path):
        with pytest.raises(spr.SaveError) as error:
            spr.finalize(tmp_path)
        assert error.value.code == "missing"


class TestMarkLinks:
    def test_link_is_kept_with_the_mark_and_dropped_with_it(self, tmp_path):
        ed.write_mark(tmp_path, "spotify", True)
        ed.write_mark(tmp_path, "fb_post", True, url=" https://www.facebook.com/x/posts/1 ")
        assert ed.read_mark_links(tmp_path) == {"fb_post": "https://www.facebook.com/x/posts/1"}
        ed.write_mark(tmp_path, "spotify", False)  # 動別的標記不會弄掉貼文網址
        assert ed.read_mark_links(tmp_path) == {"fb_post": "https://www.facebook.com/x/posts/1"}
        ed.write_mark(tmp_path, "fb_post", False)
        assert ed.read_mark_links(tmp_path) == {}
        doc = json.loads((tmp_path / ed.MARKS_PATH).read_text(encoding="utf-8"))
        assert "links" not in doc

    def test_only_http_links_are_stored(self, tmp_path):
        with pytest.raises(ValueError):
            ed.write_mark(tmp_path, "fb_post", True, url="javascript:alert(1)")
        assert ed.read_marks(tmp_path) == {}


# ── 路由 ─────────────────────────────────────────────────────────────────────


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.delenv("WEB_PASSWORD", raising=False)
    monkeypatch.delenv("WEB_SECRET", raising=False)
    monkeypatch.setenv("DISABLE_ROBIN", "1")
    monkeypatch.setenv("NAKAMA_CAROUSEL_AUTORUN", "0")
    monkeypatch.setenv("VAULT_PATH", str(tmp_path / "vault"))
    monkeypatch.setenv("PODCAST_EPISODES_ROOT", str(tmp_path / "Footages"))
    monkeypatch.setenv("NAKAMA_DOC_INDEX_DB_PATH", str(tmp_path / "doc_index.db"))

    import thousand_sunny.app as app_module
    import thousand_sunny.auth as auth_module
    import thousand_sunny.routers.social_post_review as page_module

    importlib.reload(auth_module)
    importlib.reload(page_module)
    importlib.reload(app_module)
    return TestClient(app_module.app, follow_redirects=False)


def _url(episode: str, tail: str = "") -> str:
    return f"/bridge/social-post/{quote(episode, safe='')}{tail}"


class TestPage:
    @pytest.fixture
    def episode(self, tmp_path: Path) -> Path:
        d = tmp_path / "Footages" / EP
        _write(d / "transcript_prose.md", "x")
        _write(d / "repurpose" / "fb.md", DRAFT)
        return d

    @pytest.fixture(autouse=True)
    def started(self, monkeypatch) -> list[Path]:
        """IG 圖卡的背景開工換成記錄：這裡只鎖「什麼時候叫它」。"""
        from thousand_sunny import ig_cards_autostart

        calls: list[Path] = []

        def fake_start(episode_dir, **_kw):
            calls.append(Path(episode_dir))
            return ig_cards_autostart.STARTED

        monkeypatch.setattr(ig_cards_autostart, "start", fake_start)
        return calls

    def test_draft_without_brief(self, client, episode):
        r = client.get(_url(EP))
        assert r.status_code == 200
        html = r.text
        assert "你以為是手機把你滑到焦慮的。" in html
        assert "EP 編號・連結" in html  # 待補
        assert "這集沒有對過方向" in html
        assert "data-spr-publish>已發布<" in html and 'form="spr-save"' in html
        # 沒有快照就沒得比：分頁關著
        assert 'data-spr-tab="diff" aria-pressed="false" disabled' in html

    def test_brief_without_draft(self, client, tmp_path):
        d = tmp_path / "Footages" / "20260721 呂冠緯"
        _write(d / "transcript_prose.md", "x")
        _write(d / "social_brief.md", BRIEF)
        html = client.get(_url(d.name)).text
        assert "還沒有草稿" in html and "<textarea" not in html
        assert "學不會的那群孩子" in html and "AI 拿不走的兩件事" in html
        assert "<table>" in html and "寫作外包" in html
        assert "data-spr-publish>" not in html  # 沒草稿就沒有東西可以發

    def test_back_link_goes_to_the_linked_project_row(self, client, episode, tmp_path):
        _write(
            tmp_path / "vault" / "Projects" / "【Pod】謝伯讓.md",
            f"---\ntype: project\nstatus: active\nkind: podcast\nepisode: {EP}\n---\n",
        )
        html = client.get(_url(EP)).text
        assert f'href="/bridge/projects/{quote("【Pod】謝伯讓")}#dl-fb-post"' in html

    def test_unknown_episode_is_a_404_page_not_a_crash(self, client, episode):
        r = client.get(_url("20990101 沒有"))
        assert r.status_code == 404 and "找不到集數資料夾" in r.text

    def test_save_then_diff_shows_the_edit(self, client, episode):
        edited = DRAFT.replace("滑到焦慮", "滑到很焦慮")
        r = client.post(_url(EP, "/save"), data={"content": edited, "base_sha": spr.sha(DRAFT)})
        assert r.status_code == 303 and r.headers["location"].endswith("?saved=1")
        assert spr.read_draft(episode).text == edited
        html = client.get(_url(EP) + "?saved=1").text
        assert "已儲存" in html and "<ins>很</ins>" in html
        assert 'class="pjd-dl-c pjd-dl-c--you">1<' in html

    def test_conflict_keeps_what_he_typed_on_the_page(self, client, episode):
        _write(episode / "repurpose" / "fb.md", "skill 剛重寫的新版\n")
        r = client.post(
            _url(EP, "/save"), data={"content": "他在舊頁面上改的", "base_sha": spr.sha(DRAFT)}
        )
        assert r.status_code == 409
        assert "他在舊頁面上改的" in r.text and "沒有存進去" in r.text
        assert spr.read_draft(episode).text == "skill 剛重寫的新版\n"

    def test_mark_published_records_the_link_and_locks_the_draft(self, client, episode):
        link = "https://www.facebook.com/shosho/posts/123"
        r = client.post(_url(EP, "/mark"), data={"done": "1", "url": link})
        assert r.status_code == 303
        assert ed.read_mark_links(episode) == {"fb_post": link}
        html = client.get(_url(EP)).text
        assert f'href="{link}"' in html and "取消標記" in html and "readonly" in html
        assert 'form="spr-save"' not in html and "data-spr-publish>" not in html
        r = client.post(_url(EP, "/save"), data={"content": "偷改", "base_sha": spr.sha(DRAFT)})
        assert r.headers["location"].endswith("?err=published")
        assert spr.read_draft(episode).text == DRAFT

        client.post(_url(EP, "/mark"), data={"done": "0"})
        assert ed.read_marks(episode) == {} and ed.read_mark_links(episode) == {}

    def test_finalize_from_the_page(self, client, episode, started):
        html = client.get(_url(EP)).text
        assert "data-spr-final>" in html and 'name="ep"' in html  # 還是 EP??：一起填號碼
        r = client.post(_url(EP, "/finalize"), data={"base_sha": spr.sha(DRAFT), "ep": "127"})
        assert r.status_code == 303 and r.headers["location"].endswith("?saved=final")
        numbered = DRAFT.replace("EP??", "EP127")
        assert spr.read_final(episode) == numbered and spr.read_draft(episode).text == numbered
        assert started == [episode]  # 定稿鈕直接開工（修修 2026-12-22）
        html = client.get(_url(EP) + "?saved=final").text
        assert "IG 圖卡開始做了" in html and "data-spr-final>" not in html
        # 定稿後再改：定稿鈕回來；號碼已經填過，不再問
        edited = numbered.replace("滑到焦慮", "滑到很焦慮")
        client.post(_url(EP, "/save"), data={"content": edited, "base_sha": spr.sha(numbered)})
        html = client.get(_url(EP)).text
        assert "data-spr-final>" in html and "定稿後改過" in html and 'name="ep"' not in html

    @pytest.mark.parametrize("ep", ["", "abc", "12345", "0", "１２"])
    def test_finalize_needs_a_real_ep_number_while_the_post_says_ep_qq(
        self, client, episode, started, ep
    ):
        r = client.post(_url(EP, "/finalize"), data={"base_sha": spr.sha(DRAFT), "ep": ep})
        assert r.headers["location"].endswith("?err=ep")
        assert spr.read_final(episode) is None and spr.read_draft(episode).text == DRAFT
        assert started == []
        assert "EP 編號要填" in client.get(_url(EP) + "?err=ep").text

    def test_card_start_button_goes_back_to_the_workbench_row(self, client, episode, started):
        back = f"/bridge/projects/{quote('【Pod】謝伯讓')}#dl-carousel"
        r = client.post(_url(EP, "/ig-cards"), data={"back": back})
        assert r.status_code == 303 and r.headers["location"] == back
        assert started == [episode]
        for evil in (
            "https://evil.example/x",
            "//evil.example",
            "/bridge/other/x",
            "/bridge/projects/a/b",
        ):
            r = client.post(_url(EP, "/ig-cards"), data={"back": evil})
            assert r.headers["location"] == _url(EP)

    def test_finalize_on_a_stale_page_is_refused(self, client, episode):
        _write(episode / "repurpose" / "fb.md", "skill 剛重寫的新版\n")
        r = client.post(_url(EP, "/finalize"), data={"base_sha": spr.sha(DRAFT)})
        assert r.headers["location"].endswith("?err=final_conflict")
        assert spr.read_final(episode) is None
        assert "這次沒有定稿" in client.get(_url(EP) + "?err=final_conflict").text

    def test_publishing_also_finalizes(self, client, episode, started):
        client.post(_url(EP, "/mark"), data={"done": "1", "url": ""})
        assert spr.read_final(episode) == DRAFT
        assert started == [episode]  # 標記已發布也算定稿：圖卡也開工
        client.post(_url(EP, "/mark"), data={"done": "0"})
        assert started == [episode]

    def test_mark_without_link_is_fine_and_bad_link_is_refused(self, client, episode):
        r = client.post(_url(EP, "/mark"), data={"done": "1", "url": "not a url"})
        assert r.headers["location"].endswith("?err=url") and ed.read_marks(episode) == {}
        client.post(_url(EP, "/mark"), data={"done": "1", "url": ""})
        assert "fb_post" in ed.read_marks(episode) and ed.read_mark_links(episode) == {}

    def test_requires_login_when_a_password_is_set(self, monkeypatch, tmp_path, episode):
        monkeypatch.setenv("WEB_PASSWORD", "pw")
        monkeypatch.setenv("WEB_SECRET", "secret")
        monkeypatch.setenv("DISABLE_ROBIN", "1")
        monkeypatch.setenv("NAKAMA_CAROUSEL_AUTORUN", "0")
        monkeypatch.setenv("VAULT_PATH", str(tmp_path / "vault"))
        monkeypatch.setenv("PODCAST_EPISODES_ROOT", str(tmp_path / "Footages"))
        monkeypatch.delenv("NAKAMA_DEV_AUTH_BYPASS", raising=False)
        import thousand_sunny.app as app_module
        import thousand_sunny.auth as auth_module
        import thousand_sunny.routers.social_post_review as page_module

        importlib.reload(auth_module)
        importlib.reload(page_module)
        importlib.reload(app_module)
        locked = TestClient(app_module.app, follow_redirects=False)
        assert locked.get(_url(EP)).headers["location"].startswith("/login?next=")
        r = locked.post(_url(EP, "/save"), data={"content": "x", "base_sha": spr.sha(DRAFT)})
        assert r.status_code == 302 and spr.read_draft(episode).text == DRAFT
        r = locked.post(_url(EP, "/mark"), data={"done": "1"})
        assert r.status_code == 302 and ed.read_marks(episode) == {}
        # 還原成沒密碼的模組狀態，不影響後面的測試
        monkeypatch.delenv("WEB_PASSWORD")
        monkeypatch.delenv("WEB_SECRET")
        importlib.reload(auth_module)
        importlib.reload(page_module)
        importlib.reload(app_module)
