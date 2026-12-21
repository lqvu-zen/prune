---
name: unused
description: Find which skills, agents, MCP servers and plugins Claude Code loads into every session but the user never uses, with each one's context cost and how to switch it off. Use for "what can I disable?", "which plugins do I never use?", "unused skills", "slim down my setup", "why is my context so full of skills?", "audit my MCP servers". Read-only; it changes no settings. Do NOT use it to install, enable or configure plugins, or to debug a skill that fails.
---

# Unused skills, agents, MCP servers and plugins

Run the audit script beside this file (use the base directory Claude Code printed when it loaded this skill):

```
python -I "<base directory>/prune.py" --days 30
```

Flags: `--days N` sets the window (default 30), `--project PATH` keeps only sessions started in that folder, `--all` also lists what was used and what is built in, `--json` prints everything as JSON. `--help` lists them.

What it reads, all local and read-only: the session transcripts under `~/.claude/projects/` (what each session loaded and which skills, agents and MCP tools it called), the `enabledPlugins` of `~/.claude/settings.json` and of each project's `.claude/settings.json` and `settings.local.json`, `~/.claude/plugins/installed_plugins.json`, `~/.claude.json` and each project's `.mcp.json`.

Then answer the user:

1. Show the list it printed as a table: cost, kind, name, last used, and the switch-off line for each.
2. Point out the items that were last used before the window, and anything the user is likely to run rarely (a release skill, a setup skill): rarely used is not unused.
3. Offer to make the switch-off changes the user picks. Make none without their yes for each one: editing settings files and removing MCP servers change every later session. Changes in claude.ai settings (connectors, claude.ai skills) the user makes there themselves.

Costs are estimates (characters divided by four) of what each item adds to every session that loads it: its line in the skill or agent listing, an MCP server's instructions and tool schemas. Built-in items and items no longer loaded in a project's latest session are left out of the list; `--all` shows them.
