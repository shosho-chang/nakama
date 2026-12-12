# 視覺子代理 brief：逐鏡描述（步驟 7）

2026-12-05 拆 DOAC Nate Soares 集時用的 brief（英文，給子代理）。6 批平行，每批約 46 鏡，
276 鏡全部回收、YAML 全部可解析。換集時只改 `<...>` 的地方。

---

You are helping build a shot-by-shot editing breakdown of one podcast episode (<show>, guest <name>,
<resolution> <fps>). Your job: visually describe a batch of shots so we can annotate the transcript
with every B-roll / graphic / caption / camera choice.

## Goal
For every shot in your batch file, produce one structured YAML record describing what is on screen
and how it relates to the speech.

## Inputs
- Batch file (JSON list of shots): `<review_dir>/rev_batch<k>.json`
  Each shot has: id, start, end (h:mm:ss.ss), dur_s, row_image (3 frames side by side: a = start,
  b = middle, c = end; very short shots have only b), hires (960px individual frames), speech
  (automatic transcript during the shot; "(context)" marks words just before/after the shot; speaker
  labels come from automatic diarization and can be off by a word or two at turn boundaries).
- Camera reference sheet (canonical studio camera labels with example frames): `<camera_reference.jpg>`
  — Read it first.
- Video file (only if you must read tiny text): `<video>`. Extract a full-res frame with CPU ffmpeg
  only: `ffmpeg -v error -ss <seconds> -i "<video>" -frames:v 1 <tmp>/x.jpg`. Then Read it.

Method: Read each row_image. Open hires frames when text is small. Look at a→b→c to infer
animation/motion.

## Output
Write a YAML list (UTF-8) to `<review_dir>/out_batch<k>.yaml` with exactly one record per shot id,
in order:

```yaml
- id: 4
  layout: STUDIO_CAPTION
  camera: G_FRONT_MS
  person: GUEST
  elements: [kinetic_caption, blur_focus_fx]
  description_zh: 來賓正面中景，畫面由模糊對焦到清楚；大字幕逐字跳出……
  on_screen_text: "if we don't [change] course / there's a [90%+] chance"
  trigger: "if we don't change course, there's like a 90% plus chance"
  sync: word-synced
  motion: words pop in one by one; opening rack-focus from blur
  confidence: high
  notes: ""
```

Field rules:

- **layout** (pick one):
  - STUDIO_PLAIN: studio camera, no graphics at all.
  - STUDIO_CAPTION: studio shot plus big kinetic-typography captions of the spoken words.
  - STUDIO_OVERLAY: studio shot plus an overlaid graphic (list panel, keyword label, info/fact box,
    social post card, logo, URL button, content warning, name title, progress bar…).
  - SPLIT_GRAPHIC: person pushed to one side, roughly half the frame is a graphic panel
    (chalkboard animation, document page, chart, diagram).
  - FULL_GRAPHIC: full-frame designed graphic, animation, title or logo sting.
  - FULL_BROLL: full-frame non-studio footage or photo (news or archival footage, photo, stock,
    product screen recording, close-up insert of props on the table).
  - TRANSITION: the shot is mostly a transition effect.
  - BLACK.
- **camera:** label of the visible person shot from the reference sheet; NONE if no studio person;
  OTHER:<short description> if it matches none.
- **person:** GUEST / HOST / BOTH / NONE.
- **elements:** any of kinetic_caption, burned_subtitle, chalkboard_animation, paper_motion_graphic,
  photo, news_footage, archival_footage, document_page, article_headline, social_post, chart,
  list_panel, timeline_panel, keyword_label, fact_box, content_warning, name_title, logo,
  product_ui, url_cta, progress_bar, prop_insert, glitch_fx, blur_focus_fx, title_card, end_card,
  or other:<x>.
- **description_zh:** 1–3 sentences in Traditional Chinese (繁體中文): what is shown and how it
  changes a→b→c.
- **on_screen_text:** verbatim visible text (keep English as-is). Mark visually emphasized words
  (bigger / colored / italic serif) with [brackets]. "" if none.
- **trigger:** the spoken words (≤12, quoted from speech) that the visual illustrates, or "none".
- **sync:** word-synced | sentence-level | precedes | follows | n/a | unknown.
- **motion:** observed entry/animation style (e.g. "slides in from right", "hand-drawn line build",
  "slow zoom-in", "glitch cut", "static"), or unknown.
  Three frames often cannot show when a graphic arrives or how it moves: write `unknown` for
  `sync` or `motion` instead of guessing (`n/a` is for shots with no graphic at all).
- **confidence:** high | medium | low.

## Done when
Every shot id in the batch appears exactly once in the YAML and the file parses as YAML.
Final reply (≤150 words): counts per layout, notable recurring patterns, ids you were unsure about.

## Boundaries
- Never use the GPU: no torch/CUDA/ML libraries, no ffmpeg -hwaccel. CPU ffmpeg frame grabs only.
- Do not modify or delete any existing file. Write only your output YAML and temp frames under
  your own tmp folder.
- No web browsing. Describe only what you see; never invent text you cannot read — write
  "(unreadable)" instead.
