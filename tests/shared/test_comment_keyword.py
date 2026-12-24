"""貼文結尾請讀者留言的關鍵字：讀得到、跟別集撞到要說。"""

from __future__ import annotations

import pytest

from shared.comment_keyword import clashing_episode, comment_ask, comment_keyword, with_ask

ASK = "想聽完整節目的話，在底下留言「第二曲線」，我把連結傳給你。"


@pytest.mark.parametrize(
    ("line", "keyword"),
    [
        ("想聽完整節目的話，在底下留言「第二曲線」，我把連結傳給你。", "第二曲線"),
        ("留言關鍵字「斷捨離」我就傳給你", "斷捨離"),
        ("很多人在底下留言說，他也想要「第二曲線」。", None),
        ("他的「第二曲線」", None),
    ],
)
def test_comment_keyword_is_read_from_the_post(line, keyword):
    assert comment_keyword(f"EP127｜標題\n{line}\n") == keyword


def test_reels_get_his_own_sentence_before_the_links():
    assert comment_ask(f"EP127｜標題\n\n這集很適合你。{ASK}\n") == ASK
    assert comment_ask("這集沒有請人留言。") == ""
    hook, links = "第一段。\n\n第二段。", "完整訪談：標題\nhttps://youtu.be/x\n\n#張修修 #podcast"
    assert with_ask(f"{hook}\n\n{links}", ASK) == f"{hook}\n\n{ASK}\n\n{links}"
    assert with_ask(hook, ASK) == f"{hook}\n\n{ASK}"
    already = with_ask(hook, ASK)
    assert with_ask(already, ASK) == already and with_ask(hook, "") == hook


def _episode(root, name, keyword, *, final=False):
    path = root / name / "repurpose" / (".final" if final else "") / "fb.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"在底下留言「{keyword}」，我把連結傳給你。\n", encoding="utf-8")
    return root / name


def test_another_episode_with_an_overlapping_keyword_clashes(tmp_path):
    mine = _episode(tmp_path, "20261225 乙", "曲線")
    assert clashing_episode("曲線", mine) is None  # 自己那一份不算
    _episode(tmp_path, "20261218 甲", "第二曲線", final=True)
    (tmp_path / "沒有貼文").mkdir()
    assert clashing_episode("曲線", mine) == ("20261218 甲", "第二曲線")
    assert clashing_episode("斷捨離", mine) is None
