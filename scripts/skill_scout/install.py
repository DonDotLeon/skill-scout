"""Download a skill, check it, and install it into ~/.claude/skills."""
from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import time
from pathlib import Path, PurePosixPath
from typing import Dict, List, Optional, Tuple, Union

from .safety import scan
from .util import (CLAUDE_HOME, github_api, http_get_bytes, parse_frontmatter, quote,
                   quote_path, valid_github_name)

Record = Dict[str, object]
Files = Dict[str, Union[str, bytes]]
MAX_FILES = 60
MAX_BYTES = 1_000_000
PROVENANCE = ".skill-scout.json"


class InstallError(RuntimeError):
    pass


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def _check_repo(owner: str, repo: str) -> None:
    if not (valid_github_name(owner) and valid_github_name(repo)):
        raise InstallError(f"invalid repository name: {owner!r}/{repo!r}")


def _tree(owner: str, repo: str, ref: str) -> List[dict]:
    _check_repo(owner, repo)
    data = github_api(f"repos/{owner}/{repo}/git/trees/{quote(ref)}?recursive=1", ttl=3600)
    if not isinstance(data, dict) or data.get("truncated"):
        raise InstallError(f"{owner}/{repo} is too large to list; install it by hand")
    return [t for t in data.get("tree", []) if isinstance(t, dict) and t.get("type") == "blob"]


def _folder(path: str) -> str:
    return path.rsplit("/", 1)[0] if "/" in path else ""


def resolve_repo(install: Dict[str, str], name: str) -> Dict[str, str]:
    """Turn {"type": "repo"} into a concrete github folder by matching SKILL.md files."""
    owner, repo = install.get("owner", ""), install.get("repo", "")
    _check_repo(owner, repo)
    meta = github_api(f"repos/{owner}/{repo}")
    ref = meta.get("default_branch", "main") if isinstance(meta, dict) else "main"
    skills = [b["path"] for b in _tree(owner, repo, ref) if str(b.get("path", "")).endswith("SKILL.md")]
    if not skills:
        raise InstallError(f"no SKILL.md in {owner}/{repo}")
    hint = _norm(install.get("hint", ""))
    if hint.startswith(_norm(owner)):
        hint = hint[len(_norm(owner)):]
    wanted = {w for w in (_norm(name), hint) if w}
    match = next((p for p in skills if _folder(p) and _norm(_folder(p).rsplit("/", 1)[-1]) in wanted), None)
    if match is None and len(skills) == 1:
        match = skills[0]
    if match is None:
        raise InstallError(f"{owner}/{repo} has {len(skills)} skills; none matches '{name}'")
    return {"type": "github", "owner": owner, "repo": repo, "ref": ref, "path": _folder(match)}


def fetch_files(record: Record) -> Tuple[Files, List[str]]:
    """Returns (files, skipped paths)."""
    install = dict(record.get("install") or {})
    kind = install.get("type")
    if kind == "plugin":
        raise InstallError("this is a plugin, not a single skill: install it from Claude's plugin "
                           f"directory or with /plugin ({install.get('repo_url')})")
    if kind == "raw":
        if not install.get("url"):
            raise InstallError("registry gives no download link")
        return {"SKILL.md": http_get_bytes(str(install["url"]))}, []
    if kind == "repo":
        install = resolve_repo(install, str(record.get("name", "")))
    if install.get("type") != "github":
        raise InstallError(f"unknown install type: {kind}")
    return _fetch_github_folder(install)


def _fetch_github_folder(install: Dict[str, str]) -> Tuple[Files, List[str]]:
    owner, repo = install.get("owner", ""), install.get("repo", "")
    ref, path = install.get("ref") or "HEAD", install.get("path", "")
    _check_repo(owner, repo)
    blobs = _list_folder(owner, repo, ref, path)
    prefix = f"{path}/" if path else ""
    files: Files = {}
    skipped: List[str] = []
    for blob in blobs:
        rel = blob["path"][len(prefix):]
        if int(blob.get("size") or 0) > MAX_BYTES:
            skipped.append(rel)
            continue
        url = f"https://raw.githubusercontent.com/{owner}/{repo}/{quote(ref)}/{quote_path(blob['path'])}"
        files[rel] = http_get_bytes(url)
    if "SKILL.md" not in files:
        raise InstallError("no SKILL.md at the top of that folder")
    return files, skipped


def _list_folder(owner: str, repo: str, ref: str, path: str) -> List[dict]:
    """Files under one folder via the contents API (works in huge repos too)."""
    blobs: List[dict] = []
    pending = [path]
    while pending:
        folder = pending.pop()
        data = github_api(f"repos/{owner}/{repo}/contents/{quote_path(folder)}?ref={quote(ref)}", ttl=3600)
        if not isinstance(data, list):
            raise InstallError(f"{folder or '/'} is not a folder in {owner}/{repo}")
        for entry in data:
            if not isinstance(entry, dict):
                continue
            if entry.get("type") == "dir":
                pending.append(str(entry.get("path", "")))
            elif entry.get("type") == "file":
                blobs.append(entry)
            if len(blobs) + len(pending) > MAX_FILES:
                raise InstallError(f"folder has more than {MAX_FILES} files; install it by hand")
    return blobs


def as_text(data: Union[str, bytes]) -> str:
    return data if isinstance(data, str) else data.decode("utf-8", errors="replace")


def target_dir(files: Files, record: Record, skills_dir: Optional[Path] = None) -> Path:
    meta = parse_frontmatter(as_text(files.get("SKILL.md", ""))[:8000])
    name = meta.get("name") or str(record.get("name", "skill"))
    slug = re.sub(r"[^a-z0-9\-]+", "-", name.lower()).strip("-") or "skill"
    return (skills_dir or CLAUDE_HOME / "skills") / slug


def _safe_relative(rel: str) -> bool:
    pure = PurePosixPath(rel)
    return bool(pure.parts) and not pure.is_absolute() and ".." not in pure.parts and "\\" not in rel


def write_skill(files: Files, record: Record, report: Dict[str, object],
                skills_dir: Optional[Path] = None) -> Path:
    target = target_dir(files, record, skills_dir)
    if target.exists():
        raise InstallError(f"{target} already exists; nothing was overwritten")
    for rel in files:
        if not _safe_relative(rel):
            raise InstallError(f"unsafe path in skill: {rel}")
    target.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".skill-scout-", dir=str(target.parent)))
    try:
        for rel, data in files.items():
            out = staging / rel
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))
        provenance = {"source": record.get("source"), "url": record.get("url"),
                      "install": record.get("install"), "safety": report.get("level"),
                      "installed_at": time.strftime("%Y-%m-%dT%H:%M:%S")}
        (staging / PROVENANCE).write_text(json.dumps(provenance, indent=2))
        os.rename(staging, target)
    except OSError as error:
        shutil.rmtree(staging, ignore_errors=True)
        raise InstallError(f"could not write {target}: {error}") from error
    return target


def install(record: Record, force: bool = False, dry_run: bool = False,
            skills_dir: Optional[Path] = None) -> Dict[str, object]:
    files, skipped = fetch_files(record)
    report = scan({rel: as_text(data) for rel, data in files.items()})
    result: Dict[str, object] = {"name": record.get("name"), "safety": report,
                                 "target": str(target_dir(files, record, skills_dir))}
    notes = []
    if (record.get("install") or {}).get("type") == "raw":
        notes.append("registry gives only SKILL.md; files it mentions may be missing")
    if skipped:
        notes.append(f"skipped files over {MAX_BYTES // 1000} KB: {', '.join(skipped)}")
    if notes:
        result["note"] = "; ".join(notes)
    if dry_run:
        return {**result, "installed": False, "reason": "dry run"}
    if report["level"] == "danger" and not force:
        return {**result, "installed": False, "reason": "blocked by safety check (use --force after reading it)"}
    path = write_skill(files, record, report, skills_dir)
    return {**result, "installed": True, "target": str(path)}


def uninstall(name: str, skills_dir: Optional[Path] = None) -> Path:
    """Move a skill to the trash, only if skill-scout installed it (provenance file present)."""
    base = (skills_dir or CLAUDE_HOME / "skills").resolve()
    target = (base / name).resolve()
    if not name or target.parent != base:
        raise InstallError(f"invalid skill name: {name!r}")
    if not (target / PROVENANCE).exists():
        raise InstallError(f"{target} was not installed by skill-scout; left untouched")
    stamp = f"{target.name}-{int(time.time())}"
    for trash in (Path.home() / ".Trash", CLAUDE_HOME / "skill-scout-trash"):
        try:
            trash.mkdir(parents=True, exist_ok=True)
            destination = trash / stamp
            shutil.move(str(target), str(destination))
            return destination
        except OSError:
            continue
    raise InstallError(f"could not move {target} to the trash")
