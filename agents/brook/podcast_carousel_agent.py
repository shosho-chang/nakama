"""背景做 IG 圖卡：FB 貼文定稿之後，Bridge 叫 Claude（訂閱）照 ``skills/ig-cards`` 做一版。

修修 2026-12-22 選了「定稿鈕直接開工」：他在 ``/bridge/social-post/<集數>`` 按下定稿，
圖卡就開始做，不用再到對話裡講一句。這一支是那個「開工」的本體：準備好這一版的工作夾、
開一個 Claude Agent SDK session（走訂閱，ADR-070 L1），讓它照圖卡手冊寫文案、派人
查出處、出圖，最後確認圖真的出來了。

**它能做什麼，由這裡的 PreToolUse hook 說了算**（主代理與 reviewer 子代理的每一次工具
呼叫都會先經過它）：

- 讀：只能讀 repo、這一集資料夾、圖卡模板資料夾；``.env``、token、金鑰一律不讀
- 寫：只能寫這一版的 ``ig-carousel/editorial/rNNN/``。主代理只寫草稿、審稿決定、IG 文案與
  blocked.md；審稿檔（``review_*.json``、``recheck_N.json``）只有審稿人能寫；其餘由程式寫
- Bash：只准四個指令——把草稿變成帶證據的文案、組出審稿總結檔、放上 IG 文案
  （``scripts/ig_cards_tools.py`` 的 ``materialise``、``panel``、``caption``）、出圖
  （``scripts/run_podcast_carousel.py``），參數也鎖住
- 子代理：只准 ``carousel-reviewer``

怎麼寫在 ``skills/ig-cards/references/writing.md``，證據規則在既有的程式庫
（``podcast_carousel_copy`` / ``podcast_carousel_panel``），這裡不重寫，只把它們接起來。
"""

from __future__ import annotations

import json
import re
import shlex
import sys
from dataclasses import dataclass
from pathlib import Path, PurePath
from typing import Any, Awaitable, Callable, Optional

from agents.brook.podcast_carousel_copy import _build_prompt, build_transcript_index
from agents.brook.podcast_carousel_panel import _LENS_BRIEFS
from shared.carousel_caption import CAPTION_FILE, latest_caption
from shared.episode_transcript import resolve_transcript_srt
from shared.schemas.podcast_carousel import CAROUSEL_CANVAS, EpisodeMetadata

REPO_ROOT = Path(__file__).resolve().parents[2]
_PROMPT = Path(__file__).with_suffix(".md")
MAX_BUFFER_BYTES = 64 * 1024 * 1024
HOST = "張修修"
FINAL_POST = Path("repurpose") / ".final" / "fb.md"
#: 修修定的完整節目標題，結尾卡一字不改照用
EPISODE_TITLE = Path("final") / "title-full.txt"
REVIEWER = "carousel-reviewer"
#: 寫明版本：只寫 "opus" 時 SDK 內附的 CLI 會對到舊版（2026-12-22 兩次都跑成 claude-opus-5）
MODEL = "claude-opus-5-6"
#: 工作夾裡留一份這一版照的定稿貼文
POST_COPY = "post.md"
#: 上次的 IG 文案（他可能在發布頁改過），重做時照著改
PREVIOUS_CAPTION = "caption_previous.txt"
#: 圖卡審核頁上改得到的文字欄位
EDITED_FIELDS = ("headline", "body", "question", "bridge", "text", "emphasis")
DEFAULT_TEMPLATE = Path(
    r"E:\Company\02_品牌資源_BrandAssets\Shosho Abnormal Universe Design System"
    r"\templates\ig-carousel-episode"
)
_EP = re.compile(r"\bEP\s?(\d{1,4})\b")
_REVISION = re.compile(r"^r(\d{3,})$")
_REVIEW_FILE = re.compile(r"^(review_[a-z_]+|recheck_\d+)\.json$")
_AGENT_FILES = {"draft.json", "decisions.json", "blocked.md", CAPTION_FILE}
_SHELL_META = re.compile(r"[;&|<>`\r\n]|\$\(")
_SECRET_NAME = re.compile(r"(^\.env)|token|secret|credential|\.pem$|\.key$|id_rsa", re.I)
_READ_TOOLS = {"Read": "file_path", "Glob": "path", "Grep": "path"}
_WRITE_TOOLS = {"Write", "Edit", "MultiEdit"}
_SUBAGENT_TOOLS = {"Task", "Agent"}
_HARMLESS = {"TodoWrite"}


class NotReady(ValueError):
    """這一集還不能開工：缺定稿、缺 EP 編號、缺節目標題、缺逐字稿或去背圖。訊息直接給修修看。"""


# ── 開工前要有的東西 ───────────────────────────────────────────────────────────


def ep_number(post: str) -> Optional[int]:
    """定稿貼文裡的 EP 編號（他在定稿時填的，貼文開頭會變成 ``EP127``）。"""
    match = _EP.search(post)
    return int(match.group(1)) if match else None


def guest_name(episode_dir: Path) -> str:
    """集數資料夾「20261218 傑克飛」→「傑克飛」，也就是逐字稿裡來賓的講者名。"""
    parts = Path(episode_dir).name.split(" ", 1)
    return parts[1].strip() if len(parts) == 2 else Path(episode_dir).name


def episode_title(episode_dir: Path) -> str:
    """修修定的完整節目標題；還沒定就丟 :class:`NotReady`，不自己想一個。"""
    path = Path(episode_dir) / EPISODE_TITLE
    title = " ".join(path.read_text(encoding="utf-8").split()) if path.is_file() else ""
    if not title:
        raise NotReady("完整節目的標題還沒定")
    return title


def next_revision(episode_dir: Path) -> str:
    """下一版的編號：editorial/ 與 revisions/ 裡最大的 rNNN 再加一。"""
    root = Path(episode_dir) / "ig-carousel"
    numbers = [0]
    for sub in ("editorial", "revisions"):
        folder = root / sub
        if folder.is_dir():
            for child in folder.iterdir():
                match = _REVISION.match(child.name)
                if match and child.is_dir():
                    numbers.append(int(match.group(1)))
    return f"r{max(numbers) + 1:03d}"


def check_ready(episode_dir: Path) -> tuple[str, int]:
    """開工前檢查，回 (定稿貼文, EP 編號)；缺東西丟 :class:`NotReady`。"""
    episode_dir = Path(episode_dir)
    final = episode_dir / FINAL_POST
    if not final.is_file():
        raise NotReady("貼文還沒定稿")
    post = final.read_text(encoding="utf-8")
    number = ep_number(post)
    if number is None:
        raise NotReady("定稿的貼文裡沒有 EP 編號")
    episode_title(episode_dir)
    if not (episode_dir / "transcript_prose.md").is_file():
        raise NotReady("缺逐字稿 transcript_prose.md")
    if not any((episode_dir / "packaging" / "cutouts").glob("guest_*.png")):
        raise NotReady("缺來賓去背圖 packaging/cutouts/")
    return post, number


def prepare(episode_dir: Path, revision: str, *, post: str, number: int) -> Path:
    """建這一版的工作夾，寫好代理要讀的兩份檔，回工作夾路徑。

    - ``brief.md``：寫草稿的完整規格（沿用 ``podcast_carousel_copy._build_prompt``，
      editorial direction 就是他定稿的貼文，裡面附整份帶 block ID 的逐字稿）
    - ``evidence.md``：只有帶 block ID 的逐字稿，給 reviewer 讀
    - ``post.md``：這一版照的定稿貼文，下一版拿來比對改了哪裡
    - ``caption_previous.txt``：上次的 IG 文案，做過才有
    """
    episode_dir = Path(episode_dir)
    work = episode_dir / "ig-carousel" / "editorial" / revision
    work.mkdir(parents=True, exist_ok=True)
    srt = resolve_transcript_srt(episode_dir).srt_path
    transcript = build_transcript_index(episode_dir / "transcript_prose.md", srt)
    cutouts = sorted(p.name for p in (episode_dir / "packaging" / "cutouts").glob("*.png"))
    episode = EpisodeMetadata(
        number=number,
        topic=episode_title(episode_dir),
        guest_name=guest_name(episode_dir),
        guest_title="（由你決定，見工作說明）",
    )
    brief = _build_prompt(
        transcript=transcript,
        episode=episode,
        host=HOST,
        cutouts=cutouts,
        editorial_direction=post,
    )
    (work / "brief.md").write_text(brief, encoding="utf-8", newline="\n")
    (work / POST_COPY).write_text(post, encoding="utf-8", newline="\n")
    (work / "evidence.md").write_text(
        transcript.prompt_text() + "\n", encoding="utf-8", newline="\n"
    )
    if caption := latest_caption(work.parents[1]):
        (work / PREVIOUS_CAPTION).write_text(caption + "\n", encoding="utf-8", newline="\n")
    return work


# ── 權限：每一次工具呼叫都先過這裡 ────────────────────────────────────────────


def _norm(path: str | PurePath) -> str:
    return str(Path(path).resolve()).replace("\\", "/").rstrip("/").casefold()


def _inside(path: str | PurePath, root: str | PurePath) -> bool:
    child, parent = _norm(path), _norm(root)
    return child == parent or child.startswith(parent + "/")


@dataclass(frozen=True)
class Policy:
    episode_dir: Path
    work_dir: Path
    revision: str
    repo_root: Path = REPO_ROOT
    template_dir: Path = DEFAULT_TEMPLATE
    python: Path = Path(sys.executable)

    def _readable(self, path: str) -> bool:
        if _SECRET_NAME.search(Path(path).name):
            return False
        return any(
            _inside(path, root) for root in (self.repo_root, self.episode_dir, self.template_dir)
        )

    def _path(self, value: str) -> Path:
        candidate = Path(value)
        return candidate if candidate.is_absolute() else self.repo_root / candidate

    def decide(
        self, tool: str, tool_input: dict[str, Any], *, subagent: bool = False
    ) -> Optional[str]:
        """可以就回 None，不行就回拒絕理由（代理會看到這句話）。"""
        if tool in _READ_TOOLS:
            value = tool_input.get(_READ_TOOLS[tool]) or str(self.repo_root)
            if not self._readable(str(self._path(str(value)))):
                return f"這次只能讀 repo、這一集資料夾與圖卡模板，不能讀 {value}"
            return None
        if tool in _WRITE_TOOLS:
            target = self._path(str(tool_input.get("file_path") or ""))
            if not _inside(target, self.work_dir) or _norm(target) == _norm(self.work_dir):
                return f"這次只能寫 {self.work_dir}，不能寫 {target}"
            if subagent:
                ok = bool(_REVIEW_FILE.match(target.name))
                return None if ok else "審稿人只能寫交給你的那一份審稿檔"
            if target.name not in _AGENT_FILES:
                return (
                    f"你只寫 {'、'.join(sorted(_AGENT_FILES))}；審稿檔由審稿人自己寫，"
                    "copy_spec 與 panel_result 由指令產生"
                )
            return None
        if tool == "Bash":
            return self._bash(str(tool_input.get("command") or ""))
        if tool in _SUBAGENT_TOOLS:
            if tool_input.get("subagent_type") != REVIEWER:
                return f"子代理只能用 {REVIEWER}"
            return None
        if tool in _HARMLESS:
            return None
        return f"這次不能用 {tool}"

    def _bash(self, command: str) -> Optional[str]:
        refuse = (
            "Bash 只准四個指令：scripts/ig_cards_tools.py materialise、panel、caption 與 "
            "scripts/run_podcast_carousel.py，照工作說明的寫法"
        )
        if _SHELL_META.search(command):
            return refuse
        try:
            argv = shlex.split(command, posix=True)
        except ValueError:
            return refuse
        if len(argv) < 3 or _norm(argv[0]) != _norm(self.python):
            return refuse
        script, args = _norm(self._path(argv[1])), argv[2:]
        if script == _norm(self.repo_root / "scripts" / "ig_cards_tools.py"):
            return None if self._tools_args(args) else refuse
        if script == _norm(self.repo_root / "scripts" / "run_podcast_carousel.py"):
            return None if self._render_args(args) else refuse
        return refuse

    def _tools_args(self, args: list[str]) -> bool:
        allowed = {
            "materialise": {"--revision", "--guest-title"},
            "panel": {"--revision"},
            "caption": {"--revision"},
        }
        if len(args) < 2 or args[0] not in allowed or _norm(args[1]) != _norm(self.episode_dir):
            return False
        options = args[2:]
        if len(options) % 2:
            return False
        pairs = dict(zip(options[::2], options[1::2], strict=True))
        return (
            set(pairs) <= allowed[args[0]]
            and pairs.get("--revision", self.revision) == self.revision
        )

    def _render_args(self, args: list[str]) -> bool:
        if not args or _norm(args[0]) != _norm(self.episode_dir):
            return False
        # --force 只是讓已經有 current.json 的集數也能出圖（再試一次、改圖重出）；
        # 寫的地方仍然只有這一版的 revisions/、editorial/ 與 current.json
        options = [a for a in args[1:] if a != "--force"]
        if len(args[1:]) - len(options) > 1 or len(options) % 2:
            return False
        pairs = dict(zip(options[::2], options[1::2], strict=True))
        if set(pairs) != {"--copy-spec", "--panel-result"}:
            return False
        return all(_inside(self._path(v), self.work_dir) for v in pairs.values())


def hook_for(policy: Policy) -> Callable[..., Awaitable[dict[str, Any]]]:
    """把 :class:`Policy` 包成 SDK 的 PreToolUse hook。"""

    async def guard(input_data: dict[str, Any], _tool_use_id: Any, _context: Any) -> dict:
        reason = policy.decide(
            str(input_data.get("tool_name") or ""),
            dict(input_data.get("tool_input") or {}),
            subagent=bool(input_data.get("agent_id")),
        )
        if reason is None:
            return {}
        return {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": reason,
            }
        }

    return guard


# ── 工作說明 ───────────────────────────────────────────────────────────────────


def previous_revision(work_dir: Path) -> Optional[Path]:
    """上一版的工作夾：有出成圖、也留著那時的貼文與草稿才算；沒有就 None（整組重寫）。"""
    rendered = work_dir.parents[1] / "revisions"
    done = [
        d
        for d in work_dir.parent.iterdir()
        if _REVISION.match(d.name)
        and d.name < work_dir.name
        and (d / POST_COPY).is_file()
        and (d / "draft.json").is_file()
        and any((rendered / d.name / "pages").glob("*.png"))
    ]
    return max(done, key=lambda d: d.name, default=None)


def review_edits(episode_dir: Path) -> dict[tuple[str, str], str]:
    """修修在圖卡審核頁親手改過的字：``{(page_id, 欄位): 他改成的}``，後改的蓋掉先改的。

    審核頁改字會直接出新的一版，那一版沒有 ``editorial/rNNN/draft.json``；跟前一版比，
    不一樣的就是他改的。
    """
    package = Path(episode_dir) / "ig-carousel"
    edits: dict[tuple[str, str], str] = {}
    before: dict[str, dict] = {}
    for path in sorted((package / "revisions").glob("r*/copy_spec.v1.json")):
        spec = json.loads(path.read_text(encoding="utf-8"))
        pages = {page["page_id"]: page for page in spec["pages"]}
        by_hand = not (package / "editorial" / path.parent.name / "draft.json").is_file()
        for page_id, page in pages.items():
            old = before.get(page_id)
            for field in EDITED_FIELDS:
                text = page.get(field)
                if by_hand and old and isinstance(text, str) and text != old.get(field):
                    edits[(page_id, field)] = text
        before = pages
    return edits


def _edits_note(episode_dir: Path) -> str:
    edits = review_edits(episode_dir)
    if not edits:
        return ""
    lines = "\n".join(
        f"- `{pid}` 的 {field}：{text.replace(chr(10), ' ⏎ ')}"
        for (pid, field), text in edits.items()
    )
    return (
        "\n## 修修在圖卡審核頁親手改過的字\n"
        f"{lines}\n這些照抄，一個字都不改；⏎ 是他分的段，程式會放回去。"
        "貼文後來又改到同一句的，才照貼文。\n"
    )


def _caption_note(work_dir: Path) -> str:
    """第 10 步接在後面的一句：做過文案的，從那一份改。"""
    if not (work_dir / PREVIOUS_CAPTION).is_file():
        return ""
    before = (work_dir / PREVIOUS_CAPTION).as_posix()
    return (
        f"這一集有上次的文案 `{before}`，修修可能親手改過：照抄，"
        "只改貼文後來改到的句子、圖卡張數和留言關鍵字。"
    )


def _previous_note(work_dir: Path) -> str:
    before = previous_revision(work_dir)
    if before is None:
        return ""
    folder = str(before).replace("\\", "/")
    return (
        "\n## 上一版\n"
        f"這一集做過一版：那時的貼文是 `{folder}/{POST_COPY}`，草稿是 `{folder}/draft.json`。\n"
        "先比對兩份貼文改了哪裡。沒有受影響的卡，從上一版的草稿照抄，一個字都不改；"
        "只重寫貼文改到的那幾張，還有內文不是貼文原句或太長、第 3 步退回來的那幾張。\n"
    )


def instructions(policy: Policy, *, number: int) -> str:
    """給代理的工作說明。它看不到這個對話，所以每一步要做什麼、檔名、指令都寫死在這裡。"""
    ep = policy.episode_dir
    work = policy.work_dir
    rev = policy.revision
    py = str(policy.python).replace("\\", "/")
    ep_s = str(ep).replace("\\", "/")
    work_s = str(work).replace("\\", "/")
    lenses = "\n".join(f"- `{key}`：{brief}" for key, brief in _LENS_BRIEFS.items())
    values = {
        "rev": rev,
        "work": work_s,
        "episode": ep_s,
        "episode_id": ep.name,
        "number": str(number),
        "guest": guest_name(ep),
        "host": HOST,
        "python": py,
        "reviewer": REVIEWER,
        "lenses": lenses,
        "previous": _previous_note(work) + _edits_note(ep),
        "caption": _caption_note(work),
    }
    text = _PROMPT.read_text(encoding="utf-8").split("-->\n", 1)[1]
    return re.sub(r"<<(\w+)>>", lambda m: values[m.group(1)], text)


SYSTEM = (
    "你是《張修修的不正常人類研究所》的社群編輯，在背景照 repo 裡的手冊做 IG 圖卡。"
    "只照工作說明做，不問問題；做不下去就寫 blocked.md 停下。"
)


def reviewer() -> Any:
    from claude_agent_sdk import AgentDefinition

    return AgentDefinition(
        description="IG 圖卡查出處：只讀文案與逐字稿，把意見寫成一份審稿 JSON",
        prompt=(
            "你是 Podcast IG 圖卡的獨立 reviewer。只用交給你的 lens 看。"
            "每個 finding 都要引用文案實際的 page_id 與原字串（整集遺漏時 page_id 為 null），"
            "並附一個以上逐字稿 block ID；沒有可查證的證據就不要報。"
            "用 Write 把純 JSON 寫到交給你的那個檔，最後一則訊息只回「寫好了，N 條」。"
        ),
        tools=["Read", "Glob", "Grep", "Write"],
        model="inherit",
    )


# ── 跑一次 ─────────────────────────────────────────────────────────────────────


@dataclass
class Outcome:
    ok: bool
    summary: dict[str, Any]
    error: str = ""


async def run_agent(
    policy: Policy,
    *,
    number: int,
    timeout_s: float,
    on_message: Optional[Callable[[Any], None]] = None,
) -> Outcome:
    """開一個 SDK session 跑完工作說明。回傳代理最後一則訊息解析出來的摘要。"""
    import anyio
    from claude_agent_sdk import ClaudeAgentOptions, HookMatcher, query

    from shared.agent_sdk import l1_child_env, log_sdk_exception, log_sdk_message

    site = "ig_cards.autostart"
    tools = ["Read", "Glob", "Grep", "Write", "Edit", "Bash", "Task"]
    options = ClaudeAgentOptions(
        tools=tools,
        allowed_tools=tools,
        setting_sources=[],
        cwd=str(policy.repo_root),
        add_dirs=[str(policy.episode_dir), str(policy.template_dir)],
        env=l1_child_env(),
        model=MODEL,
        system_prompt={"type": "preset", "preset": "claude_code", "append": SYSTEM},
        agents={REVIEWER: reviewer()},
        hooks={"PreToolUse": [HookMatcher(matcher=None, hooks=[hook_for(policy)])]},
        max_turns=400,
        # 第 8 步要用 Read 打開每一張 1080×1350 的圖；一次讀幾張，CLI 的一則訊息就超過預設的 1 MB
        max_buffer_size=MAX_BUFFER_BYTES,
    )
    last_text = ""
    result: Any = None
    try:
        with anyio.fail_after(timeout_s):
            async for msg in query(prompt=instructions(policy, number=number), options=options):
                log_sdk_message(site, msg)
                if on_message is not None:
                    on_message(msg)
                kind = type(msg).__name__
                if kind == "AssistantMessage":
                    texts = [b.text for b in msg.content if hasattr(b, "text")]
                    if texts:
                        last_text = texts[-1]
                elif kind == "ResultMessage" and result is None:
                    result = msg
    except TimeoutError:
        return Outcome(False, {}, f"超過 {int(timeout_s // 60)} 分鐘還沒做完，停下來了")
    except Exception as exc:  # noqa: BLE001 — 原樣回報給工作台
        log_sdk_exception(site, exc)
        return Outcome(False, {}, f"{type(exc).__name__}: {str(exc)[:300]}")
    if result is not None and getattr(result, "is_error", False):
        return Outcome(False, {}, f"Claude 回報錯誤：{getattr(result, 'subtype', '')}")
    return Outcome(True, _summary(last_text))


def _summary(text: str) -> dict[str, Any]:
    match = re.search(r"\{[\s\S]*\}", text or "")
    if match:
        try:
            value = json.loads(match.group(0))
            if isinstance(value, dict):
                return value
        except json.JSONDecodeError:
            pass
    return {"notes": (text or "").strip()[:500]}


def verify_render(episode_dir: Path, revision: str) -> tuple[bool, str, int]:
    """確認這一版真的出好了：current.json 指到它，每一張都是 4:5 直式。"""
    from PIL import Image

    episode_dir = Path(episode_dir)
    work = episode_dir / "ig-carousel" / "editorial" / revision
    blocked = work / "blocked.md"
    if blocked.is_file():
        return False, "停下來了：" + blocked.read_text(encoding="utf-8").strip()[:400], 0
    try:
        current = json.loads((episode_dir / "ig-carousel" / "current.json").read_text("utf-8"))
    except (OSError, json.JSONDecodeError):
        return False, "沒有出圖（找不到 current.json）", 0
    if current.get("revision") != revision:
        return False, f"沒有出到這一版（current.json 還是 {current.get('revision')}）", 0
    pages = sorted((episode_dir / "ig-carousel" / "revisions" / revision / "pages").glob("*.png"))
    if not pages:
        return False, "這一版沒有任何一張圖", 0
    for page in pages:
        with Image.open(page) as image:
            if image.size != CAROUSEL_CANVAS:
                got, want = ("×".join(map(str, size)) for size in (image.size, CAROUSEL_CANVAS))
                return False, f"{page.name} 是 {got}，不是 {want}", 0
    return True, "", len(pages)
