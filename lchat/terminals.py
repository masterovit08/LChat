"""Agent terminal jobs live beyond a single Ollama turn, independently of GTK."""

import threading
import time
from itertools import count

from . import shell
from .i18n import tr


class CommandEvent:
    def __init__(self, tab, *, command=None, output="", done=False, select=False):
        self.tab = tab
        self.command = command
        self.output = output
        self.done = done
        self.select = select


class Tab:
    ids = count(1)

    def __init__(self, session):
        self.id = next(self.ids)
        self.session = session
        self.manual = False
        self.done = threading.Event()
        self.done.set()
        self.cancel = threading.Event()
        self.interrupt = threading.Event()
        self.owner = None
        self.result = {}

    def snapshot(self):
        return {"tab_id": self.id, "running": not self.done.is_set(), **self.result}

    def execute(self, command, system_path):
        def progress(text):
            self.result = {"output": text}
            self.session.emit(CommandEvent(self, output=text))

        try:
            result = shell.run(self.session.workspace, command, self.cancel, progress,
                               timeout=None, system_path=system_path, interrupt=self.interrupt)
            self.result = result or {"output": "", "stopped": "Остановлено"}
            text = shell.transcript(result)
        except Exception as exc:
            text = tr(str(exc))
            self.result = {"error": text}
        try:
            self.session.emit(CommandEvent(self, output=text, done=True))
        finally:
            self.done.set()

    def wait(self, seconds, cancelled):
        deadline = time.monotonic() + seconds
        while not self.done.is_set() and not cancelled.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            self.done.wait(min(.05, remaining))
        return self.snapshot()


class Session:
    """Only expose this chat, model and workspace's agent output to its model."""

    def __init__(self, workspace, emit):
        self.workspace = workspace
        self.emit = emit
        self.tabs = {}
        self.selected = None
        self.lock = threading.Lock()
        self.closed = False

    def _new_tab(self):
        tab = Tab(self)
        self.tabs[tab.id] = tab
        return tab

    def run(self, args, cancelled, system_path=False):
        with self.lock:
            if self.closed or cancelled.is_set():
                return {"error": "Cancelled"}
            tab_id = args.get("tab_id", self.selected)
            tab = self._new_tab() if tab_id is None else self.tabs.get(tab_id)
            if not tab:
                return {"error": "Unknown terminal tab"}
            if tab.manual or not tab.done.is_set():
                return {"tab_id": tab.id, "error": "Tab busy. Use terminal_tab(action='new') first."}
            self.selected = tab.id
            tab.done.clear()
            tab.owner = cancelled
            tab.cancel = threading.Event()
            tab.interrupt = threading.Event()
            tab.result = {"output": ""}
            self.emit(CommandEvent(tab, command=args["command"]))
            try:
                threading.Thread(target=tab.execute, args=(args["command"], system_path),
                                 daemon=True).start()
            except RuntimeError as exc:
                tab.result = {"error": str(exc)}
                self.emit(CommandEvent(tab, output=str(exc), done=True))
                tab.done.set()
        # Bound the time spent waiting for a reply, not the command lifetime.
        result = tab.wait(1, cancelled)
        if cancelled.is_set():
            tab.cancel.set()
        return result

    def control(self, args, cancelled):
        action = args["action"]
        with self.lock:
            if self.closed or cancelled.is_set():
                return {"error": "Cancelled"}
            if action == "list":
                return {"selected": self.selected,
                        "tabs": [{"tab_id": t.id, "running": not t.done.is_set(),
                                  "available": t.done.is_set() and not t.manual}
                                 for t in self.tabs.values()]}
            tab = self._new_tab() if action == "new" else self.tabs.get(args["tab_id"])
            if not tab:
                return {"error": "Unknown terminal tab"}
            if action == "send_keys":
                if args.get("keys") != "Ctrl+C":
                    return {"error": "Unsupported terminal shortcut"}
                if tab.manual or tab.done.is_set():
                    return {"tab_id": tab.id, "error": "No agent command running in this tab"}
                tab.interrupt.set()
            self.selected = tab.id
            self.emit(CommandEvent(tab, select=True))
            if action in ("new", "select"):
                # Navigation must never disclose output without a separate read.
                return {"tab_id": tab.id}
        return tab.wait(1 if action == "send_keys" else args.get("wait_seconds", 0), cancelled)

    def close(self, tab):
        with self.lock:
            self.tabs.pop(tab.id, None)
            if self.selected == tab.id:
                self.selected = None
            tab.cancel.set()

    def cancel(self, owner=None):
        with self.lock:
            if owner is None:
                self.closed = True
            for tab in self.tabs.values():
                if owner is None or tab.owner is owner:
                    tab.cancel.set()
