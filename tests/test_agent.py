import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from lantern import agent, ollama, shell


def call(name, path, **fields):
    return {"function": {"name": name, "arguments": {"path": path, **fields}}}


class FakeStream:
    def __init__(self, *rounds):
        self.rounds = iter(rounds)
        self.cancelled = threading.Event()
        self.requests = []

    def run(self, server, body, emit):
        self.requests.append(body)
        for msg in next(self.rounds):
            emit({"message": msg})
        emit({"done": True})


class TestAgent(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.enterContext(patch.dict(os.environ, HOME=temp.name, ZDOTDIR=temp.name,
                                     XDG_CONFIG_HOME=temp.name, ENV="/dev/null"))
        self.root = Path(temp.name) / "project"
        self.root.mkdir()
        self.workspace = agent.Workspace(self.root)
        self.body = {"messages": [{"role": "user", "content": "Help"}]}

    def test_create_list_read_replace(self):
        run = self.workspace.execute
        (self.root / "sub").mkdir()
        create = call("create_file", "sub/file.txt", content="Привет, мир!")
        run(create)
        with self.assertRaises(FileExistsError):
            run(create)
        self.assertEqual(run(call("list_directory", "."))["entries"], ["sub/"])
        run(call("replace_text", "sub/file.txt", old="мир", new="друг"))
        with self.assertRaises(ValueError):
            run(call("replace_text", "sub/file.txt", old="мир", new="снова"))
        self.assertEqual(run(call("read_file", "sub/file.txt")), {"content": "Привет, друг!"})

    def test_listing_shows_existing_environment_without_exposing_secrets(self):
        (self.root / ".venv").mkdir()
        (self.root / ".venv/pyvenv.cfg").write_text("home = /usr/bin\n")
        (self.root / ".env").write_text("TOKEN=private-value")
        listing = call("list_directory", ".")
        stream = FakeStream([{"tool_calls": [listing, call("read_file", ".env")]}], [{"content": "Done"}])
        approvals = []

        def emit(event):
            if isinstance(event, agent.Approval):
                approvals.append(event.args["path"])
                event.decide(event.name == "list_directory")

        agent.run(stream, "", self.body, self.workspace, emit)
        self.assertEqual(approvals, [".", ".env"])
        listed, denied = stream.requests[-1]["messages"][-2:]
        self.assertEqual(json.loads(listed["content"])["entries"], [".env", ".venv/"])
        self.assertIn("error", json.loads(denied["content"]))
        self.assertNotIn("private-value", str(stream.requests))
        run = self.workspace.execute
        self.assertEqual(run(call("list_directory", ".venv"))["entries"], ["pyvenv.cfg"])
        self.assertEqual(run(call("read_file", "./.venv/pyvenv.cfg"))["content"], "home = /usr/bin\n")

    def test_incomplete_listing_is_marked(self):
        for i in range(agent.MAX_ENTRIES):
            (self.root / f".item-{i}").touch()
        listing = call("list_directory", ".")
        self.assertFalse(self.workspace.execute(listing).get("truncated"))
        (self.root / ".extra").mkdir()
        result = self.workspace.execute(listing)
        self.assertEqual(len(result["entries"]), agent.MAX_ENTRIES)
        self.assertTrue(result["truncated"])

    def test_workspace_label(self):
        self.assertEqual(self.workspace.display_path(), "project")
        self.assertEqual(self.workspace.display_path("sub/file.txt"), "project/sub/file.txt")
        other = self.root / "project"
        other.mkdir()
        self.assertNotEqual(self.workspace.key, agent.Workspace(other).key)
        self.assertEqual(self.workspace.key, agent.Workspace(self.root).key)

    def test_full_storage_files_and_shell(self):
        with self.assertRaises(ValueError):
            agent.Workspace("/")
        with self.assertRaises(ValueError):
            agent.Workspace(self.root, full_access=True)
        storage = agent.Workspace("/", full_access=True, enabled=agent.ALL_TOOLS)
        self.assertNotEqual(storage.key, self.workspace.key)
        self.assertEqual(storage.display_path(), "/")
        self.assertEqual(shell.run(storage, "pwd", threading.Event())["output"], "/\n")
        path = self.root.parent / ".outside"
        create = call("create_file", str(path), content="one")
        with self.assertRaises(agent.InvalidArguments):
            self.workspace.execute(create)
        storage.execute(create)
        self.assertIn(path.name, storage.execute(call("list_directory", str(path.parent)))["entries"])
        storage.execute(call("replace_text", str(path), old="one", new="two"))
        self.assertEqual(storage.execute(call("read_file", str(path).lstrip("/")))["content"], "two")
        self.assertEqual(path.read_text(), "two")
        link = self.root / "link"
        link.symlink_to(path)
        with self.assertRaises(ValueError):
            storage.execute(call("read_file", str(link)))
        for invalid in ["/", ".", "//", "/tmp/../file", "~/../file"]:
            with self.subTest(path=invalid), self.assertRaises(agent.InvalidArguments):
                storage.execute(call("delete_file", invalid))
        storage.execute(call("delete_file", str(path)))
        self.assertFalse(path.exists())

    def test_full_storage_approvals_and_context(self):
        storage = agent.Workspace("/", full_access=True, enabled={"read_file"})
        with self.assertRaises(ollama.OllamaError):
            storage.execute(call("create_file", str(self.root / "blocked"), content=""))
        stream = FakeStream([{"tool_calls": [call("read_file", "~/example.txt")]}], [{"content": "Done"}])
        events = []

        def deny(event):
            events.append(event)
            if isinstance(event, agent.Approval):
                event.decide(False)

        agent.run(stream, "", self.body, storage, deny)
        absolute = str(Path.home() / "example.txt")
        self.assertEqual([e.args["path"] for e in events if isinstance(e, agent.Approval)], [absolute])
        self.assertEqual([e.entry["path"] for e in events if isinstance(e, agent.Report)], [absolute])
        request = stream.requests[-1]
        self.assertIn("denied", request["messages"][-1]["content"])
        self.assertIn("Full storage", request["messages"][0]["content"])
        self.assertNotIn(absolute, str(request))
        self.assertEqual({item["function"]["name"] for item in request["tools"]},
                         {"read_file", "ask_user", "report_progress"})
        self.assertIn("Absolute", request["tools"][0]["function"]["parameters"]["properties"]["path"]["description"])

    def test_workspace_instructions_and_command_stream(self):
        workspace = agent.Workspace(self.root, enabled={"run_command"}, confirmation="never")
        command = "printf start; printf error >&2"
        events = []
        session = agent.Session(workspace, events.append)
        tab = session.control({"action": "new"}, threading.Event())
        func = {"function": {"name": "run_command", "arguments": {"command": command, "tab_id": tab["tab_id"]}}}
        stream = FakeStream([{"tool_calls": [func]}], [{"content": "Done"}])
        agent.run(stream, "", self.body, workspace, events.append, session)
        for request in stream.requests:
            system = request["messages"][0]["content"]
            self.assertIn('"project"', system)
            self.assertNotIn(str(self.root), system)
        commands = [event for event in events if isinstance(event, agent.CommandEvent) and not event.created]
        self.assertEqual(commands[0].command, command)
        self.assertTrue(any(event.output and not event.done for event in commands))
        self.assertTrue(commands[-1].done)
        self.assertEqual(commands[-1].output, "starterror")

    def test_batch_edits_original_offsets(self):
        path = self.root / "file"
        path.write_bytes(b"one two two three\r\nold\r\nold\r\n")
        result = self.workspace.execute(call("edit_file", "file", edits=[
            {"old": "two", "new": "four", "occurrence": 2},
            {"old": "one", "new": "two"},
            {"old": " three", "new": ""},
            {"old": "old\n", "new": "new\nextra\n", "replace_all": True},
        ]))
        self.assertEqual(result["replacements"], 5)
        self.assertEqual(path.read_bytes(), b"two two four\r\nnew\r\nextra\r\nnew\r\nextra\r\n")

    def test_batch_edits_are_atomic(self):
        path = self.root / "file"
        path.write_text("one two two three")
        for edit in [{"old": "missing", "new": "x"}, {"old": "two", "new": "x"},
                     {"old": "two", "new": "x", "occurrence": 3},
                     {"old": "ne t", "new": "x"},
                     {"old": "two", "new": "x" * 33000, "replace_all": True}]:
            with self.subTest(edit=edit), self.assertRaises(ValueError):
                self.workspace.execute(call("edit_file", "file", edits=[{"old": "one", "new": "1"}, edit]))
            self.assertEqual(path.read_text(), "one two two three")
        for edits in [None, [], [None], [{"old": "", "new": "x"}], [{"old": "one"}],
                      [{"old": "a", "new": "b", "occurrence": True}],
                      [{"old": "a", "new": "b", "replace_all": True, "occurrence": 1}]]:
            with self.subTest(edits=edits), self.assertRaises(ollama.OllamaError):
                agent.validate(call("edit_file", "file", edits=edits))

    def test_shell_working_directory_and_output(self):
        cmd = "printf 'Привет' > 'мой файл'; cat 'мой файл' | wc -c; printf 'error' >&2; exit 7"
        result = shell.run(self.workspace, cmd, threading.Event())
        self.assertEqual((self.root / "мой файл").read_text(), "Привет")
        self.assertEqual(result["output"].strip(), "12\nerror")
        self.assertEqual(result["exit_code"], 7)
        self.root.rename(self.root.with_name("old"))
        self.root.mkdir()
        with self.assertRaises(ValueError):
            shell.run(self.workspace, cmd, threading.Event())

    def test_manual_shells(self):
        names = shell.available_shells()
        self.assertIn("Bash", names)
        self.assertIn("sh", names)
        cancelled = threading.Event()
        for name in names:
            with self.subTest(shell=name):
                result = shell.run(self.workspace, "pwd; echo 'a $b'; exit 7", cancelled, shell_name=name)
                self.assertEqual(result["output"], f"{self.workspace.host_root}\na $b\n")
                self.assertEqual(result["exit_code"], 7)
        with self.assertRaises(ValueError):
            shell.run(self.workspace, "pwd", cancelled, shell_name="/bin/sh")
        for name in names:
            with self.subTest(restricted_shell=name):
                result = shell.run(self.workspace, "pwd", cancelled, system_path=True, shell_name=name)
                self.assertEqual(result["output"], f"{self.workspace.host_root}\n")

    def test_agent_tabs_keep_the_shell_selected_at_creation(self):
        workspace = agent.Workspace(self.root, enabled={"run_command"}, confirmation="files")
        events = []
        choice = "sh"
        session = agent.Session(workspace, events.append, default_shell=lambda: choice)
        self.addCleanup(session.cancel)
        cancelled = threading.Event()
        first = session.control({"action": "new"}, cancelled)
        choice = "Zsh" if "Zsh" in shell.available_shells() else "Bash"
        second = session.control({"action": "new"}, cancelled)
        self.assertEqual(first["shell"], "sh")
        self.assertEqual(second["shell"], choice)
        tabs = session.control({"action": "list"}, cancelled)["tabs"]
        self.assertEqual([tab["shell"] for tab in tabs], ["sh", choice])
        self.assertEqual([e.tab.shell_name for e in events], ["sh", choice])

        def emit(event):
            events.append(event)
            if isinstance(event, agent.Approval):
                event.decide(True)

        for tab, command, expected in [(first, "echo $0", "/bin/sh"),
                                       (second, "print -r zsh" if choice == "Zsh" else "echo $0",
                                        "zsh" if choice == "Zsh" else "/usr/bin/bash")]:
            args = {"command": command, "tab_id": tab["tab_id"]}
            run = {"function": {"name": "run_command", "arguments": args}}
            stream = FakeStream([{"tool_calls": [run]}], [{"content": "Done"}])
            agent.run(stream, "", self.body, workspace, emit, session)
            self.assertEqual(json.loads(stream.requests[-1]["messages"][-1]["content"])["output"], expected + "\n")
            self.assertEqual([e for e in events if isinstance(e, agent.Approval)][-1].shell_name, tab["shell"])
            self.assertEqual([e for e in events if isinstance(e, agent.Report)][-1].entry["shell"], tab["shell"])
        self.assertFalse(agent.needs_confirmation("files", "run_command", {"command": "ls -l"}, shell_name="Zsh"))
        self.assertTrue(agent.needs_confirmation("files", "run_command", {"command": "echo =ls"}, shell_name="Zsh"))
        with self.assertRaises(agent.InvalidArguments):
            agent.validate({"function": {"name": "run_command", "arguments": {**args, "shell": "sh"}}},
                           agent.ALL_TOOLS)

    def test_workspace_interpreter_with_absolute_shebang(self):
        bin_dir = self.root / ".venv/bin"
        bin_dir.mkdir(parents=True)
        (bin_dir / "python").symlink_to("/usr/bin/python3")
        script = bin_dir / "pip"
        script.write_text(f"#!{bin_dir}/python\nimport os\nprint(os.getcwd())\n")
        script.chmod(0o755)
        result = shell.run(self.workspace, ".venv/bin/pip --version", threading.Event())
        self.assertEqual(result, {"output": str(self.root) + "\n", "exit_code": 0})

    def test_rustup_path_for_manual_and_agent_commands(self):
        home = self.root.parent / "test home"
        tools = home / ".cargo/bin"
        tools.mkdir(parents=True)
        for name in ("rustc", "cargo", "uname"):
            script = tools / name
            script.write_text(f"#!/bin/sh\necho '{name} from user directory'\n")
            script.chmod(0o755)
        profile = home / "noninteractive-env"
        profile.write_text("exit 99\n")
        cancelled = threading.Event()
        workspace = agent.Workspace(self.root, enabled={"run_command"})
        session = agent.Session(workspace, lambda _: None)
        self.addCleanup(session.cancel)
        tab = session.control({"action": "new"}, cancelled)
        with patch.dict(os.environ, HOME=str(home), PATH="/usr/bin:/bin", BASH_ENV=str(profile),
                        CARGO_HOME="", RUSTUP_HOME="", CARGO_REGISTRY_TOKEN="test-secret"):
            manual = shell.run(workspace, "rustc --version", cancelled)
            self.assertEqual(manual, {"exit_code": 0, "output": "rustc from user directory\n"})
            result = session.run({**tab, "command": "cargo --version"}, cancelled)
            self.assertEqual(result["output"], "cargo from user directory\n")
            restricted = shell.run(workspace, "command -v uname", cancelled, system_path=True)
            self.assertEqual(restricted["output"], "/usr/bin/uname\n")
            self.assertEqual(shell.run(workspace, 'echo "$CARGO_REGISTRY_TOKEN"', cancelled)["output"], "\n")

    def test_agent_shell_config_and_private_startup(self):
        names = shell.available_shells()
        home = self.root.parent
        cancelled = threading.Event()
        for name, profile in [("Bash", ".bashrc"), ("Zsh", ".zshrc")]:
            if name not in names:
                continue
            with self.subTest(shell=name):
                (home / profile).write_text(
                    "echo private-startup; echo private-error >&2\n"
                    "cd /\n"
                    "export LANTERN_PROFILE=active\n"
                    "alias myalias='echo from-config'\n"
                    "alias pwd='echo intercepted'\n")
                session = agent.Session(self.workspace, lambda _: None, default_shell=lambda: name)
                self.addCleanup(session.cancel)
                tab = session.control({"action": "new"}, cancelled)
                result = session.run({**tab, "command": 'myalias; echo "$LANTERN_PROFILE"; /bin/pwd'}, cancelled)
                self.assertEqual(result["output"], f"from-config\nactive\n{self.workspace.host_root}\n")
                result = session.run({**tab, "command": "pwd"}, cancelled, system_path=True)
                self.assertEqual(result["output"], str(self.workspace.host_root) + "\n")

    def test_custom_rustup_directories(self):
        cargo = self.root.parent / "custom cargo"
        rustup = self.root.parent / "custom rustup"
        (cargo / "bin").mkdir(parents=True)
        script = cargo / "bin/cargo"
        script.write_text('#!/bin/sh\necho "$CARGO_HOME:$RUSTUP_HOME"\n')
        script.chmod(0o755)
        with patch.dict(os.environ, CARGO_HOME=str(cargo), RUSTUP_HOME=str(rustup), PATH="/usr/bin:/bin"):
            result = shell.run(self.workspace, "cargo --version", threading.Event())
            self.assertEqual(result, {"exit_code": 0, "output": f"{cargo}:{rustup}\n"})

    def test_commands_and_tab_navigation_across_turns(self):
        workspace = agent.Workspace(self.root, enabled={"run_command"}, confirmation="never")
        events = []
        session = agent.Session(workspace, events.append)
        self.addCleanup(session.cancel)

        def turn(name, **args):
            tool = {"function": {"name": name, "arguments": args}}
            stream = FakeStream([{"tool_calls": [tool]}], [{"content": "Done"}])
            agent.run(stream, "", self.body, workspace, events.append, session)
            return json.loads(stream.requests[-1]["messages"][-1]["content"])

        ident = turn("terminal_tab", action="new")["tab_id"]
        first = turn("run_command", command="trap 'echo interrupted; exit 42' INT; echo ready; sleep 30",
                     tab_id=ident)
        self.assertTrue(first["running"])
        self.assertEqual(first["tab_id"], ident)
        self.assertIn("error", turn("run_command", command="touch wrong"))
        empty = turn("terminal_tab", action="new")
        second = turn("run_command", command="echo second", tab_id=empty["tab_id"])
        self.assertEqual(empty, {"tab_id": second["tab_id"], "shell": "Bash"})
        self.assertNotEqual(second["tab_id"], ident)
        self.assertEqual(second["output"], "second\n")
        third = turn("terminal_tab", action="new")
        listing = turn("terminal_tab", action="list")
        self.assertEqual([e.entry for e in events if isinstance(e, agent.Report)][-1]["tab_count"], 3)
        self.assertNotIn("selected", listing)
        self.assertEqual(len(listing["tabs"]), 3)
        self.assertEqual(turn("run_command", command="echo reused", tab_id=empty["tab_id"])["tab_id"], second["tab_id"])
        self.assertNotIn("output", turn("terminal_tab", action="read", tab_id=third["tab_id"]))
        self.assertIn("error", turn("run_command", command="touch wrong", tab_id=ident))
        self.assertFalse((self.root / "wrong").exists())
        snapshot = turn("terminal_tab", action="read", tab_id=ident)
        self.assertEqual(snapshot["output"], "ready\n")
        self.assertTrue(snapshot["running"])
        other = agent.Session(workspace, events.append)
        self.assertIn("error", other.control({"action": "read", "tab_id": ident}, threading.Event()))
        self.assertIn("error", other.run({"command": "touch wrong", **empty}, threading.Event()))
        stopped = turn("terminal_tab", action="send_keys", tab_id=ident, keys="Ctrl+C")
        report = [e.entry for e in events if isinstance(e, agent.Report)][-1]
        self.assertEqual(report["shell"], "Bash")
        self.assertNotIn("interrupted", str(report))
        self.assertFalse(stopped["running"])
        self.assertEqual(stopped["output"], "ready\ninterrupted\n")
        self.assertEqual(stopped["exit_code"], 42)
        self.assertNotIn("stopped", stopped)
        self.assertIn("error", turn("terminal_tab", action="send_keys", tab_id=ident, keys="Ctrl+C"))
        self.assertEqual(turn("run_command", command="echo reused", tab_id=ident)["output"], "reused\n")
        session.close(session.tabs[ident])
        self.assertIn("error", turn("terminal_tab", action="read", tab_id=ident))
        self.assertIn("error", turn("run_command", command="touch wrong", tab_id=ident))
        self.assertFalse((self.root / "wrong").exists())

    def test_missing_tab_never_defaults_to_an_idle_tab(self):
        workspace = agent.Workspace(self.root, enabled={"run_command"})
        events = []
        session = agent.Session(workspace, events.append)
        cancel = threading.Event()
        tab = session.control({"action": "new"}, cancel)
        self.assertIn("error", session.run({"command": "touch wrong"}, cancel))
        missing = {"function": {"name": "run_command", "arguments": {"command": "touch wrong"}}}
        valid = {"function": {"name": "run_command", "arguments": {"command": "echo right", "tab_id": tab["tab_id"]}}}
        stream = FakeStream([{"tool_calls": [missing]}], [{"tool_calls": [valid]}], [{"content": "Done"}])

        def emit(event):
            events.append(event)
            if isinstance(event, agent.Approval):
                event.decide(True)

        agent.run(stream, "", self.body, workspace, emit, session)
        self.assertIn("tab_id", agent.COMMAND_SCHEMA["function"]["parameters"]["required"])
        self.assertIn("tab_id", json.loads(stream.requests[1]["messages"][-1]["content"])["error"])
        self.assertEqual([e.args for e in events if isinstance(e, agent.Approval)], [valid["function"]["arguments"]])
        self.assertEqual(json.loads(stream.requests[2]["messages"][-1]["content"])["output"], "right\n")
        self.assertEqual(list(session.tabs), [tab["tab_id"]])
        self.assertFalse((self.root / "wrong").exists())

    def test_tab_closed_during_approval_never_redirects_command(self):
        workspace = agent.Workspace(self.root, enabled={"run_command"})
        session = agent.Session(workspace, lambda _: None)
        cancel = threading.Event()
        target = session.control({"action": "new"}, cancel)
        other = session.control({"action": "new"}, cancel)
        run = {"function": {"name": "run_command", "arguments": {"command": "touch wrong", "tab_id": target["tab_id"]}}}
        stream = FakeStream([{"tool_calls": [run]}], [{"content": "Done"}])

        def emit(event):
            if isinstance(event, agent.Approval):
                session.close(session.tabs[target["tab_id"]])
                event.decide(True)

        agent.run(stream, "", self.body, workspace, emit, session)
        self.assertIn("error", json.loads(stream.requests[-1]["messages"][-1]["content"]))
        self.assertFalse((self.root / "wrong").exists())
        self.assertEqual(list(session.tabs), [other["tab_id"]])
        self.assertEqual(session.tabs[other["tab_id"]].result, {})

    def test_terminal_permissions_and_validation(self):
        for args in [{"action": "read"}, {"action": "stop", "tab_id": 1},
                     {"action": "select", "tab_id": 1}, {"action": "send_keys", "tab_id": 1},
                     {"action": "send_keys", "keys": "Ctrl+C"}, {"action": "select"},
                     {"action": "send_keys", "tab_id": 1, "keys": "echo malicious"},
                     {"action": "new", "command": "ls"}, {"action": "new", "tab_id": 1},
                     {"action": "list", "tab_id": 1}, {"action": "start"},
                     {"action": "read", "tab_id": 1, "wait_seconds": 31}]:
            with self.assertRaises(ollama.OllamaError):
                agent.validate({"function": {"name": "terminal_tab", "arguments": args}}, agent.ALL_TOOLS)
        for args in [{}, {"tab_id": True}, {"tab_id": "1"}, {"tab_id": None}, {"tab_id": 0},
                     {"tab_id": 1, "new_tab": True}, {"tab_id": 1, "background": True}]:
            with self.assertRaises(ollama.OllamaError):
                agent.validate({"function": {"name": "run_command", "arguments": {"command": "ls", **args}}},
                               agent.ALL_TOOLS)
        func = {"function": {"name": "terminal_tab", "arguments": {"action": "list"}}}
        with self.assertRaises(ollama.OllamaError):
            agent.validate(func, agent.DEFAULT_TOOLS)
        for mode in ("always", "commands", "files"):
            self.assertTrue(agent.needs_confirmation(mode, "terminal_tab", {"action": "send_keys"}))
            self.assertFalse(agent.needs_confirmation(mode, "terminal_tab", {"action": "new"}))
        workspace = agent.Workspace(self.root, enabled={"run_command"})
        session = agent.Session(workspace, lambda event: self.fail("Denied commands cannot open a tab"))
        start = {"function": {"name": "run_command", "arguments": {"command": "ls", "tab_id": 1}}}
        stream = FakeStream([{"tool_calls": [func, start]}], [{"content": "Done"}])
        agent.run(stream, "", self.body, workspace,
                  lambda e: e.decide(False) if isinstance(e, agent.Approval) else None, session)
        self.assertFalse(session.tabs)

    def test_new_tab_requires_no_approval_and_grants_no_command_permission(self):
        workspace = agent.Workspace(self.root, enabled={"run_command"})
        events = []
        session = agent.Session(workspace, events.append)
        new = {"function": {"name": "terminal_tab", "arguments": {"action": "new"}}}
        stream = FakeStream([{"tool_calls": [new]}], [{"content": "Done"}])

        def emit(event):
            events.append(event)
            if isinstance(event, agent.Approval):
                event.decide(False)

        agent.run(stream, "", self.body, workspace, emit, session)
        tab = json.loads(stream.requests[-1]["messages"][-1]["content"])
        run = {"function": {"name": "run_command", "arguments": {"command": "touch denied", "tab_id": tab["tab_id"]}}}
        agent.run(FakeStream([{"tool_calls": [run]}], [{"content": "Done"}]), "", self.body, workspace, emit, session)
        self.assertEqual([e.name for e in events if isinstance(e, agent.Approval)], ["run_command"])
        self.assertEqual(len(session.tabs), 1)
        self.assertFalse((self.root / "denied").exists())
        self.assertTrue(session.tabs[tab["tab_id"]].done.is_set())
        self.assertTrue(any(isinstance(e, agent.CommandEvent) and e.created for e in events))

    def test_tab_read_never_prompts_or_exposes_output_in_history(self):
        for mode in agent.CONFIRMATIONS:
            with self.subTest(mode=mode):
                workspace = agent.Workspace(self.root, enabled={"run_command"}, confirmation=mode)
                events = []
                session = agent.Session(workspace, events.append)
                self.addCleanup(session.cancel)
                tab = session.control({"action": "new"}, threading.Event())
                session.tabs[tab["tab_id"]].result = {"output": "приватно", "exit_code": 0}
                args = {"action": "read", "tab_id": tab["tab_id"], "wait_seconds": 1}
                read = {"function": {"name": "terminal_tab", "arguments": args}}
                stream = FakeStream([{"tool_calls": [read]}], [{"content": "Done"}])

                def emit(event):
                    self.assertNotIsInstance(event, agent.Approval)
                    events.append(event)

                agent.run(stream, "", self.body, workspace, emit, session)
                result = json.loads(stream.requests[-1]["messages"][-1]["content"])
                self.assertEqual(result["output"], "приватно")
                report, = [e.entry for e in events if isinstance(e, agent.Report)]
                self.assertEqual(report["bytes"], len("приватно".encode()))
                self.assertNotIn("приватно", str(report))
                self.assertEqual(agent.needs_confirmation(mode, "terminal_tab", {"action": "list"}),
                                 mode in ("always", "commands"))

    def test_ctrl_c_does_not_force_kill_or_interrupt_manual_input(self):
        session = agent.Session(self.workspace, lambda _: None)
        self.addCleanup(session.cancel)
        cancelled = threading.Event()
        target = session.control({"action": "new"}, cancelled)
        result = session.run({"command": "trap '' INT; echo ready; sleep 30", **target}, cancelled)
        tab = session.tabs[result["tab_id"]]
        keys = {"action": "send_keys", "keys": "Ctrl+C", "tab_id": tab.id}
        self.assertTrue(session.control(keys, cancelled)["running"])
        self.assertFalse(tab.cancel.is_set())
        session.cancel(cancelled)
        self.assertTrue(tab.done.wait(2))
        tab.manual = True
        self.assertIn("error", session.control(keys, cancelled))
        self.assertIn("error", session.run({"command": "echo wrong", **target}, cancelled))

    def test_stop_one_turn_and_close_session(self):
        session = agent.Session(self.workspace, lambda _: None)
        self.addCleanup(session.cancel)
        old, new = threading.Event(), threading.Event()
        args = {"command": "sleep 30", **session.control({"action": "new"}, old)}
        one = session.tabs[session.run(args, old)["tab_id"]]
        args.update(session.control({"action": "new"}, new))
        two = session.tabs[session.run(args, new)["tab_id"]]
        session.cancel(new)
        self.assertTrue(two.done.wait(2))
        self.assertFalse(one.done.is_set())
        session.cancel()
        self.assertTrue(one.done.wait(2))
        self.assertIn("error", session.run(args, old))

    def test_shell_limits_and_stop(self):
        cancel = threading.Event()
        result = shell.run(self.workspace, "sleep 10", cancel, timeout=.1)
        self.assertIn("время", result["stopped"])
        result = shell.run(self.workspace, "printf '%070000d' 1", cancel)
        self.assertEqual(len(result["output"]), shell.OUTPUT_LIMIT)
        self.assertIn("лимит", result["stopped"])
        result = shell.run(self.workspace, "echo ok; sleep 10", cancel, lambda _: cancel.set())
        self.assertEqual(result["stopped"], "Остановлено")
        self.assertIsNone(shell.run(self.workspace, "touch cancelled", cancel))
        self.assertFalse((self.root / "cancelled").exists())

    def test_command_opt_in_and_validation(self):
        func = {"function": {"name": "run_command", "arguments": {"command": "ls", "tab_id": 1}}}
        with self.assertRaises(ollama.OllamaError):
            agent.run(FakeStream([{"tool_calls": [func]}]), "", self.body, self.workspace,
                      lambda _: self.fail("Commands disabled"))
        for args in [{}, {"command": "ls", "path": "."}, {"command": "\u202e"},
                     {"command": "\x00"}, {"command": "x"*8193}, {"command": 1}]:
            func["function"]["arguments"] = {"tab_id": 1, **args}
            with self.subTest(args=args), self.assertRaises(ollama.OllamaError):
                agent.validate(func, agent.ALL_TOOLS)

    def test_command_single_approval(self):
        workspace = agent.Workspace(self.root, enabled={"run_command"})
        (self.root / "note").write_text("private output")
        for execute in (False, True):
            path = f"result-{execute}"
            approvals, reports, commands = [], [], []

            def emit(event):
                if isinstance(event, agent.Approval):
                    approvals.append(event)
                    self.assertFalse((self.root / path).exists())
                    event.decide(execute)
                elif isinstance(event, agent.Report):
                    reports.append(event.entry)
                elif isinstance(event, agent.CommandEvent) and not event.created:
                    commands.append(event)

            session = agent.Session(workspace, emit)
            tab = session.control({"action": "new"}, threading.Event())
            args = {"command": f"touch {path}; cat note", "tab_id": tab["tab_id"]}
            func = {"function": {"name": "run_command", "arguments": args}}
            stream = FakeStream([{"tool_calls": [func]}], [{"content": "Done"}])
            agent.run(stream, "", self.body, workspace, emit, session)
            self.assertEqual(stream.requests[0]["tools"],
                             [agent.ASK_SCHEMA, agent.PROGRESS_SCHEMA, agent.COMMAND_SCHEMA, agent.TAB_SCHEMA])
            self.assertEqual(len(approvals), 1)
            self.assertEqual(bool(commands), execute)
            self.assertEqual((self.root / path).exists(), execute)
            self.assertEqual("private output" in str(stream.requests), execute)
            self.assertNotIn("private output", str(reports))
            self.assertEqual(reports[0]["command"], args["command"])

    def test_selected_tools_only(self):
        limited = agent.Workspace(self.root, enabled={"list_directory", "read_file"})
        write = call("create_file", "x", content="blocked")
        stream = FakeStream([{"tool_calls": [write]}])
        with self.assertRaises(ollama.OllamaError):
            agent.run(stream, "", self.body, limited, lambda _: self.fail("Disabled tool"))
        self.assertEqual({t["function"]["name"] for t in stream.requests[0]["tools"]},
                         limited.enabled | agent.CONVERSATION_TOOLS)
        with self.assertRaises(ollama.OllamaError):
            limited.execute(write)
        self.assertFalse((self.root / "x").exists())

    def test_confirmation_modes(self):
        calls = [
            call("list_directory", "."),
            call("create_file", ".gitignore", content="one"),
            call("read_file", ".gitignore"),
            call("replace_text", ".gitignore", old="one", new="two"),
            call("edit_file", ".gitignore", edits=[{"old": "two", "new": "three"}]),
            {"function": {"name": "run_command", "arguments": {"command": "cat .gitignore"}}},
            call("delete_file", ".gitignore"),
        ]
        for mode, expected in [("always", list(range(7))), ("files", [1, 3, 4, 6]),
                               ("commands", [5]), ("never", [])]:
            with self.subTest(mode=mode):
                workspace = agent.Workspace(self.root, enabled=agent.ALL_TOOLS, confirmation=mode)
                stream = FakeStream([{"tool_calls": calls}], [{"content": "Done"}])
                approvals, reports = [], []

                def emit(event):
                    if isinstance(event, agent.Approval):
                        approvals.append(event.name)
                        event.decide(True)
                    if isinstance(event, agent.Report):
                        reports.append(event.entry)

                session = agent.Session(workspace, emit)
                tab = session.control({"action": "new"}, stream.cancelled)
                calls[5]["function"]["arguments"]["tab_id"] = tab["tab_id"]
                agent.run(stream, "", self.body, workspace, emit, session)
                self.assertEqual(approvals, [calls[i]["function"]["name"] for i in expected])
                self.assertEqual(len(reports), len(calls))
                self.assertEqual(reports[0]["item_count"], 0)
                self.assertEqual(reports[1]["bytes"], 3)
                self.assertEqual(reports[2]["bytes"], 3)
                self.assertEqual(reports[3]["replacements"], 1)
                self.assertEqual(reports[4]["replacements"], 1)
                self.assertEqual(reports[5]["command"], "cat .gitignore")
                self.assertEqual(reports[6]["location"], "project/.gitignore")
                self.assertNotIn("three", str(reports))
                self.assertEqual(json.loads(stream.requests[-1]["messages"][-2]["content"])["output"], "three")
                self.assertFalse((self.root / ".gitignore").exists())

    def test_file_policy_checks_shell_writes(self):
        for command in ["rm text", "echo 1 > text", "cat text; touch file", "ls $(pwd)",
                        "pwd\nls", "python3 script.py", "find . -delete", "sed -i s/a/b/ text"]:
            self.assertTrue(agent.needs_confirmation("files", "run_command", {"command": command}))
        self.assertTrue(agent.needs_confirmation("unknown", "read_file", {}))
        workspace = agent.Workspace(self.root, enabled=agent.ALL_TOOLS, confirmation="files")
        stream = FakeStream([{"tool_calls": [{"function": {"name": "run_command",
                                                           "arguments": {"command": "touch file", "tab_id": 1}}}]}],
                            [{"content": "Done"}])
        agent.run(stream, "", self.body, workspace,
                  lambda e: e.decide(False) if isinstance(e, agent.Approval) else None)
        self.assertFalse((self.root / "file").exists())

    def test_deletion_requires_tool_and_regular_file(self):
        path = self.root / "file"
        path.write_text("test")
        with self.assertRaises(ollama.OllamaError):
            self.workspace.execute(call("delete_file", "file"))
        workspace = agent.Workspace(self.root, enabled={"delete_file"}, confirmation="never")
        (self.root / "link").symlink_to(path)
        (self.root / "dir").mkdir()
        for name in ("link", "dir", "../outside", "."):
            with self.assertRaises((ValueError, OSError, ollama.OllamaError)):
                workspace.execute(call("delete_file", name))
        self.assertEqual(path.read_text(), "test")

    def test_cancel_between_automatic_actions(self):
        self.workspace.confirmation = "never"
        stream = FakeStream([{"tool_calls": [call("list_directory", "."),
                                             call("create_file", "x", content="cancelled")]}])
        agent.run(stream, "", self.body, self.workspace,
                  lambda e: stream.cancelled.set() if isinstance(e, agent.Report) else None)
        self.assertFalse((self.root / "x").exists())

    def test_no_escape_or_special_files(self):
        outside = self.root.parent / "outside"
        outside.write_text("unchanged")
        (self.root / "directory").symlink_to(self.root.parent)
        (self.root / "link").symlink_to(outside)
        os.link(outside, self.root / "hardlink")
        (self.root / "binary").write_bytes(b"abc\0def")
        (self.root / "large").write_bytes(b"x" * (agent.MAX_BYTES + 1))
        os.mkfifo(self.root / "fifo")
        for path in ["../outside", str(outside), ".", "directory/outside", "link", "hardlink",
                     "binary", "large", "fifo"]:
            with self.subTest(path=path), self.assertRaises((ollama.OllamaError, OSError, ValueError)):
                self.workspace.execute(call("read_file", path))
        with self.assertRaises(OSError):
            self.workspace.execute(call("create_file", "directory/new", content="blocked"))
        self.assertFalse((self.root.parent / "new").exists())
        self.assertEqual(outside.read_text(), "unchanged")

    def test_hidden_paths_cannot_escape_workspace(self):
        outside = self.root.parent / ".secret"
        outside.write_text("unchanged")
        (self.root / ".config").mkdir()
        (self.root / ".config/.link").symlink_to(outside)
        (self.root / ".alias").symlink_to(self.root.parent)
        run = agent.Workspace(self.root, enabled=agent.FILE_TOOLS).execute
        self.assertEqual(run(call("list_directory", "."))["entries"], [".config/"])
        self.assertEqual(run(call("list_directory", ".config"))["entries"], [])
        for path in ("..", ".config/..", ".config/../..", str(self.root / ".config")):
            with self.subTest(path=path), self.assertRaises(ollama.OllamaError):
                run(call("list_directory", path))
        with self.assertRaises(OSError):
            run(call("list_directory", ".alias"))
        for path in (".config/../../.secret", ".config/.link", ".alias/.secret"):
            for name in ("read_file", "delete_file"):
                with self.subTest(name=name, path=path), self.assertRaises((ollama.OllamaError, OSError, ValueError)):
                    run(call(name, path))
        with self.assertRaises(OSError):
            run(call("create_file", ".alias/.new", content="blocked"))
        self.assertFalse((self.root.parent / ".new").exists())
        self.assertEqual(outside.read_text(), "unchanged")

    def test_streamed_calls_and_denial(self):
        (self.root / "test.txt").write_text("private")
        read = call("read_file", "test.txt")
        create = call("create_file", "copy.txt", content="blocked")
        stream = FakeStream([{"thinking": "plan"}, {"tool_calls": [read]}, {"tool_calls": [create]}],
                            [{"content": "Done"}])
        reports = []

        def emit(event):
            if isinstance(event, agent.Approval):
                event.decide(event.name == "read_file")
            elif isinstance(event, agent.Report):
                reports.append(event.entry)

        agent.run(stream, "", self.body, self.workspace, emit)
        self.assertEqual(len(stream.requests), 2)
        self.assertEqual({t["function"]["name"] for t in stream.requests[0]["tools"]},
                         agent.DEFAULT_TOOLS | agent.CONVERSATION_TOOLS)
        assistant, one, two = stream.requests[1]["messages"][-3:]
        self.assertEqual(assistant["tool_calls"], [read, create])
        self.assertEqual(assistant["thinking"], "plan")
        self.assertEqual(one["role"], "tool")
        self.assertEqual(one["tool_name"], "read_file")
        self.assertEqual(json.loads(one["content"])["content"], "private")
        self.assertIn("error", json.loads(two["content"]))
        self.assertFalse((self.root / "copy.txt").exists())
        self.assertNotIn("private", str(reports))
        self.assertNotIn("private", str(self.body))

    def test_stop_while_awaiting_approval(self):
        stream = FakeStream([{"tool_calls": [call("create_file", "x", content="test")]}])

        def stop(event):
            if isinstance(event, agent.Approval):
                stream.cancelled.set()

        agent.run(stream, "", self.body, self.workspace, stop)
        self.assertEqual(len(stream.requests), 1)
        self.assertFalse((self.root / "x").exists())

    def test_questions_pause_even_without_approvals_and_can_be_skipped(self):
        workspace = agent.Workspace(self.root, confirmation="never")
        ask = {"function": {"name": "ask_user", "arguments": {"question": "Which?", "options": ["A", "B"]}}}
        for answer in ["A", "Другое", None]:
            stream = FakeStream([{"tool_calls": [ask]}], [{"content": "Done"}])
            events = []

            def emit(event):
                if isinstance(event, agent.Approval):
                    events.append(event.name)
                    event.decide(answer)

            agent.run(stream, "", self.body, workspace, emit)
            self.assertEqual(events, ["ask_user"])
            result = stream.requests[-1]["messages"][-1]
            self.assertEqual(result["tool_name"], "ask_user")
            self.assertEqual(json.loads(result["content"]), {"answer": answer} if answer else {"skipped": True})
        stream = FakeStream([{"tool_calls": [ask]}])
        agent.run(stream, "", self.body, workspace,
                  lambda e: stream.cancelled.set() if isinstance(e, agent.Approval) else None)
        self.assertEqual(len(stream.requests), 1)

    def test_progress_only_loop_is_bounded(self):
        progress = {"function": {"name": "report_progress", "arguments": {"message": "Checking."}}}
        stream = FakeStream(*[[{"tool_calls": [progress]}] for _ in range(4)])
        events = []
        with self.assertRaisesRegex(ollama.OllamaError, "три раза"):
            agent.run(stream, "", self.body, self.workspace, events.append)
        self.assertEqual([e.text for e in events if isinstance(e, agent.Progress)], ["Checking."])
        self.assertFalse(any(isinstance(e, agent.Approval) for e in events))

    def test_clarification_cannot_authorize_or_bundle_writes(self):
        ask = {"function": {"name": "ask_user", "arguments": {"question": "Which file?"}}}
        create = call("create_file", "x", content="blocked")
        stream = FakeStream([{"tool_calls": [ask, create]}], [{"tool_calls": [ask]}],
                            [{"tool_calls": [create]}], [{"content": "Done"}])
        pending = []

        def emit(event):
            if isinstance(event, agent.Approval):
                pending.append(event.name)
                event.decide("x" if event.name == "ask_user" else False)

        agent.run(stream, "", self.body, self.workspace, emit)
        self.assertEqual(pending, ["ask_user", "create_file"])
        for result in stream.requests[1]["messages"][-2:]:
            self.assertEqual(json.loads(result["content"])["code"], "invalid_arguments")
        self.assertFalse((self.root / "x").exists())

    def test_many_actions_in_one_turn(self):
        listing = call("list_directory", ".")
        stream = FakeStream([{"tool_calls": [listing] * 12}],
                            *[[{"tool_calls": [listing]}] for _ in range(10)], [{"content": "Done"}])

        def emit(event):
            if isinstance(event, agent.Approval):
                event.decide(True)

        agent.run(stream, "", self.body, self.workspace, emit)
        self.assertEqual(len(stream.requests), 12)
        self.assertEqual(sum(m["role"] == "tool" for m in stream.requests[-1]["messages"]), 22)

    def test_malformed_or_unavailable_calls_still_fail(self):
        for calls in [[call("unknown", ".")], [{}], [{"function": None}], "not a list"]:
            with self.subTest(calls=calls), self.assertRaises(ollama.OllamaError):
                agent.run(FakeStream([{"tool_calls": calls}]), "", self.body, self.workspace,
                          lambda e: self.fail("No approval expected"))

    def test_invalid_arguments_get_specific_feedback_without_execution(self):
        workspace = agent.Workspace(self.root, enabled=agent.ALL_TOOLS, confirmation="never")
        for name, args, expected in [
                ("ask_user", {"question": " "}, "question"),
                ("report_progress", {"message": "x"*801}, "message"),
                ("ask_user", {"question": "Choose", "options": ["x", " x "]}, "options"),
                ("ask_user", {"question": "Choose", "options": ["private", 2]}, "options"),
                ("read_file", {"path": "private", "extra": True}, "Only these are allowed: path"),
                ("read_file", "../private", "JSON object"),
                ("read_file", {"path": "../private"}, "relative path"),
                ("read_file", {"path": 0}, "path must be a string"),
                ("create_file", {"path": "private"}, "content"),
                ("edit_file", {"path": "private", "edits": [{"old": "x", "new": "y"},
                    {"old": "z", "new": "y", "occurrence": 1, "replace_all": True}]}, "Edit #2"),
                ("terminal_tab", {"action": "new", "tab_id": 1}, "Only these are allowed: action"),
                ("terminal_tab", {"action": "stop"}, "send_keys"),
                ("terminal_tab", {"action": "read", "tab_id": 1, "wait_seconds": 31}, "0 to 30"),
                ("terminal_tab", {"action": "send_keys", "tab_id": 1, "keys": "private"}, "Ctrl+C"),
                ("run_command", {"command": "touch private", "tab_id": "1"}, "positive integer"),
                ("run_command", {"command": "touch private", "tab_id": 1, "background": True}, "command, tab_id"),
                ("run_command", {"command": ["private"], "tab_id": 1}, "string"),
                ("run_command", {"command": "private\x00", "tab_id": 1}, "control characters")]:
            with self.subTest(name=name, args=args):
                tool = {"function": {"name": name, "arguments": args}}
                stream = FakeStream([{"tool_calls": [tool]}], [{"content": "Done"}])
                events = []
                agent.run(stream, "", self.body, workspace, events.append)
                reply, result = stream.requests[-1]["messages"][-2:]
                self.assertIsInstance(reply["tool_calls"][0]["function"]["arguments"], dict)
                self.assertEqual((result["role"], result["tool_name"]), ("tool", name))
                feedback = json.loads(result["content"])
                self.assertEqual(feedback["code"], "invalid_arguments")
                self.assertIn(expected, feedback["error"])
                self.assertNotIn("private", feedback["error"])
                self.assertFalse(any(isinstance(e, (agent.CommandEvent, agent.Approval)) for e in events))
                report, = [e.entry for e in events if isinstance(e, agent.Report)]
                self.assertEqual(report["name"], name)
                self.assertIn("reason", report)
                self.assertNotIn("private", str(report))
                self.assertFalse((self.root / "private").exists())

    def test_mixed_calls_and_correction_still_require_approval(self):
        bad = call("create_file", "private", content="secret", overwrite=True)
        good = call("list_directory", ".")
        corrected = call("create_file", "private", content="secret")
        stream = FakeStream([{"tool_calls": [bad]}, {"tool_calls": [good]}],
                            [{"tool_calls": [corrected]}], [{"content": "Done"}])
        approvals = []

        def emit(event):
            if isinstance(event, agent.Approval):
                approvals.append(event.name)
                event.decide(event.name == "list_directory")

        agent.run(stream, "", self.body, self.workspace, emit)
        self.assertEqual(approvals, ["list_directory", "create_file"])
        first, second = stream.requests[1]["messages"][-2:]
        self.assertEqual(json.loads(first["content"])["code"], "invalid_arguments")
        self.assertEqual(json.loads(second["content"])["entries"], [])
        self.assertIn("denied", json.loads(stream.requests[2]["messages"][-1]["content"])["error"])
        self.assertFalse((self.root / "private").exists())

    def test_consecutive_invalid_rounds_are_bounded_and_cancellable(self):
        bad = [{"tool_calls": [call("read_file", "x", extra=True)]}]
        stream = FakeStream(bad, bad, bad)
        with self.assertRaisesRegex(ollama.OllamaError, "три раза"):
            agent.run(stream, "", self.body, self.workspace, lambda _: None)
        self.assertEqual(len(stream.requests), 3)
        stream = FakeStream(bad)
        agent.run(stream, "", self.body, self.workspace,
                  lambda e: stream.cancelled.set() if isinstance(e, agent.Report) else None)
        self.assertEqual(len(stream.requests), 1)
