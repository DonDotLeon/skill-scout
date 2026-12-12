"""Command line interface. Run `python3 scripts/scout.py --help`."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Dict, List

from . import local, rank, sources
from .install import InstallError, as_text, fetch_files, install, uninstall
from .safety import scan
from .util import CACHE_DIR, write_private

LAST_RESULTS = CACHE_DIR / "last-results.json"


def _emit(data: object, as_json: bool, render) -> None:
    if as_json:
        print(json.dumps(data, indent=2, ensure_ascii=False))
    else:
        print(render(data))


def _table(results: List[Dict[str, object]]) -> str:
    if not results:
        return "No matches."
    lines = ["| # | Skill | Source | ★ | Why it fits |", "|---|---|---|---|---|"]
    for i, r in enumerate(results, 1):
        desc = str(r.get("description", "")).replace("|", "/").replace("\n", " ")[:110]
        mark = " ✓" if r.get("verified") else ""
        lines.append(f"| {i} | [{r['name']}]({r.get('url', '')}){mark} | {r['source']} | "
                     f"{r.get('stars') or ''} | {desc} |")
    return "\n".join(lines)


def cmd_profile(args) -> None:
    data = local.profile(Path.cwd())
    def render(d):
        used = ", ".join(f"{k} ({v})" for k, v in list(d["usage"].items())[:15]) or "none yet"
        words = ", ".join(i["word"] for i in d["interests"][:25])
        return (f"Installed skills: {d['installed_count']}\nMost used: {used}\n"
                f"Never used: {', '.join(d['never_used'][:30])}\nTopics you talk about: {words}")
    _emit(data, args.json, render)


def _search(queries: List[str], args) -> Dict[str, object]:
    installed = [s["name"] for s in local.installed_skills(Path.cwd())]
    interests = [i["word"] for i in local.interest_keywords()] if args.personal else []
    merged: List[Dict[str, object]] = []
    errors: Dict[str, str] = {}
    only = args.sources.split(",") if args.sources else None
    for query in queries:
        found, errs = sources.search_all(query, only)
        errors.update(errs)
        merged += rank.rank(found, query, installed, interests, limit=args.limit,
                            include_installed=args.include_installed)
    results = sorted(rank.dedupe(merged), key=lambda r: float(r["score"]), reverse=True)[: args.limit]
    CACHE_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_private(LAST_RESULTS, json.dumps(results))
    return {"queries": queries, "results": results, "errors": errors}


def cmd_search(args) -> None:
    data = _search(args.query, args)
    def render(d):
        out = _table(d["results"])
        if d["errors"]:
            out += "\n\nSources that failed: " + "; ".join(f"{k}: {v}" for k, v in d["errors"].items())
        return out
    _emit(data, args.json, render)


def _pick(ident: str) -> Dict[str, object]:
    if not LAST_RESULTS.exists():
        raise InstallError("run a search first")
    try:
        saved = json.loads(LAST_RESULTS.read_text())
    except (OSError, ValueError) as error:
        raise InstallError("last search results are unreadable; search again") from error
    record = rank.find(saved if isinstance(saved, list) else [], ident)
    if record is None:
        raise InstallError(f"'{ident}' is not in the last search results")
    return record


def cmd_inspect(args) -> None:
    record = _pick(args.ident)
    files, skipped = fetch_files(record)
    report = scan({rel: as_text(data) for rel, data in files.items()})
    data = {"record": record, "safety": report, "skipped": skipped,
            "skill_md": as_text(files.get("SKILL.md", ""))[: args.chars]}
    _emit(data, args.json, lambda d: (
        f"# {record['name']}  ({record['source']})\n{record.get('url')}\n\n"
        f"Safety: {report['level']}  files: {', '.join(report['files'])}\n"
        + "".join(f"- [{f['level']}] {f['label']} ({f['file']}:{f['line']})\n" for f in report["findings"])
        + f"\n---\n{d['skill_md']}"))


def cmd_install(args) -> None:
    results = []
    for ident in args.ident:
        try:
            results.append(install(_pick(ident), force=args.force, dry_run=args.dry_run))
        except (InstallError, RuntimeError, ValueError, KeyError, OSError) as error:
            results.append({"name": ident, "installed": False, "target": "-", "reason": str(error),
                            "safety": {"level": "unknown"}})
    _emit(results, args.json, lambda rs: "\n".join(
        f"{'✓ installed' if r['installed'] else '✗ not installed'}: {r['name']} → {r['target']} "
        f"(safety: {r['safety']['level']}){'' if r['installed'] else ' – ' + str(r.get('reason'))}"
        f"{' – note: ' + str(r['note']) if r.get('note') else ''}"
        for r in rs))


def cmd_uninstall(args) -> None:
    print(f"moved to {uninstall(args.name)}")


def cmd_sources(args) -> None:
    _emit(list(sources.SOURCES), args.json, lambda s: "\n".join(s))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="scout", description="Find, check and install Claude skills.")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("profile", help="installed skills, usage and your topics (local only)").set_defaults(func=cmd_profile)

    search = sub.add_parser("search", help="search all sources; several queries allowed")
    search.add_argument("query", nargs="+")
    search.add_argument("--limit", type=int, default=15)
    search.add_argument("--sources", help="comma list, see `scout sources`")
    search.add_argument("--personal", action="store_true", help="boost results that match your topics")
    search.add_argument("--include-installed", action="store_true")
    search.set_defaults(func=cmd_search)

    inspect = sub.add_parser("inspect", help="read a result's SKILL.md and run the safety check")
    inspect.add_argument("ident", help="number from the last search, or name")
    inspect.add_argument("--chars", type=int, default=4000)
    inspect.set_defaults(func=cmd_inspect)

    inst = sub.add_parser("install", help="install results from the last search")
    inst.add_argument("ident", nargs="+")
    inst.add_argument("--dry-run", action="store_true")
    inst.add_argument("--force", action="store_true", help="install even if the safety check says danger")
    inst.set_defaults(func=cmd_install)

    uninst = sub.add_parser("uninstall", help="move a skill-scout-installed skill to the trash")
    uninst.add_argument("name")
    uninst.set_defaults(func=cmd_uninstall)

    sub.add_parser("sources", help="list sources").set_defaults(func=cmd_sources)
    return parser


def main(argv: List[str] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        args.func(args)
    except (InstallError, RuntimeError, ValueError, KeyError, OSError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0
