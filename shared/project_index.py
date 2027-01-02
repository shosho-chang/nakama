"""Project index — ADR-068 thin read/write layer over vault ``Projects/``.

A Project is a **long-running thread** (長期戰線: 自由艦隊社群、電子報、課程…) —
the grouping key that binds cross-week tasks together. It is NOT a per-deliverable
workspace; that ADR-031 semantic (7-stage YouTube pipeline) was retired by ADR-068.

Vault schema (``Projects/{name}.md``)::

    ---
    type: project
    status: active        # active | archived
    created: 2026-08-31T…Z
    kind: podcast         # 選填：config/project-templates.yaml 的 key
    episode: 20261128 毛巾 # 選填：podcast 專案對應的集數資料夾（Project 頁「產出」區）
    episode_link: auto     # 選填：auto＝機器連的；off＝修修解除過，不再自動連
    ---
    自由書寫的戰線目標／備註（Obsidian 端編輯）。

No stats snapshots are ever stored — every number is computed on read from the
member tasks (the "🍅 3/11 ghost snapshot" failure mode is designed out).

Membership: a task belongs to a project via its ``projects:`` frontmatter
(canonical), with the legacy ``{project} - {task}`` filename prefix as a
read-side fallback for files that predate the dual-write convention.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Optional

import yaml

if TYPE_CHECKING:  # avoid import cycle at runtime; only for type hints
    from shared.weekly_indexer import WeeklyTask

PROJECTS_DIR = "Projects"

_FRONTMATTER_RE = re.compile(r"^---\n(.*?)\n---\n?(.*)$", re.DOTALL)
_FILENAME_UNSAFE = re.compile(r'[\\/:*?"<>|\r\n\t]')

# Characters Obsidian cannot carry inside a wikilink target. The name is written
# back as ``projects: ["[[{name}]]"]``, and there is no escape syntax for these —
# a name like ``[Pod] 蘇予昕`` yields ``[[[Pod] 蘇予昕]]``, whose boundaries are
# genuinely ambiguous, so Obsidian's own backlinks break even once our parser
# handles it (修修 2026-09-10). Rejected at creation instead of half-supported.
_WIKILINK_UNSAFE = re.compile(r"[\[\]#^]")
_FULLWIDTH_HINT = {"[": "【", "]": "】", "#": "＃", "^": "＾"}


class ProjectError(RuntimeError):
    """Raised on invalid create/status operations (message is user-facing).

    ``code`` lets a caller pick its own wording without string-matching the
    message — the router used to sniff for "已存在", which any reworded message
    would have silently broken."""

    def __init__(self, message: str, *, code: str = "invalid") -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class ProjectEntry:
    name: str  # file stem, NFC — display name AND URL slug
    status: str  # "active" | "archived"
    created: str  # ISO string as stored ("" when absent)
    body: str  # free-form markdown notes (may be "")
    kind: str = ""  # project-templates.yaml key; "" = 空專案（無進度軌）
    # podcast 專案對應的集數資料夾名（PODCAST_EPISODES_ROOT 底下那一層，例如
    # 「20261128 毛巾」）。Project 頁的「產出」區靠它找到這一集（修修 2026-12-05）。
    episode: str = ""
    # ""＝沒連過或手動連的；"auto"＝機器連的；"off"＝解除過。只要有值就不再自動連。
    episode_link: str = ""

    @property
    def archived(self) -> bool:
        return self.status == "archived"


def normalize_name(raw: str) -> str:
    """NFC + trimmed project name; raises :class:`ProjectError` when unusable."""
    name = unicodedata.normalize("NFC", str(raw or "")).strip()
    name = re.sub(r"\s+", " ", name)
    if not name or _FILENAME_UNSAFE.search(name) or name.startswith("."):
        raise ProjectError('戰線名稱不可為空，且不可含 \\ / : * ? " < > | 等字元。')
    bad = _WIKILINK_UNSAFE.search(name)
    if bad:
        ch = bad.group(0)
        suggestion = name.replace(ch, _FULLWIDTH_HINT[ch])
        raise ProjectError(
            f"戰線名稱不可含 {ch} —— Obsidian 的 [[連結]] 沒有辦法跳脫它，"
            f"反向連結會壞掉。改用全形版本即可，例如「{suggestion}」。",
            code="bracket",
        )
    if len(name) > 80:
        raise ProjectError("戰線名稱請在 80 字內。")
    return name


def _link_state(fm: dict) -> str:
    """``episode_link:`` 的值。YAML 1.1 會把沒加引號的 ``off`` 讀成 False（手寫時會遇到）。"""
    value = fm.get("episode_link")
    return "off" if value is False else str(value or "").strip()


def _entry_from_path(path: Path) -> Optional[ProjectEntry]:
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return None
    m = _FRONTMATTER_RE.match(raw)
    if not m:
        return None
    try:
        fm = yaml.safe_load(m.group(1)) or {}
    except yaml.YAMLError:
        return None
    if not isinstance(fm, dict) or fm.get("type") != "project":
        return None  # agent-workspace 等非 project 檔（如 Brook 風格訓練）自然略過
    status = str(fm.get("status") or "active")
    if status not in ("active", "archived"):
        status = "active"
    created = fm.get("created")
    if isinstance(created, datetime):
        created = created.isoformat()
    return ProjectEntry(
        name=unicodedata.normalize("NFC", path.stem),
        status=status,
        created=str(created or ""),
        body=m.group(2).strip(),
        kind=str(fm.get("kind") or "").strip(),
        episode=unicodedata.normalize("NFC", str(fm.get("episode") or "").strip()),
        episode_link=_link_state(fm),
    )


def list_projects(vault_root: Path) -> list[ProjectEntry]:
    """All ``type: project`` files under ``Projects/`` (active + archived)."""
    d = Path(vault_root) / PROJECTS_DIR
    if not d.is_dir():
        return []
    out: list[ProjectEntry] = []
    for p in sorted(d.iterdir()):
        if not p.is_file() or p.suffix != ".md" or ".sync-conflict" in p.name:
            continue
        e = _entry_from_path(p)
        if e is not None:
            out.append(e)
    return out


def find_project(vault_root: Path, name: str) -> Optional[ProjectEntry]:
    name = unicodedata.normalize("NFC", str(name or "")).strip()
    if not name or _FILENAME_UNSAFE.search(name):
        return None
    p = Path(vault_root) / PROJECTS_DIR / f"{name}.md"
    if not p.is_file():
        return None
    return _entry_from_path(p)


def _atomic_write(path: Path, content: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(content, encoding="utf-8", newline="\n")
    tmp.replace(path)


def _render(fm: dict, body: str) -> str:
    fm_yaml = yaml.safe_dump(fm, allow_unicode=True, sort_keys=False, default_flow_style=False)
    body = body.strip()
    return f"---\n{fm_yaml}---\n\n{body}\n" if body else f"---\n{fm_yaml}---\n"


def create_project(vault_root: Path, raw_name: str, kind: str = "") -> ProjectEntry:
    """Create the minimal project stub; :class:`ProjectError` on invalid/duplicate.

    ``kind`` names a ``config/project-templates.yaml`` entry; it is stored as a
    plain label here — creating the template's tasks is
    :func:`shared.project_templates.create_project_with_template`'s job."""
    name = normalize_name(raw_name)
    d = Path(vault_root) / PROJECTS_DIR
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"{name}.md"
    if path.exists():
        raise ProjectError(f"戰線「{name}」已存在。", code="exists")
    created = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    kind = (kind or "").strip()
    fm: dict = {"type": "project", "status": "active", "created": created}
    if kind:
        fm["kind"] = kind
    _atomic_write(path, _render(fm, ""))
    return ProjectEntry(name=name, status="active", created=created, body="", kind=kind)


def set_project_status(vault_root: Path, name: str, status: str) -> None:
    """Flip ``status`` (archive/restore) in place, preserving body + extra keys."""
    if status not in ("active", "archived"):
        raise ProjectError("status 只能是 active 或 archived。")
    name = unicodedata.normalize("NFC", str(name or "")).strip()
    path = Path(vault_root) / PROJECTS_DIR / f"{name}.md"
    if _FILENAME_UNSAFE.search(name) or not path.is_file():
        raise ProjectError(f"找不到戰線「{name}」。", code="missing")
    raw = path.read_text(encoding="utf-8")
    m = _FRONTMATTER_RE.match(raw)
    if not m:
        raise ProjectError(f"「{name}」缺 frontmatter，請在 Obsidian 檢查。", code="missing")
    fm = yaml.safe_load(m.group(1)) or {}
    if not isinstance(fm, dict) or fm.get("type") != "project":
        raise ProjectError(f"「{name}」不是 project 檔（type != project）。", code="missing")
    fm["status"] = status
    _atomic_write(path, _render(fm, m.group(2)))


def set_project_episode(vault_root: Path, name: str, episode: str, *, auto: bool = False) -> bool:
    """寫入／清掉 ``episode:``（集數資料夾名），保留 body 與其他欄位。回傳有沒有寫。

    清掉時記 ``episode_link: off``，之後不再自動連。``auto=True``＝機器連的：寫之前
    再看一次檔案，已經連了或解除過就不動。

    只驗名字的形狀（單一層資料夾名）；資料夾在不在是呼叫端的事——VPS 上根本
    沒有 G 槽，這裡不能假設看得到。"""
    name = unicodedata.normalize("NFC", str(name or "")).strip()
    episode = unicodedata.normalize("NFC", str(episode or "")).strip()
    if episode and (
        _FILENAME_UNSAFE.search(episode) or episode in {".", ".."} or len(episode) > 120
    ):
        raise ProjectError("集數資料夾名不合法。")
    path = Path(vault_root) / PROJECTS_DIR / f"{name}.md"
    if _FILENAME_UNSAFE.search(name) or not path.is_file():
        raise ProjectError(f"找不到戰線「{name}」。", code="missing")
    raw = path.read_text(encoding="utf-8")
    m = _FRONTMATTER_RE.match(raw)
    if not m:
        raise ProjectError(f"「{name}」缺 frontmatter，請在 Obsidian 檢查。", code="missing")
    fm = yaml.safe_load(m.group(1)) or {}
    if not isinstance(fm, dict) or fm.get("type") != "project":
        raise ProjectError(f"「{name}」不是 project 檔（type != project）。", code="missing")
    if auto and (not episode or fm.get("episode") or _link_state(fm)):
        return False
    if episode:
        fm["episode"] = episode
        if auto:
            fm["episode_link"] = "auto"
        else:
            fm.pop("episode_link", None)
    else:
        fm.pop("episode", None)
        fm["episode_link"] = "off"
    _atomic_write(path, _render(fm, m.group(2)))
    return True


def delete_project_file(vault_root: Path, name: str, *, recycle_bin_fn=None) -> None:
    """Send ``Projects/{name}.md`` to the recycle bin (修修 2026-11-12：建錯的專案
    要能刪). Member tasks are the caller's job — see the router's 刪除專案, which
    removes them through the same ``weekly_writer.delete_task`` rule first.

    Only a real ``type: project`` file is touched; anything else raises
    :class:`ProjectError` (``missing``). ``delete_failed`` when the file is still
    there afterwards (locked by Obsidian / sync), so the page never claims a
    delete that did not happen."""
    from shared.discard_service import _send_to_recycle_bin

    name = unicodedata.normalize("NFC", str(name or "")).strip()
    if not name or _FILENAME_UNSAFE.search(name):
        raise ProjectError(f"找不到戰線「{name}」。", code="missing")
    path = Path(vault_root) / PROJECTS_DIR / f"{name}.md"
    if not path.is_file() or _entry_from_path(path) is None:
        raise ProjectError(f"找不到戰線「{name}」。", code="missing")
    (recycle_bin_fn or _send_to_recycle_bin)(path)
    if path.exists():
        raise ProjectError(f"「{name}」沒有刪除成功，檔案可能正被佔用。", code="delete_failed")


def tasks_for(name: str, tasks: list["WeeklyTask"]) -> list["WeeklyTask"]:
    """Member tasks of one project — frontmatter canonical, prefix legacy fallback."""
    name = unicodedata.normalize("NFC", str(name or "")).strip()
    prefix = f"{name} - "
    return [t for t in tasks if t.project == name or (not t.project and t.slug.startswith(prefix))]
