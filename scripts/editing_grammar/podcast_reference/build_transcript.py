# -*- coding: utf-8 -*-
# ruff: noqa: E501
"""Merge shots + camera labels + reviewed graphics + overlays + words into
(1) shots_annotated.json / .csv  (EDL-style shot list)
(2) annotated_transcript.md      (full transcript, every cut marked inline on the word where it happens)

Usage: python -I build_transcript.py <episode_dir> <review_dir> <overlays.yaml|-> <out_dir>
                                     [--doac-nate-segments] [--doac-nate-speakers]
Needs <episode_dir>/analysis/segments.json {cold_open_end, host_ask_end} and speakers.json
{"0": guest name, "1": host name}; without either file the script stops. The two flags use
the main sample's values instead (106.0 / 131.0 and NATE / STEVEN).
"""

import csv
import json
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import episode_files  # noqa: E402

CAM_ZH = {
    "G_FRONT_MS": "來賓正面中景",
    "G_34_CU": "來賓3/4近景",
    "G_SIDE_WIDE": "來賓側面廣角",
    "H_FRONT_MS": "主持正面中景",
    "H_34_CU": "主持3/4近景",
    "WIDE_MASTER": "雙人全景",
    "AD_SET": "廣告棚",
    "OTS_TO_HOST": "過肩→主持",
    "OTS_TO_GUEST": "過肩→來賓",
    "TWO_SHOT_SIDE": "側面雙人",
    "TABLE_INSERT": "桌面特寫",
    "NONE": "無人",
}
LAYOUT_ZH = {
    "STUDIO_PLAIN": "棚內",
    "STUDIO_CAPTION": "棚內+大字幕",
    "STUDIO_OVERLAY": "棚內+疊加圖卡",
    "SPLIT_GRAPHIC": "分割畫面",
    "FULL_GRAPHIC": "全版圖卡/動畫",
    "FULL_BROLL": "全版B-roll",
    "TRANSITION": "轉場",
    "BLACK": "黑畫面",
}
PERSON_OF = {
    "G": "GUEST",
    "H": "HOST",
    "WIDE_MASTER": "BOTH",
    "AD_SET": "HOST",
    "TWO_SHOT_SIDE": "BOTH",
    "OTS_TO_HOST": "HOST",
    "OTS_TO_GUEST": "GUEST",
}
# speaker 0 = guest (assign_speakers orders by talk time), 1 = host; names per episode in
# <episode>/analysis/speakers.json {"0": "NATE", "1": "STEVEN"}, filled in by main()
SPK = {}
SPK_PERSON = {0: "GUEST", 1: "HOST"}


def fmt(t, ms=False):
    h, r = divmod(t, 3600)
    m, s = divmod(r, 60)
    return (
        f"{int(h):02d}:{int(m):02d}:{s:04.1f}" if ms else f"{int(h):02d}:{int(m):02d}:{int(s):02d}"
    )


def person_of(cam):
    if not cam:
        return "NONE"
    if cam in PERSON_OF:
        return PERSON_OF[cam]
    return PERSON_OF.get(cam[0], "NONE")


def main():
    nate_segments = episode_files.pop_flag(sys.argv, episode_files.SEGMENTS_FLAG)
    nate_speakers = episode_files.pop_flag(sys.argv, episode_files.SPEAKERS_FLAG)
    ep, rev, ov_path, out = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], Path(sys.argv[4])
    a = ep / "analysis"
    # both stop the script when the file is missing and the flag was not given
    seg = episode_files.load_segments(a, nate_segments)
    SPK.update({int(k): v for k, v in episode_files.load_speakers(a, nate_speakers).items()})
    out.mkdir(parents=True, exist_ok=True)
    meta = json.load(open(ep / "meta.json", encoding="utf-8"))
    chapters = meta["chapters"]
    shots = json.load(open(a / "shots.json"))
    words = json.load(open(a / "words.json", encoding="utf-8"))
    sents = json.load(open(a / "sentences.json", encoding="utf-8"))
    al = a / "auto_labels.json"
    auto = {o["id"]: o for o in json.load(open(al))} if al.exists() else {}
    reviewed = {}
    for p in sorted(rev.glob("out*_batch*.yaml")):
        for r in yaml.safe_load(open(p, encoding="utf-8")) or []:
            reviewed[int(r["id"])] = r
    overlays = []
    if ov_path != "-" and Path(ov_path).exists():
        overlays = yaml.safe_load(open(ov_path, encoding="utf-8")) or []

    ads = [
        (c["start_time"], c["end_time"]) for c in chapters if c["title"].strip().lower() == "ads"
    ]

    def segment_of(t):
        if t < seg["cold_open_end"]:
            return "cold_open"
        if t < seg["host_ask_end"]:
            return "host_ask"
        for s, e in ads:
            if s <= t < e:
                return "ads"
        return "main"

    def chapter_of(t):
        for i, c in enumerate(chapters):
            if c["start_time"] <= t < c["end_time"]:
                return i
        return len(chapters) - 1

    recs = []
    missing = []
    for s in shots:
        i = s["id"]
        r = {
            "id": i,
            "start": round(s["start"], 3),
            "end": round(s["end"], 3),
            "dur": round(s["dur"], 3),
            "segment": segment_of((s["start"] + s["end"]) / 2),
            "chapter": chapter_of((s["start"] + s["end"]) / 2),
        }
        if i in reviewed:
            v = reviewed[i]
            cam = str(v.get("camera") or "NONE")
            r.update(
                {
                    "source": "vision_review",
                    "layout": v.get("layout"),
                    "camera": cam,
                    "person": v.get("person") or person_of(cam),
                    "elements": v.get("elements") or [],
                    "description_zh": v.get("description_zh", ""),
                    "on_screen_text": v.get("on_screen_text", ""),
                    "trigger": v.get("trigger", ""),
                    "sync": v.get("sync", ""),
                    "motion": v.get("motion", ""),
                    "confidence": v.get("confidence", ""),
                }
            )
        elif auto.get(i, {}).get("label"):
            cam = auto[i]["label"]
            r.update(
                {
                    "source": "auto_clip",
                    "layout": "AD" if cam == "AD_SET" else "STUDIO_PLAIN",
                    "camera": cam,
                    "person": person_of(cam),
                    "elements": [],
                    "description_zh": "",
                    "on_screen_text": "",
                    "trigger": "",
                    "sync": "",
                    "motion": "",
                    "confidence": f"clip_sim={auto[i]['sim']}",
                }
            )
            if cam == "AD_SET":
                r["layout"] = "STUDIO_PLAIN"
        else:
            missing.append(i)
            r.update(
                {
                    "source": "unlabelled",
                    "layout": None,
                    "camera": None,
                    "person": None,
                    "elements": [],
                }
            )
        # dominant speaker during the shot (by spoken duration)
        dur_by = {0: 0.0, 1: 0.0}
        for w in words:
            if w["e"] <= s["start"] or w["s"] >= s["end"]:
                continue
            dur_by[w["spk"]] += min(w["e"], s["end"]) - max(w["s"], s["start"])
        tot = dur_by[0] + dur_by[1]
        r["speech_s"] = round(tot, 2)
        r["speaker"] = SPK[max(dur_by, key=dur_by.get)] if tot > 0.3 else "SILENCE"
        p = r.get("person")
        r["reaction"] = bool(
            tot > 0.3
            and p in ("GUEST", "HOST")
            and p != SPK_PERSON[max(dur_by, key=dur_by.get)]
            and r.get("layout")
            in ("STUDIO_PLAIN", "STUDIO_CAPTION", "STUDIO_OVERLAY", "SPLIT_GRAPHIC")
        )
        r["overlays"] = [o for o in overlays if int(o["shot"]) == i]
        if "end_card" in [str(e) for e in r.get("elements") or []]:
            r["segment"] = "outro"
        recs.append(r)
    json.dump(
        recs,
        open(out / "shots_annotated.json", "w", encoding="utf-8"),
        ensure_ascii=False,
        indent=1,
    )
    cols = [
        "id",
        "start",
        "end",
        "dur",
        "segment",
        "chapter",
        "layout",
        "camera",
        "person",
        "speaker",
        "reaction",
        "elements",
        "on_screen_text",
        "description_zh",
        "trigger",
        "sync",
        "motion",
        "source",
        "overlays",
    ]
    with open(out / "shots_annotated.csv", "w", encoding="utf-8-sig", newline="") as f:
        wr = csv.writer(f)
        wr.writerow(cols)
        for r in recs:
            row = []
            for c in cols:
                v = r.get(c, "")
                if c == "elements":
                    v = "|".join(map(str, v or []))
                elif c == "overlays":
                    v = " / ".join(f"{o.get('type')}:{o.get('text', '')}" for o in v)
                row.append(v)
            wr.writerow(row)

    # ---------- annotated transcript
    def marker(r):
        cam = r.get("camera") or "?"
        camzh = CAM_ZH.get(cam, cam.replace("OTHER:", "其他:"))
        lay = r.get("layout") or "?"
        tag = f"#{r['id']} {fmt(r['start'], True)} "
        if lay in ("STUDIO_PLAIN",) and not r["overlays"]:
            body = camzh + ("·反應" if r["reaction"] else "")
        else:
            body = (
                LAYOUT_ZH.get(lay, lay)
                + ("｜" + camzh if cam not in ("NONE", "?") else "")
                + ("·反應" if r["reaction"] else "")
            )
        return f"⟦✂{tag}→ {body}｜{r['dur']:.1f}s⟧"

    def detail(r):
        lines = []
        lay = r.get("layout")
        if r["source"] == "vision_review" and lay not in ("STUDIO_PLAIN", None):
            el = "、".join(map(str, r.get("elements") or []))
            txt = (r.get("on_screen_text") or "").strip()
            trig = (r.get("trigger") or "").strip()
            s = f"  - ▸ #{r['id']} **{LAYOUT_ZH.get(lay, lay)}**（{el}）{r.get('description_zh', '').strip()}"
            if txt:
                s += f"｜畫面字：`{txt}`"
            if trig and trig.lower() != "none":
                s += f"｜對應台詞：“{trig}”"
            if r.get("sync"):
                s += f"｜同步：{r['sync']}"
            if r.get("motion"):
                s += f"｜動態：{r['motion']}"
            lines.append(s)
        for o in r["overlays"]:
            lines.append(
                f"  - ▸ #{r['id']} 疊加 {fmt(o['t0'])}–{fmt(o['t1'])} **{o.get('type', '')}**："
                f"{o.get('description_zh', '')}"
                + (f"｜畫面字：`{o['text']}`" if o.get("text") else "")
            )
        return lines

    # spans where an inserted clip plays its own audio (diarization would mislabel it as NATE/STEVEN)
    flagged = sorted(
        r["id"]
        for r in recs
        if r["source"] == "vision_review"
        and any(
            k
            in (
                str(reviewed[r["id"]].get("notes", "")) + str(reviewed[r["id"]].get("trigger", ""))
            ).lower()
            for k in ("source audio", "clip audio")
        )
    )
    src_spans = []
    for i in flagged:
        r = recs[i - 1]
        if src_spans and i - src_spans[-1][2] <= 2:
            src_spans[-1][1] = r["end"]
            src_spans[-1][2] = i
        else:
            src_spans.append([r["start"], r["end"], i])

    def spk_label(snt):
        m = (snt["s"] + snt["e"]) / 2
        if any(a <= m < b for a, b, _ in src_spans):
            return "（插入片段原音）"
        return SPK[snt["spk"]]

    starts = [(r["start"], r) for r in recs[1:]]
    md = [
        f"# 逐字稿＋剪輯標記：{meta['title']}",
        "",
        f"- 影片：https://www.youtube.com/watch?v={meta['id']}（{fmt(meta['duration'])}，{len(recs)} 個鏡頭）",
        "- 標記格式：`⟦✂#鏡頭編號 切點時間 → 畫面類型｜機位｜長度⟧` 插在切點發生的那個字前面；"
        "`·反應` = 畫面上是「沒在講話的人」（聽者反應鏡頭）。",
        "- 圖卡／B-roll／字卡鏡頭在句子下方用 ▸ 展開：畫面內容、畫面上的字、對應台詞、出現方式。",
        f"- 說話者為自動分離（{SPK[0]} = 來賓、{SPK[1]} = 主持），換人交界處偶有一兩個字誤差；逐字稿為自動辨識。",
        "",
    ]
    first = recs[0]
    md.append(f"`{fmt(0)}` 開場第一個鏡頭 {marker(first)}")
    md += detail(first)
    si = 0
    cur_ch = -1
    pending = []
    for k, snt in enumerate(sents):
        ch = chapter_of(snt["s"])
        nxt_s = sents[k + 1]["s"] if k + 1 < len(sents) else 1e9
        # cuts that belong to this sentence: from its start (or from the previous sentence's end) to the next start
        while si < len(starts) and starts[si][0] < nxt_s:
            pending.append(starts[si][1])
            si += 1
        if ch != cur_ch:
            cur_ch = ch
            c = chapters[ch]
            md += ["", f"## [{fmt(c['start_time'])}] 第 {ch} 章 — {c['title']}", ""]
        ws = list(range(snt["w0"], snt["w1"] + 1))
        toks = []
        dets = []
        for t in ws:
            w = words[t]
            while pending and pending[0]["start"] <= w["s"] + 0.02:
                r = pending.pop(0)
                toks.append(marker(r))
                dets += detail(r)
            toks.append(w["w"])
        tail = []
        # cuts after the last word but before next sentence start stay pending → printed at next sentence start,
        # except when they occur during this sentence's span end (within 0.3 s after the last word)
        while pending and pending[0]["start"] <= snt["e"] + 0.3:
            r = pending.pop(0)
            tail.append(marker(r))
            dets += detail(r)
        md.append(f"- `{fmt(snt['s'])}` **{spk_label(snt)}**：" + " ".join(toks + tail))
        md += dets
    for r in pending + [x[1] for x in starts[si:]]:
        md.append(f"- `{fmt(r['start'])}` （無對白）{marker(r)}")
        md += detail(r)
    (out / "annotated_transcript.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print(
        "records",
        len(recs),
        "reviewed",
        len(reviewed),
        "auto",
        sum(r["source"] == "auto_clip" for r in recs),
        "unlabelled",
        len(missing),
        missing[:30],
    )


if __name__ == "__main__":
    main()
