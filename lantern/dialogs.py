from threading import Event, Thread

from .i18n import LANGUAGES, tr
from . import agent, ollama, shell
from .store import UI_SCALES
from .ui import (ACCENTS, Adw, Gdk, Gtk, GLib, Pango, CENTER, column, row, label, icon, button, scroll,
                 clear, truncated)


def fetch_models(address, callback):
    def worker():
        try:
            result = ollama.models(address)
        except Exception as exc:
            GLib.idle_add(callback, {}, ollama.error_text(exc))
        else:
            GLib.idle_add(callback, result, "")

    Thread(target=worker, daemon=True).start()


def model_row(name, data, selected, action):
    line = row(10)
    line.append(icon("logo", 26))
    details = data.get("details")
    meta = []
    if isinstance(details, dict):
        meta = [str(details[key]) for key in ("parameter_size", "quantization_level")
                if details.get(key)]
    if ollama.supports_tools(data):
        meta.insert(0, tr("Агент"))
    size = data.get("size")
    if ollama.is_cloud(data):
        meta.insert(0, tr("Облако"))
    elif isinstance(size, (int, float)) and size > 0:
        meta.append(tr("{:.1f} ГБ").format(size / 1e9))
    text = column(2)
    text.append(truncated(name, "heading"))
    if meta:
        text.append(truncated("  ·  ".join(meta), "dim-label", "caption"))
    line.append(text)
    if selected:
        line.append(icon("object-select"))
    b = Gtk.Button(child=line, css_classes=["flat", "model-row"], tooltip_text=name)
    b.connect("clicked", lambda _: action(name))
    return b


def model_popup(window):
    popover = Gtk.Popover()
    box = column(5, width_request=292)
    heading = row(6)
    heading.append(truncated(tr("Модели Ollama"), "heading"))
    heading.append(button("view-refresh", tr("Обновить список"), window.refresh))
    box.append(heading)
    search = Gtk.SearchEntry(placeholder_text=tr("Найти модель"))
    box.append(search)
    listing = column(2)
    box.append(scroll(listing, max_content_height=330, propagate_natural_height=True))
    box.append(Gtk.Separator())

    def choose(name):
        popover.popdown()
        window.select_model(name)

    def fill(*_):
        clear(listing)
        query = search.get_text().casefold()
        for name, info in window.models.items():
            if query in name.casefold():
                listing.append(model_row(name, info, window.model == name, choose))
        if not listing.get_first_child():
            text = tr("Ничего не найдено") if query else tr(window.status)
            listing.append(label(text, "dim-label", wrap=True, max_width_chars=32,
                                 margin_top=10, margin_bottom=10))

    def manage(_):
        popover.popdown()
        servers(window)

    manage_button = Gtk.Button(label=tr("Серверы Ollama…"), css_classes=["flat"])
    manage_button.connect("clicked", manage)
    box.append(manage_button)
    search.connect("search-changed", fill)
    popover.connect("show", lambda *_: (search.set_text(""), fill()))
    popover.set_child(box)
    return popover, fill


def dialog_body(dialog):
    view = Adw.ToolbarView()
    header = Adw.HeaderBar()
    view.add_top_bar(header)
    body = column(16, margin_start=20, margin_end=20, margin_bottom=20, margin_top=10)
    view.set_content(scroll(body))
    dialog.set_child(view)
    return body, header


def choose_folder(window, title, callback):
    def selected(chooser, result):
        try:
            path = chooser.select_folder_finish(result).get_path()
        except GLib.Error:
            return
        if window.closing:
            return
        if path:
            callback(path)
        else:
            window.toast(tr("Выберите локальную папку."))

    Gtk.FileDialog(title=title, accept_label=tr("Выбрать")).select_folder(window, None, selected)


class AgentMenu(Gtk.Popover):
    GROUPS = (
        ("terminal", "Команды Bash", {"run_command"}),
        ("folder", "Просмотр папок", {"list_directory"}),
        ("document-open", "Чтение файлов", {"read_file"}),
        ("document-new", "Создание файлов", {"create_file"}),
        ("document-edit", "Правка файлов", {"replace_text", "edit_file"}),
        ("edit-delete", "Удаление файлов", {"delete_file"}),
    )

    def __init__(self, window):
        super().__init__()
        self.window = window
        self.checks = {}
        self.syncing = False
        box = column(3, width_request=254)
        box.append(label(tr("Инструменты агента"), "heading", margin_start=10, margin_top=6, margin_bottom=4))
        line = row(10)
        line.append(icon("folder"))
        self.folder_name = truncated("")
        line.append(self.folder_name)
        line.append(icon("pan-end"))
        folder = Gtk.Button(child=line, css_classes=["flat", "tool-folder"], tooltip_text=tr("Рабочая папка"))
        folder.connect("clicked", lambda _: self.pick_folder())
        box.append(folder)
        line = row(10)
        line.append(icon("drive-harddisk"))
        line.append(label(tr("Всё хранилище"), hexpand=True))
        self.storage_mark = icon("object-select")
        line.append(self.storage_mark)
        self.storage_button = Gtk.Button(child=line, css_classes=["flat", "tool-folder"])
        self.storage_button.connect("clicked", self.choose_storage)
        box.append(self.storage_button)
        box.append(Gtk.Separator(margin_top=3, margin_bottom=3))
        for image, text, names in self.GROUPS:
            line = row(10, margin_start=8)
            line.append(icon(image))
            line.append(label(tr(text)))
            check = Gtk.CheckButton(child=line, css_classes=["tool-choice"])
            if "run_command" in names:
                check.set_tooltip_text(tr("Команда получит права вашего пользователя за пределами рабочей папки."))
            elif "list_directory" in names:
                check.set_tooltip_text(tr("В список входят имена скрытых файлов и папок."))
            elif "read_file" in names:
                check.set_tooltip_text(tr("Модель может получить содержимое скрытых файлов, включая .env."))
            check.connect("toggled", self.toggle, names)
            self.checks[image] = check
            box.append(check)
        self.footer = column(4)
        self.footer.append(Gtk.Separator(margin_top=3))
        self.footer.append(label(tr("Запрашивать разрешение"), "caption", "heading",
                                 margin_start=10, margin_top=5))
        self.confirmation = Gtk.DropDown.new_from_strings([tr(s) for s in agent.CONFIRMATIONS.values()])
        self.confirmation.connect("notify::selected", self.change_confirmation)
        self.footer.append(self.confirmation)
        off = Gtk.Button(label=tr("Отключить агента"), css_classes=["flat"])
        off.connect("clicked", self.disable)
        self.footer.append(off)
        box.append(self.footer)
        self.set_child(scroll(box, max_content_height=470, propagate_natural_height=True,
                              propagate_natural_width=True))
        self.connect("show", self.refresh)

    def refresh(self, *_):
        workspace = self.window.agent_settings
        self.syncing = True
        full = bool(workspace and workspace.full_access)
        self.storage_mark.set_visible(full)
        self.storage_button.set_sensitive(not full)
        self.folder_name.set_text(workspace.name if workspace and not full else tr("Выбрать папку…"))
        for image, _, names in self.GROUPS:
            self.checks[image].set_active(bool(workspace and names <= workspace.enabled))
        mode = workspace.confirmation if workspace else "always"
        self.confirmation.set_selected(list(agent.CONFIRMATIONS).index(mode))
        self.footer.set_visible(bool(workspace))
        self.syncing = False

    def change_confirmation(self, dropdown, *_):
        if self.syncing or self.window.busy or not self.window.agent_settings:
            return
        index = dropdown.get_selected()
        if index < len(agent.CONFIRMATIONS):
            self.window.agent_settings.confirmation = list(agent.CONFIRMATIONS)[index]
            self.window.composer.update()

    def pick_folder(self, tools=None):
        window = self.window
        window.composer.agent_button.popdown()
        chat, model = window.chat, window.model
        if tools is None:
            tools = window.agent_settings.enabled if window.agent_settings else agent.DEFAULT_TOOLS

        def selected(path):
            if window.chat is chat and window.model == model and not window.closing:
                window.set_workspace(path, enabled=tools)

        choose_folder(window, tr("Рабочая папка агента"), selected)

    def choose_storage(self, *_):
        window = self.window
        window.composer.agent_button.popdown()
        chat, model = window.chat, window.model
        tools = window.agent_settings.enabled if window.agent_settings else agent.DEFAULT_TOOLS
        dialog = Adw.AlertDialog(
            heading=tr("Открыть доступ ко всему хранилищу?"),
            body=tr("Выбранные инструменты будут работать со всеми файлами, доступными вашему пользователю. "
                    "Модель может получить личные данные и изменить файлы. "
                    "Для каждого действия снова потребуется подтверждение.")
                 + f"\n\n{model} · {window.server}", body_use_markup=False)
        dialog.add_response("cancel", tr("Отмена"))
        dialog.add_response("allow", tr("Разрешить"))
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        dialog.set_response_appearance("allow", Adw.ResponseAppearance.DESTRUCTIVE)

        def response(_, choice):
            if choice == "allow" and not window.closing and window.chat is chat and window.model == model:
                window.set_workspace("/", full_access=True, enabled=tools)

        dialog.connect("response", response)
        dialog.present(window)

    def toggle(self, check, names):
        if self.syncing or self.window.busy:
            return
        workspace = self.window.agent_settings
        if not workspace:
            self.pick_folder(names)
            return
        if check.get_active():
            workspace.enabled |= names
        else:
            workspace.enabled -= names
        self.window.composer.update()

    def disable(self, _):
        self.popdown()
        self.window.set_workspace(None)
        self.window.composer.text.grab_focus()


def load_shells(ready):
    # flatpak-spawn talks to the host over D-Bus. Keep it off the GTK thread.
    def worker():
        GLib.idle_add(ready, shell.available_shells())

    Thread(target=worker, daemon=True).start()


class TerminalTabs(Gtk.Box):
    def __init__(self, window):
        super().__init__(css_classes=["terminal-pane"])
        self.window = window
        self.handle = Gtk.Box(hexpand=False, css_classes=["terminal-handle"])
        self.handle.set_cursor_from_name("col-resize")
        self.handle.append(Gtk.Box(valign=CENTER, halign=CENTER, hexpand=True, can_target=False))
        self.append(self.handle)
        # Track the pointer relative to the stationary window, not the moving handle.
        self.drag = Gtk.GestureDrag(button=1)
        self.drag.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        self.drag.connect("drag-begin", self.drag_begin)
        self.drag.connect("drag-update", self.drag_update)
        self.drag.connect("drag-end", self.drag_end)
        window.add_controller(self.drag)
        reset = Gtk.GestureClick(button=1)
        reset.connect("pressed", self.reset_width)
        self.handle.add_controller(reset)
        toolbar = Adw.ToolbarView(hexpand=True)
        self.append(toolbar)
        self.view = Adw.TabView()
        self.view.connect("close-page", self.close_tab)
        self.view.connect("notify::selected-page", self.selected)
        toolbar.set_content(self.view)
        header = Adw.HeaderBar()
        self.hide_button = button("go-next", "", window.toggle_terminal)
        header.pack_start(self.hide_button)
        self.folder_name = truncated("", "heading")
        self.folder_name.set_max_width_chars(24)
        self.folder = Gtk.Button(child=self.folder_name, css_classes=["flat"])
        self.folder.connect("clicked", lambda _: window.choose_terminal_folder())
        header.set_title_widget(self.folder)
        self.clear = button("edit-clear-all", "", lambda: self.current.clear_output())
        header.pack_end(self.clear)
        toolbar.add_top_bar(header)
        self.plus = button("list-add", "", lambda: self.add(self.current.workspace))
        self.shell_menu = Gtk.Popover(has_arrow=False)
        self.shell_menu.connect("show", self.show_shells)
        picker = Gtk.PopoverBin(child=self.plus, popover=self.shell_menu, handle_input=True)
        toolbar.add_top_bar(Adw.TabBar(view=self.view, autohide=False, end_action_widget=picker))
        self.update_language()

    def drag_begin(self, gesture, x, y):
        self.drag_width = None
        if self.window.pick(x, y, Gtk.PickFlags.DEFAULT) != self.handle:
            gesture.set_state(Gtk.EventSequenceState.DENIED)
            return
        self.start_width = self.get_width()

    def drag_update(self, gesture, dx, dy):
        if self.drag_width is None and abs(dx) < 3:
            return
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        self.drag_width = self.window.resize_terminal(self.start_width - dx)

    def drag_end(self, *_):
        if self.drag_width is not None and not self.window.closing:
            self.window.store.preferences(terminal_width=self.drag_width)

    def reset_width(self, gesture, presses, x, y):
        if presses == 2:
            self.window.set_terminal_width(None)
            self.window.store.preferences(terminal_width=None)

    def show_shells(self, menu):
        box = column(2, width_request=190)
        box.append(label(tr("Новая вкладка"), "heading", "caption", "dim-label", margin_start=10, margin_top=4))
        spinner = Adw.Spinner(height_request=24)
        box.append(spinner)
        menu.set_child(box)

        def choose(button, name):
            button.get_ancestor(Gtk.Popover).popdown()
            self.add(self.current.workspace, shell_name=name)

        def ready(names):
            box.remove(spinner)
            if not names:
                box.append(label(tr("Оболочки не найдены"), "dim-label"))
            for name in names:
                line = row(10)
                line.append(icon("terminal"))
                line.append(label(name, hexpand=True))
                if name == self.window.store.settings["default_shell"]:
                    line.append(icon("object-select"))
                item = Gtk.Button(child=line, css_classes=["flat"])
                item.connect("clicked", choose, name)
                box.append(item)

        load_shells(ready)

    @property
    def current(self):
        page = self.view.get_selected_page()
        return page.get_child() if page else None

    def pages(self):
        return [self.view.get_nth_page(i) for i in range(self.view.get_n_pages())]

    def add(self, workspace, tab=None, *, shell_name=None):
        name = "Bash" if tab else shell_name or self.window.store.settings["default_shell"]
        terminal = Terminal(self, workspace, tab, name)
        page = self.view.append(terminal)
        terminal.page = page
        terminal.update_language()
        if not tab:
            self.view.set_selected_page(page)
            terminal.entry.grab_focus()
        return terminal

    def selected(self, *_):
        terminal = self.current
        if not terminal:
            self.window.pane.set_show_sidebar(False)
            return
        self.folder_name.set_text(terminal.workspace.name)
        self.folder.set_tooltip_text(tr("Сменить папку") + "\n" + str(terminal.workspace.host_root))
        self.clear.set_sensitive(not terminal.running)

    def update_language(self):
        self.handle.set_tooltip_text(tr("Перетащите для изменения ширины. Двойной щелчок — сброс."))
        self.hide_button.set_tooltip_text(tr("Скрыть терминал (Ctrl+`)"))
        self.clear.set_tooltip_text(tr("Очистить терминал"))
        self.plus.set_tooltip_text(tr("Новая вкладка. Правый щелчок — выбрать оболочку."))
        for page in self.pages():
            page.get_child().update_language()
        if self.current:
            self.selected()

    def close_tab(self, view, page):
        terminal = page.get_child()

        def finish(close):
            if close:
                focus = self.window.get_focus()
                if focus and focus.is_ancestor(terminal):
                    self.window.set_focus(None)
                terminal.stop()
            view.close_page_finish(page, close)

        if terminal.running:
            dialog = Adw.AlertDialog(heading=tr("Остановить процесс и закрыть вкладку?"))
            dialog.add_response("cancel", tr("Отмена"))
            dialog.add_response("close", tr("Остановить"))
            dialog.set_response_appearance("close", Adw.ResponseAppearance.DESTRUCTIVE)
            dialog.connect("response", lambda _, choice: finish(choice == "close"))
            dialog.present(self.window)
        else:
            finish(True)
        return True

    def agent_event(self, event):
        tab = event.tab
        if tab.id not in tab.session.tabs:
            return
        terminal = next((p.get_child() for p in self.pages() if p.get_child().tab is tab), None)
        if not terminal and (event.created or event.command is not None):
            terminal = self.add(tab.session.workspace, tab)
        if event.command is not None:
            # Only reveal the target when opening a hidden panel. The page
            # being viewed never determines where a command runs.
            if not self.window.pane.get_show_sidebar():
                self.view.set_selected_page(terminal.page)
                self.window.pane.set_show_sidebar(True)
            prompt = f"[{tr('Агент')} · {terminal.workspace.name}] $ {event.command}"
            terminal.begin(tab, prompt)
        elif terminal and not event.created:
            terminal.display(tab, event.output, event.done)


class Terminal(Gtk.Box):
    """A tab owns its transcript, input history, draft and stop button."""

    def __init__(self, tabs, workspace, tab, shell_name):
        super().__init__()
        self.tabs = tabs
        self.tab = tab
        self.shell_name = shell_name
        self.page = None
        self.workspace = workspace
        self.cancel = None
        self.history = ""
        self.running = {}
        self.commands = []
        self.pos = 0
        self.draft = ""
        body = column(2, margin_start=14, margin_end=12, margin_bottom=10, margin_top=8)
        self.output = label("", "monospace", "console-output", wrap=True, selectable=True,
                            wrap_mode=Pango.WrapMode.WORD_CHAR, visible=False)
        body.append(self.output)
        self.console = scroll(body, vexpand=True, hexpand=True)
        self.console.get_vadjustment().connect("changed", lambda _: GLib.idle_add(self.bottom))
        self.click = Gtk.GestureClick(button=1)
        self.click.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        self.click.connect("pressed", self.focus_prompt)
        self.console.add_controller(self.click)
        self.append(self.console)
        controls = row(8)
        self.prompt = label("$", "monospace")
        controls.append(self.prompt)
        self.entry = Gtk.Entry(hexpand=True, css_classes=["monospace"])
        self.action = button("media-playback-start", "", self.submit, "flat", "compact")
        self.entry.connect("activate", lambda _: self.submit())
        keys = Gtk.EventControllerKey()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self.history_key)
        self.entry.add_controller(keys)
        controls.append(self.entry)
        controls.append(self.action)
        body.append(controls)

    def update_language(self):
        title = f"{tr('Агент')} #{self.tab.id}" if self.tab else f"{self.shell_name} · {self.workspace.name}"
        self.page.set_title(title)
        details = tr("{} · система").format(self.shell_name) + "\n" + str(self.workspace.host_root)
        self.page.set_tooltip(GLib.markup_escape_text(details))
        self.entry.set_tooltip_text(details)
        self.action.set_tooltip_text(tr("Остановить") if self.running else tr("Выполнить"))

    def use_workspace(self, workspace, *, automatic=False):
        if self.workspace.key == workspace.key:
            return
        if self.tab or self.running:
            self.tabs.add(workspace)
            return
        # A draft belongs to the folder where it was typed.
        if automatic and self.entry.get_text():
            return
        self.workspace = workspace
        self.update_language()
        self.commands.clear()
        self.pos = 0
        self.draft = ""
        self.entry.set_text("")
        self.history += f"\n── {workspace.name} ──\n"
        self.refresh_output()

    def refresh_output(self):
        live = "\n".join(prompt + text for prompt, text in self.running.values())
        self.output.set_text((self.history + live).rstrip("\n"))
        self.output.set_visible(bool(self.history or live))
        busy = bool(self.running)
        if busy and self.entry.get_sensitive() and self is self.tabs.current:
            focus = self.tabs.window.get_focus()
            if focus and focus.is_ancestor(self.entry):
                self.action.grab_focus()
        self.page.set_loading(busy)
        self.action.set_icon_name("media-playback-stop-symbolic" if busy else "media-playback-start-symbolic")
        self.action.set_tooltip_text(tr("Остановить") if busy else tr("Выполнить"))
        self.prompt.set_visible(not busy)
        self.entry.set_sensitive(not busy)
        if self is self.tabs.current:
            self.tabs.selected()

    def begin(self, token, prompt):
        self.running[token] = (prompt + "\n", "")
        self.refresh_output()

    def display(self, token, text, done=False):
        if token not in self.running:
            return
        prompt, _ = self.running[token]
        if done:
            del self.running[token]
            self.history = (self.history + prompt + (text + "\n" if text else ""))[-100000:]
        else:
            self.running[token] = (prompt, text)
        self.refresh_output()

    def focus_prompt(self, gesture, presses, x, y):
        # A selectable label takes focus and consumes the release. Let its press
        # handler finish first, without claiming the gesture used to select text.
        def focus():
            if self.get_mapped() and not self.running:
                self.entry.grab_focus_without_selecting()

        if presses == 1 and not self.running:
            GLib.idle_add(focus)

    def history_key(self, _, key, code, mods):
        if key not in (Gdk.KEY_Up, Gdk.KEY_Down) or not self.commands:
            return False
        if self.pos == len(self.commands):
            self.draft = self.entry.get_text()
        delta = -1 if key == Gdk.KEY_Up else 1
        self.pos = min(len(self.commands), max(0, self.pos + delta))
        self.entry.set_text(self.draft if self.pos == len(self.commands) else self.commands[self.pos])
        self.entry.set_position(-1)
        return True

    def clear_output(self):
        if self.tab:
            with self.tab.session.lock:
                if self.tab.done.is_set():
                    self.tab.result = {k: v for k, v in self.tab.result.items() if k != "output"}
        self.history = ""
        self.output.set_text("")
        self.output.set_visible(False)
        self.entry.grab_focus()

    def bottom(self):
        adj = self.console.get_vadjustment()
        adj.set_value(max(0, adj.get_upper() - adj.get_page_size()))

    def stop(self):
        if self.tab:
            self.tab.session.close(self.tab)
        if self.cancel:
            self.cancel.set()
            self.cancel = None

    def submit(self):
        if self.cancel:
            self.cancel.set()
            return
        if self.tab and self.tab in self.running:
            self.tab.cancel.set()
            return
        command = self.entry.get_text()
        if not command.strip():
            return
        if self.tab:
            with self.tab.session.lock:
                if not self.tab.done.is_set():
                    return
                self.tab.manual = True
        self.cancel = Event()
        token = self.cancel
        self.commands = (self.commands + [command])[-100:]
        self.pos = len(self.commands)
        self.action.grab_focus()
        self.entry.set_text("")
        self.begin(token, f"$ {command}")

        def display(text, done=False):
            if self.cancel is not token:
                return
            self.display(token, text, done)
            if done:
                self.cancel = None
                if self.tab:
                    with self.tab.session.lock:
                        self.tab.manual = False
                if self.action.has_focus():
                    self.entry.grab_focus()

        def worker():
            try:
                result = shell.run(self.workspace, command, token,
                                   lambda text: GLib.idle_add(display, text), shell_name=self.shell_name)
                text = shell.transcript(result)
            except (ValueError, OSError) as exc:
                text = tr(str(exc))
            GLib.idle_add(display, text, True)

        Thread(target=worker, daemon=True).start()


def servers(window):
    dialog = Adw.Dialog(title=tr("Серверы Ollama"), content_width=470, content_height=530)
    body, _ = dialog_body(dialog)
    group = Adw.PreferencesGroup(title=tr("Подключение"))
    address = Adw.EntryRow(title=tr("Адрес сервера"), text=window.server)
    group.add(address)
    body.append(group)
    saved = column(2)
    menu = Gtk.Popover(child=saved)
    switch = Gtk.MenuButton(icon_name="pan-down-symbolic", popover=menu, valign=CENTER,
                            css_classes=["flat"], tooltip_text=tr("Сохранённые адреса"))
    address.add_suffix(switch)
    line = row(10)
    check = Gtk.Button(label=tr("Проверить"), css_classes=["suggested-action"], valign=CENTER)
    spinner = Gtk.Spinner()
    status = label("", "dim-label", "caption", wrap=True, hexpand=True,
                   wrap_mode=Pango.WrapMode.WORD_CHAR)
    line.append(check)
    line.append(spinner)
    line.append(status)
    body.append(line)
    body.append(label(tr("Выберите модель"), "heading"))
    listing = column(3)
    body.append(listing)
    revision = 0

    def reset(*_):
        nonlocal revision
        revision += 1
        clear(listing)
        check.set_sensitive(True)
        spinner.stop()
        status.set_label(tr("Проверьте адрес, чтобы увидеть доступные модели."))

    def show_results(server, data, error):
        spinner.stop()
        check.set_sensitive(True)
        unavailable = error or "На сервере нет моделей. Установите их в Ollama."
        status.set_label(tr("Доступно моделей: {}").format(len(data)) if data else tr(unavailable))

        def choose(model):
            dialog.close()
            window.connect_server(server, data, model)

        for name, info in data.items():
            selected = server == window.server and name == window.model
            listing.append(model_row(name, info, selected, choose))
        if not data and server in known and server != window.server:
            history = Gtk.Button(label=tr("Открыть сохранённые чаты"), css_classes=["pill"],
                                 halign=CENTER, margin_top=16)

            def offline(_):
                dialog.close()
                window.connect_server(server, {}, known[server], unavailable)

            history.connect("clicked", offline)
            listing.append(history)

    def verify(*_):
        reset()
        try:
            server = ollama.normalize(address.get_text())
        except ValueError as exc:
            status.set_label(tr(str(exc)))
            return
        ticket = revision
        spinner.start()
        check.set_sensitive(False)
        status.set_label(tr("Загрузка моделей…"))

        def ready(data, error):
            if ticket == revision:
                show_results(server, data, error)

        fetch_models(server, ready)

    def pick(_, value):
        menu.popdown()
        address.set_text(value)
        verify()

    known = window.store.settings["models"]
    switch.set_visible(bool(known))
    for server in known:
        item = Gtk.Button(child=truncated(server), css_classes=["flat"])
        item.connect("clicked", pick, server)
        saved.append(item)
    address.connect("changed", reset)
    address.connect("entry-activated", verify)
    check.connect("clicked", verify)
    if window.models:
        show_results(window.server, window.models, "")
    else:
        verify()
    dialog.present(window)


def accent_picker(window):
    box = column(10, css_classes=["accent-picker"])
    heading = row(8)
    heading.append(label(tr("Акцентный цвет"), wrap=True, hexpand=True))
    current = label(tr(ACCENTS[window.accent]), "dim-label")
    heading.append(current)
    box.append(heading)
    palette = row(2, homogeneous=True)
    box.append(palette)

    def preview(swatch, name):
        if swatch.get_active():
            current.set_text(tr(ACCENTS[name]))
            window.set_accent(name)

    for name, title in ACCENTS.items():
        swatch = Gtk.ToggleButton(child=icon("object-select"), tooltip_text=tr(title),
                                  halign=CENTER, css_classes=["swatch", "accent-" + name])
        if palette.get_first_child():
            swatch.set_group(palette.get_first_child())
        swatch.set_active(name == window.accent)
        swatch.connect("toggled", preview, name)
        palette.append(swatch)
    return box


def preferences(window):
    dialog = Adw.Dialog(title=tr("Настройки"), content_width=510, content_height=760)
    body, header = dialog_body(dialog)
    save = Gtk.Button(label=tr("Применить"), css_classes=["suggested-action"], valign=CENTER)
    header.pack_end(save)
    settings = window.store.settings
    look = Adw.PreferencesGroup(title=tr("Оформление"))
    languages = list(LANGUAGES)
    language = Adw.ComboRow(title=tr("Язык интерфейса"), use_subtitle=True,
                            model=Gtk.StringList.new(list(LANGUAGES.values())))
    language.set_selected(languages.index(settings["language"]))
    look.add(language)
    scale = Adw.ComboRow(title=tr("Масштаб интерфейса"), use_subtitle=True,
                         model=Gtk.StringList.new([f"{value}%" for value in UI_SCALES]))
    scale.set_selected(UI_SCALES.index(settings["ui_scale"]))
    scale.connect("notify::selected", lambda row, _: window.set_ui_scale(UI_SCALES[row.get_selected()]))
    look.add(scale)
    theme = Adw.ComboRow(title=tr("Тема"), use_subtitle=True, model=Gtk.StringList.new(
        [tr("Как в системе"), tr("Светлая"), tr("Тёмная")]))
    theme.set_selected(settings["theme"])
    look.add(theme)
    look.add(Adw.PreferencesRow(child=accent_picker(window), activatable=False, selectable=False))
    dialog.connect("closed", lambda _: window.set_accent(settings["accent"]))
    dialog.connect("closed", lambda _: window.set_ui_scale(settings["ui_scale"]))
    body.append(look)
    terminal = Adw.PreferencesGroup(title=tr("Терминал"),
                                    description=tr("Для новых вкладок. Агент всегда использует Bash."))
    default_shell = Adw.ComboRow(title=tr("Оболочка по умолчанию"), use_subtitle=True,
                                model=Gtk.StringList.new([settings["default_shell"]]), sensitive=False)
    terminal.add(default_shell)
    body.append(terminal)

    def shells_ready(names):
        if not names:
            terminal.set_description(tr("Оболочки не найдены"))
            return
        current = settings["default_shell"]
        if current not in names:
            names.append(current)
            terminal.set_description(tr("Оболочка {} недоступна. Выберите другую.").format(current))
        default_shell.set_model(Gtk.StringList.new(names))
        default_shell.set_selected(names.index(current))
        default_shell.set_sensitive(True)

    load_shells(shells_ready)
    reasoning = Adw.PreferencesGroup(title=tr("Рассуждения"))
    show = Adw.SwitchRow(title=tr("Показывать рассуждения"), active=settings["show_thinking"])
    reasoning.add(show)
    expand = Adw.ComboRow(title=tr("Состояние по умолчанию"), use_subtitle=True, model=Gtk.StringList.new(
        [tr("Развёрнуты"), tr("Свёрнуты")]))
    expand.set_selected(0 if settings["expand_thinking"] else 1)
    expand.set_sensitive(show.get_active())
    show.connect("notify::active", lambda *_: expand.set_sensitive(show.get_active()))
    reasoning.add(expand)
    body.append(reasoning)
    group = Adw.PreferencesGroup(title=tr("Генерация"), description=tr("Для всех следующих запросов"))
    temp = Adw.SpinRow.new_with_range(0, 2, 0.1)
    temp.set_title(tr("Температура"))
    temp.set_digits(1)
    temp.set_value(settings["temperature"])
    group.add(temp)
    sizes = [0, 2048, 4096, 8192, 16384, 32768, 65536, 131072]
    context = Adw.ComboRow(title=tr("Контекст, токенов"), use_subtitle=True, model=Gtk.StringList.new(
        [tr("Как в Ollama")] + [str(x) for x in sizes[1:]]))
    context.set_selected(sizes.index(settings["context"]))
    group.add(context)
    body.append(group)
    body.append(label(tr("Системная инструкция"), "heading"))
    text = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, css_classes=["system-prompt"],
                        top_margin=12, bottom_margin=12, left_margin=12, right_margin=12)
    text.get_buffer().set_text(settings["system"])
    body.append(scroll(text, min_content_height=120, vexpand=True, css_classes=["card"]))

    def apply(_):
        buf = text.get_buffer()
        code = languages[language.get_selected()]
        changed = code != settings["language"]
        expanded = expand.get_selected() == 0
        display_changed = show.get_active() != settings["show_thinking"] or expanded != settings["expand_thinking"]
        if expanded != settings["expand_thinking"]:
            window.reasoning_states.clear()
        window.store.preferences(theme=theme.get_selected(), accent=window.accent, language=code,
                                 ui_scale=UI_SCALES[scale.get_selected()],
                                 default_shell=default_shell.get_selected_item().get_string(),
                                 show_thinking=show.get_active(), expand_thinking=expanded,
                                 system=buf.get_text(*buf.get_bounds(), False),
                                 temperature=round(temp.get_value(), 2), context=sizes[context.get_selected()])
        window.update_theme()
        dialog.close()
        if changed:
            window.update_language()
        elif display_changed:
            window.render()

    save.connect("clicked", apply)
    dialog.present(window)
