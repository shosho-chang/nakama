"""集數列：每個審核頁頂端同一條，回到這一集、跳到這一集的其他關卡。

修修 2026-12-21：「這幾個頁面應該是要審核、要整合的才對啊」。在這之前選段、成品審核、
圖卡這幾頁沒有回到這一集的連結，審完一關也不會帶你到下一關；成品審核頁甚至沒有任何
入口，只能記網址。

每一關的狀態直接從專案頁「產出」同一份投影（``episode_deliverables.collect``）算：
一列產出目前停在哪一段，那一段屬於哪一關。關卡頁要的檔還不在時不給連結
（選段頁沒有候選會 422、成品頁沒有 manifest 會 404），不送人去錯誤頁。

唯讀，不寫任何東西。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional
from urllib.parse import quote, urlencode

from shared.log import get_logger
from thousand_sunny import episode_deliverables as ed

logger = get_logger("nakama.web.episode_bar")

#: 關卡照流程的先後（podcast-pipeline：選段 → 成品 → 標題封面；社群兩條；最後發布）
GATES = (
    ("pick", "選段"),
    ("finished", "成品"),
    ("packaging", "標題封面"),
    ("carousel", "IG 圖卡"),
    ("post", "FB 貼文"),
    ("publish", "發布"),
)
_STAGE_GATE = {
    "選段": "pick",
    "製作・看片": "finished",
    "標題封面": "packaging",
    "標題": "packaging",
    "上傳": "publish",
    "公開": "publish",
    "發布": "publish",
}
#: 回專案頁時落在那一關的產出列（專案頁每列 id="dl-<key>"）
_HOME_ANCHOR = {"post": "fb-post", "carousel": "carousel"}
_URGENCY = (ed.YOU, ed.STUCK, ed.ME, ed.WAIT, ed.IDLE, ed.DONE)
_TEXT = {
    ed.YOU: "輪到你",
    ed.STUCK: "卡住",
    ed.ME: "我在做",
    ed.WAIT: "等前面",
    ed.IDLE: "還沒開始",
    ed.DONE: "完成",
}


@dataclass(frozen=True)
class Gate:
    key: str
    label: str
    href: Optional[str]
    tone: str  # WHO 值；"todo"＝還沒走到這一關；""＝這集沒有這一關要做的
    current: bool

    @property
    def text(self) -> str:
        return _TEXT.get(self.tone, "")


@dataclass(frozen=True)
class EpisodeBar:
    episode: str
    name: str
    home_href: Optional[str]
    gates: tuple[Gate, ...]


def _gate_of(d: ed.Deliverable, stage: str) -> Optional[str]:
    if d.key == "carousel":
        return "carousel"
    if d.key == "fb-post":
        return "post"
    return _STAGE_GATE.get(stage)


def gate_tones(items: list[ed.Deliverable]) -> dict[str, str]:
    """每一關的狀態：有產出停在這一關 → 最急的那個人；全都走過了 → 完成；還沒到 → todo。"""
    at: dict[str, list[str]] = {}
    reached: dict[str, list[bool]] = {}
    for d in items:
        spans: dict[str, list[int]] = {}
        for i, stage in enumerate(d.stages):
            gate = _gate_of(d, stage)
            if gate:
                spans.setdefault(gate, []).append(i)
        for gate, idx in spans.items():
            if d.at in idx:
                at.setdefault(gate, []).append(d.who)
                reached.setdefault(gate, []).append(True)
            else:
                reached.setdefault(gate, []).append(d.at > max(idx))
    tones: dict[str, str] = {}
    for gate, _ in GATES:
        if gate in at:
            tones[gate] = min(at[gate], key=_URGENCY.index)
        elif gate in reached:
            tones[gate] = ed.DONE if all(reached[gate]) else "todo"
        else:
            tones[gate] = ""
    return tones


def project_for(vault: Optional[Path], episode: str) -> Optional[str]:
    """連到這個集數資料夾的專案名（沒封存的優先）。"""
    if vault is None:
        return None
    from shared.project_index import list_projects

    try:
        entries = [e for e in list_projects(vault) if e.episode == episode]
    except Exception:  # vault 讀不到就是沒有，不讓審核頁掛掉
        logger.exception("讀專案清單失敗")
        return None
    entries.sort(key=lambda e: e.archived)
    return entries[0].name if entries else None


def schedule_href(episode: str) -> str:
    return "/bridge/publish?" + urlencode({"ep": episode})


def _hrefs(episode: str, episode_dir: Optional[Path], vault: Optional[Path], items) -> dict:
    ep = quote(episode, safe="")
    hrefs: dict[str, Optional[str]] = {gate: None for gate, _ in GATES}
    hrefs["publish"] = schedule_href(episode)
    if episode_dir is not None:
        hl = episode_dir / "highlights"
        for fmt in ("long", "short"):
            if ed._panel_ready(hl, fmt):
                hrefs["pick"] = f"/bridge/highlights/{ep}" + (
                    "" if fmt == "long" else "?format=short"
                )
                break
        if (hl / "review" / "finished_review_manifest_current.json").is_file():
            hrefs["finished"] = f"/bridge/highlights/{ep}/finished"
        if (episode_dir / "ig-carousel" / "current.json").is_file():
            hrefs["carousel"] = f"/bridge/ig-cards/{ep}"
        post = next((d for d in items if d.key == "fb-post"), None)
        hrefs["post"] = post.href if post else None
        pkg = ed._packaging(vault, episode_dir)
    else:
        pkg = None
    if pkg is None and vault is not None:  # VPS 沒有集數資料夾，封面標題頁還是審得了
        pkg = _packaging_by_name(vault, episode)
    if pkg is not None and pkg.slug:
        hrefs["packaging"] = f"/bridge/packaging/{quote(pkg.slug, safe='')}"
    return hrefs


def _packaging_by_name(vault: Path, episode: str):
    root = vault / "Attachments" / "packaging"
    if not root.is_dir():
        return None
    for slug_dir in sorted(p for p in root.iterdir() if p.is_dir()):
        doc = ed._load_json(slug_dir / "packages.json")
        if isinstance(doc, dict) and doc.get("episode") == episode:
            return ed._Packaging(slug_dir.name, {}, set())
    return None


def build(
    episode: str,
    current: Optional[str],
    *,
    root: Optional[Path] = None,
    vault: Optional[Path] = None,
    now: Optional[datetime] = None,
    items: Optional[list[ed.Deliverable]] = None,
    anchor: Optional[str] = None,
) -> Optional[EpisodeBar]:
    """``current`` 是目前這一頁的關卡 key（專案頁本身給 None）。讀不到時回 None，頁面照常。

    ``items``：呼叫端已經算過這集的產出（專案頁）就直接給，不重算。
    ``anchor``：回專案頁時落在哪一列產出（``dl-<key>``）；沒給就照關卡（貼文、圖卡各一列）。
    """
    if not episode:
        return None
    try:
        if vault is None:
            from shared.config import get_vault_path

            vault = get_vault_path()
        root = root if root is not None else ed.episodes_root()
        episode_dir = ed.resolve_episode_dir(root, episode)
        if items is None:
            items = []
            if episode_dir is not None:
                items = ed.collect(episode_dir, vault=vault, now=now).items
        tones = gate_tones(items) if items else {}
        hrefs = _hrefs(episode, episode_dir, vault, items)
        project = project_for(vault, episode)
    except Exception:  # 集數列是導覽，不能讓審核頁因為它 500
        logger.exception("集數列算不出來：%s", episode)
        return None
    gates = tuple(
        Gate(key, label, hrefs.get(key), tones.get(key, ""), key == current) for key, label in GATES
    )
    # current 是 None＝這一頁就是這集的專案頁，不連回自己
    home = f"/bridge/projects/{quote(project, safe='')}" if project and current else None
    anchor = anchor or _HOME_ANCHOR.get(current or "")
    if home and anchor:
        home += f"#dl-{quote(anchor, safe=':')}"
    return EpisodeBar(episode, ed._DATE_PREFIX.sub("", episode).strip() or episode, home, gates)
