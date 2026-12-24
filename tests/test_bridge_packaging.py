# ruff: noqa: E501  — fixture 標題與錯誤訊息含 CJK 長行。
"""Packaging gate router tests（ADR-054 D10/D11，issue #1071）。

Coverage:
- 列表：空 vault 空清單、正常集數統計、sync-conflict fail loud（列 error 不吞）
- board：正常渲染（封面 / 標題列表 / brand_flags）、conflict 409、壞 JSON 422；
  2026-12-21 起打開這頁只讀——不登錄 release、不寫描述、不輸出影片
- approve：寫 approval.json（ApprovalFileV1 upsert，含 title_rank）、順手存改過的標題、
  **永遠不開 Resolve 輸出**；成品已登錄才把標題封面填進上傳資料並開始寫描述
- title 改字（長短片皆可，修修 2026-07-30）：落 packages.json 且整檔重驗、
  長片記 original_text/edited_at、重複改字保留最初原句、空字串 400
- 內容速覽 brief：有就渲染、缺就顯示提示、壞檔不擋 board
- ApprovalFileV1：cut_id 唯一性
"""

from __future__ import annotations

import hashlib
import importlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from shared.schemas.packaging import RenderRequestV1


def _title(rank: int, panel_note: str | None = None) -> dict:
    return {
        "text": f"標題 rank {rank}",
        "archetype_id": "T-A3",
        "angle_combo": ["反直覺"],
        "payoff": "看完你會改觀",
        "cite": "srt/punch-L1_r003.srt#12",
        "rank": rank,
        "panel_note": panel_note,
    }


def _package(n: int) -> dict:
    return {
        "title_rank": n,
        "thumbnail_png": f"Attachments/packaging/20260723-xieboran/pkg-punch-L1-{n}.png",
        "thumb_archetype_id": "T-V8",
        "joint_pairing_id": "JP-1",
        "host_cutout": "Attachments/cutouts/shosho/surprised/1.png",
        "guest_cutout": "Attachments/cutouts/podcast/20260723-xieboran/guest_v1_thoughtful.png",
    }


def _packages_data() -> dict:
    return {
        "episode": "20260723 謝伯讓",
        "generated_at": "2026-07-27T12:00:00+08:00",
        "cuts": [
            {
                "cut_id": "punch-L1",
                "format": "long",
                "information_origin": "full_text",
                "visual_recipe": "podcast",
                "aspect": "16:9",
                "titles": [
                    _title(1),
                    _title(2),
                    _title(3),
                    _title(4, "角度重複，缺乏差異化"),
                    _title(5, "數字缺乏支撐"),
                ],
                "packages": [_package(1), _package(2), _package(3)],
                "citations": [],
                "brand_flags": ["宣稱療效需 hedge"],
                "title_trace_ref": "packaging/punch-L1/title_trace.json",
            },
            {
                "cut_id": "punch-S1",
                "format": "short",
                "information_origin": "full_text",
                "visual_recipe": "podcast",
                "aspect": "16:9",
                "titles": [_title(1)],
                "packages": [],
                "thumbnail": None,
            },
        ],
    }


def _write_composition_receipt(
    vault: Path,
    *,
    cut_id: str = "punch-L1",
    rank: int = 1,
    host_bbox: dict | None = None,
    guest_bbox: dict | None = None,
    title_bbox: dict | None = None,
    create_center_asset: bool = True,
) -> Path:
    ep = vault / "Attachments" / "packaging" / "20260723-xieboran"
    receipts = ep / "composition_receipts"
    receipts.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema": "nakama.long_thumbnail_composition.v2",
        "episode": "20260723 謝伯讓",
        "cut_id": cut_id,
        "package_rank": rank,
        "thumbnail_png": (f"Attachments/packaging/20260723-xieboran/pkg-punch-L1-{rank}.png"),
        "canvas_width": 1280,
        "canvas_height": 720,
        "center_visual_asset": (
            f"Attachments/packaging/20260723-xieboran/center-{cut_id}-r{rank}.png"
        ),
        "protected_center_bbox": {"x": 301, "y": 132.5, "width": 678, "height": 455},
        "host_bbox": host_bbox or {"x": 0, "y": 40, "width": 380, "height": 680},
        "guest_bbox": guest_bbox or {"x": 900, "y": 40, "width": 380, "height": 680},
        "title_bbox": title_bbox,
        "max_protected_overlap_ratio": 1.0,
    }
    center_path = ep / f"center-{cut_id}-r{rank}.png"
    thumbnail_path = ep / f"pkg-punch-L1-{rank}.png"
    if not thumbnail_path.exists():
        thumbnail_path.write_bytes(b"thumbnail")
    if create_center_asset:
        center_path.write_bytes(b"center visual")
    sidecar_path = ep / f"pkg-punch-L1-{rank}.png.composition.json"
    sidecar = {
        "schema": "nakama.thumbnail_composition_measurement.v1",
        "composition": "thumbnail_reaction",
        "renderer": {"name": "hyperframes", "version": "0.6.42"},
        "png_sha256": hashlib.sha256(thumbnail_path.read_bytes()).hexdigest(),
        "assets": {
            "prop_image_data_url": {
                "sha256": hashlib.sha256(center_path.read_bytes()).hexdigest()
                if center_path.exists()
                else "0" * 64
            }
        },
        "canvas": {"width": 1280, "height": 720},
        "bboxes": {
            "protected_center_bbox": payload["protected_center_bbox"],
            "host_bbox": payload["host_bbox"],
            "guest_bbox": payload["guest_bbox"],
            "title_bbox": payload["title_bbox"],
        },
    }
    sidecar_path.write_text(json.dumps(sidecar), encoding="utf-8")
    payload.update(
        {
            "thumbnail_sha256": hashlib.sha256(thumbnail_path.read_bytes()).hexdigest(),
            "center_visual_sha256": hashlib.sha256(center_path.read_bytes()).hexdigest()
            if center_path.exists()
            else "0" * 64,
            "measurement_sidecar": (f"Attachments/packaging/20260723-xieboran/{sidecar_path.name}"),
            "measurement_sidecar_sha256": hashlib.sha256(sidecar_path.read_bytes()).hexdigest(),
            "renderer_identity": "hyperframes@0.6.42",
        }
    )
    path = receipts / f"{cut_id}-r{rank}.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


@pytest.fixture
def vault(tmp_path):
    ep = tmp_path / "Attachments" / "packaging" / "20260723-xieboran"
    ep.mkdir(parents=True)
    (ep / "packages.json").write_text(
        json.dumps(_packages_data(), ensure_ascii=False), encoding="utf-8"
    )
    for rank in (1, 2, 3):
        _write_composition_receipt(tmp_path, rank=rank)
    return tmp_path


def _never_export(episode, cut_id):
    """標題封面頁的任何一條路都不准開 Resolve 輸出（2026-12-21）。

    那天驗收站拿舊資料庫，以為完整版還沒輸出，按下 Approve 就把 G 槽上的完整版
    蓋掉了。輸出改由「看成片」頁的「用 Resolve 輸出」另外按——這頁只記錄決定。
    兩個 client fixture 都裝這支，所以每一條打到 approve 的測試都順手守住這件事。
    """
    raise AssertionError(f"標題封面頁不該開 Resolve 輸出：{episode}/{cut_id}")


@pytest.fixture
def client(monkeypatch, vault):
    monkeypatch.delenv("WEB_PASSWORD", raising=False)
    monkeypatch.delenv("WEB_SECRET", raising=False)
    monkeypatch.setenv("DISABLE_ROBIN", "1")
    monkeypatch.setenv("VAULT_PATH", str(vault))

    import thousand_sunny.app as app_module
    import thousand_sunny.auth as auth_module
    import thousand_sunny.routers.packaging as pkg_module

    importlib.reload(auth_module)
    importlib.reload(pkg_module)
    monkeypatch.setattr(pkg_module, "_ensure_publish_prep", _never_export)
    importlib.reload(app_module)
    return TestClient(app_module.app)


@pytest.fixture
def router_client(monkeypatch, vault):
    """Isolated router app for the packaging-to-publish handoff."""
    monkeypatch.delenv("WEB_PASSWORD", raising=False)
    monkeypatch.delenv("WEB_SECRET", raising=False)
    monkeypatch.setenv("VAULT_PATH", str(vault))
    import thousand_sunny.auth as auth_module
    import thousand_sunny.routers.packaging as pkg_module

    importlib.reload(auth_module)
    importlib.reload(pkg_module)
    monkeypatch.setattr(pkg_module, "_ensure_publish_prep", _never_export)
    app = FastAPI()
    app.include_router(pkg_module.page_router)
    return TestClient(app)


def _stub_publish_prep(monkeypatch) -> None:
    """讓 approve 不碰真實硬碟。

    approve 已經不會輸出影片（fixture 的 `_never_export` 守著），但它仍會問
    `_release_from_receipt` 成品登錄了沒——那支讀 `PODCAST_EPISODES_ROOT`，而 `.env`
    的值會讓測試讀到 G 槽。拔掉它，「還沒輸出」就是唯一的答案。
    """
    monkeypatch.delenv("PODCAST_EPISODES_ROOT", raising=False)


_APPROVE_BUTTON = (
    '<button class="sho-btn" type="submit" form="pkg-approve-punch-L1">用這組標題和封面</button>'
)


def _checked_radios(body: str, name: str) -> list[str]:
    """頁面上 name=<name> 的 radio 裡，預設勾著的那幾個 value。"""
    tags = re.findall(rf'<input type="radio" name="{re.escape(name)}"[^>]*>', body)
    return [
        re.search(r'value="([^"]*)"', tag).group(1)
        for tag in tags
        if re.search(r"\schecked\b", tag)
    ]


def _cover_labels(body: str) -> dict[str, str]:
    """封面 radio 的 value → 那張 `label.pkg-cover` 的整段 HTML。"""
    labels = {}
    for chunk in body.split('<label class="pkg-cover"')[1:]:
        label = chunk.split("</label>", 1)[0]
        value = re.search(r'name="primary_package" value="(\d+)"', label).group(1)
        labels[value] = label
    return labels


def _decided_status(body: str) -> str:
    """「用這組標題和封面」旁邊那格狀態的字（沒選過就是空字串）。"""
    match = re.search(r'<span class="pkg-decided" role="status">(.*?)</span>', body, re.S)
    assert match, "找不到 pkg-decided 狀態格"
    return match.group(1).strip()


# ---------------------------------------------------------------------------
# 列表
# ---------------------------------------------------------------------------


def test_list_empty_vault(client, vault):
    import shutil

    shutil.rmtree(vault / "Attachments" / "packaging")
    r = client.get("/bridge/packaging")
    assert r.status_code == 200
    assert "目前沒有任何 packaging 產出" in r.text


def test_list_shows_episode_counts(client):
    r = client.get("/bridge/packaging")
    assert r.status_code == 200
    assert "20260723 謝伯讓" in r.text
    assert "PENDING" in r.text


def test_list_sync_conflict_fails_loud(client, vault):
    ep = vault / "Attachments" / "packaging" / "20260723-xieboran"
    (ep / "packages.sync-conflict-20260728-010101-ABCDEF.json").write_text("{}", encoding="utf-8")
    r = client.get("/bridge/packaging")
    assert r.status_code == 200
    assert "Syncthing conflict" in r.text
    # conflict 集不可點進 board（無連結）
    assert 'href="/bridge/packaging/20260723-xieboran"' not in r.text


def test_board_shows_live_composition_verification(client):
    """三張封面的版面都驗過：每張都標 verified，而且畫面上一個字都不多說。

    2026-12-21 新版：驗過的封面不印「版面已驗證」——那是正常狀態，只有出問題才說話。
    驗證結果仍掛在 `data-composition-verified` 上，所以「驗過」這件事還是看得到、測得到。
    """
    response = client.get("/bridge/packaging/20260723-xieboran")

    assert response.status_code == 200
    covers = _cover_labels(response.text)
    assert sorted(covers) == ["1", "2", "3"]
    for label in covers.values():
        assert 'data-composition-verified="true"' in label
        assert "版面有疑慮" not in label
    assert "版面已驗證" not in response.text


def test_board_accepts_people_bleeding_past_canvas_edges(client, vault):
    _write_composition_receipt(
        vault,
        host_bbox={"x": -654, "y": -120, "width": 1237, "height": 1142},
        guest_bbox={"x": 400, "y": -145, "width": 1377, "height": 1177},
    )

    response = client.get("/bridge/packaging/20260723-xieboran")

    assert response.status_code == 200
    covers = _cover_labels(response.text)
    assert all('data-composition-verified="true"' in label for label in covers.values())
    assert len(covers) == 3
    assert "版面有疑慮" not in response.text


def test_board_serves_cutouts_from_its_own_mounted_route(client, vault_with_cutouts):
    response = client.get("/bridge/packaging/20260723-xieboran/cutout/host_v1_serious.png")

    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"


def test_board_uses_packaging_cutout_route(client, vault_with_cutouts):
    response = client.get("/bridge/packaging/20260723-xieboran")

    assert response.status_code == 200
    assert "/bridge/packaging/20260723-xieboran/cutout/host_v1_serious.png" in response.text
    assert "/bridge/projects/gate/thumbnail/cutout/" not in response.text


def test_board_shows_blocked_composition_reason(client, vault):
    (
        vault
        / "Attachments"
        / "packaging"
        / "20260723-xieboran"
        / "composition_receipts"
        / "punch-L1-r1.json"
    ).unlink()

    response = client.get("/bridge/packaging/20260723-xieboran")

    assert response.status_code == 200
    covers = _cover_labels(response.text)
    # 疑慮講在出問題的那一張底下，原因照實印出來
    assert 'data-composition-verified="false"' in covers["1"]
    assert "版面有疑慮：composition receipt 缺失" in covers["1"]
    assert "版面有疑慮" not in covers["2"] and "版面有疑慮" not in covers["3"]
    # 但它只是提醒，不是否決：這張照樣選得到，按鈕照樣在（修修的決定說了算）
    assert "disabled" not in covers["1"]
    assert _APPROVE_BUTTON in response.text


# ---------------------------------------------------------------------------
# board
# ---------------------------------------------------------------------------


def test_board_renders_packages_runners_and_flags(client):
    r = client.get("/bridge/packaging/20260723-xieboran")
    assert r.status_code == 200
    assert "標題 rank 1" in r.text
    assert "pkg-punch-L1-1.png" in r.text
    # 第 4–5 名的 panel_note 不再單獨列一區——那兩條在上面的標題欄位與「用哪一條
    # 標題」下拉本來就看得到（修修 2026-09-15：「根本一點意義都沒有」）。
    assert "落選標題" not in r.text
    assert "宣稱療效需 hedge" in r.text  # brand flag

    # 短片的改字欄在它自己的 tab 上（2026-09-14 起每一集都有 tab）。改標題這件事
    # 沒有消失，只是換了位置——這條測試就是用來守住「換位置 ≠ 拿掉」。
    short_board = client.get("/bridge/packaging/20260723-xieboran?cut=punch-S1")
    assert short_board.status_code == 200
    assert '<label for="st-punch-S1">標題</label>' in short_board.text
    assert re.search(
        r'<input class="pkg-title-text pkg-title-text--short" id="st-punch-S1" name="title_text_1"'
        r'[^>]*value="標題 rank 1"',
        short_board.text,
    )
    assert ">用這個標題</button>" in short_board.text


def test_board_conflict_409(client, vault):
    ep = vault / "Attachments" / "packaging" / "20260723-xieboran"
    (ep / "approval.sync-conflict-x.json").write_text("{}", encoding="utf-8")
    r = client.get("/bridge/packaging/20260723-xieboran")
    assert r.status_code == 409


def test_board_bad_json_422(client, vault):
    ep = vault / "Attachments" / "packaging" / "20260723-xieboran"
    (ep / "packages.json").write_text("{not json", encoding="utf-8")
    r = client.get("/bridge/packaging/20260723-xieboran")
    assert r.status_code == 422


def test_board_unknown_episode_404(client):
    assert client.get("/bridge/packaging/nope-000").status_code == 404


# ---------------------------------------------------------------------------
# approve
# ---------------------------------------------------------------------------


def test_approve_writes_approval_file_and_reload_shows_state(client, vault, monkeypatch):
    _write_composition_receipt(vault, rank=2)
    _stub_publish_prep(monkeypatch)
    r = client.post(
        "/bridge/packaging/20260723-xieboran/approve",
        data={"cut_id": "punch-L1", "decision": "approve", "primary_package": "2"},
        follow_redirects=False,
    )
    assert r.status_code == 303

    from shared.schemas.packaging import parse_approval_file

    ap = parse_approval_file(
        vault / "Attachments" / "packaging" / "20260723-xieboran" / "approval.json"
    )
    assert ap.episode == "20260723 謝伯讓"
    entry = next(a for a in ap.approvals if a.cut_id == "punch-L1")
    assert entry.approved is True
    assert entry.primary_package == 2
    assert entry.title_rank is None  # 沒挑標題 → 照舊由封面那組決定

    # 存完回到同一支，狀態格說「存好了」；之後再打開就是「已選」
    assert r.headers["location"] == "/bridge/packaging/20260723-xieboran?cut=punch-L1&saved=1"
    saved = client.get(r.headers["location"])
    assert _decided_status(saved.text) == "存好了"
    board = client.get("/bridge/packaging/20260723-xieboran")
    assert _decided_status(board.text) == "已選"
    assert "APPROVED" not in board.text
    # 分頁上也標「已選」，不必點進去才知道這支選過了
    assert re.search(r'>長精華 1<i class="pkg-tab-chosen">已選</i></a>', board.text)
    # 選中的是封面 2：重整後那張 radio 仍勾著（不是預設的第一張）
    assert _checked_radios(board.text, "primary_package") == ["2"]
    # 封面卡下的「Package #N」2026-09-15 拿掉（修修：「這種標示也拿掉」）。
    # 編號只剩 title 屬性（#1266 慣例：內部識別碼收進 title，不是刪掉），
    # 畫面上不再有那顆 chip
    assert "PKG 2" not in board.text
    assert ">Package #2<" not in board.text
    assert 'title="Package #2 · archetype' in board.text

    lst = client.get("/bridge/packaging")
    assert ">1<" in lst.text or "1</td>" in lst.text.replace(" ", "")


def test_approve_requires_primary_package(client):
    r = client.post(
        "/bridge/packaging/20260723-xieboran/approve",
        data={"cut_id": "punch-L1", "decision": "approve"},
        follow_redirects=False,
    )
    assert r.status_code == 400


def test_approve_unknown_cut_404(client):
    r = client.post(
        "/bridge/packaging/20260723-xieboran/approve",
        data={"cut_id": "nope-L9", "decision": "approve", "primary_package": "1"},
        follow_redirects=False,
    )
    assert r.status_code == 404


# ---------------------------------------------------------------------------
# short-title
# ---------------------------------------------------------------------------


def _packages(vault):
    return json.loads(
        (vault / "Attachments" / "packaging" / "20260723-xieboran" / "packages.json").read_text(
            encoding="utf-8"
        )
    )


def test_short_title_edit_persists_and_revalidates(client, vault):
    r = client.post(
        "/bridge/packaging/20260723-xieboran/title",
        data={"cut_id": "punch-S1", "title_text": "手機把你的腦腐掉了"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    short = next(c for c in _packages(vault)["cuts"] if c["cut_id"] == "punch-S1")
    assert short["titles"][0]["text"] == "手機把你的腦腐掉了"
    # thumbnail: null 顯式欄位在 round-trip 後仍在（schema 不對稱驗證仍過）
    assert "thumbnail" in short and short["thumbnail"] is None


def test_long_title_edit_allowed_and_records_original(client, vault):
    """修修 2026-07-30：長片也要能在 gate 手改字。

    D11「UI 零 LLM」禁的是 LLM 生成（VPS 叫不到桌機 Cowork），不禁人工編輯；
    舊版擋長片是實作自加的限制，ADR 無此決定。
    """
    r = client.post(
        "/bridge/packaging/20260723-xieboran/title",
        data={"cut_id": "punch-L1", "title_text": "改過的長片標題", "rank": "2"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    cut = next(c for c in _packages(vault)["cuts"] if c["cut_id"] == "punch-L1")
    t2 = next(t for t in cut["titles"] if t["rank"] == 2)
    assert t2["text"] == "改過的長片標題"
    # 原句必須留著 — 否則推導鏈會謊稱手改文字是 panel 產出
    assert t2["original_text"] and t2["original_text"] != "改過的長片標題"
    assert t2["edited_at"]
    t1 = next(t for t in cut["titles"] if t["rank"] == 1)
    assert not t1.get("original_text")


def test_long_title_repeat_edit_keeps_first_original(client, vault):
    for text in ("第一次改", "第二次改"):
        client.post(
            "/bridge/packaging/20260723-xieboran/title",
            data={"cut_id": "punch-L1", "title_text": text, "rank": "3"},
            follow_redirects=False,
        )
    cut = next(c for c in _packages(vault)["cuts"] if c["cut_id"] == "punch-L1")
    t3 = next(t for t in cut["titles"] if t["rank"] == 3)
    assert t3["text"] == "第二次改"
    assert t3["original_text"] not in ("第一次改", "第二次改")


def test_title_edit_empty_text_400(client):
    r = client.post(
        "/bridge/packaging/20260723-xieboran/title",
        data={"cut_id": "punch-L1", "title_text": "   ", "rank": "1"},
        follow_redirects=False,
    )
    assert r.status_code == 400


# ---------------------------------------------------------------------------
# schema container
# ---------------------------------------------------------------------------


def test_approval_file_rejects_duplicate_cut_ids():
    from pydantic import ValidationError

    from shared.schemas.packaging import ApprovalFileV1, ApprovalV1

    entry = ApprovalV1(
        cut_id="punch-L1",
        approved=True,
        primary_package=1,
        reject_note=None,
        decided_at=datetime.now(timezone.utc),
    )
    with pytest.raises(ValidationError):
        ApprovalFileV1(episode="ep", approvals=[entry, entry])


# ---------------------------------------------------------------------------
# 內容速覽（brief）
# ---------------------------------------------------------------------------


def _write_brief(vault, cut_id: str, payload: dict | str):
    d = vault / "Attachments" / "packaging" / "20260723-xieboran" / "briefs"
    d.mkdir(parents=True, exist_ok=True)
    text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
    (d / f"{cut_id}.json").write_text(text, encoding="utf-8")


def test_board_renders_brief_when_present(client, vault):
    """修修 2026-07-30：「我不太清楚這支影片在講什麼，所以也沒辦法判斷」。"""
    _write_brief(
        vault,
        "punch-L1",
        {
            "cut_id": "punch-L1",
            "one_liner": "談該不該把大腦外包給 AI",
            "duration": "10:16",
            "beats": [{"at": "03:40", "what": "改用健康當判準"}],
            "quotes": [{"at": "01:35", "speaker": "謝伯讓", "text": "我們直接把能力外包給AI"}],
            "caution": "02:24 那句是轉述極端派立場",
        },
    )
    body = client.get("/bridge/packaging/20260723-xieboran").text
    assert "這支在講什麼" in body
    assert "談該不該把大腦外包給 AI" in body
    assert "03:40" in body and "改用健康當判準" in body
    assert "我們直接把能力外包給AI" in body
    assert "轉述極端派立場" in body


def test_board_says_nothing_when_the_brief_is_missing(client):
    """沒有速覽就什麼都不說。

    舊行為是印「（這支還沒有內容速覽）」——那句在說「本來想給你這支在講什麼，但
    桌機端還沒生」，對站在 gate 前面的人給不出任何能做的事（修修 2026-09-15 點名）。
    """
    body = client.get("/bridge/packaging/20260723-xieboran").text
    assert "這支還沒有內容速覽" not in body
    assert "pkg-brief-missing" not in body
    assert _APPROVE_BUTTON in body  # 速覽缺席不影響裁決


def test_corrupt_brief_does_not_block_board(client, vault):
    """速覽是輔助資訊——它壞了不該擋掉裁決（approve 表單仍要在）。"""
    _write_brief(vault, "punch-L1", "{not json")
    r = client.get("/bridge/packaging/20260723-xieboran")
    assert r.status_code == 200
    assert "brief 壞檔" in r.text
    assert _APPROVE_BUTTON in r.text
    assert 'id="pkg-approve-punch-L1"' in r.text


def test_title_edit_is_always_visible_and_distinguishes_youtube_title(client):
    """YouTube 上架標題直接在列表上改，不收在 <details> 裡；封面大字另在〈組封面〉改。

    2026-12-21 新版：五條標題各是一格可以直接打字的欄位（`title_text_N`），跟挑
    哪一條的 radio 並排，都掛在「用這組標題和封面」那張表單上。`/title` 這條舊路
    仍然可用，改完一樣回到這一支。
    """
    r = client.post(
        "/bridge/packaging/20260723-xieboran/title",
        data={"cut_id": "punch-L1", "title_text": "改個字看看", "rank": "1"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert "edited=punch-L1" in r.headers["location"]

    body = client.get("/bridge/packaging/20260723-xieboran?edited=punch-L1").text
    section_at = body.index('<section class="pkg-block" id="title-edit-punch-L1"')
    # 不在任何沒收起來的 <details> 裡——打開頁面就看得到
    before = body[:section_at]
    assert before.count("<details") == before.count("</details>")
    section = body[section_at:].split("</section>", 1)[0]
    assert '<ul class="pkg-titles">' in section
    for rank in range(1, 6):
        assert re.search(
            rf'name="title_text_{rank}" form="pkg-approve-punch-L1"[^>]*value="', section
        ), f"第 {rank} 條標題沒有可以直接改的欄位"
    assert 'value="改個字看看"' in section  # 剛改的字讀得回來
    assert 'name="title_text"' not in body  # 舊的單格改字表單已經不在頁面上
    # 封面大字不在這裡改：封面區有「組封面 →」指過去，大字欄位在組封面編輯器裡
    assert 'href="#compose-punch-L1"' in body
    assert body.index('id="compose-punch-L1"') < body.index('name="big_text_1"')
    assert "Package #1" in body


# ---------------------------------------------------------------------------
# nav 入口（2026-07-30 修修：「VPS 上審封面跟 TITLE 的入口在哪裡？」）
# ---------------------------------------------------------------------------


def _nav_segment(body: str, href: str) -> str:
    return body.split(f'href="{href}"', 1)[1][:80]


def test_packaging_pages_mark_own_nav_active(client):
    """列表頁亮 PACKAGING；某一集的標題封面頁亮 PROJECTS（2026-12-21）。

    標題封面是某一集的其中一關，回這一集在左上角的集數列——所以單集頁跟其他
    單集關卡一樣歸在 PROJECTS 底下。不管哪一頁，都不是借用 BROOK。
    """
    listing = client.get("/bridge/packaging").text
    assert 'href="/bridge/packaging"' in listing, "列表頁缺 packaging nav 連結"
    assert 'class="active"' in _nav_segment(listing, "/bridge/packaging")

    board = client.get("/bridge/packaging/20260723-xieboran").text
    assert 'href="/bridge/packaging"' in board, "單集頁也要留著 packaging 入口"
    assert 'class="active"' in _nav_segment(board, "/bridge/projects")
    assert 'class="active"' not in _nav_segment(board, "/bridge/packaging")
    assert 'class="active"' not in _nav_segment(board, "/brook/handoff")


# ---------------------------------------------------------------------------
# 封面變體勾選（修修 2026-08-14：臉與封面大字都要能挑）
# ---------------------------------------------------------------------------


def _variant(vid: str, n: int) -> dict:
    return {
        "variant_id": vid,
        "thumbnail_png": f"Attachments/packaging/20260723-xieboran/var-{vid}.png",
        "host_cutout": "Attachments/cutouts/shosho/surprised/1.png",
        "guest_cutout": "Attachments/cutouts/podcast/20260723-xieboran/guest_v1_thoughtful.png",
        "big_text": ["沒有資源", "怎麼活下來"],
        "highlight_text": "活下來",
    }


@pytest.fixture
def vault_with_variants(vault):
    path = vault / "Attachments" / "packaging" / "20260723-xieboran" / "packages.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["cuts"][0]["packages"][0]["variants"] = [_variant("r1-a", 1), _variant("r1-b", 1)]
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return vault


def test_variant_select_writes_approval_without_approving(client, vault_with_variants):
    r = client.post(
        "/bridge/packaging/20260723-xieboran/variant",
        data={"cut_id": "punch-L1", "selected_variant": "r1-b"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    saved = json.loads(
        (
            vault_with_variants
            / "Attachments"
            / "packaging"
            / "20260723-xieboran"
            / "approval.json"
        ).read_text(encoding="utf-8")
    )
    entry = saved["approvals"][0]
    assert entry["selected_variant"] == "r1-b"
    assert entry["approved"] is False  # 挑臉不等於拍板


def test_variant_select_keeps_existing_approval(client, vault_with_variants, monkeypatch):
    _write_composition_receipt(vault_with_variants, rank=2)
    _stub_publish_prep(monkeypatch)
    client.post(
        "/bridge/packaging/20260723-xieboran/approve",
        data={"cut_id": "punch-L1", "decision": "approve", "primary_package": "2"},
        follow_redirects=False,
    )
    client.post(
        "/bridge/packaging/20260723-xieboran/variant",
        data={"cut_id": "punch-L1", "selected_variant": "r1-a"},
        follow_redirects=False,
    )
    saved = json.loads(
        (
            vault_with_variants
            / "Attachments"
            / "packaging"
            / "20260723-xieboran"
            / "approval.json"
        ).read_text(encoding="utf-8")
    )
    entry = saved["approvals"][0]
    assert entry["approved"] is True and entry["primary_package"] == 2
    assert entry["selected_variant"] == "r1-a"


def test_variant_unknown_id_404(client, vault_with_variants):
    r = client.post(
        "/bridge/packaging/20260723-xieboran/variant",
        data={"cut_id": "punch-L1", "selected_variant": "nope"},
        follow_redirects=False,
    )
    assert r.status_code == 404


def test_bigtext_request_saved_and_rendered_back(client, vault_with_variants):
    client.post(
        "/bridge/packaging/20260723-xieboran/variant",
        data={"cut_id": "punch-L1", "bigtext_request": "沒有資源／怎麼[活下來]"},
        follow_redirects=False,
    )
    board = client.get("/bridge/packaging/20260723-xieboran")
    assert "沒有資源／怎麼[活下來]" in board.text


def test_board_shows_variant_thumbnails(client, vault_with_variants):
    board = client.get("/bridge/packaging/20260723-xieboran")
    assert "var-r1-a.png" in board.text and "var-r1-b.png" in board.text


def test_approve_does_not_wipe_selected_variant(client, vault_with_variants, monkeypatch):
    """2026-08-14 browser UAT：勾完變體再 approve，選擇整個不見。"""
    _write_composition_receipt(vault_with_variants, rank=1)
    _stub_publish_prep(monkeypatch)
    client.post(
        "/bridge/packaging/20260723-xieboran/variant",
        data={"cut_id": "punch-L1", "selected_variant": "r1-b", "bigtext_request": "大字／[重出]"},
        follow_redirects=False,
    )
    client.post(
        "/bridge/packaging/20260723-xieboran/approve",
        data={"cut_id": "punch-L1", "decision": "approve", "primary_package": "1"},
        follow_redirects=False,
    )
    saved = json.loads(
        (
            vault_with_variants
            / "Attachments"
            / "packaging"
            / "20260723-xieboran"
            / "approval.json"
        ).read_text(encoding="utf-8")
    )
    entry = saved["approvals"][0]
    assert entry["approved"] is True
    assert entry["selected_variant"] == "r1-b"
    assert entry["bigtext_request"] == "大字／[重出]"


def test_variant_pick_alone_is_not_a_rejection(client, vault_with_variants):
    """2026-08-14 browser UAT：只挑變體時 board 顯示 REJECTED，會誤導。

    2026-09-15 Reject 拿掉之後只剩兩態，這條順勢守住「沒有任何一條路會再寫出
    REJECTED」——包含那個舊誤標：沒 decision 又沒挑過東西也曾被歸進 REJECTED。
    """
    client.post(
        "/bridge/packaging/20260723-xieboran/variant",
        data={"cut_id": "punch-L1", "selected_variant": "r1-a"},
        follow_redirects=False,
    )
    board = client.get("/bridge/packaging/20260723-xieboran")
    # 2026-12-21 起只剩「選過／還沒選」：挑變體不算選過，狀態格與分頁都不標「已選」
    assert _decided_status(board.text) == ""
    assert '<i class="pkg-tab-chosen">' not in board.text
    assert "REJECTED" not in board.text


# ---------------------------------------------------------------------------
# 組配方 → 桌機 render 一次（修修 2026-08-14：先選定再出圖）
# ---------------------------------------------------------------------------


@pytest.fixture
def vault_with_cutouts(vault):
    d = vault / "Attachments" / "cutouts" / "podcast" / "20260723-xieboran"
    d.mkdir(parents=True)
    for name in ("host_v1_serious.png", "host_v2_laughing.png", "guest_v1_serious.png"):
        (d / name).write_bytes(bytes.fromhex("89504e470d0a1a0a"))
    (d / "cutouts_manifest.json").write_text(
        json.dumps(
            {
                "validated": {
                    n: {}
                    for n in ("host_v1_serious.png", "host_v2_laughing.png", "guest_v1_serious.png")
                }
            }
        ),
        encoding="utf-8",
    )
    return vault


@pytest.fixture
def vault_with_all_cutouts(vault_with_cutouts):
    root = vault_with_cutouts / "Attachments" / "cutouts" / "podcast" / "20260723-xieboran"
    records = []
    for role in ("host", "guest"):
        for n in range(1, 10):
            emotion = ("serious", "explaining", "laughing")[(n - 1) % 3]
            name = f"{role}_v{n}_{emotion}.png"
            (root / name).write_bytes(bytes.fromhex("89504e470d0a1a0a"))
            records.append(
                {
                    "file": name,
                    "role": role,
                    "emotion": emotion,
                    "output_sha256": f"{n:064x}",
                }
            )
    (root / "cutouts_manifest.json").write_text(
        json.dumps(
            {
                "records": records,
                # Deliberately only v7-v9: picker must not use this map as a filter.
                "validated": {
                    f"{role}_v{n}_{('serious', 'explaining', 'laughing')[(n - 1) % 3]}.png": {}
                    for role in ("host", "guest")
                    for n in range(7, 10)
                },
            }
        ),
        encoding="utf-8",
    )
    path = vault_with_cutouts / "Attachments" / "packaging" / "20260723-xieboran" / "packages.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    package = payload["cuts"][0]["packages"][2]
    package["host_cutout"] = "Attachments/cutouts/podcast/20260723-xieboran/host_v6_laughing.png"
    package["guest_cutout"] = "Attachments/cutouts/podcast/20260723-xieboran/guest_v6_laughing.png"
    package["render_recipe"] = {
        "title_rank": 3,
        "host_cutout": package["host_cutout"],
        "guest_cutout": package["guest_cutout"],
        "big_text": ["分工是昆蟲", "人要變通才"],
        "highlight_text": "變通才",
        "title_max_width": 580,
        "guest_credit": "《逆分工》共同作者 林之晨",
        "requested_at": "2026-08-21T08:05:28+00:00",
        "geometry": {
            "host_height_pct": 112,
            "host_x_pct": -30,
            "host_y_pct": 0,
            "guest_height_pct": 112,
            "guest_x_pct": -18,
            "guest_y_pct": 0,
        },
        "geometry_manual": True,
        "book_cover": "Attachments/packaging/20260723-xieboran/book-cover.png",
        "book_cover_opacity": 0.42,
        "book_cover_brightness": 0.38,
        "book_cover_height_pct": 100,
    }
    (path.parent / "book-cover.png").write_bytes(bytes.fromhex("89504e470d0a1a0a"))
    (path.parent / "not-referenced.png").write_bytes(bytes.fromhex("89504e470d0a1a0a"))
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return vault_with_cutouts


def _compose(client, **over):
    data = {
        "cut_id": "punch-L1",
        "title_rank": "2",
        "host_cutout": "Attachments/cutouts/podcast/20260723-xieboran/host_v2_laughing.png",
        "guest_cutout": "Attachments/cutouts/podcast/20260723-xieboran/guest_v1_serious.png",
        "big_text_1": "沒有資源",
        "big_text_2": "怎麼活下來",
        "highlight_text": "活下來",
    }
    data.update(over)
    return client.post(
        "/bridge/packaging/20260723-xieboran/compose", data=data, follow_redirects=False
    )


def test_compose_writes_render_request(client, vault_with_cutouts):
    assert _compose(client).status_code == 303
    saved = json.loads(
        (
            vault_with_cutouts / "Attachments" / "packaging" / "20260723-xieboran" / "approval.json"
        ).read_text(encoding="utf-8")
    )
    req = saved["approvals"][0]["render_request"]
    assert req["title_rank"] == 2
    assert req["big_text"] == ["沒有資源", "怎麼活下來"]
    assert req["highlight_text"] == "活下來"
    assert req["host_cutout"].endswith("host_v2_laughing.png")
    assert req["rendered_png"] is None  # 還沒出圖


def test_compose_accepts_three_lines(client, vault_with_cutouts):
    """三行大字（修修 2026-08-15「第一支片／別求成功／別求爆紅」）。

    schema 本來就允許 1–3 行，表單卻只開兩格——第三段只能被丟掉或硬塞進同一行
    （九字一行會讓整塊字級從 100px 縮到 64px）。補上第三格讓它進得來也回得去。
    """
    r = _compose(
        client,
        big_text_1="第一支片",
        big_text_2="別求成功",
        big_text_3="別求爆紅",
        highlight_text="別求爆紅",
    )
    assert r.status_code == 303
    saved = json.loads(
        (
            vault_with_cutouts / "Attachments" / "packaging" / "20260723-xieboran" / "approval.json"
        ).read_text(encoding="utf-8")
    )
    req = saved["approvals"][0]["render_request"]
    assert req["big_text"] == ["第一支片", "別求成功", "別求爆紅"]
    # 表單要能把三行讀回格子裡，否則下次按存配方就掉一行
    board = client.get("/bridge/packaging/20260723-xieboran")
    assert 'name="big_text_3"' in board.text
    assert board.text.count("別求爆紅") >= 2  # 第三格 + 橘框詞


def test_saved_recipe_is_pending_not_rejected(client, vault_with_cutouts):
    """存配方 ≠ 退件（2026-08-15 browser UAT）。

    舊檔回退判讀原本只看 selected_variant / bigtext_request，剛存好配方的新集數
    三欄皆空 → 被判成 REJECTED，修修會以為自己退過件。
    """
    _compose(client)
    board = client.get("/bridge/packaging/20260723-xieboran")
    # 存配方不算選過：狀態格空白、分頁不標「已選」、也沒有任何退件字樣
    assert _decided_status(board.text) == ""
    assert '<i class="pkg-tab-chosen">' not in board.text
    assert "REJECTED" not in board.text


_GEO = {
    "host_height_pct": "140.0",
    "host_x_pct": "-26.6",
    "host_y_pct": "-34.5",
    "guest_height_pct": "113.8",
    "guest_x_pct": "-25.4",
    "guest_y_pct": "-1.3",
}


def _saved_req(vault):
    saved = json.loads(
        (vault / "Attachments" / "packaging" / "20260723-xieboran" / "approval.json").read_text(
            encoding="utf-8"
        )
    )
    return saved["approvals"][0]["render_request"]


def test_compose_saves_manual_geometry(client, vault_with_cutouts):
    """修修在預覽上拖完的位置要原封不動進 render_request（2026-08-15）。"""
    assert _compose(client, geometry_mode="manual", **_GEO).status_code == 303
    req = _saved_req(vault_with_cutouts)
    assert req["geometry_manual"] is True
    assert req["geometry"]["host_height_pct"] == 140.0
    assert req["geometry"]["guest_y_pct"] == -1.3


def test_compose_auto_keeps_geometry_but_unlocks_it(client, vault_with_cutouts):
    """不勾「用我調的位置」= 交還 solver，但數字留著當下次拖曳的起點。

    solver 每次 render 完都會把解出來的位置寫回 geometry；要是沒有 geometry_manual
    這個旗標，第一次寫回就等於把自己鎖死——之後換一張臉也不會重新解算。
    """
    _compose(client, geometry_mode="manual", **_GEO)
    _compose(client)  # 第二次不帶 geometry_mode → auto
    req = _saved_req(vault_with_cutouts)
    assert req["geometry_manual"] is False
    assert req["geometry"]["host_height_pct"] == 140.0  # 起點還在


def test_compose_saves_title_max_width(client, vault_with_cutouts):
    """大字寬度＝字級旋鈕（修修 2026-08-15：「封面抬頭的大小可以讓我調整嗎」）。

    composition 整塊縮字：fontSize = 100 * title_max_width / 行寬。他的 7 字大字
    在 580 下被縮到 82px，兩端跑到臉底下；調寬就是調字級。
    """
    assert _compose(client, title_max_width="720").status_code == 303
    assert _saved_req(vault_with_cutouts)["title_max_width"] == 720
    board = client.get("/bridge/packaging/20260723-xieboran")
    assert 'name="title_max_width"' in board.text
    assert 'value="720"' in board.text


def test_compose_saves_guest_credit(client, vault_with_cutouts):
    """來賓抬頭進配方（2026-08-15 回歸）。

    抬頭以前只活在桌機端的 spec 檔，render 端靠 glob 上一份 spec 撈。中間產物一搬
    進 _work/ 就撈不到 → 空字串 → composition 的 `#credit:empty{display:none}`
    把整行收掉，封面上的抬頭直接消失。收進配方就不靠檔案系統的巧合了。
    """
    assert _compose(client, guest_credit="泛科學知識長 鄭國威").status_code == 303
    assert _saved_req(vault_with_cutouts)["guest_credit"] == "泛科學知識長 鄭國威"
    board = client.get("/bridge/packaging/20260723-xieboran")
    assert 'name="guest_credit"' in board.text
    assert "泛科學知識長 鄭國威" in board.text


def test_compose_defaults_title_max_width(client, vault_with_cutouts):
    _compose(client)
    assert _saved_req(vault_with_cutouts)["title_max_width"] == 580


def test_compose_rejects_absurd_title_max_width(client, vault_with_cutouts):
    assert _compose(client, title_max_width="4000").status_code == 422


def test_compose_saves_title_font_px(client, vault_with_cutouts):
    """大字字級是獨立旋鈕（修修 2026-10-27：「我想要像 Cutout 一樣，可以用上下滾動來調大小」）。

    以前只有 title_max_width，而 composition 只縮不放：字級上限寫死 100px。短大字
    （「越可靠／越累」）在 580 寬底下本來就放得下，滾輪撐寬框、字不會變大；
    往下滾又碰不到 300 的下限，兩個方向都沒反應。
    """
    assert _compose(client, title_font_px="148").status_code == 303
    assert _saved_req(vault_with_cutouts)["title_font_px"] == 148
    board = client.get("/bridge/packaging/20260723-xieboran")
    assert 'name="title_font_px"' in board.text
    assert 'value="148"' in board.text


def test_compose_defaults_title_font_px_to_the_old_ceiling(client, vault_with_cutouts):
    """沒調過字級＝100px，跟舊規則一致，已存的封面不會因此變樣。"""
    _compose(client)
    assert _saved_req(vault_with_cutouts)["title_font_px"] == 100


@pytest.mark.parametrize("value", ["40", "400"])
def test_compose_rejects_absurd_title_font_px(client, vault_with_cutouts, value):
    assert _compose(client, title_font_px=value).status_code == 422


def test_compose_saves_title_font_weight(client, vault_with_cutouts):
    """大字字重可選（修修 2026-11-06：「我希望字型也可以改」）。

    設計系統只有一個字族 LINE Seed TW、四個字重 cut（Th／Rg／Bd／Eb），所以「字型」
    的可選項就是這四個字重；預設 bold＝2026-07-29 修修選定的封面字重。
    """
    assert _compose(client, title_font_weight="extrabold").status_code == 303
    assert _saved_req(vault_with_cutouts)["title_font_weight"] == "extrabold"
    board = client.get("/bridge/packaging/20260723-xieboran").text
    for value in ("thin", "regular", "bold", "extrabold"):
        assert f'name="title_font_weight" value="{value}"' in board
    assert 'value="extrabold" checked' in board


def test_compose_defaults_title_font_weight_to_bold(client, vault_with_cutouts):
    _compose(client)
    assert _saved_req(vault_with_cutouts)["title_font_weight"] == "bold"


def test_compose_rejects_font_weight_outside_the_design_system(client, vault_with_cutouts):
    assert _compose(client, title_font_weight="black").status_code == 422


def test_board_wheel_on_text_layer_drives_font_size(client, vault_with_cutouts):
    """滾輪停在大字上改的是字級，不再只是寬度框——寬度框跟著撐開才不會把字縮回去。"""
    board = client.get("/bridge/packaging/20260723-xieboran").text
    assert "title_font_px" in board
    wheel = board[board.index('addEventListener("wheel"') :]
    text_branch = wheel[: wheel.index('person.dataset.role === "book"')]
    assert "title_font_px" in text_branch


def test_geometry_inputs_cannot_reject_a_dragged_value(client, vault_with_cutouts):
    """拖出來的兩位小數不可以被瀏覽器擋下來。

    舊守法是盯著 `step="any"`：Chrome 的 step 基準點是初始 value，不是 0，所以
    step="0.1" 配上兩位小數的種子值會讓合法值變成 -21.69/-21.59/…，拖曳出來的數字
    幾乎都落在格子外，按存配方就跳「請輸入有效值」（修修 2026-08-15「數字不符合」）。

    2026-09-15 那十格收成 hidden（他說「這個欄位全部拿掉，因為我用不到」，排版一律
    用拖曳與滾輪），hidden input 根本不做數值驗證——同一個 bug 從此不可能發生。
    這條改守「它們不是會驗證的數字輸入格」，值仍照常送得出去。
    """
    _compose(client, geometry_mode="manual", **_GEO)
    board = client.get("/bridge/packaging/20260723-xieboran")

    assert 'type="number" step="any" data-geo=' not in board.text
    assert 'type="number"' not in board.text.split("data-geo=")[0][-60:]
    assert 'type="hidden" data-geo="host_height"' in board.text
    assert 'type="hidden" data-center-geo="width"' in board.text
    # 值照送：欄位名稱不能跟著版面一起消失
    assert 'name="host_height_pct"' in board.text
    assert 'name="center_height_px"' in board.text


def test_compose_rejects_out_of_range_geometry(client, vault_with_cutouts):
    """真的超出範圍（>400）才報「超出範圍」。"""
    r = _compose(client, geometry_mode="manual", **{**_GEO, "host_height_pct": "500"})
    assert r.status_code == 400
    assert "超出範圍" in r.text


def test_compose_reports_missing_geometry_distinctly_from_out_of_range(client, vault_with_cutouts):
    """高度 0＝前端沒送這個角色的欄位，訊息不可跟「超出範圍」混為一談。

    修修 2026-09-04 卡在這裡很久：預覽用 STAGE_DEFAULT 畫得好好的，送出的卻是
    空字串（落到 Form 預設 0.0），而錯誤訊息一律說「位置/大小超出範圍」，把
    client 沒填值誤導成他自己調錯，於是他反覆檢查根本沒問題的拖曳結果。
    """
    r = _compose(client, geometry_mode="manual", **{**_GEO, "guest_height_pct": "0"})
    assert r.status_code == 400
    assert "沒有送出" in r.text
    assert "guest" in r.text
    assert "超出範圍" not in r.text


def test_board_renders_layout_stage(client, vault_with_cutouts):
    """排版舞台要真的畫得出來：素材路徑、六個數字欄、手動勾選框。"""
    _compose(client, geometry_mode="manual", **_GEO)
    board = client.get("/bridge/packaging/20260723-xieboran")
    assert "/bridge/packaging/still-asset/bg" in board.text
    assert 'data-geo="host_height"' in board.text
    assert 'data-geo="guest_y"' in board.text
    assert 'name="geometry_mode"' in board.text
    assert "140.0" in board.text  # 欄位帶著存過的值回來


def test_layout_stage_exposes_rule_of_thirds_and_explicit_layer_controls(
    client, vault_with_cutouts
):
    """排版不能靠猜透明 PNG 的 hit-area：格線與三層控制都要明確可操作。"""
    board = client.get("/bridge/packaging/20260723-xieboran")

    assert board.status_code == 200
    for line in ("v1", "v2", "h1", "h2"):
        assert f'class="st-grid-line st-grid-line--{line}"' in board.text
    for role in ("center", "host", "guest"):
        assert f'data-layer-select="{role}"' in board.text
    # 「− 縮小／＋ 放大」2026-09-15 拿掉：滾輪對三種圖層本來就都生效，按鈕是
    # 同一件事的第二個入口（修修：「我都是用滑鼠滾輪」）。
    assert "data-layer-scale" not in board.text
    # 十格數字也收成 hidden；排版只剩拖曳與滾輪
    assert 'class="pkg-stage-nums"' not in board.text
    assert "修修大小" not in board.text
    assert "圖卡寬度" not in board.text
    assert 'class="pkg-render-progress"' in board.text
    assert 'aria-live="polite"' in board.text
    assert 'role="progressbar"' in board.text


def test_render_status_tracks_exact_recipe_and_terminal_thumbnail(
    client, vault_with_cutouts, monkeypatch, tmp_path
):
    import thousand_sunny.routers.packaging as pkg_module

    assert _compose(client, package_rank="1").status_code == 303
    req = _saved_req(vault_with_cutouts)
    requested_at = req["requested_at"]
    state_path = tmp_path / "render-watcher-state.json"
    monkeypatch.setattr(pkg_module, "_render_watcher_state_path", lambda: state_path)
    endpoint = "/bridge/packaging/20260723-xieboran/render-status/punch-L1/1"

    queued = client.get(endpoint, params={"requested_at": requested_at})
    assert queued.status_code == 200
    assert queued.json()["status"] == "queued"

    key = "20260723-xieboran/punch-L1/r1"
    for status in ("running", "failed"):
        state_path.write_text(
            json.dumps(
                {
                    key: {
                        "requested_at": requested_at,
                        "status": status,
                        "last_error": "renderer stopped" if status == "failed" else None,
                    }
                }
            ),
            encoding="utf-8",
        )
        response = client.get(endpoint, params={"requested_at": requested_at})
        assert response.status_code == 200
        assert response.json()["status"] == status
        if status == "failed":
            # 原始 stderr 搬到 error_detail，畫面上只顯示人話。2026-09-14 修修在
            # 進度條上讀到一整段 Python traceback，以為系統壞了——實際上只是
            # 冷啟動逾時。證物要留，但不該是他讀到的第一句。
            body = response.json()
            assert body["error"] is None
            assert body["error_detail"] == "renderer stopped"
            assert body["message"] == "封面 render 失敗"

    state_path.write_text(
        json.dumps(
            {
                key: {
                    "requested_at": requested_at,
                    "status": "done",
                    "rendered_at": "2026-08-27T14:00:00+00:00",
                    "last_error": None,
                }
            }
        ),
        encoding="utf-8",
    )
    done = client.get(endpoint, params={"requested_at": requested_at})
    assert done.status_code == 200
    assert done.json()["status"] == "done"
    assert done.json()["thumbnail_url"].startswith(
        "/bridge/packaging/20260723-xieboran/thumbnail/pkg-punch-L1-1.png?v="
    )


def test_render_status_fails_closed_for_wrong_request_or_route(
    client, vault_with_cutouts, monkeypatch, tmp_path
):
    import thousand_sunny.routers.packaging as pkg_module

    assert _compose(client, package_rank="1").status_code == 303
    monkeypatch.setattr(
        pkg_module, "_render_watcher_state_path", lambda: tmp_path / "missing-state.json"
    )
    base = "/bridge/packaging/20260723-xieboran/render-status"

    assert (
        client.get(
            f"{base}/punch-L1/1",
            params={"requested_at": "2026-01-01T00:00:00+00:00"},
        ).status_code
        == 409
    )
    assert client.get(f"{base}/wrong-cut/1", params={"requested_at": "x"}).status_code == 404
    assert client.get(f"{base}/punch-L1/3", params={"requested_at": "x"}).status_code == 409


def test_render_status_requires_bridge_auth(client, monkeypatch):
    import thousand_sunny.routers.packaging as pkg_module

    monkeypatch.setattr(pkg_module, "check_auth", lambda _: False)
    response = client.get(
        "/bridge/packaging/20260723-xieboran/render-status/punch-L1/1",
        params={"requested_at": "2026-08-27T13:17:07+00:00"},
    )
    assert response.status_code == 401


def test_board_hydrates_each_legacy_n2_package_from_its_own_receipt(client, vault_with_cutouts):
    """舊 Long package 沒 recipe 時，編輯器仍要從該 rank receipt 還原中央圖。"""
    board = client.get("/bridge/packaging/20260723-xieboran")

    assert board.status_code == 200
    assert 'class="st-center st-adjustable"' in board.text
    assert 'class="st-center-handle st-adjustable"' in board.text
    assert 'aria-label="拖曳橘框"' in board.text
    assert 'data-role="center"' in board.text
    for rank in (1, 2, 3):
        assert (
            f'"center_visual_asset": '
            f'"Attachments/packaging/20260723-xieboran/center-punch-L1-r{rank}.png"'
        ) in board.text
        assert f"/center-visual/punch-L1/{rank}" in board.text
        assert (
            client.get(f"/bridge/packaging/20260723-xieboran/center-visual/punch-L1/{rank}").content
            == b"center visual"
        )


def test_compose_saves_n2_center_asset_and_manual_geometry(client, vault_with_cutouts):
    response = _compose(
        client,
        package_rank="2",
        composition="thumbnail_reaction",
        big_text_1="",
        big_text_2="",
        highlight_text="",
        center_visual_asset=("Attachments/packaging/20260723-xieboran/center-punch-L1-r2.png"),
        center_width_pct="56.5",
        center_height_px="430",
        center_x_pct="52.0",
        center_y_pct="47.5",
        geometry_mode="manual",
        **_GEO,
    )

    assert response.status_code == 303
    path = vault_with_cutouts / "Attachments" / "packaging" / "20260723-xieboran" / "packages.json"
    packages = json.loads(path.read_text(encoding="utf-8"))["cuts"][0]["packages"]
    assert packages[0].get("render_recipe") is None
    assert packages[2].get("render_recipe") is None
    recipe = packages[1]["render_recipe"]
    assert recipe["composition"] == "thumbnail_reaction"
    assert recipe["big_text"] == []
    assert recipe["center_visual_asset"].endswith("center-punch-L1-r2.png")
    assert recipe["center_geometry"] == {
        "width_pct": 56.5,
        "height_px": 430.0,
        "x_pct": 52.0,
        "y_pct": 47.5,
    }


def test_compose_rejects_center_visual_from_another_package_rank(client, vault_with_cutouts):
    response = _compose(
        client,
        package_rank="2",
        composition="thumbnail_reaction",
        big_text_1="",
        big_text_2="",
        highlight_text="",
        center_visual_asset=("Attachments/packaging/20260723-xieboran/center-punch-L1-r1.png"),
        center_width_pct="53",
        center_height_px="455",
        center_x_pct="50",
        center_y_pct="50",
        geometry_mode="manual",
        **_GEO,
    )

    assert response.status_code == 409
    assert "package" in response.text.lower()


def test_compose_rejects_highlight_not_in_big_text(client, vault_with_cutouts):
    r = _compose(client, highlight_text="不存在")
    assert r.status_code == 400
    assert "不會有框" in r.text


def test_compose_rejects_unknown_cutout(client, vault_with_cutouts):
    r = _compose(client, host_cutout="Attachments/cutouts/podcast/20260723-xieboran/nope.png")
    assert r.status_code == 404


def test_compose_rejects_empty_big_text(client, vault_with_cutouts):
    r = _compose(client, big_text_1="", big_text_2="", highlight_text="")
    assert r.status_code == 400


def test_compose_keeps_approval_state(client, vault_with_cutouts, monkeypatch):
    _write_composition_receipt(vault_with_cutouts, rank=3)
    _stub_publish_prep(monkeypatch)
    client.post(
        "/bridge/packaging/20260723-xieboran/approve",
        data={"cut_id": "punch-L1", "decision": "approve", "primary_package": "3"},
        follow_redirects=False,
    )
    _compose(client)
    saved = json.loads(
        (
            vault_with_cutouts / "Attachments" / "packaging" / "20260723-xieboran" / "approval.json"
        ).read_text(encoding="utf-8")
    )
    entry = saved["approvals"][0]
    assert entry["approved"] is True and entry["primary_package"] == 3
    assert entry["render_request"]["title_rank"] == 2


def test_board_lists_cutout_choices(client, vault_with_cutouts):
    board = client.get("/bridge/packaging/20260723-xieboran")
    assert "host_v2_laughing.png" in board.text
    assert "guest_v1_serious.png" in board.text
    assert "存配方" in board.text


def test_board_lists_all_existing_manifest_records_in_vertical_picker(
    client, vault_with_all_cutouts
):
    board = client.get("/bridge/packaging/20260723-xieboran")

    assert board.status_code == 200
    for role in ("host", "guest"):
        for n in range(1, 10):
            assert f"{role}_v{n}_" in board.text
    assert "pkg-cutout-grid" in board.text
    assert "grid-template-columns: repeat(7, minmax(0, 1fr))" in board.text
    assert "aspect-ratio: 3 / 4" in board.text
    assert "object-fit: contain" in board.text


def test_cutout_preview_urls_are_content_versioned(client, vault_with_all_cutouts):
    board = client.get("/bridge/packaging/20260723-xieboran")
    expected = hashlib.sha256(bytes.fromhex("89504e470d0a1a0a")).hexdigest()

    assert board.status_code == 200
    assert "guest_v6_laughing.png?v=" + expected in board.text
    assert 'data-preview-url="/bridge/packaging/20260723-xieboran/cutout/' in board.text
    # 檔名收進 title，畫面上只留表情——同一件事以前印兩次。
    assert 'title="guest_v6_laughing.png">laughing<' in board.text


def test_package_three_recipe_is_loaded_and_switchable(client, vault_with_all_cutouts):
    board = client.get("/bridge/packaging/20260723-xieboran")

    assert board.status_code == 200
    assert 'data-package-rank="3"' in board.text
    assert "host_v6_laughing.png" in board.text
    assert "guest_v6_laughing.png" in board.text
    assert '"host_x_pct": -30' in board.text
    assert '"guest_x_pct": -18' in board.text
    assert '"host_height_pct": 112' in board.text
    assert "loadPackageRecipe" in board.text


def test_package_rank_query_selects_that_editor(client, vault_with_all_cutouts):
    board = client.get("/bridge/packaging/20260723-xieboran?package_rank=1")

    rank_one = board.text.index('data-package-rank="1"')
    rank_three = board.text.index('data-package-rank="3"')
    assert 'aria-selected="true"' in board.text[rank_one : rank_one + 220]
    assert 'aria-selected="false"' in board.text[rank_three : rank_three + 220]


def test_stage_previews_only_episode_local_recipe_referenced_book_cover(
    client, vault_with_all_cutouts
):
    board = client.get("/bridge/packaging/20260723-xieboran?package_rank=3")
    expected = "/bridge/packaging/20260723-xieboran/recipe-asset/book-cover.png"

    assert expected in board.text
    assert "syncStageBook" in board.text
    assert client.get(expected).status_code == 200
    assert (
        client.get(
            "/bridge/packaging/20260723-xieboran/recipe-asset/not-referenced.png"
        ).status_code
        == 404
    )


def test_compose_rejects_book_cover_outside_episode(client, vault_with_all_cutouts):
    other = vault_with_all_cutouts / "Attachments" / "packaging" / "another-episode" / "book.png"
    other.parent.mkdir()
    other.write_bytes(bytes.fromhex("89504e470d0a1a0a"))

    response = _compose(
        client,
        package_rank="3",
        book_cover="Attachments/packaging/another-episode/book.png",
        host_cutout="Attachments/cutouts/podcast/20260723-xieboran/host_v6_laughing.png",
        guest_cutout="Attachments/cutouts/podcast/20260723-xieboran/guest_v6_laughing.png",
    )

    assert response.status_code == 403
    assert "episode" in response.text


def test_compose_saves_book_cover_position_and_size(client, vault_with_all_cutouts):
    """書封跟來賓、大字一樣能在 gate 上拖、滾輪縮放（修修 2026-10-11）。

    以前書封只能置中，大小也只有桌機端改得到。
    """
    response = _compose(
        client,
        package_rank="3",
        title_rank="3",
        host_cutout="Attachments/cutouts/podcast/20260723-xieboran/host_v6_laughing.png",
        guest_cutout="Attachments/cutouts/podcast/20260723-xieboran/guest_v6_laughing.png",
        book_cover="Attachments/packaging/20260723-xieboran/book-cover.png",
        book_cover_height_pct="121.5",
        book_cover_x_pct="58.25",
        book_cover_y_pct="46.5",
    )
    assert response.status_code == 303
    path = (
        vault_with_all_cutouts / "Attachments" / "packaging" / "20260723-xieboran" / "packages.json"
    )
    recipe = json.loads(path.read_text(encoding="utf-8"))["cuts"][0]["packages"][2]["render_recipe"]
    assert recipe["book_cover_height_pct"] == 121.5
    assert (recipe["book_cover_x_pct"], recipe["book_cover_y_pct"]) == (58.25, 46.5)


def test_book_cover_is_a_selectable_layer_like_guest_and_text(client, vault_with_all_cutouts):
    """書封在人物與字塊底下，要先在圖層列選它才拖得到——跟其他圖層同一套操作。"""
    board = client.get("/bridge/packaging/20260723-xieboran?package_rank=3").text

    assert 'class="st-book st-adjustable" data-role="book"' in board
    button = board[board.index('data-layer-select="book"') :]
    assert "disabled" not in button[: button.index(">")]  # 這個 package 有書封
    assert 'name="book_cover_x_pct" value="50.0"' in board
    assert 'name="book_cover_y_pct" value="50.0"' in board
    assert '.pkg-stage-inner[data-selected-role="book"] .st-book' in board


def test_book_cover_layer_is_disabled_without_a_book(client, vault_with_all_cutouts):
    board = client.get("/bridge/packaging/20260723-xieboran?package_rank=1").text
    button = board[board.index('data-layer-select="book"') :]

    assert "disabled" in button[: button.index(">")]


def test_book_cover_position_defaults_match_the_composition():
    """預設中心點 50/50 必須跟 composition 一致，否則預覽與成品從第一秒就不同位置。"""
    req = RenderRequestV1(
        title_rank=1,
        host_cutout="Attachments/cutouts/podcast/ep/host_1_serious.png",
        guest_cutout="Attachments/cutouts/podcast/ep/guest_1_serious.png",
        big_text=["一行"],
        book_cover="Attachments/packaging/ep/book.png",
        requested_at=datetime.now(timezone.utc),
    )
    assert (req.book_cover_x_pct, req.book_cover_y_pct) == (50.0, 50.0)
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        RenderRequestV1.model_validate({**req.model_dump(mode="json"), "book_cover_x_pct": 101})

    root = Path(__file__).resolve().parents[1]
    composition = (root / "video/compositions/thumbnail_full/index.html").read_text(
        encoding="utf-8"
    )
    # composition：flex 置中再做 relative 位移，50/50 時位移為 0——舊配方重出圖逐像素不變
    assert "left: calc(var(--book-x, 50%) - 50%); top: calc(var(--book-y, 50%) - 50%);" in (
        composition
    )
    assert '"book_cover_x_pct":      { "type": "number", "default": 50 }' in composition
    board = (root / "thousand_sunny/templates/bridge/packaging_board.html").read_text(
        encoding="utf-8"
    )
    assert "left: var(--book-x, 50%); top: var(--book-y, 50%);" in board


def test_compose_updates_only_the_selected_package_recipe(client, vault_with_all_cutouts):
    response = _compose(
        client,
        package_rank="3",
        title_rank="3",
        host_cutout=("Attachments/cutouts/podcast/20260723-xieboran/host_v6_laughing.png"),
        guest_cutout=("Attachments/cutouts/podcast/20260723-xieboran/guest_v6_laughing.png"),
        geometry_mode="manual",
        **_GEO,
    )
    assert response.status_code == 303
    path = (
        vault_with_all_cutouts / "Attachments" / "packaging" / "20260723-xieboran" / "packages.json"
    )
    packages = json.loads(path.read_text(encoding="utf-8"))["cuts"][0]["packages"]

    assert packages[0].get("render_recipe") is None
    assert packages[1].get("render_recipe") is None
    assert packages[2]["render_recipe"]["host_cutout"].endswith("host_v6_laughing.png")
    assert packages[2]["render_recipe"]["geometry"]["host_height_pct"] == 140.0


def test_title_edit_records_original_when_key_exists_as_null(client, vault):
    """2026-08-14 UAT：packages.json 帶 original_text: null 時，setdefault 不會寫入。"""
    path = vault / "Attachments" / "packaging" / "20260723-xieboran" / "packages.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    for tt in data["cuts"][0]["titles"]:
        tt["original_text"] = None
        tt["edited_at"] = None
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    client.post(
        "/bridge/packaging/20260723-xieboran/title",
        data={"cut_id": "punch-L1", "rank": "2", "title_text": "改過的標題"},
        follow_redirects=False,
    )
    saved = json.loads(path.read_text(encoding="utf-8"))
    target = next(t for t in saved["cuts"][0]["titles"] if t["rank"] == 2)
    assert target["text"] == "改過的標題"
    assert target["original_text"] == "標題 rank 2"
    assert target["edited_at"] is not None


def test_focused_board_only_shows_selected_cut(router_client):
    """面板只渲染被選中的那支；tab 列仍然列出全部（否則就沒有導覽了）。

    2026-09-14 短片也有了自己的 tab，所以「punch-S1 完全不出現」不再是正確的
    斷言——它會以連結形式出現在 tab 列上。真正要守的是**面板**沒有渲染它。
    """
    response = router_client.get("/bridge/packaging/20260723-xieboran?cut=punch-L1")

    assert response.status_code == 200
    assert response.text.count('<article class="pkg-cut"') == 1
    assert '<article class="pkg-cut" id="packaging-panel" aria-label="punch-L1">' in response.text
    assert 'aria-label="punch-S1"' not in response.text
    # 短片仍然點得到
    assert "?cut=punch-S1" in response.text


def _write_parallel_packaging_manifest(vault: Path, raw: str | None = None) -> Path:
    path = vault / "Attachments" / "packaging" / "20260723-xieboran" / "manifest.json"
    if raw is None:
        payload = {
            "cuts": {
                "full": {"emitted": "2026-08-27T01:00:00+00:00"},
                "value-L01": {
                    "rank": 1,
                    "title": "第一支 Long Highlight",
                    "video": {"status": "running"},
                    "packaging": {"status": "queued"},
                },
                "value-L02": {
                    "rank": 2,
                    "title": "第二支 Long Highlight",
                    "video": {"status": "queued"},
                    "packaging": {"status": "queued"},
                },
                "punch-L04": {
                    "rank": 3,
                    "title": "第三支 Long Highlight",
                    "video": {"status": "queued"},
                    "packaging": {"status": "failed"},
                },
            }
        }
        raw = json.dumps(payload, ensure_ascii=False)
    path.write_text(raw, encoding="utf-8")
    return path


def test_manifest_enables_full_and_three_long_tabs_with_pending_panels(router_client, vault):
    packages_path = vault / "Attachments" / "packaging" / "20260723-xieboran" / "packages.json"
    packages = json.loads(packages_path.read_text(encoding="utf-8"))
    packages["cuts"][0]["cut_id"] = "full"
    packages_path.write_text(json.dumps(packages, ensure_ascii=False), encoding="utf-8")
    _write_parallel_packaging_manifest(vault)

    board = router_client.get("/bridge/packaging/20260723-xieboran")

    assert board.status_code == 200
    assert '<nav class="pkg-tabs" aria-label="這一集的影片">' in board.text
    # 完整節目 + 長精華 1-3 + 這個 fixture 的那支短片 = 5。短片在 2026-09-14 之前完全
    # 沒有 tab，而 tab 一開頁面就只渲染選中的那支——等於短片整個點不到。
    assert board.text.count('<a class="pkg-tab" ') == 5
    for name in ("完整節目", "長精華 1", "長精華 2", "長精華 3", "短片 1"):
        assert f">{name}<" in board.text, name
    # 沒指定哪一支就停在第一個分頁（完整節目），而且只有它標成目前這頁
    tabs = board.text.split('<nav class="pkg-tabs"', 1)[1].split("</nav>", 1)[0]
    assert tabs.count('aria-current="page"') == 1
    assert re.search(r'\?cut=full"\s+title="[^"]*" aria-current="page">完整節目<', tabs)
    assert "?cut=punch-S1" in board.text

    pending = router_client.get("/bridge/packaging/20260723-xieboran?cut=value-L01")
    assert pending.status_code == 200
    # 還沒做好的那支：說一句「還在做」，不畫半套的面板
    assert (
        '<p class="pkg-wait" id="packaging-panel">長精華 1的標題與封面還在做。</p>' in pending.text
    )
    assert '<article class="pkg-cut"' not in pending.text
    # 帳本給的工作名留在分頁的 title 上，滑過去看得到
    assert 'title="第一支 Long Highlight"' in pending.text
    # 2026-12-21 起分頁與面板都不印機器狀態字
    for word in ("QUEUED", "RUNNING", "READY", "Packaging 製作中"):
        assert word not in pending.text


@pytest.mark.parametrize(
    "raw",
    [
        "{broken",
        '{"cuts":{"full":{},"full":{"emitted":"2026-08-27T01:00:00Z"}}}',
        '{"cuts":{"value-L01":{"rank":1},"value-L02":{"rank":1}}}',
    ],
)
def test_packaging_manifest_malformed_or_duplicate_fails_closed(router_client, vault, raw):
    _write_parallel_packaging_manifest(vault, raw)

    response = router_client.get("/bridge/packaging/20260723-xieboran")

    assert response.status_code == 422
    assert "manifest.json" in response.text


def test_a_fourth_long_highlight_gets_its_own_tab(router_client, vault):
    """選段不限三支（2026-12-21：手冊本來就寫「幾支都可以」），第四支不再 422。"""
    packages_path = vault / "Attachments" / "packaging" / "20260723-xieboran" / "packages.json"
    packages = json.loads(packages_path.read_text(encoding="utf-8"))
    packages["cuts"][0]["cut_id"] = "full"
    packages_path.write_text(json.dumps(packages, ensure_ascii=False), encoding="utf-8")
    path = _write_parallel_packaging_manifest(vault)
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["cuts"]["value-L05"] = {
        "rank": 4,
        "title": "第四支 Long Highlight",
        "packaging": {"status": "queued"},
    }
    path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")

    board = router_client.get("/bridge/packaging/20260723-xieboran")

    assert board.status_code == 200
    assert ">長精華 4<" in board.text
    assert "?cut=value-L05" in board.text


def test_packaging_approval_hands_selected_title_and_thumbnail_to_publish(
    router_client, monkeypatch
):
    """成品已經登錄的話，按下去就把選的標題與封面填進那一支的上傳資料。

    2026-12-21 起按完不跳去發布頁，留在這一支、狀態格說「存好了」。
    """
    import thousand_sunny.routers.packaging as pkg_module

    updates: list[tuple[int, dict]] = []
    monkeypatch.setattr(
        pkg_module,
        "get_release",
        lambda episode, cut_id: {
            "episode": episode,
            "cut_id": cut_id,
            "targets": [{"id": 42, "platform": "youtube", "status": "draft"}],
        },
    )
    monkeypatch.setattr(
        pkg_module,
        "update_target",
        lambda target_id, **fields: updates.append((target_id, fields)),
    )

    response = router_client.post(
        "/bridge/packaging/20260723-xieboran/approve",
        data={"cut_id": "punch-L1", "decision": "approve", "primary_package": "2"},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"] == (
        "/bridge/packaging/20260723-xieboran?cut=punch-L1&saved=1"
    )
    assert updates == [
        (
            42,
            {
                "title": "標題 rank 2",
                "thumbnail_path": ("Attachments/packaging/20260723-xieboran/pkg-punch-L1-2.png"),
            },
        )
    ]


def test_packaging_approval_without_a_release_only_records_the_choice(router_client, monkeypatch):
    """成品還沒輸出時按下去：只記錄，**不**開 Resolve 輸出（2026-12-21 起）。

    舊行為是順手開輸出並帶 `release_pending=1` 回來輪詢。那天驗收站拿舊資料庫，
    以為完整版還沒輸出，一按就把 G 槽上的完整版蓋掉。輸出完由 `finish_export`
    把已選的標題封面接上（見 test_finished_export_applies_the_approved_packaging）。
    """
    import thousand_sunny.routers.packaging as pkg_module

    monkeypatch.setattr(pkg_module, "get_release", lambda episode, cut_id: None)
    starts: list[tuple[str, str]] = []
    monkeypatch.setattr(
        pkg_module,
        "_ensure_publish_prep",
        lambda episode, cut_id: starts.append((episode, cut_id)),
    )
    monkeypatch.setattr(pkg_module, "_release_from_receipt", lambda episode, cut_id: None)
    response = router_client.post(
        "/bridge/packaging/20260723-xieboran/approve",
        data={"cut_id": "punch-L1", "decision": "approve", "primary_package": "1"},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"] == (
        "/bridge/packaging/20260723-xieboran?cut=punch-L1&saved=1"
    )
    assert "release_pending" not in response.headers["location"]
    assert starts == []


def test_old_release_pending_links_no_longer_poll(router_client, monkeypatch):
    """舊網址帶 `release_pending=1` 打開：沒有橫幅、沒有輪詢，就是一般的頁面。

    以前這個參數會讓頁面每幾秒 fetch 自己一次等輸出完成。2026-12-21 起打開這頁
    只讀，唯一的自動重讀是描述草稿正在寫的時候（而且只在那個狀態下才會啟動）。
    """
    import thousand_sunny.routers.packaging as pkg_module

    monkeypatch.setattr(pkg_module, "get_release", lambda episode, cut_id: None)
    response = router_client.get(
        "/bridge/packaging/20260723-xieboran?cut=punch-L1&release_pending=1"
    )

    assert response.status_code == 200
    assert "fetch(window.location.href" not in response.text
    assert "正在由 Resolve 匯出全解析成品" not in response.text
    # 重讀只掛在「描述正在寫」底下；這一支沒有在寫，所以那個標記不在頁面上
    assert response.text.count("window.location.reload()") == 1
    assert 'if (document.querySelector("[data-desc-generating]"))' in response.text
    assert 'class="pkg-desc-state" data-desc-generating' not in response.text


def _write_publish_prep_receipt(episodes_root: Path, payload: dict) -> None:
    exports = episodes_root / "20260723 謝伯讓" / "highlights" / "exports"
    exports.mkdir(parents=True, exist_ok=True)
    (exports / ".publish_prep_punch-L1.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8"
    )


def test_a_failed_export_says_so_instead_of_claiming_it_is_still_running(
    router_client, monkeypatch, tmp_path
):
    """輸出失敗就說失敗，附上原因；不要說「還在跑」，也不要輪詢。

    修修 2026-09-18 實際踩到：child 早就 exit 1 了，畫面還在說「正在由 Resolve
    匯出全解析成品」。看起來跟還在跑一模一樣。2026-12-21 起狀態行直接讀輸出收據。
    """
    import thousand_sunny.routers.packaging as pkg_module
    from shared.background_job import new_job

    episodes = tmp_path / "episodes"
    _write_publish_prep_receipt(
        episodes,
        {
            **new_job(
                status="failed",
                timeout_seconds=600,
                episode="20260723 謝伯讓",
                cut_id="punch-L1",
            ),
            "error": "background child exited (1)",
        },
    )
    monkeypatch.setenv("PODCAST_EPISODES_ROOT", str(episodes))
    monkeypatch.setattr(pkg_module, "get_release", lambda episode, cut_id: None)

    response = router_client.get("/bridge/packaging/20260723-xieboran?cut=punch-L1")

    assert response.status_code == 200
    status = response.text.split('<p class="pkg-export pkg-export--failed" role="status">', 1)[1]
    status = status.split("</p>", 1)[0]
    assert "<b>上次輸出失敗</b>" in status
    assert "background child exited (1)" in status
    # 說完失敗就不要再說「正在輸出」，也不要輪詢——輪詢本身就是「還在跑」的訊號
    assert "正在用 Resolve 輸出" not in response.text
    assert "fetch(window.location.href" not in response.text


def test_export_status_line_says_none_rendering_or_ready(router_client, monkeypatch, tmp_path):
    """狀態行的另外三態：還沒輸出／正在輸出／輸出好了。"""
    import thousand_sunny.routers.packaging as pkg_module
    from shared.background_job import new_job

    episodes = tmp_path / "episodes"
    (episodes / "20260723 謝伯讓").mkdir(parents=True)
    monkeypatch.setenv("PODCAST_EPISODES_ROOT", str(episodes))
    release: dict[str, object] = {}
    monkeypatch.setattr(pkg_module, "get_release", lambda episode, cut_id: release or None)

    def board() -> str:
        return router_client.get("/bridge/packaging/20260723-xieboran?cut=punch-L1").text

    assert '<p class="pkg-export pkg-export--none" role="status">' in board()
    assert "<b>還沒輸出</b>" in board()

    _write_publish_prep_receipt(
        episodes,
        new_job(
            status="rendering",
            timeout_seconds=3600,
            episode="20260723 謝伯讓",
            cut_id="punch-L1",
        ),
    )
    assert "pkg-export--rendering" in board()
    assert "<b>正在用 Resolve 輸出</b>" in board()

    release.update(
        {
            "rendered_at": "2026-12-18T14:02:00+00:00",
            "duration_sec": 3796.0,
            "targets": [{"id": 1, "platform": "youtube", "status": "draft"}],
        }
    )
    ready = board()
    assert "pkg-export--ready" in ready
    # 時間換成台北時間，長度換成分鐘
    assert "<b>12/18 22:02 輸出好了</b>・63 分鐘" in ready


def test_rendering_status_says_when_the_export_started(router_client, monkeypatch, tmp_path):
    """「正在用 Resolve 輸出」後面要接「・HH:MM 開始」——收據上寫的是 started_at。

    輸出收據由 `new_job()` 寫（`_ensure_publish_prep` 與看成片頁的
    `_start_publish_prep` 都是），欄位叫 `started_at`，沒有 `created_at`。
    """
    import thousand_sunny.routers.packaging as pkg_module
    from shared.background_job import new_job

    episodes = tmp_path / "episodes"
    job = new_job(
        status="rendering",
        timeout_seconds=3600,
        episode="20260723 謝伯讓",
        cut_id="punch-L1",
    )
    job["started_at"] = "2026-12-18T14:02:00+00:00"
    _write_publish_prep_receipt(episodes, job)
    monkeypatch.setenv("PODCAST_EPISODES_ROOT", str(episodes))
    monkeypatch.setattr(pkg_module, "get_release", lambda episode, cut_id: None)

    body = router_client.get("/bridge/packaging/20260723-xieboran?cut=punch-L1").text

    assert "<b>正在用 Resolve 輸出</b>・12/18 22:02 開始" in body


def test_the_failure_probe_cannot_take_the_whole_board_down(router_client, monkeypatch):
    """`PODCAST_EPISODES_ROOT` 沒設時，board 仍然要開得起來。

    第一版直接呼叫 `_episode_dir`，它沒設變數就丟 503——於是一面「輔助診斷」的
    橫幅有了否決整頁的權力，連挑封面都進不去。跟 #1287 是同一類錯。
    """
    import thousand_sunny.routers.packaging as pkg_module

    monkeypatch.delenv("PODCAST_EPISODES_ROOT", raising=False)
    monkeypatch.setattr(pkg_module, "get_release", lambda episode, cut_id: None)

    response = router_client.get(
        "/bridge/packaging/20260723-xieboran?cut=punch-L1&release_pending=1"
    )

    assert response.status_code == 200
    # 查不到就當「還沒輸出」，不是整頁 503
    assert '<p class="pkg-export pkg-export--none" role="status">' in response.text
    assert _APPROVE_BUTTON in response.text


def _write_approved(vault: Path, *, primary_package: int, title_rank: int | None = None) -> None:
    entry = {
        "cut_id": "punch-L1",
        "approved": True,
        "primary_package": primary_package,
        "reject_note": None,
        "decided_at": datetime.now(timezone.utc).isoformat(),
    }
    if title_rank is not None:
        entry["title_rank"] = title_rank
    path = vault / "Attachments" / "packaging" / "20260723-xieboran" / "approval.json"
    path.write_text(
        json.dumps({"episode": "20260723 謝伯讓", "approvals": [entry]}, ensure_ascii=False),
        encoding="utf-8",
    )


def _forbid(monkeypatch, *names: str) -> None:
    """把這幾支換成一碰就炸的替身——用來證明某條路**沒有**做某件事。"""
    import thousand_sunny.routers.packaging as pkg_module

    def boom_for(name: str):
        def boom(*args, **kwargs):
            raise AssertionError(f"這條路不該呼叫 {name}")

        return boom

    for name in names:
        monkeypatch.setattr(pkg_module, name, boom_for(name))


def test_opening_the_board_with_old_pending_params_changes_nothing(
    router_client, vault, monkeypatch
):
    """打開這頁只讀：舊網址的 `release_pending`／`description_pending` 一律忽略。

    舊行為：帶 `release_pending=1` 打開，會去登錄 release、把核准的標題封面寫進
    上傳資料、叫 Claude 寫描述，然後轉去發布頁。2026-12-21 起這些只在按下按鈕
    （approve）或輸出完成（`finish_export`）時發生——打開一頁不該改任何東西。
    """
    import thousand_sunny.routers.packaging as pkg_module

    _write_approved(vault, primary_package=3)
    monkeypatch.setattr(
        pkg_module,
        "get_release",
        lambda episode, cut_id: {"targets": [{"id": 88, "platform": "youtube", "status": "draft"}]},
    )
    _forbid(
        monkeypatch,
        "_release_from_receipt",
        "_ensure_description_handoff",
        "_start_description_draft",
        "_apply_packaging_to_release",
        "_ensure_publish_prep",
        "update_target",
        "register_release",
    )

    for query in (
        "release_pending=1",
        "description_pending=1",
        "release_pending=1&description_pending=1",
    ):
        response = router_client.get(
            f"/bridge/packaging/20260723-xieboran?cut=punch-L1&{query}",
            follow_redirects=False,
        )
        assert response.status_code == 200, query
        assert "/bridge/publish/" not in response.headers.get("location", "")
        assert _decided_status(response.text) == "已選"


def test_finished_export_applies_the_approved_packaging(vault, monkeypatch):
    """輸出完成後由 `finish_export` 接手：登錄、套上已核准的標題封面、開始寫描述。

    這原本是「帶 release_pending 打開頁面」順手做的事；2026-12-21 起改由輸出那支
    背景程式結束時呼叫（看成片頁的「用 Resolve 輸出」、工作台的完整版輸出）。
    """
    monkeypatch.setenv("VAULT_PATH", str(vault))
    import thousand_sunny.routers.packaging as pkg_module

    _write_approved(vault, primary_package=3)
    release = {"targets": [{"id": 88, "platform": "youtube", "status": "draft"}]}
    monkeypatch.setattr(pkg_module, "_release_from_receipt", lambda episode, cut_id: release)
    updates: list[tuple[int, dict]] = []
    monkeypatch.setattr(
        pkg_module,
        "update_target",
        lambda target_id, **fields: updates.append((target_id, fields)),
    )
    handoffs: list[tuple[str, str]] = []
    monkeypatch.setattr(
        pkg_module,
        "_ensure_description_handoff",
        lambda episode, cut_id, rel: handoffs.append((episode, cut_id)) or "generating",
    )

    pkg_module.finish_export("20260723 謝伯讓", "punch-L1")

    assert updates == [
        (
            88,
            {
                "title": "標題 rank 3",
                "thumbnail_path": ("Attachments/packaging/20260723-xieboran/pkg-punch-L1-3.png"),
            },
        )
    ]
    assert handoffs == [("20260723 謝伯讓", "punch-L1")]


def test_finished_export_waits_for_an_approval(vault, monkeypatch):
    """還沒選標題封面就輸出完：只登錄，不填標題、不寫描述（描述要等標題定了）。"""
    monkeypatch.setenv("VAULT_PATH", str(vault))
    import thousand_sunny.routers.packaging as pkg_module

    release = {"targets": [{"id": 88, "platform": "youtube", "status": "draft"}]}
    registered: list[tuple[str, str]] = []
    monkeypatch.setattr(
        pkg_module,
        "_release_from_receipt",
        lambda episode, cut_id: registered.append((episode, cut_id)) or release,
    )
    _forbid(monkeypatch, "update_target", "_ensure_description_handoff")

    pkg_module.finish_export("20260723 謝伯讓", "punch-L1")

    assert registered == [("20260723 謝伯讓", "punch-L1")]


def test_render_receipt_is_registered_by_web_runtime(monkeypatch, tmp_path):
    import thousand_sunny.routers.packaging as pkg_module

    episodes = tmp_path / "episodes"
    exports = episodes / "20260721 鄭國威" / "highlights" / "exports"
    exports.mkdir(parents=True)
    video = exports / "R11.mp4"
    video.write_bytes(b"full-resolution-master")
    receipt = exports / ".publish_prep_R11.json"
    receipt.write_text(
        json.dumps(
            {
                "status": "rendered",
                "episode": "20260721 鄭國威",
                "cuts": [
                    {
                        "cut_id": "R11",
                        "format": "long",
                        "work_title": "職人精神",
                        "file": str(video),
                        "file_bytes": video.stat().st_size,
                        "duration_sec": 421.4,
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    state: dict[str, object] = {"release": None, "registered": None}
    monkeypatch.setenv("PODCAST_EPISODES_ROOT", str(episodes))
    monkeypatch.setattr(pkg_module, "get_release", lambda episode, cut_id: state["release"])

    def register(*args, **kwargs):
        state["registered"] = (args, kwargs)
        return 7

    def ensure(release_id, platform):
        state["release"] = {
            "id": release_id,
            "episode": "20260721 鄭國威",
            "cut_id": "R11",
            "targets": [{"id": 9, "platform": platform, "status": "draft"}],
        }
        return 9

    monkeypatch.setattr(pkg_module, "register_release", register)
    monkeypatch.setattr(pkg_module, "ensure_target", ensure)

    release = pkg_module._release_from_receipt("20260721 鄭國威", "R11")

    assert release == state["release"]
    args, kwargs = state["registered"]
    assert args[:3] == ("20260721 鄭國威", "R11", "long")
    assert Path(args[3]) == video
    assert kwargs["file_bytes"] == video.stat().st_size


def test_human_can_approve_long_package_without_composition_receipt(
    router_client, vault, monkeypatch
):
    """Composition evidence is advisory once a human explicitly approves."""
    import thousand_sunny.routers.packaging as pkg_module

    monkeypatch.setattr(pkg_module, "_release_from_receipt", lambda episode, cut_id: None)
    monkeypatch.setattr(pkg_module, "_ensure_publish_prep", lambda episode, cut_id: None)
    (
        vault
        / "Attachments"
        / "packaging"
        / "20260723-xieboran"
        / "composition_receipts"
        / "punch-L1-r1.json"
    ).unlink()
    response = router_client.post(
        "/bridge/packaging/20260723-xieboran/approve",
        data={"cut_id": "punch-L1", "decision": "approve", "primary_package": "1"},
        follow_redirects=False,
    )

    assert response.status_code == 303


def test_full_episode_does_not_require_long_highlight_composition_receipt(
    router_client, vault, monkeypatch, tmp_path
):
    """N1 full episodes must not be routed through the N2 reaction receipt gate."""
    import thousand_sunny.routers.packaging as pkg_module

    ep = vault / "Attachments" / "packaging" / "20260723-xieboran"
    packages_path = ep / "packages.json"
    payload = json.loads(packages_path.read_text(encoding="utf-8"))
    payload["cuts"][0]["cut_id"] = "full"
    packages_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    # 2026-12-21 起核准只記錄決定、不輸出影片，所以也不再先問「封存了沒」——那一關
    # 移到真正要輸出的地方。這裡刻意**不**封存，並讓 `_require_editorial_master`
    # 一碰就炸：完整版沒封存也選得了標題封面。PODCAST_EPISODES_ROOT 指向空的暫存
    # 目錄，免得 `.env` 的 `G:/Footages` 生效、測試讀到真實硬碟。
    monkeypatch.setenv("PODCAST_EPISODES_ROOT", str(tmp_path))
    monkeypatch.setattr(pkg_module, "_release_from_receipt", lambda episode, cut_id: None)
    _forbid(monkeypatch, "_require_editorial_master")

    board = router_client.get("/bridge/packaging/20260723-xieboran")
    assert board.status_code == 200
    # 舊行為是印一則「本檢查對這一集不適用」的告示。對要挑封面的人，一個不適用的
    # 檢查等於沒有這項檢查，不必出現（修修 2026-09-15）。重點是它**不會**被擋。
    assert "COMPOSITION GATE NOT APPLICABLE" not in board.text
    assert "版面已驗證" not in board.text
    assert "版面有疑慮" not in board.text
    covers = _cover_labels(board.text)
    assert all('data-composition-verified="true"' in label for label in covers.values())
    assert 'data-composition-required="false"' in board.text
    assert (
        '<button class="sho-btn" type="submit" form="pkg-approve-full">用這組標題和封面</button>'
        in board.text
    )
    assert "COMPOSITION BLOCKED：中央主圖或保護區尚未通過驗證。" not in board.text

    response = router_client.post(
        "/bridge/packaging/20260723-xieboran/approve",
        data={"cut_id": "full", "decision": "approve", "primary_package": "1"},
        follow_redirects=False,
    )

    assert response.status_code == 303


def test_human_can_override_occluded_center_visual_warning(router_client, vault, monkeypatch):
    import thousand_sunny.routers.packaging as pkg_module

    _write_composition_receipt(
        vault,
        host_bbox={"x": 300, "y": 40, "width": 380, "height": 680},
    )
    monkeypatch.setattr(pkg_module, "_release_from_receipt", lambda episode, cut_id: None)
    monkeypatch.setattr(pkg_module, "_ensure_publish_prep", lambda episode, cut_id: None)

    response = router_client.post(
        "/bridge/packaging/20260723-xieboran/approve",
        data={"cut_id": "punch-L1", "decision": "approve", "primary_package": "1"},
        follow_redirects=False,
    )

    assert response.status_code == 303


@pytest.mark.parametrize("tamper", ["legacy-v1", "thumbnail-bytes"])
def test_human_can_override_legacy_or_tampered_composition_warning(
    router_client, vault, monkeypatch, tamper
):
    import thousand_sunny.routers.packaging as pkg_module

    ep = vault / "Attachments" / "packaging" / "20260723-xieboran"
    if tamper == "legacy-v1":
        receipt = ep / "composition_receipts" / "punch-L1-r1.json"
        payload = json.loads(receipt.read_text(encoding="utf-8"))
        payload["schema"] = "nakama.long_thumbnail_composition.v1"
        receipt.write_text(json.dumps(payload), encoding="utf-8")
    else:
        (ep / "pkg-punch-L1-1.png").write_bytes(b"tampered after receipt")
    monkeypatch.setattr(pkg_module, "_release_from_receipt", lambda episode, cut_id: None)
    monkeypatch.setattr(pkg_module, "_ensure_publish_prep", lambda episode, cut_id: None)

    response = router_client.post(
        "/bridge/packaging/20260723-xieboran/approve",
        data={"cut_id": "punch-L1", "decision": "approve", "primary_package": "1"},
        follow_redirects=False,
    )
    assert response.status_code == 303


def test_human_can_override_missing_center_visual_asset_warning(router_client, vault, monkeypatch):
    import thousand_sunny.routers.packaging as pkg_module

    _write_composition_receipt(vault, create_center_asset=False)
    (vault / "Attachments" / "packaging" / "20260723-xieboran" / "center-punch-L1-r1.png").unlink()
    monkeypatch.setattr(pkg_module, "_release_from_receipt", lambda episode, cut_id: None)
    monkeypatch.setattr(pkg_module, "_ensure_publish_prep", lambda episode, cut_id: None)

    response = router_client.post(
        "/bridge/packaging/20260723-xieboran/approve",
        data={"cut_id": "punch-L1", "decision": "approve", "primary_package": "1"},
        follow_redirects=False,
    )

    assert response.status_code == 303


def test_short_approval_does_not_require_composition_receipt(router_client, monkeypatch):
    import thousand_sunny.routers.packaging as pkg_module

    monkeypatch.setattr(
        pkg_module,
        "get_release",
        lambda episode, cut_id: {"targets": [{"id": 42, "platform": "youtube", "status": "draft"}]},
    )
    monkeypatch.setattr(pkg_module, "update_target", lambda target_id, **fields: None)

    response = router_client.post(
        "/bridge/packaging/20260723-xieboran/approve",
        data={"cut_id": "punch-S1", "decision": "approve", "primary_package": "1"},
        follow_redirects=False,
    )

    assert response.status_code == 303


def test_packaging_approval_starts_missing_description_draft(router_client, monkeypatch):
    import thousand_sunny.routers.packaging as pkg_module

    release = {
        "targets": [
            {
                "id": 42,
                "platform": "youtube",
                "status": "draft",
                "description": "",
                "error": None,
            }
        ]
    }
    started = []
    monkeypatch.setattr(pkg_module, "get_release", lambda episode, cut_id: release)
    monkeypatch.setattr(pkg_module, "update_target", lambda target_id, **fields: None)
    monkeypatch.setattr(
        pkg_module,
        "_start_description_draft",
        lambda episode, cut_id, target_id: started.append((episode, cut_id, target_id)),
    )

    response = router_client.post(
        "/bridge/packaging/20260723-xieboran/approve",
        data={"cut_id": "punch-L1", "decision": "approve", "primary_package": "1"},
        follow_redirects=False,
    )

    assert response.status_code == 303
    # 2026-12-21 起不再帶 description_pending 回來輪詢；回到這一支，描述區自己說「正在寫」
    assert response.headers["location"] == (
        "/bridge/packaging/20260723-xieboran?cut=punch-L1&saved=1"
    )
    assert started == [("20260723 謝伯讓", "punch-L1", 42)]


def _release_target_with(*, description: str = "", error: str | None = None):
    return lambda episode, cut_id: {
        "targets": [
            {
                "id": 42,
                "platform": "youtube",
                "status": "draft",
                "description": description,
                "error": error,
            }
        ]
    }


_DRAFT_BUTTON = '<button class="sho-btn sho-btn--ghost" type="submit" form="desc-draft-punch-L1">寫描述草稿</button>'


def _desc_section(body: str) -> str:
    return body.split('id="desc-edit-punch-L1"', 1)[1].split("</section>", 1)[0]


def test_description_interruption_is_visible_and_retryable(client, monkeypatch):
    """描述草稿中斷了：不再說「正在寫」，並給一顆「寫描述草稿」重來。

    2026-12-21 新版描述區只有一句短狀態＋按鈕，不再印中斷原因的橫幅——要守的是
    「中斷之後不會假裝還在寫、也不會卡住」，而且按下去真的會重開一次。
    """
    import thousand_sunny.routers.packaging as pkg_module

    _stub_publish_prep(monkeypatch)
    client.post(
        "/bridge/packaging/20260723-xieboran/approve",
        data={"cut_id": "punch-L1", "decision": "approve", "primary_package": "1"},
        follow_redirects=False,
    )
    monkeypatch.setattr(
        pkg_module,
        "get_release",
        _release_target_with(
            error="DESCRIPTION_DRAFT_INTERRUPTED: RuntimeError: subscription unavailable"
        ),
    )

    response = client.get("/bridge/packaging/20260723-xieboran?cut=punch-L1")

    assert response.status_code == 200
    section = _desc_section(response.text)
    assert "正在寫描述草稿" not in section
    assert "data-desc-generating" not in section  # 不會一直重讀
    assert _DRAFT_BUTTON in section
    assert re.search(
        r'<form id="desc-draft-punch-L1" method="post" '
        r'action="/bridge/packaging/20260723-xieboran/description/retry" hidden>\s*'
        r'<input type="hidden" name="cut_id" value="punch-L1">',
        response.text,
    )

    started: list[tuple[str, str, int]] = []
    monkeypatch.setattr(
        pkg_module,
        "_start_description_draft",
        lambda episode, cut_id, target_id: started.append((episode, cut_id, target_id)),
    )
    retry = client.post(
        "/bridge/packaging/20260723-xieboran/description/retry",
        data={"cut_id": "punch-L1"},
        follow_redirects=False,
    )
    assert retry.status_code == 303
    assert retry.headers["location"] == (
        "/bridge/packaging/20260723-xieboran?cut=punch-L1#desc-edit-punch-L1"
    )
    assert started == [("20260723 謝伯讓", "punch-L1", 42)]


def test_description_generation_status_is_visible(client, monkeypatch, tmp_path):
    """描述正在寫：描述區說「正在寫描述草稿」，頁面 5 秒後自己重讀一次。

    2026-12-21 起不再有 pollDescription 與計秒器；重讀只在這個狀態下啟動，而且
    這時候不給「寫描述草稿」——同一支不該同時開兩份草稿。
    """
    import thousand_sunny.routers.packaging as pkg_module
    from shared.background_job import atomic_job_write, new_job

    monkeypatch.setenv("NAKAMA_DATA_DIR", str(tmp_path / "data"))
    atomic_job_write(
        pkg_module._description_job_path("20260723 謝伯讓", "punch-L1"),
        new_job(status="generating", timeout_seconds=600),
    )
    _stub_publish_prep(monkeypatch)
    client.post(
        "/bridge/packaging/20260723-xieboran/approve",
        data={"cut_id": "punch-L1", "decision": "approve", "primary_package": "1"},
        follow_redirects=False,
    )
    monkeypatch.setattr(
        pkg_module, "get_release", _release_target_with(error="DESCRIPTION_DRAFT_GENERATING")
    )

    response = client.get("/bridge/packaging/20260723-xieboran?cut=punch-L1")

    assert response.status_code == 200
    section = _desc_section(response.text)
    assert '<span class="pkg-desc-state" data-desc-generating>正在寫描述草稿</span>' in section
    assert _DRAFT_BUTTON not in section
    assert 'if (document.querySelector("[data-desc-generating]"))' in response.text
    assert "window.setTimeout(() => window.location.reload(), 5000);" in response.text
    assert "pollDescription" not in response.text


def test_the_banner_says_no_number_at_all_when_the_receipt_cannot_be_read(
    client, monkeypatch, tmp_path
):
    """收據的時間讀不出來時，「正在寫」照常出現，但**不准掰一個秒數**。

    「還要多久」一旦不準，比不說更糟——修修會照著那個數字決定要不要再等。
    2026-12-21 新版乾脆不顯示秒數；這條守的是收據壞了頁面照樣開、也不冒出數字。
    """
    import thousand_sunny.routers.packaging as pkg_module
    from shared.background_job import new_job

    monkeypatch.setenv("NAKAMA_DATA_DIR", str(tmp_path / "data"))
    _stub_publish_prep(monkeypatch)
    client.post(
        "/bridge/packaging/20260723-xieboran/approve",
        data={"cut_id": "punch-L1", "decision": "approve", "primary_package": "1"},
        follow_redirects=False,
    )
    monkeypatch.setattr(
        pkg_module, "get_release", _release_target_with(error="DESCRIPTION_DRAFT_GENERATING")
    )
    job_path = pkg_module._description_job_path("20260723 謝伯讓", "punch-L1")
    job = new_job(
        status="generating",
        timeout_seconds=900,
        episode="20260723 謝伯讓",
        cut_id="punch-L1",
        target_id=42,
    )
    # deadline 還在未來（所以不算過期、仍是 generating），但起跑時刻被手改壞了。
    job["started_at"] = "not-a-timestamp"
    job_path.parent.mkdir(parents=True, exist_ok=True)
    job_path.write_text(json.dumps(job), encoding="utf-8")

    response = client.get("/bridge/packaging/20260723-xieboran?cut=punch-L1")

    assert response.status_code == 200
    section = _desc_section(response.text)
    # 狀態就是這一句，後面不接任何秒數
    assert "data-desc-generating>正在寫描述草稿</span>" in section
    assert 'id="description-elapsed"' not in response.text
    assert "data-started-at=" not in response.text
    assert "data-limit-sec=" not in response.text


_PROVENANCE = {
    "supply": "envato",
    "source": "https://elements.envato.com/photo-placeholder-ABC123",
    "query": "cockatiel on indoor play stand",
    "why": "扣回 03:29 那個 beat：被照顧得好好的寵物就是「圈養」的畫面",
}


def _receipt_payload(vault, **overrides) -> dict:
    _write_composition_receipt(vault)
    receipt = (
        vault
        / "Attachments"
        / "packaging"
        / "20260723-xieboran"
        / "composition_receipts"
        / "punch-L1-r1.json"
    )
    payload = json.loads(receipt.read_text(encoding="utf-8"))
    payload.update(overrides)
    return payload


def test_v3_receipt_carries_the_center_card_provenance(vault):
    from thousand_sunny.routers.packaging import LongThumbnailCompositionReceiptV2

    payload = _receipt_payload(
        vault,
        schema="nakama.long_thumbnail_composition.v3",
        center_provenance=_PROVENANCE,
    )
    parsed = LongThumbnailCompositionReceiptV2.model_validate(payload)
    assert parsed.center_provenance is not None
    assert parsed.center_provenance.supply == "envato"


def test_v3_receipt_without_provenance_is_rejected(vault):
    """v3 就是為了這個欄位才存在——少了它就不是 v3。"""
    from pydantic import ValidationError

    from thousand_sunny.routers.packaging import LongThumbnailCompositionReceiptV2

    payload = _receipt_payload(vault, schema="nakama.long_thumbnail_composition.v3")
    with pytest.raises(ValidationError, match="center_provenance"):
        LongThumbnailCompositionReceiptV2.model_validate(payload)


def test_legacy_v2_receipt_still_gates_without_provenance(vault):
    """2026-08-29 之前的 12 份 receipt 都是 v2，其中三份已核准——不追溯作廢。"""
    from thousand_sunny.routers.packaging import LongThumbnailCompositionReceiptV2

    parsed = LongThumbnailCompositionReceiptV2.model_validate(_receipt_payload(vault))
    assert parsed.center_provenance is None


def test_v2_receipt_carrying_provenance_is_rejected_as_hand_edited(vault):
    from pydantic import ValidationError

    from thousand_sunny.routers.packaging import LongThumbnailCompositionReceiptV2

    payload = _receipt_payload(vault, center_provenance=_PROVENANCE)
    with pytest.raises(ValidationError, match="schema 版號"):
        LongThumbnailCompositionReceiptV2.model_validate(payload)


def _stage_candidate_pool(vault, *, candidate_id="22KBKWG", width=1600, height=900):
    """一支 cut 的中央卡候選池——gate 上那排可以點的圖庫縮圖。"""
    ep = vault / "Attachments" / "packaging" / "20260723-xieboran"
    pool_dir = ep / "center-candidates"
    pool_dir.mkdir(parents=True, exist_ok=True)
    name = f"punch-L1-{candidate_id}.png"
    (pool_dir / name).write_bytes(bytes.fromhex("89504e470d0a1a0a"))
    pool_dir.joinpath("punch-L1.json").write_text(
        json.dumps(
            {
                "schema": "nakama.center_card_candidates.v1",
                "episode": "20260723 謝伯讓",
                "cut_id": "punch-L1",
                "generated_at": "2026-08-29T12:00:00+00:00",
                "candidates": [
                    {
                        "candidate_id": candidate_id,
                        "preview_png": (
                            f"Attachments/packaging/20260723-xieboran/center-candidates/{name}"
                        ),
                        "width": width,
                        "height": height,
                        "title": "golden retriever lying on a yellow sofa",
                        "author": "LightFieldStudios",
                        "supply": "envato",
                        "source": f"https://elements.envato.com/a-pampered-dog-{candidate_id}",
                        "query": "pampered dog on sofa",
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return f"Attachments/packaging/20260723-xieboran/center-candidates/{name}"


def _compose_center(client, center_visual_asset):
    return _compose(
        client,
        package_rank="2",
        composition="thumbnail_reaction",
        big_text_1="",
        big_text_2="",
        highlight_text="",
        center_visual_asset=center_visual_asset,
        center_width_pct="53",
        center_height_px="455",
        center_x_pct="50",
        center_y_pct="50",
        geometry_mode="manual",
        **_GEO,
    )


def test_compose_accepts_a_center_image_picked_from_the_candidate_pool(client, vault_with_cutouts):
    """修修 2026-08-29 要的就是這個：在 gate 上把中央圖換掉。"""
    asset = _stage_candidate_pool(vault_with_cutouts)

    assert _compose_center(client, asset).status_code == 303

    path = vault_with_cutouts / "Attachments" / "packaging" / "20260723-xieboran" / "packages.json"
    recipe = json.loads(path.read_text(encoding="utf-8"))["cuts"][0]["packages"][1]["render_recipe"]
    assert recipe["center_visual_asset"] == asset


def test_compose_still_refuses_a_center_path_outside_the_pool(client, vault_with_cutouts):
    """放寬到候選池，不是放寬成任意 vault 路徑輸入。"""
    _stage_candidate_pool(vault_with_cutouts)

    response = _compose_center(client, "Attachments/packaging/20260723-xieboran/not-referenced.png")
    assert response.status_code == 409


def test_candidate_preview_is_served_and_unknown_ids_are_not(client, vault_with_cutouts):
    _stage_candidate_pool(vault_with_cutouts)
    base = "/bridge/packaging/20260723-xieboran/center-candidate/punch-L1"

    assert client.get(f"{base}/22KBKWG").status_code == 200
    assert client.get(f"{base}/NOSUCHID").status_code == 404


def test_board_offers_the_pool_as_clickable_thumbnails(client, vault_with_cutouts):
    _stage_candidate_pool(vault_with_cutouts)

    board = client.get("/bridge/packaging/20260723-xieboran")

    assert "data-center-pool" in board.text
    assert "center-candidate/punch-L1/22KBKWG" in board.text


def test_a_broken_pool_file_does_not_take_the_gate_down(client, vault_with_cutouts):
    """候選池是錦上添花——壞掉時 gate 仍然要能核准。"""
    ep = vault_with_cutouts / "Attachments" / "packaging" / "20260723-xieboran"
    pool = ep / "center-candidates"
    pool.mkdir(parents=True, exist_ok=True)
    (pool / "punch-L1.json").write_text("{ not json", encoding="utf-8")

    board = client.get("/bridge/packaging/20260723-xieboran")

    assert board.status_code == 200
    # 版面標題那串字也出現在 JS 註解裡——用挑圖容器本身當判準才是真的沒渲染。
    assert "data-center-pool" not in board.text


def test_center_search_request_is_queued_for_the_desktop(client, vault_with_cutouts):
    """候選都不滿意時寫下需求——Bridge 叫不到圖庫，只能排請求（同 bigtext_request）。"""
    response = client.post(
        "/bridge/packaging/20260723-xieboran/center-search",
        data={"cut_id": "punch-L1", "center_search_request": "我要拉布拉多，不要鸚鵡"},
        follow_redirects=False,
    )

    assert response.status_code == 303
    saved = json.loads(
        (
            vault_with_cutouts / "Attachments" / "packaging" / "20260723-xieboran" / "approval.json"
        ).read_text(encoding="utf-8")
    )
    entry = next(a for a in saved["approvals"] if a["cut_id"] == "punch-L1")
    assert entry["center_search_request"] == "我要拉布拉多，不要鸚鵡"
    # 排需求不是裁決——沒按過 Approve/Reject 就不該把 decision 寫成什麼
    assert entry["decision"] is None


def test_center_search_needs_actual_words(client, vault_with_cutouts):
    response = client.post(
        "/bridge/packaging/20260723-xieboran/center-search",
        data={"cut_id": "punch-L1", "center_search_request": "   "},
        follow_redirects=False,
    )
    assert response.status_code == 400


def test_center_search_redirect_keeps_the_cut_in_focus(client, vault_with_cutouts):
    """存完跳回 Full tab 是 2026-08-29 的實際災情——看起來像什麼都沒發生。"""
    response = client.post(
        "/bridge/packaging/20260723-xieboran/center-search",
        data={"cut_id": "punch-L1", "center_search_request": "要看得到柵欄"},
        follow_redirects=False,
    )
    assert "cut=punch-L1" in response.headers["location"]


def test_compose_redirect_keeps_the_cut_in_focus(client, vault_with_cutouts):
    response = _compose(client)

    assert response.status_code == 303
    location = response.headers["location"]
    assert "cut=punch-L1" in location and "composed=punch-L1" in location


def test_a_queued_search_request_is_shown_with_its_timing_caveat(client, vault_with_cutouts):
    client.post(
        "/bridge/packaging/20260723-xieboran/center-search",
        data={"cut_id": "punch-L1", "center_search_request": "我要拉布拉多"},
        follow_redirects=False,
    )

    board = client.get("/bridge/packaging/20260723-xieboran?cut=punch-L1")

    assert "我要拉布拉多" in board.text
    assert "不是即時的" in board.text


def _saved_recipe(vault, rank=2):
    path = vault / "Attachments" / "packaging" / "20260723-xieboran" / "packages.json"
    packages = json.loads(path.read_text(encoding="utf-8"))["cuts"][0]["packages"]
    return next(p for p in packages if p["title_rank"] == rank)["render_recipe"]


def test_picking_a_candidate_records_its_provenance_in_the_recipe(client, vault_with_cutouts):
    """來歷要跟著配方走——桌機端會把預覽換成授權檔，一換檔名就回溯不到候選了。"""
    asset = _stage_candidate_pool(vault_with_cutouts)

    assert _compose_center(client, asset).status_code == 303

    provenance = _saved_recipe(vault_with_cutouts)["center_provenance"]
    assert provenance["supply"] == "envato"
    assert provenance["source"].endswith("22KBKWG")
    assert provenance["query"] == "pampered dog on sofa"


def test_the_reason_recorded_is_the_users_own_search_request(client, vault_with_cutouts):
    """修修打的找圖需求就是他要這張圖的理由——用他的原話，不要編一個。"""
    asset = _stage_candidate_pool(vault_with_cutouts)
    client.post(
        "/bridge/packaging/20260723-xieboran/center-search",
        data={"cut_id": "punch-L1", "center_search_request": "我要拉布拉多，要看得到柵欄"},
        follow_redirects=False,
    )

    _compose_center(client, asset)

    assert (
        _saved_recipe(vault_with_cutouts)["center_provenance"]["why"]
        == "我要拉布拉多，要看得到柵欄"
    )


def test_picking_without_a_reason_records_that_fact_rather_than_inventing_one(
    client, vault_with_cutouts
):
    asset = _stage_candidate_pool(vault_with_cutouts)

    _compose_center(client, asset)

    why = _saved_recipe(vault_with_cutouts)["center_provenance"]["why"]
    assert "未附理由" in why


def test_keeping_the_existing_centre_carries_its_provenance_forward(client, vault_with_cutouts):
    """挑的是原本那張就沿用舊來歷，不無中生有。"""
    response = _compose_center(
        client, "Attachments/packaging/20260723-xieboran/center-punch-L1-r2.png"
    )

    assert response.status_code == 303
    # 這個 fixture 的舊配方沒有來歷（v2 時代的資料），所以維持 None——不編造
    assert _saved_recipe(vault_with_cutouts)["center_provenance"] is None


def _board_css() -> str:
    from pathlib import Path

    return (
        Path(__file__).resolve().parents[1]
        / "thousand_sunny"
        / "templates"
        / "bridge"
        / "packaging_board.html"
    ).read_text(encoding="utf-8")


def test_selected_state_outranks_the_ghost_button_rule():
    """`body.sho .sho-btn--ghost` 是 (0,2,1)——選中規則沒有 body.sho 前綴就會被蓋掉。

    2026-08-29 修修回報「點下去都沒有顯示我目前正在處於哪一個選項」，圖層按鈕與
    package 分頁兩處都中。
    """
    css = _board_css()
    for selector in (
        'body.sho .pkg-recipe-tab[aria-selected="true"]',
        'body.sho .pkg-layer-button[aria-pressed="true"]',
    ):
        assert selector in css, selector
    # 沒有前綴的舊寫法不該復活
    assert '\n  .pkg-layer-button[aria-pressed="true"] {' not in css
    assert '\n  .pkg-recipe-tab[aria-selected="true"] {' not in css


def test_stage_material_width_limits_outrank_the_global_img_reset():
    """`.sho img { max-width: 100% }` 是 (0,1,1)，會蓋掉舞台自己宣告的上限。

    後果不是「預覽放不大」而已——composition 沒有寬度上限，所以超過撞牆點之後
    成品仍在放大，而預覽凍住：所見不等於所得（修修 2026-08-29 回報）。
    """
    css = _board_css()
    assert "body.sho .st-person { max-width: none; }" in css
    # 書封的大小 2026-10-11 交給修修用滾輪決定，composition 拿掉了上限，預覽也不能有
    assert "body.sho .st-book { max-width: none; }" in css


def test_the_preview_does_not_cap_people_where_the_composition_does_not():
    """兩個 composition 的 #host/#guest 都沒有 max-width——預覽也不可以有。"""
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "video" / "compositions"
    for name in ("thumbnail_reaction", "thumbnail_full"):
        block = (root / name / "index.html").read_text(encoding="utf-8")
        start = block.index("#host, #guest {")
        assert "max-width" not in block[start : start + 200], name


def _heartbeat_state(**over):
    from datetime import datetime, timezone

    row = {
        "episode_slug": "20260723-xieboran",
        "cut_id": "punch-L1",
        "package_rank": None,
        "seen_at": datetime.now(timezone.utc).isoformat(),
        "pid": 123,
    }
    row.update(over)
    return {"_watchers": {"k": row}}


def test_a_live_watcher_covering_the_cut_is_recognised():
    from thousand_sunny.routers.packaging import _watcher_covering

    assert _watcher_covering(_heartbeat_state(), "20260723-xieboran", "punch-L1", 1) is not None


def test_a_watcher_bound_to_another_cut_does_not_count():
    """2026-08-29 的實際情況：跑著的 watcher 綁在別的 cut，這支永遠不會被撿走。"""
    from thousand_sunny.routers.packaging import _watcher_covering

    state = _heartbeat_state(cut_id="value-L01")
    assert _watcher_covering(state, "20260723-xieboran", "punch-L1", 1) is None


def test_a_watcher_that_stopped_reporting_does_not_count():
    from datetime import datetime, timedelta, timezone

    from thousand_sunny.routers.packaging import _watcher_covering

    stale = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()
    assert (
        _watcher_covering(_heartbeat_state(seen_at=stale), "20260723-xieboran", "punch-L1", 1)
        is None
    )


def test_an_unscoped_watcher_covers_everything():
    from thousand_sunny.routers.packaging import _watcher_covering

    state = _heartbeat_state(episode_slug=None, cut_id=None)
    assert _watcher_covering(state, "20260723-xieboran", "punch-L1", 1) is not None


# --- titles-only 草稿是合法狀態，湊滿由 gate 守 -------------------------------
# `CutV1` 原本要求長片「剛好 3 個 package」。封面是一個一個補上的，中間必然經過
# 0/1/2 個，而那段中間態會讓**整個 packaging 頁** 422——連同已經配好封面的別支。
# 規則從檔案 schema 移到 approve gate（2026-09-10）。


def _draft_vault(vault: Path, *, packages: list[dict]) -> None:
    data = _packages_data()
    data["cuts"][0]["packages"] = packages
    (vault / "Attachments" / "packaging" / "20260723-xieboran" / "packages.json").write_text(
        json.dumps(data, ensure_ascii=False), encoding="utf-8"
    )


def test_board_renders_a_titles_only_long_draft(client, vault):
    """封面還沒配的長片不該把看板打掛——標題本來就先出來。"""
    _draft_vault(vault, packages=[])
    r = client.get("/bridge/packaging/20260723-xieboran")
    assert r.status_code == 200
    assert "punch-L1" in r.text


def test_board_renders_a_partially_packaged_long_cut(client, vault):
    _draft_vault(vault, packages=[_package(1)])
    r = client.get("/bridge/packaging/20260723-xieboran")
    assert r.status_code == 200


def test_approve_still_refuses_a_long_cut_with_no_package(client, vault):
    """schema 放寬了，這一關就是唯一守門的地方——它必須真的擋得住。"""
    _draft_vault(vault, packages=[])
    r = client.post(
        "/bridge/packaging/20260723-xieboran/approve",
        data={"cut_id": "punch-L1", "decision": "approve", "primary_package": "1"},
        follow_redirects=False,
    )
    assert r.status_code == 409
    assert "thumbnail-brainstorm" in r.json()["detail"]


def test_approve_refuses_a_rank_that_has_no_package_yet(client, vault):
    _draft_vault(vault, packages=[_package(1)])
    r = client.post(
        "/bridge/packaging/20260723-xieboran/approve",
        data={"cut_id": "punch-L1", "decision": "approve", "primary_package": "2"},
        follow_redirects=False,
    )
    assert r.status_code == 409
    # 已經配好的那一個仍然核准得了。
    ok = client.post(
        "/bridge/packaging/20260723-xieboran/approve",
        data={"cut_id": "punch-L1", "decision": "approve", "primary_package": "1"},
        follow_redirects=False,
    )
    assert ok.status_code == 303


def test_render_recipe_carries_text_block_position():
    """字塊位置要能被記住，而且手動旗標跟人物幾何分開。

    2026-09-14 修修：「我希望也能調整這一整個中間的文字區塊的位置以及大小」。
    大小早就有 title_max_width；位置在此之前水平由 render 端自動收斂、垂直在
    composition 裡寫死成 top: 44%，gate 上完全碰不到。
    """
    req = RenderRequestV1(
        title_rank=1,
        host_cutout="Attachments/cutouts/podcast/ep/host_1_serious.png",
        guest_cutout="Attachments/cutouts/podcast/ep/guest_1_serious.png",
        big_text=["13 歲前", "先別給 AI"],
        highlight_text="13 歲前",
        text_center_pct=41.5,
        text_top_pct=52.0,
        text_position_manual=True,
        requested_at=datetime.now(timezone.utc),
    )

    assert req.text_center_pct == 41.5
    assert req.text_top_pct == 52.0
    assert req.text_position_manual is True
    # 只挪字不該連帶鎖住人物的自動解算，反之亦然。
    assert req.geometry_manual is False

    assert RenderRequestV1.model_validate(req.model_dump(mode="json")) == req


def test_text_block_defaults_match_the_composition():
    """預設值必須跟 composition 的 CSS 對齊，否則預覽與成品從第一秒就不同位置。"""
    req = RenderRequestV1(
        title_rank=1,
        host_cutout="Attachments/cutouts/podcast/ep/host_1_serious.png",
        guest_cutout="Attachments/cutouts/podcast/ep/guest_1_serious.png",
        big_text=["一行"],
        requested_at=datetime.now(timezone.utc),
    )
    assert (req.text_center_pct, req.text_top_pct) == (50.0, 44.0)
    assert req.text_position_manual is False

    root = Path(__file__).resolve().parents[1]
    composition = (root / "video/compositions/thumbnail_full/index.html").read_text(
        encoding="utf-8"
    )
    assert "var(--text-y, 44%)" in composition
    assert "var(--text-x, 50%)" in composition
    assert '"text_top_pct":          { "type": "number", "default": 44 }' in composition

    board = (root / "thousand_sunny/templates/bridge/packaging_board.html").read_text(
        encoding="utf-8"
    )
    # 字塊要跟臉、中央圖一樣是可選取可拖曳的圖層——修修點不到它正是這次的起因。
    assert 'data-layer-select="text"' in board
    assert 'class="st-text st-adjustable" data-role="text"' in board
    assert "var(--text-y, 44%)" in board


def test_compose_saves_manual_text_block_position(client, vault_with_cutouts):
    """拖過的字塊位置要原封不動進 render_request（修修 2026-09-14）。

    在此之前字塊是舞台上唯一不能選、不能拖的元件：臉可以、中央圖可以，只有大字
    不行。水平位置由 render 端的遮蔽平衡自動收斂，垂直位置在 composition 裡寫死
    成 top: 44%，gate 完全碰不到。
    """
    assert (
        _compose(
            client,
            text_position_mode="manual",
            text_center_pct="45.21",
            text_top_pct="52.52",
        ).status_code
        == 303
    )
    req = _saved_req(vault_with_cutouts)
    assert req["text_position_manual"] is True
    assert req["text_center_pct"] == 45.21
    assert req["text_top_pct"] == 52.52


def test_text_position_manual_is_independent_of_geometry_manual(client, vault_with_cutouts):
    """只挪字不該連帶鎖住人物的自動解算，反之亦然。

    兩者共用一個旗標的話，修修挪一下大字就等於把臉的位置也鎖死，之後換一張臉
    也不會重新解算——那正是 geometry_manual 當初要避免的坑，不該在字塊上重演。
    """
    _compose(client, text_position_mode="manual", text_center_pct="45.21", text_top_pct="52.52")
    req = _saved_req(vault_with_cutouts)
    assert req["text_position_manual"] is True
    assert req["geometry_manual"] is False

    _compose(client, geometry_mode="manual", **_GEO)
    req = _saved_req(vault_with_cutouts)
    assert req["geometry_manual"] is True
    assert req["text_position_manual"] is False


def test_compose_defaults_leave_text_position_automatic(client, vault_with_cutouts):
    """沒碰過字塊 → 維持自動：render 端照樣跑遮蔽平衡收斂水平位置。"""
    assert _compose(client).status_code == 303
    req = _saved_req(vault_with_cutouts)
    assert req["text_position_manual"] is False
    assert req["text_center_pct"] == 50.0
    assert req["text_top_pct"] == 44.0


def test_tabs_appear_without_a_resume_ledger(router_client, vault):
    """沒有 manifest.json 也要有 tab——那是 2026-09-14 兩種版面的唯一成因。

    帳本寫在工作目錄，沒有任何程式碼把它鏡射到 vault，而這一頁是去 vault 讀它。
    七集裡只有一集湊巧有，於是同一個 packaging 頁長出兩種版面。修修看到後問
    「為什麼會有差別」，並指定要 tab 那一版。

    tab 需要的東西 packages.json 全都有，而它每一集都在——所以退回它，而不是去
    補那六個帳本檔（補了下一集還是會缺）。
    """
    ep = vault / "Attachments" / "packaging" / "20260723-xieboran"
    assert not (ep / "manifest.json").is_file()

    board = router_client.get("/bridge/packaging/20260723-xieboran")

    assert board.status_code == 200
    assert '<nav class="pkg-tabs" aria-label="這一集的影片">' in board.text
    assert ">長精華 1<" in board.text
    assert ">短片 1<" in board.text


def test_ledger_free_tabs_are_ready_not_guessed(router_client, vault):
    """退回 packages.json 時每個 tab 都是 ready——那是既成事實，不是猜的。

    原本的 docstring 寫 "without inventing ready assets"；這條守住那句話在
    fallback 之後仍然成立：只有真的在 packages.json 裡的 cut 才會長出 tab，
    而且每一個點進去都是能挑的面板，沒有「還在做」。2026-12-21 起分頁上不再印
    READY 這類狀態字，所以「是 ready」直接看資料、看點進去的面板。
    """
    from shared.schemas.packaging import parse_packages
    from thousand_sunny.routers.packaging import _load_cut_tabs

    ep = vault / "Attachments" / "packaging" / "20260723-xieboran"
    assert not (ep / "manifest.json").is_file()

    tabs = _load_cut_tabs(ep, parse_packages(ep / "packages.json"))
    assert [(tab["cut_id"], tab["status"]) for tab in tabs] == [
        ("punch-L1", "ready"),
        ("punch-S1", "ready"),
    ]

    board = router_client.get("/bridge/packaging/20260723-xieboran")
    assert board.status_code == 200
    assert board.text.count('<a class="pkg-tab" ') == 2
    for word in ("QUEUED", "RUNNING", "READY"):
        assert word not in board.text
    for cut_id in ("punch-L1", "punch-S1"):
        panel = router_client.get(f"/bridge/packaging/20260723-xieboran?cut={cut_id}")
        assert '<p class="pkg-wait"' not in panel.text, cut_id
        assert f'<article class="pkg-cut" id="packaging-panel" aria-label="{cut_id}">' in panel.text


def test_render_timeout_is_explained_not_dumped(client, vault, monkeypatch):
    """冷啟動逾時要講人話，並告訴他怎麼做——不要把 traceback 丟到他臉上。

    2026-09-14 修修按下「存配方」後看到的是：

        封面 render 失敗：^^^^^ File "C:\\Python314\\Lib\\subprocess.py", line 1664,
        in _communicate raise TimeoutExpired(self.args, orig_timeout)
        subprocess.TimeoutExpired: Command '[...]' timed out after 600 seconds

    他的結論是「系統壞了」。實際上那次只是第一次跑 N2 版式、算圖環境冷啟動超過
    600 秒；同一張暖機後 10–14 秒就出來，重按一次就過。
    """
    from thousand_sunny.routers.packaging import _render_failure_sentence

    raw = (
        "Traceback (most recent call last):\n"
        '  File "C:\\Python314\\Lib\\subprocess.py", line 1664, in _communicate\n'
        "    raise TimeoutExpired(self.args, orig_timeout)\n"
        "subprocess.TimeoutExpired: Command '[...]' timed out after 600 seconds"
    )
    sentence = _render_failure_sentence(raw)

    assert "逾時" in sentence
    assert "再按一次" in sentence
    # 人話裡不能挾帶任何機器碎片。
    for machine in ("Traceback", "subprocess", "TimeoutExpired", "C:\\", ".py"):
        assert machine not in sentence


def test_unknown_render_errors_are_not_given_invented_explanations():
    """認不出來的錯誤就老實說「失敗」。

    硬替不認得的 stderr 編一個人話說明，會比原始 traceback 更誤導——前者看起來
    像診斷，後者至少誠實地說「我也不知道」。
    """
    from thousand_sunny.routers.packaging import _render_failure_sentence

    assert _render_failure_sentence("something nobody has seen before") == "封面 render 失敗"
    assert _render_failure_sentence(None) == "封面 render 失敗"
    assert "素材" in _render_failure_sentence("FileNotFoundError: ...")


def test_board_does_not_show_machine_identifiers(client):
    """盤點過的機器訊息不該回到畫面上（修修 2026-09-14 逐條列的那 13 條）。

    這些東西不是沒有價值——追查時有用——所以它們搬進 title 或 <details>，
    不是被刪掉。這條守的是「不要再印在他眼前」。
    """
    body = client.get("/bridge/packaging/20260723-xieboran").text

    # 內部代號與 CLI 名稱
    assert "gate 零 LLM" not in body
    assert "title-brainstorm --batch" not in body
    assert "scripts/packaging_brief.py" not in body
    assert "N2 橘框與中央圖" not in body
    assert "render recipe；目前只帶入" not in body
    # 機器狀態語
    assert "COMPOSITION VERIFIED" not in body
    assert "等待查詢" not in body
    # 把網址當標題印
    assert "/bridge/packaging/20260723-xieboran · package 裁決" not in body
    # 也沒有麵包屑把路徑再念一次（回這一集在左上角的集數列）
    assert 'class="nk-breadcrumb"' not in body
    assert "PACKAGING · GATE" not in body
    # archetype／pairing 只收在封面的 title 屬性裡（追查時滑過去看得到），不在畫面上
    visible = re.sub(r'\stitle="[^"]*"', "", body.split("<style>", 1)[0])
    assert "T-V8" not in visible
    assert "JP-1" not in visible
    assert 'title="Package #1 · archetype T-V8 · pairing JP-1"' in body

    # 反過來：人話要在
    assert '<h1 class="pkg-h1">標題與封面</h1>' in body
    # 版面驗過就不說話（只在有疑慮時才講），驗證結果留在屬性上
    assert "版面已驗證" not in body
    assert all(
        'data-composition-verified="true"' in label for label in _cover_labels(body).values()
    )


# ---------------------------------------------------------------------------
# 存配方之後畫面要說話（2026-09-14 修修：「按下『存配方』，但是什麼事情都沒有發生」）
# ---------------------------------------------------------------------------


def _set_saved_recipe(vault: Path, *, rank: int = 1, **fields) -> None:
    """直接改 packages.json 裡那份**已存**配方的欄位（模擬桌機端回填）。"""
    path = vault / "Attachments" / "packaging" / "20260723-xieboran" / "packages.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    recipe = data["cuts"][0]["packages"][rank - 1]["render_recipe"]
    assert recipe is not None, "先 compose 才有配方可以改"
    recipe.update(fields)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def test_saved_recipe_says_the_cover_is_now_out_of_date(client, vault_with_cutouts):
    """修修的處境：配方存進去了，但下面那張封面是上一版配方出的。

    gate 只寫配方、不出圖（ADR-054 D11），所以存完就是原地刷新、預覽幾乎沒差。
    沒有這行字，「存好了但還沒出圖」跟「按了沒反應」在畫面上一模一樣。
    """
    assert _compose(client, package_rank="1").status_code == 303

    board = client.get("/bridge/packaging/20260723-xieboran")

    assert board.status_code == 200
    assert 'data-recipe-state="stale"' in board.text
    assert "配方比封面新，需重出圖" in board.text


def test_saved_recipe_without_any_cover_says_it_has_not_been_rendered(client, vault_with_cutouts):
    """還沒出過圖的 package：講「尚未出圖」，不是「封面過期」——沒有封面可以過期。"""
    ep = vault_with_cutouts / "Attachments" / "packaging" / "20260723-xieboran"
    (ep / "pkg-punch-L1-1.png").unlink()
    assert _compose(client, package_rank="1").status_code == 303

    board = client.get("/bridge/packaging/20260723-xieboran")

    assert 'data-recipe-state="unrendered"' in board.text
    assert "配方已存 · 尚未出圖" in board.text


def test_recipe_marked_rendered_once_the_desktop_writes_the_png_back(client, vault_with_cutouts):
    """桌機端回填 rendered_png＝這份配方自己出的圖，第三態要消失。"""
    assert _compose(client, package_rank="1").status_code == 303
    _set_saved_recipe(
        vault_with_cutouts,
        rendered_png="Attachments/packaging/20260723-xieboran/pkg-punch-L1-1.png",
    )

    board = client.get("/bridge/packaging/20260723-xieboran")

    assert 'data-recipe-state="rendered"' in board.text
    assert "已出圖 · 與配方相符" in board.text
    assert "配方比封面新，需重出圖" not in board.text


def test_package_without_a_saved_recipe_claims_no_state_at_all(client, vault_with_cutouts):
    """沒人按過「存配方」就沒有三態可言。

    board 會為舊 N2 package 從 receipt 水合出一份唯讀 recipe 餵編輯器；那份不是
    存下來的配方，把它標成「配方比封面新」等於憑空生出一條待辦。
    """
    board = client.get("/bridge/packaging/20260723-xieboran")

    assert board.status_code == 200
    assert "data-recipe-state" in board.text  # 元素在（hidden），只是沒有值
    assert 'data-recipe-state=""' in board.text
    assert "配方比封面新，需重出圖" not in board.text
    assert "配方已存 · 尚未出圖" not in board.text


def test_render_status_carries_the_same_three_state_as_the_board(
    client, vault_with_cutouts, monkeypatch, tmp_path
):
    """輪詢與整頁重載必須由同一次判定產生，否則兩句話會互相打臉。

    進度條寫「新封面已完成」、旁邊的狀態卻停在「尚未出圖」，人不知道要信哪個。
    """
    import thousand_sunny.routers.packaging as pkg_module

    monkeypatch.setattr(
        pkg_module, "_render_watcher_state_path", lambda: tmp_path / "missing-state.json"
    )
    assert _compose(client, package_rank="1").status_code == 303
    requested_at = _saved_req(vault_with_cutouts)["requested_at"]
    endpoint = "/bridge/packaging/20260723-xieboran/render-status/punch-L1/1"

    stale = client.get(endpoint, params={"requested_at": requested_at})
    assert stale.status_code == 200
    assert stale.json()["recipe_state"]["state"] == "stale"

    _set_saved_recipe(
        vault_with_cutouts,
        rendered_png="Attachments/packaging/20260723-xieboran/pkg-punch-L1-1.png",
    )
    rendered = client.get(endpoint, params={"requested_at": requested_at})
    assert rendered.json()["recipe_state"]["state"] == "rendered"
    assert rendered.json()["recipe_state"]["label"] == "已出圖 · 與配方相符"
    # attach 交付的配方 watcher 永遠不會寫 state 列——進度條不能卡在「排隊中」
    assert stale.json()["status"] == "queued"
    assert rendered.json()["status"] == "done"
    assert rendered.json()["thumbnail_url"]


def test_cover_url_version_follows_the_png_file_not_the_recipe(
    client, vault_with_cutouts, monkeypatch, tmp_path
):
    """封面網址的 ?v= 跟著圖檔本身變，不跟著配方的時間戳。

    修修 2026-12-11（20261208 張旭嵐）：存完配方，桌機 55 秒出好圖，gate 上的縮圖卻一直
    是舊的。gate 與出圖不在同一台時，packages.json 比 PNG 先同步到——頁面一看到配方檔
    就宣布完成、抓圖一次，抓到舊圖；版本號取自 requested_at，之後不會再變，舊圖就卡住。
    """
    import thousand_sunny.routers.packaging as pkg_module

    monkeypatch.setattr(
        pkg_module, "_render_watcher_state_path", lambda: tmp_path / "missing-state.json"
    )
    assert _compose(client, package_rank="1").status_code == 303
    requested_at = _saved_req(vault_with_cutouts)["requested_at"]
    endpoint = "/bridge/packaging/20260723-xieboran/render-status/punch-L1/1"
    png = vault_with_cutouts / "Attachments/packaging/20260723-xieboran/pkg-punch-L1-1.png"

    # 配方檔先到：配方說出完了，這台的圖檔還是舊的那張
    _set_saved_recipe(
        vault_with_cutouts,
        rendered_png="Attachments/packaging/20260723-xieboran/pkg-punch-L1-1.png",
    )
    board = client.get("/bridge/packaging/20260723-xieboran")
    before = client.get(endpoint, params={"requested_at": requested_at}).json()
    assert before["status"] == "done"
    assert "/thumbnail/pkg-punch-L1-1.png?v=" in before["thumbnail_url"]
    # 輪詢回的網址跟頁面上那張一模一樣 → 前端據此知道「還沒換」，不會宣稱已更新
    assert f'src="{before["thumbnail_url"]}"' in board.text

    # 圖檔晚一點才到：同一份配方，網址要變
    png.write_bytes(png.read_bytes() + b"-rendered-again")
    after = client.get(endpoint, params={"requested_at": requested_at}).json()
    assert after["thumbnail_url"] != before["thumbnail_url"]
    assert (
        f'src="{after["thumbnail_url"]}"' in client.get("/bridge/packaging/20260723-xieboran").text
    )


def test_gate_only_host_admits_it_cannot_see_progress(
    client, vault_with_cutouts, monkeypatch, tmp_path
):
    """這台從來沒有 watcher 回報過＝只是 gate，出圖在桌機——不准講「沒有人在出圖」。

    修修 2026-12-11 存完配方對著那句話等；桌機其實 13 秒後就接手、55 秒出完。
    """
    import thousand_sunny.routers.packaging as pkg_module

    monkeypatch.setattr(
        pkg_module, "_render_watcher_state_path", lambda: tmp_path / "missing-state.json"
    )
    assert _compose(client, package_rank="1").status_code == 303
    requested_at = _saved_req(vault_with_cutouts)["requested_at"]
    endpoint = "/bridge/packaging/20260723-xieboran/render-status/punch-L1/1"

    body = client.get(endpoint, params={"requested_at": requested_at}).json()

    assert body["status"] == "queued"
    assert body["attended"] is None
    assert "桌機" in body["message"]
    assert "沒有人在出圖" not in body["message"]


def test_render_host_with_a_dead_watcher_still_warns(
    client, vault_with_cutouts, monkeypatch, tmp_path
):
    """這台跑過 watcher 但它不回報了＝真的沒人在出圖，警告要留。"""
    import thousand_sunny.routers.packaging as pkg_module

    state_path = tmp_path / "render-watcher-state.json"
    state_path.write_text(
        json.dumps(
            {
                "_watchers": {
                    "*/*/r*": {
                        "episode_slug": None,
                        "cut_id": None,
                        "package_rank": None,
                        "seen_at": "2026-01-01T00:00:00+00:00",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(pkg_module, "_render_watcher_state_path", lambda: state_path)
    assert _compose(client, package_rank="1").status_code == 303
    requested_at = _saved_req(vault_with_cutouts)["requested_at"]
    endpoint = "/bridge/packaging/20260723-xieboran/render-status/punch-L1/1"

    body = client.get(endpoint, params={"requested_at": requested_at}).json()

    assert body["status"] == "queued"
    assert body["attended"] is False
    assert "沒有人在出圖" in body["message"]


# ---------------------------------------------------------------------------
# 橘框詞打錯不能默默消失（2026-09-14 修修：「我無法點選『橘框』這個圖層」）
# ---------------------------------------------------------------------------


def test_highlight_word_gets_a_live_verdict_next_to_its_input(client):
    """打錯一個字，橘框就從預覽消失且不報錯——判定結果要寫在格子底下。"""
    board = client.get("/bridge/packaging/20260723-xieboran")

    assert board.status_code == 200
    assert 'id="hl-verdict-punch-L1"' in board.text
    assert 'aria-describedby="hl-verdict-punch-L1"' in board.text
    assert "data-hl-verdict" in board.text
    assert "這個詞不在大字裡，不會有橘框" in board.text
    assert "會框在${where}" in board.text


def test_highlight_verdict_reuses_the_preview_match_instead_of_redoing_it():
    """判定與預覽必須共用同一次 `line.indexOf(hl)`。

    寫成兩份的話，預覽的橘框與底下那行提示遲早會各說各話——而修修看到的正是
    橘框消失、沒有任何解釋。這條守住「規則只有一份」。
    """
    board = Path("thousand_sunny/templates/bridge/packaging_board.html").read_text(encoding="utf-8")

    assert board.count("line.indexOf(hl)") == 1
    # 判定值由 syncStageText 算完後交出去，setHighlightVerdict 自己不做比對
    syncer = board.split("function syncStageText(stage)")[1].split("function fitStageTitle")[0]
    assert "setHighlightVerdict(form, hl, framedLine, occurrences)" in syncer
    verdict = board.split("function setHighlightVerdict(")[1].split("function syncStageText")[0]
    assert "indexOf" not in verdict


# ---------------------------------------------------------------------------
# Reject 退場（修修 2026-09-15：「reject note 這個框框以及 reject 按鈕完全都不用了，
# 我不知道這裡的 reject 按下去會有什麼行為」）
# ---------------------------------------------------------------------------


def test_gate_offers_no_way_to_reject(client):
    """畫面上不再有 Reject：沒有按鈕、沒有理由欄、沒有 revision 狀態。"""
    body = client.get("/bridge/packaging/20260723-xieboran").text

    assert _APPROVE_BUTTON in body
    assert "Reject" not in body
    assert "REJECT NOTE" not in body
    assert 'name="reject_note"' not in body
    assert "REVISION" not in body
    assert "revision/retry" not in body


def test_approve_endpoint_no_longer_accepts_a_rejection(client, vault, monkeypatch):
    """就算有人手工 POST decision=reject，也不會寫出否決或 revision job。

    Reject 的整條後端（watcher 的 run_revision_job）一起拿掉了；如果這裡還認得
    decision=reject，就會排出一筆永遠不會有人處理的 job，把那支 cut 卡死。
    """
    _write_composition_receipt(vault, rank=1)
    _stub_publish_prep(monkeypatch)
    response = client.post(
        "/bridge/packaging/20260723-xieboran/approve",
        data={
            "cut_id": "punch-L1",
            "decision": "reject",
            "reject_note": "三張表情太像，重抽",
            "primary_package": "1",
        },
        follow_redirects=False,
    )

    assert response.status_code == 303
    entry = json.loads(
        (vault / "Attachments" / "packaging" / "20260723-xieboran" / "approval.json").read_text(
            encoding="utf-8"
        )
    )["approvals"][0]
    assert entry["approved"] is True
    assert entry["decision"] == "approve"
    assert entry["revision_job"] is None
    assert entry["reject_note"] is None


def test_old_episodes_carrying_a_revision_job_still_open(client, vault):
    """舊檔的 reject_note／revision_job 必須還讀得動，而且不再被當成一種狀態。

    schema 是 extra="forbid"：把欄位拔掉會讓帶著它們的既有 approval.json 直接驗證
    失敗、整個 board 422。真實 vault 裡就有一筆（20260805 林之晨 full）。
    """
    ep = vault / "Attachments" / "packaging" / "20260723-xieboran"
    (ep / "approval.json").write_text(
        json.dumps(
            {
                "episode": "20260723 謝伯讓",
                "approvals": [
                    {
                        "cut_id": "punch-L1",
                        "approved": False,
                        "primary_package": 1,
                        "reject_note": "封面套錯版面了",
                        "decided_at": "2026-08-21T00:00:00+00:00",
                        "decision": "reject",
                        "revision_job": {
                            "contract": "packaging-revision-job-v1",
                            "request_id": "revision-" + "a" * 16,
                            "feedback": "封面套錯版面了",
                            "requested_at": "2026-08-21T00:00:00+00:00",
                            "source_packages_sha256": "b" * 64,
                            "source_assets": {},
                            "status": "ready_for_review",
                        },
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    board = client.get("/bridge/packaging/20260723-xieboran")

    assert board.status_code == 200
    # 舊的退件只剩「還沒選」：狀態格空白、分頁不標「已選」、按鈕照常可以按
    assert _decided_status(board.text) == ""
    assert '<i class="pkg-tab-chosen">' not in board.text
    assert _APPROVE_BUTTON in board.text
    assert "REJECTED" not in board.text
    assert "封面套錯版面了" not in board.text


def test_a_queued_legacy_revision_no_longer_blocks_saving_a_recipe(client, vault_with_cutouts):
    """殘留的 queued 舊 job 不可以把 cut 鎖死。

    原本 compose 遇到 queued/running 會回 409「revision 正在處理，完成後再存配方」。
    處理它的 worker 已經不存在了，那道閘留著就是永久封鎖。
    """
    ep = vault_with_cutouts / "Attachments" / "packaging" / "20260723-xieboran"
    (ep / "approval.json").write_text(
        json.dumps(
            {
                "episode": "20260723 謝伯讓",
                "approvals": [
                    {
                        "cut_id": "punch-L1",
                        "approved": False,
                        "primary_package": 1,
                        "decided_at": "2026-08-21T00:00:00+00:00",
                        "revision_job": {
                            "contract": "packaging-revision-job-v1",
                            "request_id": "revision-" + "c" * 16,
                            "feedback": "重做",
                            "requested_at": "2026-08-21T00:00:00+00:00",
                            "source_packages_sha256": "d" * 64,
                            "source_assets": {},
                            "status": "queued",
                        },
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    assert _compose(client, package_rank="1").status_code == 303


# ---------------------------------------------------------------------------
# 沒進前 5 名的候選標題（修修 2026-09-15：「我要的是 5 名以外的，或許有漏網之魚」）
# ---------------------------------------------------------------------------


def _write_title_trace(vault: Path, name: str, payload: dict) -> Path:
    path = vault / "Attachments" / "packaging" / "20260723-xieboran" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def _trace_payload(cut_id: str = "punch-L1") -> dict:
    return {
        "episode": "20260723 謝伯讓",
        "cut_id": cut_id,
        "title_trace": {
            "panel_rounds": [
                {
                    "round": 1,
                    "candidates": [
                        # 兩種 trace 寫法都要吃：scores dict（最後一項是總分）
                        {
                            "title": "沒選上但分數很高的那一條",
                            "gate": ["pass", "pass", "pass"],
                            "scores": {"A": [4, 5, 5, 5, 19], "B": [4, 4, 5, 5, 18]},
                            "feedback": "畫面與反轉最強",
                        },
                        # 以及 persona dict（各自帶 total 與 flags）
                        {
                            "id": "R1-02",
                            "title": "被評審標成標題黨的那一條",
                            "A": {
                                "gate": "pass",
                                "score": [2, 2, 2, 2],
                                "total": 8,
                                "flags": ["標題黨"],
                            },
                            "B": {"gate": "pass", "score": [3, 2, 2, 2], "total": 9, "flags": []},
                        },
                        # 進了前 5 名的不該再出現在這一區
                        {"title": "標題 rank 1", "scores": {"A": [5, 5, 5, 5, 20]}},
                    ],
                }
            ],
            "tier2": [
                {
                    "text": "根本沒被評到的漏網之魚",
                    "angles": ["反直覺", "生存風險"],
                    "payoff": "看懂安逸背後的代價",
                }
            ],
        },
    }


def test_title_pool_lists_candidates_that_never_made_the_top_five(client, vault):
    """前 5 名以外的候選要列出來，含各 persona 的試讀分數。"""
    _write_title_trace(vault, "title_trace-punch-L1.json", _trace_payload())

    body = client.get("/bridge/packaging/20260723-xieboran").text

    assert "沒進前 5 名的候選" in body
    assert "沒選上但分數很高的那一條" in body
    assert "根本沒被評到的漏網之魚" in body  # tier2 也算候選
    assert "19 ／ 18" in body and "合計 37" in body
    assert "畫面與反轉最強" in body
    assert "評審標記：標題黨" in body  # 沒有 feedback 就用硬旗標
    assert "看懂安逸背後的代價" in body
    # 已經進前 5 名的不會在這一區重複出現
    pool = body.split('<details class="pkg-runners">')[1].split("</details>")[0]
    assert "標題 rank 1" not in pool


def test_title_pool_never_shows_another_cuts_candidates(client, vault):
    """episode 根目錄那顆 title_trace.json 裝的是哪一支是隨機的——cut_id 對不上就不顯示。

    真實 vault 裡 20260805 林之晨的 `title_trace.json` 裝的是 value-L02，而板上看的是
    full。不核對就會把別支影片的候選與分數端到他面前。
    """
    _write_title_trace(vault, "title_trace.json", _trace_payload(cut_id="another-cut"))

    body = client.get("/bridge/packaging/20260723-xieboran").text

    assert "沒進前 5 名的候選" not in body
    assert "沒選上但分數很高的那一條" not in body


def test_title_pool_is_absent_when_the_desktop_never_wrote_a_trace(client):
    """沒有 trace 就整區不顯示，不留一個空殼在那裡。"""
    body = client.get("/bridge/packaging/20260723-xieboran").text

    assert "沒進前 5 名的候選" not in body


# ---------------------------------------------------------------------------
# 一筆壞資料不該炸掉整頁（桌機端落檔的 title_trace / cutouts_manifest / brief）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("broken", [16, "16", {"R1-01": "沒選上但分數很高的那一條"}])
def test_title_pool_survives_candidates_that_are_not_a_list(client, vault, broken):
    """`panel_rounds[].candidates` 被寫成別的型別時，整頁不能跟著消失。

    2026-09-18 20260723-xieboran：兩輪的 candidates 都被寫成「這輪評了 16 條」的數字，
    `for` 丟 TypeError，而 `_title_pool` 在 `_board_context` 裡——那一集所有 cut 的標題、
    封面、核准整頁 500，全部打不開。壞掉的是 panel 那一段，不是這一頁。
    """
    payload = _trace_payload()
    for round_row in payload["title_trace"]["panel_rounds"]:
        round_row["candidates"] = broken
    _write_title_trace(vault, "title_trace-punch-L1.json", payload)

    r = client.get("/bridge/packaging/20260723-xieboran")

    assert r.status_code == 200
    assert _APPROVE_BUTTON in r.text  # 裁決動線還在
    assert "沒選上但分數很高的那一條" not in r.text  # panel 那一段整段跳過
    assert "根本沒被評到的漏網之魚" in r.text  # tier2 照常


def test_title_pool_survives_mistyped_fields_in_every_other_layer(client, vault):
    """同一種誤填會落在 trace 的任何一層——panel_rounds / flags / angles 壞了也只是少列。"""
    payload = _trace_payload()
    payload["title_trace"]["panel_rounds"] = 2  # 「評了兩輪」
    payload["title_trace"]["tier2"] = 5  # 「疊了五條」
    payload["title_trace"]["tier3"] = [
        {"text": "第三層的候選", "angles": "反直覺", "payoff": "看懂代價"}
    ]
    _write_title_trace(vault, "title_trace-punch-L1.json", payload)

    r = client.get("/bridge/packaging/20260723-xieboran")

    assert r.status_code == 200
    assert "第三層的候選" in r.text  # 好的那幾條照列
    assert "看懂代價" in r.text
    # 形狀不對的角度當成沒有——不是把字串拆成一個字一個 tag
    assert '<span class="pkg-runner-angle">反</span>' not in r.text


def test_title_pool_survives_panel_flags_that_are_not_a_list(client, vault):
    """評審旗標被寫成數量時，那條候選仍要列出來（只是沒有註記）。"""
    payload = _trace_payload()
    payload["title_trace"]["panel_rounds"][0]["candidates"][1]["A"]["flags"] = 1
    payload["title_trace"]["panel_rounds"][0]["candidates"][1]["B"]["flags"] = 0
    _write_title_trace(vault, "title_trace-punch-L1.json", payload)

    r = client.get("/bridge/packaging/20260723-xieboran")

    assert r.status_code == 200
    assert "被評審標成標題黨的那一條" in r.text
    assert "評審標記：" not in r.text


def test_board_survives_a_cutouts_manifest_with_mistyped_fields(client, vault):
    """cutout picker 也是 `_board_context` 的一部分——它讀壞一個檔不該讓整頁 500。"""
    d = vault / "Attachments" / "cutouts" / "podcast" / "20260723-xieboran"
    d.mkdir(parents=True)
    (d / "host_v1_serious.png").write_bytes(bytes.fromhex("89504e470d0a1a0a"))
    (d / "cutouts_manifest.json").write_text(
        json.dumps({"records": 3, "validated": ["host_v1_serious.png"]}),
        encoding="utf-8",
    )

    r = client.get("/bridge/packaging/20260723-xieboran")

    assert r.status_code == 200
    # records/validated 都讀不了 → 退到「列頂層 PNG」那條 fallback
    assert "host_v1_serious.png" in r.text


def test_board_survives_a_brief_whose_beats_are_not_a_list(client, vault):
    """速覽的一角壞掉只該少那一段，一句話摘要與裁決動線都要還在。"""
    _write_brief(
        vault,
        "punch-L1",
        {"one_liner": "談該不該把大腦外包給 AI", "beats": 7, "quotes": "三則"},
    )

    r = client.get("/bridge/packaging/20260723-xieboran")

    assert r.status_code == 200
    assert "談該不該把大腦外包給 AI" in r.text
    assert '<ol class="pkg-brief-beats">' not in r.text
    assert _APPROVE_BUTTON in r.text


def test_a_repeated_timeout_stops_telling_him_to_press_again():
    """一次逾時是冷啟動，連續逾時不是。

    2026-09-17 蘇予昕 punch-L02：連續五次撐到 600 秒逾時，而同一條命令在前景跑 11 秒
    就出圖——卡住的是那支活了十四小時的 watcher 行程，重啟之後 13 秒就過。當時 gate 上
    寫的是「再按一次「存配方」就會過」，修修按了五次都沒過。那句話在連續逾時的情況下
    是錯的建議，不只是沒幫上忙。
    """
    from thousand_sunny.routers.packaging import _render_failure_sentence

    raw = "subprocess.TimeoutExpired: Command '[...]' timed out after 600 seconds"

    first = _render_failure_sentence(raw, timeout_streak=1)
    assert "再按一次" in first, "第一次逾時仍然可能只是冷啟動"

    repeated = _render_failure_sentence(raw, timeout_streak=4)
    assert "再按一次不會過" in repeated
    assert "watcher" in repeated
    assert "重啟" in repeated
    for machine in ("Traceback", "subprocess", "TimeoutExpired", ".py"):
        assert machine not in repeated


def _hb(seen_at, **extra):
    row = {"episode_slug": None, "cut_id": None, "package_rank": None, "seen_at": seen_at}
    row.update(extra)
    return {"_watchers": {"*/*/r*": row}}


def test_timeout_streak_is_read_from_the_watcher_heartbeat():
    from datetime import datetime, timezone

    from thousand_sunny.routers.packaging import _timeout_streak

    now = datetime.now(timezone.utc).isoformat()
    assert _timeout_streak({}) == 0
    assert _timeout_streak({"_watchers": "not a dict"}) == 0
    assert _timeout_streak(_hb(now)) == 0
    assert _timeout_streak(_hb(now, consecutive_timeouts=5)) == 5


def test_a_dead_watcher_cannot_poison_the_streak_forever():
    """死掉的 watcher 的 row 沒人刪，重啟換 scope 還會換 key、舊 row 原地不動。

    不濾新鮮度的話，一支卡死的 watcher 留下的連號會永遠掛在畫面上——照著畫面上那句
    「重啟它」做一百次也清不掉。判準與 `_watcher_covering` 對齊。
    """
    from datetime import datetime, timedelta, timezone

    from thousand_sunny.routers.packaging import _WATCHER_STALE_SEC, _timeout_streak

    stale = (datetime.now(timezone.utc) - timedelta(seconds=_WATCHER_STALE_SEC + 60)).isoformat()

    assert _timeout_streak(_hb(stale, consecutive_timeouts=5)) == 0


def test_a_broken_state_file_does_not_500_the_status_endpoint():
    from datetime import datetime, timezone

    from thousand_sunny.routers.packaging import _timeout_streak

    now = datetime.now(timezone.utc).isoformat()
    assert _timeout_streak(_hb(now, consecutive_timeouts="五次")) == 0
    assert _timeout_streak(_hb("not a timestamp", consecutive_timeouts=5)) == 0


def test_a_non_timeout_failure_never_gets_the_restart_advice(
    client, vault_with_cutouts, monkeypatch, tmp_path
):
    """素材找不到的時候不該叫人去重啟 watcher。

    連號是 watcher 的健康指標，跟「這一次為什麼失敗」是兩件事。只用 streak 當條件的話，
    watcher 曾經卡過、而這一次是 `FileNotFoundError`，畫面也會叫他去重啟——那正是這支
    檔案自己寫過的「硬替不認得的錯誤編一個人話說明，會比原始 traceback 更誤導」。
    """
    import json as _json
    from datetime import datetime, timezone

    import thousand_sunny.routers.packaging as pkg_module

    assert _compose(client, package_rank="1").status_code == 303
    req = _saved_req(vault_with_cutouts)
    requested_at = req["requested_at"]
    state_path = tmp_path / "render-watcher-state.json"
    monkeypatch.setattr(pkg_module, "_render_watcher_state_path", lambda: state_path)
    endpoint = "/bridge/packaging/20260723-xieboran/render-status/punch-L1/1"
    now = datetime.now(timezone.utc).isoformat()

    def _write(last_error: str) -> dict:
        state_path.write_text(
            _json.dumps(
                {
                    "20260723-xieboran/punch-L1/r1": {
                        "requested_at": requested_at,
                        "status": "failed",
                        "last_error": last_error,
                    },
                    "_watchers": {
                        "*/*/r*": {
                            "episode_slug": None,
                            "cut_id": None,
                            "package_rank": None,
                            "seen_at": now,
                            "consecutive_timeouts": 4,
                        }
                    },
                }
            ),
            encoding="utf-8",
        )
        return client.get(endpoint, params={"requested_at": requested_at}).json()

    material = _write("FileNotFoundError: cutout.png")
    assert "素材" in material["message"]
    assert "restart_thousand_sunny.ps1" not in (material["error_detail"] or ""), (
        "素材找不到卻叫人重啟 watcher——連號不該蓋過這一次失敗的真正原因"
    )

    timed_out = _write("subprocess.TimeoutExpired: Command '[...]' timed out after 600 seconds")
    assert "再按一次不會過" in timed_out["message"]
    # 2026-12-04：改指向重啟腳本——只停 watcher 再手動重起，容易多開一份搶同一份工作。
    assert r"scripts\restart_thousand_sunny.ps1" in timed_out["error_detail"]


def _recipe_picking_title(rank: int, package: dict) -> dict:
    return {
        "title_rank": rank,
        "host_cutout": package["host_cutout"],
        "guest_cutout": package["guest_cutout"],
        "big_text": ["對齊靈魂才能", "順流致富"],
        "highlight_text": "順流致富",
        "requested_at": "2026-12-04T10:37:32+00:00",
    }


def test_package_card_and_upload_title_follow_the_recipe_title(client, vault, monkeypatch):
    """封面 1 的配方選了標題 #3：預選的標題與上架標題都要是 #3，不是 package 編號同號的 #1。

    修修 2026-12-04（20261128 毛巾）：在封面 1 存配方選了第 4 條標題，卡片底下仍顯示第 1 條，
    Approve 也會把第 1 條寫進上架資料。2026-12-21 起封面卡只有圖、標題另成一列可挑，
    所以「跟著配方」落在標題列表預先勾的那一條；封面卡上不再印任何標題字。
    """
    import thousand_sunny.routers.packaging as pkg_module
    from shared.schemas.packaging import PackagesFileV1

    path = vault / "Attachments" / "packaging" / "20260723-xieboran" / "packages.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    cut = payload["cuts"][0]
    package = next(p for p in cut["packages"] if p["title_rank"] == 1)
    package["render_recipe"] = _recipe_picking_title(3, package)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    title_3 = next(t["text"] for t in cut["titles"] if t["rank"] == 3)
    title_1 = next(t["text"] for t in cut["titles"] if t["rank"] == 1)

    board = client.get(f"/bridge/packaging/20260723-xieboran?cut={cut['cut_id']}")
    assert board.status_code == 200
    assert _checked_radios(board.text, "title_rank") == ["3"]
    assert _checked_radios(board.text, "primary_package") == ["1"]
    card = _cover_labels(board.text)["1"]
    assert title_3 not in card and title_1 not in card

    written = {}
    monkeypatch.setattr(pkg_module, "update_target", lambda tid, **f: written.update(f))
    release = {"targets": [{"id": 7, "platform": "youtube", "status": "draft"}]}
    pkg_module._apply_packaging_to_release(
        PackagesFileV1.model_validate(payload), cut["cut_id"], 1, release
    )
    assert written["title"] == title_3
    assert written["thumbnail_path"] == package["thumbnail_png"]


def test_upload_title_falls_back_to_package_rank_without_recipe(monkeypatch, vault):
    import thousand_sunny.routers.packaging as pkg_module
    from shared.schemas.packaging import PackagesFileV1

    path = vault / "Attachments" / "packaging" / "20260723-xieboran" / "packages.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    cut = payload["cuts"][0]
    for p in cut["packages"]:
        p["render_recipe"] = None
    written = {}
    monkeypatch.setattr(pkg_module, "update_target", lambda tid, **f: written.update(f))
    release = {"targets": [{"id": 7, "platform": "youtube", "status": "draft"}]}
    pkg_module._apply_packaging_to_release(
        PackagesFileV1.model_validate(payload), cut["cut_id"], 2, release
    )
    assert written["title"] == next(t["text"] for t in cut["titles"] if t["rank"] == 2)


def test_upload_title_follows_an_explicit_title_rank(monkeypatch, vault):
    """2026-12-21 起標題與封面分開挑：明講用第幾條，就壓過封面配方裡選的那條。

    封面照舊是 primary_package 那一張。
    """
    import thousand_sunny.routers.packaging as pkg_module
    from shared.schemas.packaging import PackagesFileV1

    path = vault / "Attachments" / "packaging" / "20260723-xieboran" / "packages.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    cut = payload["cuts"][0]
    package = next(p for p in cut["packages"] if p["title_rank"] == 1)
    package["render_recipe"] = _recipe_picking_title(3, package)
    written = {}
    monkeypatch.setattr(pkg_module, "update_target", lambda tid, **f: written.update(f))
    release = {"targets": [{"id": 7, "platform": "youtube", "status": "draft"}]}

    pkg_module._apply_packaging_to_release(
        PackagesFileV1.model_validate(payload), cut["cut_id"], 1, release, title_rank=5
    )

    assert written == {"title": "標題 rank 5", "thumbnail_path": package["thumbnail_png"]}


def _approval_entry(vault: Path, cut_id: str = "punch-L1") -> dict:
    saved = json.loads(
        (vault / "Attachments" / "packaging" / "20260723-xieboran" / "approval.json").read_text(
            encoding="utf-8"
        )
    )
    return next(a for a in saved["approvals"] if a["cut_id"] == cut_id)


def _titles_form(**overrides: str) -> dict:
    """頁面上五格標題原封不動送出（每次按鈕都會帶著它們），再蓋上這次改的。"""
    data = {f"title_text_{rank}": f"標題 rank {rank}" for rank in range(1, 6)}
    data.update(overrides)
    return data


def test_approve_records_title_rank_and_saves_edited_titles(client, vault, monkeypatch):
    """一次按鈕：記下用第幾條標題、用哪張封面，並把列表上改過的字存回 packages.json。

    改字跟 `/title` 同一套規則：第一次改把原句留在 original_text、蓋 edited_at；
    沒改的那幾條不碰；前後空白去掉。
    """
    _stub_publish_prep(monkeypatch)
    r = client.post(
        "/bridge/packaging/20260723-xieboran/approve",
        data={
            "cut_id": "punch-L1",
            "primary_package": "2",
            "title_rank": "3",
            **_titles_form(title_text_3="改過的第三條", title_text_5="  第五條新字  "),
        },
        follow_redirects=False,
    )

    assert r.status_code == 303
    assert r.headers["location"] == "/bridge/packaging/20260723-xieboran?cut=punch-L1&saved=1"
    entry = _approval_entry(vault)
    assert entry["approved"] is True
    assert entry["primary_package"] == 2
    assert entry["title_rank"] == 3

    titles = {t["rank"]: t for t in _packages(vault)["cuts"][0]["titles"]}
    assert titles[3]["text"] == "改過的第三條"
    assert titles[3]["original_text"] == "標題 rank 3"
    assert titles[3]["edited_at"]
    assert titles[5]["text"] == "第五條新字"
    assert titles[5]["original_text"] == "標題 rank 5"
    for rank in (1, 2, 4):
        assert titles[rank]["text"] == f"標題 rank {rank}"
        assert not titles[rank].get("original_text")

    # 重整後：勾著第 3 條與封面 2，改過的那條標「改過」並把原句收在 title 裡
    board = client.get(r.headers["location"]).text
    assert _checked_radios(board, "title_rank") == ["3"]
    assert _checked_radios(board, "primary_package") == ["2"]
    assert '<span class="pkg-title-orig" title="原句：標題 rank 3">改過</span>' in board
    assert _decided_status(board) == "存好了"

    # 再改一次同一條：原句仍是最初那句
    client.post(
        "/bridge/packaging/20260723-xieboran/approve",
        data={
            "cut_id": "punch-L1",
            "primary_package": "2",
            "title_rank": "3",
            **_titles_form(title_text_3="第二次改", title_text_5="第五條新字"),
        },
        follow_redirects=False,
    )
    titles = {t["rank"]: t for t in _packages(vault)["cuts"][0]["titles"]}
    assert titles[3]["text"] == "第二次改"
    assert titles[3]["original_text"] == "標題 rank 3"


def test_approve_refuses_an_emptied_title_without_writing_anything(client, vault, monkeypatch):
    """把某一條清空再按：400，標題與核准都不落盤（跟 `/title` 的空字串 400 一致）。"""
    _stub_publish_prep(monkeypatch)
    before = _packages(vault)
    r = client.post(
        "/bridge/packaging/20260723-xieboran/approve",
        data={
            "cut_id": "punch-L1",
            "primary_package": "1",
            "title_rank": "1",
            **_titles_form(title_text_2="   ", title_text_3="這條改了"),
        },
        follow_redirects=False,
    )

    assert r.status_code == 400
    assert _packages(vault) == before
    assert not (
        vault / "Attachments" / "packaging" / "20260723-xieboran" / "approval.json"
    ).exists()


def test_approve_refuses_a_title_rank_that_does_not_exist(client, vault, monkeypatch):
    """短片只有一條標題：指名第 2 條是 409，不會記下一個不存在的上架標題。"""
    _stub_publish_prep(monkeypatch)

    r = client.post(
        "/bridge/packaging/20260723-xieboran/approve",
        data={"cut_id": "punch-S1", "primary_package": "1", "title_rank": "2"},
        follow_redirects=False,
    )

    assert r.status_code == 409
    assert not (
        vault / "Attachments" / "packaging" / "20260723-xieboran" / "approval.json"
    ).exists()


def test_short_approve_saves_its_one_title(client, vault, monkeypatch):
    """短片的「用這個標題」：送 title_text_1／title_rank=1／primary_package=1。"""
    _stub_publish_prep(monkeypatch)
    r = client.post(
        "/bridge/packaging/20260723-xieboran/approve",
        data={
            "cut_id": "punch-S1",
            "primary_package": "1",
            "title_rank": "1",
            "title_text_1": "手機把你的腦腐掉了",
        },
        follow_redirects=False,
    )

    assert r.status_code == 303
    assert r.headers["location"] == "/bridge/packaging/20260723-xieboran?cut=punch-S1&saved=1"
    short = next(c for c in _packages(vault)["cuts"] if c["cut_id"] == "punch-S1")
    assert short["titles"][0]["text"] == "手機把你的腦腐掉了"
    assert short["titles"][0]["original_text"] == "標題 rank 1"
    assert _approval_entry(vault, "punch-S1")["title_rank"] == 1


def test_approve_never_starts_an_export_even_without_a_release(router_client, vault, monkeypatch):
    """沒有 release、也沒有收據：按下去只寫 approval.json，絕不開 Resolve 輸出。

    2026-12-21 驗收站拿舊資料庫，以為完整版還沒輸出，一按就把 G 槽上的完整版蓋掉。
    完整版也不再先問「封存了沒」——那一關跟輸出一起搬走了。
    """
    import thousand_sunny.routers.packaging as pkg_module

    monkeypatch.delenv("PODCAST_EPISODES_ROOT", raising=False)
    monkeypatch.setattr(pkg_module, "get_release", lambda episode, cut_id: None)
    _forbid(
        monkeypatch,
        "_ensure_publish_prep",
        "_require_editorial_master",
        "_apply_packaging_to_release",
        "_ensure_description_handoff",
        "_start_description_draft",
    )
    path = vault / "Attachments" / "packaging" / "20260723-xieboran" / "packages.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["cuts"][0]["cut_id"] = "full"
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    r = router_client.post(
        "/bridge/packaging/20260723-xieboran/approve",
        data={"cut_id": "full", "primary_package": "1", "title_rank": "2"},
        follow_redirects=False,
    )

    assert r.status_code == 303
    assert r.headers["location"] == "/bridge/packaging/20260723-xieboran?cut=full&saved=1"
    entry = _approval_entry(vault, "full")
    assert entry["approved"] is True
    assert entry["title_rank"] == 2


def test_approve_with_a_release_uses_the_chosen_title_rank(router_client, monkeypatch):
    """成品已登錄：上傳標題用修修挑的那一條，封面用他挑的那一張，並開始寫描述。"""
    import thousand_sunny.routers.packaging as pkg_module

    release = {"targets": [{"id": 42, "platform": "youtube", "status": "draft"}]}
    monkeypatch.setattr(pkg_module, "get_release", lambda episode, cut_id: release)
    updates: list[tuple[int, dict]] = []
    monkeypatch.setattr(
        pkg_module, "update_target", lambda target_id, **f: updates.append((target_id, f))
    )
    handoffs: list[str] = []
    monkeypatch.setattr(
        pkg_module,
        "_ensure_description_handoff",
        lambda episode, cut_id, rel: handoffs.append(cut_id) or "generating",
    )

    r = router_client.post(
        "/bridge/packaging/20260723-xieboran/approve",
        data={"cut_id": "punch-L1", "primary_package": "2", "title_rank": "4"},
        follow_redirects=False,
    )

    assert r.status_code == 303
    assert updates == [
        (
            42,
            {
                "title": "標題 rank 4",
                "thumbnail_path": "Attachments/packaging/20260723-xieboran/pkg-punch-L1-2.png",
            },
        )
    ]
    assert handoffs == ["punch-L1"]


@pytest.mark.parametrize("status", ["uploading", "uploaded", "published"])
def test_approve_after_upload_only_records(router_client, vault, monkeypatch, status):
    """影片已經進上傳流程：只記錄決定，不改上傳資料、不重寫描述，也不擋這一下。"""
    import thousand_sunny.routers.packaging as pkg_module

    monkeypatch.setattr(
        pkg_module,
        "get_release",
        lambda episode, cut_id: {"targets": [{"id": 42, "platform": "youtube", "status": status}]},
    )
    _forbid(monkeypatch, "update_target", "_ensure_description_handoff", "_ensure_publish_prep")

    r = router_client.post(
        "/bridge/packaging/20260723-xieboran/approve",
        data={"cut_id": "punch-L1", "primary_package": "1", "title_rank": "2"},
        follow_redirects=False,
    )

    assert r.status_code == 303
    assert r.headers["location"].endswith("&saved=1")
    assert _approval_entry(vault)["title_rank"] == 2


# ---------------------------------------------------------------------------
# 描述欄（修修 2026-11-27：「我希望你能把 description 放到 packaging 的頁面裡面」）
# ---------------------------------------------------------------------------

_DESC_EP = "20260723 謝伯讓"


def _release_with_description(text: str = "", status: str | None = None) -> int:
    from shared.release_store import ensure_target, register_release, update_target

    release_id = register_release(_DESC_EP, "punch-L1", "long", "x.mp4")
    target_id = ensure_target(release_id)
    fields: dict = {"description": text}
    if status:
        fields["status"] = status
    update_target(target_id, **fields)
    return target_id


def _youtube_description() -> str:
    from shared.release_store import get_release

    release = get_release(_DESC_EP, "punch-L1")
    return next(t for t in release["targets"] if t["platform"] == "youtube")["description"]


def test_description_section_explains_when_nothing_is_exported_yet(client):
    body = client.get("/bridge/packaging/20260723-xieboran").text
    section = _desc_section(body)
    assert '<h2 class="pkg-label" id="desc-punch-L1">描述</h2>' in section
    assert "成品輸出之後才有地方寫描述" in section
    # 沒地方存，就不給格子也不給按鈕
    assert 'name="description"' not in body
    assert "寫描述草稿" not in section
    assert 'id="desc-draft-punch-L1"' not in body


def test_description_section_shows_the_release_description(client):
    _release_with_description("國中時他上課側坐\n\n00:00 節目開場")
    body = client.get("/bridge/packaging/20260723-xieboran").text
    section = _desc_section(body)
    assert 'name="description"' in section
    assert "國中時他上課側坐" in section
    assert ">儲存描述</button>" in section
    # 已經有字：不說「還沒輸出」，也不再給「寫描述草稿」去蓋掉它
    assert "成品輸出之後才有地方寫描述" not in section
    assert "寫描述草稿" not in section


def test_cover_cards_come_before_the_description(client):
    """修修 2026-12-18（20261218 傑克飛）：封面預覽卡要在 YouTube 影片描述的上面。

    描述有自己的儲存表單，HTML 表單不能巢狀，所以「用這組標題和封面」那張表單本身
    只有 cut_id；標題 radio／標題字／封面 radio 都散在頁面上、靠 form= 掛回去，按鈕在
    描述下面也一樣——選的標題與封面跟著送，描述不會混進去。
    """
    _release_with_description("國中時他上課側坐")
    body = client.get("/bridge/packaging/20260723-xieboran").text
    titles = body.index('<ul class="pkg-titles">')
    covers = body.index('<fieldset class="pkg-covers"')
    desc = body.index('id="desc-edit-punch-L1"')
    approve = body.index(_APPROVE_BUTTON)
    assert titles < covers < desc < approve
    form = body.split('id="pkg-approve-punch-L1"', 1)[1].split("</form>", 1)[0]
    assert 'name="cut_id" value="punch-L1"' in form
    assert 'name="description"' not in form
    # 散在外面的欄位都掛回同一張表單
    radios = re.findall(r'<input type="radio" name="(?:primary_package|title_rank)"[^>]*>', body)
    assert len(radios) == 3 + 5
    assert all('form="pkg-approve-punch-L1"' in tag for tag in radios)
    for rank in range(1, 6):
        assert f'name="title_text_{rank}" form="pkg-approve-punch-L1"' in body
    # 描述的格子屬於描述自己的表單，不掛到 approve 上
    textarea = re.search(r"<textarea[^>]*name=\"description\"[^>]*>", body).group(0)
    assert "form=" not in textarea


def test_description_save_writes_the_release_target(client):
    _release_with_description("")
    r = client.post(
        "/bridge/packaging/20260723-xieboran/description",
        data={"cut_id": "punch-L1", "description": "第一段\r\n\r\n00:00 開場\r\n"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert r.headers["location"].endswith("#desc-edit-punch-L1")
    assert _youtube_description() == "第一段\n\n00:00 開場"


def test_description_is_locked_once_uploaded(client):
    _release_with_description("已上架的描述", status="uploaded")
    body = client.get("/bridge/packaging/20260723-xieboran").text
    assert "描述鎖定" in body
    r = client.post(
        "/bridge/packaging/20260723-xieboran/description",
        data={"cut_id": "punch-L1", "description": "偷改"},
        follow_redirects=False,
    )
    assert r.status_code == 409
    assert _youtube_description() == "已上架的描述"


def test_description_rejects_todo_placeholders(client):
    _release_with_description("原本的")
    r = client.post(
        "/bridge/packaging/20260723-xieboran/description",
        data={"cut_id": "punch-L1", "description": "{{TODO_LINK}}"},
        follow_redirects=False,
    )
    assert r.status_code == 422
    assert _youtube_description() == "原本的"


def test_description_save_without_release_is_409(client):
    r = client.post(
        "/bridge/packaging/20260723-xieboran/description",
        data={"cut_id": "punch-L1", "description": "寫了也沒地方存"},
        follow_redirects=False,
    )
    assert r.status_code == 409


def test_a_description_draft_whose_worker_is_gone_offers_to_write_again(
    client, monkeypatch, tmp_path
):
    """寫草稿的背景程式不在了（沒有收據、或逾時）：不能永遠說「正在寫」、每 5 秒重讀。
    改說上次沒寫完，給「寫描述草稿」重來。打開頁面本身不寫任何東西。"""
    import thousand_sunny.routers.packaging as pkg_module

    monkeypatch.setenv("NAKAMA_DATA_DIR", str(tmp_path / "data"))  # 沒有收據
    _stub_publish_prep(monkeypatch)
    client.post(
        "/bridge/packaging/20260723-xieboran/approve",
        data={"cut_id": "punch-L1", "decision": "approve", "primary_package": "1"},
        follow_redirects=False,
    )
    monkeypatch.setattr(
        pkg_module, "get_release", _release_target_with(error="DESCRIPTION_DRAFT_GENERATING")
    )
    monkeypatch.setattr(
        pkg_module,
        "update_target",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("打開頁面不該寫 DB")),
    )

    response = client.get("/bridge/packaging/20260723-xieboran?cut=punch-L1")

    section = _desc_section(response.text)
    assert "data-desc-generating" not in section
    assert "上次的描述草稿沒有寫完" in section
    assert _DRAFT_BUTTON in section


def test_opening_the_page_does_not_rewrite_a_stale_export_receipt(
    router_client, monkeypatch, tmp_path
):
    """receipt 寫著 rendering、但早就逾時：頁面照實說上次輸出失敗，但打開頁面不改那個檔。"""
    import thousand_sunny.routers.packaging as pkg_module
    from shared.background_job import new_job

    episodes = tmp_path / "episodes"
    (episodes / "20260723 謝伯讓").mkdir(parents=True)
    monkeypatch.setenv("PODCAST_EPISODES_ROOT", str(episodes))
    monkeypatch.setattr(pkg_module, "get_release", lambda episode, cut_id: None)
    job = new_job(
        status="rendering", timeout_seconds=1, episode="20260723 謝伯讓", cut_id="punch-L1"
    )
    job["deadline_at"] = "2000-01-01T00:00:00+00:00"
    _write_publish_prep_receipt(episodes, job)
    receipt = (
        episodes / "20260723 謝伯讓" / "highlights" / "exports" / ".publish_prep_punch-L1.json"
    )
    before = receipt.read_bytes()

    html = router_client.get("/bridge/packaging/20260723-xieboran?cut=punch-L1").text

    assert '<p class="pkg-export pkg-export--failed" role="status">' in html
    assert receipt.read_bytes() == before


# ---------------------------------------------------------------------------
# 影片上傳之後換標題封面（修修 2026-12-22：「如果我現在想要改封面的話，我是還要到
# packaging 去改，然後 approve 嗎？」）——「用這組標題和封面」照舊只記錄；YouTube 上
# 那支要換是另一顆鈕，按了先確認，描述、公開設定不動。
# ---------------------------------------------------------------------------


def _uploaded_release(**fields) -> None:
    from shared.release_store import ensure_target, register_release, update_target

    release_id = register_release(_DESC_EP, "punch-L1", "long", "x.mp4")
    update_target(
        ensure_target(release_id),
        status="uploaded",
        video_id="vid123",
        platform_privacy_status="private",
        title="標題 rank 1",
        thumbnail_path="Attachments/packaging/20260723-xieboran/pkg-punch-L1-1.png",
        **fields,
    )


def _choose(client, monkeypatch, package: str, title_rank: str) -> None:
    _stub_publish_prep(monkeypatch)
    r = client.post(
        "/bridge/packaging/20260723-xieboran/approve",
        data={"cut_id": "punch-L1", "primary_package": package, "title_rank": title_rank},
        follow_redirects=False,
    )
    assert r.status_code == 303


def test_uploaded_cut_shows_youtube_and_studio(client, monkeypatch):
    _uploaded_release()
    _choose(client, monkeypatch, "1", "1")  # 跟 YouTube 上的一樣
    body = client.get("/bridge/packaging/20260723-xieboran").text
    assert "<b>已上傳・私人</b>" in body
    assert 'href="https://studio.youtube.com/video/vid123/edit"' in body
    assert "換到 YouTube" not in body  # 沒換就沒有這顆鈕


def test_a_new_choice_after_upload_offers_to_push_it(client, monkeypatch):
    _uploaded_release()
    _choose(client, monkeypatch, "2", "3")
    body = client.get("/bridge/packaging/20260723-xieboran").text
    assert "YouTube 上還是原本的標題和封面" in body
    assert 'data-open-dialog="yt-push-punch-L1"' in body
    assert '<dialog class="pkg-dlg" id="yt-push-punch-L1"' in body
    assert "描述和公開設定不會動" in body


def test_push_sends_only_what_changed(client, monkeypatch):
    import thousand_sunny.youtube_status as yts

    _uploaded_release()
    _choose(client, monkeypatch, "1", "3")  # 封面一樣、標題換了
    sent = []
    monkeypatch.setattr(
        yts, "push_title_and_cover", lambda target, **kw: sent.append((target["video_id"], kw))
    )
    r = client.post(
        "/bridge/packaging/20260723-xieboran/youtube",
        data={"cut_id": "punch-L1"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert len(sent) == 1
    video_id, kw = sent[0]
    assert video_id == "vid123"
    assert kw["title"] == "標題 rank 3" and kw["thumbnail_ref"] is None


def test_push_is_refused_on_the_acceptance_site(client, monkeypatch):
    import thousand_sunny.youtube_status as yts

    _uploaded_release()
    _choose(client, monkeypatch, "2", "3")
    monkeypatch.setenv("NAKAMA_ACCEPTANCE", "1")
    monkeypatch.setattr(
        yts, "push_title_and_cover", lambda *a, **k: (_ for _ in ()).throw(AssertionError)
    )
    r = client.post(
        "/bridge/packaging/20260723-xieboran/youtube",
        data={"cut_id": "punch-L1"},
        follow_redirects=False,
    )
    assert r.status_code == 409


def test_push_before_upload_is_refused(client, monkeypatch):
    _release_with_description("x")
    _choose(client, monkeypatch, "2", "3")
    r = client.post(
        "/bridge/packaging/20260723-xieboran/youtube",
        data={"cut_id": "punch-L1"},
        follow_redirects=False,
    )
    assert r.status_code == 409


# ---------------------------------------------------------------------------
# 選中的封面看得出來、存完接得到發布頁（修修 2026-12-24，20261222 洪元建）
# ---------------------------------------------------------------------------

_NEXT_HREF = 'href="/bridge/publish/20260723%20%E8%AC%9D%E4%BC%AF%E8%AE%93/punch-L1"'


def test_composing_a_cover_selects_that_cover(client, vault_with_cutouts):
    """組完封面 3 回來，選的就是封面 3——不然按下去送出的是封面 1。"""
    r = _compose(client, package_rank="3")
    body = client.get(r.headers["location"].split("#")[0]).text
    assert _checked_radios(body, "primary_package") == ["3"]


def test_composing_another_cover_after_approval_says_it_is_not_saved(
    client, vault_with_cutouts, monkeypatch
):
    _release_with_description("x")
    _choose(client, monkeypatch, "1", "1")
    r = _compose(client, package_rank="3")
    body = client.get(r.headers["location"].split("#")[0]).text
    assert _checked_radios(body, "primary_package") == ["3"]
    assert _decided_status(body) == "改了，還沒存"
    assert re.search(r'<a class="sho-btn pkg-next"[^>]* hidden>', body)
    # 沒帶組封面的參數重開，還是核准過的那張
    again = client.get("/bridge/packaging/20260723-xieboran?cut=punch-L1").text
    assert _checked_radios(again, "primary_package") == ["1"]


def test_an_unknown_package_rank_falls_back_to_the_first_cover(client):
    body = client.get("/bridge/packaging/20260723-xieboran?package_rank=9").text
    assert _checked_radios(body, "primary_package") == ["1"]


def test_saved_choice_links_to_the_publish_page(client, monkeypatch):
    _release_with_description("x")
    before = client.get("/bridge/packaging/20260723-xieboran").text
    assert "前往發布 →" not in before  # 還沒選好
    _choose(client, monkeypatch, "2", "3")
    body = client.get("/bridge/packaging/20260723-xieboran?cut=punch-L1&saved=1").text
    link = re.search(r'<a class="sho-btn pkg-next"[^>]*>', body).group(0)
    assert _NEXT_HREF in link and "hidden" not in link
    assert "data-just-saved" in body


def test_no_publish_link_before_the_export_exists(client, monkeypatch):
    """成品還沒輸出就沒有發布頁，不給一顆會 404 的按鈕。"""
    _choose(client, monkeypatch, "2", "3")
    body = client.get("/bridge/packaging/20260723-xieboran?cut=punch-L1&saved=1").text
    assert _decided_status(body) == "存好了"
    assert "前往發布 →" not in body


def test_short_cut_links_to_its_publish_page(client, monkeypatch):
    from shared.release_store import ensure_target, register_release, update_target

    _stub_publish_prep(monkeypatch)
    target_id = ensure_target(register_release(_DESC_EP, "punch-S1", "short", "s.mp4"))
    update_target(target_id, description="已經寫好")  # 不讓它去寫描述草稿
    r = client.post(
        "/bridge/packaging/20260723-xieboran/approve",
        data={"cut_id": "punch-S1", "primary_package": "1", "title_rank": "1"},
        follow_redirects=False,
    )
    body = client.get(r.headers["location"]).text
    assert _decided_status(body) == "存好了"
    assert re.search(r'<a class="sho-btn pkg-next" href="[^"]*/punch-S1">前往發布 →</a>', body)
