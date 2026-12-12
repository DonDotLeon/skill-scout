"""Everything that stays on this machine: installed skills, usage, interest profile."""
from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path
from typing import Dict, Iterable, Iterator, List, Optional

from .util import CLAUDE_HOME, parse_frontmatter, tokenize

_COMMAND_RE = re.compile(r"<command-name>/?([^<]+)</command-name>")
BUILTIN_COMMANDS = frozenset("""model autocompact compact clear help config cost login logout
    mcp permissions resume status memory init doctor review fast effort exit plugin plugins agents
    hooks context export add-dir ide vim theme usage bug""".split())
_NOISE_PREFIXES = ("<command-", "<local-command", "<system-reminder", "Caveat:", "[Request interrupted")


def skill_roots(project_dir: Optional[Path] = None) -> List[Path]:
    roots = [CLAUDE_HOME / "skills", CLAUDE_HOME / "plugins"]
    if project_dir:
        roots.append(project_dir / ".claude" / "skills")
    return [root for root in roots if root.exists()]


def installed_skills(project_dir: Optional[Path] = None) -> List[Dict[str, str]]:
    """All SKILL.md files Claude Code can load, with name + description."""
    seen: Dict[str, Dict[str, str]] = {}
    for root in skill_roots(project_dir):
        for skill_file in root.rglob("SKILL.md"):
            if ".trash" in skill_file.parts:
                continue
            try:
                meta = parse_frontmatter(skill_file.read_text(errors="ignore")[:8000])
            except OSError:
                continue
            name = meta.get("name") or skill_file.parent.name
            seen.setdefault(name, {
                "name": name,
                "description": meta.get("description", "")[:400],
                "path": str(skill_file.parent),
                "kind": "plugin" if "plugins" in skill_file.parts else "user",
            })
    return sorted(seen.values(), key=lambda s: s["name"].lower())


def _transcripts() -> Iterator[Path]:
    projects = CLAUDE_HOME / "projects"
    if projects.exists():
        yield from projects.glob("*/*.jsonl")


def _records(paths: Iterable[Path]) -> Iterator[dict]:
    for path in paths:
        try:
            with path.open(errors="ignore") as handle:
                for line in handle:
                    try:
                        yield json.loads(line)
                    except json.JSONDecodeError:
                        continue
        except OSError:
            continue


def _user_text(record: dict) -> str:
    """The text a person typed, or '' for tool results and harness noise."""
    if record.get("type") != "user" or record.get("isMeta"):
        return ""
    content = (record.get("message") or {}).get("content")
    if isinstance(content, list):
        parts = [b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"]
        content = "\n".join(parts)
    if not isinstance(content, str) or content.startswith(_NOISE_PREFIXES):
        return ""
    return content


def usage(paths: Optional[Iterable[Path]] = None) -> Dict[str, int]:
    """How often each skill or slash command was used across all sessions."""
    counts: Counter = Counter()
    for record in _records(paths if paths is not None else _transcripts()):
        content = (record.get("message") or {}).get("content")
        if isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") == "tool_use" and block.get("name") == "Skill":
                    skill = (block.get("input") or {}).get("skill")
                    if skill:
                        counts[skill] += 1
        text = json.dumps(content) if content else ""
        for command in _COMMAND_RE.findall(text):
            if command.strip() not in BUILTIN_COMMANDS:
                counts[command.strip()] += 1
    return dict(counts.most_common())


def interest_keywords(paths: Optional[Iterable[Path]] = None, top: int = 40) -> List[Dict[str, object]]:
    """Frequent words in the user's own prompts. Stays local: never sent anywhere by this tool."""
    counts: Counter = Counter()
    for record in _records(paths if paths is not None else _transcripts()):
        text = _user_text(record)
        if text:
            counts.update(set(tokenize(text[:4000])))
    return [{"word": word, "sessions": n} for word, n in counts.most_common(top) if n > 1]


def profile(project_dir: Optional[Path] = None) -> Dict[str, object]:
    skills = installed_skills(project_dir)
    used = usage()
    return {
        "installed": skills,
        "installed_count": len(skills),
        "usage": used,
        "never_used": [s["name"] for s in skills if not _was_used(s["name"], used)],
        "interests": interest_keywords(),
    }


def _was_used(name: str, used: Dict[str, int]) -> bool:
    return any(key == name or key.endswith(":" + name) for key in used)
