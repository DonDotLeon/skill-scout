"""Public skill sources. Each adapter turns one query into normalized records.

Record shape:
  id, name, description, source, url, stars, installs, verified,
  install: {"type": "github", "owner", "repo", "ref", "path"}
         | {"type": "raw", "url"}
         | {"type": "repo", "owner", "repo"}          (path resolved at install time)
         | {"type": "plugin", "repo_url", "path"}     (install via plugin manager)
"""
from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Dict, List, Optional, Tuple

from .util import (CLAUDE_HOME, github_api, github_token, http_get, http_json, parse_frontmatter, quote,
                   quote_path, tokenize, valid_github_name)

Record = Dict[str, object]

CURATED_REPOS: List[Tuple[str, str, str]] = [
    ("anthropics", "skills", "main"),
    ("obra", "superpowers", "main"),
    ("mattpocock", "skills", "main"),
    ("obsidianmd", "obsidian-skills", "main"),
    ("coreyhaines31", "marketingskills", "main"),
    ("K-Dense-AI", "scientific-agent-skills", "main"),
]

_ESCAPED_RE = re.compile(r"\\u([0-9a-fA-F]{4})")
_RAW_RE = re.compile(r"raw\.githubusercontent\.com/([^/]+)/([^/]+)/([^/]+)/(.+)/SKILL\.md$")


def make_record(**fields: object) -> Record:
    base: Record = {"stars": 0, "installs": 0, "verified": False, "description": "", "url": ""}
    record = {**base, **fields}
    record["description"] = clean_text(str(record.get("description") or ""))
    record["id"] = f"{record['source']}:{record['name']}:{record.get('url', '')}"
    return record


def clean_text(text: str) -> str:
    """Undo double-escaped unicode some registries return, collapse whitespace."""
    text = _ESCAPED_RE.sub(lambda m: chr(int(m.group(1), 16)), text)
    return " ".join(text.split())


def github_install_from_raw(raw_url: str) -> Optional[Dict[str, str]]:
    match = _RAW_RE.search(raw_url or "")
    if not match:
        return None
    owner, repo, ref, path = match.groups()
    return {"type": "github", "owner": owner, "repo": repo, "ref": ref, "path": path}


def _dict(data: object) -> dict:
    if not isinstance(data, dict):
        raise RuntimeError("unexpected response shape")
    return data


def _items(data: object, key: str) -> List[dict]:
    items = _dict(data).get(key) or []
    return [i for i in items if isinstance(i, dict)] if isinstance(items, list) else []


def _int(value: object) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def search_skillmd(query: str, limit: int = 15) -> List[Record]:
    data = http_json(f"https://api.skillmd.com/v1/search?q={quote(query)}")
    return [
        make_record(
            name=item.get("title") or item["slug"].split("/")[-1],
            description=item.get("description", ""),
            source="skillmd",
            url=f"https://skillmd.com/skills/{item['slug']}",
            verified=bool(item.get("verified")),
            install={"type": "raw", "url": item.get("raw_url", "")},
        )
        for item in _items(data, "items")[:limit]
        if isinstance(item.get("slug"), str)
    ]


def search_claude_plugins_dev(query: str, limit: int = 15) -> List[Record]:
    data = http_json(f"https://api.claude-plugins.dev/api/skills/search?q={quote(query)}&limit={limit}")
    records = []
    for item in _items(data, "skills"):
        meta = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
        install = github_install_from_raw(meta.get("rawFileUrl", "")) or {
            "type": "repo", "owner": meta.get("repoOwner", ""), "repo": meta.get("repoName", "")}
        records.append(make_record(
            name=item.get("name", "?"),
            description=item.get("description", ""),
            source="claude-plugins.dev",
            url=item.get("sourceUrl", ""),
            stars=_int(item.get("stars")),
            installs=_int(item.get("installs")),
            install=install,
        ))
    return records


def search_skillsdirectory(query: str, limit: int = 15) -> List[Record]:
    data = http_json(f"https://www.skillsdirectory.com/api/registry?q={quote(query)}&limit={limit}")
    records = []
    for item in _items(data, "skills")[:limit]:
        owner, _, repo = str(item.get("repository") or "/").partition("/")
        records.append(make_record(
            name=item.get("name", "?"),
            description=item.get("description", ""),
            source="skillsdirectory",
            url=f"https://www.skillsdirectory.com/skills/{item.get('slug', '')}",
            stars=_int(item.get("stars")),
            verified=bool(item.get("verified")),
            install={"type": "repo", "owner": owner, "repo": repo, "hint": item.get("slug", "")},
        ))
    return records


def search_github(query: str, limit: int = 8) -> List[Record]:
    """GitHub code search for SKILL.md files. Needs a token (gh auth login)."""
    if not github_token():
        return []
    data = github_api(f"search/code?q={quote(query + ' filename:SKILL.md')}&per_page={limit}")
    items = [i for i in _items(data, "items") if i.get("name") == "SKILL.md"]
    with ThreadPoolExecutor(max_workers=8) as pool:
        return [r for r in pool.map(_github_item_record, items) if r]


def _github_item_record(item: dict) -> Optional[Record]:
    repo = item.get("repository") if isinstance(item.get("repository"), dict) else {}
    owner, _, name = str(repo.get("full_name", "/")).partition("/")
    if not (valid_github_name(owner) and valid_github_name(name)):
        return None
    path = str(item.get("path", ""))
    folder = path.rsplit("/", 1)[0] if "/" in path else ""
    ref = (str(item.get("html_url", "")).split("/blob/", 1)[-1].split("/", 1)[0]) or "HEAD"
    raw = f"https://raw.githubusercontent.com/{owner}/{name}/{quote(ref)}/{quote_path(path)}"
    try:
        meta = parse_frontmatter(http_get(raw, ttl=86400)[:8000])
    except RuntimeError:
        return None
    return make_record(
        name=meta.get("name") or folder.rsplit("/", 1)[-1] or name,
        description=meta.get("description", ""),
        source="github",
        url=item.get("html_url", ""),
        install={"type": "github", "owner": owner, "repo": name, "ref": ref, "path": folder},
    )


def curated_index() -> List[Record]:
    """All skills of well-known repos, cached for a day."""
    records: List[Record] = []
    for owner, repo, ref in CURATED_REPOS:
        try:
            tree = github_api(f"repos/{owner}/{repo}/git/trees/{ref}?recursive=1", ttl=86400)
        except RuntimeError:
            continue
        entries = tree.get("tree", []) if isinstance(tree, dict) else []
        paths = [t["path"] for t in entries if isinstance(t, dict) and str(t.get("path", "")).endswith("SKILL.md")]
        with ThreadPoolExecutor(max_workers=8) as pool:
            records += [r for r in pool.map(lambda p: _curated_record(owner, repo, ref, p), paths) if r]
    return records


def _curated_record(owner: str, repo: str, ref: str, path: str) -> Optional[Record]:
    folder = path.rsplit("/", 1)[0] if "/" in path else ""
    try:
        meta = parse_frontmatter(http_get(
            f"https://raw.githubusercontent.com/{owner}/{repo}/{ref}/{quote_path(path)}", ttl=86400)[:8000])
    except RuntimeError:
        return None
    return make_record(
        name=meta.get("name") or folder.rsplit("/", 1)[-1],
        description=meta.get("description", ""),
        source=f"curated:{owner}/{repo}",
        url=f"https://github.com/{owner}/{repo}/tree/{ref}/{folder}",
        verified=owner == "anthropics",
        install={"type": "github", "owner": owner, "repo": repo, "ref": ref, "path": folder},
    )


def search_curated(query: str, limit: int = 15) -> List[Record]:
    words = set(tokenize(query))
    hits = [r for r in curated_index() if words & set(tokenize(f"{r['name']} {r['description']}"))]
    return hits[:limit]


def search_plugin_catalog(query: str, limit: int = 15) -> List[Record]:
    """Claude's plugin directory, as cached locally by the desktop app / CLI."""
    cache = CLAUDE_HOME / "plugins" / "plugin-directory-cache-v2.json"
    if not cache.exists():
        return []
    listings = json.loads(cache.read_text()).get("listings", [])
    words = set(tokenize(query))
    records = []
    for item in listings:
        if not words & set(tokenize(f"{item.get('name', '')} {item.get('summary', '')}")):
            continue
        repo = (item.get("source") or {}).get("repository") or {}
        reviewer = ((item.get("checks") or {}).get("review") or {}).get("by") or {}
        url = repo.get("url", "") + (f"/tree/HEAD/{repo['path']}" if repo.get("path") else "")
        records.append(make_record(
            name=item.get("name", "?"),
            description=item.get("summary", ""),
            source="plugin-directory",
            url=url,
            verified=reviewer.get("type") in ("anthropic", "partner"),
            install={"type": "plugin", "repo_url": repo.get("url", ""), "path": repo.get("path", "")},
        ))
    return records[: limit * 3]


SOURCES: Dict[str, Callable[[str], List[Record]]] = {
    "plugin-directory": search_plugin_catalog,
    "curated": search_curated,
    "skillmd": search_skillmd,
    "claude-plugins.dev": search_claude_plugins_dev,
    "skillsdirectory": search_skillsdirectory,
    "github": search_github,
}


def search_all(query: str, only: Optional[List[str]] = None) -> Tuple[List[Record], Dict[str, str]]:
    """Run all sources in parallel. Returns (records, errors per source)."""
    chosen = {k: v for k, v in SOURCES.items() if not only or k in only}
    records: List[Record] = []
    errors: Dict[str, str] = {}

    def run(item: Tuple[str, Callable[[str], List[Record]]]):
        name, func = item
        try:
            return name, func(query), None
        except Exception as error:  # one broken source must not stop the others
            return name, [], f"{type(error).__name__}: {error}"

    with ThreadPoolExecutor(max_workers=len(chosen) or 1) as pool:
        for name, found, error in pool.map(run, chosen.items()):
            records += found
            if error:
                errors[name] = error
    return records, errors
