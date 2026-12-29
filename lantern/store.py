import json
import sqlite3
import time
from pathlib import Path

from .i18n import DEFAULT_LANGUAGE, LANGUAGES, tr
from .ollama import DEFAULT_SERVER
from .shell import SHELLS
from .timeline import turns


UI_SCALES = (90, 100, 110, 120, 125, 130, 140, 150)
DEFAULT_UI_SCALE = 110


class Store:
    def __init__(self, directory):
        path = Path(directory)
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.db = sqlite3.connect(path / "lantern.db")
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS chats (
                id INTEGER PRIMARY KEY AUTOINCREMENT, server TEXT, title TEXT,
                model TEXT, updated REAL, messages TEXT
            );
            CREATE INDEX IF NOT EXISTS by_server ON chats(server, updated);
            CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
        """)
        self.settings = dict(server=DEFAULT_SERVER, models={}, temperature=0.7,
                             thinking_modes={}, show_thinking=True, expand_thinking=True,
                             system="", context=0, theme=0, accent="purple", language=DEFAULT_LANGUAGE,
                             ui_scale=DEFAULT_UI_SCALE, send_animations=True,
                             default_shell="Bash", terminal_width=None)
        for row in self.db.execute("SELECT * FROM settings"):
            self.settings[row["key"]] = json.loads(row["value"])
        if self.settings["language"] not in LANGUAGES:
            self.settings["language"] = DEFAULT_LANGUAGE
        if self.settings["ui_scale"] not in UI_SCALES:
            self.settings["ui_scale"] = DEFAULT_UI_SCALE
        name = self.settings["default_shell"]
        if not isinstance(name, str) or name not in SHELLS:
            self.settings["default_shell"] = "Bash"
        width = self.settings["terminal_width"]
        if not isinstance(width, int) or not 320 <= width <= 16384:
            self.settings["terminal_width"] = None

    def preferences(self, **kwargs):
        with self.db:
            self.db.executemany("INSERT OR REPLACE INTO settings VALUES (?, ?)",
                                [(k, json.dumps(v)) for k, v in kwargs.items()])
        self.settings.update(kwargs)

    def select(self, server, model):
        self.preferences(server=server, models={**self.settings["models"], server: model})

    def thinking_mode(self, server, model):
        return self.settings["thinking_modes"].get(server, {}).get(model)

    def set_thinking_mode(self, server, model, enabled):
        modes = self.settings["thinking_modes"]
        self.preferences(thinking_modes={**modes, server: {**modes.get(server, {}), model: enabled}})

    def history(self, server):
        return self.db.execute(
            "SELECT id, title, model, updated FROM chats WHERE server=? ORDER BY updated DESC",
            (server,),
        ).fetchall()

    def load(self, chat_id):
        row = dict(self.db.execute("SELECT * FROM chats WHERE id=?", (chat_id,)).fetchone())
        row["messages"] = json.loads(row["messages"])
        return row

    def save(self, chat):
        with self.db:
            updated = time.time()
            values = (chat["server"], chat["title"], chat["model"], updated,
                      json.dumps(chat["messages"], ensure_ascii=False))
            if chat.get("id") is None:
                chat["id"] = self.db.execute(
                    "INSERT INTO chats VALUES (NULL,?,?,?,?,?)", values
                ).lastrowid
            else:
                self.db.execute(
                    "UPDATE chats SET server=?,title=?,model=?,updated=?,messages=? WHERE id=?",
                    (*values, chat["id"]),
                )
        return updated

    def save_context_limit(self, chat_id, updated, limit):
        """A late /api/ps reply must not replace a retry or reorder chat history."""
        with self.db:
            return self.db.execute(
                "UPDATE chats SET messages=json_set(messages, '$[#-1].context_limit', ?) WHERE id=? AND updated=?",
                (limit, chat_id, updated),
            ).rowcount

    def rename(self, chat_id, title):
        with self.db:
            self.db.execute("UPDATE chats SET title=? WHERE id=?", (title, chat_id))

    def delete(self, chat_id):
        with self.db:
            self.db.execute("DELETE FROM chats WHERE id=?", (chat_id,))


def export_markdown(chat):
    lines = ["# " + chat["title"]]
    for msg in chat["messages"]:
        for role, content in turns(msg):
            lines.append("## " + (tr("Вы") if role == "user" else msg["model"]))
            lines.append(content)
        for file in msg.get("files", []):
            lines.append(tr("Вложение: ") + file["name"])
    return "\n\n".join(lines) + "\n"
