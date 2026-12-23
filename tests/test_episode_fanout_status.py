"""派工盤點要把完整版算進去。

2026-09-18 實查：`releases` 22 筆、`cut_id=full` 0 筆，八集沒有一集發過完整版。
這支工具是「他說定稿了之後我第一件事跑的」，而它的派工圖裡沒有完整版——所以
它會對一個完整版還沒派的集數說「沒有待派的工作了」。20260901 蘇予昕實測正是如此：
完整版標題與封面早就做好，匯出與登錄從來沒發生。
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[1]


def _load():
    spec = importlib.util.spec_from_file_location(
        "episode_fanout_status", _REPO / "scripts" / "episode_fanout_status.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["episode_fanout_status"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def episode(tmp_path, monkeypatch):
    """一集封存好、miners 還沒跑的 episode。

    `_master` 換掉是因為真的那條會 sha256 整份 8–10 GB 的 master.mp4；
    這裡要驗的是派工盤點，不是封存契約。
    """
    module = _load()
    root = tmp_path / "20260722 李海碩"
    (root / "highlights").mkdir(parents=True)
    monkeypatch.setattr(module, "_master", lambda episode_dir: (True, "deadbeef1234"))
    monkeypatch.setattr(module, "_releases", lambda episode_id: {})
    return module, root


def test_full_cut_is_dispatchable_before_the_miners_run(episode, capsys):
    """完整版的 timeline 封存當下就定了，跟 miners 沒有先後關係。"""
    module, root = episode

    module.report(root)

    out = capsys.readouterr().out
    assert "候選開採　還沒跑" in out
    assert "完整版" in out
    assert "--cut full" in out


def _set_title(root):
    (root / "final").mkdir()
    (root / "final" / "title-full.txt").write_text("他定的標題 ft. 來賓", encoding="utf-8")


def test_fb_post_is_dispatched_once_the_title_is_set_until_the_draft_exists(episode, capsys):
    """方向與第一行都是他定的標題，所以標題定了才派；不等 miners，也不問他。"""
    module, root = episode

    module.report(root)
    out = capsys.readouterr().out
    assert "等他定完整節目的標題" in out and "FB 宣傳貼文" not in out

    _set_title(root)
    module.report(root)
    assert "FB 宣傳貼文" in capsys.readouterr().out

    (root / "repurpose").mkdir()
    (root / "repurpose" / "fb.md").write_text("EP??｜來賓：標題\n", encoding="utf-8")
    module.report(root)
    assert "FB 宣傳貼文" not in capsys.readouterr().out


def test_fb_post_is_listed_with_the_rest_once_the_miners_have_run(episode, capsys, monkeypatch):
    module, root = episode
    monkeypatch.setattr(module, "_candidates", lambda hl: {"long": 3, "short": 3})
    _set_title(root)

    module.report(root)
    out = capsys.readouterr().out
    assert "FB 貼文　還沒寫" in out
    assert out.index("## 下一步") < out.index("FB 宣傳貼文")

    (root / "repurpose").mkdir()
    (root / "repurpose" / "fb.md").write_text("EP??｜來賓：標題\n", encoding="utf-8")
    module.report(root)
    out = capsys.readouterr().out
    assert "FB 貼文　草稿在審核頁，等他定稿" in out and "FB 宣傳貼文" not in out


def test_carousel_waits_for_the_final_post(episode, capsys, monkeypatch):
    """修修 2026-12-20：「Carousel 就等我看過貼文再做」。貼文定稿之前不派 carousel。"""
    from thousand_sunny import social_post_review as spr

    module, root = episode
    monkeypatch.setattr(module, "_candidates", lambda hl: {"long": 3, "short": 3})
    (root / "repurpose").mkdir()
    (root / "repurpose" / "fb.md").write_text("EP??｜來賓：標題\n", encoding="utf-8")

    module.report(root)
    out = capsys.readouterr().out
    assert "carousel　等貼文定稿" in out and "carousel 文案" not in out

    spr.finalize(root)
    module.report(root)
    out = capsys.readouterr().out
    assert "FB 貼文　已定稿" in out
    assert out.index("## 下一步") < out.index("carousel 文案") and ".final/fb.md" in out

    (root / "repurpose" / "fb.md").write_text("EP??｜來賓：改過的標題\n", encoding="utf-8")
    module.report(root)
    out = capsys.readouterr().out
    assert "定稿後改過" in out and "carousel 文案" not in out


def test_full_upload_render_comes_before_packaging(episode, capsys):
    """上傳檔＋上傳字幕封存後立刻出，不等 packaging（修修 2026-10-26）。"""
    module, root = episode

    module.report(root)

    lines = capsys.readouterr().out.splitlines()
    render = next(i for i, line in enumerate(lines) if "publish_prep --cut full" in line)
    packaging = next(i for i, line in enumerate(lines) if "title-brainstorm" in line)
    assert render < packaging
    assert "[序列·Resolve]" in lines[render]
    assert "20260722 李海碩.mp4 + 20260722 李海碩.srt" in lines[render]
    assert "publish_prep" not in lines[packaging]


def test_full_render_hint_disappears_once_exported(episode, capsys):
    module, root = episode
    exports = root / "highlights" / "exports"
    exports.mkdir()
    (exports / "20260722 李海碩.mp4").write_bytes(b"mp4")

    module.report(root)

    out = capsys.readouterr().out
    assert "--cut full" not in out
    assert "完整版 packaging" in out


@pytest.mark.parametrize("name", ["20260722 李海碩.mp4", "full.mp4"], ids=["集數名", "舊檔名"])
def test_full_cut_exported_under_either_name(episode, capsys, monkeypatch, name):
    """新檔名是集數名；舊集數的 full.mp4 也算匯出過，不叫人重 render。"""
    module, root = episode
    hl = root / "highlights"
    monkeypatch.setattr(module, "_candidates", lambda hl_dir: {"long": 1})
    monkeypatch.setattr(module, "_winners", lambda hl_dir, fmt: [])
    monkeypatch.setattr(module, "_panel", lambda hl_dir, fmt: (True, "ok"))
    (hl / "exports").mkdir()
    (hl / "exports" / name).write_bytes(b"mp4")

    module.report(root)

    out = capsys.readouterr().out
    full_line = next(line for line in out.splitlines() if line.strip().startswith("full"))
    assert "匯出 ✅" in full_line
    assert "--cut full" not in out


def test_full_cut_is_listed_with_the_other_cuts(episode, capsys, monkeypatch):
    """有候選之後，完整版要跟精華並列，而且排在最前面。"""
    module, root = episode
    hl = root / "highlights"
    (hl / "candidates.json").write_text(
        json.dumps({"candidates": [{"id": "punch-L01", "format": "long", "title": "x"}]}),
        encoding="utf-8",
    )
    won = {"long": ["punch-L01"], "short": []}
    monkeypatch.setattr(module, "_winners", lambda hl_dir, fmt: won[fmt])
    monkeypatch.setattr(module, "_panel", lambda hl_dir, fmt: (True, "ok"))

    module.report(root)

    out = capsys.readouterr().out
    lines = [line for line in out.splitlines() if line.startswith("  ")]
    cut_lines = [line for line in lines if "標題" in line]
    assert cut_lines, out
    assert cut_lines[0].strip().startswith("full")


def test_full_cut_that_still_needs_exporting_is_not_reported_as_done(episode, capsys, monkeypatch):
    """標題封面做完但沒匯出 ≠ 沒事了。蘇予昕就卡在這個狀態。"""
    module, root = episode
    hl = root / "highlights"
    (hl / "candidates.json").write_text(json.dumps({"candidates": []}), encoding="utf-8")
    monkeypatch.setattr(module, "_candidates", lambda hl_dir: {"long": 1})
    monkeypatch.setattr(module, "_winners", lambda hl_dir, fmt: [])
    monkeypatch.setattr(module, "_panel", lambda hl_dir, fmt: (True, "ok"))
    packaging = root / "packaging"
    packaging.mkdir()
    (packaging / "packages.json").write_text(
        json.dumps(
            {
                "episode": root.name,
                "cuts": [
                    {
                        "cut_id": "full",
                        "titles": [{"rank": n} for n in range(1, 6)],
                        "packages": [{"title_rank": n} for n in (1, 2, 3)],
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    module.report(root)

    out = capsys.readouterr().out
    assert "full" in out
    assert "匯出 ⬜" in out
    assert "沒有待派的工作了" not in out
    assert "--cut full" in out


def test_panel_dispatch_has_no_brand_lens(episode, capsys, monkeypatch):
    """品牌 lens 已拿掉（修修 2026-10-07）：長片 3 位 persona＋Renee，短片只有 3 位。"""
    module, root = episode
    monkeypatch.setattr(module, "_candidates", lambda hl_dir: {"long": 3, "short": 3})
    monkeypatch.setattr(module, "_winners", lambda hl_dir, fmt: [])
    monkeypatch.setattr(module, "_panel", lambda hl_dir, fmt: (False, "missing review"))

    module.report(root)

    out = capsys.readouterr().out
    assert "【平行 ×4】long 盲審：阿哲／凱文／淑芬／Renee lens" in out
    assert "【平行 ×3】short 盲審：阿哲／凱文／淑芬（Renee 不需要）" in out
    assert "brand" not in out
    assert "品牌" not in out


def test_reading_the_master_identity_does_not_reread_the_whole_video(tmp_path, monkeypatch):
    # 看進度只要 Master 的身分；把 8–10 GB 的 master.mp4 整支 sha256 一遍要好幾秒
    import agents.brook.script_video.editorial_master as editorial_master

    module = _load()
    asked: list[dict] = []

    class _Selection:
        def identity(self):
            return {"content_hash": "0123456789abcdef"}

    def _open(_self, **kwargs):
        asked.append(kwargs)
        return _Selection()

    monkeypatch.setattr(
        editorial_master,
        "EditorialMasterRequest",
        lambda *a, **k: type("R", (), {"open": _open})(),
    )

    assert module._master(tmp_path) == (True, "0123456789ab")
    assert asked == [{"rehash_media": False}]


class TestHighlightsWaitForTheWatchPage:
    """2026-12-21：精華在 Bridge 看成片頁說「可以」之後才做標題封面；輸出是那一頁的
    「用 Resolve 輸出 N 支成品」，派工清單不再叫 agent 自己跑精華的 publish_prep。"""

    def _setup(self, module, root, monkeypatch, status):
        hl = root / "highlights"
        (hl / "candidates.json").write_text(
            json.dumps({"candidates": [{"id": "punch-L01", "format": "long", "title": "x"}]}),
            encoding="utf-8",
        )
        won = {"long": ["punch-L01"], "short": []}
        monkeypatch.setattr(module, "_winners", lambda hl_dir, fmt: won[fmt])
        monkeypatch.setattr(module, "_panel", lambda hl_dir, fmt: (True, "ok"))
        watched = {"long": {"punch-L01": status}} if status else {}
        monkeypatch.setattr(module, "_watched", lambda episode_dir: watched)

    def _dispatch(self, out: str) -> list[str]:
        return out.split("## 下一步", 1)[1].splitlines()

    def test_not_yet_ok_gets_neither_render_nor_titles(self, episode, capsys, monkeypatch):
        module, root = episode
        self._setup(module, root, monkeypatch, "pending")
        module.report(root)
        out = capsys.readouterr().out
        assert "看成片 ⏳（等他看）" in out
        dispatch = "\n".join(self._dispatch(out))
        assert "--cut punch-L01" not in dispatch
        assert "title-brainstorm punch-L01" not in dispatch

    def test_asked_for_changes_dispatches_the_fix(self, episode, capsys, monkeypatch):
        module, root = episode
        self._setup(module, root, monkeypatch, "needs_changes")
        module.report(root)
        dispatch = "\n".join(self._dispatch(capsys.readouterr().out))
        assert "照他在看成片頁寫的意見改 punch-L01" in dispatch
        assert "title-brainstorm punch-L01" not in dispatch

    def test_ok_dispatches_titles_but_never_the_render(self, episode, capsys, monkeypatch):
        module, root = episode
        self._setup(module, root, monkeypatch, "approved")
        module.report(root)
        out = capsys.readouterr().out
        assert "看成片 ✅（可以，等他按輸出）" in out
        dispatch = "\n".join(self._dispatch(out))
        assert "title-brainstorm punch-L01" in dispatch
        assert "publish_prep.py <ep> --cut punch-L01" not in dispatch
