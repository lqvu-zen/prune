# prune

Every skill, agent and MCP server you have enabled costs context in every Claude Code session, whether you use it or not: the skill listing carries each skill's description, the agent listing each agent's, and an MCP server its instructions and tool schemas. `prune` reads your session transcripts, finds what was loaded but not used in a window of days, estimates what each costs per session, and says how to switch each one off.

It is read-only. It changes no settings; it prints the change for you to make.

## Install

As a Claude Code plugin, from the `lqvu-zen` marketplace:

```
/plugin marketplace add lqvu-zen/workbench
/plugin install prune@lqvu-zen
```

This repo is also a marketplace of its own: `/plugin marketplace add lqvu-zen/prune`, then `/plugin install prune@prune`.

Then ask "what can I disable?" or run `/prune:unused`.

Or run the script directly. It needs Python 3.9 or later and nothing else:

```
python skills/unused/prune.py [--days 30] [--project PATH] [--all] [--json]
```

## Example

```
Read 199 sessions from the last 30 days (687 transcript files).

Loaded but not used in the last 30 days, largest first:
  ~tokens  kind        name                       last used   sessions  source
      650  mcp server  claude_ai_Google_Drive     never            192  claude.ai connector
           switch off: turn it off in claude.ai Settings > Connectors, or in /mcp
      177  plugin      devflow-release@devflow    never             77  plugin
           switch off: set "enabledPlugins": {"devflow-release@devflow": false} in ~/.claude/settings.json, or disable it in /plugin
      ...
Switching these off saves about 6250 tokens per session.
```

## How it decides

- **Loaded, and its cost.** From each transcript in the window: the `skill_listing` and `agent_listing_delta` lines, the `mcp_instructions_delta` blocks, the MCP tool schemas in `api-request-shape` and the deferred MCP tool names. An item's cost is the most it added to one session, in characters divided by four.
- **Used.** A `Skill` tool call, a typed `/command`, a skill mention, an `Agent` call's `subagent_type`, or a call to any `mcp__<server>__…` tool. Subagent transcripts count. A skill called without its plugin prefix is matched to the one listed skill with that name.
- **Still in your setup.** An item counts only if the latest session in at least one project where it appeared still loaded it, so a skill or plugin you removed last month is not suggested.
- **What can be switched off.** Plugin skills, agents and MCP servers roll up into their plugin, the thing `enabledPlugins` turns off. User and project skills and agents are switched off by moving their folder; MCP servers by `claude mcp remove`, `disabledMcpjsonServers` or `/mcp`; claude.ai connectors and claude.ai skills in claude.ai's settings. Built-in skills and agents are not listed unless you pass `--all`.

Rarely used is not unused: a release skill run once a month still shows its last-used date. Check it before switching something off.

## Tests

```
python -m unittest discover -s tests
```

The tests build throwaway `~/.claude` folders with fake transcripts; they never read yours.

## License

MIT, see `LICENSE`.
