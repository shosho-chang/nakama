from shared.title_shape import full_title_problems, headline

# 修修實際上架的完整節目標題（2026-12-04 從頻道讀）——規則不可以擋掉他自己的定稿。
_UPLOADED = [
    "AI 時代除了工作，你還得有一個「人生 project」，才能開心賺大錢 ft. 科技旅人毛巾",
    "自廢九成武功！心臟外科主任為什麼放下手術刀去學佛？ ft. 楊智鈞醫師",
    "「我不要一個下午把一千萬花掉」12/12 零贊助的凱道看書活動 ft. 李惠貞",
    "焦慮像丟球，總是傳到最會接的那個人 ft. 周慕姿",
    "3 天賣出 3000 個創始會員進帳兩千萬，他第一個念頭是「死了」，然後馬上停賣",
    "知道該做長期的事，為什麼撐不過三天？腦科學家：你的大腦已經被餵成只吃短的 ft. 謝伯讓",
    "連 7 歲小孩都聽膩 AI 編的故事，你還叫它幫你寫文章？ft. 洪靜教授",
]


def test_every_uploaded_title_passes():
    for title in _UPLOADED:
        assert full_title_problems(title) == [], title


def test_headline_drops_the_guest_credit():
    head = "焦慮像丟球，總是傳到最會接的那個人"
    assert headline(f"{head} ft. 周慕姿") == head
    assert headline("你還叫它幫你寫文章？ft. 洪靜教授") == "你還叫它幫你寫文章？"


def test_flags_overlong_and_quote_stacking():
    long_head = "四十萬訂閱的 YouTuber 推掉所有業配之後改做一對一顧問，一次收兩千到三千美金還在漲"
    assert any("字" in p for p in full_title_problems(long_head + " ft. 毛巾"))
    assert any("「」" in p for p in full_title_problems("「我不行」她說「我要」 ft. 毛巾"))
