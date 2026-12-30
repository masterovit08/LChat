import queue
import sys
import threading
from datetime import datetime, date
from pathlib import Path

from .i18n import set_language, tr
from . import APP_ID, APP_NAME, agent, dialogs, ollama, timeline
from .conversation import Answer, Composer, approval_card, question, welcome
from .motion import SendOverlay
from .store import Store, export_markdown
from .ui import (ACCENTS, ART, Adw, CENTER, Gdk, Gio, GLib, GObject, Gtk, button, clear, column, icon,
                 label, row, scroll, truncated)


def chat_column(child):
    return Adw.Clamp(child=child, maximum_size=1120, tightening_threshold=820)


class Job:
    def __init__(self, chat, settings, workspace=None, cloud=False, session=None, *, think=None):
        self.chat = chat
        self.events = queue.SimpleQueue()
        self.stream = ollama.Stream()
        history = chat["messages"][:-1]
        if workspace:
            history = [msg for msg in history if msg.get("workspace_key") == workspace.key]
        self.body = ollama.payload(chat["model"], history, settings, think=think)
        self.workspace = workspace
        self.session = session
        self.cloud = cloud
        self.pending = None
        self.running_tool = None
        self.checked_context = False
        self.saved_at = None
        if workspace:
            chat["messages"][-1]["steps"] = []

    def run(self):
        try:
            if self.workspace:
                agent.run(self.stream, self.chat["server"], self.body, self.workspace, self.events.put,
                          self.session)
            else:
                self.stream.run(self.chat["server"], self.body, self.events.put)
        except Exception as exc:
            self.events.put({"error": ollama.error_text(exc)})
        finally:
            self.events.put(None)

    def collect(self, limit=None):
        message = self.chat["messages"][-1]
        while limit != 0 and not self.events.empty():
            if limit is not None:
                limit -= 1
            event = self.events.get()
            if event is None:
                if not (message["content"].strip() or message.get("error")):
                    message["error"] = "Модель не вернула текст ответа."
                return True
            if isinstance(event, agent.Approval):
                self.pending = event
                if event.name == "ask_user":
                    message["steps"].append({"kind": "question", "question": event.args["question"]})
                continue
            if isinstance(event, agent.ToolStarted):
                self.running_tool = event.entry
                continue
            if isinstance(event, agent.Progress):
                timeline.append_text(message, "content", event.text, progress=True)
                continue
            if isinstance(event, agent.Report):
                self.running_tool = None
                timeline.append_action(message, event.entry)
                continue
            if "error" in event:
                message["error"] = event["error"]
            chunk = event.get("message", {})
            for kind in ("thinking", "content"):
                if self.workspace:
                    timeline.append_text(message, kind, chunk.get(kind))
                else:
                    message[kind] += chunk.get(kind, "")
            count, ns = event.get("eval_count"), event.get("eval_duration")
            prompt = event.get("prompt_eval_count")
            if all(type(n) is int and 0 <= n < 2**63 for n in (prompt, count)):
                # Each agent round contains its own complete prompt, including prior rounds.
                message["context_usage"] = {"prompt": prompt, "reply": count}
                if "num_ctx" in self.body["options"]:
                    message.setdefault("context_limit", self.body["options"]["num_ctx"])
            if isinstance(count, int) and isinstance(ns, int) and ns > 0:
                message["stats"] = f"{count} ток.  ·  {count * 1e9 / ns:.1f} ток./с"
        return False


class Window(Adw.ApplicationWindow):
    def __init__(self, app, directory=None):
        super().__init__(application=app, title=APP_NAME, default_width=1110, default_height=760,
                         width_request=360, height_request=450)
        self.store = Store(directory or Path(GLib.get_user_data_dir()) / APP_ID)
        set_language(self.store.settings["language"])
        self.server = self.store.settings["server"]
        self.model = self.store.settings["models"].get(self.server, "")
        self.models = {}
        self.request_id = 0
        self.status = "Подключение к Ollama…"
        self.loading = True
        self.chat = None
        self.jobs = {}
        self.workspace = None
        self.pending_workspace = None
        self.terminals = None
        self.sessions = {}
        self.drafts = {}
        self.scroll_target = "bottom"
        self.reserve_turn = False
        self.editing = False
        self.closing = False
        self.accent = None
        self.accent_handler = Adw.StyleManager.get_default().connect(
            "notify::accent-color", lambda *_: self.set_accent(self.accent))
        self.update_theme()
        self.toasts = Adw.ToastOverlay()
        self.set_content(self.toasts)
        self.docked_sidebar_visible = True
        self.sidebar_overlay = False
        self.split = Adw.OverlaySplitView(pin_sidebar=True, min_sidebar_width=245, max_sidebar_width=290,
                                          sidebar_width_fraction=0.25)
        self.pane = Adw.OverlaySplitView(content=self.split, sidebar_position=Gtk.PackType.END,
                                         show_sidebar=False, pin_sidebar=True, enable_show_gesture=False,
                                         min_sidebar_width=320, max_sidebar_width=640,
                                         sidebar_width_fraction=.4)
        self.set_ui_scale(self.store.settings["ui_scale"])
        self.toasts.set_child(self.pane)
        self.setup_sidebar()
        self.setup_content()
        self.setup_actions(app)
        self.setup_breakpoints()
        self.connect("close-request", self.close_window)
        self.new_chat()
        self.refresh()

    @property
    def busy(self):
        return bool(self.chat and self.chat.get("id") in self.jobs)

    def update_theme(self):
        schemes = [Adw.ColorScheme.DEFAULT, Adw.ColorScheme.FORCE_LIGHT, Adw.ColorScheme.FORCE_DARK]
        Adw.StyleManager.get_default().set_color_scheme(schemes[self.store.settings["theme"]])
        self.set_accent(self.store.settings["accent"])

    def set_ui_scale(self, percent):
        # GTK's application override scales fonts and libadwaita's sp units
        # together. Always start from the desktop DPI, even during preview.
        settings = self.get_settings()
        settings.props.gtk_xft_dpi = round(self.get_application().desktop_dpi * percent / 100)
        # Neither overlay should force the window wider than its minimum.
        limit = Adw.LengthUnit.SP.from_px(self.props.width_request, settings)
        self.split.set_min_sidebar_width(min(245, limit))
        self.pane.set_min_sidebar_width(min(320, limit))
        self.terminal_limit()

    def update_language(self):
        """Rebuild translated controls without interrupting jobs or the terminal."""
        set_language(self.store.settings["language"])
        search, visible = self.search.get_text(), self.search.get_visible()
        draft, files = self.composer.value(), self.composer.files
        position = self.adjustment.get_value()
        self.setup_sidebar()
        self.search.set_visible(visible)
        self.search.set_text(search)
        self.setup_content()
        self.composer.set_draft(draft, files)
        self.edit_bar.set_revealed(self.editing)
        if self.terminals:
            self.terminals.update_language()
        self.terminal_visibility()
        self.render()
        if self.scroll_target is None:
            GLib.idle_add(self.adjustment.set_value, position)

    def set_accent(self, name):
        if name not in ACCENTS:
            name = "purple"
        for key in ACCENTS:
            self.remove_css_class("accent-" + key)
        self.accent = name
        self.add_css_class("accent-" + name)
        if name == "system":
            # Use the system hue for the illustrations and native CSS colors for controls.
            hue = Adw.StyleManager.get_default().get_accent_color().value_nick
            self.add_css_class("accent-" + hue)

    def toast(self, title):
        self.toasts.add_toast(Adw.Toast(title=title, timeout=3, use_markup=False))

    def setup_actions(self, app):
        shortcuts = []
        for name, keys, func in [
            ("new", ["<Control>n"], self.new_chat), ("search", ["<Control>f"], self.find),
            ("settings", ["<Control>comma"], lambda: dialogs.preferences(self)),
            ("server", ["<Control>l"], self.show_servers), ("close", ["<Control>q"], self.close),
            ("sidebar", ["F9"], self.toggle_sidebar), ("stop", ["Escape"], self.escape),
            ("terminal", ["<Control>grave"], self.toggle_terminal),
        ]:
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", lambda *_, f=func: f())
            self.add_action(action)
            app.set_accels_for_action("win." + name, keys)
            if name != "terminal":
                shortcuts.append(action)

        def focus_changed(*_):
            # Give the interactive shell Ctrl+L, Ctrl+F, Esc and other keys
            # that also have a meaning in the chat window.
            terminal = self.terminal
            in_shell = terminal and self.get_focus() is terminal.console
            for action in shortcuts:
                action.set_enabled(not in_shell)

        self.connect("notify::focus-widget", focus_changed)

    def setup_sidebar(self):
        view = Adw.ToolbarView(css_classes=["history-panel"])
        header = Adw.HeaderBar(show_title=False)
        brand = row(9)
        brand.append(icon("logo", 32))
        brand.append(label(APP_NAME, "brand"))
        header.pack_start(brand)
        # At large scales the overlay can cover the entire window.
        hide = button("go-previous", tr("Скрыть историю чатов (F9)"), self.toggle_sidebar)
        self.split.bind_property("collapsed", hide, "visible", GObject.BindingFlags.SYNC_CREATE)
        header.pack_end(hide)
        header.pack_end(button("system-search", tr("Поиск по чатам (Ctrl+F)"), self.find))
        view.add_top_bar(header)
        box = column(10, margin_start=12, margin_end=12, margin_top=8, margin_bottom=12)
        add = row(8, halign=CENTER)
        add.append(icon("list-add"))
        add.append(label(tr("Новый чат"), "heading"))
        new = Gtk.Button(child=add, css_classes=["new-chat", "suggested-action"],
                         tooltip_text=tr("Новый чат (Ctrl+N)"))
        new.connect("clicked", lambda _: self.new_chat())
        box.append(new)
        self.search = Gtk.SearchEntry(placeholder_text=tr("Найти чат"), visible=False)
        self.search.connect("search-changed", lambda *_: self.history())
        self.search.connect("stop-search", lambda *_: self.find())
        box.append(self.search)
        self.recent = column(2)
        box.append(scroll(self.recent, vexpand=True))
        box.append(Gtk.Separator())
        footer = row(4)
        server = row(10)
        self.dot = Gtk.Box(valign=CENTER)
        server.append(self.dot)
        meta = column(3)
        meta.append(truncated("Ollama", "heading"))
        self.address = truncated("", "caption", "dim-label")
        meta.append(self.address)
        server.append(meta)
        self.host = Gtk.Button(child=server, css_classes=["flat", "host"])
        self.host.connect("clicked", lambda _: self.show_servers())
        footer.append(self.host)
        footer.append(button("preferences-system", tr("Настройки (Ctrl+,)"), lambda: dialogs.preferences(self)))
        box.append(footer)
        view.set_content(box)
        view.connect("unmap", self.sidebar_hidden)
        self.split.set_sidebar(view)

    def setup_content(self):
        view = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.pack_start(button("sidebar-show", tr("Боковая панель (F9)"), self.toggle_sidebar))
        self.picker, self.fill_picker = dialogs.model_popup(self)
        self.model_label = truncated("", "heading")
        self.model_label.set_max_width_chars(32)
        self.model_button = Gtk.MenuButton(child=self.model_label, always_show_arrow=True,
                                           popover=self.picker, css_classes=["flat", "selector"])
        header.set_title_widget(self.model_button)
        self.menu = Gtk.Popover()
        self.menu_button = Gtk.MenuButton(icon_name="view-more-symbolic", popover=self.menu,
                                          tooltip_text=tr("Меню чата"))
        header.pack_end(self.menu_button)
        header.pack_end(button("tune", tr("Параметры генерации"), lambda: dialogs.preferences(self)))
        view.add_top_bar(header)
        box = column()
        self.banner = Adw.Banner(button_label=tr("Серверы"))
        self.banner.connect("button-clicked", lambda _: self.show_servers())
        box.append(self.banner)
        self.messages = column(30, margin_top=18, margin_bottom=20, margin_start=20, margin_end=20)
        self.turn = column(30)
        self.thread = chat_column(self.messages)
        self.page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.scroller = scroll(self.page, vexpand=True)
        self.adjustment = self.scroller.get_vadjustment()
        self.adjustment.connect("changed", self.size_changed)
        self.adjustment.connect("value-changed", self.position_changed)
        viewport = Gtk.Overlay(child=self.scroller)
        self.jump = button("go-bottom", tr("К последнему сообщению"), self.bottom, "circular", "jump")
        self.jump.set_halign(CENTER)
        self.jump.set_valign(Gtk.Align.END)
        self.jump.set_margin_bottom(10)
        self.jump.set_visible(False)
        viewport.add_overlay(self.jump)
        box.append(viewport)
        self.composer = Composer(self)
        bottom = column(6, margin_start=18, margin_end=18, margin_bottom=18, margin_top=8)
        self.edit_bar = Adw.Banner(title=tr("Изменение последнего запроса"), button_label=tr("Отмена"))
        self.edit_bar.connect("button-clicked", lambda *_: self.cancel_edit())
        bottom.append(self.edit_bar)
        bottom.append(self.composer)
        box.append(chat_column(bottom))
        self.motion = SendOverlay(box, self)
        self.composer.enable_drop(self.motion)
        view.set_content(self.motion)
        content = Adw.BreakpointBin(child=view, width_request=320, height_request=400)
        for condition, minimum, maximum in (("max-height: 560px", 32, 120),
                                             ("min-height: 900px", 64, 260)):
            bp = Adw.Breakpoint.new(Adw.BreakpointCondition.parse(condition))
            bp.add_setter(self.composer.input_scroll, "min-content-height", minimum)
            bp.add_setter(self.composer.input_scroll, "max-content-height", maximum)
            content.add_breakpoint(bp)
        self.split.set_content(content)

    def chat_actions(self, item):
        return [("document-edit", tr("Переименовать"), lambda: self.rename(item)),
                ("document-save-as", tr("Экспорт в Markdown"), lambda: self.export(item["id"])),
                ("edit-delete", tr("Удалить чат"), lambda: self.delete(item))]

    def menu_items(self):
        items = self.chat_actions(self.chat) if self.chat.get("id") else []
        items.extend([("terminal", tr("Терминал"), self.toggle_terminal),
                      ("computer", tr("Серверы Ollama"), self.show_servers),
                      ("preferences-system", tr("Настройки"), lambda: dialogs.preferences(self)),
                      ("help-about", tr("О приложении"), self.about)])
        self.fill_menu(self.menu, items)

    def fill_menu(self, menu, items):
        box = column(2, width_request=210)

        def run(button, action):
            button.get_ancestor(Gtk.Popover).popdown()
            action()

        for name, title, action in items:
            line = row(12)
            line.append(icon(name))
            line.append(label(title))
            b = Gtk.Button(child=line, css_classes=["flat"])
            b.connect("clicked", run, action)
            box.append(b)
        menu.set_child(box)

    def setup_breakpoints(self):
        # Use the window width so the terminal's animation cannot trip a
        # breakpoint midway through the history animation.
        self.two_panes = Adw.Breakpoint()
        self.set_terminal_width(self.store.settings["terminal_width"])
        self.add_breakpoint(self.two_panes)
        overlay = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 820sp or max-width: 780px"))
        self.compact = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 760sp"))
        for bp in (overlay, self.compact):
            bp.add_setter(self.pane, "collapsed", True)
            self.add_breakpoint(bp)
        self.connect("notify::current-breakpoint", self.sidebar_layout)
        self.pane.connect("notify::collapsed", self.terminal_limit)
        self.pane.connect("notify::show-sidebar", self.terminal_visibility)

    def terminal_limit(self, *_):
        # Reserve the chat minimum and room for history during its slide.
        minimum = 320 + round(Adw.LengthUnit.SP.to_px(180, self.get_settings()))
        self.split.set_size_request(-1 if self.pane.get_collapsed() else minimum, -1)

    def resize_terminal(self, pixels):
        limit = self.pane.get_width()
        if not self.pane.get_collapsed():
            limit = min(limit * .7, limit - self.split.props.width_request)
        width = Adw.LengthUnit.SP.from_px(min(pixels, limit), self.get_settings())
        width = max(320, round(width))
        self.set_terminal_width(width)
        return width

    def set_terminal_width(self, width):
        # A custom width stays fixed in sp until the chat needs more space.
        # The overlay also uses this maximum, ignoring the preferred fraction.
        fraction = .4 if width is None else .7
        maximum = 640 if width is None else width
        self.pane.set_sidebar_width_fraction(fraction)
        self.pane.set_max_sidebar_width(maximum)
        # History can dock when at least 760sp remains beside the terminal.
        threshold = min(760 + maximum, round(760 / (1 - fraction)))
        self.two_panes.set_condition(Adw.BreakpointCondition.parse(f"max-width: {threshold}sp"))

    def sidebar_layout(self, *_):
        bp = self.get_current_breakpoint()
        overlay = bp == self.compact or (bp == self.two_panes and self.pane.get_show_sidebar())
        if overlay == self.sidebar_overlay:
            return
        self.sidebar_overlay = overlay
        if overlay:
            self.docked_sidebar_visible = self.split.get_show_sidebar()
            # Switching to overlay immediately would move the chat by the
            # full sidebar width. Let the native slide finish first.
            self.split.set_show_sidebar(False)
            if not self.split.get_sidebar().get_mapped():
                self.split.set_collapsed(True)
        else:
            self.split.set_collapsed(False)
            self.split.set_show_sidebar(self.docked_sidebar_visible)

    def sidebar_hidden(self, *_):
        if self.sidebar_overlay:
            self.split.set_collapsed(True)

    def show_sidebar(self):
        # F9 or search can interrupt the slide before the sidebar unmaps.
        self.split.set_collapsed(self.sidebar_overlay)
        self.split.set_show_sidebar(True)

    def toggle_sidebar(self):
        if self.split.get_show_sidebar():
            self.split.set_show_sidebar(False)
        else:
            self.show_sidebar()

    @property
    def terminal(self):
        return self.terminals.current if self.terminals else None

    def toggle_terminal(self):
        if self.pane.get_show_sidebar():
            self.pane.set_show_sidebar(False)
        elif self.terminal:
            self.open_terminal(self.terminal.workspace)
        elif self.workspace:
            self.open_terminal(self.workspace)
        else:
            self.choose_terminal_folder()

    def choose_terminal_folder(self):
        def selected(path):
            try:
                self.open_terminal(agent.Workspace(path, enabled=()))
            except (ValueError, OSError) as exc:
                self.toast(tr(str(exc)))

        dialogs.choose_folder(self, tr("Рабочая папка терминала"), selected)

    def terminal_panel(self):
        if not self.terminals:
            self.terminals = dialogs.TerminalTabs(self)
            self.pane.set_sidebar(self.terminals)
        return self.terminals

    def open_terminal(self, workspace):
        # Never inject a cd command into a live prompt or interrupt a job.
        current = self.terminal
        if not current or current.workspace.key != workspace.key:
            name = current.shell_name if current and not current.tab else None
            if not self.terminal_panel().add(workspace, shell_name=name):
                return
        self.pane.set_show_sidebar(True)
        self.terminal.focus_input()

    def agent_command(self, event):
        if not self.closing:
            self.terminal_panel().agent_event(event)

    def terminal_visibility(self, *_):
        self.sidebar_layout()
        shown = self.pane.get_show_sidebar()
        self.composer.terminal_button.set_tooltip_text(
            tr("Скрыть терминал (Ctrl+`)") if shown else tr("Открыть терминал (Ctrl+`)"))
        if shown:
            self.composer.terminal_button.add_css_class("active")
        else:
            self.composer.terminal_button.remove_css_class("active")
            self.composer.text.grab_focus()

    def find(self):
        self.show_sidebar()
        if self.search.get_visible():
            self.search.set_text("")
            self.search.set_visible(False)
        else:
            self.search.set_visible(True)
            self.search.grab_focus()

    def history(self):
        clear(self.recent)
        query = self.search.get_text().casefold().strip()
        section = None
        for item in self.store.history(self.server):
            if query not in item["title"].casefold():
                continue
            days = (date.today() - datetime.fromtimestamp(item["updated"]).date()).days
            title = tr("Сегодня") if days <= 0 else tr("Вчера") if days == 1 else tr("Ранее")
            if section != title:
                self.recent.append(label(title, "section", "caption", "dim-label", "heading"))
                section = title
            line = row(9)
            if item["id"] in self.jobs and self.jobs[item["id"]].pending:
                line.append(icon("dialog-question"))
            elif item["id"] in self.jobs:
                line.append(Adw.Spinner(width_request=16, height_request=16, valign=CENTER))
            else:
                line.append(icon("chat"))
            line.append(truncated(item["title"]))
            b = Gtk.Button(child=line, tooltip_text=item["title"], css_classes=["flat", "history-item"])
            if item["id"] == self.chat.get("id"):
                b.add_css_class("selected")
            b.connect("clicked", lambda _, ident=item["id"]: self.open_chat(ident))
            menu = Gtk.Popover(has_arrow=False)
            menu.connect("show", lambda popup, chat=item: self.fill_menu(popup, self.chat_actions(chat)))
            self.recent.append(Gtk.PopoverBin(child=b, popover=menu, handle_input=True))
        if not section:
            self.recent.append(label(tr("Ничего не найдено") if query else tr("Здесь появятся ваши чаты"),
                                     "dim-label", "caption", halign=CENTER, margin_top=22))

    def show_servers(self):
        dialogs.servers(self)

    def refresh(self):
        self.request_id += 1
        ticket = self.request_id
        self.loading = True
        self.status = "Подключение к Ollama…"
        self.connection_ui()

        def ready(data, error):
            if ticket != self.request_id:
                return
            self.loading = False
            self.models = data
            self.status = error or ("На сервере нет моделей. Установите их в Ollama."
                                    if not data else "Сервер подключён")
            local = next((name for name, info in data.items() if not ollama.is_cloud(info)), None)
            if local and not self.chat.get("id") and self.model not in data:
                self.select_model(local)
            else:
                if data and self.model not in data:
                    self.status = "Выберите модель на сервере Ollama."
                self.connection_ui()

        dialogs.fetch_models(self.server, ready)

    def connect_server(self, server, models, model, error=""):
        if self.busy and server == self.server:
            self.toast(tr("Дождитесь ответа или остановите генерацию перед сменой модели."))
            return
        self.request_id += 1
        self.loading = False
        self.status = error or "Сервер подключён"
        self.models = models
        self.store.select(server, model)
        if server != self.server:
            self.remember_draft()
            self.server = server
            self.chat = None
            self.new_chat()
        else:
            self.select_model(model)

    def select_model(self, name):
        if self.busy:
            return
        if self.model != name:
            self.workspace = None
            self.pending_workspace = None
        self.store.select(self.server, name)
        self.model = self.chat["model"] = name
        if self.chat.get("id") and not self.busy:
            self.store.save(self.chat)
        self.connection_ui()

    def connection_ui(self):
        valid = self.model in self.models
        self.address.set_label(self.server.split("://", 1)[-1])
        self.host.set_tooltip_text(self.server + "\n" + tr(self.status))
        self.dot.set_css_classes(["status-dot", "checking" if self.loading else
                                  "online" if self.models else "offline"])
        cloud = valid and ollama.is_cloud(self.models[self.model])
        self.model_label.set_text(self.model + (tr(" · Облако") if cloud else "") if valid else tr("Выбрать модель"))
        self.model_button.set_tooltip_text(self.model if valid else tr(self.status))
        self.model_button.set_sensitive(not self.busy)
        if valid:
            self.check_capabilities(self.models[self.model])
        if not self.busy and not ollama.supports_tools(self.models.get(self.model, {})):
            self.workspace = None
            self.pending_workspace = None
        self.fill_picker()
        self.composer.update()
        if self.chat and not self.chat["messages"]:
            clear(self.page)
            intro, self.lamp = welcome(self)
            intro.set_vexpand(True)
            self.page.append(intro)
        self.banner.set_title(tr("Выберите доступную модель") if self.models else tr(self.status))
        self.banner.set_revealed(not valid and not self.loading and bool(self.chat["messages"]))

    def check_capabilities(self, info):
        if info.get("_checked") or info.get("_checking"):
            return
        if isinstance(info.get("capabilities"), list) and isinstance(info.get("thinking"), dict):
            return
        server, model = self.server, self.model
        info["_checking"] = True

        def ready(features):
            info.update(features)
            info["_checked"] = True
            info.pop("_checking", None)
            if not self.closing and self.models.get(self.model) is info:
                self.composer.update()
                self.fill_picker()

        def worker():
            try:
                features = ollama.model_features(server, model)
            except Exception:
                features = {}
            GLib.idle_add(ready, features)

        threading.Thread(target=worker, daemon=True).start()

    @property
    def agent_settings(self):
        return self.pending_workspace or self.workspace

    @property
    def thinking_mode(self):
        default = ollama.thinking_default(self.models.get(self.model, {}))
        if default is None:
            return None
        mode = self.store.thinking_mode(self.server, self.model)
        return default if mode is None else mode

    def set_workspace(self, path, *, enabled=agent.DEFAULT_TOOLS, full_access=False):
        if self.busy:
            return
        if path and not ollama.supports_tools(self.models.get(self.model, {})):
            self.toast(tr("Модель не поддерживает инструменты."))
            return
        self.workspace = None
        self.pending_workspace = None
        if not path:
            self.composer.update()
            return
        # Portal mounts can block on filesystem and metadata requests. Permissions
        # stay editable in the menu, but no request can use an unverified workspace.
        pending = agent.WorkspaceSettings(path, enabled=enabled, full_access=full_access)
        self.pending_workspace = pending
        self.composer.update()

        def ready(workspace, error):
            if self.closing or self.pending_workspace is not pending:
                return
            self.pending_workspace = None
            if error:
                self.toast(tr(error))
            else:
                workspace.enabled = pending.enabled
                workspace.confirmation = pending.confirmation
                self.workspace = workspace
            self.composer.agent_menu.refresh()
            self.composer.update()

        def worker():
            try:
                workspace = agent.Workspace(path, enabled=enabled, full_access=full_access)
            except (ValueError, OSError, RuntimeError) as exc:
                GLib.idle_add(ready, None, str(exc) or "Ошибка доступа к файлу")
            else:
                GLib.idle_add(ready, workspace, None)

        threading.Thread(target=worker, daemon=True).start()

    def draft_key(self):
        return self.server, self.chat.get("id")

    def remember_draft(self):
        if self.chat is not None:
            self.drafts[self.draft_key()] = (self.composer.value(), self.composer.files, self.editing)

    def new_chat(self):
        self.remember_draft()
        model = self.store.settings["models"].get(self.server, "")
        self.show_chat({"server": self.server, "title": "", "model": model, "messages": []})

    def open_chat(self, chat_id):
        self.remember_draft()
        job = self.jobs.get(chat_id)
        self.show_chat(job.chat if job else self.store.load(chat_id))

    def show_chat(self, chat):
        self.motion.stop()
        self.chat = chat
        self.disclosure_states = {}
        self.model = chat["model"]
        self.pending_workspace = None
        self.workspace = self.jobs[chat["id"]].workspace if self.busy else None
        text, files, self.editing = self.drafts.pop(self.draft_key(), ("", [], False))
        self.edit_bar.set_revealed(self.editing)
        self.composer.set_draft(text, files)
        if self.split.get_collapsed():
            self.split.set_show_sidebar(False)
        self.scroll_target = "bottom"
        self.reserve_turn = False
        self.render()
        self.composer.text.grab_focus()
        GLib.idle_add(self.sync_scroll)

    def render(self):
        clear(self.turn)
        clear(self.messages)
        if self.chat["messages"]:
            if self.thread.get_parent() != self.page:
                clear(self.page)
                self.page.append(self.thread)
            messages = self.chat["messages"]
            parent = self.messages
            for i, msg in enumerate(messages):
                last = i == len(messages) - 1
                if i == len(messages) - 2:
                    self.messages.append(self.turn)
                    parent = self.turn
                if msg["role"] == "user":
                    can_edit = not self.busy and i >= len(messages) - 2
                    bubble = question(msg, self.edit if can_edit else None)
                    if self.motion.draft and i == len(messages) - 2:
                        bubble = self.motion.place(bubble)
                    parent.append(bubble)
                else:
                    self.answer = Answer(msg, self.busy and last, self.retry if last else None,
                                         show_thinking=self.store.settings["show_thinking"],
                                         expand_thinking=self.store.settings["expand_thinking"],
                                         states=self.disclosure_states.setdefault(i, {}))
                    if last and self.motion.lamp:
                        self.motion.aim_at(self.answer.lamp)
                    parent.append(self.answer)
            self.size_turn()
            self.motion.reveal_reply()
            if self.busy:
                self.show_job(self.jobs[self.chat["id"]])
        self.connection_ui()
        self.menu_items()
        self.history()

    def size_turn(self):
        # Reserve one viewport for the latest exchange. The answer fills the
        # spare space as it streams, and the next send releases it entirely.
        height = -1
        if self.reserve_turn:
            margins = self.messages.get_margin_top() + self.messages.get_margin_bottom()
            height = max(0, round(self.adjustment.get_page_size()) - margins)
        self.turn.set_size_request(-1, height)

    def prompt_position(self):
        # Coordinates inside the message column preserve the normal top inset.
        _, bounds = self.turn.compute_bounds(self.messages)
        return min(bounds.get_y(), self.adjustment.get_upper() - self.adjustment.get_page_size())

    def size_changed(self, *_):
        # GtkViewport completes its allocation after the adjustment changes.
        GLib.idle_add(self.sync_scroll)

    def bottom(self):
        self.scroll_target = "bottom"
        self.sync_scroll()

    def sync_scroll(self):
        self.size_turn()
        if self.motion.active:
            return
        adj = self.adjustment
        bottom = adj.get_upper() - adj.get_page_size()
        if self.scroll_target == "prompt":
            adj.set_value(self.prompt_position())
        elif self.scroll_target == "bottom":
            # A tall welcome page should start at its heading, not its last prompt.
            adj.set_value(bottom if self.chat and self.chat["messages"] else 0)
        self.update_jump()

    def update_jump(self):
        adj = self.adjustment
        below = adj.get_upper() - adj.get_page_size() - adj.get_value()
        self.jump.set_visible(below >= 65 and bool(self.chat and self.chat["messages"]))

    def position_changed(self, adj):
        remaining = adj.get_upper() - adj.get_page_size() - adj.get_value()
        if self.motion.active:
            # GTK can clamp the value when the composer shrinks. A user
            # scrolling past the prompt to the end should still take control.
            if self.motion.scrolling or (remaining <= 0 and adj.get_value() <= self.prompt_position()):
                return
            self.motion.stop()
        if self.scroll_target != "prompt" or abs(adj.get_value() - self.prompt_position()) > .5:
            self.scroll_target = "bottom" if remaining < 65 else None
        self.update_jump()

    def send(self):
        text = self.composer.value().strip()
        files = self.composer.files
        if (self.busy or self.pending_workspace or self.composer.pending_files
                or self.model not in self.models or not (text or files)):
            return
        if self.store.settings["send_animations"]:
            self.motion.begin(self.composer, self.lamp if not self.chat["messages"] else None)
        self.jump.set_visible(False)
        if self.editing:
            self.chat["messages"] = self.chat["messages"][:-2]
        if not self.chat["messages"]:
            self.chat["title"] = " ".join((text or files[0]["name"]).split())[:80]
        self.chat["messages"].append({"role": "user", "content": text, "files": files})
        self.cancel_edit()
        self.generate(sent=True)

    def edit(self):
        msg = self.chat["messages"][-2]
        self.editing = True
        self.edit_bar.set_revealed(True)
        self.composer.set_draft(msg["content"], msg.get("files"))
        self.composer.text.grab_focus()

    def cancel_edit(self):
        self.editing = False
        self.edit_bar.set_revealed(False)
        self.composer.set_draft()

    def retry(self):
        if self.pending_workspace:
            return
        if self.model not in self.models:
            self.toast(tr("Сначала выберите доступную модель"))
            return
        if self.editing:
            self.cancel_edit()
        self.motion.stop()
        self.chat["messages"].pop()
        self.generate()

    def generate(self, *, sent=False):
        info = self.models[self.model]
        workspace = self.workspace if ollama.supports_tools(info) else None
        if workspace and not workspace.enabled:
            workspace = None
        question = self.chat["messages"][-1]
        if workspace:
            question.update(workspace_key=workspace.key, workspace_name="/" if workspace.full_access else workspace.name)
        else:
            question.pop("workspace_key", None)
            question.pop("workspace_name", None)
        # A retry or edit replaces the old reply at the same position.
        self.disclosure_states.pop(len(self.chat["messages"]), None)
        self.chat["messages"].append({"role": "assistant", "model": self.model,
                                      "content": "", "thinking": "", "stopped": True})
        if workspace:
            self.chat["messages"][-1]["workspace_key"] = workspace.key
        self.store.save(self.chat)
        self.chat["messages"][-1].pop("stopped")
        session = None
        if workspace and "run_command" in workspace.enabled:
            key = self.chat["id"], self.server, self.model, workspace.key
            if key not in self.sessions:
                self.sessions[key] = agent.Session(
                    workspace, lambda e: GLib.idle_add(self.agent_command, e),
                    default_shell=lambda: self.store.settings["default_shell"])
            session = self.sessions[key]
        think = None
        if ollama.thinking_default(info) is not None or info.get("_checking"):
            think = self.store.thinking_mode(self.server, self.model)
        job = Job(self.chat, self.store.settings, workspace, ollama.is_cloud(info), session, think=think)
        self.jobs[self.chat["id"]] = job
        self.scroll_target = "prompt" if sent else "bottom"
        self.reserve_turn = sent
        self.render()
        if not self.motion.active:
            GLib.idle_add(self.sync_scroll)
        threading.Thread(target=job.run, daemon=True).start()
        GLib.timeout_add(110, self.tick, job)

    def tick(self, job):
        ident = job.chat["id"]
        if self.jobs.get(ident) is not job:
            return False
        if job.events.empty():
            return True
        # Yield to the frame clock between batches, even when the stream stays busy.
        message = job.chat["messages"][-1]
        previous = message.get("context_usage")
        complete = job.collect(limit=512)
        if "context_usage" in message and not job.checked_context:
            job.checked_context = True
            if not job.cloud:
                self.lookup_context(job, message)
        if complete:
            self.finish(job)
            return False
        if job.chat is self.chat:
            self.answer.update(message)
            if message.get("context_usage") is not previous:
                self.composer.update_context()
            self.show_job(job)
        if job.pending:
            self.history()
            if job.chat is self.chat:
                GLib.idle_add(self.bottom)
            else:
                prefix = "Агент ждёт ответа: " if job.pending.name == "ask_user" else "Требуется подтверждение: "
                self.toast(tr(prefix) + job.chat["title"])
        return True

    def lookup_context(self, job, message):
        # Model loading can change /api/ps. Query after the first measured turn
        # without holding up generation or completion on the network.
        server, model = job.chat["server"], message["model"]

        def ready(limit):
            if self.closing or message.get("context_limit") == limit:
                return
            ident = job.chat["id"]
            if job.saved_at is not None and not self.store.save_context_limit(ident, job.saved_at, limit):
                return
            message["context_limit"] = limit
            if self.chat.get("id") == ident:
                self.chat["messages"][-1]["context_limit"] = limit
                self.composer.update_context()

        def worker():
            limit = ollama.running_context(server, model)
            if limit:
                GLib.idle_add(ready, limit)

        threading.Thread(target=worker, daemon=True).start()

    def update_lamp(self):
        if not self.busy:
            return
        job = self.jobs[self.chat["id"]]
        message = self.chat["messages"][-1]
        if "steps" in message:
            thinking = self.answer.last_kind == "thinking"
        else:
            thinking = message.get("thinking") and not message["content"]
        if (thinking and not job.pending and not job.running_tool and self.store.settings["send_animations"]
                and self.get_settings().props.gtk_enable_animations):
            self.answer.lamp.add_css_class("reasoning")
        else:
            self.answer.lamp.remove_css_class("reasoning")

    def show_job(self, job):
        self.update_lamp()
        if job.pending:
            self.answer.wait.set_visible(False)
            self.turn.append(approval_card(job, self.decide))
            self.motion.reveal_reply()
        elif job.running_tool:
            self.answer.show_tool(job.running_tool)

    def decide(self, job, request, response):
        if (self.closing or self.chat is not job.chat or job.pending is not request
                or self.jobs.get(self.chat["id"]) is not job):
            return
        message = job.chat["messages"][-1]
        if request.name == "ask_user":
            message["steps"][-1]["answer"] = response
        job.pending = None
        self.turn.remove(self.turn.get_last_child())
        self.answer.update(message)
        self.answer.wait.set_visible(True)
        request.decide(response)
        self.history()

    def finish(self, job):
        self.jobs.pop(job.chat["id"])
        job.saved_at = self.store.save(job.chat)
        if job.chat is self.chat:
            self.render()
        else:
            self.history()

    def escape(self):
        if self.editing:
            self.cancel_edit()
        elif self.busy:
            self.stop()

    def stop(self):
        job = self.jobs[self.chat["id"]]
        job.stream.cancel()
        if job.session:
            job.session.cancel(job.stream.cancelled)
        job.collect()
        job.chat["messages"][-1].pop("error", None)
        job.chat["messages"][-1]["stopped"] = True
        self.finish(job)

    def live_chat(self, ident):
        if ident == self.chat.get("id"):
            return self.chat
        if ident in self.jobs:
            return self.jobs[ident].chat
        return None

    def rename(self, item):
        ident = item["id"]
        entry = Gtk.Entry(text=item["title"], activates_default=True, max_length=120)
        dialog = Adw.AlertDialog(heading=tr("Название чата"), extra_child=entry)
        dialog.add_response("cancel", tr("Отмена"))
        dialog.add_response("save", tr("Сохранить"))
        dialog.set_default_response("save")
        dialog.set_response_appearance("save", Adw.ResponseAppearance.SUGGESTED)

        def response(_, choice):
            title = entry.get_text().strip()
            if choice == "save" and title:
                self.store.rename(ident, title)
                if chat := self.live_chat(ident):
                    chat["title"] = title
                self.history()

        dialog.connect("response", response)
        dialog.present(self)
        entry.grab_focus()

    def delete(self, item):
        ident = item["id"]
        dialog = Adw.AlertDialog(heading=tr("Удалить чат?"), body=item["title"], body_use_markup=False)
        dialog.add_response("cancel", tr("Отмена"))
        dialog.add_response("delete", tr("Удалить"))
        dialog.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)

        def response(_, choice):
            if choice == "delete":
                if job := self.jobs.pop(ident, None):
                    job.stream.cancel()
                for key in list(self.sessions):
                    if key[0] == ident:
                        self.sessions.pop(key).cancel()
                self.drafts.pop((self.server, ident), None)
                self.store.delete(ident)
                if ident == self.chat.get("id"):
                    self.chat = None
                    self.new_chat()
                else:
                    self.history()

        dialog.connect("response", response)
        dialog.present(self)

    def export(self, ident):
        dialog = Gtk.FileDialog(title=tr("Экспорт в Markdown"), initial_name=f"{APP_NAME}.md")
        text = export_markdown(self.live_chat(ident) or self.store.load(ident))

        def save(dlg, result):
            try:
                file = dlg.save_finish(result)
            except GLib.Error:
                return
            try:
                file.replace_contents(text.encode(), None, False, Gio.FileCreateFlags.NONE, None)
                self.toast(tr("Чат сохранён"))
            except GLib.Error as exc:
                self.toast(exc.message)

        dialog.save(self, None, save)

    def about(self):
        Adw.AboutDialog(application_name=APP_NAME, application_icon=APP_ID, version="0.1.0",
                        comments=tr("Чат с моделями Ollama")).present(self)

    def close_window(self, *_):
        if self.closing:
            return True
        self.closing = True
        # IBus on X11 can still query the native surface after focus-out.
        # Let the input method finish before destroying the window.
        self.set_focus(None)
        GLib.idle_add(self.shutdown)
        return True

    def shutdown(self):
        Adw.StyleManager.get_default().disconnect(self.accent_handler)
        for session in self.sessions.values():
            session.cancel()
        if self.terminals:
            for page in self.terminals.pages():
                page.get_child().stop()
        self.request_id += 1
        for job in self.jobs.values():
            job.stream.cancel()
            job.collect()
            job.chat["messages"][-1]["stopped"] = True
            self.store.save(job.chat)
        self.jobs.clear()
        self.store.db.close()
        self.destroy()


class Application(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID)

    def do_startup(self):
        Adw.Application.do_startup(self)
        Gtk.IconTheme.get_for_display(Gdk.Display.get_default()).add_search_path(str(ART))
        Gtk.Window.set_default_icon_name(APP_ID)
        dpi = Gtk.Settings.get_default().props.gtk_xft_dpi
        self.desktop_dpi = dpi if dpi > 0 else 96 * 1024
        provider = Gtk.CssProvider()
        provider.load_from_path(str(Path(__file__).with_name("style.css")))
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), provider,
                                                   Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    def do_activate(self):
        (self.get_active_window() or Window(self)).present()


def main():
    GLib.set_application_name(APP_NAME)
    return Application().run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
