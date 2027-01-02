# 漫畫的 3D 格：請 GPT-6.3 Astra 寫場景程式 → HyperFrames 渲染 → 把畫面給它看、讓它自己修
#   python -I tools/astra_scene.py <工作資料夾> <需求.txt> [參考圖 ...]
#   python -I tools/astra_scene.py <工作資料夾> --note <修改意見.txt> [參考圖 ...]  接著改一輪
#   在 explainer 資料夾裡跑；工作資料夾放在 repo 外面。成品：<工作資料夾>/r<輪>/scene.html、shot.mp4
#   需求範例：storyboards/prompts/3d/stairs.txt；成品範例：compositions/comic3d_stairs.html
#   每支場景的費用累計在 state.json，超過 CAP 之前就停（送出前用最壞情況估）
import argparse
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")  # Windows 導到檔案時預設 cp1252，印中文會當掉

MODEL, CAP, ROUNDS, MAX_OUT = "gpt-6.3-astra", 15.0, 3, 60000
# 2026-12-31 OpenAI pricing，每 token：沒命中快取的輸入用寫入快取價 $10/1M 算，寧可高估
PRICE_IN, PRICE_CACHED, PRICE_OUT = 10 / 1e6, 0.4 / 1e6, 40 / 1e6
REVIEW = """Here is your shot as rendered: frames in order, 0.6 s apart, then a contact sheet with
every 5th frame. Judge it as an animation director would, against the brief and the reference.
Fix the biggest problems first and return the complete new HTML in the same format.
If nothing important is left to improve, answer with the single word DONE and no code."""

# 版本跟其他渲染同一個來源：video/package.json
package = json.loads(Path("../../package.json").read_text("utf-8"))
HYPERFRAMES = "hyperframes@" + package["dependencies"]["hyperframes"]

ap = argparse.ArgumentParser()
ap.add_argument("work", type=Path)
ap.add_argument("files", nargs="*", type=Path, help="需求.txt，後面接參考圖")
ap.add_argument("--note", type=Path, help="看過成品後的修改意見")
args = ap.parse_args()
work = args.work.resolve()
brief, refs = (args.note, args.files) if args.note else (args.files[0], args.files[1:])

proj, state_file = work / "proj", work / "state.json"
state = {"spent": 0.0, "prev": None, "pending": None, "calls": []}
if state_file.exists():
    state = json.loads(state_file.read_text("utf-8"))
if state["pending"]:
    sys.exit(f"上次中斷在 {state['pending']}：先用這個編號 GET /v1/responses 取回，不要重送")
if bool(args.note) != bool(state["prev"]):
    sys.exit("新場景要用新的工作資料夾；--note 只能接在跑過的工作資料夾後面")
if not proj.exists():
    for d in ("kit", "heads", "character", "brand", "fonts", "vendor"):
        shutil.copytree(Path("assets") / d, proj / "assets" / d)
    (proj / "compositions").mkdir()
    for f in ("hyperframes.json", "meta.json", "package.json"):
        shutil.copy2(f, proj / f)


def save() -> None:
    state_file.write_text(json.dumps(state, ensure_ascii=False, indent=1), "utf-8")


def text(s: str) -> dict:
    return {"type": "input_text", "text": s}


def image(p: Path) -> dict:
    kind = "png" if p.suffix.lower() == ".png" else "jpeg"
    data = base64.b64encode(p.read_bytes()).decode()
    return {
        "type": "input_image",
        "detail": "high",
        "image_url": f"data:image/{kind};base64,{data}",
    }


def api(method: str, path: str, body: dict | None = None) -> dict:
    key = next(
        line.split("=", 1)[1].strip().strip('"')
        for line in open(r"E:\nakama\.env", encoding="utf-8")
        if line.startswith("OPENAI_API_KEY=")
    )
    req = urllib.request.Request(
        "https://api.openai.com/v1/" + path,
        method=method,
        data=json.dumps(body).encode() if body else None,
        headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
    )
    try:
        return json.load(urllib.request.urlopen(req, timeout=180))
    except urllib.error.HTTPError as e:
        sys.exit(f"API {e.code}: {e.read().decode()[:1500]}")


def ask(content: list[dict]) -> str | None:
    last = state["calls"][-1] if state["calls"] else {"in": 0, "out": 0}
    worst = (last["in"] + last["out"] + 60000) * PRICE_IN + MAX_OUT * PRICE_OUT
    if state["spent"] + worst > CAP:
        print(f"停：已花 ${state['spent']:.2f}，再一輪最壞 ${worst:.2f}，會超過 ${CAP}")
        return None
    body = {
        "model": MODEL,
        "input": [{"role": "user", "content": content}],
        "reasoning": {"effort": "high"},
        "max_output_tokens": MAX_OUT,
        "background": True,
        "store": True,
    }
    if state["prev"]:
        body["previous_response_id"] = state["prev"]
    r = api("POST", "responses", body)
    state["pending"] = r["id"]
    save()
    while r["status"] in ("queued", "in_progress"):
        time.sleep(10)
        r = api("GET", "responses/" + r["id"])
    u = r.get("usage") or {}
    tokens_in, tokens_out = u.get("input_tokens", 0), u.get("output_tokens", 0)
    cached = (u.get("input_tokens_details") or {}).get("cached_tokens", 0)
    usd = (tokens_in - cached) * PRICE_IN + cached * PRICE_CACHED + tokens_out * PRICE_OUT
    state.update(prev=r["id"], pending=None, spent=state["spent"] + usd)
    state["calls"].append(
        {"status": r["status"], "in": tokens_in, "out": tokens_out, "usd": round(usd, 4)}
    )
    save()
    print(f"第 {len(state['calls'])} 輪 {r['status']} ${usd:.2f}，累計 ${state['spent']:.2f}")
    return "".join(
        c.get("text", "")
        for o in r.get("output", [])
        if o["type"] == "message"
        for c in o["content"]
    )


def render(html: str, out: Path) -> tuple[bool, str]:
    (proj / "compositions/scene.html").write_text(html, "utf-8")
    mp4 = out / "shot.mp4"
    cmd = ["npx.cmd" if os.name == "nt" else "npx", "--yes", HYPERFRAMES, "render", "."]
    cmd += ["-c", "compositions/scene.html", "-o", str(mp4), "--fps", "30000/1001"]
    cmd += ["-q", "standard", "--no-browser-gpu"]
    p = subprocess.run(
        cmd, cwd=proj, capture_output=True, encoding="utf-8", errors="replace", timeout=1500
    )
    log = p.stdout + p.stderr
    (out / "render.log").write_text(log, "utf-8")
    bad = [x[:400] for x in log.splitlines() if re.search(r"error|exception|failed", x, re.I)]
    if p.returncode or not mp4.exists():
        return False, "\n".join(bad)[-2500:] or log[-2500:]
    for vf, name in (
        (r"select=not(mod(n\,18)),scale=960:-1", "f%02d.jpg"),
        (r"select=not(mod(n\,5)),scale=320:-1,tile=6x7", "sheet.jpg"),
    ):
        cmd = ["ffmpeg", "-v", "error", "-y", "-i", str(mp4), "-vf", vf, "-fps_mode", "vfr"]
        subprocess.run([*cmd, "-q:v", "3", str(out / name)], check=True)
    return True, "\n".join(bad)[-2500:]


content = [text(brief.read_text("utf-8")), *map(image, refs)]
for _ in range(1 if args.note else ROUNDS):
    answer = ask(content)
    if answer is None or answer.strip().startswith("DONE"):
        break
    out = work / f"r{len(state['calls'])}"
    out.mkdir(parents=True, exist_ok=True)
    (out / "answer.txt").write_text(answer, "utf-8")
    found = re.search(r"```html\s*\n(.*?)\n```", answer, re.S)
    if not found:
        content = [text("No complete ```html block arrived. Return the complete HTML file.")]
        continue
    (out / "scene.html").write_text(found.group(1), "utf-8")
    ok, log = render(found.group(1), out)
    if not ok:
        content = [text("The render failed. Fix it and return the complete HTML. Log:\n" + log)]
        continue
    print("成品", out / "shot.mp4")
    content = [text(REVIEW + ("\nThe renderer logged:\n" + log if log else ""))]
    content += [image(p) for p in sorted(out.glob("f*.jpg"))[:15]] + [image(out / "sheet.jpg")]
