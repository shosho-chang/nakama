"""發布審核：集數 → 這一集的成品 → 單支發布頁。

修修 2026-09-16：「在 Publish 那一邊，也是把所有的內容以 Project 來做分類……點進去之後
再顯示說裡面有哪些內容已經 Ready for Publish。然後再點進去，才是 publish 的畫面。」

修修 2026-12-21：「這幾個頁面應該是要審核、要整合的才對啊」——`/bridge/publish` 現在就是
發布排程：集數分頁取代原本的集數清單，單集那一頁取代「這一集有哪些成品」（還缺什麼照樣
寫出來），舊的 `/bridge/publish/<集數>` 導過去。單支發布頁不變，是這一集的「發布」關卡。
"""

from __future__ import annotations

import importlib
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

PASSWORD = "test-web-password"
SECRET = "test-web-secret"

EP_A = "20260901 蘇予昕"
EP_B = "20260805 林之晨"


@pytest.fixture
def env(monkeypatch, tmp_path):
    """兩集、四支成品：一支齊備、一支缺描述、一支缺成品檔、一支已上架。"""
    vault = tmp_path / "vault"
    (vault / "thumbs").mkdir(parents=True)
    (vault / "thumbs" / "cover.png").write_bytes(b"png")
    # 排程只列沒封存的專案連到的集數（修修 2026-12-21：封存專案＝這集做完了）
    (vault / "Projects").mkdir()
    for name, episode in (("【Pod】蘇予昕", EP_A), ("【Pod】林之晨", EP_B)):
        (vault / "Projects" / f"{name}.md").write_text(
            f"---\ntype: project\nstatus: active\nepisode: {episode}\n---\n", encoding="utf-8"
        )

    exports = {}
    for episode, cuts in ((EP_A, ("punch-L03", "punch-L02", "ghost-L09")), (EP_B, ("punch-L04",))):
        d = tmp_path / episode / "highlights" / "exports"
        d.mkdir(parents=True)
        for cut in cuts:
            path = d / f"{cut}.mp4"
            if cut != "ghost-L09":  # 這一支的檔案故意不存在
                path.write_bytes(b"video")
            exports[(episode, cut)] = path

    monkeypatch.setenv("WEB_PASSWORD", PASSWORD)
    monkeypatch.setenv("WEB_SECRET", SECRET)
    monkeypatch.delenv("NAKAMA_DEV_AUTH_BYPASS", raising=False)
    monkeypatch.setenv("DISABLE_ROBIN", "1")
    monkeypatch.setenv("VAULT_PATH", str(vault))
    monkeypatch.setenv("DB_PATH", str(tmp_path / "state.db"))
    monkeypatch.setenv("PODCAST_EPISODES_ROOT", str(tmp_path))
    monkeypatch.setenv("NAKAMA_DOC_INDEX_DB_PATH", str(tmp_path / "doc_index.db"))
    monkeypatch.setenv("NAKAMA_EPISODE_FOLDER_RECONCILE", "0")

    import thousand_sunny.app as app_module
    import thousand_sunny.auth as auth_module
    import thousand_sunny.routers.publish_review as pub_module
    import thousand_sunny.routers.publish_schedule as schedule_module
    from shared import release_store

    importlib.reload(auth_module)
    importlib.reload(pub_module)
    importlib.reload(schedule_module)
    importlib.reload(app_module)
    importlib.reload(release_store)

    def seed(episode: str, cut: str, **target) -> None:
        rid = release_store.register_release(
            episode, cut, "long", str(exports[(episode, cut)]), work_title=f"{cut} 工作代號"
        )
        tid = release_store.ensure_target(rid, "youtube")
        if target:
            release_store.update_target(tid, **target)

    seed(
        EP_A,
        "punch-L03",
        title="退休不會解脫的幻覺",
        description="描述在這裡",
        thumbnail_path="thumbs/cover.png",
    )
    seed(EP_A, "punch-L02", title="你怕的不是失敗", thumbnail_path="thumbs/cover.png")
    seed(EP_A, "ghost-L09", title="沒有成品檔", description="x", thumbnail_path="thumbs/cover.png")
    seed(
        EP_B,
        "punch-L04",
        title="拖延不是懶",
        description="x",
        thumbnail_path="thumbs/cover.png",
        status="published",
        url="https://youtu.be/abc",
    )

    client = TestClient(app_module.app, follow_redirects=False)
    client.cookies.set("nakama_auth", auth_module.make_token(PASSWORD))
    return client


def test_root_is_the_schedule_with_a_tab_per_episode(env):
    """第一層是集數：`/bridge/publish` 的集數分頁，資料庫裡有成品的集數都在。"""
    r = env.get("/bridge/publish")
    assert r.status_code == 200
    body = r.text
    assert "<h1>全部集數</h1>" in body
    assert ">蘇予昕</a>" in body and ">林之晨</a>" in body
    assert "ep=20260901+%E8%98%87%E4%BA%88%E6%98%95" in body


def test_episode_page_says_what_each_cut_is_missing(env):
    """單集要說得出「為什麼這支還不能發」，不是只標一個 PENDING。"""
    body = env.get("/bridge/publish", params={"ep": EP_A}).text

    assert "退休不會解脫的幻覺" in body
    assert "核准上傳" in body  # 齊備的那支
    assert "還缺：描述" in body  # 缺描述的那支
    assert "還缺：成品檔" in body  # 缺成品檔的那支


def test_episode_page_links_into_the_single_cut_publish_screen(env):
    body = env.get("/bridge/publish", params={"ep": EP_A}).text

    assert "/bridge/publish/20260901%20%E8%98%87%E4%BA%88%E6%98%95/punch-L03" in body


def test_episode_page_marks_already_published(env):
    body = env.get("/bridge/publish", params={"ep": EP_B}).text

    assert "已發布" in body
    assert "已上架" not in body  # 用語統一：上傳了是「已上傳」，公開了才是「已發布」


def test_old_episode_url_goes_to_the_single_episode_schedule(env):
    r = env.get(f"/bridge/publish/{EP_A}")
    assert r.status_code == 303
    assert r.headers["location"] == "/bridge/publish?ep=20260901+%E8%98%87%E4%BA%88%E6%98%95"


def test_unknown_episode_is_404_not_an_empty_page(env):
    assert env.get("/bridge/publish", params={"ep": "20991231 nobody"}).status_code == 404


def test_single_segment_routes_are_not_swallowed_by_the_episode_route(env):
    """`/{episode}` 只吃一段，會跟同前綴下的固定單段路徑相撞。

    FastAPI 照註冊順序比對，所以 `/{episode}` 必須留在 publish_review 的最後；
    `/calendar`（舊的發布月曆，導到月曆檢視）則是靠 app.py 先 include publish_schedule
    擋在前面。一旦被吃掉，症狀是它被導到「?ep=calendar」，很難聯想到路由。
    """
    calendar = env.get("/bridge/publish/calendar", params={"month": "2026-09"})
    assert calendar.status_code == 303
    assert calendar.headers["location"] == "/bridge/publish?ep=all&view=month&month=2026-09"

    # /vault-thumb 沒帶參數會是 4xx，但必須是它自己的 handler 回的，不是 404 集數
    vault_thumb = env.get("/bridge/publish/vault-thumb")
    assert vault_thumb.status_code != 404 or "沒有登錄的成品" not in vault_thumb.text


def test_cut_page_still_opens_with_the_episode_bar(env):
    """單支發布頁頂端有集數列：回這一集，以及這一集還有什麼在等你。"""
    r = env.get(f"/bridge/publish/{EP_A}/punch-L03")
    assert r.status_code == 200
    crumb = '<p class="eb sho-mono"><a class="sho-lk" href="/bridge/projects/'
    assert crumb in r.text and "← 蘇予昕" in r.text
    # 在內容欄裡、標題上面，不是頂端另外一整條
    assert r.text.index('<header class="pcu-head">') < r.text.index(crumb) < r.text.index("<h1>")
    assert 'id="statusTag" data-status="draft"' in r.text
    assert "還沒上傳" in r.text


def test_auto_message_shows_on_reels_only(env):
    """Reels 也在 FB、IG 上；橫式只發 YouTube，用不到自動私訊。"""
    from shared import release_store

    clip = release_store.get_release(EP_A, "punch-L03")["file_path"]
    short = release_store.register_release(EP_A, "punch-S01", "short", clip, work_title="短片")
    target = release_store.ensure_target(short, "youtube")
    block = 'aria-label="自動私訊"'
    assert block in env.get(f"/bridge/publish/{EP_A}/punch-S01").text
    # IG、FB 的描述會多的那一句，發之前就看得到
    ask = "在底下留言「安全感」，我把連結傳給你。"
    post = Path(clip).parents[2] / "repurpose" / "fb.md"
    post.parent.mkdir()
    post.write_text(f"貼文\n\n{ask}\n", encoding="utf-8")
    release_store.update_target(target, title="短片", description="介紹")
    html = env.get(f"/bridge/publish/{EP_A}/punch-S01").text
    assert f"<b>IG、FB 多這一句</b>{ask}" in html
    assert "「安全感」的自動私訊還沒設好" in html
    assert block not in env.get(f"/bridge/publish/{EP_A}/punch-L03").text


def test_cut_page_shows_a_utc_publish_time_in_taipei_time(env):
    """排程頁寫的是 UTC（Campaign Anchor）；單支發布頁要換成台北時間，不能直接切字串。"""
    from shared import release_store

    anchor = release_store.get_release_campaign_anchor(EP_A, "punch-L03")
    release_store.set_release_campaign_anchor(
        EP_A,
        "punch-L03",
        datetime(2099, 9, 8, 1, 0, tzinfo=timezone.utc),
        expected_anchor_token=anchor.expected_token,
    )
    html = env.get(f"/bridge/publish/{EP_A}/punch-L03").text
    assert 'name="at" value="2099-09-08T09:00"' in html


def test_cut_page_takes_the_time_planned_on_the_schedule(env):
    from shared.publish_plan import set_plan

    set_plan(EP_A, "long:punch-L02", datetime(2099, 9, 10, 12, 0, tzinfo=timezone.utc))
    assert 'value="2099-09-10T20:00"' in env.get(f"/bridge/publish/{EP_A}/punch-L02").text
    # 已經過了的時間不帶入，讓他重選
    set_plan(EP_A, "long:punch-L02", datetime(2026, 1, 10, 12, 0, tzinfo=timezone.utc))
    assert 'name="at" value=""' in env.get(f"/bridge/publish/{EP_A}/punch-L02").text


def test_cut_page_shows_the_copy_and_the_same_publish_time_block(env):
    """2026-12-21：標題、描述在「標題與封面」改，這一頁沒有文案輸入框。
    2026-12-24：發布時間跟圖卡、FB 貼文同一塊，按了先確認。"""
    html = env.get(f"/bridge/publish/{EP_A}/punch-L03").text
    assert 'name="title"' not in html and 'name="description"' not in html
    assert '<p class="pcu-title">退休不會解脫的幻覺</p>' in html
    assert '<div class="pcu-desc-ro">描述在這裡</div>' in html
    assert ">排定發布</button>" in html and ">現在發布</button>" in html
    assert "上傳之後描述就鎖定了" in html
    assert "Campaign Anchor" not in html and "Dispatcher" not in html
    # 沒有描述：按鈕停用並說缺什麼
    missing = env.get(f"/bridge/publish/{EP_A}/punch-L02").text
    assert "先寫描述" in missing and "disabled>排定發布</button>" in missing


@pytest.fixture
def uploads(monkeypatch, tmp_path):
    import thousand_sunny.routers.publish_review as pub_module

    (tmp_path / "rt").mkdir()
    (tmp_path / "rt" / "youtube_token.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(pub_module, "_upload_data_dir", lambda: tmp_path / "rt")
    spawned = []
    monkeypatch.setattr(
        pub_module, "_spawn_upload_worker", lambda *a: spawned.append(a) or tmp_path / "log"
    )
    return spawned


def _target() -> dict:
    from shared import release_store

    return release_store.get_release(EP_A, "punch-L03")["targets"][0]


def test_choosing_a_time_uploads_now_and_gives_youtube_that_time(env, uploads):
    from shared.publish_plan import get_plans, set_plan

    set_plan(EP_A, "long:punch-L03", datetime(2099, 1, 1, 0, 0, tzinfo=timezone.utc))
    url = f"/bridge/publish/{EP_A}/punch-L03/approve-upload"
    r = env.post(url, data={"op": "schedule", "at": "2099-01-02T12:00"})
    assert r.status_code == 303 and len(uploads) == 1
    target = _target()
    assert target["status"] == "approved"
    assert target["publish_at"].startswith("2099-01-02T04:00")
    assert get_plans(EP_A) == {}  # 排程頁先記的時間換成這一個，不留兩個


def test_publish_now_means_public_once_it_is_ready(env, uploads):
    from scripts.publish_upload import build_insert_body, publish_time_reached

    r = env.post(f"/bridge/publish/{EP_A}/punch-L03/approve-upload", data={"op": "now"})
    assert r.status_code == 303 and len(uploads) == 1
    target = _target()
    assert publish_time_reached(target)
    body = build_insert_body(target, {"cut_id": "punch-L03"})
    assert body["status"]["privacyStatus"] == "private" and "publishAt" not in body["status"]


@pytest.mark.parametrize(
    ("data", "why"),
    [
        ({"op": "schedule", "at": ""}, "還沒選時間"),
        ({"op": "schedule", "at": "2026-01-02T12:00"}, "15 分鐘以後"),
    ],
)
def test_a_bad_time_uploads_nothing(env, uploads, data, why):
    r = env.post(f"/bridge/publish/{EP_A}/punch-L03/approve-upload", data=data)
    assert r.status_code == 409 and why in r.json()["detail"]
    assert uploads == [] and _target()["status"] == "draft"


def test_the_old_copy_save_route_is_gone(env):
    r = env.post(
        f"/bridge/publish/{EP_A}/punch-L03/save",
        data={"title": "x", "description": "y", "publish_at_local": ""},
    )
    assert r.status_code in (404, 405)


def test_upload_uses_the_stored_copy_and_applies_the_planned_time(env, monkeypatch, tmp_path):
    """上傳不收表單文案；排程頁排了時間、這一支還沒設，就在上傳前套上去。"""
    import thousand_sunny.routers.publish_review as pub_module
    from shared import release_store
    from shared.publish_plan import set_plan

    (tmp_path / "rt").mkdir()
    (tmp_path / "rt" / "youtube_token.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(pub_module, "_upload_data_dir", lambda: tmp_path / "rt")
    spawned = []
    monkeypatch.setattr(
        pub_module, "_spawn_upload_worker", lambda *a: spawned.append(a) or tmp_path / "log"
    )
    future = datetime(2099, 1, 2, 4, 0, tzinfo=timezone.utc)
    set_plan(EP_A, "long:punch-L03", future)

    r = env.post(
        f"/bridge/publish/{EP_A}/punch-L03/approve-upload",
        data={"title": "不該被存進去", "description": "也不該"},
    )

    assert r.status_code == 303 and spawned
    target = release_store.get_release(EP_A, "punch-L03")["targets"][0]
    assert target["title"] == "退休不會解脫的幻覺"
    assert target["description"] == "描述在這裡"
    assert target["publish_at"].startswith("2099-01-02T04:00")


def test_upload_without_a_title_is_refused(env, monkeypatch, tmp_path):
    import thousand_sunny.routers.publish_review as pub_module
    from shared import release_store

    rel = release_store.get_release(EP_A, "punch-L03")
    release_store.update_target(rel["targets"][0]["id"], title="")
    monkeypatch.setattr(
        pub_module,
        "_spawn_upload_worker",
        lambda *a: (_ for _ in ()).throw(AssertionError("沒標題不該上傳")),
    )
    r = env.post(f"/bridge/publish/{EP_A}/punch-L03/approve-upload")
    assert r.status_code == 409 and "還沒有標題" in r.text


def test_login_is_still_required(monkeypatch, tmp_path):
    monkeypatch.setenv("WEB_PASSWORD", PASSWORD)
    monkeypatch.setenv("WEB_SECRET", SECRET)
    monkeypatch.delenv("NAKAMA_DEV_AUTH_BYPASS", raising=False)
    monkeypatch.setenv("DISABLE_ROBIN", "1")
    monkeypatch.setenv("VAULT_PATH", str(tmp_path))
    monkeypatch.setenv("DB_PATH", str(tmp_path / "state.db"))

    import thousand_sunny.app as app_module
    import thousand_sunny.auth as auth_module
    import thousand_sunny.routers.publish_review as pub_module

    importlib.reload(auth_module)
    importlib.reload(pub_module)
    importlib.reload(app_module)
    client = TestClient(app_module.app, follow_redirects=False)

    assert client.get(f"/bridge/publish/{EP_A}").status_code == 302
    assert client.get("/bridge/publish").status_code == 302


def _uploaded(env_client, **fields) -> None:
    from shared import release_store

    t = next(
        x
        for x in release_store.get_release(EP_A, "punch-L03")["targets"]
        if x["platform"] == "youtube"
    )
    release_store.update_target(t["id"], status="uploaded", video_id="vid123", **fields)


def test_uploaded_private_cut_can_be_scheduled_from_here(env):
    """修修 2026-12-22：YouTube 早就設公開，這邊還寫「還沒排」。上傳之後這一區講的是
    YouTube 上的真相；還沒公開就在這裡排時間或公開。"""
    _uploaded(
        env, platform_privacy_status="private", last_reconciled_at="2026-12-18T15:44:37+00:00"
    )
    html = env.get(f"/bridge/publish/{EP_A}/punch-L03").text
    assert "影片在 YouTube 上了，目前是私人" in html and "還沒排" not in html
    assert "/punch-L03/youtube-time" in html and ">現在發布</button>" in html
    assert "/punch-L03/check" in html and "現在確認" in html
    assert "2026-12-18 23:44" in html  # 最後確認寫台北時間，不是 UTC


def test_uploaded_and_scheduled_cut_shows_the_time_and_can_change_it(env, monkeypatch):
    import thousand_sunny.routers.publish_review as pub_module

    _uploaded(
        env, platform_privacy_status="private", platform_publish_at="2099-12-25T12:00:00+00:00"
    )
    html = env.get(f"/bridge/publish/{EP_A}/punch-L03").text
    assert "12/25" in html and "20:00<em>已排定</em>" in html and "取消排定" in html
    asked = []
    monkeypatch.setattr(
        pub_module.youtube_status,
        "change_time",
        lambda ep, cut, at, *, public: asked.append((cut, at, public)),
    )
    url = f"/bridge/publish/{EP_A}/punch-L03/youtube-time"
    assert env.post(url, data={"op": "set", "at": "2099-12-26T20:00"}).status_code == 303
    assert env.post(url, data={"op": "clear"}).status_code == 303
    assert env.post(url, data={"op": "now"}).status_code == 303
    later = datetime(2099, 12, 26, 12, 0, tzinfo=timezone.utc)
    assert asked == [
        ("punch-L03", later, False),
        ("punch-L03", None, False),
        ("punch-L03", None, True),
    ]


def test_youtube_not_answering_is_said_in_words(env, monkeypatch):
    import thousand_sunny.routers.publish_review as pub_module

    def offline(*_a, **_k):
        raise TimeoutError("timed out")

    _uploaded(env, platform_privacy_status="private")
    monkeypatch.setattr(pub_module.youtube_status, "change_time", offline)
    r = env.post(f"/bridge/publish/{EP_A}/punch-L03/youtube-time", data={"op": "now"})
    assert r.status_code == 409 and "YouTube 沒有收到" in r.json()["detail"]


def test_published_cut_says_published(env):
    _uploaded(env, platform_privacy_status="public")
    html = env.get(f"/bridge/publish/{EP_A}/punch-L03").text
    assert "已公開" in html
    assert ">現在發布</button>" not in html and ">排定發布</button>" not in html


def test_check_asks_youtube_and_goes_back(env, monkeypatch):
    _uploaded(env, platform_privacy_status="private")
    asked = []
    monkeypatch.setattr(
        "thousand_sunny.youtube_status.check_one",
        lambda ep, cut: asked.append((ep, cut)) or {"ok": True},
    )
    back = "/bridge/projects/%E3%80%90Pod%E3%80%91%E8%98%87%E4%BA%88%E6%98%95#dl-full-youtube"
    r = env.post(f"/bridge/publish/{EP_A}/punch-L03/check", data={"back": back})
    assert r.status_code == 303 and r.headers["location"] == back
    assert asked == [(EP_A, "punch-L03")]

    for evil in (
        "https://evil.example/x",
        "//evil.example",
        "/bridge/projects/a/b",
        "/bridge/projects/x?y=1",
    ):
        r = env.post(f"/bridge/publish/{EP_A}/punch-L03/check", data={"back": evil})
        assert (
            r.headers["location"]
            == "/bridge/publish/20260901%20%E8%98%87%E4%BA%88%E6%98%95/punch-L03"
        )


def test_check_needs_an_uploaded_video(env):
    r = env.post(f"/bridge/publish/{EP_A}/punch-L03/check", data={})
    assert r.status_code == 409


def test_right_after_pressing_the_buttons_give_way_to_the_time(env, uploads):
    """按了排定發布、背景程式還沒接手：兩顆按鈕還在的話，看起來像沒按到。"""
    from shared import release_store

    page = f"/bridge/publish/{EP_A}/punch-L03"
    env.post(f"{page}/approve-upload", data={"op": "schedule", "at": "2099-01-02T12:00"})
    html = env.get(page).text
    assert "12:00<em>上傳中</em>" in html and ">排定發布</button>" not in html
    # 兩分鐘還沒接手＝背景程式沒跑起來，按鈕放回來讓他再按
    with release_store._get_conn() as conn:
        conn.execute("UPDATE release_targets SET updated_at = '2026-01-01T00:00:00+00:00'")
    assert ">排定發布</button>" in env.get(page).text
