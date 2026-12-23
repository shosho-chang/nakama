"""他說「定稿了」之後，我第一件事跑這支。

**這不是按鈕**（修修 2026-09-10：「現在不要有按鈕可以按了，我要直接跟你講」）。
觸發是他那句話；這支只是把「這一集現在到哪裡、接下來該平行派什麼」一次算清楚，
免得我靠印象派工、或把已經做完的再做一次。

唯讀：只讀檔與 DB，不寫任何東西、不碰 Resolve。

    python scripts/episode_fanout_status.py "G:/Footages/20260901 蘇予昕"
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8")

from shared.config import get_db_path  # noqa: E402
from shared.export_paths import FULL_CUT_ID, export_media_path, is_exported  # noqa: E402
from shared.highlight_shortlist import winners_path  # noqa: E402
from thousand_sunny import social_post_review as spr  # noqa: E402
from thousand_sunny.episode_deliverables import post_final  # noqa: E402

OK, PENDING, BAD = "✅", "⬜", "❌"


def _load(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None


def _master(episode_dir: Path) -> tuple[bool, str]:
    try:
        from agents.brook.script_video.editorial_master import EditorialMasterRequest

        identity = (
            EditorialMasterRequest(episode_dir, expected_episode_id=episode_dir.name)
            # 看進度只要 Master 的身分，不把 8–10 GB 的 master.mp4 整支重讀一遍
            .open(rehash_media=False)
            .identity()
        )
        return True, identity["content_hash"][:12]
    except Exception as error:  # noqa: BLE001 — 任何開不起來的理由都要原文回報
        return False, f"{type(error).__name__}: {error}"


def _candidates(hl: Path) -> dict[str, int]:
    doc = _load(hl / "candidates.json") or {}
    counts: dict[str, int] = {}
    for row in doc.get("candidates") or []:
        if isinstance(row, dict):
            counts[str(row.get("format"))] = counts.get(str(row.get("format")), 0) + 1
    return counts


def _panel(hl: Path, fmt: str) -> tuple[bool, str]:
    """該格式的盲審檔齊不齊、綁得對不對。"""
    from shared.highlight_shortlist import HighlightDataError, collect

    try:
        rows = collect(hl, fmt)
    except HighlightDataError as error:
        return False, str(error)
    return bool(rows), f"{len(rows)} 支候選排好了" if rows else "沒有候選"


def _winners(hl: Path, fmt: str) -> list[str]:
    doc = _load(winners_path(hl, fmt)) or {}
    return [w["id"] for w in doc.get("winners") or [] if isinstance(w, dict) and w.get("id")]


def _releases(episode_id: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    try:
        con = sqlite3.connect(get_db_path())
        rows = con.execute(
            "select r.cut_id, t.platform, t.status from releases r "
            "left join release_targets t on t.release_id = r.id where r.episode = ?",
            (episode_id,),
        ).fetchall()
        con.close()
    except sqlite3.Error as error:
        return {"__error__": [str(error)]}
    for cut_id, platform, status in rows:
        out.setdefault(cut_id, []).append(f"{platform}:{status}")
    return out


def _full_export_hint(episode_dir: Path) -> str:
    media = export_media_path(episode_dir, FULL_CUT_ID)
    return (
        f"[序列·Resolve] 完整版上傳檔：publish_prep --cut {FULL_CUT_ID}"
        f" → {media.name} + {media.with_suffix('.srt').name}"
    )


FB_POST_DISPATCH = (
    "【平行】FB 宣傳貼文（social-post；方向從他定的標題與片頭講稿取，不問他，做到審核頁）"
)


def _fb_post(episode_dir: Path) -> str | None:
    """可以派、而且草稿還沒寫出來，才回要派的那一行。

    貼文的方向與第一行都是他定的節目標題，所以等 ``final/title-full.txt`` 出現再派；跟
    miners 沒有先後關係，全程不需要他（修修 2026-12-19）。只看草稿在不在，不看他定稿、
    發布了沒有——那是他在審核頁上的事。
    """
    if (episode_dir / "repurpose" / "fb.md").is_file() or not _has_title(episode_dir):
        return None
    return FB_POST_DISPATCH


def _has_title(episode_dir: Path) -> bool:
    return (episode_dir / "final" / "title-full.txt").is_file()


CAROUSEL_DISPATCH = (
    "【平行】carousel 文案（skills/ig-cards：從定稿的 FB 貼文 repurpose/.final/fb.md 做，"
    "派一位只查出處）"
)


def _carousel(episode_dir: Path) -> tuple[str, str | None]:
    """（狀態那一行, 要派的那一行或 None）。

    Carousel 從他定稿的 FB 貼文做（修修 2026-12-20：「Carousel 就等我看過貼文再做」），
    所以貼文沒定稿就不派——派了會建在他還沒看過的文字上，他一改就整套重來。

    他在 Bridge 按定稿時，Bridge 自己就在背景開工（修修 2026-12-22：「定稿鈕直接開工」，
    ``thousand_sunny/ig_cards_autostart.py``）。那邊正在做就不再派，免得兩邊各做一版；
    只有那邊沒做成、或根本沒開工（例如定稿早於這個功能）時才由 session 接手。
    """
    from thousand_sunny import ig_cards_autostart

    carousel = _load(episode_dir / "ig-carousel" / "current.json")
    job = ig_cards_autostart.state(episode_dir) or {}
    if job.get("status") == "running":
        return f"{PENDING} carousel　Bridge 正在背景做（{job.get('step') or '開工'}）", None
    if carousel:
        return f"{OK} carousel　{carousel.get('revision')}", None
    if post_final(episode_dir):
        if job.get("status") == "failed":
            reason = job.get("error") or "沒寫原因"
            return f"{PENDING} carousel　Bridge 沒做成：{reason}", CAROUSEL_DISPATCH
        return f"{PENDING} carousel　還沒做（貼文已定稿）", CAROUSEL_DISPATCH
    return f"{PENDING} carousel　等貼文定稿（他在審核頁按定稿之後才做）", None


def _fb_post_status(episode_dir: Path) -> str:
    if not (episode_dir / "repurpose" / "fb.md").is_file():
        if not _has_title(episode_dir):
            return f"{PENDING} FB 貼文　等他定完整節目的標題"
        return f"{PENDING} FB 貼文　還沒寫"
    if post_final(episode_dir):
        return f"{OK} FB 貼文　已定稿"
    if spr.final_state(episode_dir) == spr.CHANGED:
        return f"{PENDING} FB 貼文　定稿後改過，等他再按一次定稿"
    return f"{PENDING} FB 貼文　草稿在審核頁，等他定稿"


_WATCH_TEXT = {
    "pending": "看成片 ⏳（等他看）",
    "needs_changes": "看成片 ✏️（要改）",
    "approved": "看成片 ✅（可以，等他按輸出）",
}


def _watched(episode_dir: Path) -> dict[str, dict[str, str]]:
    """Bridge 看成片頁存的每一支狀態（long／short → cut_id → pending／needs_changes／approved）。"""
    try:
        from thousand_sunny.episode_deliverables import _default_finished

        return _default_finished(episode_dir) or {}
    except Exception:  # 讀不到就當還沒看——只少一行狀態，不擋派工清單
        return {}


def report(episode_dir: Path) -> int:
    hl = episode_dir / "highlights"
    episode_id = episode_dir.name
    print(f"# {episode_id}\n")

    ok, detail = _master(episode_dir)
    print(f"{OK if ok else BAD} Editorial Master　{detail}")
    if not ok:
        print("\n定稿不成立——先修這個，不要往下派工（錯的 master 派出去是六支白工）。")
        return 1

    counts = _candidates(hl)
    if not counts:
        print(f"{PENDING} 候選開採　還沒跑")
        print("\n下一步【平行 ×3】miner：story / punch / value（互相隔離）")
        print("        然後 [序列] run_highlight_cut.py --merge-miners")
        # 完整版跟 miners 沒有先後關係——它的 timeline 封存當下就定了。這裡不提的話，
        # 剛封存完跑這支的人會以為現在只能等 miners，白白把一條可以同時開的線擱著。
        # 上傳檔＋上傳字幕封存後立刻出，不等 packaging（修修 2026-10-26）。
        if not is_exported(episode_dir, FULL_CUT_ID):
            print(_full_export_hint(episode_dir))
        print("【平行】完整版 packaging：title-brainstorm → thumbnail-brainstorm")
        print(_fb_post(episode_dir) or _fb_post_status(episode_dir))
        return 0
    print(f"{OK} 候選開採　" + "、".join(f"{k} {v} 支" for k, v in sorted(counts.items())))

    dispatch: list[str] = []
    for fmt in ("long", "short"):
        if fmt not in counts:
            continue
        good, why = _panel(hl, fmt)
        won = _winners(hl, fmt)
        # 已經挑完的格式，盲審綁定過期是**歷史**不是待辦：段落早就做完甚至上架了，
        # 重跑 panel 只會把已經付掉的成本再付一次。標成資訊，不進派工清單。
        mark = OK if good else (f"{OK}·" if won else BAD)
        note = why if good else ("（綁定已過期，但已挑完，不用重跑）" if won else why)
        print(f"{mark} 盲審 {fmt:5s}　{note}")
        if not good and not won:
            # 沒有品牌 lens（修修 2026-10-07 拿掉）：長片 3 位 persona＋Renee，短片只有 3 位。
            dispatch.append(
                f"【平行 ×4】{fmt} 盲審：阿哲／凱文／淑芬／Renee lens"
                if fmt == "long"
                else f"【平行 ×3】{fmt} 盲審：阿哲／凱文／淑芬（Renee 不需要）"
            )
            dispatch.append(
                f"        digest：run_cut_shortlist.py <ep> --format {fmt} --print-digest"
            )
        elif won:
            print(f"{OK} 選段 {fmt:5s}　已挑：{'、'.join(won)}")
        else:
            print(f"{PENDING} 選段 {fmt:5s}　候選表已出，等他挑")
            dispatch.append(f"■ 停點 1：把 {fmt} 候選表交給他挑（不要自動 top 3）")

    pkg = _load(episode_dir / "packaging" / "packages.json") or {}
    by_cut = {c["cut_id"]: c for c in pkg.get("cuts") or [] if isinstance(c, dict)}
    rel = _releases(episode_id)

    # 格式從 winners 來，不從 packages.json 來——還沒進 packaging 的 cut 在那邊查不到，
    # 會變成「未知格式」而算錯它該有幾條標題。
    #
    # 完整版排在最前面，而且**不從 winners 來**：它不是精華挑選的產物，所以不在
    # `winners*.json` 也不在 `candidates.json`（`publish_prep` 的完整版分支同樣繞開
    # 那兩個檔）。能走到這一行就代表 Editorial Master 過了，完整版就是既有的一支。
    # 漏掉它的後果是這支工具會說「沒有待派的工作了」，而完整版根本還沒派——
    # 2026-09-18 實查：releases 22 筆，cut_id=full 0 筆，八集沒有一集發過完整版。
    all_winners = [(FULL_CUT_ID, "long")]
    all_winners += [(c, "long") for c in _winners(hl, "long")]
    all_winners += [(c, "short") for c in _winners(hl, "short")]
    watched = _watched(episode_dir) if len(all_winners) > 1 else {}
    if all_winners:
        print("\n## 每一支")
        for cut_id, fmt in all_winners:
            cut = by_cut.get(cut_id) or {}
            titles = len(cut.get("titles") or [])
            packages = len(cut.get("packages") or [])
            exported = is_exported(episode_dir, cut_id)
            targets = rel.get(cut_id) or []
            need_cover = fmt == "long"  # 短片不做封面（修修 2026-09-10 裁定）
            # 長片 Top 5、短片 1 條（title-brainstorm 的長短分流，D4/D13）。
            # `fmt` 在 packages.json 沒有這支時是 None——那就是「還沒進 packaging」。
            want_titles = 5 if fmt == "long" else 1
            cover = "封面 —"
            if need_cover:
                cover = "封面 ✅" if packages == 3 else f"封面 {packages}/3"
            # 精華（2026-12-21）：他在 Bridge 看成片頁說「可以」之後才做標題封面；
            # 輸出是那一頁的「用 Resolve 輸出 N 支成品」——agent 不自己跑 publish_prep。
            watch = None if cut_id == FULL_CUT_ID else watched.get(fmt, {}).get(cut_id)
            bits = [
                "標題 ✅" if titles == want_titles else f"標題 {titles}/{want_titles}",
                cover,
                "匯出 ✅" if exported else "匯出 ⬜",
                ("／".join(targets) if targets else "未登錄"),
            ]
            if cut_id != FULL_CUT_ID and not exported:
                bits.insert(0, _WATCH_TEXT.get(watch, "看成片 ⬜（還沒剪好）"))
            print(f"  {cut_id:14s} {'  '.join(bits)}")
            if not exported and cut_id == FULL_CUT_ID:
                # 封存後第一件事，排在所有派工最前面（不等選段、不等 packaging）。
                dispatch.insert(0, _full_export_hint(episode_dir))
            elif not exported:
                if watch == "needs_changes":
                    dispatch.append(f"照他在看成片頁寫的意見改 {cut_id}")
                if watch != "approved" and not titles:
                    continue  # 還沒說「可以」：成片可能還會改，標題封面先不做
            if titles < want_titles:
                dispatch.append(
                    f"【平行】title-brainstorm {cut_id}"
                    f"（{fmt or '未知格式'}，{want_titles} 條；回 payload，序列 emit）"
                )
            if need_cover and titles == want_titles and packages < 3:
                dispatch.append(f"[序列] thumbnail-brainstorm {cut_id}（封面 3 個包）")

    status, carousel = _carousel(episode_dir)
    print(f"\n{status}")
    if carousel:
        dispatch.append(carousel)

    print(_fb_post_status(episode_dir))
    if fb_post := _fb_post(episode_dir):
        dispatch.append(fb_post)

    print("\n## 下一步")
    if dispatch:
        for line in dict.fromkeys(dispatch):
            print(f"  {line}")
    else:
        print("  這一集沒有待派的工作了——剩下的是他在 gate 上挑，以及上傳前的明確核准。")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="「定稿了」之後：這一集到哪裡、接下來派什麼")
    ap.add_argument("episode", help="episode 資料夾")
    args = ap.parse_args(argv)
    episode_dir = Path(args.episode)
    if not episode_dir.is_dir():
        raise SystemExit(f"{episode_dir} 不存在")
    return report(episode_dir)


if __name__ == "__main__":
    raise SystemExit(main())
