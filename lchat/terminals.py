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
        self.owner = None
        self.result = {}

    def snapshot(self):
        return {"tab_id": self.id, "running": not self.done.is_set(), **self.result}

    def execute(self, command, background, system_path):
        def progress(text):
            self.result = {"output": text}
            self.session.emit(CommandEvent(self, output=text))

        try:
            result = shell.run(self.session.workspace, command, self.cancel, progress,
                               timeout=None if background else shell.TIMEOUT, system_path=system_path)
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
        self.lock = threading.Lock()
        self.closed = False

    def run(self, args, cancelled, system_path=False):
        with self.lock:
            if self.closed or cancelled.is_set():
                return {"error": "Cancelled"}
            if "tab_id" in args:
                tab = self.tabs.get(args["tab_id"])
                if not tab:
                    return {"error": "Unknown terminal tab"}
                if tab.manual or not tab.done.is_set():
                    return {"error": "Tab busy. Use new_tab=true."}
            else:
                tab = None if args.get("new_tab") else next(
                    (t for t in reversed(self.tabs.values()) if not t.manual and t.done.is_set()), None)
                if not tab:
                    tab = Tab(self)
                    self.tabs[tab.id] = tab
            tab.done.clear()
            tab.owner = cancelled
            tab.cancel = threading.Event()
            tab.result = {"output": ""}
            background = args.get("background", False)
            self.emit(CommandEvent(tab, command=args["command"]))
            try:
                threading.Thread(target=tab.execute, args=(args["command"], background, system_path),
                                 daemon=True).start()
            except RuntimeError as exc:
                tab.result = {"error": str(exc)}
                self.emit(CommandEvent(tab, output=str(exc), done=True))
                tab.done.set()
        # Yield slow foreground calls too, so another tab can be used in the same turn.
        result = tab.wait(.2 if background else 5, cancelled)
        if cancelled.is_set():
            tab.cancel.set()
        return result

    def control(self, args, cancelled):
        action = args["action"]
        with self.lock:
            if self.closed or cancelled.is_set():
                return {"error": "Cancelled"}
            if action == "list":
                return {"tabs": [{"tab_id": t.id, "running": not t.done.is_set(),
                                  "available": t.done.is_set() and not t.manual}
                                 for t in self.tabs.values()]}
            tab = self.tabs.get(args["tab_id"])
            if not tab:
                return {"error": "Unknown terminal tab"}
            self.emit(CommandEvent(tab, select=True))
            if action == "stop":
                tab.cancel.set()
        return tab.wait(2 if action == "stop" else args.get("wait_seconds", 0), cancelled)

    def close(self, tab):
        with self.lock:
            self.tabs.pop(tab.id, None)
            tab.cancel.set()

    def cancel(self, owner=None):
        with self.lock:
            if owner is None:
                self.closed = True
            for tab in self.tabs.values():
                if owner is None or tab.owner is owner:
                    tab.cancel.set()
