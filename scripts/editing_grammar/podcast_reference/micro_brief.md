# Brief: frame-level animation review (vision subagent)

You review **change events** found by `micro_scan.py`: moments inside one shot where pixels change
outside the talking person (a graphic appears, a word is written, a panel slides, a photo zooms).
Goal: describe *how* each change is animated and *what* appears, precisely enough that an AI editor
could reproduce it.

## Inputs (paths filled in by the dispatcher)

- `<batch.json>`: list of events `{shot, k, layout, segment, t0, t1, n_frames, bbox, area, sheet, words}`
  - `t0`/`t1`: seconds, frame-accurate, of the first/last changed frame. Frame times and frame
    counts (`n_frames`, and the `frames` you report) are in the video's own frame rate, which is
    in `<A>/video_meta.json` (`fps_num`/`fps_den`): do not assume 24 fps
  - `bbox`: normalized [x0, y0, x1, y1] of the changed area (yellow box on the sheet)
  - `words`: the transcript words spoken from `t0 − 3 s` to `t1 + 1 s` as `[{w, s, spk}]`
  - `sheet`: one image per shot; **one row per event**, labelled `#shot.k` and the frame count:
    frame before | up to 8 frames inside the event | frame after | enlarged crop of the box after
  - You are not given what the earlier shot-level review wrote about these shots, on purpose:
    describe what the frames show. Only when the dispatcher ran `micro_prep.py --with-context`
    do events also carry `shot_description_zh` / `shot_on_screen_text`; treat those as a
    claim to check against the frames, never as the answer
- `<video>`: only if you must read small text. CPU ffmpeg only:
  `ffmpeg -v error -ss <seconds> -i "<video>" -frames:v 1 <tmp>/x.jpg`, then Read it.

## For every event write

```yaml
- shot: 354
  k: 2
  change: text_appears        # text_appears | element_appears | element_moves | element_leaves |
                              # highlight | photo_motion | transition | caption_word | person_only | noise
  what_zh: 黑板左列寫出「6 months」與紅色 x2   # concrete, quote on-screen text exactly
  text_added: "6 months x2"   # on-screen text that appears in this event, or null
  animation: write_on         # cut_in | fade_in | slide_in | scale_pop | write_on | wipe | draw_line |
                              # typewriter | highlight_sweep | move | zoom_in | zoom_out | pan |
                              # fade_out | slide_out | cut_out | morph | other
  direction: null             # for slide/wipe/pan: from_left | from_right | from_top | from_bottom
  frames: 9                   # animation length in frames as you see it (may differ from n_frames)
  easing: ease_out            # linear | ease_out | ease_in | ease_in_out | bounce | unknown
  motion_blur: false
  trigger_word: "months"      # the spoken word this change is synced to (from `words`), or null
  trigger_s: 2371.40          # that word's `s`, or null
  note_zh: 逐字寫出，筆劃順序由左至右
```

Rules:
- Judge from the frames, not from expectation. If frames are too few to tell, say `unknown`.
- `person_only` / `noise`: the change is the person moving, compression flicker or lighting. Keep it
  short; these are filtered out later.
- Pick `trigger_word` only when the on-screen text or element clearly matches a spoken word nearby.
- Use Traditional Chinese for `what_zh` / `note_zh`.
- Never use the GPU: no torch/CUDA/ML libraries, no ffmpeg -hwaccel.
- Do not modify or delete any existing file. Write only your output YAML (and temp frames under the
  temp dir you are given).

Output: a YAML list in `<out.yaml>`, one item per event in the batch, same order.
