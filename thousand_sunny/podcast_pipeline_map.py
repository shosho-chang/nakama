# ruff: noqa: E501
# 內容檔：中文節點與證據字串硬斷行只會更難維護（同 style_lint.py 的理由）。
"""Podcast pipeline 全流程圖＋開發進度（`/bridge/podcast-pipeline` 的內容）。

跟 `/progress`、`/bridge/inventory` 同一個精神：內容手工維護、進 git 當唯一來源，
不接 DB。流程圖是 UML 活動圖（黑色粗條＝分頭平行／收回、菱形＝停點），版面在這裡
算好、輸出成 inline SVG，所以改流程只要改 ``PHASES``，改進度只要改 ``PROGRESS``。

流程依據：``.claude/skills/podcast-pipeline/SKILL.md``（S0–S11、S8F 派工圖）與各
production skill；進度依據寫在每一條的 ``evidence``。
"""

from __future__ import annotations

import html
import re
from functools import lru_cache

AS_OF = "2026-12-04"

# ───────────────────────── 流程（UML 活動圖） ─────────────────────────
# 每一列是一個節點 dict：
#   t   標題（必填）          s   程式／skill 名（mono 小字）
#   k   step | res（碰 Resolve，一次一支）| hum（修修動手）| gate（停點）
#   lane 分支第一格的眉標      st／sc  狀態小字與色（w＝程式有、沒真的跑過；r＝沒有程式；m＝灰）
# {"par": True, "branches": [...]} 是主軸上的分頭平行；branch 可設 dashed、join=False、
#   weight（寬度比例，預設 1）。
# {"sub": True, "items": [...]} 是分支裡的小平行；item 可以是字串或節點 dict。

START_LABEL = "修修請 Nami 排訪談錄音"

PHASES = [
    (
        "錄音前",
        "排錄音",
        "Nami 一次建好專案與任務",
        [
            {
                "t": "建【Pod】來賓專案＋三個樣板任務：訪綱撰寫／節目錄製／後製與上架",
                "s": "Nami schedule_podcast_recording",
                "st": "沒真的跑過：12/04 才合併（#1462）",
                "sc": "w",
            },
            {"t": "錄音：Live-Mix＋兩支 Combo", "k": "hum"},
        ],
    ),
    (
        "S0–S6",
        "字幕定版",
        "全自動，沒有人工停點",
        [
            {"t": "S0 素材檢查：三軌解碼、時鐘、hash", "s": "ffprobe"},
            {"t": "S1 參考資料封存（訪綱、前期報告）"},
            {"t": "S2 音量正規化 → normalized.wav", "s": "run_audio_prep.py（Auphonic）"},
            {"t": "S3 Memo large-v2 辨識", "s": "run-memo-bundled"},
            {
                "par": True,
                "label": "平行 ×2・互不讀對方",
                "colw": 160,
                "gap": 24,
                "jlabel": "accept-recognition",
                "branches": [{"items": [{"t": "辨識審查 A"}]}, {"items": [{"t": "辨識審查 B"}]}],
            },
            {
                "par": True,
                "label": "平行 ×2",
                "colw": 160,
                "gap": 24,
                "jlabel": "accept-cues",
                "branches": [{"items": [{"t": "句段審查 A"}]}, {"items": [{"t": "句段審查 B"}]}],
            },
            {
                "par": True,
                "label": "平行 ×2・S4 全文校對",
                "colw": 160,
                "gap": 24,
                "jlabel": "merge-official",
                "branches": [{"items": [{"t": "校對 A"}]}, {"items": [{"t": "校對 B"}]}],
            },
            {"t": "仲裁 C（第三個 worker）"},
            {
                "t": "S5 待確認句聽音：Faster-Whisper → Qwen3-ASR（依序）→ 換字／標待確認／保留",
                "s": "run-major-asr・build-audio-decisions",
            },
            {"t": "Reader C 聽讀判斷（v3）"},
            {
                "t": "S6 字幕定版：release.srt＋STAGE5-HANDOFF",
                "s": "podcast_subtitle_release.py finalize",
            },
        ],
    ),
    (
        "S7–S7E",
        "完整節目",
        "修修剪正片；片頭片尾也可交給 agent",
        [
            {
                "t": "S7 建專案：主影片＋字幕軌＋「字幕待確認」marker",
                "s": "build_resolve_project.py",
                "k": "res",
            },
            {"t": "看完整版、處理待確認 marker", "k": "hum"},
            {"t": "Intro／Outro 講稿草稿（修修開口才寫）", "s": "references/intro-outro-draft.md"},
            {"t": "錄 Intro／Outro", "k": "hum"},
            {
                "t": "剪片頭片尾、配音樂，接到正片前後（修修丟 raw 時由 agent 做）",
                "s": "claps.py 挑拍手・另存「含片頭片尾」timeline",
                "k": "res",
                "st": "片頭音樂的淡出點仍由修修手拉",
                "sc": "m",
            },
            {"t": "S7E 片頭片尾字幕上 ST1", "s": "resolve_subtitle_rebuild.py", "k": "res"},
            {"t": "長句切分、補書名號", "s": "rebuild --split-file", "k": "res"},
            {"t": "剪完整節目（咳嗽、卡頓、不要的段落）", "k": "hum"},
            {
                "t": "Editorial Master 核准：修修說「定稿了」",
                "s": "seal → verify --live",
                "k": "gate",
            },
        ],
    ),
    (
        "S7P＋S8",
        "定稿後派工",
        "一句「定稿了」就開工",
        [
            {"t": "派工盤點（唯讀）", "s": "episode_fanout_status.py"},
            {
                "par": True,
                "label": "平行 ×3 條線・封存後同一輪開工，不問",
                "branches": [
                    {
                        "weight": 2,
                        "items": [
                            {
                                "sub": True,
                                "label": "完整版第一批・podcast 平台要的三樣",
                                "items": [
                                    {"t": "MP3", "s": "從 master.mp4 直接抽"},
                                    {"t": "節目敘述", "s": "Intro 講稿＋章節＋固定段"},
                                    {
                                        "t": "標題",
                                        "s": "title-brainstorm --cut-id full → emit",
                                    },
                                ],
                            },
                            {
                                "sub": True,
                                "label": "第二批・平行 ×3",
                                "items": [
                                    {
                                        "t": "上架 Podcast 平台",
                                        "s": "Apple／Spotify",
                                        "k": "hum",
                                        "st": "沒有程式",
                                        "sc": "r",
                                    },
                                    {
                                        "t": "上傳版 mp4＋CC srt、登錄 draft Release",
                                        "s": "publish_prep.py --cut full",
                                        "k": "res",
                                    },
                                    {
                                        "t": "去背抽格 → 封面 3 張",
                                        "s": "thumbnail-brainstorm（吃已寫入的標題）",
                                    },
                                ],
                            },
                            {
                                "t": "Packaging gate（發布前要核，不擋選段）",
                                "s": "/bridge/packaging",
                                "k": "gate",
                            },
                        ],
                    },
                    {
                        "weight": 1.15,  # 盲審 ×4 的名字要擠得下
                        "items": [
                            {"t": "開採輸入", "s": "--mining-input", "lane": "選段 S8"},
                            {
                                "sub": True,
                                "label": "miner ×3",
                                "items": ["story", "punch", "value"],
                            },
                            {"t": "合併候選", "s": "--merge-miners"},
                            {
                                "sub": True,
                                "label": "盲審 ×4",
                                "items": ["阿哲", "凱文", "淑芬", "Renee"],
                            },
                            {"t": "長＋短 shortlist → Vault 選段報告", "s": "run_cut_shortlist.py"},
                        ],
                    },
                    {
                        "dashed": True,
                        "join": False,
                        "weight": 0.85,
                        "items": [
                            {
                                "t": "人讀逐字稿（圖卡也只吃這份）",
                                "s": "run_transcript_prose.py",
                                "lane": "社群文字線",
                            },
                            {"t": "社群企劃三輪討論", "s": "/social-brief", "k": "hum"},
                            {
                                "t": "FB 宣傳貼文 → fb.md",
                                "s": "/social-post",
                                "st": "沒接進派工：盤點清單沒有這條線",
                                "sc": "m",
                            },
                        ],
                    },
                ],
            },
            {
                "t": "停點 1：挑選段（長短各幾支都行）",
                "s": "run_cut_shortlist.py --pick",
                "k": "gate",
            },
        ],
    ),
    (
        "S9",
        "精華製作",
        "準備平行，上 Resolve 一次一支",
        [
            {"t": "邊界打磨", "s": "run_line_polish.py"},
            {
                "t": "物化 timeline（長 16:9、短 9:16）",
                "s": "run_highlight_cut.py --materialize",
                "k": "res",
            },
            {
                "par": True,
                "label": "平行 ×3 線・每支 cut 一個 subagent",
                "branches": [
                    {
                        "items": [
                            {
                                "t": "緊湊化",
                                "s": "run_short_tighten.py",
                                "k": "res",
                                "lane": "長片 ×N・8–12 分",
                            },
                            {"sub": True, "label": "名牌 ×2", "items": ["worker A", "worker B"]},
                            {"t": "機位導播", "s": "run_short_director.py", "k": "res"},
                            {"t": "ADR-066 登錄", "s": "run_finished_cut_production.py"},
                            {"t": "Director → DP"},
                            {"t": "建置 → 視覺審查（逐格看）"},
                            {"t": "物化 preview.mp4", "k": "res"},
                            {
                                "t": "音效 → QC 包（不配 BGM）",
                                "s": "run_short_sfx.py・run_short_review.py",
                                "k": "res",
                            },
                        ]
                    },
                    {
                        "items": [
                            {
                                "t": "緊湊化",
                                "s": "run_short_tighten.py",
                                "k": "res",
                                "lane": "短片 ×N・60–120 秒",
                            },
                            {
                                "t": "導播（重跑會洗掉上層軌）",
                                "s": "run_shortform_director.py",
                                "k": "res",
                            },
                            {"t": "字卡企劃 → 字卡", "s": "author_shortform_titles.py"},
                            {
                                "t": "素材：直式 B-roll＋開場 LOGO",
                                "s": "shortform-director → shortform-dp",
                            },
                            {
                                "t": "音效 → 音樂",
                                "s": "run_short_sfx.py・run_short_bgm.py",
                                "k": "res",
                            },
                            {"t": "自檢 loop", "s": "run_short_review.py", "k": "res"},
                        ]
                    },
                    {
                        "items": [
                            {"t": "Copy Spec（吃人讀逐字稿＋去背圖）", "lane": "社群圖卡"},
                            {
                                "sub": True,
                                "label": "盲審 ×3",
                                "items": ["IG 受眾", "單集編輯", "證據"],
                            },
                            {"t": "render 1080×1080", "s": "run_podcast_carousel.py"},
                            {"t": "Review Gate（核准≠發布）", "s": "/bridge/ig-cards", "k": "gate"},
                        ]
                    },
                ],
            },
            {"t": "停點 2：在 Resolve 看每一支，口頭講要改什麼", "k": "gate"},
            {"t": "說第二次「定稿」＝出成品", "k": "hum"},
        ],
    ),
    (
        "S10",
        "成品與包裝",
        "標題平行想，寫檔一支一支",
        [
            {
                "t": "成品 render＋登錄（每支精華）",
                "s": "publish_prep.py --cut <每一支>",
                "k": "res",
            },
            {
                "par": True,
                "label": "平行 ×2",
                "branches": [
                    {
                        "items": [
                            {
                                "t": "長片標題",
                                "s": "title-brainstorm（5 步・主張優先）",
                                "lane": "長片",
                            },
                            {"sub": True, "label": "×N", "items": ["長片 1", "長片 2", "…"]},
                            {"t": "寫入 packages.json（一支一支）", "s": "emit_packages"},
                            {"t": "封面（一支一支）", "s": "thumbnail-brainstorm"},
                        ]
                    },
                    {
                        "items": [
                            {"t": "標題 1 條（LLM 直出）", "lane": "短片"},
                            {"t": "不做封面"},
                        ]
                    },
                ],
            },
            {"t": "停點 3：包裝審查", "s": "/bridge/packaging", "k": "gate"},
            {
                "t": "章節＋描述（每支精華；完整版在封存後就寫好）",
                "s": "author_chapters.py・publish_description.py",
            },
        ],
    ),
    (
        "S11",
        "發布",
        "四個通路各走各的",
        [
            {
                "par": True,
                "label": "平行 ×4・共用一個發布時間（Campaign Anchor）",
                "branches": [
                    {
                        "items": [
                            {"t": "明確核准上傳", "k": "gate", "lane": "YouTube 完整版＋長片"},
                            {"t": "上傳：影片、縮圖、zh-TW CC", "s": "publish_upload.py"},
                            {"t": "對帳回寫", "s": "youtube_publish_reconcile.py"},
                        ]
                    },
                    {
                        "items": [
                            {
                                "t": "排定時間並核准",
                                "s": "Campaign Anchor",
                                "k": "gate",
                                "lane": "短片 YT＋IG＋FB",
                            },
                            {"sub": True, "label": "原生排程", "items": ["YouTube", "FB Reels"]},
                            {"t": "IG Reels 到點投遞", "s": "publish_due.py"},
                            {
                                "t": "確認公開",
                                "s": "publish_reconcile.py",
                                "st": "沒真的跑過：自家短片還沒發，只實測過合作夥伴短片",
                                "sc": "w",
                            },
                        ]
                    },
                    {
                        "items": [
                            {"t": "發布頁：caption、選平台", "lane": "社群圖卡"},
                            {"t": "發布工作單", "s": "podcast_carousel_publish_job.py"},
                            {
                                "sub": True,
                                "label": "平台",
                                "items": ["IG＋FB 粉專 Meta API", "YouTube 社群 手動"],
                            },
                            {
                                "t": "發布完成",
                                "s": "publish_dispatch.py",
                                "st": "沒真的跑過：兩集圖卡都沒核准、沒發布",
                                "sc": "w",
                            },
                        ]
                    },
                    {
                        "items": [
                            {
                                "t": "人工貼文",
                                "k": "hum",
                                "lane": "FB 宣傳貼文",
                                "st": "沒有程式：沒有程式讀 fb.md",
                                "sc": "r",
                            },
                        ]
                    },
                ],
            },
        ],
    ),
]

# ───────────────────────── 開發進度 ─────────────────────────
# 三類：live（上線、持續使用）／rough（做了、還沒跑順）／planned（計劃中、還沒做）。
# 每條 evidence 都要能回溯到實際檔案、state.db 或 PR——沒有證據的不要寫進來。

PROGRESS: list[dict] = [
    {
        "key": "live",
        "label": "上線、持續使用中",
        "marker": "ship",
        "glyph": "✓",
        "note": "每一集都跑、不用每次救火。證據是 G:\\footages 各集資料夾的產出檔與本機 state.db。",
        "items": [
            {
                "stage": "S0–S6",
                "name": "字幕定版：Auphonic → Memo → 雙審 → finalize",
                "evidence": "9 月起每集都跑，8 集的 release 都是 complete，最近一集 12/04 毛巾。校對品質另列在下一類。",
            },
            {
                "stage": "S7–S7E",
                "name": "建 Resolve 專案、Intro／Outro 字幕上軌、切長句",
                "evidence": "intro-outro 7 集都有（10/02 李海碩 → 12/04 毛巾）；切長句在 #1387 之後，何翩翩、楊智鈞、毛巾都有跑。",
            },
            {
                "stage": "S7",
                "name": "Editorial Master 定稿封存",
                "evidence": "8 集都封存（9/11 呂冠緯 → 12/04 毛巾）。兩次「只有聲音的 master」已在 #1347、#1387 修掉，之後 3 集沒再發生。",
            },
            {
                "stage": "S7P",
                "name": "完整版上傳包：final 三個檔＋登錄 Release",
                "evidence": "10/26 起 6 集都登錄了 Release（周慕姿 → 毛巾）。",
            },
            {
                "stage": "S7P",
                "name": "Packaging gate（/bridge/packaging）",
                "evidence": "修修每集在上面存封面配方、改標題（程世嘉、李惠貞、毛巾 run_log）。",
            },
            {
                "stage": "S8",
                "name": "選段開採：miner ×3、盲審 ×4、選段報告",
                "evidence": "8 集都跑完，Vault 都有選段報告（9/11 呂冠緯 → 12/04 毛巾）。",
            },
        ],
    },
    {
        "key": "rough",
        "label": "做了，還沒跑順",
        "marker": "flight",
        "glyph": "◐",
        "note": "程式都在，但四種情況之一：每集都跑但每次要手動繞路、真實集數停在半路、只跑過一兩次，或剛合併還沒在真的一集用過。",
        "items": [
            {
                "stage": "錄音前",
                "name": "Nami 排錄音時建【Pod】專案＋三個樣板任務",
                "evidence": "12/04 合併（#1462）；VPS gateway log 當天 13:00 之後沒有呼叫紀錄，還沒排過下一場錄音。",
            },
            {
                "stage": "S4–S5",
                "name": "字幕校對品質：雙審漏抓、聽音裁決",
                "evidence": "Manny 那集修修親手改 98 句，43 句兩份審查都沒抓到；聽音裁決 8 集 88 句高風險修正 0 句被採用，12/04 #1460 改成 v2 後，毛巾第一次改了 3 句；Reader C 聽讀今天才加入，還沒跑過整集。",
            },
            {
                "stage": "S7",
                "name": "Intro／Outro 講稿草稿",
                "evidence": "11/25 寫過一批三集初稿；寫法 12/04 才定成規則（#1461），還沒照新規則跑過。",
            },
            {
                "stage": "S7E",
                "name": "片頭片尾剪輯與配樂（agent 接手）",
                "evidence": "12/04 毛巾第一次交給 agent 剪：拍手漏剪、片頭音樂沒淡出，修修手動補；之後把做法寫進 SKILL（#1464）。片頭音樂的淡出點仍由修修手拉，固定的 remix 音樂檔還沒有。",
            },
            {
                "stage": "S7P",
                "name": "封存後第一批：MP3＋節目敘述＋標題先出",
                "evidence": "12/04 毛巾這集定的順序（#1464），毛巾 final 資料夾已有 description-full.txt；MP3 目前由 agent 跑一行指令抽，改成封存後自動出的 #1356 還沒合併。",
            },
            {
                "stage": "S7P",
                "name": "完整節目標題",
                "evidence": "近 6 集有 4 集的標題被修修否決或改寫（程世嘉、何翩翩、楊智鈞、毛巾）；毛巾 5 條全被否決，12/04 因此改成主張優先、不跑 persona panel（#1466）。",
            },
            {
                "stage": "S7P",
                "name": "完整節目封面：來賓去背＋3 張封面",
                "evidence": "每集最後都出得來，但每集都要手動繞路：出圖報空訊息錯誤要重跑、版位要手調錨點、移除麥克風懸臂這類一次性腳本留在集數資料夾，沒進 repo（楊智鈞、毛巾 run_log）。",
            },
            {
                "stage": "S8→S9",
                "name": "停點 1 挑選段 → 長片精華製作",
                "evidence": "8/4–9/17 四集上傳 10 支長片；呂冠緯、李海碩挑了也做到 preview，但沒有登錄 Release；程世嘉（10/16）起的 6 集都停在挑選段（選段報告寫「尚未挑」），查不到暫停的決策紀錄。",
            },
            {
                "stage": "S9–S11",
                "name": "自家短片：製作、標題、三平台發布",
                "evidence": "林之晨、蘇予昕 6 支 render 好、只登錄 YouTube draft：林之晨缺主標題（#1231），蘇予昕沒有短片 package；字卡底緣會撞到 IG Reels 介面，要上哪些平台還沒決定。三平台實發只有合作夥伴短片（8/19–20）。",
            },
            {
                "stage": "S11",
                "name": "YouTube 經程式上傳（完整版＋長片）",
                "evidence": "完整版 9/19 接上（#1291），但周慕姿 → 楊智鈞 5 集在 gate 都沒按核准（approval.json 的 decision 空白），停在 draft；12/04 毛巾按了核准、當天上傳。程式上傳的影片最後一次對帳時都是 private，之後沒再對帳。",
            },
            {
                "stage": "S11",
                "name": "IG Reels 到點投遞",
                "evidence": "publish_due.py 只有前景執行的方式，沒有常駐服務；永久安裝在 ADR-055 D5 記為還要另一次有人監督的操作。",
            },
            {
                "stage": "S9–S11",
                "name": "IG 圖卡：做圖、Review Gate、發布",
                "evidence": "只有呂冠緯（r008）、李海碩（r004）兩集做過、文案已收斂，但沒有核准紀錄、沒有 publish job；10 月後的集數沒做。",
            },
            {
                "stage": "S8",
                "name": "社群文字線：/social-brief、/social-post",
                "evidence": "最後一次使用與修改都在 7/29（呂冠緯 social_brief.md、謝伯讓 fb.md）；人讀逐字稿 9–10 月重跑只為了做圖卡；派工清單 episode_fanout_status.py 沒有這條線。",
            },
            {
                "stage": "S10",
                "name": "章節＋描述",
                "evidence": "完整版從 11/27 楊智鈞才開始有章節＋描述（楊智鈞、毛巾兩集）；更早的完整版 Release 都沒有描述。",
            },
        ],
    },
    {
        "key": "planned",
        "label": "計劃中，還沒做",
        "marker": "gap",
        "glyph": "○",
        "note": "Podcast 音檔上架 Apple／Spotify 不在這裡：2026-07-26 發布計畫 Q1 明訂不做，由修修手動上架。",
        "items": [
            {
                "stage": "S11",
                "name": "FB 宣傳貼文自動發布",
                "evidence": "/social-post 寫出 repurpose/fb.md，但沒有任何程式讀它；FB 文字貼文 adapter 列在舊 PRD Phase 3（issue #283 還開著）。",
            },
            {
                "stage": "S11",
                "name": "圖卡到點自動發布",
                "evidence": "ADR-065 寫「後續獨立整合」；publish_due.py 不處理圖卡，發布時間目前只是記下來的意圖。",
            },
            {
                "stage": "S11",
                "name": "圖卡各平台各自的 caption",
                "evidence": "ADR-065 要求接真平台前先做；目前所有平台共用一份 base caption。",
            },
            {
                "stage": "S10",
                "name": "短片封面幀設定與預覽",
                "evidence": "ADR-054 A4 規定不得落在開場 0–4 秒；Packaging 頁註明預覽要等出圖 endpoint，還沒做。",
            },
            {
                "stage": "S11",
                "name": "發布結果寫回 vault 的 episode 頁",
                "evidence": "ADR-055 D3 要把網址、發布時間、最終標題單向寫回；uploader 與對帳程式都沒有寫回 vault 的程式。",
            },
            {
                "stage": "S11",
                "name": "短片發到 Threads",
                "evidence": "發布計畫 Q1 的 v2 寫 Meta 三面含 Threads；程式的短片平台只有 YouTube、IG Reels、FB Reels。",
            },
            {
                "stage": "Stage 7",
                "name": "成效監控與回灌選題",
                "evidence": "YouTube 只有手動跑的 youtube_analytics_fetch.py、沒接進這條線；IG／FB insights 和回灌選題都沒有程式。",
            },
        ],
    },
]

# ───────────────────────── 版面 ─────────────────────────

W = 1280
LEFT = 190  # 左欄：每段的代號與名稱
CW = W - LEFT - 24
MAINX = LEFT + CW / 2
MAINW = 330
GAP = 24  # 上下兩格之間的箭頭長度

FS_T, LH_T = 13, 17
FS_S, LH_S = 11, 15
FS_E, LH_E = 10.5, 14
PADX, PADY = 10, 8

_CJK_PUNCT = "「」（）、，。；：！？＋・…→◆×＝／"
_TOKEN_RE = re.compile(r"[A-Za-z0-9_.\-/\\<>=%:@'|]+|\s+|.")


def _tw(s: str, fs: float) -> float:
    """估文字寬度（px）。

    係數是 2026-12-04 在 Bridge 實際字型 LINE Seed TW 粗體量的平均字寬（em）：
    大寫 0.77、小寫 0.61、數字 0.66、空白 0.35，中文與箭頭 1.0。Bridge 的 mono
    也是同一支比例字，所以一律用粗體的數字——估寬一點，寧可多折一行也不要字出框。
    """
    w = 0.0
    for ch in s:
        if ord(ch) >= 0x2E80 or ch in _CJK_PUNCT:
            w += fs
        elif ch == " ":
            w += fs * 0.35
        elif ch.isupper():
            w += fs * 0.78
        elif ch.isdigit():
            w += fs * 0.66
        elif ch.islower():
            w += fs * 0.62
        else:
            w += fs * 0.6
    return w


def _wrap(s: str, fs: float, maxw: float) -> list[str]:
    if not s:
        return []
    lines: list[str] = []
    cur = ""
    for tok in _TOKEN_RE.findall(s):
        if _tw(tok, fs) > maxw:  # 單一 token 比框還寬：逐字硬切
            for ch in tok:
                if _tw(cur + ch, fs) <= maxw:
                    cur += ch
                else:
                    lines.append(cur.rstrip())
                    cur = ch
            continue
        if _tw(cur + tok, fs) <= maxw or not cur.strip():
            cur += tok
        else:
            lines.append(cur.rstrip())
            cur = tok.lstrip()
    if cur.strip():
        lines.append(cur.rstrip())
    return lines


class _Canvas:
    def __init__(self) -> None:
        self.parts: list[str] = []

    def arrow(self, x: float, y1: float, y2: float, dashed: bool = False) -> None:
        if y2 - y1 < 2:
            return
        cls = "pp-ln pp-d" if dashed else "pp-ln"
        self.parts.append(
            f'<line class="{cls}" x1="{x:.1f}" y1="{y1:.1f}" x2="{x:.1f}" y2="{y2:.1f}" '
            'marker-end="url(#pp-ah)"/>'
        )

    def bar(self, x1: float, x2: float, y: float, h: float = 5) -> None:
        self.parts.append(
            f'<rect class="pp-bar" x="{x1:.1f}" y="{y:.1f}" width="{x2 - x1:.1f}" '
            f'height="{h}" rx="1"/>'
        )

    def text(self, x: float, y: float, s: str, cls: str = "pp-pl", anchor: str = "start") -> None:
        self.parts.append(
            f'<text class="{cls}" x="{x:.1f}" y="{y:.1f}" text-anchor="{anchor}">'
            f"{html.escape(s)}</text>"
        )

    # ── 節點 ──
    def node(self, n: dict, cx: float, y: float, w: float) -> float:
        k = n.get("k", "step")
        inner = w - 2 * PADX
        left = n.get("lane") or ("修修" if k == "hum" else "")
        right = "Resolve 序列" if k == "res" else ("修修" if k == "hum" and n.get("lane") else "")
        tl = _wrap(n["t"], FS_T, inner)
        sl = _wrap(n.get("s", ""), FS_S, inner)
        stl = _wrap(n.get("st", ""), FS_S, inner)
        h = PADY * 2 + len(tl) * LH_T + len(sl) * LH_S + (len(stl) * LH_S + 4 if stl else 0)
        if left or right:
            h += LH_E

        x = cx - w / 2
        cls = {"step": "pp-bx", "res": "pp-bx pp-r", "hum": "pp-bx pp-h", "gate": "pp-bx pp-g"}[k]
        if n.get("dashed"):
            cls += " pp-d"
        self.parts.append(
            f'<rect class="{cls}" x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" rx="7"/>'
        )
        if k == "gate":
            cy = y + h / 2
            self.parts.append(
                f'<polygon class="pp-dia" points="{x:.1f},{cy - 8:.1f} {x + 8:.1f},{cy:.1f} '
                f'{x:.1f},{cy + 8:.1f} {x - 8:.1f},{cy:.1f}"/>'
            )
        ty = y + PADY
        if left or right:
            if left:
                self.text(x + PADX, ty + 10.5, left, "pp-ey")
            if right:
                self.text(
                    x + w - PADX, ty + 10.5, right, "pp-ey pp-r" if k == "res" else "pp-ey", "end"
                )
            ty += LH_E
        tcls = "pp-t pp-g" if k == "gate" else "pp-t"
        for line in tl:
            self.text(x + PADX, ty + 13, line, tcls)
            ty += LH_T
        for line in sl:
            self.text(x + PADX, ty + 11.5, line, "pp-s")
            ty += LH_S
        if stl:
            ty += 4
            scls = {"w": "pp-st pp-w", "r": "pp-st pp-x", "m": "pp-st pp-m"}[n.get("sc", "m")]
            for line in stl:
                self.text(x + PADX, ty + 11.5, line, scls)
                ty += LH_S
        return y + h

    def subpar(self, sp: dict, cx: float, y: float, w: float) -> float:
        """分支裡的小平行。y＝進來的箭頭尖端（粗條上緣）。"""
        k = len(sp["items"])
        sg = 6
        sw = (w - (k - 1) * sg) / k
        xs = [cx - w / 2 + sw / 2 + i * (sw + sg) for i in range(k)]
        self.bar(xs[0] - 8, xs[-1] + 8, y, 3)
        top = y + 3 + 16
        bottoms = []
        for xi, it in zip(xs, sp["items"]):
            self.arrow(xi, y + 3, top)
            # 純字串＝只有標題的小格；dict＝跟一般節點一樣可帶 s／k／st
            n = it if isinstance(it, dict) else {"t": it, "k": sp.get("k", "step")}
            bottoms.append(self.node(n, xi, top, sw))
        jy = max(bottoms) + 16
        for xi, b in zip(xs, bottoms):
            self.arrow(xi, b, jy)
        self.bar(xs[0] - 8, xs[-1] + 8, jy, 3)
        return jy + 3

    def column(self, items: list, cx: float, y: float, w: float, dashed: bool = False) -> float:
        prev = None
        for it in items:
            is_sub = isinstance(it, dict) and it.get("sub")
            if prev is not None:
                g = GAP + (6 if is_sub else 0)
                self.arrow(cx, prev, prev + g, dashed)
                if is_sub:
                    self.text(cx + 6, prev + g - 7, it["label"], "pp-pl pp-s2")
                y = prev + g
            elif is_sub:  # 分支第一格就是小平行：標籤畫在進來的箭頭旁
                self.text(cx + 6, y - 7, it["label"], "pp-pl pp-s2")
            if is_sub:
                prev = self.subpar(it, cx, y, w)
            else:
                prev = self.node({**it, "dashed": True} if dashed else it, cx, y, w)
        return prev

    def par(self, p: dict, y_in: float) -> float:
        """主軸上的分頭平行。y_in＝主軸上一個元素的下緣。"""
        br = p["branches"]
        n = len(br)
        gap = p.get("gap", 16)
        # branch 可設 weight（預設 1）：分支裡還有小平行時給它多一點寬度
        weights = [b.get("weight", 1) for b in br]
        unit = p.get("colw") or min(270, (CW - (n - 1) * gap) / sum(weights))
        widths = [unit * wt for wt in weights]
        total = sum(widths) + (n - 1) * gap
        cs = []
        x = MAINX - total / 2
        for cw in widths:
            cs.append(x + cw / 2)
            x += cw + gap
        fy = y_in + 30
        self.arrow(MAINX, y_in, fy)
        if p.get("label"):
            self.text(MAINX + 8, fy - 9, p["label"])
        self.bar(cs[0] - 14, cs[-1] + 14, fy)
        ends = []
        for c, cw, b in zip(cs, widths, br):
            top = fy + 5 + 22
            dashed = b.get("dashed", False)
            self.arrow(c, fy + 5, top, dashed)
            bottom = self.column(b["items"], c, top, cw - 8, dashed)
            ends.append((c, bottom, b.get("join", True)))
        joined = [e for e in ends if e[2]]
        jy = max(e[1] for e in joined) + 26
        for c, b, _ in joined:
            self.arrow(c, b, jy)
        self.bar(joined[0][0] - 14, joined[-1][0] + 14, jy)
        if p.get("jlabel"):
            self.text(MAINX - 8, jy + 5 + 15, p["jlabel"], "pp-pl", "end")
        return max(jy + 5, max(e[1] for e in ends))

    def main_seq(self, rows: list, y_in: float) -> float:
        y = y_in
        for r in rows:
            if r.get("par"):
                y = self.par(r, y)
            else:
                top = y + GAP + 4
                self.arrow(MAINX, y, top)
                y = self.node(r, MAINX, top, MAINW)
        return y


@lru_cache(maxsize=1)
def render_svg() -> str:
    """把 ``PHASES`` 排成一張 inline SVG（純函式，內容固定所以快取）。"""
    cv = _Canvas()
    y = 26.0
    cv.parts.append(f'<circle class="pp-start" cx="{MAINX:.1f}" cy="{y + 10:.1f}" r="9"/>')
    cv.text(MAINX + 18, y + 14, START_LABEL)
    y += 19
    bands = []
    for code, name, sub, rows in PHASES:
        bands.append((y + 10, code, name, sub))
        y = cv.main_seq(rows, y)
    top = y + 30
    cv.arrow(MAINX, y, top)
    cv.parts.append(f'<circle class="pp-end" cx="{MAINX:.1f}" cy="{top + 11:.1f}" r="11"/>')
    cv.parts.append(f'<circle class="pp-start" cx="{MAINX:.1f}" cy="{top + 11:.1f}" r="6"/>')
    cv.text(MAINX + 20, top + 15, "發布完成")
    height = top + 40

    band = _Canvas()
    for i, (bt, code, name, sub) in enumerate(bands):
        sep_y = bt - 2 if i else 0
        if i:
            band.parts.append(
                f'<line class="pp-sep" x1="16" y1="{sep_y:.1f}" x2="{W - 16}" y2="{sep_y:.1f}"/>'
            )
        ly = sep_y + 26
        band.text(24, ly, code, "pp-bc")
        band.text(24, ly + 22, name, "pp-bn")
        for j, line in enumerate(_wrap(sub, 12, LEFT - 44)):
            band.text(24, ly + 42 + j * 16, line, "pp-bs")

    return (
        f'<svg class="pp-svg" viewBox="0 0 {W} {height:.0f}" role="img" '
        f'aria-label="Podcast Pipeline 活動圖：從排錄音到發布的 {len(PHASES)} 段流程，含平行分支與停點">'
        '<defs><marker id="pp-ah" viewBox="0 0 10 10" refX="9.5" refY="5" markerWidth="7" '
        'markerHeight="7" orient="auto-start-reverse"><path class="pp-ahp" d="M0 0L10 5L0 10z"/>'
        "</marker></defs>" + "".join(band.parts) + "".join(cv.parts) + "</svg>"
    )
