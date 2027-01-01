"""social_lint.py — 社群貼文（FB／IG）機械檢查。

門檻來自 `data/brook/style-profiles-fable5/13-genre-social-post.md` 的實測數字，只有
字數與段數不照它：不設下限，上限放到容得下修修自己改完發出去的那幾篇（最長的是洪元建那篇）。
上限訂太緊，會逼寫稿的把事情中間那一步刪掉。
禁用詞黑名單直接 import 側寫自己的 `verify_quotes.ZEROS`，不在這裡重抄一份（抄了就會漂）。

這一層只擋機械可查的東西——版式、字數、禁用詞、markdown 殘留、引號有沒有回檔，
以及兩個看得出來的敘事訊號：全篇有沒有「我」、有沒有在重播對話。
「重點有沒有回答開頭那一題、原因有沒有講清楚」擋不了，那是 SKILL.md〈做法〉的事；
話是不是他說的，看 SKILL.md〈出處〉。機械層過關不等於文章可用。

用法：
    python social_lint.py <post.md> --platform fb --episode <episode> [--source <來源>] ...
    python social_lint.py <post.md> --platform ig  [--source ...]

`--source` 可以給不只一份：「」裡 8 個字以上的內容，要逐字出現在其中一份裡。
FB 貼文給逐字稿與 `final/description-full.txt`（片頭片尾不在逐字稿主體裡）。
`--episode` 給集數資料夾：查貼文有沒有請讀者留言關鍵字、有沒有跟別集撞到。
exit 0 = 無 FAIL（WARN 不影響 exit code）。
"""

from __future__ import annotations

import argparse
import importlib.util
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[4]))

from shared.comment_keyword import clashing_episode, comment_keyword  # noqa: E402
from shared.config import load_config  # noqa: E402

sys.stdout.reconfigure(encoding="utf-8")
sys.stderr.reconfigure(encoding="utf-8")

ZWSP = "​"
CJK = re.compile(r"[一-鿿]")

# --- 側寫實測值（13-genre-social-post.md）--------------------------------
CHARS_MAX = 1650  # 洪元建那篇他改完 1632 字（§7e 沒有小標的五篇最長 1326）
PARAS_MAX = 40  # 洪元建那篇他改完 39 段（§7a 沒有小標的五篇 19/22/24/29/30）
PARA_CHARS_MAX = 85  # §7a 單段上限
ONE_SENTENCE_RATIO = 0.60  # §7a 實測 73% 一段一句，留餘裕
EMOJI_ALLOWED = set("🤣😓☺️😂")  # §9.1 全語料三個，加上他在傑克飛那篇自己用的 😂
EMOJI_MAX_FB = 2  # 他在傑克飛那篇放了 2 個（§9.1 實測 0–1）
LINKS_MAX = 2  # §9.2 連結密度 0.4／篇 → 上限 2
IG_FOLD_CHARS = 125  # IG caption「⋯更多」截斷點

# --- 小標（2026-12-20 修修選定「▍」）------------------------------------------
# FB 不顯示粗體，小標只能靠「自己一段、前面一個符號」來認。五篇真貼文沒有小標，
# §7a 的段數量的是內文，所以小標不算進段數。
# 小標一句話講完一個重點，跟 Carousel 的 point headline 是同一個東西；
# 現有兩集 Carousel 的 point headline 是 14–21 個中文字，上限照它訂。
HEADING_MARK = "▍"
HEADING_CHARS_MAX = 22
HEADINGS_MAX = 6

# --- 人稱與敘事距離 ---------------------------------------------------------------
# 「我」只擋全篇一個都沒有（那是節目摘要）。密度不擋：修修 2026-12-20 定了貼文裡的「我」
# 只有開頭的關係與他問的問題，本來就比他的五篇真貼文（4.97–24.0／千字，裡面多半是他
# 自己的感想與課程推薦）少；拿真貼文的密度當下限，會催人把他的意見塞回去。
# 8 個中文字以上的「」：1 / 5 / 1 / 0 / 1。這個數包含書名與概念詞（機械層分不出來），
# 所以門檻放在真語料的最大值：只擋「引句串成摘要」。
LONG_QUOTES_MAX = 5
# 逐輪重播對話時會出現的句型：標出「現場誰接誰的話」。不是窮舉，只是粗訊號。
# 五篇真貼文 0 處；逐輪重播的那一版 4 處。
REPLAY_RE = re.compile(r"我當場|反問我|接了一句|[他她]接著說|我回[他她]|我就回|我就問")

# AI slop：cowork-outputs/ig-repurpose-skills/AI-SLOP-GOTCHAS.md（修修 2026-07-05）
SLOP_PATTERNS = [
    # ⚠️ 對比句降級為 WARN：gotcha 清單是 2026-07-05 從 IG 圖卡文案抓到的，但
    # 修修自己的 fb-interview-5 用過一次（「不是含金量而已，而是…」）。真語料
    # 打臉的規則不能當 FAIL——擋掉他自己的聲音比放過一次 slop 更糟。
    (r"不是[^，。！？]{1,20}[，、]\s*而是", "「不是 X，而是 Y」對比句（慎用）", "WARN"),
    (r"不是[^，。！？]{1,20}[，、]\s*是[^，。！？]", "「不是 X，是 Y」對比句", "WARN"),
    (r"發一次", "語意含糊的 AI 腔 → 改「發布一則內容」", "FAIL"),
    (r"自述", "第一人稱內容就是修修本人，不需要第三方標籤", "FAIL"),
]

_EMOJI_RE = re.compile("[\U0001f300-\U0001faff\U00002600-\U000027bf\U0001f900-\U0001f9ff⬀-⯿️]")


_PROFILE_REL = Path("data") / "brook" / "style-profiles-fable5" / "verify_quotes.py"


def _profile_roots() -> list[Path]:
    """側寫可能在哪。

    `data/*` 是 gitignored，所以 **sibling worktree 沒有這個目錄**——只看
    `parents[4]` 的話，在 worktree 裡跑 lint 會直接 SystemExit（實際踩到）。
    正本永遠在主 worktree，用 git 的 common dir 反推它在哪，不寫死路徑。
    """
    import subprocess

    here = Path(__file__).resolve()
    roots = [here.parents[4]]
    try:
        common = subprocess.run(
            ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
            cwd=here.parent,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        if common:
            roots.append(Path(common).parent)  # 主 worktree 根目錄
    except (OSError, subprocess.CalledProcessError):
        pass
    return roots


def _load_zeros() -> list[str]:
    """禁用詞黑名單 — 從側寫自己的驗證腳本 import，不重抄。"""
    tried = [r / _PROFILE_REL for r in _profile_roots()]
    vq = next((p for p in tried if p.exists()), None)
    if vq is None:
        raise SystemExit(
            "找不到風格側寫 verify_quotes.py，找過：\n  "
            + "\n  ".join(str(p) for p in tried)
            + "\n  social-post skill 依賴 fable5 側寫；側寫不在就不要硬寫（先補側寫）。"
        )
    spec = importlib.util.spec_from_file_location("_vq", vq)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return list(mod.ZEROS)


def _paragraphs(text: str) -> list[str]:
    """段落 = 非 U+200B 的實際內容行（§7a：段間用單獨一行 U+200B，不是空行）。"""
    return [ln.strip() for ln in text.splitlines() if ln.strip() and ln.strip() != ZWSP]


def _cjk_len(s: str) -> int:
    return len(CJK.findall(s))


def _norm(s: str) -> str:
    return re.sub(r"[\s，。？！、；：…「」『』（）()]", "", s)


def check(
    text: str, *, platform: str, source: str | Path | list[str] | None
) -> list[tuple[str, str]]:
    """回傳 [(level, message)]；level ∈ {FAIL, WARN}。"""
    out: list[tuple[str, str]] = []
    fail = lambda m: out.append(("FAIL", m))  # noqa: E731
    warn = lambda m: out.append(("WARN", m))  # noqa: E731

    blocks = _paragraphs(text)
    paras = [p for p in blocks if not p.startswith(HEADING_MARK)]
    chars = _cjk_len(text)

    # --- 篇幅與版式（§7a / §7e）---
    if platform == "fb":
        if chars > CHARS_MAX:
            fail(f"中文字數 {chars} 超過 {CHARS_MAX}")
        if len(paras) > PARAS_MAX:
            fail(f"段落數 {len(paras)} 超過 {PARAS_MAX}")
        if ZWSP not in text:
            fail("沒有用 U+200B 分段 — §7a：段間永遠不是空行，是單獨一行零寬空格")
        # 真正的空行 = 原文裡就是空的行。U+200B 那行**不算**空行，它是分段符——
        # 第一版先 replace 掉 ZWSP 再找空行，等於自己造出 false positive，
        # 拿修修 5 篇真貼文當 golden 一跑就 5 篇全紅。
        if any(ln.strip() == "" for ln in text.strip().splitlines()):
            fail("出現空行 — §7a 實測全 10 篇空行數 0（分段要用 U+200B 行）")

    # --- 小標：自己一段、以 ▍ 開頭、底下一定接內文 ---
    if platform == "fb":
        headings = [(i, p) for i, p in enumerate(blocks) if p.startswith(HEADING_MARK)]
        if len(headings) > HEADINGS_MAX:
            fail(f"小標 {len(headings)} 個超過 {HEADINGS_MAX} 個 — 小標太多，每段都變成條列")
        for i, h in headings:
            label = h[len(HEADING_MARK) :]
            if label != label.strip() or not label:
                fail(f"小標的 {HEADING_MARK} 後面直接接文字，不空格：{h[:20]}")
            if _cjk_len(label) > HEADING_CHARS_MAX:
                fail(f"小標超過 {HEADING_CHARS_MAX} 個中文字：{h[:30]}")
            if re.search(r"[。，；：]$", label.strip()):
                fail(f"小標結尾不加標點：{h[:30]}")
            nxt = blocks[i + 1] if i + 1 < len(blocks) else None
            if nxt is None or nxt.startswith(HEADING_MARK):
                fail(f"小標底下沒有內文：{h[:30]}")
        if any(HEADING_MARK in p for p in paras):
            fail(f"{HEADING_MARK} 只放在小標那一段的開頭，內文裡不用")

    long_paras = [p for p in paras if _cjk_len(p) > PARA_CHARS_MAX]
    if long_paras:
        fail(f"{len(long_paras)} 段超過 {PARA_CHARS_MAX} 字：{long_paras[0][:30]}…")

    with_sent = [p for p in paras if re.search(r"[。！？]", p)]
    if with_sent:
        one = sum(1 for p in with_sent if len(re.findall(r"[。！？]", p)) == 1)
        ratio = one / len(with_sent)
        if ratio < ONE_SENTENCE_RATIO:
            warn(f"一段一句比例 {ratio:.0%} 偏低（§7a 實測 73%）")

    # --- 覆寫後的禁令（§9.2）---
    for pat, why in (
        (r"\*\*", "粗體 ** — FB 不渲染 markdown（§9.2 實測 0 次）"),
        (r"^#{1,6} ", "markdown heading（§9.2 實測 0 次）"),
        (r"^> ", "blockquote 導言（§9.2 實測 0/5）"),
        (r"『.+?』", "『』金句 heading — 金句改放標題行的「」內（§9.2）"),
        (r"🧠", "🧠 品牌標記 — 本文類 df=0（§9.2）"),
    ):
        if re.search(pat, text, re.M):
            fail(why)

    if "；" in text:
        fail("出現分號 — §9.3 本文類密度 0.00，比全域更嚴")

    # --- emoji（§9.1）---
    emojis = _EMOJI_RE.findall(text)
    bad_emoji = [e for e in emojis if e not in EMOJI_ALLOWED and e != "️"]
    if bad_emoji:
        fail(f"用了白名單外的 emoji {set(bad_emoji)} — 他只用過 🤣😓☺️😂")
    real = [e for e in emojis if e in EMOJI_ALLOWED]
    if platform == "fb" and len(real) > EMOJI_MAX_FB:
        fail(f"emoji {len(real)} 個超過訪談宣傳配額 {EMOJI_MAX_FB}（§9.1 期望值 0.2／篇）")
    for p in paras:
        if _EMOJI_RE.match(p):
            fail(f"emoji 開頭違反位置鐵律（§9.1 零開頭）：{p[:20]}…")
        if p.strip() in EMOJI_ALLOWED:
            fail("emoji 單獨成段（§9.1 零單獨成段）")
    if re.search(f"[{''.join(EMOJI_ALLOWED)}]{{2,}}", text):
        fail("連續兩個 emoji（§9.1 零連續）")

    # --- 人稱與敘事距離（SKILL.md〈句子〉）---
    if platform == "fb" and chars:
        outside = re.sub(r"「[^」]*」", "", text)
        if not re.search(r"我(?!們)", outside):
            fail("全篇沒有單數「我」— FB 貼文是修修第一人稱寫的，不是節目摘要")
        replays = REPLAY_RE.findall(text)
        if replays:
            warn(
                f"對話轉播 {len(replays)} 處（{'、'.join(sorted(set(replays)))}）— "
                "貼文是訪談之後退一步寫的，來賓的話用轉述，不重播現場對話"
            )
        long_quotes = [q for q in re.findall(r"「([^」]+)」", text) if _cjk_len(q) >= 8]
        if len(long_quotes) > LONG_QUOTES_MAX:
            warn(
                f"8 字以上的「」有 {len(long_quotes)} 個（真貼文最多 {LONG_QUOTES_MAX}）— "
                "引句串起來就是逐字稿摘要"
            )

    # --- 禁用詞與 AI slop ---
    for w in _load_zeros():
        if w in text:
            fail(f"禁用詞「{w}」— 32 篇語料 df=0（20-negative §1）")
    for pat, why, level in SLOP_PATTERNS:
        m = re.search(pat, text)
        if m:
            (fail if level == "FAIL" else warn)(f"AI slop：{why} — 「{m.group(0)[:24]}」")
    if re.search(r"[一-鿿]*[这为个说么会来对时国还没样种进]", text):
        simplified = set(re.findall(r"[这为个说么会来对时国还没样种进]", text))
        fail(f"簡體字 {simplified}（20-negative §2.8）")

    # --- 連結與 hashtag ---
    links = re.findall(r"https?://\S+", text)
    if len(links) > LINKS_MAX:
        fail(f"連結 {len(links)} 條超過上限 {LINKS_MAX}（§9.2 實測 0.4／篇）")
    tags = re.findall(r"#\S+", text)
    if platform == "fb" and tags:
        fail(f"FB 不用 hashtag（§9.2）：{tags[:3]}")
    if platform == "ig" and not tags:
        warn("IG 沒有 hashtag")

    # --- IG 截斷點 ---
    if platform == "ig":
        head = text[:IG_FOLD_CHARS]
        if not re.search(r"[0-9０-９]|[A-Za-z]{2,}|「", head):
            warn(
                f"IG 前 {IG_FOLD_CHARS} 字沒有具體錨點（數字／專名／引號金句）— "
                "讀者在這裡就決定要不要展開"
            )
        if "http" in head:
            warn("IG 前段放網址沒有意義（caption 連結不可點）")

    # --- 佔位符 ---
    holes = re.findall(r"【[^】]*】|EP\?\?", text)
    if holes:
        warn(f"{len(holes)} 個佔位符待填：{holes[:3]}")

    # --- 引號逐字回檔 ---
    if source:
        paths = [source] if isinstance(source, (str, Path)) else list(source)
        src = _norm("\n".join(Path(p).read_text(encoding="utf-8") for p in paths))
        for q in re.findall(r"「([^」]{8,})」", text):
            if _norm(q) not in src:
                fail(f"引號內容不在來源裡（誠信紅線 20-negative §4）：「{q[:28]}…」")
    return out


def check_keyword(text: str, episode: Path) -> list[tuple[str, str]]:
    """結尾請讀者留言的關鍵字：要有，而且不能跟別集撞到（SKILL.md〈格式〉）。"""
    keyword = comment_keyword(text)
    if not keyword:
        return [("FAIL", "結尾沒有請讀者留言關鍵字：「…在底下留言「○○」，我把連結傳給你。」")]
    load_config()  # 集數磁碟設在 .env，別的磁碟上的集數也要比
    clash = clashing_episode(keyword, episode)
    if clash:
        return [
            ("FAIL", f"關鍵字「{keyword}」跟 {clash[0]} 的「{clash[1]}」撞到，讀者會收到別集的連結")
        ]
    return []


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="社群貼文機械檢查")
    ap.add_argument("post", help="貼文檔（純文字／md）")
    ap.add_argument("--platform", choices=("fb", "ig"), required=True)
    ap.add_argument(
        "--source",
        action="append",
        default=None,
        help="引號回檔用的來源檔（逐字稿、節目敘述），可重複給",
    )
    ap.add_argument("--episode", type=Path, default=None, help="集數資料夾，查留言關鍵字用")
    args = ap.parse_args(argv)

    text = Path(args.post).read_text(encoding="utf-8")
    results = check(text, platform=args.platform, source=args.source)
    if args.episode:
        results += check_keyword(text, args.episode)
    fails = [m for lv, m in results if lv == "FAIL"]
    for lv, m in results:
        print(f"[{lv}] {m}")
    blocks = _paragraphs(text)
    headings = sum(1 for b in blocks if b.startswith(HEADING_MARK))
    shape = f"段落 {len(blocks) - headings}" + (f"、小標 {headings}" if headings else "")
    print(
        f"\n{'❌' if fails else '✅'} {args.platform.upper()}："
        f"{len(fails)} FAIL / {len(results) - len(fails)} WARN"
        f"（中文字 {_cjk_len(text)}、{shape}）"
    )
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
