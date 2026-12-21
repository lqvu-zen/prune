import contextlib
import datetime
import importlib.util
import io
import json
import pathlib
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("prune", ROOT / "skills" / "unused" / "prune.py")
prune = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(prune)

NOW = datetime.datetime(2026, 12, 21, 12, 0, tzinfo=datetime.timezone.utc)


def stamp(days_ago):
    return (NOW - datetime.timedelta(days=days_ago)).isoformat().replace("+00:00", "Z")


class Home:
    def __init__(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        self.claude = self.root / ".claude"
        self.claude_json = self.root / ".claude.json"
        self.project = self.root / "proj"
        (self.claude / "projects").mkdir(parents=True)
        self.project.mkdir()

    def close(self):
        self.tmp.cleanup()

    def settings(self, data, path=None):
        path = path or self.claude / "settings.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")

    def session(self, sid, days_ago, records, cwd=None, folder="p"):
        path = self.claude / "projects" / folder / (sid + ".jsonl")
        path.parent.mkdir(parents=True, exist_ok=True)
        lines = []
        for record in records:
            record = dict(record)
            record.setdefault("sessionId", sid)
            record.setdefault("timestamp", stamp(days_ago))
            record.setdefault("cwd", str(cwd or self.project))
            lines.append(json.dumps(record))
        with path.open("a", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")

    def audit(self, days=30):
        return prune.audit(self.claude, self.claude_json, days, NOW)


def skills(*lines):
    names = [line.split(": ", 1)[0] for line in lines]
    return {"type": "attachment", "attachment": {
        "type": "skill_listing", "names": names, "content": "\n".join("- " + l for l in lines)}}


def agents(*lines, builtin=()):
    return {"type": "attachment", "attachment": {
        "type": "agent_listing_delta", "addedLines": ["- " + l for l in lines], "builtInTypes": list(builtin)}}


def mcp(name, block):
    return {"type": "attachment", "attachment": {
        "type": "mcp_instructions_delta", "addedNames": [name], "addedBlocks": [block]}}


def shape(*tools):
    return {"type": "api-request-shape", "shape": {"tools": list(tools)}}


def tool_use(name, **args):
    return {"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": "t", "name": name, "input": args}]}}


def command(name):
    return {"type": "user", "message": {"role": "user", "content":
            "<command-name>/%s</command-name>" % name}}


def row(report, name):
    for r in report["plugins"] + report["items"]:
        if r["name"] == name:
            return r
    raise AssertionError("no row " + name)


def picked(report):
    return [r["name"] for r in prune.candidates(report)]


class TestPlugins(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        self.home.settings({"enabledPlugins": {"alpha@market": True, "beta@market": True}})

    def test_unused_plugin_rolls_up_and_names_the_settings_file(self):
        self.home.session("s1", 2, [skills("alpha:one: " + "x" * 80, "beta:two: used one"),
                                    tool_use("Skill", skill="beta:two")])
        report = self.home.audit()
        self.assertEqual(picked(report), ["alpha@market"])
        alpha = row(report, "alpha@market")
        self.assertIn('"enabledPlugins": {"alpha@market": false}', alpha["switch"])
        self.assertIn(str(self.home.claude / "settings.json"), alpha["switch"])
        self.assertEqual(alpha["members"], ["alpha:one"])
        self.assertEqual(row(report, "beta@market")["uses"], 1)

    def test_plugin_set_false_is_not_suggested(self):
        self.home.settings({"enabledPlugins": {"alpha@market": False}})
        self.home.session("s1", 2, [skills("alpha:one: unused")])
        self.assertEqual(picked(self.home.audit()), [])

    def test_project_settings_file_listed_with_user_file(self):
        self.home.settings({"enabledPlugins": {"alpha@market": True}}, self.home.project / ".claude" / "settings.json")
        self.home.session("s1", 2, [skills("alpha:one: unused")])
        switch = row(self.home.audit(), "alpha@market")["switch"]
        self.assertIn(str(self.home.claude / "settings.json"), switch)
        self.assertIn(str(self.home.project / ".claude" / "settings.json"), switch)

    def test_plugin_agent_and_mcp_server_count_toward_plugin(self):
        self.home.session("s1", 2, [agents("alpha:helper: does things"),
                                    mcp("plugin_alpha_docs", "docs server"),
                                    tool_use("mcp__plugin_alpha_docs__search")])
        report = self.home.audit()
        self.assertEqual(row(report, "plugin_alpha_docs")["plugin"], "alpha")
        self.assertEqual(row(report, "alpha@market")["uses"], 1)
        self.assertNotIn("alpha@market", picked(report))


class TestUsage(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        (self.home.claude / "skills" / "mine").mkdir(parents=True)
        (self.home.claude / "skills" / "other").mkdir(parents=True)

    def test_slash_command_counts_as_use(self):
        self.home.session("s1", 2, [skills("mine: a skill", "other: b skill"), command("mine")])
        self.assertEqual(picked(self.home.audit()), ["other"])

    def test_unprefixed_skill_call_matches_the_prefixed_listing(self):
        self.home.settings({"enabledPlugins": {"alpha@market": True}})
        self.home.session("s1", 2, [skills("alpha:one: a skill"), tool_use("Skill", skill="one")])
        self.assertEqual(row(self.home.audit(), "alpha:one")["uses"], 1)

    def test_subagent_transcript_use_counts(self):
        self.home.session("s1", 2, [skills("mine: a skill", "other: b skill")])
        path = self.home.claude / "projects" / "p" / "s1" / "subagents"
        path.mkdir(parents=True)
        (path / "agent-1.jsonl").write_text(json.dumps(dict(
            tool_use("Skill", skill="other"), sessionId="s1", timestamp=stamp(2), cwd=str(self.home.project))) + "\n",
            encoding="utf-8")
        self.assertEqual(picked(self.home.audit()), ["mine"])

    def test_use_before_the_window_is_unused_with_its_date(self):
        self.home.session("old", 40, [skills("mine: a skill"), tool_use("Skill", skill="mine")])
        self.home.session("new", 1, [skills("mine: a skill")])
        report = self.home.audit(days=30)
        self.assertEqual(picked(report), ["mine"])
        self.assertTrue(row(report, "mine")["last_used"].startswith("2026-11-11"))
        self.assertIn("40d ago", prune.render(report, False))

    def test_user_skill_switch_names_its_folder(self):
        self.home.session("s1", 2, [skills("mine: a skill")])
        self.assertIn(str(self.home.claude / "skills" / "mine"), row(self.home.audit(), "mine")["switch"])

    def test_project_skill_found_in_session_folder(self):
        (self.home.project / ".claude" / "skills" / "proj-skill").mkdir(parents=True)
        self.home.session("s1", 2, [skills("proj-skill: a skill")])
        self.assertEqual(row(self.home.audit(), "proj-skill")["source"], "project skill")


class TestCurrentSetup(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        (self.home.claude / "skills" / "gone").mkdir(parents=True)
        (self.home.claude / "skills" / "kept").mkdir(parents=True)

    def test_item_missing_from_the_latest_session_is_not_suggested(self):
        self.home.session("s1", 5, [skills("gone: old", "kept: still here")])
        self.home.session("s2", 1, [skills("kept: still here")])
        report = self.home.audit()
        self.assertEqual(picked(report), ["kept"])
        self.assertFalse(row(report, "gone")["current"])
        self.assertIn("no longer loaded", prune.render(report, True))

    def test_latest_session_is_judged_per_project(self):
        other = self.home.root / "other"
        other.mkdir()
        self.home.session("s1", 1, [skills("gone: here")], cwd=other, folder="o")
        self.home.session("s2", 0, [skills("kept: here")])
        self.assertEqual(sorted(picked(self.home.audit())), ["gone", "kept"])


class TestBuiltinsAndMcp(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)

    def test_builtin_skill_and_agent_are_hidden(self):
        self.home.session("s1", 2, [skills("simplify: built in"), agents("Explore: built in", builtin=["Explore"])])
        report = self.home.audit()
        self.assertEqual(picked(report), [])
        self.assertEqual(row(report, "Explore")["source"], "built-in")

    def test_mcp_cost_adds_instructions_and_schemas(self):
        schema = {"name": "mcp__srv__do", "description": "d" * 400, "input_schema": {}}
        self.home.claude_json.write_text(json.dumps({"mcpServers": {"srv": {}}}), encoding="utf-8")
        self.home.session("s1", 2, [mcp("srv", "i" * 400), shape(schema, {"name": "Read"})])
        srv = row(self.home.audit(), "srv")
        self.assertEqual(srv["tokens"], round((400 + len(json.dumps(schema))) / 4))
        self.assertEqual(srv["source"], "user mcp")
        self.assertIn("claude mcp remove srv -s user", srv["switch"])

    def test_claude_ai_connector_name_is_normalised_and_use_counts(self):
        self.home.session("s1", 2, [mcp("claude.ai Gmail", "mail"), mcp("claude.ai Google Drive", "drive"),
                                    tool_use("mcp__claude_ai_Gmail__search")])
        report = self.home.audit()
        self.assertEqual(picked(report), ["claude_ai_Google_Drive"])
        self.assertEqual(row(report, "claude_ai_Google_Drive")["source"], "claude.ai connector")

    def test_project_mcp_json_server_suggests_disabled_list(self):
        (self.home.project / ".mcp.json").write_text(json.dumps({"mcpServers": {"local-db": {}}}), encoding="utf-8")
        self.home.session("s1", 2, [mcp("local-db", "db")])
        self.assertIn("disabledMcpjsonServers", row(self.home.audit(), "local-db")["switch"])


class TestCli(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        (self.home.claude / "skills" / "mine").mkdir(parents=True)
        self.home.session("s1", 2, [skills("mine: a skill")])

    def run_cli(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = prune.main(["--claude-dir", str(self.home.claude), "--claude-json",
                               str(self.home.claude_json), *args], now=NOW)
        return code, out.getvalue()

    def test_text_report(self):
        code, text = self.run_cli()
        self.assertEqual(code, 0)
        self.assertIn("Read 1 sessions from the last 30 days", text)
        self.assertIn("switch off: move", text)

    def test_json_report(self):
        code, text = self.run_cli("--json")
        self.assertEqual(json.loads(text)["items"][0]["name"], "mine")

    def test_empty_window(self):
        code, text = self.run_cli("--days", "1")
        self.assertIn("nothing to judge", text)

    def test_project_filter(self):
        code, text = self.run_cli("--json", "--project", str(self.home.root / "elsewhere"))
        self.assertEqual(json.loads(text)["sessions"], 0)


if __name__ == "__main__":
    unittest.main()
