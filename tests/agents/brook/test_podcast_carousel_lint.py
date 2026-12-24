"""圖卡文案的機械檢查：傑克飛 r004 的痕跡要被擋下，李海碩、呂冠緯那種結論式標題要放行。"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from agents.brook.podcast_carousel_lint import failures, lint_pages, lint_source
from scripts import ig_cards_tools


def _page(page_id: str, role: str, **fields: str) -> dict[str, str]:
    return {"page_id": page_id, "role": role, "evidence_ids": ["B0001"], **fields}


def _set(points: list[dict[str, str]], *, cover: str = "AI 時代人還要練什麼") -> list[dict]:
    return [
        _page("cover", "cover", headline=cover, emphasis="練什麼", cutout="g.png"),
        _page(
            "hook", "hook", question="人還要練什麼？", bridge="他做語言教學。", emphasis="練什麼"
        ),
        *points,
        _page(
            "quote", "quote", text="我用在外商 1/6 的時間", emphasis="1/6 的時間", cutout="g.png"
        ),
        _page("cta", "cta", emphasis="練什麼"),
    ]


# 傑克飛 r004 的原文（2026-12-22 修修：「還是有很多 AI slop 的痕跡」）
R004_POINTS = [
    _page(
        "point-mindset",
        "point",
        headline="同樣是下班後的時間，他用的是創業心態",
        emphasis="創業心態",
        body="他問自己的是：我怎麼用我手中的籌碼？用「做做」的心態，它就只是副業；"
        "用創業心態，它才會是實打實可以持續增長的機會。",
    ),
    _page(
        "point-sixth-case",
        "point",
        headline="做到大概第 6 個案子，他才說這個可以做",
        emphasis="第 6 個案子",
        body="他從「熟市場」找客戶：先想我付錢給誰——早期的客戶就有兒子的幼兒園。"
        "下班後的網站做到大概第 6 個案子，他說「哇，這個可以做」。現在公司已經有 300 多個客戶。",
    ),
    _page(
        "point-three-year-plan",
        "point",
        headline="搬回台南的日子，他三年前就訂好了",
        emphasis="三年前就訂好",
        body="他也做過整個家庭的財務評估：太太當時還在上班。後來他照計畫帶全家搬回台南。",
    ),
    _page(
        "point-when-he-left",
        "point",
        headline="等到工作開始改變他這個人，他才辭掉外商",
        emphasis="他才辭掉外商",
        body="remote 是雙面刃：email 多到每天數百封以上。後來他決定離開外商。",
    ),
]


def _messages(findings, level: str) -> str:
    return "\n".join(str(f) for f in findings if f.level == level)


def test_r004_is_blocked_for_each_template_tell() -> None:
    findings = lint_pages(_set(R004_POINTS, cover="不用 all in，他用三年的下班時間鋪路"))
    fail = _messages(findings, "FAIL")
    assert "5 個標題都是「前面一段情境，他…」" in fail
    assert "cover：headline 先否定再更正" in fail
    assert "point-mindset：內文有分號" in fail
    assert "point-sixth-case：內文有破折號" in fail
    assert "point-sixth-case：內文把標題再講一遍（「做到大概第 6 個案子，他」）" in fail
    assert "4 張的內文都用冒號" in fail
    warn = _messages(findings, "WARN")
    assert "現在公司已經有 300 多個客戶" in warn
    assert "後來他照計畫帶全家搬回台南" in warn
    assert "後來他決定離開外商" in warn


def test_takeaway_headlines_pass() -> None:
    points = [
        _page(
            f"point-{i}",
            "point",
            headline=h,
            emphasis=e,
            body="ChatGPT 出來那天，他第一個感覺是死定了。後來他把評分標準重寫了一次。",
        )
        for i, (h, e) in enumerate(
            [
                ("別等百分之百準備好，三四成就可以出發", "三四成就可以出發"),
                ("八成可以交給 AI，但兩成要留給真人", "兩成要留給真人"),
                ("寫作最寶貴的，是在大腦裡重組概念", "重組概念"),
            ]
        )
    ]
    findings = lint_pages(_set(points))
    assert failures(findings) == []


def test_two_templated_headlines_are_allowed_three_are_not() -> None:
    two = [
        _page("p1", "point", headline="下班之後，他開始做網站", emphasis="做網站", body="一。"),
        _page("p2", "point", headline="搬回台南之後，他又去上班", emphasis="又去上班", body="二。"),
    ]
    assert failures(lint_pages(_set(two))) == []
    three = [
        *two,
        _page("p3", "point", headline="辭職那年，他賣了網站", emphasis="賣了網站", body="三。"),
    ]
    assert "3 個標題" in _messages(lint_pages(_set(three)), "FAIL")


def test_page_count_over_ten_fails() -> None:
    def points(n: int) -> list[dict]:
        return [
            _page(f"p{i}", "point", headline=f"第 {i} 個結論", emphasis="結論", body="一件事。")
            for i in range(n)
        ]

    assert failures(lint_pages(_set(points(6)))) == []  # 6 + 4 = 10 張
    assert "共 11 張" in _messages(lint_pages(_set(points(7))), "FAIL")


def test_negation_in_hook_question_fails_in_body_only_warns() -> None:
    pages = _set(
        [
            _page(
                "p1",
                "point",
                headline="寫作是重組概念",
                emphasis="重組概念",
                body="它不是背誦，而是重組。",
            )
        ]
    )
    pages[1]["question"] = "成功不是靠意志力，而是靠什麼？"
    findings = lint_pages(pages)
    assert "hook：question 先否定再更正" in _messages(findings, "FAIL")
    assert "p1：內文先否定再更正" in _messages(findings, "WARN")
    assert not any(f.page_id == "p1" and f.level == "FAIL" for f in findings)


def test_one_colon_on_two_cards_is_fine() -> None:
    pages = _set(
        [
            _page("p1", "point", headline="結論一", emphasis="結論一", body="他說：先做再說。"),
            _page("p2", "point", headline="結論二", emphasis="結論二", body="原話是：先做。"),
        ]
    )
    assert failures(lint_pages(pages)) == []
    pages[2]["body"] = "他說：先做：再說。"
    assert "p1：內文有 2 個冒號" in _messages(lint_pages(pages), "FAIL")


def test_materialise_writes_no_copy_spec_while_a_fail_remains(tmp_path: Path) -> None:
    episode = tmp_path / "20261218 測試"
    (episode / "repurpose" / ".final").mkdir(parents=True)
    (episode / "repurpose" / ".final" / "fb.md").write_text("EP127 測試貼文\n", encoding="utf-8")
    work = episode / "ig-carousel" / "editorial" / "r001"
    work.mkdir(parents=True)
    draft = {"pages": _set(R004_POINTS)}
    (work / "draft.json").write_text(json.dumps(draft, ensure_ascii=False), encoding="utf-8")

    with pytest.raises(ig_cards_tools.LintFailed) as raised:
        ig_cards_tools.materialise(episode, "r001", "測試頭銜")

    assert "文案檢查沒過" in str(raised.value)
    assert not (work / "copy_spec.v1.json").exists()
    assert (
        ig_cards_tools.main(
            ["materialise", str(episode), "--revision", "r001", "--guest-title", "x"]
        )
        == 1
    )


def _five_points() -> list[dict[str, str]]:
    return [
        _page(f"p{i}", "point", headline=f"第 {i} 步先做這件", emphasis="先做", body="原因。")
        for i in range(1, 6)
    ]


def test_long_highlight_box_and_long_cover_are_sent_back() -> None:
    """2026-12-23 傑克飛：開場框了 13 個字，大字掉到 66px，「要怎麼」自成一行。"""
    pages = _set(_five_points())
    pages[0].update(headline="不敢裸辭，也能在下班後啟動第二曲線的 5 個做法", emphasis="5 個做法")
    pages[1].update(
        question="一個還在上班的人，要怎麼在下班後啟動自己的第二曲線？",
        emphasis="在下班後啟動自己的第二曲線",
    )
    fail = _messages(lint_pages(pages), "FAIL")
    assert "重點框太長（「在下班後啟動自己的第二曲線」" in fail
    assert "封面太長" in fail
    pages[0].update(headline="不敢裸辭？下班後啟動第二曲線的 5 個做法")
    pages[1].update(emphasis="第二曲線")
    assert failures(lint_pages(pages)) == []


def test_promised_count_must_match_the_point_cards() -> None:
    """修修 2026-12-23：開場要給承諾。「5 個心法」後面就要真的有 5 張。"""
    cards = _set(_five_points(), cover="下班後啟動第二曲線的 5 個做法")
    cards[0]["emphasis"] = "5 個做法"
    cards[1]["bridge"] = "他服務超過三百家企業。如果你也在上班，他這一路上的五個心法給你參考。"
    assert failures(lint_pages(cards)) == []

    cards[1]["bridge"] = "大概做到第 6 個方法才確定。如果你也在上班，這六個心法給你參考。"
    found = failures(lint_pages(cards))
    assert [f.page_id for f in found] == ["hook"]
    assert "六個心法" in found[0].message and "5 張" in found[0].message


POST = """他在科技業工作了將近十年，後來才全心投入自己的公司。
▍給自己定一個明確的期限
他說，2021 年他兒子剛好要升小一，他就用這個當作目標。
有了這個目標，那三年他就很有意識地規劃下班後的時間，網站要做到多少個，他都一直緊盯著目標。
"""


class TestBodyIsCopiedFromThePost:
    """修修 2026-12-24：貼文補成「緊盯著目標」，圖卡上還是「緊盯著」。"""

    def _lint(self, *bodies: str, extra: tuple[str, ...] = ()):
        pages = [
            _page(f"point-{i}", "point", headline="標題", emphasis="標題", body=body)
            for i, body in enumerate(bodies)
        ]
        return lint_source(pages, POST, "傑克飛", extra)

    def test_whole_sentences_pass_with_the_guest_named_and_the_lead_dropped(self):
        assert (
            self._lint(
                "2021 年傑克飛的兒子剛好要升小一，他就用這個當作目標。"
                "有了這個目標，那三年他就很有意識地"
                "規劃下班後的時間，網站要做到多少個，他都一直緊盯著目標。"
            )
            == []
        )

    def test_a_dropped_object_is_refused_and_shows_the_post(self):
        (finding,) = self._lint(
            "有了這個目標，那三年他就很有意識地規劃下班後的時間，網站要做到多少個，他都一直緊盯著。"
        )
        assert finding.level == "FAIL" and "他都一直緊盯著目標" in finding.message

    def test_only_one_card_may_add_what_the_post_never_says(self):
        added = "現在公司已經有三百多個客戶。"
        assert [f.level for f in self._lint(added)] == ["WARN"]
        assert [f.level for f in self._lint(added, "創業需要一點運氣。")] == ["FAIL", "FAIL"]

    def test_too_much_text_for_a_phone_is_refused_unless_he_wrote_it(self):
        whole = "".join(line for line in POST.splitlines() if not line.startswith("▍")) * 2
        (finding,) = self._lint(whole)
        assert finding.level == "FAIL" and "拿掉一整句" in finding.message
        assert self._lint(whole, extra=(whole.replace("。", "。\n"),)) == []

    def test_one_sentence_per_paragraph_but_his_own_breaks_stay(self):
        def cards():
            return [
                SimpleNamespace(role="point", body="他先試試看。真的可以做！", bridge=None),
                SimpleNamespace(role="hook", body=None, bridge="做了三年。一起來聽。"),
            ]

        point, hook = cards()
        ig_cards_tools.split_paragraphs([point, hook], [])
        assert point.body == "他先試試看。\n真的可以做！"
        assert hook.bridge == "做了三年。一起來聽。"

        his = ["他先試試看。真的\n可以做！", "做了三年。\n一起來聽。"]
        point, hook = cards()
        ig_cards_tools.split_paragraphs([point, hook], his)
        assert [point.body, hook.bridge] == his

    def test_what_he_typed_on_the_review_page_counts_as_his(self):
        typed = "網站要做到幾個，他每個月都會算一次。"
        assert self._lint(typed, extra=(typed,)) == []
