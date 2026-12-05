"""Loader for the agent definition sheets in ``docs/agents``.

The sheets are the reviewed statement of what each agent is for. Their front matter
is machine-readable and is the input to the seed (``cms.services.agent_registry``)
and to ``scripts/check_agent_sheets.py``. Standard library only.

Front matter uses a deliberately small YAML subset: ``key: value`` scalars and
``- item`` lists.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

SHEETS_DIR = Path(__file__).resolve().parents[2] / "docs" / "agents"
SKIP = {"README.md", "_template.md"}

REQUIRED = ("agent_id", "name", "kind", "status", "direction",
            "requires_verification", "languages", "tools")


@dataclass(frozen=True)
class AgentSheet:
    agent_id: str
    name: str
    kind: str                       # coordinator | specialist
    status: str
    direction: str                  # inbound | outbound
    requires_verification: bool
    max_turns_per_task: int
    languages: tuple[str, ...]
    owns_codes: tuple[str, ...]
    tools: tuple[str, ...]
    description: str = ""
    path: Path | None = field(default=None, compare=False)


def parse_front_matter(text: str) -> dict:
    """Parse the YAML subset the sheets use."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        raise ValueError("no front matter")
    data: dict = {}
    current: str | None = None
    for raw in lines[1:]:
        if raw.strip() == "---":
            return data
        line = raw.split(" #", 1)[0].rstrip()
        if not line.strip():
            continue
        item = re.match(r"^\s+-\s+(.+)$", line)
        if item:
            if current is None or not isinstance(data.get(current), list):
                raise ValueError(f"list item outside a list: {raw!r}")
            data[current].append(item.group(1).strip())
            continue
        pair = re.match(r"^([A-Za-z_][A-Za-z0-9_]*):\s*(.*)$", line)
        if not pair:
            raise ValueError(f"cannot parse line: {raw!r}")
        key, value = pair.group(1), pair.group(2).strip()
        if value:
            data[key] = value
            current = None
        else:
            data[key] = []
            current = key
    raise ValueError("front matter is not closed with ---")


def _description(text: str) -> str:
    """First paragraph under '## 1. Description', flattened to one line."""
    match = re.search(r"^## 1\. Description\s*\n(.*?)(?=^## )", text,
                      re.MULTILINE | re.DOTALL)
    if not match:
        return ""
    paragraph = match.group(1).strip().split("\n\n", 1)[0]
    return " ".join(paragraph.split())


def _bool(value, default: bool = False) -> bool:
    if value is None:
        return default
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def load_sheet(path: Path) -> AgentSheet:
    text = path.read_text(encoding="utf-8")
    fm = parse_front_matter(text)
    missing = [k for k in REQUIRED if k not in fm]
    if missing:
        raise ValueError(f"{path.name}: missing keys {missing}")
    return AgentSheet(
        agent_id=fm["agent_id"], name=fm["name"], kind=fm["kind"],
        status=fm["status"], direction=fm["direction"],
        requires_verification=_bool(fm.get("requires_verification")),
        max_turns_per_task=int(fm.get("max_turns_per_task", 8)),
        languages=tuple(fm.get("languages", [])),
        owns_codes=tuple(fm.get("owns_codes", [])),
        tools=tuple(fm.get("tools", [])),
        description=_description(text), path=path)


def sheet_paths(directory: Path | None = None) -> list[Path]:
    return sorted(p for p in (directory or SHEETS_DIR).glob("*.md")
                  if p.name not in SKIP)


def load_sheets(directory: Path | None = None) -> list[AgentSheet]:
    return [load_sheet(p) for p in sheet_paths(directory)]
