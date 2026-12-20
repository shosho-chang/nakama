# -*- coding: utf-8 -*-
# ruff: noqa: E501
"""Frame-level (24 fps) scan of every non-plain shot: when does something appear / move, and how fast.

The shot-level pass looks at 3 frames per shot (+1 fps overlay scan), which cannot see how a graphic
builds or animates. This decodes the target shots at full frame rate (480x270, CPU ffmpeg) and finds
"change events" = runs of frames where pixels change outside the busy (talking-person) area.

Usage: python -I micro_scan.py <video> <shots.json> <out_dir> [--all-cold-open | --all] [--only ids]
                               [--with-ads] [--gap 2]
shots.json: list of {id, start, end, layout, overlays?, segment?} (shots_annotated.json, or a
  triage-derived list for a new episode).
Targets: layout != STUDIO_PLAIN, shots with overlays, (--all-cold-open) every cold-open shot,
(--all) every shot. Shots in segment "ads" are skipped unless --with-ads (ad progress bars animate
continuously and swamp the events).
Consecutive target shots are decoded as one span (max 30 s), so an animation that runs across a cut
stays one event (crosses_cut: true); only the diff that lands on each cut frame is ignored.
Times come straight from the cut frame index (no re-anchoring: a blurred transition has no single
peak frame and moved the anchor by 2-3 frames in v1). Seeks land mid-frame and use passthrough
timing so no frame is duplicated.
Each event gets kind = graphic_like (box changed and then stayed still: something appeared or left),
motion_like (gesture, footage motion) or tiny (noise).
Writes out_dir/events.json, out_dir/shots_motion.json, out_dir/sheets/shot{id:04d}_{k}.jpg
(one row per event: frame before | up to 8 frames inside | frame after, bbox outlined, plus a bbox crop).
"""

import json
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np

FPS = 24
W, H = 480, 270
# grey-level change that counts as "changed" (dim chalk on a dark board needs a low value)
DIFF_T = 8
# a pixel changing (>5) in >15 frames and >3% of the shot is the person / continuous motion;
# a chalk stroke changes <=9 times while it is written (shot #354), a talking person ~44 (median)
ACT_T, BUSY_MIN, BUSY_SHARE = 5, 15, 0.03
BUSY_DILATE = 9  # px at 480 wide, absorbs the edges of the moving person
EV_PX = 12  # changed non-busy pixels in a frame to count as an event frame
CC_MIN = 6  # connected-component size kept for the event box (drops isolated noise pixels)
GAP = 2  # frames of quiet allowed inside one event (v1 used 4: merged 3-6 word pops into one)
SPAN_MAX = 30.0  # seconds decoded at once
TINY = 0.0004  # event mask smaller than this share of the frame (~50 px) = noise


def decode(video, t0, dur):
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-v",
        "error",
        "-ss",
        f"{t0:.4f}",
        "-i",
        video,
        "-fps_mode",
        "passthrough",
        "-t",
        f"{dur:.4f}",
        "-vf",
        f"scale={W}:{H}",
        "-pix_fmt",
        "rgb24",
        "-f",
        "rawvideo",
        "-",
    ]
    raw = subprocess.run(cmd, capture_output=True, check=True).stdout
    n = len(raw) // (W * H * 3)
    return np.frombuffer(raw[: n * W * H * 3], np.uint8).reshape(n, H, W, 3)


def scale_tx(a, b, orb):
    ka, da = orb.detectAndCompute(a, None)
    kb, db = orb.detectAndCompute(b, None)
    if da is None or db is None or len(ka) < 12 or len(kb) < 12:
        return None
    m = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=True).match(da, db)
    if len(m) < 12:
        return None
    pa = np.float32([ka[x.queryIdx].pt for x in m])
    pb = np.float32([kb[x.trainIdx].pt for x in m])
    M, inl = cv2.estimateAffinePartial2D(pa, pb, method=cv2.RANSAC, ransacReprojThreshold=2.0)
    if M is None or inl is None or inl.sum() < 10:
        return None
    s = float(np.hypot(M[0, 0], M[1, 0]))
    return s, float(M[0, 2]), float(M[1, 2])


def main():
    video, ann, out = sys.argv[1], sys.argv[2], Path(sys.argv[3])
    cold = "--all-cold-open" in sys.argv
    everything = "--all" in sys.argv  # unlabelled episode: scan every shot
    only = (
        set(int(x) for x in sys.argv[sys.argv.index("--only") + 1].split(","))
        if "--only" in sys.argv
        else None
    )
    shots = json.load(open(ann, encoding="utf-8"))
    gap = int(sys.argv[sys.argv.index("--gap") + 1]) if "--gap" in sys.argv else GAP
    with_ads = "--with-ads" in sys.argv
    (out / "sheets").mkdir(parents=True, exist_ok=True)
    targets = [
        s
        for s in shots
        if (
            everything
            or s.get("layout") not in ("STUDIO_PLAIN", None)
            or s.get("overlays")
            or (cold and s.get("segment") == "cold_open")
        )
        and (with_ads or s.get("segment") != "ads")
    ]
    if only:
        targets = [s for s in targets if s["id"] in only]
    targets.sort(key=lambda s: s["start"])
    spans = []
    for s in targets:
        if (
            spans
            and abs(s["start"] - spans[-1][-1]["end"]) < 0.05
            and s["end"] - spans[-1][0]["start"] <= SPAN_MAX
        ):
            spans[-1].append(s)
        else:
            spans.append([s])
    orb = cv2.ORB_create(800)
    events, motion = [], []
    pad = 12
    for span in spans:
        fs = [round(s["start"] * FPS) for s in span]
        fe = round(span[-1]["end"] * FPS)
        base = max(0, fs[0] - pad)
        # seek half a frame early: the first decoded frame is exactly frame `base`
        fr = decode(video, max(0.0, (base - 0.5) / FPS), (fe + pad - base) / FPS)
        if len(fr) < 4:
            continue
        g = cv2.cvtColor(fr.reshape(-1, W, 3), cv2.COLOR_RGB2GRAY).reshape(len(fr), H, W)
        d = np.empty((len(g) - 1, H, W), bool)  # d[i]: changed from frame i to i+1
        glob = np.empty(len(g) - 1, np.float32)
        for i in range(len(g) - 1):
            ad = cv2.absdiff(g[i + 1], g[i])
            d[i] = ad > DIFF_T
            glob[i] = ad.mean()
        cuts = [f - base for f in fs]  # frame index of each shot's first frame
        i0, i1 = cuts[0] + 1, min(len(fr) - 1, fe - base - 1)
        if i1 - i0 < 3:
            continue
        inner = [c for c in cuts[1:] if i0 <= c <= i1]
        ch = d[i0 - 1 : i1].copy()  # changes landing on frames i0..i1
        for c in inner:
            ch[c - i0] = False
        cnt = np.zeros((H, W), np.int32)
        for i in range(i0, i1 + 1):
            if i in inner:
                continue
            cnt += cv2.absdiff(g[i], g[i - 1]) > ACT_T
        busy = (cnt > max(BUSY_MIN, BUSY_SHARE * len(ch))).astype(np.uint8)
        kern = np.ones((2 * BUSY_DILATE + 1, 2 * BUSY_DILATE + 1), np.uint8)
        busy = cv2.dilate(busy, kern) > 0
        free = max(1, int((~busy).sum()))
        px = (ch & ~busy).reshape(len(ch), -1).sum(1)
        e = px / free
        hits = np.where(px >= EV_PX)[0]
        groups = []
        for h in hits:
            if groups and h - groups[-1][-1] <= gap:
                groups[-1].append(h)
            else:
                groups.append([h])

        def tj(j):  # frame j of fr -> seconds
            return (base + j) / FPS

        def shot_of(j):  # index into span of the shot that frame j belongs to
            k = 0
            for n, c in enumerate(cuts):
                if j >= c:
                    k = n
            return k

        edge = i1 - i0 - 1
        groups = [
            gp
            for gp in groups
            if not (len(gp) == 1 and (gp[0] <= 1 or gp[0] >= edge) and e[gp[0]] > 0.6)
        ]
        kept = []
        for gp in groups:
            a, b = gp[0], gp[-1]
            m = (ch[a : b + 1] & ~busy).any(axis=0).astype(np.uint8)
            nc, lab, st, _ = cv2.connectedComponentsWithStats(m, connectivity=8)
            big = [c for c in range(1, nc) if st[c, cv2.CC_STAT_AREA] >= CC_MIN]
            if not big:
                continue
            mk = np.isin(lab, big)
            kept.append((a, b, mk))
        per_shot = {}
        for a, b, mk in kept:
            ys, xs = np.where(mk)
            fa, fb = i0 + a, i0 + b  # frame indices in fr where the change shows
            n = shot_of(fa)
            s = span[n]
            k = per_shot.get(s["id"], 0)
            per_shot[s["id"]] = k + 1
            s_end = cuts[n + 1] if n + 1 < len(cuts) else fe - base
            ev = {
                "shot": s["id"],
                "k": k,
                "layout": s.get("layout"),
                "segment": s.get("segment"),
                "t0": round(tj(fa), 3),
                "t1": round(tj(fb), 3),
                "n_frames": int(b - a + 1),
                "bbox": [
                    round(xs.min() / W, 3),
                    round(ys.min() / H, 3),
                    round((xs.max() + 1) / W, 3),
                    round((ys.max() + 1) / H, 3),
                ],
                "area": round(float(mk.mean()), 4),
                "peak": round(float(e[a : b + 1].max()), 4),
                "from_shot_start_s": round((fa - cuts[n]) / FPS, 3),
                "to_shot_end_s": round((s_end - fb) / FPS, 3),
                "crosses_cut": any(fa < c <= fb for c in inner),
                "span": [x["id"] for x in span] if len(span) > 1 else None,
            }
            # persistent = the box looks different 0.5 s after the event than just before it;
            # settled = it then stays still. A graphic appearing / leaving is both; a gesture is not.
            pre, post = g[max(0, fa - 1)], g[min(i1, fb + 12)]
            later = g[min(i1, fb + 24)]
            ev["persist"] = round(float(cv2.absdiff(post, pre)[mk].mean()), 1)
            ev["settle"] = round(float(cv2.absdiff(later, post)[mk].mean()), 1)
            if ev["area"] < TINY:
                ev["kind"] = "tiny"
            elif ev["persist"] >= 8 and ev["settle"] <= 4:
                ev["kind"] = "graphic_like"
            else:
                ev["kind"] = "motion_like"
            events.append(ev)
            # sheet row
            idx = (
                [max(0, fa - 1)]
                + list(np.unique(np.linspace(fa, fb, min(8, fb - fa + 1)).round().astype(int)))
                + [min(len(fr) - 1, fb + 1)]
            )
            tiles = []
            x0, y0, x1, y1 = int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1
            for j in idx:
                im = cv2.cvtColor(fr[j], cv2.COLOR_RGB2BGR).copy()
                cv2.rectangle(im, (x0, y0), (x1 - 1, y1 - 1), (0, 255, 255), 1)
                im = cv2.resize(im, (240, 135), interpolation=cv2.INTER_AREA)
                cv2.putText(
                    im,
                    f"{tj(j):.2f}",
                    (3, 130),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.38,
                    (0, 255, 0),
                    1,
                    cv2.LINE_AA,
                )
                tiles.append(im)
            crop = cv2.cvtColor(fr[min(len(fr) - 1, fb + 1)][y0:y1, x0:x1], cv2.COLOR_RGB2BGR)
            if crop.size:
                sc = 135 / max(1, crop.shape[0])
                crop = cv2.resize(
                    crop,
                    (max(1, min(480, int(crop.shape[1] * sc))), 135),
                    interpolation=cv2.INTER_CUBIC,
                )
            else:
                crop = np.zeros((135, 10, 3), np.uint8)
            lab = np.zeros((135, 90, 3), np.uint8)
            cv2.putText(
                lab,
                f"#{s['id']}.{k}",
                (3, 30),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.55,
                (255, 255, 255),
                1,
                cv2.LINE_AA,
            )
            cv2.putText(
                lab,
                f"{b - a + 1}f",
                (3, 60),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.55,
                (255, 255, 255),
                1,
                cv2.LINE_AA,
            )
            ev["_row"] = np.hstack([lab] + tiles + [crop])
        # per-shot continuous motion (Ken Burns, push-ins): ORB every 6 frames inside each shot
        for n, s in enumerate(span):
            a0 = cuts[n] + 1
            b0 = (cuts[n + 1] if n + 1 < len(cuts) else fe - base) - 1
            steps = []
            for j in range(max(a0, 1), min(b0, len(g) - 1) - 6, 6):
                r = scale_tx(g[j], g[j + 6], orb)
                if r:
                    steps.append(r)
            sm = {
                "shot": s["id"],
                "layout": s.get("layout"),
                "dur": round(s["end"] - s["start"], 2),
                "busy_frac": round(float(busy.mean()), 3),
                "global_med_diff": round(float(np.median(glob[max(0, a0 - 1) : max(a0, b0)])), 2)
                if b0 > a0
                else None,
                "n_events": per_shot.get(s["id"], 0),
            }
            if steps:
                st = np.array(steps)
                sm["scale_per_sec"] = round(float(np.prod(st[:, 0]) ** (FPS / (6 * len(st)))), 4)
                sm["tx_frac_per_sec"] = round(float(st[:, 1].mean() * FPS / 6 / W), 4)
                sm["ty_frac_per_sec"] = round(float(st[:, 2].mean() * FPS / 6 / H), 4)
            motion.append(sm)
        span_ids = {x["id"] for x in span}
        rows = {}
        for ev in events:
            if ev["shot"] not in span_ids or "_row" not in ev:
                continue
            row = ev.pop("_row")
            # sheets only for what a reviewer needs: things appearing/leaving, and motion inside
            # full-frame graphics / footage (gestures in studio shots are skipped)
            full = (ev["layout"] or "").startswith(("FULL_", "TRANSITION"))
            if ev["kind"] == "graphic_like" or (full and ev["kind"] == "motion_like"):
                lst = rows.setdefault(ev["shot"], [])
                ev["sheet"] = f"shot{ev['shot']:04d}_{len(lst) // 10}.jpg"
                lst.append(row)
        for sid, lst in rows.items():
            for p in range(0, len(lst), 10):
                chunk = lst[p : p + 10]
                wmax = max(r.shape[1] for r in chunk)
                chunk = [
                    np.hstack([r, np.zeros((135, wmax - r.shape[1], 3), np.uint8)]) for r in chunk
                ]
                cv2.imwrite(
                    str(out / "sheets" / f"shot{sid:04d}_{p // 10}.jpg"),
                    np.vstack(chunk),
                    [cv2.IMWRITE_JPEG_QUALITY, 85],
                )
    json.dump(
        events, open(out / "events.json", "w", encoding="utf-8"), ensure_ascii=False, indent=0
    )
    json.dump(
        motion, open(out / "shots_motion.json", "w", encoding="utf-8"), ensure_ascii=False, indent=0
    )
    print(
        "targets",
        len(targets),
        "spans",
        len(spans),
        "events",
        len(events),
        "sheets",
        len(list((out / "sheets").glob("*.jpg"))),
    )


if __name__ == "__main__":
    main()
