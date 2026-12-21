"""書本標註的逐筆寫入（ADR-072，切片一：伺服器）。

``POST /robin/api/books/{book_id}/annotations/ops`` 一次收一批「新增」或「修改」，
伺服器在同一把鎖內讀出檔案的最新內容、逐筆套用、寫回一次。

它要取代的是整份覆寫（``POST .../annotations``）：閱讀器把自己手上的整份標註
寫回去，伺服器不檢查這期間有沒有別人寫過，所以兩台裝置輪流劃線時，後寫的會把
先寫的蓋掉。這裡的第一個測試就是那個情境。
"""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.shared._epub_fixtures import epub_clean

_HASH = "a" * 64
_BOOK = "ops-book"
_OPS = f"/robin/api/books/{_BOOK}/annotations/ops"
_SET = f"/robin/api/books/{_BOOK}/annotations"


@pytest.fixture
def vault_dir(tmp_path: Path, monkeypatch) -> Path:
    d = tmp_path / "vault"
    d.mkdir()
    monkeypatch.setenv("VAULT_PATH", str(d))
    return d


@pytest.fixture
def client(tmp_path: Path, vault_dir: Path, monkeypatch) -> TestClient:
    books = tmp_path / "books"
    books.mkdir()
    monkeypatch.setenv("NAKAMA_BOOKS_DIR", str(books))
    monkeypatch.delenv("WEB_PASSWORD", raising=False)
    monkeypatch.delenv("WEB_SECRET", raising=False)
    monkeypatch.delenv("DISABLE_ROBIN", raising=False)

    import shared.annotation_store as ann_store
    import thousand_sunny.app as app_module
    import thousand_sunny.auth as auth_module
    import thousand_sunny.routers.books as books_module

    importlib.reload(ann_store)
    importlib.reload(auth_module)
    importlib.reload(books_module)
    importlib.reload(app_module)

    tc = TestClient(app_module.app, follow_redirects=False)
    files = {"bilingual": ("c.epub", epub_clean(), "application/epub+zip")}
    data = {"book_id": _BOOK, "title": "T", "lang_pair": "en-zh"}
    r = tc.post("/robin/books/upload", data=data, files=files)
    assert r.status_code == 303, f"upload failed: {r.status_code} {r.text}"
    return tc


@pytest.fixture
def renders(monkeypatch) -> list[str]:
    """每次 Literature Note 重新產生的紀錄（TestClient 會同步跑完背景工作）。"""
    calls: list[str] = []
    import shared.literature_writer as lw

    monkeypatch.setattr(lw, "write_literature_note", lambda slug, **kw: calls.append(slug))
    return calls


def _highlight(n: int, *, text: str | None = None) -> dict:
    """閱讀器 actionHighlight() 送出的形狀；n 決定位置與建立時間。"""
    ts = f"2026-12-21T08:00:{n:02d}Z"
    body = text or f"passage {n}"
    return {
        "type": "highlight",
        "schema_version": 3,
        "cfi": f"epubcfi(/6/4!/4/{n * 2}:0)",
        "text_excerpt": body,
        "book_version_hash": _HASH,
        "text": body,
        "speaker": "",
        "created_at": ts,
        "modified_at": ts,
    }


def _note(n: int, note: str, *, modified_at: str | None = None) -> dict:
    ts = f"2026-12-21T08:00:{n:02d}Z"
    return {
        "type": "annotation",
        "schema_version": 3,
        "cfi": f"epubcfi(/6/4!/4/{n * 2}:0)",
        "text_excerpt": f"passage {n}",
        "ref": None,
        "book_version_hash": _HASH,
        "note": note,
        "speaker": "",
        "created_at": ts,
        "modified_at": modified_at or ts,
    }


def _reflection(n: int, body: str, *, modified_at: str | None = None) -> dict:
    ts = f"2026-12-21T09:00:{n:02d}Z"
    return {
        "type": "reflection",
        "schema_version": 3,
        "chapter_ref": "EPUB/ch01.xhtml",
        "cfi_anchor": None,
        "book_version_hash": _HASH,
        "body": body,
        "created_at": ts,
        "modified_at": modified_at or ts,
    }


def _add(item: dict) -> dict:
    return {"op": "add", "item": item}


def _edit(item: dict, base_modified_at: str) -> dict:
    return {"op": "edit", "base_modified_at": base_modified_at, "item": item}


def _post(tc: TestClient, *ops: dict):
    return tc.post(_OPS, json={"ops": list(ops)})


def _statuses(response) -> list[str]:
    assert response.status_code == 200, response.text
    return [r["status"] for r in response.json()["results"]]


def _stored(tc: TestClient) -> dict:
    r = tc.get(_SET)
    assert r.status_code == 200, r.text
    return r.json()


def _file(vault_dir: Path) -> Path:
    return vault_dir / "KB" / "Annotations" / f"{_BOOK}.md"


# ---------------------------------------------------------------------------
# 兩台裝置
# ---------------------------------------------------------------------------


def test_whole_set_post_loses_the_other_devices_highlight(client):
    """現況的對照組：整份覆寫時，B 手上那份是 A 劃線之前拿的，寫回去就把 A 蓋掉。"""
    seen_by_a = _stored(client)
    seen_by_b = _stored(client)
    seen_by_a["items"].append(_highlight(1))
    assert client.post(_SET, json=seen_by_a).status_code == 200
    seen_by_b["items"].append(_highlight(2))
    assert client.post(_SET, json=seen_by_b).status_code == 200
    assert [it["text"] for it in _stored(client)["items"]] == ["passage 2"]


def test_two_devices_each_add_one_and_both_are_kept(client):
    """ADR-072 §3 的情境：兩台都開著同一本書，各劃一條線，兩條都要在。"""
    _stored(client)  # A 開書
    _stored(client)  # B 開書
    assert _statuses(_post(client, _add(_highlight(1)))) == ["applied"]
    assert _statuses(_post(client, _add(_highlight(2)))) == ["applied"]
    assert [it["text"] for it in _stored(client)["items"]] == ["passage 1", "passage 2"]


def test_many_devices_adding_at_once_lose_nothing(client):
    """整份覆寫的同一個測試（test_books_annotations_api.py）只能保證「不壞掉、留下一筆」；
    逐筆寫入要每一筆都在。"""
    import threading

    errors: list[Exception] = []

    def worker(n: int) -> None:
        try:
            assert _statuses(_post(client, _add(_highlight(n)))) == ["applied"]
        except Exception as exc:  # noqa: BLE001 — 收集起來在主執行緒回報
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(1, 13)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors, errors
    assert sorted(it["text"] for it in _stored(client)["items"]) == sorted(
        f"passage {n}" for n in range(1, 13)
    )


# ---------------------------------------------------------------------------
# 新增
# ---------------------------------------------------------------------------


def test_first_add_creates_the_annotation_file_for_the_book(client, vault_dir):
    assert not _file(vault_dir).exists()
    _post(client, _add(_highlight(1)))
    stored = _stored(client)
    assert stored["schema_version"] == 3
    assert stored["slug"] == _BOOK and stored["book_id"] == _BOOK and stored["base"] == "books"
    assert len(stored["book_version_hash"]) == 64
    assert len(stored["items"]) == 1


def test_add_can_be_sent_again_without_duplicating(client):
    """連線中斷、回應沒收到時，閱讀器會把同一筆再送一次。"""
    assert _statuses(_post(client, _add(_highlight(1)))) == ["applied"]
    assert _statuses(_post(client, _add(_highlight(1)))) == ["duplicate"]
    assert len(_stored(client)["items"]) == 1


def test_a_batch_is_applied_in_order_with_one_write_and_one_render(client, renders):
    r = _post(client, _add(_highlight(1)), _add(_note(2, "想法")), _add(_reflection(3, "這章")))
    assert _statuses(r) == ["applied", "applied", "applied"]
    assert [it["type"] for it in _stored(client)["items"]] == [
        "highlight",
        "annotation",
        "reflection",
    ]
    assert renders == [_BOOK]


def test_response_carries_the_updated_set_in_the_same_shape_as_get(client):
    body = _post(client, _add(_highlight(1))).json()
    assert body["ok"] is True
    assert body["annotations"] == _stored(client)
    assert body["annotations"]["conflicts"] == []


def test_items_from_the_same_second_at_different_places_are_different_items(client):
    a, b = _highlight(1), _highlight(2)
    b["created_at"] = b["modified_at"] = a["created_at"]
    assert _statuses(_post(client, _add(a), _add(b))) == ["applied", "applied"]
    assert len(_stored(client)["items"]) == 2


# ---------------------------------------------------------------------------
# 修改
# ---------------------------------------------------------------------------


def test_edit_replaces_the_note_when_nobody_else_changed_it(client):
    first = _note(1, "初稿")
    _post(client, _add(_highlight(5)), _add(first))
    edited = _note(1, "改過的", modified_at="2026-12-21T10:00:00Z")
    assert _statuses(_post(client, _edit(edited, first["modified_at"]))) == ["applied"]
    items = _stored(client)["items"]
    assert [it.get("note") for it in items] == [None, "改過的"]
    assert items[1]["modified_at"] == "2026-12-21T10:00:00Z"
    assert items[0]["text"] == "passage 5"  # 別的項目原封不動，順序也不變


def test_edit_turns_a_highlight_into_a_note_in_place(client):
    """閱讀器替一條螢光加上文字時，同一個位置、同一個建立時間，type 從 highlight 變 annotation。"""
    hl = _highlight(1)
    _post(client, _add(hl), _add(_highlight(2)))
    as_note = _note(1, "補上的想法", modified_at="2026-12-21T10:00:00Z")
    assert _statuses(_post(client, _edit(as_note, hl["modified_at"]))) == ["applied"]
    items = _stored(client)["items"]
    assert [it["type"] for it in items] == ["annotation", "highlight"]
    assert items[0]["note"] == "補上的想法"


def test_edit_of_a_reflection_is_found_by_its_chapter(client):
    first = _reflection(1, "第一版")
    _post(client, _add(first))
    edited = _reflection(1, "第二版", modified_at="2026-12-21T10:00:00Z")
    assert _statuses(_post(client, _edit(edited, first["modified_at"]))) == ["applied"]
    assert _stored(client)["items"][0]["body"] == "第二版"


def test_edit_is_refused_when_the_item_changed_elsewhere(client, vault_dir, renders):
    """Fork B = B1：別處改過就不套用，把伺服器上的版本交回去，兩邊的字都不丟。"""
    first = _note(1, "初稿")
    _post(client, _add(first))
    elsewhere = _note(1, "另一台改的", modified_at="2026-12-21T09:00:00Z")
    _post(client, _edit(elsewhere, first["modified_at"]))
    before = _file(vault_dir).read_text(encoding="utf-8")
    renders.clear()

    here = _note(1, "這台離線時改的", modified_at="2026-12-21T09:30:00Z")
    r = _post(client, _edit(here, first["modified_at"]))

    assert _statuses(r) == ["conflict"]
    assert r.json()["results"][0]["current"]["note"] == "另一台改的"
    assert _stored(client)["items"][0]["note"] == "另一台改的"
    assert _file(vault_dir).read_text(encoding="utf-8") == before
    assert renders == []


def test_edit_can_be_sent_again_after_it_already_went_through(client):
    first = _note(1, "初稿")
    _post(client, _add(first))
    edited = _note(1, "改過的", modified_at="2026-12-21T10:00:00Z")
    assert _statuses(_post(client, _edit(edited, first["modified_at"]))) == ["applied"]
    assert _statuses(_post(client, _edit(edited, first["modified_at"]))) == ["duplicate"]
    assert _stored(client)["items"][0]["note"] == "改過的"


def test_edit_of_an_item_that_is_gone_reports_missing(client):
    _post(client, _add(_highlight(2)))
    r = _post(client, _edit(_note(1, "改一則不存在的"), "2026-12-21T08:00:01Z"))
    assert _statuses(r) == ["missing"]
    assert len(_stored(client)["items"]) == 1


def test_edit_is_refused_when_two_items_share_the_same_identity(client):
    """識別是建立時間＋位置。檔案裡真的有兩筆對得上時不猜是哪一筆。"""
    twin = _note(1, "甲")
    whole = _stored(client)
    whole["items"] = [twin, {**twin, "note": "乙"}]
    assert client.post(_SET, json=whole).status_code == 200

    r = _post(
        client, _edit(_note(1, "改", modified_at="2026-12-21T10:00:00Z"), twin["modified_at"])
    )

    assert _statuses(r) == ["ambiguous"]
    assert [it["note"] for it in _stored(client)["items"]] == ["甲", "乙"]


def test_a_refused_edit_does_not_hold_back_the_rest_of_the_batch(client):
    r = _post(
        client,
        _add(_highlight(1)),
        _edit(_note(9, "不存在"), "2026-12-21T08:00:09Z"),
        _add(_highlight(2)),
    )
    assert _statuses(r) == ["applied", "missing", "applied"]
    assert len(_stored(client)["items"]) == 2


# ---------------------------------------------------------------------------
# 檔案的其他欄位
# ---------------------------------------------------------------------------


def test_last_synced_at_survives(client, vault_dir):
    """整份覆寫時，舊的客戶端會把伺服器剛記下的 last_synced_at 一起蓋回舊值。"""
    _post(client, _add(_highlight(1)))
    from shared.annotation_store import get_annotation_store

    get_annotation_store().mark_synced(_BOOK)
    synced = _stored(client)["last_synced_at"]
    assert synced

    _post(client, _add(_highlight(2)))

    assert _stored(client)["last_synced_at"] == synced


def test_nothing_is_written_when_nothing_changed(client, vault_dir, renders):
    _post(client, _add(_highlight(1)))
    before = _file(vault_dir).read_text(encoding="utf-8")
    renders.clear()
    assert _statuses(_post(client, _add(_highlight(1)))) == ["duplicate"]
    assert _file(vault_dir).read_text(encoding="utf-8") == before
    assert renders == []


def test_a_v2_file_on_disk_is_upgraded_and_keeps_its_items(client, vault_dir):
    """ADR-021 之前存下來的檔案是 v2 格式；套用操作前先升級，原有的項目要留著。"""
    from shared.annotation_store import get_annotation_store
    from shared.schemas.annotations import AnnotationSetV2, HighlightV2

    old = HighlightV2(
        cfi="epubcfi(/6/4!/4/2:0)",
        text_excerpt="old",
        book_version_hash=_HASH,
        created_at="2026-05-05T00:00:00Z",
        modified_at="2026-05-05T00:00:00Z",
    )
    get_annotation_store().save(
        AnnotationSetV2(slug=_BOOK, book_id=_BOOK, book_version_hash=_HASH, items=[old])
    )
    assert "schema_version: 2" in _file(vault_dir).read_text(encoding="utf-8")

    assert _statuses(_post(client, _add(_highlight(3)))) == ["applied"]

    assert "schema_version: 3" in _file(vault_dir).read_text(encoding="utf-8")
    assert [it["text_excerpt"] for it in _stored(client)["items"]] == ["old", "passage 3"]


# ---------------------------------------------------------------------------
# 拒絕
# ---------------------------------------------------------------------------


def test_unknown_book_is_404(client):
    r = client.post(
        "/robin/api/books/no-such-book/annotations/ops", json={"ops": [_add(_highlight(1))]}
    )
    assert r.status_code == 404
    assert "book not found" in r.json()["detail"]


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"ops": []},
        {"ops": [{"op": "delete", "item": _highlight(1)}]},
        {"ops": [{"op": "add", "item": {**_highlight(1), "id": "x"}}]},
        {"ops": [{"op": "add", "item": {"type": "highlight"}}]},
        {"ops": [{"op": "edit", "item": _note(1, "少了 base_modified_at")}]},
        {"ops": [_add(_highlight(1))], "extra": 1},
    ],
)
def test_malformed_requests_are_422_and_change_nothing(client, vault_dir, payload):
    r = client.post(_OPS, json=payload)
    assert r.status_code == 422, r.text
    assert not _file(vault_dir).exists()


def test_login_is_required(tmp_path, vault_dir, monkeypatch):
    monkeypatch.setenv("NAKAMA_BOOKS_DIR", str(tmp_path / "books"))
    monkeypatch.setenv("WEB_PASSWORD", "testpass")
    monkeypatch.setenv("WEB_SECRET", "s" * 32)
    monkeypatch.delenv("DISABLE_ROBIN", raising=False)
    monkeypatch.delenv("NAKAMA_DEV_AUTH_BYPASS", raising=False)
    monkeypatch.delenv("NAKAMA_ALLOW_OPEN_AUTH", raising=False)

    import thousand_sunny.app as app_module
    import thousand_sunny.auth as auth_module
    import thousand_sunny.routers.books as books_module

    importlib.reload(auth_module)
    importlib.reload(books_module)
    importlib.reload(app_module)
    tc = TestClient(app_module.app, follow_redirects=False)

    r = tc.post(_OPS, json={"ops": [_add(_highlight(1))]})

    assert r.status_code in (401, 403)
    assert not _file(vault_dir).exists()
