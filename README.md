# skill-scout

A Claude Code skill that finds the skills that actually fit you, checks them for risky code, and installs the ones you pick.

It interviews you with a few click questions (like a short planning session), looks at which skills you already have and which ones you really use, then searches six sources at once:

| Source | What it is | Needs |
|---|---|---|
| `plugin-directory` | Claude's plugin directory, read from the local cache Claude Code keeps (`~/.claude/plugins/plugin-directory-cache-v2.json`) | nothing |
| `curated` | every skill in well-known repos: anthropics/skills, obra/superpowers, mattpocock/skills, obsidianmd/obsidian-skills, … | nothing (GitHub token raises rate limits) |
| `skillmd` | [skillmd.com](https://skillmd.com) open registry | nothing |
| `claude-plugins.dev` | [claude-plugins.dev](https://claude-plugins.dev) community registry | nothing |
| `skillsdirectory` | [skillsdirectory.com](https://www.skillsdirectory.com) registry | nothing |
| `github` | GitHub code search for `SKILL.md` | `gh auth login` or `GITHUB_TOKEN` |

Results are ranked by relevance, popularity, source trust and fit with your own topics; skills you already have are filtered out.

## Install

```bash
git clone https://github.com/DonDotLeon/skill-scout ~/.claude/skills/skill-scout
```

Restart Claude Code, then type `/skill-scout` or ask "which skills should I get?".

## Use the engine directly

```bash
python3 ~/.claude/skills/skill-scout/scripts/scout.py profile
python3 ~/.claude/skills/skill-scout/scripts/scout.py search "obsidian notes" "pdf forms" --personal
python3 ~/.claude/skills/skill-scout/scripts/scout.py inspect 2
python3 ~/.claude/skills/skill-scout/scripts/scout.py install 2 --dry-run
```

Add `--json` before the command for machine-readable output. Python 3.9+, no dependencies.

## Safety

Third-party skills are instructions and code that Claude will follow. Before installing, skill-scout downloads the skill and scans it:

- **danger** (blocked unless `--force`): piping downloads into a shell, hidden instructions to the model ("ignore previous instructions", "don't tell the user"), reading SSH keys or credentials, decoding and running hidden code, `rm -rf ~`.
- **warn**: bundled scripts, `sudo`, `.env`/token access, network calls, `eval`/`subprocess`, wide tool permissions, edits to Claude settings or hooks.

This is a heuristic, not a guarantee: read what you install. Installs never overwrite an existing folder, reject path traversal, and leave a `.skill-scout.json` provenance file. `uninstall` only touches skills that have that file and moves them to the trash.

## Privacy

`profile` reads your local Claude Code session logs (`~/.claude/projects/*/*.jsonl`) to count skill usage and find frequent topics. That data never leaves your machine. Only the search words you choose are sent to the registries. Responses are cached in `~/.cache/skill-scout` (set `SKILL_SCOUT_CACHE` to move it).

## Development

```bash
python3 -m unittest discover -s tests
```

Layout: `scripts/skill_scout/` holds `local.py` (installed skills, usage, topics), `sources.py` (one adapter per registry), `rank.py`, `safety.py`, `install.py`, `cli.py`. A new source is one function returning records via `make_record(...)`, added to `SOURCES`.

## License

MIT
