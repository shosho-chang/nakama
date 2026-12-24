"""IG 圖卡的文案：每集都寫（修修 2026-12-24），他改過的字不能被蓋掉。"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from scripts import ig_cards_tools as tools
from shared.carousel_caption import latest_caption, own_sentences, problems

POST = "EP137｜傑克飛：不敢裸辭？\n\n想聽完整節目的話，在底下留言「第二曲線」，我把連結傳給你。\n"
ASK = "📣 想聽完整節目的話，在底下留言「第二曲線」，我把連結傳給你。"
GOOD = f"不敢裸辭？\n\n今天的來賓是傑克飛。\n\n{ASK}\n\n#傑克飛 #第二曲線"


def _job(package: Path, name: str, caption: str, created_at: str) -> None:
    folder = package / "publish_jobs"
    folder.mkdir(parents=True, exist_ok=True)
    body = {"caption": caption, "created_at": created_at}
    (folder / f"pj-{name}.json").write_text(json.dumps(body), encoding="utf-8")


def _draft(package: Path, text: str, at: float) -> None:
    package.mkdir(parents=True, exist_ok=True)
    (package / "caption.txt").write_text(text, encoding="utf-8")
    os.utime(package / "caption.txt", (at, at))


def test_the_newest_of_draft_and_his_own_version_wins(tmp_path: Path) -> None:
    assert latest_caption(tmp_path) == ""
    _draft(tmp_path, "草稿\n", 1_000)
    assert latest_caption(tmp_path) == "草稿"
    _job(tmp_path, "a", "他改過的\r\n第二段", "1970-01-01T01:00:00Z")
    assert latest_caption(tmp_path) == "他改過的\n第二段"
    _draft(tmp_path, "重做的草稿", 9_000)
    assert latest_caption(tmp_path) == "重做的草稿"


def test_a_broken_job_file_does_not_hide_the_draft(tmp_path: Path) -> None:
    _draft(tmp_path, "草稿", 1_000)
    (tmp_path / "publish_jobs").mkdir()
    (tmp_path / "publish_jobs" / "pj-x.json").write_text("{", encoding="utf-8")
    assert latest_caption(tmp_path) == "草稿"


@pytest.mark.parametrize(
    ("caption", "why"),
    [
        ("", "空的"),
        (GOOD + "\nhttps://shosho.tw/free", "連結"),
        (GOOD + "\n00:00 節目開場", "章節時間"),
        (GOOD + "\nEP??", "佔位字"),
        (GOOD + " #a #b #c #d", "hashtag 最多 5 個"),
        (GOOD.replace("第二曲線」，", "副業」，"), "留言「第二曲線」"),
        (GOOD + "字" * 2200, "2,200"),
    ],
)
def test_what_cannot_go_on_the_page(caption: str, why: str) -> None:
    assert why in "\n".join(problems(caption, POST))


def test_a_good_caption_passes_and_a_ratio_is_not_a_chapter() -> None:
    assert problems(GOOD, POST) == []
    assert problems(GOOD.replace("不敢裸辭？", "9:16 還是 4:5？"), POST) == []


def test_sentences_he_never_wrote_are_listed() -> None:
    script = "他原本在研華工作了將近十年，一路做到副理。"
    caption = f"{script}\n他做到副理。\n我把 5 個做法整理成圖卡，往右滑就可以看到 👉\n{ASK}\n#副業"
    assert own_sentences(caption, [script, POST]) == [
        "他做到副理。",
        "我把 5 個做法整理成圖卡，往右滑就可以看到 👉",
    ]


def test_the_tool_puts_a_good_caption_where_the_page_reads_it(tmp_path: Path, capsys) -> None:
    episode = tmp_path / "20261218 傑克飛"
    work = episode / "ig-carousel" / "editorial" / "r001"
    work.mkdir(parents=True)
    (episode / "repurpose" / ".final").mkdir(parents=True)
    (episode / "repurpose" / ".final" / "fb.md").write_text(POST, encoding="utf-8")
    command = ["caption", str(episode), "--revision", "r001"]

    assert tools.main(command) == 1  # 還沒寫
    (work / "caption.txt").write_text(GOOD + "\nhttps://x.y", encoding="utf-8")
    assert tools.main(command) == 1
    assert "連結" in capsys.readouterr().out
    assert latest_caption(episode / "ig-carousel") == ""

    (work / "caption.txt").write_text(GOOD, encoding="utf-8")
    assert tools.main(command) == 0
    assert "找不到：今天的來賓是傑克飛。" in capsys.readouterr().out
    assert latest_caption(episode / "ig-carousel") == GOOD
