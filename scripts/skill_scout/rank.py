"""Score, de-duplicate and annotate search results."""
from __future__ import annotations

import math
import re
from typing import Dict, Iterable, List, Optional, Set

from .util import tokenize

Record = Dict[str, object]

SOURCE_TRUST = {
    "plugin-directory": 1.0,
    "curated": 1.0,
    "claude-plugins.dev": 0.6,
    "skillmd": 0.5,
    "skillsdirectory": 0.4,
    "github": 0.3,
}


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def relevance(record: Record, query_words: Set[str]) -> float:
    if not query_words:
        return 0.0
    name_words = set(tokenize(str(record.get("name", "")).replace("-", " ")))
    desc_words = set(tokenize(str(record.get("description", ""))))
    hits = 3.0 * len(query_words & name_words) + 1.0 * len(query_words & desc_words)
    return hits / len(query_words)


def score(record: Record, query_words: Set[str], interests: Set[str]) -> float:
    source = str(record.get("source", "")).split(":", 1)[0]
    popularity = math.log10(1 + int(record.get("stars") or 0)) * 0.4
    popularity += math.log10(1 + int(record.get("installs") or 0)) * 0.3
    trust = SOURCE_TRUST.get(source, 0.3) + (0.5 if record.get("verified") else 0.0)
    profile_fit = 0.2 * len(interests & set(tokenize(str(record.get("description", "")))))
    has_description = 0.0 if record.get("description") else -1.0
    return round(relevance(record, query_words) * 2.0 + popularity + trust + min(profile_fit, 1.0)
                 + has_description, 3)


def dedupe(records: Iterable[Record]) -> List[Record]:
    """Keep the best-scored record per skill name; remember the other sources."""
    best: Dict[str, Record] = {}
    for record in records:
        key = _norm(str(record.get("name", "")))
        if not key:
            continue
        current = best.get(key)
        seen = set(record.get("also_in", [])) | {record["source"]}
        if current is not None:
            seen |= set(current.get("also_in", [])) | {current["source"]}
        better = current is None or float(record["score"]) > float(current["score"])
        winner = record if better else current
        best[key] = {**winner, "also_in": sorted(seen - {winner["source"]})}
    return list(best.values())


def rank(records: Iterable[Record], query: str, installed_names: Iterable[str] = (),
         interests: Iterable[str] = (), limit: int = 20, min_relevance: float = 0.3,
         include_installed: bool = False) -> List[Record]:
    query_words = set(tokenize(query))
    interest_set = set(interests)
    installed = {_norm(n.split(":")[-1]) for n in installed_names}
    scored = []
    for record in records:
        if relevance(record, query_words) < min_relevance:
            continue
        is_installed = _norm(str(record.get("name", ""))) in installed
        if is_installed and not include_installed:
            continue
        scored.append({**record, "installed": is_installed,
                       "score": score(record, query_words, interest_set)})
    ordered = sorted(dedupe(scored), key=lambda r: float(r["score"]), reverse=True)
    return ordered[:limit]


def find(records: Iterable[Record], ident: str) -> Optional[Record]:
    """Look a record up by full id, by list number (1-based) or by name."""
    items = list(records)
    if ident.isdigit() and 0 < int(ident) <= len(items):
        return items[int(ident) - 1]
    for record in items:
        if record.get("id") == ident:
            return record
    wanted = _norm(ident)
    return next((r for r in items if _norm(str(r.get("name", ""))) == wanted), None)
