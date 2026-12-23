"""publish_prep — 發布線 Slice 1：render 成品 mp4 + 登錄草稿 Release（Q4a）。

設計凍結：`docs/plans/2026-07-26-video-publishing-plan.md` §2 Q4a/Q4b、ADR-055。

    python scripts/publish_prep.py "20260723 謝伯讓"                  # 這集全部 winners
    python scripts/publish_prep.py "20260723 謝伯讓" --cut punch-L5    # 只出這一支

跑完的語意是「**登錄了**」不是「發布了」——系統手上多了檔案 + 草稿
Release（draft），等文案（packaging 交接檔）、等排程、等修修核准。

字幕輸出政策：

- **長片**：沿用主字幕模板內的「Shosho YT」樣式，Resolve render 明確指定
  Burn In；這是長片的發布預設，不需要逐集手動切換
- **短片**：Resolve render **燒不進**字幕（只出 sidecar）——但短片必須燒
  → Resolve 出乾淨畫面，ffmpeg 從 tight SRT 燒（同 QC preview 工法，
  字級按全解析放大）

檔案落點：`<episode>/highlights/exports/<cut_id>.mp4`（短片另保留
`<cut_id>_clean.mp4` 乾淨版供重燒）。CC 字幕直接用
`highlights/srt/<cut_id>_tight_r*.srt` 最新版（已平移 0 起點）。

完整版（`--cut full`）例外：落點是 `<episode>/final/<集數資料夾名>.mp4`（跟封面、標題同一個
上傳包資料夾），旁邊放同名的
上傳字幕 `<集數資料夾名>.srt`＝Editorial Master `master.srt` 的逐位元組複本，以及
podcast 音檔 `<集數資料夾名>.mp3`（從封存的 master.mp4 抽音軌，含片尾音樂尾巴）。
檔名規則的唯一來源是 `shared/export_paths.py`。

執行環境同 longform-cut skill：Resolve Studio 開著、`py -3.10`。
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
sys.stderr.reconfigure(encoding="utf-8")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from run_highlight_cut import FORMAT_LABEL  # noqa: E402

from agents.brook.script_video.editorial_master import (  # noqa: E402
    CANONICAL_ARTIFACTS,
    VERSION_RELATIVE,
    editorial_master_timeline,
)
from agents.usopp.publish_timeline import (  # noqa: E402
    PublishTimelineError,
    load_timeline_map,
    resolve_target,
    verify_duration,
)
from shared.export_paths import (  # noqa: E402
    FULL_CUT_ID,
    export_audio_path,
    export_media_path,
    export_stem,
    export_subtitle_path,
    output_dir,
)

logger = logging.getLogger("publish_prep")

# 短片燒錄字幕樣式：QC preview 用 540 寬 FontSize 14——全解析 1080 寬等比 ×2。
# 樣式盡量貼近 Resolve 直式模板（修修 UAT 後可調）。
SHORT_SUB_STYLE = "FontName=Microsoft JhengHei,FontSize=28,Outline=2,MarginV=84"
RENDER_TIMEOUT_SEC = 3600  # 長片全解析 render 上限（12 分鐘片 + 排隊餘裕）
# 完整版是 60–100 分鐘，固定 3600 秒比素材本身還短——等於要求 render 穩定跑在
# 1.7× realtime 以上才不逾時。改成照素材長度給倍率，並保留原本的下限。
RENDER_TIMEOUT_RATIO = 3.0


def render_timeout_sec(duration_sec: float) -> int:
    """這一支的 render 等待上限：素材長度 × 倍率，但不低於既有的下限。"""
    return max(RENDER_TIMEOUT_SEC, int(duration_sec * RENDER_TIMEOUT_RATIO))


def _load_plan(episode_dir: Path) -> tuple[list[dict], list[dict]]:
    """candidates ＋ 當選名單。**當選名單依 format 分檔，要全部讀進來。**

    2026-08-04 短片線凍結時 `winners.json` 變成只剩長片，短片移到
    `winners.short.json`（分檔的理由見 `run_short_tighten._load_winner`：共用一份
    時寫短片會洗掉長片那筆）。發布線一直只讀 `winners.json`，所以短片跑到這一步
    會得到「不在 winners.json」——製作端做完了，發布端看不到它。

    這裡把 `winners.json` 與 `winners.{long,short}.json` 併起來，同一個 id 以
    per-format 檔為準（那是該 format 自己的權威）。`*.parked.json` 等其他變體
    刻意不收——那些是被擱置的名單，不是當選名單。
    """
    hdir = episode_dir / "highlights"
    cands = json.loads((hdir / "candidates.json").read_text(encoding="utf-8"))["candidates"]
    merged: dict[str, dict] = {}
    for name in ("winners.json", "winners.long.json", "winners.short.json"):
        path = hdir / name
        if not path.is_file():
            continue
        for w in json.loads(path.read_text(encoding="utf-8"))["winners"]:
            merged[str(w["id"])] = w
    if not merged:
        raise SystemExit(f"{hdir} 找不到任何當選名單（winners*.json）")
    return cands, list(merged.values())


def cuts_to_prep(cands: list[dict], winners: list[dict], only: str | None = None) -> list[dict]:
    """要匯出的 cut 清單：winners × candidates join（format/title 來自 candidate）。

    `--cut` 指定不存在的 id fail loud——寧可停下也不要默默出整集
    （嚴禁幻想：id 打錯不是「全出」的授權）。"""
    by_id = {c["id"]: c for c in cands}
    picked = []
    for w in winners:
        if only and w["id"] != only:
            continue
        c = by_id.get(w["id"])
        if c is None:
            raise SystemExit(f"winner {w['id']} 不在 candidates.json——資料不一致，先修")
        picked.append({**c, "rank": w["rank"]})
    if only and not picked:
        raise SystemExit(f"--cut {only} 不在任何 winners*.json 當選名單裡")
    return picked


def timeline_label(cut: dict) -> str:
    """winner id → Resolve timeline 顯示名（雙 id 陷阱：對應必須機器保證）。"""
    return f"{FORMAT_LABEL[cut['format']]}{cut['rank']} - {cut['title']}（緊·導播）"


def full_cut(episode_dir: Path) -> dict:
    """完整版那一支 cut——**來源是 Editorial Master，不是 winners**。

    完整版不是精華挑選的產物，所以它不在 `winners*.json` 也不在 `candidates.json`
    裡，也不該被塞進去（那會讓「當選」這個詞失去意義）。它是哪一條 timeline，
    由 ADR-064 的封存回答：`editorial-master/v1/EDITORIAL-MASTER.json` 的
    `timeline.name`。20260901 蘇予昕的實檔是「20260901 蘇予昕 - 三機 - final」
    ——**不等於集數資料夾名**，所以這個資訊真的只有封存記得，猜不出來。

    `work_title` 用集數名：上架用的標題來自 packaging，`publish_description`
    之後會覆蓋它，這裡只要一個誠實的佔位。
    """
    timeline = editorial_master_timeline(episode_dir)
    if timeline is None:
        raise SystemExit(
            f"{episode_dir.name} 還沒有封存 Editorial Master，完整版沒有可 render 的 timeline。\n"
            f'  先跑：python scripts/podcast_editorial_master.py seal "{episode_dir}" ...'
        )
    return {
        "id": FULL_CUT_ID,
        "format": "long",
        "title": episode_dir.name,
        "rank": 1,
        "editorial_master_timeline": timeline,
    }


def _latest_tight_srt(episode_dir: Path, cut_id: str) -> Path | None:
    # 版本挑選規則只留一份（shared.tight_srt）——審核頁 preview / CC / 短片燒字幕
    # 必須指到同一個檔，否則修修看到的字幕不是實際上架的那份
    from shared.tight_srt import latest_tight_srt

    return latest_tight_srt(episode_dir, cut_id)


def _find_timeline(project, label: str):
    for i in range(1, project.GetTimelineCount() + 1):
        t = project.GetTimelineByIndex(i)
        if t and t.GetName() == label:
            return t
    raise SystemExit(f"timeline「{label}」不存在——先跑完 longform-cut/highlight-cut 製作線")


def _timeline_duration_sec(timeline) -> float:
    fps = float(timeline.GetSetting("timelineFrameRate") or 0)
    if fps <= 0:
        raise SystemExit("timeline frame rate 讀不到——無法驗證長度，不冒險 render")
    frames = timeline.GetEndFrame() - timeline.GetStartFrame() + 1
    return frames / fps


def _pick_timeline(project, episode_dir: Path, cut: dict):
    """挑 render 用的 timeline：對應表優先，並在 render 前複驗長度。

    沒有對應表的舊集數沿用 `winners.json` 的顯示名慣例；一旦該集建了對應表，
    缺項就是硬錯誤——回頭用猜的正是會安靜出錯片的那條路（見
    agents/usopp/publish_timeline.py 的實測表）。
    """
    master = cut.get("editorial_master_timeline")
    if master is not None:
        # 完整版：timeline 名字由封存說了算，不查對應表也不猜顯示名。
        # 封存之後修修又動過 timeline 是常態（他 2026-09-18 裁決：動過就直接
        # overwrite 重新封存），所以這裡**不比對 uid、不比對長度**——他手上那條
        # 就是最高指導原則。
        label = str(master["name"])
        return _find_timeline(project, label), label, None

    timeline_map = load_timeline_map(episode_dir)
    if timeline_map is None:
        label = timeline_label(cut)
        return _find_timeline(project, label), label, None

    try:
        target = resolve_target(timeline_map, cut["id"])
    except PublishTimelineError as exc:
        raise SystemExit(str(exc)) from exc
    timeline = _find_timeline(project, target.timeline)
    try:
        verify_duration(target, _timeline_duration_sec(timeline))
    except PublishTimelineError as exc:
        raise SystemExit(str(exc)) from exc
    logger.info(
        "%s: timeline「%s」對上 plan record %s（%.3fs）",
        cut["id"],
        target.timeline,
        target.plan_id,
        target.expected_duration_sec,
    )
    return timeline, target.timeline, target.plan_id


def _render_mark_out(timeline) -> int:
    """render 的最後一格（MarkOut 含該格）：收在 V1 主畫面的最後一格。

    timeline 尾是所有軌最遠的那一格；字幕軌的量化尾巴會比畫面多一兩格，照
    timeline 尾 render 就是片尾黑底只剩一行字幕（2026-10-07 20260722 李海碩
    長1／長4 preview 實測最後兩格）。實測 Resolve：MarkIn 0／MarkOut 9 出 10 格
    （含尾），item 的 GetEnd() 是不含的下一格。
    """
    end = timeline.GetEndFrame() - 1
    items = timeline.GetItemListInTrack("video", 1) or []
    if not items:
        return end
    return min(end, max(item.GetEnd() for item in items) - 1)


def _render_master(
    project,
    timeline,
    out_dir: Path,
    name: str,
    *,
    burn_subtitles: bool = False,
    end_at_main_picture: bool = False,
) -> Path:
    """Resolve render queue 出全解析 H.264 mp4（timeline 原生解析度）。

    ⚠️ 三道驗證缺一不可（2026-08-11 安吉 SL7 事故）：舊版只檢查「檔案存在嗎」，
    而舊檔本來就在 → render job **Failed 也照樣回報成功**，還把上一版重新登錄
    進 DB。當時的 job error 是：

        A read-only file SL7.mp4 already exists. Please select another file name.

    真正的原因是修修正在審核頁預覽那支影片，`/bridge/publish/media/...` 的
    FileResponse 握著檔案 handle，Resolve 寫不進去。所以：讀 job 狀態
    （**必須在 DeleteRenderJob 之前**）、檔案要存在、而且 mtime 要比 render
    開始時新——三道都過才算數。
    """
    w = int(timeline.GetSetting("timelineResolutionWidth"))
    h = int(timeline.GetSetting("timelineResolutionHeight"))
    # 2026-11-13 20261111 李惠貞：先前算過純音訊（Wave／Audio Only）後，這行會靜默失敗、
    # codec 停在 APVYUV422_10，master.mp4 只剩聲音被 seal 擋下。失敗就先載入內建
    # 「H.264 Master」重設，再設一次；還是不行就停，不要算出錯的檔。
    if not project.SetCurrentRenderFormatAndCodec("mp4", "H264"):
        project.LoadRenderPreset("H.264 Master")
        if not project.SetCurrentRenderFormatAndCodec("mp4", "H264"):
            current = project.GetCurrentRenderFormatAndCodec()
            raise SystemExit(f"無法把 render 格式設成 mp4/H264（目前 {current}）")
    # ExportVideo／ExportAudio 必須明設：沒設就繼承 Deliver 頁當下的 preset。
    # 2026-10-02 20260722 李海碩：修修剛在 Deliver 頁用「Audio Only」匯 podcast mp3，
    # master.mp4 跟著變成純音訊，Editorial Master seal 擋在「must contain both
    # video and audio streams」。
    settings = {
        "ExportVideo": True,
        "ExportAudio": True,
        "MarkIn": timeline.GetStartFrame(),
        # 精華 cut 收在 V1 主畫面；Editorial Master seal 不收——那是修修自己剪的
        # timeline，V2 片尾卡或蓋過黑底的配樂可能本來就比 V1 長。
        "MarkOut": _render_mark_out(timeline) if end_at_main_picture else timeline.GetEndFrame(),
        "TargetDir": str(out_dir),
        "CustomName": name,
        "FormatWidth": w,
        "FormatHeight": h,
    }
    if burn_subtitles:
        settings.update({"ExportSubtitle": True, "SubtitleFormat": "BurnIn"})
    project.SetRenderSettings(settings)
    out = out_dir / f"{name}.mp4"
    before_mtime = out.stat().st_mtime if out.exists() else 0.0

    jid = project.AddRenderJob()
    if not jid:
        raise SystemExit("AddRenderJob 失敗")
    project.StartRendering([jid], isInteractiveMode=False)
    # 逾時上限照素材長度給。讀不到長度不該讓 render 掛掉——退回原本的固定下限，
    # 那是這裡本來就有的行為。
    try:
        timeout = render_timeout_sec(_timeline_duration_sec(timeline))
    except (SystemExit, AttributeError, KeyError, TypeError, ValueError):
        timeout = RENDER_TIMEOUT_SEC
    for _ in range(timeout // 2):
        if not project.IsRenderingInProgress():
            break
        time.sleep(2)
    else:
        raise SystemExit(f"render 逾時（>{timeout}s）")

    status = project.GetRenderJobStatus(jid) or {}
    project.DeleteRenderJob(jid)  # 狀態一定要在刪 job 前讀
    job_status = status.get("JobStatus")
    if job_status and job_status != "Complete":
        raise SystemExit(
            f"render job {job_status}: {status.get('Error') or '(Resolve 沒給錯誤訊息)'}"
            f"\n  → 「read-only file already exists」通常是**有人正握著這個檔**："
            f"審核頁在預覽這支影片、或播放器開著 {out.name}。關掉再重跑。"
        )
    if not out.exists():
        raise SystemExit(f"render 完成但檔案不存在: {out}")
    if out.stat().st_mtime <= before_mtime:
        raise SystemExit(
            f"render 回報完成但 {out.name} 沒有更新（mtime 沒變）——舊檔還在原地。"
            f"\n  → 同上：檔案被佔用時 Resolve 會靜默失敗，不要拿舊檔當新成品。"
        )
    return out


def _set_subtitle_tracks(resolve, timeline, enabled: bool) -> int:
    """開/關全部字幕軌（長片 Q4b：成品不燒字幕）。回軌數供 log。

    ⚠️ Resolve 在 **deliver page** 上 SetTrackEnable 會靜默 no-op（回 True 但
    狀態不變，GetIsTrackEnabled 讀值也不可信）——2026-08-07 安吉三支長片
    render 完 finally 恢復失效，SL4/SL3 字幕軌卡在關閉。先切 edit page、
    設完複讀驗證，不符 fail loud。
    """
    resolve.OpenPage("edit")
    n = int(timeline.GetTrackCount("subtitle") or 0)
    for i in range(1, n + 1):
        timeline.SetTrackEnable("subtitle", i, enabled)
    bad = [i for i in range(1, n + 1) if bool(timeline.GetIsTrackEnabled("subtitle", i)) != enabled]
    if bad:
        raise SystemExit(f"字幕軌 {bad} 設 enabled={enabled} 未生效——timeline/page 狀態異常，先查")
    return n


def _burn_short_subs(clean: Path, srt: Path, out: Path) -> None:
    """短片 ffmpeg 燒字幕（Resolve render 燒不進——十七輪實測）。"""
    proc = subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-i",
            clean.name,
            "-vf",
            f"subtitles={srt.name}:force_style='{SHORT_SUB_STYLE}'",
            "-c:v",
            "libx264",
            "-crf",
            "17",
            "-preset",
            "slow",
            "-c:a",
            "copy",
            out.name,
        ],
        cwd=str(clean.parent),
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0 or not out.exists():
        raise SystemExit(f"短片字幕燒錄失敗: {(proc.stderr or '')[-300:]}")


def _covers_full_transcript(episode_dir: Path, cut_id: str) -> bool:
    """這支短片的字卡是不是已經承接了全部逐字稿（mode B，ADR-067）。

    是的話**不可以再燒字幕**——字卡逐子句把整份逐字稿放上畫面了，燒字幕會讓
    同一句話同時出現在字卡與字幕上。這個判準只認字卡企劃自己宣告的欄位，不猜。
    """
    plan = episode_dir / "highlights/tighten" / f"{cut_id}_titles.json"
    if not plan.is_file():
        return False
    try:
        return bool(json.loads(plan.read_text(encoding="utf-8")).get("covers_full_transcript"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return False


def _probe(path: Path) -> tuple[float, int]:
    out = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "csv=p=0",
            str(path),
        ],
        capture_output=True,
        text=True,
        timeout=30,
    ).stdout.strip()
    try:
        dur = float(out)
    except ValueError:
        dur = 0.0
    return dur, path.stat().st_size


def _master_srt(episode_dir: Path) -> Path:
    """完整版的上傳字幕來源：Editorial Master 封存的 `master.srt`。"""
    return Path(episode_dir) / VERSION_RELATIVE / CANONICAL_ARTIFACTS["subtitles"]


def _master_media(episode_dir: Path) -> Path:
    """Editorial Master 封存的 `master.mp4`：整條 timeline，含片尾音樂尾巴。"""
    return Path(episode_dir) / VERSION_RELATIVE / CANONICAL_ARTIFACTS["media"]


def _extract_podcast_mp3(video: Path, target: Path) -> Path:
    """封存母帶的音軌 → podcast mp3（320k／48 kHz／stereo，同 Kelly Tsai 集上架規格）。

    來源是 `master.mp4`，不是上傳用 mp4：上傳版算到主畫面最後一格就停
    （20261111 李惠貞 少 2.66 秒），會切掉片尾音樂的尾巴；master.mp4 是整條 timeline。
    也不叫 Resolve 另算純音訊：2026-11-13 先在 Resolve 算 Wave 之後，render 格式
    卡在非 H264，Editorial Master seal 算出只有聲音的 master.mp4。
    """
    temporary = target.with_name(f".{target.name}.{os.getpid()}.tmp.mp3")
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-i",
            str(video),
            "-vn",
            "-c:a",
            "libmp3lame",
            "-b:a",
            "320k",
            "-ar",
            "48000",
            "-ac",
            "2",
            str(temporary),
        ],
        check=True,
    )
    os.replace(temporary, target)
    return target


def _copy_upload_srt(source: Path, target: Path) -> Path:
    """逐位元組複製，先寫暫存檔再 replace——不留半份字幕給上傳端撿。"""
    temporary = target.with_name(target.name + f".{os.getpid()}.tmp")
    shutil.copyfile(source, temporary)
    os.replace(temporary, target)
    return target


def export_cut(resolve, project, episode_dir: Path, cut: dict) -> dict:
    """單支 cut：render →（短片燒字幕）→ 成品（路徑與檔名見 shared/export_paths）。"""
    cid = cut["id"]
    is_full = cid == FULL_CUT_ID
    master_srt = _master_srt(episode_dir) if is_full else None
    if master_srt is not None and not master_srt.is_file():
        # render 前就擋：完整版 render 一次一兩個小時，跑完才發現沒字幕可上傳是白工。
        raise SystemExit(f"完整版缺上傳字幕來源 {master_srt}——Editorial Master 封存不完整，先修")
    timeline, label, plan_id = _pick_timeline(project, episode_dir, cut)
    project.SetCurrentTimeline(timeline)
    out_dir = output_dir(episode_dir, cid)
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = export_stem(episode_dir, cid)
    upload_srt: Path | None = None
    podcast_mp3: Path | None = None
    if is_full:
        # 音檔先出、影像後出（修修 2026-11-27）：mp3 只需要 seal 好的 master.mp4，
        # 不必排在一兩小時的燒字幕 render 後面——podcast 平台可以先上。
        podcast_mp3 = _extract_podcast_mp3(
            _master_media(episode_dir), export_audio_path(episode_dir)
        )
        logger.info("%s: podcast 音檔 %s（先於影像 render）", cid, podcast_mp3.name)

    if cut["format"] == "long":
        # 長片發布預設：DRT 攜帶 Shosho YT 樣式，Resolve 明確燒進成品。
        n = _set_subtitle_tracks(resolve, timeline, True)
        logger.info("%s: 長片——啟用 %d 條 Shosho YT 字幕軌並 Burn In", cid, n)
        # 完整版是修修自己剪的 timeline，照整條算（同 Editorial Master seal）：片尾配樂本來就
        # 比最後一格畫面長。2026-11-13 20261111 李惠貞 A2 的片尾音樂比 V1 多 80 格，收在主畫面
        # 等於把音樂尾巴切掉 2.67 秒（Kelly Tsai 集同樣少 2.62 秒）。精華 cut 才收在主畫面。
        final = _render_master(
            project,
            timeline,
            out_dir,
            stem,
            burn_subtitles=True,
            end_at_main_picture=not is_full,
        )
        if master_srt is not None:
            # 完整版上傳的是「<集數名>.mp4＋<集數名>.srt」這一對；字幕就是封存的
            # master.srt，不重抽、不改寫（CC 跟 Editorial Master 必須是同一份）。
            upload_srt = _copy_upload_srt(master_srt, export_subtitle_path(episode_dir, cid))
            logger.info("%s: 上傳字幕 %s ← %s", cid, upload_srt.name, master_srt)
    elif _covers_full_transcript(episode_dir, cid):
        # mode B（ADR-067）：字卡逐子句承接**全部**逐字稿，字卡就是文字層。
        # 再燒一層字幕＝同一句話在畫面上出現兩次。sidecar SRT 仍然出，
        # 那是 YouTube CC（無障礙與 SEO），跟燒進畫面是兩回事。
        final = _render_master(project, timeline, out_dir, cid, end_at_main_picture=True)
        logger.info("%s: 短片 mode B——字卡即文字層，不燒字幕", cid)
    else:
        srt = _latest_tight_srt(episode_dir, cid)
        if srt is None:
            raise SystemExit(f"{cid} 沒有 tight SRT——沒有字卡承接就必須燒字幕（Q4b）")
        clean = _render_master(project, timeline, out_dir, f"{cid}_clean", end_at_main_picture=True)
        final = export_media_path(episode_dir, cid)
        shutil.copy(srt, out_dir / f"{cid}.srt")
        logger.info("%s: 短片——ffmpeg 燒字幕（%s）", cid, srt.name)
        _burn_short_subs(clean, out_dir / f"{cid}.srt", final)

    dur, size = _probe(final)
    srt_path = upload_srt if is_full else _latest_tight_srt(episode_dir, cid)
    return {
        "cut_id": cid,
        "format": cut["format"],
        "work_title": cut["title"],
        "file": str(final),
        "duration_sec": round(dur, 2),
        "file_bytes": size,
        "cc_srt": str(srt_path) if srt_path else None,
        "podcast_mp3": str(podcast_mp3) if podcast_mp3 else None,
        "timeline": label,
        # 這支成品是哪一版 plan record 的內容。重鑄一份 plan 可以不改變片長
        # （移一支 b-roll、拿掉另一支，長度分毫不差），長度護欄看不出差別；
        # 沒有這個欄位，下一次核准會直接沿用舊畫面（2026-08-29 long3 就是這樣）。
        #
        # ⚠️ 欄位名是 `plan_id` 不是 `release_id`——`release_id` 在這支 script 裡
        # 另有所指（`register_release` 回的 DB 列 id，下面會寫進同一個 dict）。
        # ADR-069 把身分從 `release_id` 改名成 `plan_id` 時這裡漏改，於是
        # `_pick_timeline` 讀 `target.release_id` 直接 AttributeError，整條
        # publish_prep 對「有對應表的集數」全掛；就算補上，第 414 行也會拿 DB 列 id
        # 把它蓋掉。`export_matches_plan_record` 讀的是 `plan_id`（舊檔 fallback
        # `release_id`），拿到數字就永遠對不上、永遠重 render。
        "plan_id": plan_id,
    }


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description="發布線 Slice 1：render 成品 + 登錄草稿 Release")
    parser.add_argument("episode", help="episode 資料夾（G:\\footages\\...）")
    parser.add_argument("--cut", help="只出這一支（winner id，如 punch-L5）")
    parser.add_argument(
        "--render-only",
        action="store_true",
        help="只由 Resolve 匯出並寫 receipt；DB 登錄交給 Web App 的相容 Python",
    )
    parser.add_argument("--receipt", type=Path, help="--render-only 的 JSON receipt 落點")
    parser.add_argument("--attempt-id", help="Web background attempt identity")
    args = parser.parse_args(argv)
    if args.render_only != bool(args.receipt):
        raise SystemExit("--render-only 與 --receipt 必須一起使用")
    if bool(args.attempt_id) != bool(args.receipt):
        raise SystemExit("--attempt-id 與 --receipt 必須一起使用")

    episode_dir = Path(args.episode)
    if not episode_dir.exists():
        raise SystemExit(f"episode 不存在: {episode_dir}")
    if args.cut == FULL_CUT_ID:
        # 完整版走 Editorial Master，完全繞過 winners/candidates。不指定 --cut 時
        # 不含完整版：「全出」的意思是把當選的精華出完，不是順便出一支 90 分鐘的。
        cuts = [full_cut(episode_dir)]
    else:
        cands, winners = _load_plan(episode_dir)
        cuts = cuts_to_prep(cands, winners, args.cut)

    from build_resolve_project import connect_resolve  # Resolve 依賴延後 import

    if not args.render_only:
        from shared.release_store import ensure_target, register_release

    resolve = connect_resolve()
    pm = resolve.GetProjectManager()
    project = pm.GetCurrentProject()
    if project is None or project.GetName() != episode_dir.name:
        project = pm.LoadProject(episode_dir.name)
    if project is None:
        raise SystemExit(f"project「{episode_dir.name}」不存在")

    results = []
    for cut in cuts:
        info = export_cut(resolve, project, episode_dir, cut)
        if not args.render_only:
            release_id = register_release(
                episode_dir.name,
                info["cut_id"],
                info["format"],
                info["file"],
                work_title=info["work_title"],
                file_bytes=info["file_bytes"],
                duration_sec=info["duration_sec"],
            )
            target_id = ensure_target(release_id, "youtube")
            info["release_id"] = release_id
            info["youtube_target_id"] = target_id
            logger.info(
                "登錄 release #%d（%s）→ youtube target #%d（draft）",
                release_id,
                info["cut_id"],
                target_id,
            )
        results.append(info)

    payload = {
        "status": "rendered" if args.render_only else "registered",
        "episode": episode_dir.name,
        "count": len(results),
        "cuts": results,
        "attempt_id": args.attempt_id,
        "exit_code": 0,
    }
    if args.receipt:
        args.receipt.parent.mkdir(parents=True, exist_ok=True)
        temporary = args.receipt.with_suffix(args.receipt.suffix + f".{os.getpid()}.tmp")
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        os.replace(temporary, args.receipt)
    print(json.dumps(payload, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
