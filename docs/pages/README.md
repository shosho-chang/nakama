# docs/pages — Bridge 上的文件頁

流程圖、架構圖、進度表這類**手工維護的文件**放在這裡。PR 只改這個資料夾時走 CI 快速通道
（`ci-skip.yml` 約 30 秒補上 `lint-and-test`，不跑 6 分鐘的完整 CI），合併後 `git pull` 就上線，
**不用重啟 Bridge**——每次請求都比對檔案修改時間，變了就重讀。

| 網址 | 內容檔 | 要登入 |
|---|---|---|
| `/progress` | `progress.html` | 是 |
| `/bridge/inventory` | `inventory.html` | 是 |
| `/architecture` | `architecture.html` | 是 |
| `/bridge/podcast-pipeline` | `podcast_pipeline.yaml`（內容）＋`podcast_pipeline.html`（頁框） | 是 |
| `/crew` | `crew.html` | 否（對外公開） |
| `/centaur_zettel` | `centaur_zettel.html` | 否（對外公開） |

## 哪些改動走快速通道

- **走快速通道**：只改 `docs/pages/` 底下的檔案——文字、表格、流程圖的節點與進度證據。
- **走完整 CI**：CSS／JS／圖片（在 `thousand_sunny/static/`）、路由與排版程式
  （`thousand_sunny/routers/`、`thousand_sunny/doc_pages.py`、`thousand_sunny/podcast_pipeline_map.py`）。
  這些是程式碼，合併後兩台 Bridge 都要重啟。

PR 同時改到兩邊就是一般 PR，照完整 CI 走。

## 改之前在本機跑一次

快速通道不跑測試。內容檔寫壞時頁面會回一頁「這頁的內容檔有錯」，說出是哪個檔、哪一行——
但最好在推上去之前就抓到：

```powershell
E:\nakama\.venv-v2\Scripts\python.exe -m pytest tests/thousand_sunny/test_doc_pages.py tests/thousand_sunny/test_podcast_pipeline_page.py tests/test_crew_router.py tests/test_centaur_zettel_router.py -q
```

改 `podcast_pipeline.yaml` 的流程圖時，另外開頁面看一次：框裡的字有沒有被擠成一字一行。
欄位寫法在那個檔的開頭註解。

## 合併之後

- 本機 Bridge（`127.0.0.1:8000`）：`git -C E:\nakama pull --ff-only`
- VPS：`ssh nakama-vps 'cd /home/nakama && ./scripts/deploy_vps.sh'`（它會判斷只有 docs 變動、不重啟）

Bridge 頁首不會跳「⚠ 需重啟」：`thousand_sunny/build_info.py` 把 `docs/*` 判定成不用重啟。

## 注意

- `progress.html`、`inventory.html`、`architecture.html`、`podcast_pipeline.html` 是 Jinja 模板，
  會 `{% include "_chassis_nav.html" %}`（共用導覽列，留在 `thousand_sunny/templates/bridge/`）。
  文字裡要放 `{{` 或 `{%` 時用 `{% raw %}…{% endraw %}` 包起來。
- `crew.html` 的 `__ASSET_VERSION__` 會在送出前換成 CSS 的雜湊，不要刪。
- `centaur_zettel.html` 是完全自足的單檔（樣式寫在頁內），不引用 `/static/`。
