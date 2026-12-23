"""gateway/handlers/sanji_event.py — Sanji 建社群活動流程測試。

執行端（freedom-fleet ``fleet.events``）一律 patch ``sanji_event.fleet_events.run``；
LLM 一律 patch ``sanji_event.ask``。不打任何真網路 / 真模型 / 子行程。
"""

from __future__ import annotations

import base64
import json
import types
from datetime import datetime
from unittest.mock import MagicMock, patch

import pytest

from gateway.handlers import sanji_event
from gateway.handlers.sanji import SanjiHandler
from shared.fleet_events import FleetEventsError
from tests import sanji_fake_calendar

TZ = sanji_event.TZ
FIXED_NOW = datetime(2026, 11, 13, 10, 0, tzinfo=TZ)  # 星期五

COPY = "這個月我們一起讀《原子習慣》。\n\n一起聊聊怎麼讓好習慣自動發生！"
POST_TITLE = "一起來讀《原子習慣》"
POST_COPY = "這次讀書會一起聊《原子習慣》，歡迎按「會去」！"
RAW = (
    "幫我建活動\n【社群貼文】\n發在：測試船塢\n"
    f"貼文標題：{POST_TITLE}\n公告信：不要\n貼文內文：\n{POST_COPY}\n\n"
    "【活動】\n活動名稱：六月讀書會《原子習慣》\n"
    f"時間：11/28 晚上八點到十點\n形式：線上\n活動介紹：\n{COPY}"
)
IMAGE_LINE = (
    "[附件圖片] atomic habits.jpg https://files.slack.com/files-pri/T1-F1/atomic.jpg image/jpeg"
)
COVER_URL = "https://fleet.shosho.tw/wp-content/uploads/c.jpg"
ZOOM_URL = "https://zoom.us/j/111?pwd=x"
PERMALINK = "https://fleet.shosho.tw/portal/space/test-dock/post/p-1"


def _llm_json(**overrides) -> str:
    data = {
        "title": "六月讀書會《原子習慣》",
        "space": "test-dock",
        # LLM 把雙換行吃成單換行 → 守門要能找回原文片段
        "description": "這個月我們一起讀《原子習慣》。\n一起聊聊怎麼讓好習慣自動發生！",
        "start": "2026-11-28T20:00:00+08:00",
        "end": "2026-11-28T22:00:00+08:00",
        "duration_min": None,
        "kind": "book_club",
        "is_online": True,
        "location": "",
        "address": "",
        "cover_location_label": "",
        "cover_eyebrow": "Captain's Book Club",
        "cover_headline_lines": ["六月選書"],
        "illustration_topic": "",
        "send_announcement_email": False,
        "slug": "",
        "post_title": POST_TITLE,
        "post_message": POST_COPY,
    }
    data.update(overrides)
    return json.dumps(data, ensure_ascii=False)


# ── freedom-fleet 執行端 stub ─────────────────────────────────────────────


@pytest.fixture
def ext(monkeypatch):
    """``ext.calls``：指令順序；``ext.payloads[cmd]``：最後一次輸入；``ext.fail[cmd]``：注入錯誤。"""
    calls: list[str] = []
    payloads: dict[str, dict] = {}
    fail: dict[str, Exception] = {}
    outputs = {
        "cover": {"ok": True, "media_id": 55, "url": COVER_URL, "note": ""},
        "zoom": {"ok": True, "id": 111, "join_url": ZOOM_URL},
        "post": {
            "ok": True,
            "feed_id": 900,
            "feed_slug": "p-1",
            "event_id": 7,
            "report_id": 8,
            "permalink": PERMALINK,
        },
    }

    def fake_run(command, payload):
        calls.append(command)
        payloads[command] = payload
        if command in fail:
            raise fail[command]
        return dict(outputs[command])

    monkeypatch.setattr(sanji_event.fleet_events, "run", fake_run)
    monkeypatch.setattr(sanji_event, "_now", lambda: FIXED_NOW)
    monkeypatch.setenv("SANJI_SLACK_BOT_TOKEN", "xoxb-sanji")
    gcal = sanji_fake_calendar.install(monkeypatch)
    return types.SimpleNamespace(
        calls=calls, payloads=payloads, fail=fail, outputs=outputs, gcal=gcal
    )


def _start(llm_replies, text=RAW, *, book_cover_answered=True):
    """預設的測試活動是「沒附書封的讀書會」，確認前 Sanji 會先問書封。

    跟書封無關的測試預設當作已經回過「不用書封」（``book_cover_answered``）；
    要測問書封這一步就傳 False。
    """
    with patch.object(sanji_event, "ask", side_effect=list(llm_replies)) as m_ask:
        resp = SanjiHandler().handle("general", text, "U_XS")
    if book_cover_answered and resp.continuation:
        resp.continuation.state["no_book_cover"] = True
    return resp, m_ask


def _cont(state, text, llm_replies=()):
    with patch.object(sanji_event, "ask", side_effect=list(llm_replies)) as m_ask:
        resp = SanjiHandler().continue_flow("event_draft", state, text, "U_XS")
    return resp, m_ask


def _assert_json_safe(state):
    assert json.loads(json.dumps(state)) == state


def _http_ok(content=b"JPEGDATA", ctype="image/jpeg"):
    r = MagicMock()
    r.content = content
    r.headers = {"content-type": ctype}
    r.raise_for_status.return_value = None
    return r


# ── 觸發 ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "text",
    ["幫我建活動", "建立活動：讀書會", "新增活動", "下週開活動", "活動草稿", "幫我開一場直播"],
)
def test_trigger_keywords(text):
    assert sanji_event.is_event_request(text)


@pytest.mark.parametrize("text", ["最近很累", "這是公開活動嗎", "活動好玩嗎"])
def test_non_trigger(text):
    assert not sanji_event.is_event_request(text)


def test_normal_chat_unchanged(ext):
    with (
        patch("gateway.handlers.sanji.ask", return_value="Sanji 的回覆") as chat_ask,
        patch.object(sanji_event, "ask") as event_ask,
    ):
        resp = SanjiHandler().handle("general", "最近很累", "U1")
    assert resp.text == "Sanji 的回覆"
    assert resp.continuation is None
    chat_ask.assert_called_once()
    event_ask.assert_not_called()
    assert ext.calls == []


# ── 確認卡 ──────────────────────────────────────────────────────────────


def test_trigger_starts_flow_with_card_and_cover_preview(ext):
    resp, m_ask = _start([_llm_json()])

    m_ask.assert_called_once()
    kwargs = m_ask.call_args.kwargs
    assert kwargs["call_class"] == "interactive"
    assert "2026-11-13" in kwargs["prompt"] and "星期五" in kwargs["prompt"]
    assert RAW in kwargs["prompt"]

    # 資料齊了 → 先備好封面預覽（只做封面，不開 Zoom、不發活動）
    assert ext.calls == ["cover"]
    cover_in = ext.payloads["cover"]
    assert cover_in["eyebrow"] == "Captain's Book Club"
    assert cover_in["headline_lines"] == ["六月選書"]
    assert cover_in["date_label"] == "11/28（六）20:00・線上"
    assert cover_in["main_kind"] == "none"  # 讀書會沒附書封
    assert cover_in["filename"] == "sanji-cover-20261128.jpg"
    assert cover_in["kind"] == "book_club" and cover_in["is_online"] is True  # 米色底＋攝影機

    assert resp.continuation is not None and resp.continuation.flow_name == "event_draft"
    card = resp.text
    assert "六月讀書會《原子習慣》" in card
    assert "2026/11/28（六） 20:00–22:00" in card
    assert "Zoom" in card
    assert "發在：測試船塢" in card
    assert "報名：RSVP（會員按「會去」），按了才看得到會議連結" in card
    assert "公告信：不寄" in card
    assert f"預覽：{COVER_URL}" in card
    assert COPY in card
    assert "待審核" in card and "Approve Post" in card
    assert "「確認」" in card and "「取消」" in card
    _assert_json_safe(resp.continuation.state)
    assert resp.continuation.state["event"]["description"] == COPY


def test_missing_start_asks_only_for_it(ext):
    resp, _ = _start([_llm_json(start=None, end=None)])
    assert "【活動】日期和開始時間" in resp.text and "「確認」" not in resp.text
    assert "結束時間" not in resp.text  # 開始時間都沒有，先只問開始
    assert ext.calls == []  # 缺資料不做封面

    resp2, _ = _cont(resp.continuation.state, "確認")
    assert ext.calls == []
    assert "【活動】日期和開始時間" in resp2.text and resp2.continuation is not None


def test_paraphrased_description_is_dropped_and_asked(ext):
    """模型改寫了活動介紹：不採用、也不再把整則訊息塞進去（兩段式範本會混到貼文那段），改成追問。"""
    resp, _ = _start([_llm_json(description="本月共讀原子習慣，讓好習慣自動化！")])
    event = resp.continuation.state["event"]
    assert event["description"] == "" and event["missing"] == ["description"]
    assert "【活動】活動介紹" in resp.text
    assert "本月共讀" not in resp.text


def test_reply_to_description_question_is_used_verbatim_even_if_model_paraphrases(ext):
    resp, _ = _start([_llm_json(description="本月共讀原子習慣，讓好習慣自動化！")])
    resp2, _ = _cont(
        resp.continuation.state, COPY, [_llm_json(description="本月共讀原子習慣（改寫）")]
    )
    event = resp2.continuation.state["event"]
    assert event["description"] == COPY and event["description_fallback"] is True
    assert "我直接放你那則回覆的全文" in resp2.text
    assert event["post_message"] == POST_COPY  # 另一段不受影響


def test_paraphrased_post_message_is_dropped_and_asked(ext):
    resp, _ = _start([_llm_json(post_message="快來參加讀書會！")])
    event = resp.continuation.state["event"]
    assert event["post_message"] == "" and event["missing"] == ["post_message"]
    assert "【社群貼文】貼文內文" in resp.text


def test_json_retry_then_success(ext):
    resp, m_ask = _start(["抱歉我想一下", "```json\n" + _llm_json() + "\n```"])
    assert m_ask.call_count == 2
    assert "只回傳一個 JSON" in m_ask.call_args_list[1].kwargs["prompt"]
    assert resp.continuation is not None


def test_json_gives_up_with_friendly_message(ext):
    resp, m_ask = _start(["不是 JSON", "還是不是"])
    assert m_ask.call_count == 2
    assert resp.continuation is None
    assert "再傳一次" in resp.text


def test_cover_preview_failure_still_shows_card(ext):
    ext.fail["cover"] = FleetEventsError("字型不見了")
    resp, _ = _start([_llm_json()])
    assert "沒產生成功" in resp.text and "字型不見了" in resp.text
    assert resp.continuation is not None
    _assert_json_safe(resp.continuation.state)


# ── continue_flow ─────────────────────────────────────────────────────────


def test_cancel_ends_flow(ext):
    resp, _ = _start([_llm_json()])
    resp2, m_ask = _cont(resp.continuation.state, "取消")
    assert resp2.continuation is None
    m_ask.assert_not_called()
    assert ext.calls == ["cover"]  # 只有預覽，沒開 Zoom、沒發活動


def test_revision_updates_time_and_regenerates_cover(ext):
    resp, _ = _start([_llm_json()])
    resp2, m_ask = _cont(
        resp.continuation.state,
        "時間改成 9 點",
        [_llm_json(start="2026-11-28T21:00:00+08:00", end=None)],
    )
    prompt = m_ask.call_args.kwargs["prompt"]
    assert "時間改成 9 點" in prompt and "六月讀書會《原子習慣》" in prompt
    assert resp2.continuation.state["event"]["start"] == "2026-11-28T21:00:00+08:00"
    assert "21:00–23:00" in resp2.text
    assert resp2.continuation.state["event"]["description"] == COPY
    # 日期列變了 → 封面重做
    assert ext.calls == ["cover", "cover"]
    assert ext.payloads["cover"]["date_label"] == "11/28（六）21:00・線上"
    _assert_json_safe(resp2.continuation.state)


def test_revision_not_touching_cover_reuses_it(ext):
    resp, _ = _start([_llm_json()])
    _cont(resp.continuation.state, "要寄公告信", [_llm_json(send_announcement_email=True)])
    assert ext.calls == ["cover"]


def test_revision_cannot_paraphrase_existing_description(ext):
    resp, _ = _start([_llm_json()])
    resp2, _ = _cont(
        resp.continuation.state, "時間改成 9 點", [_llm_json(description="LLM 自己寫的新文案")]
    )
    assert resp2.continuation.state["event"]["description"] == COPY


def test_new_image_replaces_stored_image_and_redoes_cover(ext):
    with patch.object(sanji_event.httpx, "get", return_value=_http_ok()):
        resp, _ = _start([_llm_json()], text=RAW + "\n" + IMAGE_LINE)
        assert resp.continuation.state["image"]["name"] == "atomic habits.jpg"
        new_line = "[附件圖片] v2.png https://files.slack.com/files-pri/T1-F2/v2.png image/png"
        resp2, m_ask = _cont(resp.continuation.state, new_line)
    m_ask.assert_not_called()  # 只換圖不需要 LLM
    assert resp2.continuation.state["image"]["url"].endswith("v2.png")
    assert "v2.png" in resp2.text
    assert ext.calls == ["cover", "cover"]


# ── AI 插圖重畫（2026-12-03）─────────────────────────────────────────────

LIVE_TOPIC = "a cozy bedroom at night"


def _live(**overrides):
    return _llm_json(**{"kind": "live", "illustration_topic": LIVE_TOPIC, **overrides})


def test_illustration_topic_change_redraws_cover(ext):
    resp, _ = _start([_live()])
    resp2, _ = _cont(
        resp.continuation.state,
        "插圖改成一隻貓在看書",
        [_live(illustration_topic="a cat reading a book")],
    )
    assert resp2.continuation.state["event"]["illustration_topic"] == "a cat reading a book"
    assert ext.calls == ["cover", "cover"]
    assert ext.payloads["cover"]["illustration_topic"] == "a cat reading a book"
    assert "插圖改成" in resp2.text and "重畫插圖" in resp2.text  # 確認卡教她怎麼換
    _assert_json_safe(resp2.continuation.state)


def test_unrelated_revision_keeps_illustration_topic(ext):
    resp, _ = _start([_live()])
    # 改公告信時模型順手重寫了插圖英文 → 不採用、封面不重做
    resp2, _ = _cont(
        resp.continuation.state,
        "要寄公告信",
        [_live(send_announcement_email=True, illustration_topic="a calm bedroom at night")],
    )
    assert resp2.continuation.state["event"]["illustration_topic"] == LIVE_TOPIC
    assert ext.calls == ["cover"]


def test_copy_mentioning_draw_does_not_unlock_topic_change(ext):
    resp, _ = _start([_live()])
    resp2, _ = _cont(
        resp.continuation.state,
        "活動介紹改成：\n一起來畫畫",
        [_live(description="一起來畫畫", illustration_topic="people painting")],
    )
    assert resp2.continuation.state["event"]["illustration_topic"] == LIVE_TOPIC


@pytest.mark.parametrize("word", ["重畫插圖", "重畫", "再畫一張。"])
def test_redraw_word_redraws_same_topic_without_llm(ext, word):
    resp, _ = _start([_live()])
    resp2, m_ask = _cont(resp.continuation.state, word)
    m_ask.assert_not_called()
    assert ext.calls == ["cover", "cover"]
    assert ext.payloads["cover"]["illustration_topic"] == LIVE_TOPIC
    assert resp2.continuation.state["event"]["illustration_round"] == 1
    # 再回一次又重畫
    _cont(resp2.continuation.state, word)
    assert ext.calls == ["cover", "cover", "cover"]


def test_redraw_round_survives_later_revision(ext):
    resp, _ = _start([_live()])
    resp2, _ = _cont(resp.continuation.state, "重畫插圖")
    resp3, _ = _cont(resp2.continuation.state, "要寄公告信", [_live(send_announcement_email=True)])
    assert resp3.continuation.state["event"]["illustration_round"] == 1
    assert ext.calls == ["cover", "cover"]  # 改公告信不會再重畫


def test_redraw_on_book_club_explains_and_keeps_cover(ext):
    resp, _ = _start([_llm_json()])
    resp2, m_ask = _cont(resp.continuation.state, "重畫插圖")
    m_ask.assert_not_called()
    assert "讀書會的封面放書封" in resp2.text
    assert ext.calls == ["cover"]


def test_topic_change_replaces_attached_image_with_ai_illustration(ext):
    with patch.object(sanji_event.httpx, "get", return_value=_http_ok()):
        resp, _ = _start([_live()], text=RAW + "\n" + IMAGE_LINE)
    assert ext.payloads["cover"]["main_kind"] == "illustration"
    assert "main_image_b64" in ext.payloads["cover"]
    resp2, _ = _cont(
        resp.continuation.state,
        "插圖改成一隻貓在看書",
        [_live(illustration_topic="a cat reading a book")],
    )
    assert "image" not in resp2.continuation.state
    cover_in = ext.payloads["cover"]
    assert "main_image_b64" not in cover_in
    assert cover_in["illustration_topic"] == "a cat reading a book"


def test_redraw_word_replaces_attached_image(ext):
    with patch.object(sanji_event.httpx, "get", return_value=_http_ok()):
        resp, _ = _start([_live()], text=RAW + "\n" + IMAGE_LINE)
    resp2, _ = _cont(resp.continuation.state, "重畫插圖")
    assert "image" not in resp2.continuation.state
    assert "main_image_b64" not in ext.payloads["cover"]
    assert ext.payloads["cover"]["illustration_topic"] == LIVE_TOPIC


# ── 執行 ────────────────────────────────────────────────────────────────


def test_confirm_online_live_runs_in_order(ext):
    resp, _ = _start(
        [
            _llm_json(
                title="五月主題直播：睡眠",
                description="一起聊聊怎麼讓好習慣自動發生！",
                kind="live",
                cover_eyebrow="Live Room・五月主題",
                cover_headline_lines=["睡眠直播"],
                illustration_topic="a cozy bedroom at night",
            )
        ],
        text=RAW.replace("六月讀書會《原子習慣》", "五月主題直播：睡眠"),
    )
    assert "AI 生成插畫" in resp.text
    cover_in = ext.payloads["cover"]
    assert cover_in["main_kind"] == "illustration"
    assert cover_in["illustration_topic"] == "a cozy bedroom at night"
    assert cover_in["date_label"] == "11/28（六）20:00・線上直播"
    assert cover_in["kind"] == "live" and cover_in["is_online"] is True

    resp2, _ = _cont(resp.continuation.state, "確認")

    assert ext.calls == ["cover", "zoom", "post"]  # 封面沿用預覽，不重做
    assert ext.payloads["zoom"] == {
        "title": "五月主題直播：睡眠",
        "start": "2026-11-28T20:00:00+08:00",
        "duration_min": 120,
    }
    post = ext.payloads["post"]
    assert post["space"] == "test-dock"
    assert post["post_title"] == POST_TITLE
    assert post["message"] == POST_COPY
    assert post["send_announcement_email"] is False
    fe = post["event"]
    assert fe["venue_type"] == "online" and fe["online_meeting_url"] == ZOOM_URL
    assert fe["start_at"] == "2026-11-28 20:00:00" and fe["end_at"] == "2026-11-28 22:00:00"
    assert fe["timezone"] == "Asia/Taipei"
    assert fe["cover_url"] == COVER_URL
    assert fe["description_md"] == "一起聊聊怎麼讓好習慣自動發生！"
    assert "venue" not in fe

    assert resp2.continuation is None
    assert PERMALINK in resp2.text and COVER_URL in resp2.text and ZOOM_URL in resp2.text
    assert "待審核" in resp2.text and "Approve Post" in resp2.text
    assert "公告信" not in resp2.text


def test_in_person_meetup_skips_zoom(ext):
    resp, _ = _start(
        [
            _llm_json(
                title="台北小聚",
                kind="meetup",
                is_online=False,
                start="2026-08-09T14:00:00+08:00",
                end="2026-08-09T17:00:00+08:00",
                location="某咖啡廳",
                address="台北市大安區某路 1 號",
                cover_location_label="台北場",
                cover_eyebrow="whatever",
                cover_headline_lines=["台北小聚"],
                illustration_topic="friends meeting in a cafe",
            )
        ],
        text=RAW.replace("六月讀書會《原子習慣》", "台北小聚"),
    )
    card = resp.text
    assert "實體・某咖啡廳（台北市大安區某路 1 號）" in card
    assert "Fleet Meetup" in card  # 小標由程式定案
    assert "先抓" not in card
    assert ext.payloads["cover"]["date_label"] == "台北場・8/9（日）14:00"

    _cont(resp.continuation.state, "OK")
    assert ext.calls == ["cover", "post"]
    fe = ext.payloads["post"]["event"]
    assert fe["venue_type"] == "offline"
    assert fe["venue"] == "某咖啡廳" and fe["address"] == "台北市大安區某路 1 號"
    assert "online_meeting_url" not in fe


def test_announcement_email_on(ext):
    text = RAW.replace("公告信：不要", "公告信：要")
    resp, _ = _start([_llm_json(send_announcement_email=True)], text=text)
    assert "公告信：要寄，寄給這個 space 的全部成員" in resp.text
    resp2, _ = _cont(resp.continuation.state, "確認")
    assert ext.payloads["post"]["send_announcement_email"] is True
    assert "公告信會在核准後約 5 分鐘" in resp2.text


def test_book_club_with_image_sends_book_image(ext):
    with patch.object(sanji_event.httpx, "get", return_value=_http_ok()) as m_get:
        resp, _ = _start([_llm_json()], text=RAW + "\n" + IMAGE_LINE)
    assert "用你附的書封（atomic habits.jpg）" in resp.text
    assert m_get.call_args.args[0] == "https://files.slack.com/files-pri/T1-F1/atomic.jpg"
    assert m_get.call_args.kwargs["headers"] == {"Authorization": "Bearer xoxb-sanji"}
    assert m_get.call_args.kwargs["follow_redirects"] is True
    cover_in = ext.payloads["cover"]
    assert cover_in["main_kind"] == "book"
    assert base64.b64decode(cover_in["main_image_b64"]) == b"JPEGDATA"
    assert "illustration_topic" not in cover_in


def test_image_download_returns_html_continues_without_image(ext):
    html_resp = _http_ok(b"<!DOCTYPE html><html>login</html>", "text/html")
    with patch.object(sanji_event.httpx, "get", return_value=html_resp):
        resp, _ = _start([_llm_json()], text=RAW + "\n" + IMAGE_LINE)
    cover_in = ext.payloads["cover"]
    assert cover_in["main_kind"] == "none" and "main_image_b64" not in cover_in
    assert "下載不到" in resp.text


def test_cover_note_from_fleet_is_shown(ext):
    ext.outputs["cover"]["note"] = "AI 插畫這次沒生成成功，封面先不放主圖。"
    resp, _ = _start([_llm_json(kind="live", illustration_topic="x")])
    assert "沒生成成功" in resp.text


def test_cover_failure_at_preview_is_retried_on_confirm(ext):
    ext.fail["cover"] = FleetEventsError("timeout")
    resp, _ = _start([_llm_json()])
    del ext.fail["cover"]
    resp2, _ = _cont(resp.continuation.state, "確認")
    assert ext.calls == ["cover", "cover", "zoom", "post"]
    assert resp2.continuation is None


def test_post_failure_keeps_flow_and_retry_does_not_duplicate(ext):
    ext.fail["post"] = FleetEventsError("HTTP 403: forbidden")
    resp, _ = _start([_llm_json()])
    resp2, _ = _cont(resp.continuation.state, "確認")

    assert resp2.continuation is not None
    assert ZOOM_URL in resp2.text
    assert "發待審核活動" in resp2.text and "HTTP 403" in resp2.text
    assert "避免重複" not in resp2.text  # 明確被拒＝一定沒建
    state = resp2.continuation.state
    _assert_json_safe(state)
    assert state["progress"]["zoom"]["id"] == 111
    assert state["progress"]["cover"]["id"] == 55

    del ext.fail["post"]
    resp3, _ = _cont(state, "確認")
    assert ext.calls == ["cover", "zoom", "post", "post"]  # 不重開 Zoom、不重做封面
    assert resp3.continuation is None
    assert PERMALINK in resp3.text


def test_uncertain_post_failure_warns_about_duplicates(ext):
    ext.fail["post"] = FleetEventsError("逾時", maybe_done=True)
    resp, _ = _start([_llm_json()])
    resp2, _ = _cont(resp.continuation.state, "確認")
    assert "避免重複" in resp2.text and "測試船塢" in resp2.text
    assert resp2.continuation is not None


def test_zoom_failure_reports_and_keeps_flow(ext):
    ext.fail["zoom"] = FleetEventsError("ZoomError: 401 token")
    resp, _ = _start([_llm_json()])
    resp2, _ = _cont(resp.continuation.state, "確認")
    assert resp2.continuation is not None
    assert "Zoom" in resp2.text and "401 token" in resp2.text
    assert "post" not in ext.calls


def test_space_removed_from_list_refuses_on_confirm(ext, monkeypatch, tmp_path):
    """確認卡出了之後，討論區清單把那個 space 拿掉 → 確認時不建，改問討論區。"""
    resp, _ = _start([_llm_json()])
    spaces = tmp_path / "spaces.yaml"
    spaces.write_text("spaces:\n  - slug: book-club\n    label: 船長讀書會\n", encoding="utf-8")
    monkeypatch.setattr(sanji_event, "SPACES_PATH", spaces)
    resp2, _ = _cont(resp.continuation.state, "確認")
    assert "發在哪個討論區" in resp2.text and "船長讀書會" in resp2.text
    assert ext.calls == ["cover"]
    assert resp2.continuation is not None


def test_unknown_flow_raises_not_implemented():
    with pytest.raises(NotImplementedError):
        SanjiHandler().continue_flow("other_flow", {}, "hi", "U1")


def test_state_json_roundtrip_through_conversation_store(ext):
    from gateway.conversation_state import ConversationStore

    with patch.object(sanji_event.httpx, "get", return_value=_http_ok()):
        resp, _ = _start([_llm_json()], text=RAW + "\n" + IMAGE_LINE)
    store = ConversationStore(db_path=":memory:")
    store.start(
        thread_ts="1.0",
        channel="C1",
        user_id="U_XS",
        agent_name="sanji",
        flow_name="event_draft",
        state=resp.continuation.state,
    )
    assert store.get("1.0").state == resp.continuation.state


# ── 2026-11-13 上線實測修正 ───────────────────────────────────────────────


def test_strip_ai_footer():
    f = sanji_event.strip_ai_footer
    assert f("確認\n*Sent using* Claude") == "確認"
    assert f("時間改成晚上八點半 *Sent using* Claude") == "時間改成晚上八點半"
    assert f("文案第一行\n\n文案第二行") == "文案第一行\n\n文案第二行"
    assert f("This was sent using a boat") == "This was sent using a boat"


def test_confirm_with_ai_footer_executes(ext):
    resp, _ = _start([_llm_json()])
    resp2, m_ask = _cont(resp.continuation.state, "確認\n*Sent using* Claude")
    m_ask.assert_not_called()
    assert ext.calls.count("post") == 1
    assert resp2.continuation is None


# ── 網址（2026-11-16 UAT：vendor 預設網址又長又難辨識）──────────────────────


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        ("book_club", "2026-11-28-book-club"),
        ("live", "2026-11-28-live"),
        ("meetup", "2026-11-28-meetup"),
    ],
)
def test_default_slug_is_date_and_kind(kind, expected):
    event = {"start": "2026-11-28T20:00:00+08:00", "kind": kind, "slug": ""}
    assert sanji_event.event_slug(event) == expected


def test_slug_shown_on_card_and_sent(ext):
    resp, _ = _start([_llm_json()])
    assert "網址：2026-11-28-book-club" in resp.text
    _cont(resp.continuation.state, "確認")
    assert ext.payloads["post"]["slug"] == "2026-11-28-book-club"


def test_default_slug_follows_date_change(ext):
    resp, _ = _start([_llm_json()])
    resp2, _ = _cont(
        resp.continuation.state, "改到 12/5", [_llm_json(start="2026-12-05T20:00:00+08:00")]
    )
    assert "網址：2026-12-05-book-club" in resp2.text


def test_custom_slug_is_cleaned_and_kept(ext):
    resp, _ = _start([_llm_json()])
    resp2, _ = _cont(
        resp.continuation.state, "網址改成 Atomic Habits!", [_llm_json(slug="Atomic Habits!")]
    )
    assert "網址：atomic-habits" in resp2.text
    resp3, _ = _cont(resp2.continuation.state, "確認")
    assert ext.payloads["post"]["slug"] == "atomic-habits"


@pytest.mark.parametrize(
    ("raw", "clean"), [("中文", ""), ("--a__b--", "a-b"), ("X" * 90, "x" * 80)]
)
def test_clean_slug(raw, clean):
    assert sanji_event.clean_slug(raw) == clean


# ── 行事曆（2026-11-16：跟 Nami 一樣先查衝突、確認後寫入）──────────────────────


def test_no_conflict_card_and_calendar_written(ext):
    resp, _ = _start([_llm_json()])
    assert "行事曆：修修這個時段沒有其他行程" in resp.text
    _cont(resp.continuation.state, "確認")
    created = ext.gcal.created[0]
    assert created["title"] == "六月讀書會《原子習慣》"
    assert created["start"] == "2026-11-28T20:00:00+08:00"
    assert created["end"] == "2026-11-28T22:00:00+08:00"
    assert created["check_conflict"] is False
    assert created["idempotency_key"] == "sanji-event-900@2026-11-28"
    assert PERMALINK in created["description"]


def test_conflict_blocks_confirm_until_force(ext):
    ext.gcal.conflicts = [
        sanji_fake_calendar.event(
            "看牙醫", "2026-11-28T19:30:00+08:00", "2026-11-28T21:00:00+08:00"
        )
    ]
    ext.gcal.free = [("2026-11-28T21:00:00+08:00", "2026-11-28T23:00:00+08:00")]
    resp, _ = _start([_llm_json()])
    assert "修修的行事曆這個時段已經有：19:30–21:00「看牙醫」" in resp.text
    assert "21:00–23:00" in resp.text and "「照排」" in resp.text

    resp2, _ = _cont(resp.continuation.state, "確認")
    assert "先不建" in resp2.text and "post" not in ext.calls
    assert resp2.continuation is not None

    resp3, _ = _cont(resp2.continuation.state, "照排")
    assert ext.calls.count("post") == 1 and resp3.continuation is None
    assert ext.gcal.created


def test_revision_clears_force(ext):
    ext.gcal.conflicts = [
        sanji_fake_calendar.event("A", "2026-11-28T20:00:00+08:00", "2026-11-28T21:00:00+08:00")
    ]
    resp, _ = _start([_llm_json()])
    state = resp.continuation.state
    state["force_calendar"] = True
    resp2, _ = _cont(state, "時間改成 9 點", [_llm_json(start="2026-11-28T21:00:00+08:00")])
    assert resp2.continuation.state["force_calendar"] is False


def test_calendar_unavailable_does_not_block(ext):
    ext.gcal.fail_check = RuntimeError("token expired")
    ext.gcal.fail_add = RuntimeError("token expired")
    resp, _ = _start([_llm_json()])
    assert "沒查到修修的 Google 行事曆" in resp.text
    resp2, _ = _cont(resp.continuation.state, "確認")
    assert ext.calls.count("post") == 1
    assert "行事曆沒寫進去" in resp2.text and "token expired" in resp2.text


# ── 讀書會沒書封先問（2026-11-17：曉宣沒貼書封，封面右邊空著就發出去了）──────────


def test_book_club_without_cover_asks_before_posting(ext):
    resp, _ = _start([_llm_json()], book_cover_answered=False)
    assert "還沒有書封" in resp.text and "不用書封" in resp.text
    resp2, _ = _cont(resp.continuation.state, "確認")
    assert resp2.text == sanji_event.BOOK_COVER_PROMPT
    assert "post" not in ext.calls and "zoom" not in ext.calls


def test_book_club_force_also_asks_for_cover(ext):
    resp, _ = _start([_llm_json()], book_cover_answered=False)
    resp2, _ = _cont(resp.continuation.state, "照排")
    assert resp2.text == sanji_event.BOOK_COVER_PROMPT
    assert resp2.continuation.state["force_calendar"] is True
    assert "post" not in ext.calls


def test_book_club_pasting_cover_then_confirm_posts_with_book(ext):
    resp, _ = _start([_llm_json()], book_cover_answered=False)
    with patch.object(sanji_event.httpx, "get", return_value=_http_ok()):
        resp2, _ = _cont(resp.continuation.state, IMAGE_LINE)
    assert "用你附的書封（atomic habits.jpg）" in resp2.text
    assert ext.payloads["cover"]["main_kind"] == "book"
    resp3, _ = _cont(resp2.continuation.state, "確認")
    assert "post" in ext.calls and "待審核" in resp3.text


def test_book_club_no_cover_answer_then_confirm_posts(ext):
    resp, _ = _start([_llm_json()], book_cover_answered=False)
    resp2, m_ask = _cont(resp.continuation.state, "不用書封")
    m_ask.assert_not_called()  # 不是修改內容，不打 LLM
    assert "不放書封（你說不用）" in resp2.text
    resp3, _ = _cont(resp2.continuation.state, "確認")
    assert "post" in ext.calls and "待審核" in resp3.text


def test_live_event_without_image_does_not_ask_for_cover(ext):
    resp, _ = _start([_llm_json(kind="live", illustration_topic="x")], book_cover_answered=False)
    _cont(resp.continuation.state, "確認")
    assert "post" in ext.calls


# ── 作者掛發起人（2026-11-17：曉宣請 Sanji 建的活動，作者都顯示 Sanji）──────────


def test_author_id_sent_when_requester_is_mapped(ext, monkeypatch):
    monkeypatch.setenv("SANJI_EVENT_AUTHORS", "U_OTHER:5, U_XS:92")
    resp, _ = _start([_llm_json()])
    _cont(resp.continuation.state, "確認")
    assert ext.payloads["post"]["author_id"] == 92


@pytest.mark.parametrize("value", ["", "U_OTHER:5", "U_XS:abc", "U_XS"])
def test_no_author_id_when_requester_not_mapped(ext, monkeypatch, value):
    monkeypatch.setenv("SANJI_EVENT_AUTHORS", value)
    resp, _ = _start([_llm_json()])
    _cont(resp.continuation.state, "確認")
    assert "author_id" not in ext.payloads["post"]


def test_author_not_changed_is_reported(ext, monkeypatch):
    monkeypatch.setenv("SANJI_EVENT_AUTHORS", "U_XS:92")
    ext.outputs["post"]["author_id"] = 126
    ext.outputs["post"]["author_note"] = "user 92 is not an active member of space 15"
    resp, _ = _start([_llm_json()])
    resp2, _ = _cont(resp.continuation.state, "確認")
    assert "發文者：這次還是 Sanji" in resp2.text and "not an active member" in resp2.text


# ── 必填：討論區／實體線上／結束時間／地點／報名方式（2026-12-02 方案 A）──────────


def test_trigger_only_replies_template_without_llm(ext):
    resp, m_ask = _start([], text="建活動")
    m_ask.assert_not_called()
    assert "發在：" in resp.text and "形式：（線上或實體）" in resp.text
    assert "公告信：（要或不要，一定要選一個）" in resp.text
    assert "船長讀書會" in resp.text and "共創船長討論區" in resp.text
    assert ext.calls == []
    assert resp.continuation is not None
    _assert_json_safe(resp.continuation.state)


def test_filled_template_in_thread_is_parsed_as_new_event(ext):
    resp, _ = _start([], text="建活動")
    resp2, m_ask = _cont(resp.continuation.state, RAW, [_llm_json()])
    assert "（無）" in m_ask.call_args.kwargs["prompt"]  # 第一次整理，不是修改
    assert "發在：測試船塢" in resp2.text and "「確認」" in resp2.text
    assert resp2.continuation.state["event"]["description"] == COPY


def test_prompt_lists_spaces(ext):
    _, m_ask = _start([_llm_json()])
    prompt = m_ask.call_args.kwargs["prompt"]
    assert "- book-club：船長讀書會" in prompt and "- test-dock：測試船塢" in prompt


def test_missing_space_asks_with_choices(ext):
    resp, _ = _start([_llm_json(space="")])
    assert "發在哪個討論區" in resp.text
    assert "船長讀書會" in resp.text and "每月主題討論區" in resp.text
    assert ext.calls == []

    resp2, _ = _cont(resp.continuation.state, "發在船長讀書會", [_llm_json(space="book-club")])
    assert "發在：船長讀書會" in resp2.text
    resp3, _ = _cont(resp2.continuation.state, "確認")
    assert ext.payloads["post"]["space"] == "book-club"


@pytest.mark.parametrize("value", ["", "no-such-space", "讀書"])
def test_space_not_in_list_is_missing(ext, value):
    resp, _ = _start([_llm_json(space=value)])
    assert resp.continuation.state["event"]["space"] == ""
    assert "發在哪個討論區" in resp.text


def test_space_label_is_accepted(ext):
    text = RAW.replace("發在：測試船塢", "發在：共創船長討論區")
    resp, _ = _start([_llm_json(space="共創船長討論區")], text=text)
    assert resp.continuation.state["event"]["space"] == "captain-cocreate"


def test_space_guessed_from_title_is_rejected(ext):
    """真模型實測：活動名稱有「讀書會」、沒講發在哪，模型自己挑 book-club → 不採用、追問。"""
    text = (
        "幫我建活動\n活動名稱：十二月讀書會\n時間：12/20 晚上八點到十點\n"
        "形式：線上\n文案：\n一起讀書。"
    )
    resp, _ = _start([_llm_json(title="十二月讀書會", space="book-club")], text=text)
    assert resp.continuation.state["event"]["space"] == ""
    assert "發在哪個討論區" in resp.text


@pytest.mark.parametrize("reply", ["讀書會", "發在讀書會", "放在船長讀書會", "book-club"])
def test_space_partial_answer_after_question_is_accepted(ext, reply):
    resp, _ = _start([_llm_json(space="")])
    resp2, _ = _cont(resp.continuation.state, reply, [_llm_json(space="book-club")])
    assert resp2.continuation.state["event"]["space"] == "book-club"


def test_space_chunk_in_long_description_without_cue_is_rejected(ext):
    text = (
        "幫我建活動\n活動名稱：年度回顧\n時間：12/20 晚上八點到十點\n形式：線上\n文案：\n"
        "這是一場很長的年度回顧直播，我們會回顧今年讀書會讀過的每一本書，也聊聊明年的計畫。"
    )
    resp, _ = _start([_llm_json(title="年度回顧", space="book-club")], text=text)
    assert resp.continuation.state["event"]["space"] == ""


def test_venue_not_stated_asks_online_or_offline(ext):
    resp, _ = _start([_llm_json(is_online=None)])
    assert "實體還是線上" in resp.text
    assert ext.calls == []


def test_offline_without_location_asks_for_it(ext):
    resp, _ = _start([_llm_json(kind="meetup", is_online=False, location="")])
    assert "實體活動的地點" in resp.text and "實體還是線上" not in resp.text
    resp2, _ = _cont(
        resp.continuation.state,
        "地點在測試咖啡館",
        [_llm_json(kind="meetup", is_online=False, location="測試咖啡館")],
    )
    assert "形式：實體・測試咖啡館" in resp2.text


_OFFLINE = {
    "is_online": False,
    "kind": "meetup",
    "location": "台北艦隊基地",
    "cover_location_label": "台北場",
}


def test_offline_missing_end_asks_instead_of_defaulting(ext):
    resp, _ = _start([_llm_json(end=None, duration_min=None, **_OFFLINE)])
    assert "結束時間" in resp.text and "「確認」" not in resp.text
    resp2, _ = _cont(
        resp.continuation.state, "兩小時", [_llm_json(end=None, duration_min=120, **_OFFLINE)]
    )
    assert "20:00–22:00" in resp2.text


def test_online_missing_end_defaults_to_90_minutes(ext):
    """修修 2026-12-03：線上活動沒講長度就是 1.5 小時，不追問；卡上註明是預設的。"""
    resp, _ = _start([_llm_json(end=None, duration_min=None)])
    assert "20:00–21:30" in resp.text and "先抓 1.5 小時" in resp.text
    assert "「確認」" in resp.text
    _cont(resp.continuation.state, "確認")
    assert ext.payloads["post"]["event"]["end_at"] == "2026-11-28 21:30:00"


def test_online_stated_end_is_not_marked_default(ext):
    resp, _ = _start([_llm_json()])
    assert "20:00–22:00" in resp.text and "先抓 1.5 小時" not in resp.text


def test_default_duration_withdrawn_when_switched_to_offline(ext):
    resp, _ = _start([_llm_json(end=None, duration_min=None)])
    # 修改模式：模型把目前的結束時間（預設的 21:30）原樣抄回來
    resp2, _ = _cont(
        resp.continuation.state,
        "改成實體，在台北艦隊基地",
        [_llm_json(end="2026-11-28T21:30:00+08:00", **_OFFLINE)],
    )
    assert "結束時間" in resp2.text and "「確認」" not in resp2.text
    assert resp2.continuation.state["event"]["end"] is None


def test_explicit_end_replaces_default(ext):
    resp, _ = _start([_llm_json(end=None, duration_min=None)])
    resp2, _ = _cont(resp.continuation.state, "到十點", [_llm_json()])
    assert "20:00–22:00" in resp2.text and "先抓 1.5 小時" not in resp2.text
    assert resp2.continuation.state["event"]["duration_defaulted"] is False


def test_template_mentions_online_default():
    assert "線上沒寫結束就算 1.5 小時" in sanji_event.EVENT_TEMPLATE


def test_revision_keeps_space_and_venue_when_llm_drops_them(ext):
    resp, _ = _start([_llm_json()])
    resp2, _ = _cont(resp.continuation.state, "要寄公告信", [_llm_json(space="", is_online=None)])
    event = resp2.continuation.state["event"]
    assert event["space"] == "test-dock" and event["is_online"] is True


def test_entry_type_always_rsvp(ext):
    """修修 2026-12-02：報名一律 RSVP，不讓發起人選；模型就算吐了別的也不採用。"""
    resp, _ = _start([_llm_json(entry_type="none")])
    assert "報名：RSVP（會員按「會去」），按了才看得到會議連結" in resp.text
    assert "填資料報名" not in resp.text and "不用報名" not in resp.text
    _cont(resp.continuation.state, "確認")
    assert ext.payloads["post"]["event"]["entry_type"] == "rsvp"


def test_template_has_no_entry_type_choice():
    assert "報名" not in sanji_event.EVENT_TEMPLATE


def test_offline_payload_has_venue_and_entry_type(ext):
    resp, _ = _start(
        [
            _llm_json(
                kind="meetup",
                is_online=False,
                location="測試咖啡館",
                address="台北市測試路 1 號",
            )
        ]
    )
    assert "報名：RSVP（會員按「會去」）\n" in resp.text
    _cont(resp.continuation.state, "確認")
    fe = ext.payloads["post"]["event"]
    assert fe["venue_type"] == "offline" and fe["venue"] == "測試咖啡館"
    assert fe["entry_type"] == "rsvp"
    assert "zoom" not in ext.calls


def test_old_v2_state_without_space_asks_before_posting(ext):
    """部署前就開了、還在等確認的舊流程（state 沒有 space）→ 確認時先問討論區，不會亂發。"""
    resp, _ = _start([_llm_json()])
    state = resp.continuation.state
    state["version"] = 2
    del state["event"]["space"]
    resp2, _ = _cont(state, "確認")
    assert "發在哪個討論區" in resp2.text
    assert "post" not in ext.calls


def test_load_spaces_missing_file_returns_empty(tmp_path):
    assert sanji_event.load_spaces(tmp_path / "nope.yaml") == []


def test_spaces_config_is_valid():
    spaces = sanji_event.load_spaces()
    slugs = [row["slug"] for row in spaces]
    assert len(slugs) == len(set(slugs))
    assert {"book-club", "topic-discussion", "captain-cocreate", "test-dock"} <= set(slugs)
    assert "livestream" not in slugs  # 課程 space 不能發活動


# ── 公告信必填（2026-12-02 修修：一定要曉宣選要或不要）──────────────────────

RAW_NO_ANNOUNCE = RAW.replace("公告信：不要\n", "")


def test_announce_not_stated_is_asked_and_model_default_rejected(ext):
    resp, _ = _start([_llm_json(send_announcement_email=False)], text=RAW_NO_ANNOUNCE)
    event = resp.continuation.state["event"]
    assert event["send_announcement_email"] is None
    assert event["missing"] == ["announce"]
    assert "要不要寄公告信" in resp.text
    assert ext.calls == []  # 還沒齊，不做封面預覽


def test_confirm_blocked_until_announce_answered(ext):
    resp, _ = _start([_llm_json()], text=RAW_NO_ANNOUNCE)
    resp2, _ = _cont(resp.continuation.state, "確認")
    assert "要不要寄公告信" in resp2.text
    assert "post" not in ext.calls


@pytest.mark.parametrize(
    "reply,expected", [("要", True), ("要寄", True), ("不要", False), ("不寄。", False)]
)
def test_bare_announce_reply_when_only_it_missing(ext, reply, expected):
    resp, _ = _start([_llm_json()], text=RAW_NO_ANNOUNCE)
    resp2, m_ask = _cont(resp.continuation.state, reply)
    m_ask.assert_not_called()
    assert resp2.continuation.state["event"]["send_announcement_email"] is expected
    assert "「確認」" in resp2.text
    _cont(resp2.continuation.state, "確認")
    assert ext.payloads["post"]["send_announcement_email"] is expected


def test_announce_answer_in_sentence_goes_through_model(ext):
    resp, _ = _start([_llm_json()], text=RAW_NO_ANNOUNCE)
    resp2, m_ask = _cont(
        resp.continuation.state, "公告信要寄喔", [_llm_json(send_announcement_email=True)]
    )
    m_ask.assert_called_once()
    assert resp2.continuation.state["event"]["send_announcement_email"] is True


def test_unfilled_template_hints_are_stripped_and_not_taken_as_answers(ext):
    """範本整份貼回來、形式和公告信都沒改：提示字不能被當成答案。"""
    pasted = sanji_event.EVENT_TEMPLATE.replace("名稱：", "名稱：十二月讀書會").replace(
        "（整段貼上，我會一字不改照用）", COPY
    )
    resp, m_ask = _start(
        [_llm_json(title="十二月讀書會", is_online=None, send_announcement_email=False)],
        text=pasted,
    )
    prompt = m_ask.call_args.kwargs["prompt"]
    message = prompt.split("<<<訊息開始>>>")[1].split("<<<訊息結束>>>")[0]
    assert "十二月讀書會" in message
    assert "線上或實體" not in message and "要或不要" not in message
    missing = resp.continuation.state["event"]["missing"]
    assert "announce" in missing and "venue" in missing


def test_mail_word_in_description_does_not_count_as_announce(ext):
    copy = "有問題歡迎寄信給我們。"
    text = RAW_NO_ANNOUNCE.replace(COPY, copy)
    resp, _ = _start([_llm_json(description=copy, send_announcement_email=False)], text=text)
    assert resp.continuation.state["event"]["send_announcement_email"] is None


def test_revision_cannot_flip_announce_without_mention(ext):
    resp, _ = _start([_llm_json()])
    resp2, _ = _cont(
        resp.continuation.state,
        "時間改成九點開始",
        [_llm_json(start="2026-11-28T21:00:00+08:00", end=None, send_announcement_email=True)],
    )
    assert resp2.continuation.state["event"]["send_announcement_email"] is False


@pytest.mark.parametrize("old_value,asked", [(False, True), (True, False)])
def test_old_v3_state_reasks_announce_unless_true(ext, old_value, asked):
    """v4 前沒講公告信會被存成 False（不寄）；舊進度確認時要重問。講了要寄的照舊。"""
    resp, _ = _start([_llm_json()])
    state = resp.continuation.state
    state["version"] = 3
    state["event"]["send_announcement_email"] = old_value
    resp2, _ = _cont(state, "確認")
    if asked:
        assert "要不要寄公告信" in resp2.text
        assert "post" not in ext.calls
    else:
        assert ext.payloads["post"]["send_announcement_email"] is True


# ── 社群貼文與活動分開填（2026-12-02 修修）────────────────────────────────


def test_template_has_post_and_event_sections():
    t = sanji_event.EVENT_TEMPLATE
    assert t.index("【社群貼文】") < t.index("貼文標題：") < t.index("【活動】")
    assert t.index("【活動】") < t.index("活動名稱：") < t.index("活動介紹：")
    assert "公告信：" in t.split("【活動】")[0]


def test_card_shows_post_and_event_sections(ext):
    resp, _ = _start([_llm_json()])
    card = resp.text
    assert (
        card.index("【社群貼文】") < card.index(f"貼文標題：{POST_TITLE}") < card.index("【活動】")
    )
    assert card.index(POST_COPY) < card.index("【活動】") < card.index(COPY)
    assert card.index("【活動】") < card.index("活動名稱：六月讀書會《原子習慣》")


def test_missing_post_title_is_asked(ext):
    text = RAW.replace(f"貼文標題：{POST_TITLE}\n", "")
    resp, _ = _start([_llm_json(post_title="")], text=text)
    assert resp.continuation.state["event"]["missing"] == ["post_title"]
    assert "【社群貼文】貼文標題（也是公告信的主旨）" in resp.text


def test_model_copying_event_title_into_post_title_is_rejected(ext):
    text = RAW.replace(f"貼文標題：{POST_TITLE}\n", "")
    resp, _ = _start([_llm_json(post_title="六月讀書會《原子習慣》")], text=text)
    event = resp.continuation.state["event"]
    assert event["post_title"] == "" and "post_title" in event["missing"]


def test_model_copying_description_into_post_message_is_rejected(ext):
    text = RAW.replace(f"貼文內文：\n{POST_COPY}\n", "")
    resp, _ = _start([_llm_json(post_message=COPY)], text=text)
    event = resp.continuation.state["event"]
    assert event["post_message"] == "" and "post_message" in event["missing"]


def test_post_same_as_event_when_user_says_so(ext):
    text = RAW.replace(f"貼文標題：{POST_TITLE}", "貼文標題：同活動名稱").replace(
        f"貼文內文：\n{POST_COPY}", "貼文內文：跟活動介紹一樣"
    )
    resp, _ = _start([_llm_json(post_title="六月讀書會《原子習慣》", post_message=COPY)], text=text)
    event = resp.continuation.state["event"]
    assert event["post_title"] == "六月讀書會《原子習慣》" and event["post_message"] == COPY
    assert event["missing"] == []


def test_space_words_in_post_title_do_not_pick_space(ext):
    text = RAW.replace("發在：測試船塢\n", "").replace(POST_TITLE, "船長讀書會開跑")
    resp, _ = _start([_llm_json(space="book-club", post_title="船長讀書會開跑")], text=text)
    assert resp.continuation.state["event"]["space"] == ""


def test_only_trigger_with_nothing_else_returns_template_even_after_partial_reply(ext):
    resp, _ = _start([], text="建活動")
    assert "【社群貼文】" in resp.text and "【活動】" in resp.text


def test_old_v4_state_keeps_post_fields_from_event(ext):
    """v5 前的進度沒有貼文欄位：照舊用活動名稱／活動介紹當貼文標題／內文，不會卡住。"""
    resp, _ = _start([_llm_json()])
    state = resp.continuation.state
    state["version"] = 4
    del state["event"]["post_title"]
    del state["event"]["post_message"]
    _cont(state, "確認")
    post = ext.payloads["post"]
    assert post["post_title"] == "六月讀書會《原子習慣》"
    assert post["message"] == COPY


# ── 封面類型配色（2026-12-03）──


def test_cover_payload_sends_kind_and_format_for_meetup():
    event = {
        "kind": "meetup",
        "is_online": False,
        "start": "2026-12-27T14:00:00+08:00",
        "cover_eyebrow": "Fleet Meetup",
        "cover_headline_lines": ["交流夜"],
        "cover_location_label": "台北場",
        "illustration_topic": "a toolbox",
    }
    payload, _note = sanji_event._cover_payload(event, None)
    assert payload["kind"] == "meetup" and payload["is_online"] is False
    assert payload["date_label"] == "台北場・12/27（日）14:00"


def test_cover_key_changes_when_only_online_flag_changes(monkeypatch):
    # 日期列平常就會隨線上／實體變；這裡固定日期列，確認 icon 這一項本身也算進快取 key
    monkeypatch.setattr(sanji_event, "cover_date_label", lambda event: "12/20（日）20:00")
    base = {"kind": "book_club", "cover_eyebrow": "Captain's Book Club"}
    online = sanji_event._cover_key({**base, "is_online": True}, None)
    offline = sanji_event._cover_key({**base, "is_online": False}, None)
    assert online != offline
