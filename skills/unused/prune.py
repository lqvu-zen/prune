import argparse
import datetime
import json
import os
import pathlib
import re
import sys
from collections import defaultdict

CHARS_PER_TOKEN = 4
COMMAND_RE = re.compile(r"<command-name>/?([^<\s]+)</command-name>")
SWITCHABLE = ("plugin", "user skill", "project skill", "user agent", "project agent",
              "claude.ai connector", "claude.ai skill", "user mcp", "local mcp", "project mcp")


def parse_time(value):
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=datetime.timezone.utc)
    return stamp


def folder_key(path):
    return os.path.normcase(os.path.normpath(path))


def server_key(name):
    return re.sub(r"[^A-Za-z0-9_-]", "_", name)


def listing_entries(text):
    entries = {}
    current = None
    for line in text.splitlines():
        if line.startswith("- ") and ": " in line:
            current = line[2:].split(": ", 1)[0].strip()
            entries[current] = entries.get(current, 0) + len(line) + 1
        elif current is not None and line.strip():
            entries[current] += len(line) + 1
    return entries


def read_json(path):
    try:
        return json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


class Usage:
    def __init__(self):
        self.loaded = defaultdict(lambda: defaultdict(lambda: defaultdict(int)))
        self.loaded_cwds = defaultdict(set)
        self.uses = defaultdict(list)
        self.builtin_agents = set()
        self.sessions = set()
        self.transcripts = 0
        self.cwds = {}
        self.cwd_latest = {}
        self.earliest = None

    def current(self, kind, name):
        sessions = self.loaded[(kind, name)]
        return any(self.cwd_latest.get(c, (None, None))[1] in sessions for c in self.loaded_cwds[(kind, name)])

    def load(self, kind, name, session, part, chars):
        slot = self.loaded[(kind, name)][session]
        slot[part] = max(slot[part], chars)

    def use(self, kind, name, stamp):
        self.uses[(kind, name)].append(stamp)


def scan(projects_dir, cutoff, project=None):
    usage = Usage()
    wanted = str(pathlib.Path(project).resolve()).lower() if project else None
    for path in sorted(pathlib.Path(projects_dir).rglob("*.jsonl")):
        usage.transcripts += 1
        fallback = datetime.datetime.fromtimestamp(path.stat().st_mtime, datetime.timezone.utc)
        cwd = None
        try:
            handle = path.open(encoding="utf-8", errors="replace")
        except OSError:
            continue
        with handle:
            for line in handle:
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(record, dict):
                    continue
                cwd = folder_key(record["cwd"]) if record.get("cwd") else cwd
                if wanted and (not cwd or str(pathlib.Path(cwd).resolve()).lower() != wanted):
                    continue
                stamp = parse_time(record.get("timestamp")) or fallback
                session = record.get("sessionId") or path.stem
                recent = stamp >= cutoff
                if recent:
                    usage.sessions.add(session)
                    if cwd:
                        usage.cwds.setdefault(cwd, record.get("cwd") or cwd)
                    if usage.earliest is None or stamp < usage.earliest:
                        usage.earliest = stamp
                read_uses(record, stamp, usage)
                if recent and read_loaded(record, session, cwd, usage) and cwd:
                    if cwd not in usage.cwd_latest or stamp > usage.cwd_latest[cwd][0]:
                        usage.cwd_latest[cwd] = (stamp, session)
    return usage


def read_uses(record, stamp, usage):
    attachment = record.get("attachment")
    if isinstance(attachment, dict) and attachment.get("type") == "skill_mention":
        usage.use("skill", attachment.get("skillName"), stamp)
    message = record.get("message")
    if not isinstance(message, dict):
        return
    content = message.get("content")
    if isinstance(content, str):
        content = [{"type": "text", "text": content}]
    if not isinstance(content, list):
        return
    for block in content:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "text" and record.get("type") == "user":
            for name in COMMAND_RE.findall(block.get("text") or ""):
                usage.use("command", name, stamp)
        if block.get("type") != "tool_use":
            continue
        name = block.get("name") or ""
        args = block.get("input") if isinstance(block.get("input"), dict) else {}
        if name == "Skill":
            usage.use("skill", args.get("skill"), stamp)
        elif name in ("Agent", "Task"):
            usage.use("agent", args.get("subagent_type") or "general-purpose", stamp)
        elif name.startswith("mcp__"):
            usage.use("mcp", name[5:].split("__", 1)[0], stamp)


def read_loaded(record, session, cwd, usage):
    def load(kind, name, part, chars):
        usage.load(kind, name, session, part, chars)
        if cwd:
            usage.loaded_cwds[(kind, name)].add(cwd)

    if record.get("type") == "api-request-shape":
        shape = record.get("shape") if isinstance(record.get("shape"), dict) else {}
        per_server = defaultdict(int)
        for tool in shape.get("tools") or []:
            name = tool.get("name", "") if isinstance(tool, dict) else ""
            if name.startswith("mcp__"):
                per_server[name[5:].split("__", 1)[0]] += len(json.dumps(tool))
        for server, chars in per_server.items():
            load("mcp", server, "schemas", chars)
        return bool(per_server)
    attachment = record.get("attachment")
    if not isinstance(attachment, dict):
        return False
    kind = attachment.get("type")
    if kind == "skill_listing":
        names = set(attachment.get("names") or [])
        for name, chars in listing_entries(attachment.get("content") or "").items():
            if not names or name in names:
                load("skill", name, "listing", chars)
    elif kind == "agent_listing_delta":
        usage.builtin_agents.update(attachment.get("builtInTypes") or [])
        for line in attachment.get("addedLines") or []:
            for name, chars in listing_entries(line).items():
                load("agent", name, "listing", chars)
    elif kind == "mcp_instructions_delta":
        for name, block in zip(attachment.get("addedNames") or [], attachment.get("addedBlocks") or []):
            load("mcp", server_key(name), "instructions", len(block))
    elif kind == "deferred_tools_delta":
        per_server = defaultdict(int)
        for name in attachment.get("addedNames") or []:
            if name.startswith("mcp__"):
                per_server[name[5:].split("__", 1)[0]] += len(name) + 1
        for server, chars in per_server.items():
            load("mcp", server, "deferred", chars)
    else:
        return False
    return True


class Setup:
    def __init__(self, claude_dir, claude_json, cwds):
        self.claude_dir = pathlib.Path(claude_dir)
        self.cwds = sorted(cwds.values())
        self.plugin_keys = {}
        self.mcp_user = set()
        self.mcp_local = defaultdict(set)
        self.mcp_project = defaultdict(set)
        settings = [self.claude_dir / "settings.json", self.claude_dir / "settings.local.json"]
        for cwd in self.cwds:
            settings += [pathlib.Path(cwd) / ".claude" / "settings.json",
                         pathlib.Path(cwd) / ".claude" / "settings.local.json"]
        for path in settings:
            data = read_json(path) or {}
            enabled = data.get("enabledPlugins") if isinstance(data, dict) else None
            for key, on in (enabled or {}).items():
                entry = self.plugin_keys.setdefault(key.split("@", 1)[0], {"key": key, "on": None, "files": []})
                if on:
                    if entry["on"] is not True:
                        entry["files"] = []
                    entry["on"] = True
                    entry["files"].append(str(path))
                elif entry["on"] is None:
                    entry.update(on=False, files=[str(path)])
        installed = read_json(self.claude_dir / "plugins" / "installed_plugins.json") or {}
        for key in (installed.get("plugins") or {}):
            self.plugin_keys.setdefault(key.split("@", 1)[0], {"key": key, "on": None, "files": []})
        config = read_json(claude_json) or {}
        self.mcp_user = {server_key(n) for n in (config.get("mcpServers") or {})}
        for cwd, project in (config.get("projects") or {}).items():
            for name in (project or {}).get("mcpServers") or {}:
                self.mcp_local[server_key(name)].add(cwd)
        for cwd in self.cwds:
            data = read_json(pathlib.Path(cwd) / ".mcp.json") or {}
            for name in data.get("mcpServers") or {}:
                self.mcp_project[server_key(name)].add(cwd)

    def plugin_of_server(self, server):
        for plugin in sorted(self.plugin_keys, key=len, reverse=True):
            if server.startswith("plugin_" + plugin + "_"):
                return plugin
        if server.startswith("plugin_") and "_" in server[7:]:
            return server[7:].split("_", 1)[0]
        return None

    def local_dir(self, folder, name, suffix=""):
        if (self.claude_dir / folder / (name + suffix)).exists():
            return "user", str(self.claude_dir / folder / (name + suffix))
        for cwd in self.cwds:
            path = pathlib.Path(cwd) / ".claude" / folder / (name + suffix)
            if path.exists():
                return "project", str(path)
        return None, None

    def classify(self, kind, name, servers, builtin_agents):
        if kind == "mcp":
            plugin = self.plugin_of_server(name)
            if plugin:
                return "plugin", plugin, None
            if name.startswith("claude_ai_"):
                return "claude.ai connector", None, "turn it off in claude.ai Settings > Connectors, or in /mcp"
            if name in self.mcp_project:
                return "project mcp", None, 'add "%s" to disabledMcpjsonServers in %s' % (
                    name, " and ".join(str(pathlib.Path(c) / ".claude" / "settings.local.json") for c in sorted(self.mcp_project[name])))
            if name in self.mcp_local:
                return "local mcp", None, "claude mcp remove %s -s local (in %s), or disable it in /mcp" % (
                    name, ", ".join(sorted(self.mcp_local[name])))
            if name in self.mcp_user:
                return "user mcp", None, "claude mcp remove %s -s user, or disable it in /mcp" % name
            return "built-in", None, None
        prefix = name.split(":", 1)[0] if ":" in name else None
        if prefix and prefix in self.plugin_keys:
            return "plugin", prefix, None
        if prefix and server_key(prefix) in servers:
            return "mcp-served", None, "comes with the %s MCP server" % prefix
        if prefix == "anthropic-skills":
            return "claude.ai skill", None, "turn it off in claude.ai Settings > Capabilities > Skills"
        if kind == "agent" and name in builtin_agents:
            return "built-in", None, None
        if prefix:
            return "plugin", prefix, None
        folder, suffix = ("skills", "") if kind == "skill" else ("agents", ".md")
        where, path = self.local_dir(folder, name, suffix)
        if where:
            return "%s %s" % (where, kind), None, "move %s out of that folder" % path
        return "built-in", None, None


def match_uses(usage, items):
    by_suffix = defaultdict(list)
    for kind, name in items:
        if kind == "skill" and ":" in name:
            by_suffix[name.split(":", 1)[1]].append(name)
    stamps = defaultdict(list)
    for (kind, name), when in usage.uses.items():
        if not name:
            continue
        targets = []
        if kind in ("skill", "command"):
            if ("skill", name) in items:
                targets = [("skill", name)]
            elif len(by_suffix.get(name, [])) == 1:
                targets = [("skill", by_suffix[name][0])]
            elif kind == "skill":
                targets = [("skill", name)]
        else:
            targets = [(kind, name)]
        for target in targets:
            stamps[target].extend(when)
    return stamps


def audit(claude_dir, claude_json, days, now, project=None):
    cutoff = now - datetime.timedelta(days=days)
    usage = scan(pathlib.Path(claude_dir) / "projects", cutoff, project)
    setup = Setup(claude_dir, claude_json, usage.cwds)
    items = set(usage.loaded)
    stamps = match_uses(usage, items)
    servers = {name for kind, name in items if kind == "mcp"}
    rows = []
    for kind, name in sorted(items):
        sessions = usage.loaded[(kind, name)]
        chars = max(sum(parts.values()) for parts in sessions.values())
        when = stamps.get((kind, name), [])
        source, plugin, switch = setup.classify(kind, name, servers, usage.builtin_agents)
        rows.append({
            "kind": kind if kind != "mcp" else "mcp server",
            "name": name,
            "source": source,
            "plugin": plugin,
            "tokens": round(chars / CHARS_PER_TOKEN),
            "sessions": len(sessions),
            "uses": sum(1 for t in when if t >= cutoff),
            "last_used": max(when).isoformat() if when else None,
            "switch": switch,
            "current": usage.current(kind, name),
            "projects": sorted(usage.cwds.get(c, c) for c in usage.loaded_cwds.get((kind, name), ())),
        })
    plugins = []
    names = set(setup.plugin_keys) | {r["plugin"] for r in rows if r["plugin"]}
    for plugin in sorted(names):
        entry = setup.plugin_keys.get(plugin, {"key": plugin, "on": None, "files": []})
        members = [r for r in rows if r["plugin"] == plugin]
        if not members and not entry["on"]:
            continue
        last = [r["last_used"] for r in members if r["last_used"]]
        if entry["files"]:
            switch = 'set "enabledPlugins": {"%s": false} in %s, or disable it in /plugin' % (
                entry["key"], " and ".join(entry["files"]))
        else:
            switch = "disable %s in /plugin (it is in none of the settings files read)" % plugin
        plugins.append({
            "kind": "plugin",
            "name": entry["key"],
            "source": "plugin",
            "plugin": plugin,
            "tokens": sum(r["tokens"] for r in members if r["current"]),
            "sessions": max((r["sessions"] for r in members), default=0),
            "uses": sum(r["uses"] for r in members),
            "last_used": max(last) if last else None,
            "switch": switch,
            "current": any(r["current"] for r in members) or bool(entry["on"]),
            "projects": sorted({p for r in members for p in r["projects"]}),
            "members": [r["name"] for r in members],
            "enabled": entry["on"],
        })
    return {
        "days": days,
        "now": now.isoformat(),
        "sessions": len(usage.sessions),
        "transcripts": usage.transcripts,
        "since": usage.earliest.isoformat() if usage.earliest else None,
        "plugins": plugins,
        "items": rows,
    }


def candidates(report):
    picked = [p for p in report["plugins"] if p["uses"] == 0 and p["current"] and p["enabled"] is not False]
    picked += [r for r in report["items"]
               if r["uses"] == 0 and r["current"] and r["source"] in SWITCHABLE and r["source"] != "plugin"]
    return sorted(picked, key=lambda r: (-r["tokens"], r["name"]))


def ago(value, now):
    if not value:
        return "never"
    days = (now - parse_time(value)).days
    return "today" if days == 0 else "%dd ago" % days


def table(rows, now):
    lines = ["  %7s  %-10s  %-42s  %-10s  %-8s  %s" % ("~tokens", "kind", "name", "last used", "sessions", "source")]
    for r in rows:
        lines.append("  %7d  %-10s  %-42s  %-10s  %8d  %s" % (
            r["tokens"], r["kind"], r["name"][:42], ago(r["last_used"], now), r["sessions"], r["source"]))
        if r.get("switch") and r["uses"] == 0:
            lines.append("  %7s  switch off: %s" % ("", r["switch"]))
    return lines


def render(report, show_all):
    now = parse_time(report["now"])
    out = ["Read %d sessions from the last %d days (%d transcript files)." % (
        report["sessions"], report["days"], report["transcripts"])]
    if not report["sessions"]:
        out.append("No sessions in that window: nothing to judge.")
        return "\n".join(out)
    picked = candidates(report)
    out.append("")
    if picked:
        out.append("Loaded but not used in the last %d days, largest first:" % report["days"])
        out += table(picked, now)
        out.append("")
        out.append("Switching these off saves about %d tokens per session." % sum(r["tokens"] for r in picked))
    else:
        out.append("Everything you can switch off was used in the last %d days." % report["days"])
    if show_all:
        out.append("")
        out.append("Everything loaded, with uses in the window:")
        rows = sorted(report["plugins"] + report["items"],
                      key=lambda r: (not r["current"], r["uses"] > 0, -r["tokens"], r["name"]))
        out.append("  %5s  %s" % ("uses", "item"))
        for r in rows:
            out.append("  %5d  %s %s (~%d tokens, %s, last used %s%s)" % (
                r["uses"], r["kind"], r["name"], r["tokens"], r["source"], ago(r["last_used"], now),
                "" if r["current"] else ", no longer loaded"))
    out.append("")
    out.append("Rarely used is not useless: check the last-used date before switching off something you run once a release.")
    return "\n".join(out)


def main(argv=None, now=None):
    parser = argparse.ArgumentParser(
        description="List the skills, agents, MCP servers and plugins your Claude Code sessions loaded but did not use. Read-only.")
    parser.add_argument("--days", type=int, default=30, help="look-back window in days (default 30)")
    parser.add_argument("--project", help="only sessions whose working folder is this path")
    parser.add_argument("--all", action="store_true", help="also list what was used, and built-in items")
    parser.add_argument("--json", action="store_true", help="print the full report as JSON")
    parser.add_argument("--claude-dir", default=str(pathlib.Path.home() / ".claude"),
                        help="Claude Code's config folder (default ~/.claude)")
    parser.add_argument("--claude-json", default=str(pathlib.Path.home() / ".claude.json"),
                        help="Claude Code's state file with MCP servers (default ~/.claude.json)")
    args = parser.parse_args(argv)
    if args.days < 1:
        parser.error("--days must be at least 1")
    now = now or datetime.datetime.now(datetime.timezone.utc)
    report = audit(args.claude_dir, args.claude_json, args.days, now, args.project)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(render(report, args.all))
    return 0


if __name__ == "__main__":
    sys.exit(main())
