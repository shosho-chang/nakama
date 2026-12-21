"""發布審核：集數 → 這一集的成品 → 單支發布頁。

修修 2026-09-16：「在 Publish 那一邊，也是把所有的內容以 Project 來做分類……點進去之後
再顯示說裡面有哪些內容已經 Ready for Publish。然後再點進去，才是 publish 的畫面。」

修修 2026-12-21：「這幾個頁面應該是要審核、要整合的才對啊」——`/bridge/publish` 現在就是
發布排程：集數分頁取代原本的集數清單，單集那一頁取代「這一集有哪些成品」（還缺什麼照樣
寫出來），舊的 `/bridge/publish/<集數>` 導過去。單支發布頁不變，是這一集的「發布」關卡。
"""

from __future__ import annotations

import importlib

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
    `/calendar` 則是靠 app.py 先 include publish_calendar 擋在前面。這一條把兩件
    事都鎖住——它們一旦被吃掉，症狀是月曆頁變成「找不到這一集」，很難聯想到路由。
    """
    calendar = env.get("/bridge/publish/calendar")
    assert calendar.status_code == 200
    assert "20991231" not in calendar.text

    # /vault-thumb 沒帶參數會是 4xx，但必須是它自己的 handler 回的，不是 404 集數
    vault_thumb = env.get("/bridge/publish/vault-thumb")
    assert vault_thumb.status_code != 404 or "沒有登錄的成品" not in vault_thumb.text


def test_cut_page_still_opens_with_the_episode_bar(env):
    """第三層是這一集的「發布」關卡：頂端的集數列可以回這一集、跳其他關卡。"""
    r = env.get(f"/bridge/publish/{EP_A}/punch-L03")
    assert r.status_code == 200
    assert 'class="eb"' in r.text
    assert 'aria-current="step"><b>發布</b>' in r.text
    assert 'id="statusTag" data-status="draft"' in r.text
    assert "還沒上傳" in r.text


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
