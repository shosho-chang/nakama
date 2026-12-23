"""Bridge 上的「文件頁」：內容在 ``docs/pages/``，改了不用跑完整 CI、也不用重啟。

六頁的內容都是手工維護的文件（流程圖、架構圖、進度表、能力清單、對外介紹）：
``/progress``、``/bridge/inventory``、``/architecture``、``/bridge/podcast-pipeline``、
``/crew``、``/centaur_zettel``。修修 2026-12-04：改這類文件不該等完整 CI 再重啟兩台 Bridge。

放在 ``docs/`` 底下換到兩件事：

1. PR 只改 ``docs/`` 時，``ci.yml`` 被 paths-ignore 跳過，由 ``ci-skip.yml`` 補上
   ``lint-and-test`` 的通過狀態——約 30 秒，不是 6 分鐘。
2. 每次請求都比對檔案修改時間：``git pull`` 之後下一次打開就是新內容。
   ``build_info`` 也把 ``docs/*`` 判定成「不用重啟」，不會跳「⚠ 需重啟」。

代價是快速通道不跑測試，所以內容檔寫壞時要回一頁講清楚是哪個檔、哪裡錯，
而不是只丟一個 500。改之前在本機跑的那一條測試寫在 ``docs/pages/README.md``。

CSS、JS、圖片仍在 ``thousand_sunny/static/``：那是版面，照一般程式碼走完整 CI。
"""

from __future__ import annotations

import html
import threading
from collections.abc import Iterable
from pathlib import Path

from fastapi import Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from jinja2 import TemplateError, TemplateSyntaxError

DOC_PAGES_DIR = Path(__file__).resolve().parent.parent / "docs" / "pages"
_TEMPLATE_DIR = Path(__file__).resolve().parent / "templates" / "bridge"

# docs/pages 先找；_chassis_nav.html 這類共用片段留在 templates/bridge。
# Jinja 的 auto_reload 預設開著：每次取模板都比對修改時間，檔案變了就重新編譯。
templates = Jinja2Templates(directory=[DOC_PAGES_DIR, _TEMPLATE_DIR])

_lock = threading.Lock()
_text_cache: dict[Path, tuple[tuple[int, int], str]] = {}


def render(request: Request, name: str, context: dict) -> HTMLResponse:
    """渲染 ``docs/pages/<name>``；模板寫壞時回錯誤頁，不回裸 500。"""
    try:
        return templates.TemplateResponse(request, name, context)
    except TemplateSyntaxError as exc:
        where = f"第 {exc.lineno} 行：" if exc.lineno else ""
        return error_response(name, f"{where}{exc.message}")
    except TemplateError as exc:
        return error_response(name, str(exc))


def error_response(name: str, detail: str) -> HTMLResponse:
    """內容檔讀不了或格式錯：說清楚是哪個檔、錯在哪、怎麼恢復。"""
    body = (
        '<!DOCTYPE html><html lang="zh-Hant"><head><meta charset="UTF-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<meta name="robots" content="noindex, nofollow"><title>內容檔有錯 · Bridge</title>'
        '<link rel="stylesheet" href="/static/shosho/tokens.css"></head>'
        '<body class="sho"><main style="max-width:46rem;margin:0 auto;'
        'padding:var(--sho-s-7) max(16px,env(safe-area-inset-left,0px))">'
        "<h1>這頁的內容檔有錯</h1>"
        f"<p><code>docs/pages/{html.escape(name)}</code></p>"
        f"<p>{html.escape(detail)}</p>"
        "<p>修好之後 git pull，下一次打開就會恢復，不用重啟。</p>"
        "</main></body></html>"
    )
    return HTMLResponse(body, status_code=500)


def _stamp(path: Path) -> tuple[int, int]:
    st = path.stat()
    return (st.st_mtime_ns, st.st_size)


def read_text(path: Path) -> str:
    """讀文字檔，依修改時間＋大小快取：檔案沒變就不重讀，變了下一次請求就拿到新的。"""
    stamp = _stamp(path)
    with _lock:
        hit = _text_cache.get(path)
        if hit and hit[0] == stamp:
            return hit[1]
    text = path.read_text(encoding="utf-8")
    with _lock:
        _text_cache[path] = (stamp, text)
    return text


def signature(paths: Iterable[Path]) -> tuple[tuple[int, int], ...]:
    """一組檔案的修改時間＋大小；任何一個變了，簽章就變。"""
    return tuple(_stamp(p) for p in paths)
