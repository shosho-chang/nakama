# -*- coding: utf-8 -*-
"""Turn the layout triage of a new episode into the inputs build_transcript.py reads.

Usage: python -I triage_to_review.py <A> <triage.yaml> <review_dir>
Reads A/cams.json (triage_sheets.py) and the triage YAML (triage_brief.md).
Writes A/auto_labels.json [{id, label, sim}] for every shot with a camera, and
       review_dir/out_triage_batch0.yaml: one review-format record per shot the triage listed
       (graphics, B-roll, transitions, camera fixes). Fields the triage does not fill (trigger,
       sync, motion) stay empty; confidence = "triage".
"""

import json
import sys
from pathlib import Path

import yaml

CAM = {
    "G_FRONT": "G_FRONT_MS",
    "G_34": "G_34_CU",
    "G_SIDE": "G_SIDE_WIDE",
    "H_FRONT": "H_FRONT_MS",
    "H_34": "H_34_CU",
    "WIDE": "WIDE_MASTER",
    "AD_SET": "AD_SET",
    "OTS_TO_GUEST": "OTS_TO_GUEST",
    "OTS_TO_HOST": "OTS_TO_HOST",
    "TABLE_INSERT": "TABLE_INSERT",
    "NONE": "NONE",
}
NO_PERSON = {"FULL_GRAPHIC", "FULL_BROLL", "TRANSITION", "BLACK"}


def main():
    A, tri, rev = Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3])
    rev.mkdir(parents=True, exist_ok=True)
    cams = json.load(open(A / "cams.json"))
    t = yaml.safe_load(open(tri, encoding="utf-8"))
    auto = [
        {"id": int(i), "label": CAM[v["cam"]], "sim": v["src"]}
        for i, v in cams.items()
        if v.get("cam")
    ]
    json.dump(sorted(auto, key=lambda x: x["id"]), open(A / "auto_labels.json", "w"), indent=0)
    recs = []
    for r in t["shots"]:
        i = int(r["id"])
        lay = r.get("layout") or "STUDIO_PLAIN"
        cam = r.get("camera_fix") or (cams.get(str(i)) or {}).get("cam")
        if lay == "AD":
            lay, cam = "STUDIO_PLAIN", cam or "AD_SET"
        if lay in NO_PERSON and not r.get("camera_fix"):
            cam = "NONE"
        cam = CAM.get(cam, cam) if cam else "NONE"
        recs.append(
            {
                "id": i,
                "layout": lay,
                "camera": cam,
                "elements": r.get("elements") or [],
                "description_zh": r.get("note_zh", ""),
                "on_screen_text": r.get("text", ""),
                "trigger": "",
                "sync": "",
                "motion": "",
                "confidence": "triage",
                "notes": "",
            }
        )
    recs.sort(key=lambda x: x["id"])
    with open(rev / "out_triage_batch0.yaml", "w", encoding="utf-8") as f:
        yaml.safe_dump(recs, f, allow_unicode=True, sort_keys=False)
    print("auto labels", len(auto), "triage records", len(recs))


if __name__ == "__main__":
    main()
