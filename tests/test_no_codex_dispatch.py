"""修修 2026-12-29：程式與 skill 都不准再把工作交給 Codex，一律由當下的 agent 做。"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

_CODE_ROOTS = (
    "agents",
    "gateway",
    "scripts",
    "shared",
    "thousand_sunny",
    ".claude/skills",
    "skills",
)
_CODE_SUFFIXES = {".py", ".ps1", ".sh", ".cmd", ".bat", ".js", ".mjs", ".ts", ".html"}
_SPAWN = re.compile(
    r"codex\s+exec|codex\.(?:cmd|exe)|which\(\s*[\"']codex|[\[(]\s*[\"']codex[\"']\s*,\s*[\"']exec"
    r"|executor\s*=\s*[\"']codex",
    re.IGNORECASE,
)
_HANDOFF = re.compile(
    r"codex\s+(?:exec|prompt|computer|仍是備援)|(?:交接|等|交給|預設)\s*codex|codex\s*[:：]\s*`gpt"
    r"|--executor\s+<?codex",
    re.IGNORECASE,
)


def _hits(paths: list[Path], pattern: re.Pattern[str]) -> list[str]:
    return [
        f"{path.relative_to(ROOT).as_posix()}:{number}: {line.strip()[:120]}"
        for path in paths
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if pattern.search(line)
    ]


def test_no_code_spawns_or_labels_codex() -> None:
    paths = [
        path
        for root in _CODE_ROOTS
        for path in (ROOT / root).rglob("*")
        if path.suffix in _CODE_SUFFIXES and path.is_file() and "node_modules" not in path.parts
    ]
    assert paths
    assert _hits(paths, _SPAWN) == []


def test_no_live_manual_hands_work_to_codex() -> None:
    paths = [
        *(ROOT / ".claude/skills").rglob("*.md"),
        *(ROOT / "skills").rglob("*.md"),
        *(ROOT / "agents").rglob("CONTEXT.md"),
        ROOT / "CONTENT-PIPELINE.md",
    ]
    assert _hits(paths, _HANDOFF) == []


@pytest.mark.parametrize(
    "line",
    [
        '[codex_cmd, "exec"]  # codex.cmd',
        'subprocess.run(["codex", "exec", "-"])',
        'executor="codex",',
    ],
)
def test_spawn_pattern_catches_known_forms(line: str) -> None:
    assert _SPAWN.search(line)


@pytest.mark.parametrize(
    "line",
    [
        "**Codex prompt 模板**（直接 dispatch）",
        "`asset_requests.yaml` → Codex computer-use 下載",
        "- Codex：`gpt-5.6-terra`，reasoning `medium`。",
        "| 有 requests、無 manifest | 等 Codex |",
        "Envato（批次交接 Codex）",
    ],
)
def test_handoff_pattern_catches_the_retired_wording(line: str) -> None:
    assert _HANDOFF.search(line)
