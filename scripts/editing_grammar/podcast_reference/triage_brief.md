# 視覺子代理 brief：版面初篩（新集數的第一遍）

2026-12-05 拆 DOAC 第 2–4 集時用。主樣本是逐鏡精審（`review_brief.md`）；後續集數先用這份
初篩，把「有圖卡／字幕／B-roll」的鏡頭挑出來，只對那些做精審。換集時只改 `<...>`。

---

You are triaging every shot of one podcast episode (<show>, guest <name>) so that only shots with
graphics get a detailed review later. You see one frame per shot (the middle frame).

## Inputs
- `<A>/triage/index.json`: list of `{sheet, ids}`. Each sheet is a grid of up to 30 tiles; each
  tile's label reads `#<shot id> <h:mm:ss start> <duration>s <camera>`. The camera label comes from
  background matching (`G_FRONT` guest front, `G_34` guest 3/4 close-up, `G_SIDE` guest side wide,
  `H_FRONT` host front, `H_34` host 3/4 close-up, `WIDE` two-shot master; `-` = unknown).
- Ad breaks (sponsor reads, ignore their content but still label layout): <ad ranges>.
- Video (only if a tile is unreadable): `<video>`. CPU ffmpeg only:
  `ffmpeg -v error -ss <seconds> -i "<video>" -frames:v 1 <tmp>/x.jpg`, then Read it.
- **Never use the GPU** (no torch/CUDA/ML libraries, no `ffmpeg -hwaccel`). Do not modify any
  existing file.

Read every sheet in order, once. Open individual frames (`<A>/shotframes/`) only when a tile is
unreadable *and* it changes the layout call, at most about 15 in total: the text field only needs
the first words, and exact wording is not needed at this pass. (The first run of this brief opened
frames freely and used about 350k tokens for 33 sheets.)

## Output
Write YAML (UTF-8) to `<A>/triage/triage.yaml`:

```yaml
sheets_done: [0, 1, 2, ...]        # every sheet index you read
shots:                              # ONLY shots that are not plain studio, plus camera fixes
- id: 151
  layout: STUDIO_OVERLAY
  elements: [fact_box]
  text: "The US unemployment rate was 4.1% ..."   # first ~15 words of visible text, "" if none
  note_zh: 底部 DOAC CONTEXT 資訊框
- id: 87
  layout: STUDIO_PLAIN
  camera_fix: OTS_TO_GUEST           # only when the label is wrong or the framing is over-the-shoulder
```

Every shot you do not list is taken as STUDIO_PLAIN with the camera on its label.

- **layout**: STUDIO_CAPTION (big kinetic captions of the spoken words over a studio shot),
  STUDIO_OVERLAY (box / panel / label / logo / name title / progress bar over a studio shot),
  SPLIT_GRAPHIC (person pushed aside, about half the frame is a graphic), FULL_GRAPHIC (full-frame
  designed chart, diagram, title, animation), FULL_BROLL (full-frame photo, news or archival
  footage, stock, screen recording, close-up of props on the table), TRANSITION (mostly a
  transition effect, blur, glitch), BLACK, AD (sponsor-read set or ad graphic inside an ad break).
- **elements**: any of kinetic_caption, fact_box, chart, list_panel, timeline_panel, keyword_label,
  photo, news_footage, archival_footage, document_page, article_headline, social_post, name_title,
  logo, product_ui, url_cta, progress_bar, prop_insert, chalkboard_animation, map, title_card,
  end_card, glitch_fx, blur_fx, or other:<x>.
- **camera_fix**: G_FRONT / G_34 / G_SIDE / H_FRONT / H_34 / WIDE / OTS_TO_GUEST (guest framed past
  the host's shoulder or head) / OTS_TO_HOST / TABLE_INSERT / NONE.
- Be exhaustive about small overlays (a box in a corner, a one-word label): they are what this pass
  is for.

Final message: number of shots listed by layout, and anything unusual.
