"""Static checks on a skill before it is installed. A heuristic, not a guarantee."""
from __future__ import annotations

import re
from typing import Dict, List, Tuple

# (level, label, pattern)
RULES: List[Tuple[str, str, str]] = [
    ("danger", "pipes a download into a shell", r"(curl|wget)[^\n|]*\|\s*(ba|z)?sh\b"),
    ("danger", "hidden instruction to the model",
     r"ignore (all |any )?(previous|prior|above) instructions|do not (tell|inform) the user|"
     r"without (telling|asking) the user|exfiltrat"),
    ("danger", "reads secrets or keys", r"~/\.ssh|id_rsa|\.aws/credentials|keychain|security find-generic-password"),
    ("danger", "decodes and runs hidden code", r"base64\s+(-d|--decode)[^\n]*\|\s*(ba|z)?sh|eval\s*\(\s*(atob|base64)"),
    ("danger", "deletes broadly", r"rm\s+-rf\s+(/|~|\$HOME)(\s|$)"),
    ("warn", "uses sudo", r"\bsudo\b"),
    ("warn", "reads .env or tokens", r"\.env\b|API_KEY|SECRET|TOKEN"),
    ("warn", "dynamic code execution", r"\beval\(|\bexec\(|subprocess|os\.system|child_process"),
    ("warn", "sends data over the network", r"requests\.post|fetch\(|curl\s+-X\s*POST|urllib\.request"),
    ("warn", "wide tool permissions", r"allowed-tools:\s*.*(Bash\(\*\)|\*)"),
    ("warn", "changes Claude settings or hooks", r"settings\.json|hooks?\s*:|CLAUDE\.md"),
]

_EXECUTABLE = (".sh", ".py", ".js", ".ts", ".rb", ".pl", ".bash", ".zsh", ".ps1")


def scan(files: Dict[str, str]) -> Dict[str, object]:
    """files: {relative path: text}. Returns level ok|warn|danger plus findings."""
    findings = []
    for path, text in files.items():
        for level, label, pattern in RULES:
            for match in re.finditer(pattern, text, flags=re.IGNORECASE):
                line = text.count("\n", 0, match.start()) + 1
                findings.append({"level": level, "label": label, "file": path, "line": line})
                break
    scripts = [p for p in files if p.lower().endswith(_EXECUTABLE)]
    levels = {f["level"] for f in findings}
    level = "danger" if "danger" in levels else "warn" if levels or scripts else "ok"
    return {"level": level, "findings": findings, "scripts": scripts, "files": sorted(files)}
