"""Shared helpers: HTTP with cache, frontmatter parsing, tokenizing."""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

USER_AGENT = "skill-scout/1.0 (+https://github.com/DonDotLeon/skill-scout)"
DEFAULT_TIMEOUT = 15
CACHE_DIR = Path(os.environ.get("SKILL_SCOUT_CACHE", Path.home() / ".cache" / "skill-scout"))
CLAUDE_HOME = Path(os.environ.get("CLAUDE_HOME", Path.home() / ".claude"))

STOPWORDS = frozenset(
    """
    a an and are as at be but by can could do does for from had has have how i if in into is it its
    just let like make me my no not of on or our please so some than that the their them then there
    these this to up us use using was we what when where which who why will with would you your yes
    also all any get got want need new one two out over more very now here only should may might
    der die das und ist ein eine einen einem einer nicht mit von zu im in den dem des auf für fur
    ich du er sie es wir ihr mir mich dir dich sich bitte mal noch auch aber oder wenn dann dass
    so wie was wo wer warum kann soll will muss machen mach mache macht hab habe hat haben sein
    bin bist sind war ja nein nur schon jetzt hier da alle alles man am um aus bei nach vor über
    uber unter durch gibt geht gut gerne einfach ganz immer sehr viel mehr kein keine diese dieser
    dieses denn doch etwas weil also sowie ob wird werden wurde ok okay danke hallo hey claude
    file files code skill skills user users message messages output input name names send
    without com www http https answer answers als zum zur beim andere
    anderen ihre ihren meine meinen deine eines einer gemacht sollte sollen könnte kannst willst
    true false null none return default value values string number type types
    """.split()
)

_TOKEN_RE = re.compile(r"[a-zA-ZäöüÄÖÜß][a-zA-ZäöüÄÖÜß0-9+#\-]{1,}")


def tokenize(text: str) -> List[str]:
    """Lowercase word tokens without stopwords."""
    words = (w.lower().strip("-") for w in _TOKEN_RE.findall(text or ""))
    return [w for w in words if len(w) > 2 and w not in STOPWORDS]


def parse_frontmatter(text: str) -> Dict[str, str]:
    """Parse simple YAML frontmatter (key: value, folded strings). No PyYAML needed."""
    if not text or not text.lstrip().startswith("---"):
        return {}
    body = text.lstrip()[3:]
    end = body.find("\n---")
    if end < 0:
        return {}
    result: Dict[str, str] = {}
    current: Optional[str] = None
    for raw in body[:end].splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        indented = raw[:1] in (" ", "\t")
        match = re.match(r"^([A-Za-z0-9_\-]+):\s*(.*)$", raw)
        if match and not indented:
            current = match.group(1)
            value = match.group(2).strip()
            result[current] = "" if value in ("|", ">", "|-", ">-") else value.strip("'\"")
        elif current and indented:
            joined = (result[current] + " " + raw.strip()).strip()
            result[current] = joined
    return result


def _cache_path(key: str) -> Path:
    digest = hashlib.sha256(key.encode()).hexdigest()[:24]
    return CACHE_DIR / f"{digest}.json"


def github_token() -> Optional[str]:
    """Token from env or the gh CLI. Never printed or stored."""
    for var in ("GITHUB_TOKEN", "GH_TOKEN"):
        if os.environ.get(var):
            return os.environ[var]
    try:
        out = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True, timeout=5)
        token = out.stdout.strip()
        return token or None
    except (OSError, subprocess.SubprocessError):
        return None


ALLOWED_HOSTS = frozenset({
    "api.github.com", "raw.githubusercontent.com", "api.skillmd.com",
    "api.claude-plugins.dev", "www.skillsdirectory.com",
})
MAX_DOWNLOAD = 20_000_000


class _NoAuthRedirect(urllib.request.HTTPRedirectHandler):
    """Drop the Authorization header when a redirect leaves the original host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None:
            target = urllib.parse.urlsplit(newurl)
            if target.scheme != "https" or target.hostname not in ALLOWED_HOSTS:
                raise urllib.error.URLError(f"redirect to disallowed host {target.hostname}")
            if target.hostname != urllib.parse.urlsplit(req.full_url).hostname:
                new.remove_header("Authorization")
        return new


_OPENER = urllib.request.build_opener(_NoAuthRedirect)


def check_url(url: str) -> None:
    """Only https to known hosts. Blocks file://, localhost and anything a registry makes up."""
    parts = urllib.parse.urlsplit(url or "")
    if parts.scheme != "https" or parts.hostname not in ALLOWED_HOSTS:
        raise RuntimeError(f"refusing to fetch {parts.scheme or '?'}://{parts.hostname or '?'}")


def _cache_dir() -> Path:
    CACHE_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(CACHE_DIR, 0o700)
    return CACHE_DIR


def write_private(path: Path, text: str) -> None:
    """Atomic write, readable only by the user."""
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(text)
    os.replace(tmp, path)


def _read_cache(cache_file: Path, ttl: int) -> Optional[str]:
    try:
        if ttl > 0 and time.time() - cache_file.stat().st_mtime < ttl:
            return json.loads(cache_file.read_text())["body"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return None


def http_get_bytes(url: str, headers: Optional[Dict[str, str]] = None,
                   timeout: int = DEFAULT_TIMEOUT) -> bytes:
    """GET raw bytes, uncached. Raises RuntimeError on any failure."""
    check_url(url)
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **(headers or {})})
    try:
        with _OPENER.open(request, timeout=timeout) as response:
            body = response.read(MAX_DOWNLOAD + 1)
    except urllib.error.HTTPError as error:
        raise RuntimeError(f"HTTP {error.code} for {_safe(url)}") from error
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as error:
        raise RuntimeError(f"network error for {_safe(url)}: {error}") from error
    if len(body) > MAX_DOWNLOAD:
        raise RuntimeError(f"response too large from {_safe(url)}")
    return body


def http_get(url: str, headers: Optional[Dict[str, str]] = None, ttl: int = 3600,
             timeout: int = DEFAULT_TIMEOUT) -> str:
    """GET a URL as text, with an on-disk cache (0600). Raises RuntimeError on failure."""
    cache_file = _cache_path(url)
    cached = _read_cache(cache_file, ttl)
    if cached is not None:
        return cached
    body = http_get_bytes(url, headers=headers, timeout=timeout).decode("utf-8", errors="replace")
    if ttl > 0:
        try:
            _cache_dir()
            write_private(cache_file, json.dumps({"url": url, "body": body}))
        except OSError:
            pass
    return body


def http_json(url: str, headers: Optional[Dict[str, str]] = None, ttl: int = 3600) -> Any:
    text = http_get(url, headers=headers, ttl=ttl)
    try:
        return json.loads(text)
    except json.JSONDecodeError as error:
        raise RuntimeError(f"invalid JSON from {_safe(url)}") from error


def github_api(path: str, ttl: int = 3600) -> Any:
    headers = {"Accept": "application/vnd.github+json"}
    token = github_token()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return http_json(f"https://api.github.com/{path.lstrip('/')}", headers=headers, ttl=ttl)


def quote(text: str) -> str:
    return urllib.parse.quote(text, safe="")


def quote_path(path: str) -> str:
    return urllib.parse.quote(path, safe="/")


_NAME_RE = re.compile(r"^[A-Za-z0-9_.\-]+$")


def valid_github_name(name: str) -> bool:
    """Owner or repo name as GitHub allows it; rejects '.', '..' and slashes."""
    return bool(name) and name not in (".", "..") and bool(_NAME_RE.match(name))


def _safe(url: str) -> str:
    """Strip query strings from URLs before they show up in errors."""
    return url.split("?", 1)[0]
