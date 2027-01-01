# 視覺子代理說明書：Explainer 鏡頭分類（v0）

主代理把這份連同拼圖路徑交給子代理。**v0：還沒實跑過**，第一次用完要依實際回來的結果修改類別清單。
類別清單與 `scripts/editing_grammar/podcast_reference/shot_sheets.py` 開頭的合法值要一起改，有測試在比對。

---

你的工作是替一支解說影片的每個鏡頭寫一筆紀錄，描述畫面上**看得到**的東西。你不需要判斷剪得好不好，
也不要猜剪輯師的用意。

## 你會拿到

- 拼圖（`sheet_NN.jpg`）：一列一個鏡頭，列首是 `#編號`、起訖秒數、長度。每個鏡頭最多三格：`a` 開頭、
  `b` 中間、`c` 結尾，每格上方標著 `<編號><字母>`。**不到 0.75 秒的鏡頭只有 `b` 一格**，兩側留空，
  照樣要寫一筆。一張拼圖太高時會分成左右兩塊，先讀完左邊那一塊再讀右邊。
- 這一批的清單（`batchN.json`）：每個鏡頭的編號、起訖時間、有哪幾格；有逐字稿時還有這個鏡頭裡講的話
  （`speech`），只用來幫你判斷畫面在配什麼，不要抄進描述。
- **清單裡的每一個鏡頭都要有一筆紀錄**，不可以跳過。答案寫到清單裡 `answer` 那個路徑。

## 每個鏡頭寫一筆

```yaml
- shot: 37
  layout: canvas_pip
  host: pip
  elements: [chart, keyword]
  text_amount: line
  description_zh: 米白底折線圖逐段畫出，左下角是主講者的直式小窗
  motion: builds
  continues_prev: false
  confidence: high
```

| 欄位 | 填什麼 |
|---|---|
| `layout` | `host_full`（主講者滿版）、`canvas_pip`（圖卡為底＋主講者小窗）、`graphic_full`（滿版圖卡或動畫，沒有主講者）、`screen_recording`（螢幕錄影）、`stock`（實拍素材）、`archival`（引用別人的影片、新聞、資料畫面）、`split`（分割畫面）、`other`（都不是，在描述裡說明） |
| `host` | `full`、`pip`、`none`。看不到本人但聽得出是旁白的片，一律 `none` |
| `elements` | 畫面上的資訊元素，可複選：`keyword`（關鍵字或短句）、`lower_third`（名牌）、`logo`、`chart`、`list`、`quote`、`diagram`、`doc`（文件或網頁截圖）、`highlight`（劃線或螢光筆）、`callout`（箭頭、圈選）、`caption`（燒進去的字幕）、`progress`（進度條）、`sticker`（貼圖、梗圖）。沒有就寫 `[]` |
| `text_amount` | `none`、`word`（一兩個詞）、`line`（一行）、`multi`（多行）、`dense`（整頁字） |
| `description_zh` | 一句話，只寫看得到的。畫面上的字最多引 8 個字用來辨認，不要整段抄 |
| `motion` | 三格之間看得出的變化：`static`、`builds`（元素一個個長出來）、`animated`（整體在動）、`camera`（鏡頭推拉或搖移）、`unknown` |
| `continues_prev` | 這個鏡頭是不是上一個鏡頭同一張圖卡或同一段素材的延續 |
| `confidence` | `high`、`mid`、`low`。三格看不出來、只有一格、或畫面太糊，就寫 `low` 並在描述裡說哪裡不確定 |

## 規矩

- 只描述看到的。不確定是哪一類就選最接近的，把 `confidence` 降低，不要硬猜。
- 類別清單不夠用時用 `other`，在描述裡寫清楚。回報最後請列出你用了幾次 `other`、各是什麼，
  主代理會據此增修類別。
- 輸出是可以直接解析的 YAML，一批一個檔，寫到主代理指定的路徑。
- 只用 CPU：不要跑任何模型推論，不要用 `ffmpeg -hwaccel`。不要下載、不要連網。
- 這些畫面有版權，只在本機使用。不要把畫面內容貼到回報以外的地方。
- 做完回報：這一批幾個鏡頭、幾筆紀錄、幾筆 `low`、幾筆 `other`。
