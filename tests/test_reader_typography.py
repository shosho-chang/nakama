"""Reader typography controls (修修 2026-08-29).

字級 ± 與字體選擇活在 Reader 工具列。這裡鎖三件會靜默壞掉的事：
控制項存在、reader 模組帶得到 cache-busting 戳記、字體資產真的在 repo 裡。
（實際套用效果活在 foliate iframe，靠瀏覽器驗證，不在單元測試範圍。）
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from fastapi.templating import Jinja2Templates

_ROOT = Path(__file__).resolve().parent.parent
_TEMPLATES = Jinja2Templates(directory=str(_ROOT / "thousand_sunny" / "templates"))


def _render() -> str:
    book = SimpleNamespace(
        book_id="demo",
        title="測試書",
        author="作者",
        mode="monolingual-zh",
        book_version_hash="abc123",
        ingest_status="none",
    )
    tpl = _TEMPLATES.get_template("robin/book_reader.html")
    return tpl.render(book=book, asset_version="deadbeef")


class TestToolbarControls:
    def test_font_size_and_family_controls_render(self):
        body = _render()
        assert 'id="fontSmaller"' in body and 'id="fontLarger"' in body
        assert 'id="fontSizeLabel"' in body
        assert 'id="fontFamily"' in body
        assert 'class="reader-type"' in body

    def test_reader_module_is_cache_busted(self):
        """The reader module used to be linked bare, so a JS fix could sit behind a
        stale edge cache forever (same class of bug as bridge-weekly.js)."""
        body = _render()
        assert "/static/book_reader.js?v=deadbeef" in body


class TestAssetVersionCoversReaderFiles:
    """Cloudflare 在邊緣把 /static/* 快取 4 小時（以完整網址為鍵），所以 `?v=` 戳記
    必須涵蓋模板連結的**每一個**檔案，部署才看得到。

    2026-12-19：#1517 只改了 book_reader.js。閱讀頁由 routers/books.py 渲染，它的
    戳記只算 CSS，於是戳記沒變、部署後閱讀器還在載舊的 script。原本這個測試守的是
    routers/robin.py 的同名函式 —— 那個函式並不替閱讀頁蓋戳記，所以一直是綠的。"""

    _TEMPLATES_RENDERED_BY_BOOKS = ("book_reader.html", "books_library.html", "book_upload.html")

    def _linked_assets(self) -> dict[str, list[str]]:
        """{模板: [它連結的 /static/ 路徑（相對 static/，不含 query）]}"""
        import re

        out = {}
        for name in self._TEMPLATES_RENDERED_BY_BOOKS:
            text = (_ROOT / "thousand_sunny" / "templates" / "robin" / name).read_text(
                encoding="utf-8"
            )
            out[name] = re.findall(r'(?:href|src)="/static/([^"]+)"', text)
        return out

    def test_every_static_link_carries_the_version_stamp(self):
        for name, links in self._linked_assets().items():
            assert links, f"{name} 沒有任何 /static/ 連結？"
            for link in links:
                assert link.endswith("?v={{ asset_version }}"), f"{name}: {link} 沒有版本戳記"

    def test_every_linked_asset_moves_the_stamp_of_the_page_that_links_it(self):
        from thousand_sunny.routers.books import _shosho_asset_version

        static = _ROOT / "thousand_sunny" / "static"
        linked = {link.split("?")[0] for links in self._linked_assets().values() for link in links}
        assert "book_reader.js" in linked  # 這次出事的那個檔案
        before = _shosho_asset_version()
        for rel in sorted(linked):
            target = static / rel
            assert target.exists(), rel
            original = target.read_bytes()
            try:
                target.write_bytes(original + b"\n/* cache-bust probe */\n")
                assert _shosho_asset_version() != before, f"{rel} 不在 books.py 的戳記裡"
            finally:
                target.write_bytes(original)
        assert _shosho_asset_version() == before  # restored


class TestFontAssets:
    def test_line_seed_webfont_files_exist(self):
        """The reader injects @font-face for these into the chapter iframe — a missing
        file means the picker offers a font that silently falls back."""
        fonts = _ROOT / "thousand_sunny" / "static" / "shosho" / "fonts"
        for stem in ("LINESeedTW_Rg", "LINESeedTW_Bd"):
            assert (fonts / f"{stem}.woff2").exists()
            assert (fonts / f"{stem}.woff").exists()

    def test_injected_font_url_is_absolute(self):
        """Chapters live in blob: documents where a root-relative /static/... never
        resolves — the injected @font-face must carry location.origin."""
        js = (_ROOT / "thousand_sunny" / "static" / "book_reader.js").read_text(encoding="utf-8")
        assert "${location.origin}/static/shosho/fonts/" in js


class TestMobileReading:
    """修修 2026-08-29 手機閱讀：翻頁、精簡工具列（字級／目錄／明暗）、選取即標註。"""

    def test_mobile_only_keeps_three_controls(self):
        body = _render()
        # 手機隱藏的：首頁 / Ingest / 觀看筆記 / 反思 / 快捷鍵 / 刪除 / 字體選單
        hidden = ("back-inbox", "ingest-wrap", "commentsToggle", "kbdHelpBtn", "deleteBookBtn")
        for marker in hidden:
            idx = body.find(marker)
            assert idx != -1, marker
            # the desktop-only class must sit on the same tag as the marker
            tag_start = body.rfind("<", 0, idx)
            tag_end = body.find(">", idx)
            assert "desktop-only" in body[tag_start:tag_end], f"{marker} not desktop-only"
        # 保留的三項 + 返回書架
        assert 'id="fontSmaller"' in body and 'id="fontLarger"' in body
        assert 'id="tocToggle"' in body
        assert "desktop-only" not in body.split('id="tocToggle"')[0][-120:]
        assert "data-theme-toggle-slot" in body  # 明暗切換掛進工具列

    def test_mobile_css_hides_desktop_only_controls(self):
        css = (_ROOT / "thousand_sunny" / "static" / "shosho" / "book_reader.css").read_text(
            encoding="utf-8"
        )
        assert "@media (max-width: 768px)" in css
        assert ".desktop-only { display: none" in css

    def test_reader_paginates_on_mobile_too(self):
        """手機原本是 scrolled（捲動）；改為一律 paginated，單欄。"""
        js = (_ROOT / "thousand_sunny" / "static" / "book_reader.js").read_text(encoding="utf-8")
        assert "setAttribute('flow', 'scrolled')" not in js
        assert "setAttribute('flow', 'paginated')" in js

    def test_selection_popup_listens_to_selectionchange(self):
        """手機長按選字不會送 pointerup —— 少了 selectionchange 就永遠不跳標註選單。"""
        js = (_ROOT / "thousand_sunny" / "static" / "book_reader.js").read_text(encoding="utf-8")
        assert "addEventListener('selectionchange'" in js
        assert "pointercancel" in js  # 長按被選取 UI 接手時要解除 pointerDown


class TestTouchSelectionDock:
    """修修 2026-12-16 電子閱讀器：觸控選字時，原生選取工具列貼著選取範圍，會蓋住
    浮在同一處的 螢光／註解 選單 —— 觸控／手寫筆的選取改停靠在畫面下緣。"""

    def _css(self) -> str:
        return (_ROOT / "thousand_sunny" / "static" / "shosho" / "book_reader.css").read_text(
            encoding="utf-8"
        )

    def _js(self) -> str:
        return (_ROOT / "thousand_sunny" / "static" / "book_reader.js").read_text(encoding="utf-8")

    def test_docked_variant_is_pinned_to_the_bottom_edge(self):
        css = self._css()
        start = css.index("body.sho .ann-popup.is-docked {")
        rule = css[start : css.index("}", start)]
        assert "bottom: 0" in rule
        assert "left: 0" in rule and "right: 0" in rule
        assert "top: auto" in rule  # 不能留著浮動版的 top 座標

    def test_docking_follows_the_pointer_not_the_screen_width(self):
        """電子閱讀器／平板寬度落在桌機版面（> 768px）但輸入是手指 —— 以寬度判斷會漏掉。"""
        js = self._js()
        assert "function shouldDockPopup()" in js
        body = js[js.index("function shouldDockPopup()") : js.index("function showPopup(")]
        assert "selectionPointerType" in body
        assert "mobileMQ" not in body
        # 長按選字以 pointercancel 收尾，指標類型要在 pointerdown 就記下來
        assert "selectionPointerType = e.pointerType" in js

    def test_floating_coordinates_are_cleared_when_docked(self):
        """先用滑鼠選過（寫入 inline left/top）再用手指選，inline 座標會蓋過 CSS 的停靠。"""
        js = self._js()
        body = js[js.index("function showPopup(") : js.index("function getRendererSectionIndex(")]
        assert "classList.toggle('is-docked'" in body
        assert "popup.style.left = ''" in body and "popup.style.top = ''" in body


class TestReaderShellHeight:
    """工具列高度不固定（平板／電子閱讀器寬度會折行）—— shell 高度不能假設它是 56px。"""

    def test_shell_height_is_not_hardcoded_to_the_toolbar(self):
        css = (_ROOT / "thousand_sunny" / "static" / "shosho" / "book_reader.css").read_text(
            encoding="utf-8"
        )
        start = css.index("body.sho .reader-shell {")
        rule = css[start : css.index("}", start)]
        assert "100vh" not in rule  # 寫死 calc(100vh - 56px) 會讓最後一行被進度列裁掉
        assert "flex: 1 1 auto" in rule and "min-height: 0" in rule
        # 第一條 `body.sho { height: 100%; }` 只設高度；版面在帶 margin 的那一條
        body_start = css.index("body.sho {\n  margin: 0;")
        body_rule = css[body_start : css.index("}", body_start)]
        assert "display: flex" in body_rule and "flex-direction: column" in body_rule


class TestToolbarOverflowMenu:
    """修修 2026-12-17：工具列在平板／電子閱讀器寬度排不下 —— 常用的（字級／目錄／明暗）
    留在列上，其餘收進「更多」選單。"""

    COMPACT_RANGE = "(min-width: 769px) and (max-width: 1279px)"

    def _css(self) -> str:
        return (_ROOT / "thousand_sunny" / "static" / "shosho" / "book_reader.css").read_text(
            encoding="utf-8"
        )

    def _js(self) -> str:
        return (_ROOT / "thousand_sunny" / "static" / "book_reader.js").read_text(encoding="utf-8")

    @staticmethod
    def _tag_containing(body: str, marker: str) -> str:
        idx = body.find(marker)
        assert idx != -1, marker
        return body[body.rfind("<", 0, idx) : body.find(">", idx)]

    def test_secondary_controls_are_tagged_for_the_menu(self):
        body = _render()
        secondary = (
            "back-inbox",  # 首頁
            'id="ingestForm"',
            "/robin/literature/",  # 觀看筆記
            "type-font-row",  # 字體
            'id="commentsToggle"',  # 反思
            'id="kbdHelpBtn"',
            'id="deleteBookBtn"',
        )
        orders = []
        for marker in secondary:
            tag = self._tag_containing(body, marker)
            assert "data-overflow=" in tag, f"{marker} 沒有 data-overflow，窄寬度會留在列上"
            orders.append(tag.split('data-overflow="')[1].split('"')[0])
        assert len(set(orders)) == len(orders)  # 選單順序不重複
        # 首頁排在選單第一個（修修 2026-12-17 指定）；secondary[0] 就是首頁
        assert int(orders[0]) == min(int(o) for o in orders)

    def test_common_controls_stay_on_the_bar(self):
        body = _render()
        for marker in ('id="fontSmaller"', 'id="fontLarger"', 'id="tocToggle"'):
            assert "data-overflow" not in self._tag_containing(body, marker), marker
        assert "data-overflow" not in self._tag_containing(body, "data-theme-toggle-slot")

    def test_toggle_and_panel_render_closed(self):
        body = _render()
        toggle = self._tag_containing(body, 'id="moreToggle"')
        assert 'aria-expanded="false"' in toggle and 'aria-controls="readerMore"' in toggle
        assert "hidden" in self._tag_containing(body, 'id="readerMore"')

    def test_css_and_js_agree_on_the_compact_range(self):
        """CSS 決定「更多」按鈕何時出現，JS 決定項目何時搬進選單 —— 兩邊範圍不一致
        就會出現按鈕在、選單卻是空的（或反過來）。"""
        assert f"@media {self.COMPACT_RANGE}" in self._css()
        assert f"window.matchMedia('{self.COMPACT_RANGE}')" in self._js()

    def test_items_are_moved_not_cloned(self):
        """搬同一個節點才能保住 id 與事件處理；複製會讓 #commentsToggle 之類出現兩份。"""
        js = self._js()
        body = js[
            js.index("function syncOverflowMenu()") : js.index("if (moreToggle && morePanel)")
        ]
        assert "morePanel.appendChild(el)" in body
        assert "home.parentNode.insertBefore(el, home.nextSibling)" in body
        assert "cloneNode" not in js

    def test_toolbar_buttons_never_wrap_into_a_column(self):
        css = self._css()
        start = css.index("@media (min-width: 769px) {")
        block = css[start : css.index("\n}\n", start)]
        assert ".reader-bar .right { flex-shrink: 0; }" in block
        assert ".reader-bar .icon-btn { white-space: nowrap; }" in block


class TestTouchPageTurn:
    """修修 2026-12-17：邊緣點擊翻頁開給所有觸控裝置（原本只在 ≤768px），並修掉點擊位置
    拿去跟「整章排成一長條的 iframe 寬度」比的定位錯誤。"""

    def _js(self) -> str:
        return (_ROOT / "thousand_sunny" / "static" / "book_reader.js").read_text(encoding="utf-8")

    def _wire(self) -> str:
        js = self._js()
        return js[
            js.index("function _wireTouchPageTurn(") : js.index("function attachTouchPageTurn(")
        ]

    def test_edge_tap_is_not_gated_by_screen_width(self):
        """電子閱讀器／平板寬度落在桌機版面，但只有手指 —— 用寬度把關就點不動。"""
        js = self._js()
        assert "tracking && mobileMQ.matches" not in js
        wire = self._wire()
        tap_branch = wire[wire.index("// Edge tap") :]
        assert "mobileMQ" not in tap_branch
        # 滑動補強仍只在手機（>768px 交給 foliate 內建的滑動）
        assert "swipe && mobileMQ.matches" in wire

    def test_tap_position_is_measured_against_the_reading_area(self):
        """分頁模式下章節 iframe 的寬度是所有頁的總和；touch.clientX 是 iframe 內座標。
        直接拿它跟 iframe 寬度比，章節中段的頁面永遠點不到邊緣區。"""
        js = self._js()
        assert "doc.documentElement.clientWidth" not in js
        wire = self._wire()
        assert "view.getBoundingClientRect()" in wire
        attach = js[js.index("function attachTouchPageTurn(") :]
        assert (
            "frame.getBoundingClientRect().left"
            in attach[: attach.index("_wireTouchPageTurn(view")]
        )

    def test_reading_area_margins_are_wired_too(self):
        """較寬的螢幕上邊緣區幾乎整個落在內文欄兩側的留白，那裡不屬於章節 iframe。"""
        assert "_wireTouchPageTurn(view, {" in self._js()

    def test_left_edge_turns_forward_and_right_edge_turns_back(self):
        """修修 2026-12-28：左右對調 —— 點左側是下一頁、點右側是上一頁。用 next()/prev()
        而不是 goLeft()/goRight()，後兩者會照書的書寫方向換邊。"""
        wire = self._wire()
        tap_branch = wire[wire.index("// Edge tap") :]
        assert "x < area.width * _EDGE_ZONE ? 'next'" in tap_branch
        assert "x > area.width * (1 - _EDGE_ZONE) ? 'prev' : null" in tap_branch
        assert "view.goLeft()" not in tap_branch
        assert "view.goRight()" not in tap_branch
        # 滑動的方向不變：往左滑帶出下一頁
        swipe_branch = wire[: wire.index("// Edge tap")]
        assert "if (dx < 0) view.goRight(); else view.goLeft();" in swipe_branch

    def test_a_page_turning_tap_keeps_foliates_own_snap_out(self):
        """修修 2026-12-28：點擊跨章之後翻不動。foliate 自己的 touchend 會在下一個畫格
        snap()，在章節頭尾時它也去載相鄰的一章，跟我們的 next()/prev() 同時載就卡住。
        所以 touchend 在捕獲階段聽，確定要翻頁時才 stopPropagation（其餘交還 foliate）。"""
        wire = self._wire()
        assert "}, { passive: true, capture: true });" in wire
        tap_branch = wire[wire.index("// Edge tap") :]
        stop = tap_branch.index("e.stopPropagation();")
        # 只在確定翻頁之後才擋：遮罩、連結或標註、點中間都在它之前 return
        assert tap_branch.index("_readerOverlayOpen() || tapGuard(e, t)") < stop
        assert tap_branch.index("if (!turn) return;") < stop
        assert stop < tap_branch.index("view[turn]();")
        # 滑動不擋，照舊交給 foliate
        swipe_branch = wire[: wire.index("// Edge tap")]
        assert "stopPropagation" not in swipe_branch

    def test_tap_does_not_turn_the_page_under_an_overlay_or_on_a_highlight(self):
        wire = self._wire()
        tap_branch = wire[wire.index("// Edge tap") :]
        assert "_readerOverlayOpen()" in tap_branch
        js = self._js()
        attach = js[js.index("function attachTouchPageTurn(") : js.index("_wireTouchPageTurn(view")]
        assert "_tapHitsAnnotation(doc, t)" in attach


class TestColumnWidthFollowsFontSize:
    """修修 2026-12-18：內文欄寬上限跟著字級放寬。foliate 預設 720px 不隨字級變，字級 140%
    時在閱讀器上兩側留白各 15.6%、中文每行只剩 29 字；修修選定 140% 時內文欄約 750px
    （上限 811px）。"""

    def _js(self) -> str:
        return (_ROOT / "thousand_sunny" / "static" / "book_reader.js").read_text(encoding="utf-8")

    def _cap(self, pct: int) -> int:
        """照 JS 裡的常數重算 maxInlineSizeFor(pct)，常數改了這裡就會跟著變。"""
        import re

        js = self._js()
        base = int(re.search(r"const BASE_MAX_INLINE_PX = (\d+);", js).group(1))
        hi, lo, hi_pct, lo_pct = map(
            int,
            re.search(
                r"const MAX_INLINE_PX_PER_FONT_PCT = \((\d+) - (\d+)\) / \((\d+) - (\d+)\);", js
            ).groups(),
        )
        assert lo == base and lo_pct == 100
        # JS 的 Math.round 對正數 .5 進位；Python round 是四捨六入五成雙，自己算
        return int(base + max(0, pct - 100) * (hi - lo) / (hi_pct - lo_pct) + 0.5)

    def test_cap_anchors(self):
        assert self._cap(100) == 720  # 桌機預設畫面不變
        assert self._cap(140) == 811  # 968px 寬的閱讀器上內文欄 750px
        assert self._cap(200) > self._cap(140) > self._cap(110) > self._cap(100)

    def test_small_fonts_keep_the_default_cap(self):
        """字級 ≤100% 不縮欄寬 —— 靠 Math.max(0, …) 的下限。"""
        js = self._js()
        body = js[js.index("function maxInlineSizeFor(pct)") : js.index("function applyColumns()")]
        assert "Math.max(0, pct - 100)" in body
        assert self._cap(80) == self._cap(90) == 720

    def test_cap_is_applied_with_the_columns_and_on_font_change(self):
        js = self._js()
        apply_cols = js[js.index("function applyColumns()") : js.index("wideMQ.addEventListener")]
        assert (
            "setAttribute('max-inline-size', maxInlineSizeFor(readFontSize()) + 'px')" in apply_cols
        )
        step = js[js.index("function stepFontSize(delta)") : js.index("function buildFontPicker()")]
        assert "applyColumns()" in step  # 按 A＋／A− 要即時跟著變，不必重新整理


class TestLoginExpiryAndUnsavedWork:
    """修修 2026-12-19，階段一：閱讀頁會開很久（裝成獨立應用後更是），登入過期時要看得
    出來、回得來，而且不能丟資料。"""

    def _js(self) -> str:
        return (_ROOT / "thousand_sunny" / "static" / "book_reader.js").read_text(encoding="utf-8")

    def test_every_api_call_goes_through_the_auth_aware_fetch(self):
        """Cloudflare Access 過期時把 API 請求 302 到登入頁。只有 redirect: 'manual'
        才看得出那是轉址；漏掉一個呼叫，那條路就只會得到看不出原因的失敗。"""
        import re

        js = self._js()
        helper = js[js.index("async function apiFetch(") : js.index("// ── Typography prefs")]
        assert "redirect: 'manual'" in helper
        assert "opaqueredirect" in helper and "403" in helper
        bare = [m.start() for m in re.finditer(r"(?<![A-Za-z])fetch\(", js)]
        # 允許兩個：apiFetch 自己，以及離開頁面時的 keepalive PUT（那時已來不及處理結果）
        assert len(bare) == 2, f"有 {len(bare)} 個沒走 apiFetch 的 fetch()"
        assert "keepalive: true" in js[bare[1] : bare[1] + 200]

    def test_banner_and_relogin_button_render(self):
        body = _render()
        idx = body.index('id="authBanner"')
        opening_tag = body[body.rfind("<", 0, idx) : body.index(">", idx)]
        assert "hidden" in opening_tag
        banner = body[idx : body.index("</div>", idx)]
        assert 'id="authReloginBtn"' in banner
        assert "登入已過期" in banner

    def test_banner_does_not_resize_the_reading_area(self):
        """橫幅若佔版面，一出現閱讀區就變矮、整章重新分頁，讀到一半的字會跳走（實測
        同一個位置從第 3 頁變成第 2 頁）。它必須浮在 .reader-shell 裡。"""
        body = _render()
        shell = body[body.index('<div class="reader-shell">') : body.index("</foliate-view>")]
        assert 'id="authBanner"' in shell
        css = (_ROOT / "thousand_sunny" / "static" / "shosho" / "book_reader.css").read_text(
            encoding="utf-8"
        )
        start = css.index("body.sho .reader-auth-banner {")
        rule = css[start : css.index("}", start)]
        assert "position: absolute" in rule

    def test_failed_annotation_load_is_never_saved_over(self):
        """以前儲存是整份覆寫，載入失敗的空殼若照樣 POST，原有的標註會被洗掉。

        ADR-072 之後閱讀器只送逐筆的新增與修改（伺服器套在檔案當下的內容上），整份覆寫
        的呼叫整個拿掉了；載入失敗或離線時拿到的副本只用來顯示，連上網路時重抓。
        """
        js = self._js()
        fetch_fn = js[
            js.index("async function fetchAnnotations()") : js.index(
                "function renderConflictBanner"
            )
        ]
        assert "currentSet = emptyAnnotationSet();\n      return;" not in fetch_fn
        # 2026-12-20 離線閱讀：裝置上的副本可能是舊的，不算「已載入」；只有伺服器的回應才算。
        assert "annotationsLoaded = !annotationsFromDevice;" in fetch_fn
        assert "async function persistSet(" not in js
        assert "body: JSON.stringify(nextSet)" not in js

    def test_restore_prefers_the_newer_local_progress(self):
        """離開前最後幾次進度可能沒送達；伺服器有回應不代表它的位置比較新。"""
        js = self._js()
        fn = js[
            js.index("async function fetchProgress()") : js.index("async function restoreProgress(")
        ]
        assert "_localProgressIsNewer(cached, server) ? cached : server" in fn
        flush = js[
            js.index("async function flushProgress()") : js.index("function flushProgressSync()")
        ]
        failed = flush[flush.index("} else {") :]
        assert "writeProgressCache(payload)" in failed  # 存不進伺服器時，本機快照照寫

    def test_unsaved_dialog_text_is_stashed_and_restored(self):
        js = self._js()
        assert "function stashOpenDraft()" in js and "function restoreDraft()" in js
        relogin = js[js.index("authReloginBtn.addEventListener('click'") :]
        relogin = relogin[: relogin.index("});")]
        assert relogin.index("stashOpenDraft()") < relogin.index("location.reload()")
        assert "else stashOpenDraft();" in js  # 儲存失敗時也存一份
        boot = js[js.index("await fetchAnnotations();\n    renderConflictBanner();") :]
        assert "restoreDraft();" in boot
