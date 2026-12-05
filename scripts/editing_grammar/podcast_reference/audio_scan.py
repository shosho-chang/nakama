# -*- coding: utf-8 -*-
# ruff: noqa: E501
"""Music beds and sound effects: Demucs (vocals vs rest) + PANNs frame-wise tagging, CPU only.

Needs a separate env with torch 2.0 CPU + demucs 4.0.1 + panns_inference (see README).

Usage: <audio-env python> -I audio_scan.py <video> <A> [--skip-sep]
Writes A/audio/{mix.wav, sep/htdemucs/mix/{vocals,no_vocals}.wav}, A/audio/env.npz
       A/audio/audio_events.json: {music: [...], sfx: [...], params}
       A/audio/sfx_sheets/*.jpg: spectrogram strips of every SFX candidate for visual checking
"""

import json
import subprocess
import sys
from pathlib import Path

import numpy as np

HOP = 0.02  # envelope hop, s
INTEREST = [
    "Music",
    "Whoosh, swoosh, swish",
    "Thump, thud",
    "Bang",
    "Boom",
    "Ding",
    "Chime",
    "Click",
    "Beep, bleep",
    "Tick",
    "Clicking",
    "Camera",
    "Swoosh",
    "Sound effect",
    "Typing",
    "Cash register",
    "Bell",
    "Glass",
    "Pop",
    "Drum",
    "Bass drum",
    "Cymbal",
    "Synthesizer",
    "Piano",
    "Strings",
    "Applause",
    "Laughter",
]


def db(x):
    return 20 * np.log10(np.maximum(x, 1e-6))


def rms_env(y, sr):
    h = int(sr * HOP)
    n = len(y) // h
    return np.sqrt((y[: n * h].reshape(n, h) ** 2).mean(1))


def load_mono(p, sr):
    import librosa

    y, _ = librosa.load(str(p), sr=sr, mono=True)
    return y.astype(np.float32)


def main():
    video, A = sys.argv[1], Path(sys.argv[2])
    au = A / "audio"
    au.mkdir(parents=True, exist_ok=True)
    mix = au / "mix.wav"
    if not mix.exists():
        subprocess.run(
            [
                "ffmpeg",
                "-hide_banner",
                "-v",
                "error",
                "-y",
                "-i",
                video,
                "-vn",
                "-ac",
                "2",
                "-ar",
                "44100",
                str(mix),
            ],
            check=True,
        )
    sep = au / "sep" / "htdemucs" / "mix"
    if "--skip-sep" not in sys.argv and not (sep / "no_vocals.wav").exists():
        subprocess.run(
            [
                sys.executable,
                "-m",
                "demucs",
                "--two-stems",
                "vocals",
                "-n",
                "htdemucs",
                "-d",
                "cpu",
                "-j",
                "4",
                "-o",
                str(au / "sep"),
                str(mix),
            ],
            check=True,
        )
    sr = 16000
    voc, rest, full = (
        load_mono(sep / "vocals.wav", sr),
        load_mono(sep / "no_vocals.wav", sr),
        load_mono(mix, sr),
    )
    ev, er, em = db(rms_env(voc, sr)), db(rms_env(rest, sr)), db(rms_env(full, sr))
    np.savez_compressed(au / "env.npz", vocals=ev, rest=er, mix=em, hop=HOP)

    # PANNs frame-wise tagging on the non-vocal stem (32 kHz, 10 ms frames)
    import librosa
    import torch
    from panns_inference import SoundEventDetection, labels

    torch.set_num_threads(8)
    sed = SoundEventDetection(checkpoint_path=None, device="cpu")
    y32 = librosa.resample(rest, orig_sr=sr, target_sr=32000)
    chunk = 32000 * 60
    probs = []
    for a in range(0, len(y32), chunk):
        p = sed.inference(y32[None, a : a + chunk])[0]  # (frames, 527), 100 frames/s
        probs.append(p)
    P = np.concatenate(probs, 0)
    idx = {n: labels.index(n) for n in INTEREST if n in labels}
    np.savez_compressed(
        au / "panns_interest.npz", **{n: P[:, i].astype(np.float16) for n, i in idx.items()}
    )
    top_all = np.argsort(-P.mean(0))[:25]
    music_p = P[:, idx["Music"]]
    # 20 ms grid for music prob
    mp = music_p[: (len(music_p) // 2) * 2].reshape(-1, 2).max(1)
    n = min(len(mp), len(er), len(ev))
    mp, er_, ev_ = mp[:n], er[:n], ev[:n]

    # ---- music beds: rest-stem energy present and Music probable, smoothed over 1 s, >= 2 s long
    k = int(1.0 / HOP)
    sm = np.convolve((mp > 0.25) & (er_ > -50), np.ones(k) / k, mode="same") > 0.5
    music = []
    i = 0
    while i < n:
        if sm[i]:
            j = i
            while j < n and sm[j]:
                j += 1
            if (j - i) * HOP >= 2.0:
                seg_r, seg_v = er_[i:j], ev_[i:j]
                speech = seg_v > -35
                music.append(
                    {
                        "t0": round(i * HOP, 2),
                        "t1": round(j * HOP, 2),
                        "dur": round((j - i) * HOP, 2),
                        "music_db_median": round(float(np.median(seg_r)), 1),
                        "music_db_under_speech": round(float(np.median(seg_r[speech])), 1)
                        if speech.sum() > 25
                        else None,
                        "music_db_no_speech": round(float(np.median(seg_r[~speech])), 1)
                        if (~speech).sum() > 25
                        else None,
                        "speech_db_median": round(float(np.median(seg_v[speech])), 1)
                        if speech.sum() > 25
                        else None,
                        "speech_share": round(float(speech.mean()), 2),
                        "music_prob_mean": round(float(mp[i:j].mean()), 2),
                    }
                )
            i = j
        else:
            i += 1

    # ---- SFX candidates: onsets in the non-vocal stem (>= 9 dB jump over the previous 0.5 s floor)
    sfx = []
    base = np.array(
        [np.percentile(er_[max(0, t - 25) : t], 30) if t > 0 else er_[0] for t in range(n)]
    )
    cand = np.where((er_ - base > 9) & (er_ > -48))[0]
    last = -1e9
    for t in cand:
        if t * HOP - last < 0.4:
            continue
        last = t * HOP
        a, b = int(t * HOP * 100), int((t * HOP + 0.6) * 100)
        win = P[a:b]
        if not len(win):
            continue
        top = np.argsort(-win.max(0))[:3]
        sfx.append(
            {
                "t": round(t * HOP, 2),
                "rise_db": round(float(er_[t] - base[t]), 1),
                "level_db": round(float(er_[t : t + 15].max()), 1),
                "speech_db": round(float(ev_[t]), 1),
                "in_music_bed": bool(sm[t]),
                "top": [[labels[c], round(float(win[:, c].max()), 2)] for c in top],
            }
        )
    out = {
        "params": {"hop": HOP, "music_prob": 0.25, "rest_db_floor": -50, "sfx_rise_db": 9},
        "rest_db_percentiles_p10_p50_p90": [
            round(float(x), 1) for x in np.percentile(er_, [10, 50, 90])
        ],
        "speech_db_median": round(float(np.median(ev_[ev_ > -35])), 1),
        "top_classes_mean": [[labels[c], round(float(P[:, c].mean()), 3)] for c in top_all],
        "music": music,
        "sfx": sfx,
    }
    json.dump(
        out, open(au / "audio_events.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1
    )

    # spectrogram strips for visual checking
    import cv2

    sh = au / "sfx_sheets"
    sh.mkdir(exist_ok=True)
    rows = []
    for s in sfx:
        a, b = int(max(0, s["t"] - 1.0) * sr), int((s["t"] + 2.0) * sr)
        S = librosa.amplitude_to_db(
            np.abs(librosa.stft(rest[a:b], n_fft=1024, hop_length=128)), ref=1.0
        )
        S = np.clip((S + 80) / 80, 0, 1)[::-1]
        img = cv2.applyColorMap((S * 255).astype(np.uint8), cv2.COLORMAP_MAGMA)
        img = cv2.resize(img, (600, 160))
        x = int(600 * 1.0 / 3.0)
        cv2.line(img, (x, 0), (x, 159), (0, 255, 0), 1)
        cv2.putText(
            img,
            f"{s['t']:.2f}s {s['top'][0][0][:22]} {s['top'][0][1]}",
            (4, 14),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.42,
            (255, 255, 255),
            1,
            cv2.LINE_AA,
        )
        rows.append(img)
    for p in range(0, len(rows), 12):
        cv2.imwrite(str(sh / f"sfx_{p // 12:03d}.jpg"), np.vstack(rows[p : p + 12]))
    print("music beds", len(music), "sfx candidates", len(sfx))


if __name__ == "__main__":
    main()
