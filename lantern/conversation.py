import threading

from .i18n import tr
from . import agent, attachments, dialogs, ollama, timeline
from .markdown import Markdown, parse_reasoning
from .ui import (ART, CENTER, END, START, Adw, Gdk, Gio, GLib, Gtk, Pango, button, clear, column,
                 copy_button, icon, label, row, scroll, truncated)


PROMPTS = [
    ("bulb", "Объяснить тему", "Объясни простыми словами и приведи пример: ", "violet"),
    ("code", "Написать код", "Напиши код с комментариями для следующей задачи:\n", "blue"),
    ("document-edit", "Улучшить текст", "Отредактируй текст, сохранив смысл и авторский стиль:\n\n", "green"),
    ("compare", "Сравнить варианты", "Сравни варианты в таблице и объясни, когда лучше выбрать каждый:\n", "orange"),
]


def welcome(window):
    box = column(0, valign=CENTER, halign=CENTER, margin_top=18, margin_bottom=24,
                 margin_start=16, margin_end=16)
    art = Gtk.Picture.new_for_filename(str(ART / "welcome.svg"))
    art.add_css_class("brand-art")
    scene = Gtk.Overlay(child=art, halign=CENTER, width_request=280, height_request=162)
    lamp = icon("logo", 134)
    lamp.set_halign(CENTER)
    lamp.set_valign(CENTER)
    scene.add_overlay(lamp)
    box.append(scene)
    online = bool(window.model and window.model in window.models)
    title = tr("С чего начнём?") if online else tr("Добро пожаловать в Lantern")
    box.append(label(title, "welcome-title", halign=CENTER, wrap=True,
                     justify=Gtk.Justification.CENTER, margin_top=8))
    if online:
        grid = Gtk.FlowBox(min_children_per_line=1, max_children_per_line=2, homogeneous=True,
                           row_spacing=10, column_spacing=10, margin_top=28,
                           selection_mode=Gtk.SelectionMode.NONE, css_classes=["prompts"])
        for name, title, prompt, color in PROMPTS:
            line = row(10)
            image = icon(name, 19)
            image.set_css_classes(["prompt-icon", color])
            line.append(image)
            line.append(label(tr(title), "prompt-label", wrap=True))
            b = Gtk.Button(child=line, css_classes=["prompt"])
            b.connect("clicked", lambda _, p=prompt: window.composer.insert(tr(p)))
            grid.append(b)
        box.append(grid)
    else:
        box.append(label(tr(window.status), "dim-label", wrap=True, max_width_chars=42,
                         halign=CENTER, justify=Gtk.Justification.CENTER, margin_top=10,
                         wrap_mode=Pango.WrapMode.WORD_CHAR))
        if window.loading:
            box.append(Gtk.Spinner(spinning=True, margin_top=20))
        else:
            connect = Gtk.Button(label=tr("Настроить подключение"), halign=CENTER,
                                 css_classes=["suggested-action", "pill"], margin_top=22)
            connect.connect("clicked", lambda _: window.show_servers())
            box.append(connect)
    return box, lamp


class Composer(Gtk.Box):
    def __init__(self, window):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8, css_classes=["composer"])
        self.window = window
        self.files = []
        self.attachments = column(3, visible=False)
        self.append(self.attachments)
        self.text = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, css_classes=["input"],
                                 accepts_tab=False, top_margin=4, bottom_margin=4)
        self.buffer = self.text.get_buffer()
        self.input_scroll = scroll(self.text, min_content_height=44, min_content_width=1,
                                   max_content_height=190, propagate_natural_height=True)
        overlay = Gtk.Overlay(child=self.input_scroll)
        self.placeholder = label(tr("Напишите сообщение…"), "placeholder", can_target=False,
                                 ellipsize=Pango.EllipsizeMode.END, valign=START, margin_top=4)
        overlay.add_overlay(self.placeholder)
        self.append(overlay)
        tools = row(6)
        self.attach = button("mail-attachment", tr("Прикрепить файлы"),
                             self.pick_file, "flat", "circular")
        tools.append(self.attach)
        chip = row(6, halign=CENTER)
        chip.append(icon("applications-engineering"))
        self.agent_label = label(tr("Агент"), "heading", max_width_chars=18,
                                 ellipsize=Pango.EllipsizeMode.END)
        chip.append(self.agent_label)
        self.agent_menu = dialogs.AgentMenu(window)
        self.agent_button = Gtk.MenuButton(child=chip, valign=CENTER, popover=self.agent_menu,
                                          always_show_arrow=True, direction=Gtk.ArrowType.UP,
                                          css_classes=["flat", "agent-chip"])
        tools.append(self.agent_button)
        thinking = row(6, halign=CENTER)
        thinking.append(icon("bulb"))
        thinking_label = label("Thinking", "heading")
        thinking.append(thinking_label)
        self.thinking_button = Gtk.ToggleButton(child=thinking, valign=CENTER,
                                                css_classes=["flat", "thinking-chip"])
        self.thinking_button.connect("toggled", self.toggle_thinking)
        tools.append(self.thinking_button)
        self.terminal_button = button("terminal", tr("Открыть терминал (Ctrl+`)"), window.toggle_terminal,
                                      "flat", "circular", "terminal-toggle")
        tools.append(self.terminal_button)
        tools.append(Gtk.Box(hexpand=True))
        hint = label(tr("Shift + Enter  ·  новая строка"), "caption", "dim-label", margin_end=6)
        tools.append(hint)
        self.submit = button("go-up", tr("Отправить (Enter)"), self.send, "suggested-action", "circular", "send")
        tools.append(self.submit)
        toolbar = Adw.BreakpointBin(child=tools, width_request=250, height_request=38)
        labels = (hint, thinking_label, self.agent_label)
        for count, width in enumerate((590, 370, 235), start=1):
            bp = Adw.Breakpoint.new(Adw.BreakpointCondition.parse(f"max-width: {width}sp"))
            for widget in labels[:count]:
                bp.add_setter(widget, "visible", False)
            toolbar.add_breakpoint(bp)
        self.append(toolbar)
        self.context_row = row(10, visible=False, margin_start=6, margin_end=6, margin_bottom=2)
        self.context_label = label("", "caption", "context-label", ellipsize=Pango.EllipsizeMode.END)
        self.context_bar = Gtk.ProgressBar(hexpand=True, valign=CENTER, css_classes=["context-meter"])
        self.context_row.append(self.context_label)
        self.context_row.append(self.context_bar)
        self.append(self.context_row)
        self.buffer.connect("changed", self.update)
        self.text.connect("paste-clipboard", self.paste_clipboard)
        keys = Gtk.EventControllerKey()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self.key_pressed)
        self.text.add_controller(keys)
        self.pending_files = 0

    def enable_drop(self, area):
        self.drop_hint = label(tr("Отпустите, чтобы прикрепить файлы"), "drop-hint",
                               halign=CENTER, valign=CENTER, visible=False, can_target=False,
                               wrap=True, margin_start=16, margin_end=16)
        area.add_overlay(self.drop_hint)
        self.drop_target = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)
        self.drop_target.set_gtypes([Gdk.FileList, Gio.File, Gdk.Texture])
        self.drop_target.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        self.drop_target.connect("enter", self.drag_enter)
        self.drop_target.connect("leave", lambda _: self.drop_hint.set_visible(False))
        self.drop_target.connect("drop", self.drop)
        area.add_controller(self.drop_target)

    def drag_enter(self, *_):
        self.drop_hint.set_visible(True)
        return Gdk.DragAction.COPY

    def drop(self, target, value, x, y):
        self.drop_hint.set_visible(False)
        files = value.get_files() if isinstance(value, Gdk.FileList) else [value]
        self.add_files(files)
        return True

    def paste_clipboard(self, text):
        clipboard = text.get_clipboard()
        formats = clipboard.get_formats()
        gtypes = formats.get_gtypes() or []
        if not (any(t.is_a(Gdk.Texture.__gtype__) for t in gtypes)
                or formats.contain_mime_type("image/png")):
            return  # Keep native text paste, including selection replacement.
        text.stop_emission_by_name("paste-clipboard")
        if len(self.files) + self.pending_files >= attachments.MAX_FILES:
            self.window.toast(tr("К сообщению можно прикрепить до четырёх файлов"))
            return
        self.pending_files += 1
        self.update()
        clipboard.read_texture_async(None, self.image_ready, self.files)

    def image_ready(self, clipboard, result, draft):
        try:
            texture = clipboard.read_texture_finish(result)
        except GLib.Error:
            texture = None
        if self.window.closing or self.window.composer is not self or draft is not self.files:
            return
        self.pending_files -= 1
        if texture:
            self.add_files([texture])
        else:
            self.update()
            self.window.toast(tr("Не удалось вставить изображение из буфера обмена"))

    def key_pressed(self, _, key, code, mods):
        if key in (Gdk.KEY_Return, Gdk.KEY_KP_Enter) and not mods & Gdk.ModifierType.SHIFT_MASK:
            if self.submit.get_sensitive() and not self.window.busy:
                self.send()
            return True
        return False

    def toggle_thinking(self, button):
        mode = self.window.thinking_mode
        if not self.window.busy and mode is not None and mode != button.get_active():
            self.window.store.set_thinking_mode(self.window.server, self.window.model, button.get_active())

    def update(self, buffer=None):
        busy = self.window.busy
        self.placeholder.set_visible(self.buffer.get_char_count() == 0)
        self.submit.set_sensitive(busy or (not self.pending_files and not self.window.pending_workspace
                                  and self.window.model in self.window.models
                                  and bool(self.value().strip() or self.files)))
        self.submit.set_tooltip_text(tr("Остановить") if busy else tr("Отправить (Enter)"))
        self.submit.set_icon_name("media-playback-stop-symbolic" if busy else "go-up-symbolic")
        self.attach.set_sensitive(len(self.files) + self.pending_files < attachments.MAX_FILES)
        info = self.window.models.get(self.window.model, {})
        supported = ollama.supports_tools(info)
        thinking = self.window.thinking_mode
        self.thinking_button.set_active(bool(thinking))
        self.thinking_button.set_sensitive(thinking is not None and not busy)
        self.thinking_button.set_tooltip_text(tr("Включать рассуждения модели для следующих запросов.")
                                              if thinking is not None else tr("Модель не поддерживает Thinking."))
        self.agent_button.set_sensitive(supported and not busy)
        workspace = self.window.agent_settings
        if self.window.pending_workspace:
            self.agent_button.remove_css_class("enabled")
            tip = tr("Проверка доступа…")
            self.agent_label.set_text(tip)
        elif workspace and workspace.enabled:
            self.agent_button.add_css_class("enabled")
            self.agent_label.set_text(workspace.name if workspace.full_access else tr("Агент · ") + workspace.name)
            tip = tr("Рабочая папка: {}\n").format("/" if workspace.full_access else workspace.name)
            tip += tr("Подтверждения: {}\n").format(tr(agent.CONFIRMATIONS[workspace.confirmation]))
            tip += tr("Нажмите, чтобы изменить настройки или отключить агента.")
        else:
            self.agent_button.remove_css_class("enabled")
            self.agent_label.set_text(tr("Агент"))
            if info.get("_checking"):
                tip = tr("Проверяю поддержку инструментов…")
            elif supported:
                tip = tr("Инструменты агента и рабочая папка")
            else:
                tip = tr("Для агентского режима нужна модель с поддержкой инструментов (tools).")
        self.agent_button.set_tooltip_text(tip)
        if buffer is None:
            self.update_context()

    def update_context(self):
        workspace = self.window.workspace
        key = workspace.key if workspace and workspace.enabled else None
        messages = self.window.chat["messages"]
        last = next((msg for msg in reversed(messages) if msg.get("context_usage")
                     and msg.get("model") == self.window.model and msg.get("workspace_key") == key), None)
        self.context_row.set_visible(last is not None)
        if not last:
            return
        usage = last["context_usage"]
        used = usage["prompt"] + usage["reply"]
        limit = last.get("context_limit")
        self.context_bar.set_visible(bool(limit))
        if limit:
            fraction = used / limit
            self.context_bar.set_fraction(min(1, fraction))
            text = tr("Контекст: {} / {} · {}").format(used, limit, f"{fraction:.1%}")
        else:
            text = tr("Контекст: {} ток.").format(used)
        self.context_label.set_text(text)
        tip = tr("Последний запрос по данным Ollama\nВход: {} ток. · Ответ: {} ток.")
        self.context_row.set_tooltip_text(tip.format(usage["prompt"], usage["reply"]))

    def send(self):
        if self.window.busy:
            self.window.stop()
        else:
            self.window.send()

    def value(self):
        return self.buffer.get_text(*self.buffer.get_bounds(), False)

    def insert(self, prompt):
        self.buffer.insert_at_cursor(prompt)
        self.text.grab_focus()

    def set_draft(self, text="", files=None):
        self.pending_files = 0
        self.files = list(files or [])
        self.buffer.set_text(text)
        self.show_files()

    def show_files(self):
        clear(self.attachments)
        self.attachments.set_visible(bool(self.files))
        for file in self.files:
            item = row(6)
            item.append(file_lead(file, "document-open"))
            item.append(file_label(file))
            item.append(button("window-close", tr("Убрать"), lambda f=file: self.remove_file(f),
                               "flat", "compact"))
            self.attachments.append(item)
        self.update()

    def remove_file(self, file):
        self.files.remove(file)
        self.show_files()

    def pick_file(self):
        dlg = Gtk.FileDialog(title=tr("Прикрепить файлы"))
        dlg.open_multiple(self.window, None, self.file_ready, self.files)

    def file_ready(self, dlg, result, draft):
        try:
            files = dlg.open_multiple_finish(result)
        except GLib.Error:
            return
        if draft is self.files:
            self.add_files(list(files))

    def add_files(self, files):
        draft = self.files
        available = max(0, attachments.MAX_FILES - len(draft) - self.pending_files)
        if len(files) > available:
            self.window.toast(tr("К сообщению можно прикрепить до четырёх файлов"))
            files = files[:available]
        if not files:
            return
        self.pending_files += len(files)
        self.update()
        self.text.grab_focus()

        def ready(items, errors):
            # Never attach to a different chat, a sent message or an edited draft.
            if self.window.closing or self.window.composer is not self or draft is not self.files:
                return
            self.pending_files -= len(files)
            draft.extend(items)
            self.show_files()
            for error in errors:
                self.window.toast(error)

        def load():
            items, errors = [], []
            for file in files:
                try:
                    if isinstance(file, Gdk.Texture):
                        items.append(attachments.image_item(tr("Изображение.png"), file))
                    else:
                        items.append(attachments.read_file(file))
                except (ValueError, OSError, GLib.Error) as exc:
                    errors.append(str(exc))
            GLib.idle_add(ready, items, errors)

        threading.Thread(target=load, daemon=True).start()


def file_label(file):
    name = file["name"]
    if "binary" in file:
        name = "Base64 · " + name
    widget = truncated(name, "caption")
    widget.set_tooltip_text(name)
    return widget


def file_lead(file, file_icon="document-open"):
    if "image" in file:
        texture = attachments.preview(file["image"])
        if texture:
            picture = Gtk.Picture.new_for_paintable(texture)
            picture.set_size_request(40, 40)
            picture.set_content_fit(Gtk.ContentFit.CONTAIN)
            picture.set_valign(CENTER)
            picture.add_css_class("attachment-thumb")
            return picture
    return icon("insert-image" if "image" in file else file_icon)


def question(message, edit):
    box = column(6, halign=END, css_classes=["question"], margin_start=36)
    if message.get("workspace_name"):
        folder = row(6)
        full = message["workspace_name"] == "/"
        folder.append(icon("drive-harddisk" if full else "folder"))
        folder.append(truncated(tr("Всё хранилище") if full else message["workspace_name"], "caption", "heading"))
        box.append(folder)
    for file in message.get("files", []):
        item = row(6)
        item.append(file_lead(file, "mail-attachment"))
        item.append(file_label(file))
        box.append(item)
    if message["content"]:
        box.append(label(message["content"], "question-text", wrap=True,
                         wrap_mode=Pango.WrapMode.WORD_CHAR, selectable=True, max_width_chars=60))
    box.prompt_anchor = box.get_last_child() if message["content"] else box.get_first_child()
    tools = row(2, halign=END)
    if edit:
        tools.append(button("document-edit", tr("Изменить запрос"), edit, "flat", "compact"))
    tools.append(copy_button(message["content"]))
    box.append(tools)
    return box


def edit_preview(edits):
    parts = []
    for i, edit in enumerate(edits, 1):
        title = tr("Правка {}").format(i)
        if edit.get("replace_all"):
            title += tr(" · все совпадения")
        elif "occurrence" in edit:
            title += tr(" · совпадение №{}").format(edit["occurrence"])
        old = edit["old"].replace("\n", "\n− ")
        new = edit["new"].replace("\n", "\n+ ")
        parts.append(f"{title}\n− {old}\n+ {new}" if new else f"{title}\n− {old}")
    preview = label("\n\n".join(parts), "monospace", "tool-preview", selectable=True,
                    wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR)
    return scroll(preview, min_content_height=100, max_content_height=320,
                  overlay_scrolling=False, propagate_natural_height=True)


TAB_ACTIONS = {"new": "Новая вкладка", "select": "Переключиться на вкладку",
               "list": "Показать вкладки агента", "read": "Прочитать вывод вкладки",
               "send_keys": "Отправить Ctrl+C", "stop": "Остановить процесс во вкладке"}

TOOL_ICONS = {"create_file": "document-new", "replace_text": "document-edit",
              "edit_file": "document-edit", "delete_file": "edit-delete", "run_command": "terminal",
              "terminal_tab": "terminal", "read_file": "document-open", "list_directory": "folder",
              "ask_user": "dialog-question"}


def clarification_card(job, decide, destination):
    request = job.pending
    box = column(10, css_classes=["tool-card"])
    heading = row(8)
    heading.append(icon("dialog-question"))
    heading.append(label(tr("Вопрос агента"), "heading"))
    box.append(heading)
    box.append(label(request.args["question"], "question-text", wrap=True, selectable=True,
                     wrap_mode=Pango.WrapMode.WORD_CHAR))
    for option in request.args["options"]:
        choice = Gtk.Button(child=label(option, "question-text", wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR))
        choice.connect("clicked", lambda _, value=option: decide(job, request, value))
        box.append(choice)
    line = row(8)
    entry = Gtk.Entry(placeholder_text=tr("Свой ответ…"), text=request.draft, hexpand=True,
                      max_length=4096, width_chars=8)
    line.append(entry)
    send = Gtk.Button(label=tr("Ответить"), css_classes=["suggested-action"])
    line.append(send)
    box.append(line)
    footer = row(8)
    footer.append(label(tr("Ответ получит {}").format(destination), "caption", "dim-label",
                        wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, hexpand=True))
    skip = Gtk.Button(label=tr("Пропустить"), css_classes=["flat"])
    skip.connect("clicked", lambda _: decide(job, request, None))
    footer.append(skip)
    box.append(footer)

    def changed(entry):
        request.draft = entry.get_text()
        send.set_sensitive(bool(request.draft.strip()))

    def submit(_):
        if request.draft.strip():
            decide(job, request, request.draft.strip())

    changed(entry)
    entry.connect("changed", changed)
    entry.connect("activate", submit)
    send.connect("clicked", submit)
    return box


def approval_card(job, decide):
    request = job.pending
    destination = job.body["model"] + " · " + job.chat["server"]
    if job.cloud:
        destination += tr(" · Облако")
    if request.name == "ask_user":
        return clarification_card(job, decide, destination)
    args = request.args
    command = request.name == "run_command"
    control = request.name == "terminal_tab"
    changes = request.name in ("create_file", "replace_text", "edit_file", "delete_file")
    box = column(10, css_classes=["tool-card"])
    heading = row(8)
    heading.append(icon(TOOL_ICONS[request.name]))
    if control:
        title = tr(TAB_ACTIONS[args["action"]]) + "?"
        changes = args["action"] == "send_keys"
    elif command:
        title = (tr("Выполнить команду {}?").format(request.shell_name) if request.shell_name
                 else tr("Выполнить команду?"))
    elif request.name == "edit_file":
        title = tr("Применить правки ({})?").format(len(args["edits"]))
    else:
        title = tr(agent.TOOLS[request.name][0]) + "?"
    heading.append(label(title, "heading", wrap=True))
    box.append(heading)
    location = job.workspace.display_path(args.get("path", "."))
    if command or control:
        location = str(job.workspace.host_root)
        if request.shell_name:
            location += " · " + tr("{} · система").format(request.shell_name)
        if "tab_id" in args:
            location += f" · #{args['tab_id']}"
    if job.workspace.full_access:
        box.append(label(tr("Всё хранилище"), "caption", "heading"))
    box.append(label(location, "monospace", selectable=True,
                     wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR))
    if command:
        box.append(label(tr("Команда получит права вашего пользователя за пределами рабочей папки."),
                         "caption", wrap=True))
        preview = label(args["command"], "monospace", "tool-preview", selectable=True, yalign=0,
                        wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR)
        box.append(scroll(preview, min_content_height=80, max_content_height=320,
                          overlay_scrolling=False, propagate_natural_height=True))
    elif request.name == "edit_file":
        box.append(edit_preview(args["edits"]))
    for key, title in (("content", tr("Содержимое")), ("old", tr("Найти")), ("new", tr("Заменить на"))):
        if key in args:
            box.append(label(title, "caption", "heading"))
            preview = label(args[key] or tr("〈пусто〉"), "monospace", "tool-preview", selectable=True,
                            wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR)
            height = min(160, 42 + args[key].count("\n") * 22)
            box.append(scroll(preview, min_content_height=height, max_content_height=180,
                              overlay_scrolling=False, propagate_natural_height=True))
    data = {"read_file": tr("содержимое файла"), "list_directory": tr("список имён"),
            "run_command": tr("результат команды"),
            "terminal_tab": tr("список вкладок") if args.get("action") == "list" else tr("вывод команды агента")
            }.get(request.name, tr("результат операции"))
    notice = tr("Модель получит {}: {}").format(data, destination)
    buttons = (tr("Отклонить"), tr("Выполнить") if command else tr("Разрешить"))
    box.append(label(notice, "dim-label", "caption", wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR))
    actions = row(8, halign=END)
    for allowed, text in zip((False, True), buttons):
        b = Gtk.Button(label=text)
        if allowed:
            b.add_css_class("destructive-action" if changes else "suggested-action")
        b.connect("clicked", lambda _, value=allowed: decide(job, request, value))
        actions.append(b)
    box.append(actions)
    return box


def action_summary(entry):
    """Localize the status and the single expandable detail at display time."""
    status = entry["status"]
    if "reason" in entry:
        return tr("Ошибка"), tr(entry["reason"]).format(*entry["details"])
    if status.startswith("Ошибка: "):
        return tr("Ошибка"), tr(status.removeprefix("Ошибка: "))
    if status.startswith("Выполнено замен: "):  # Earlier chats included the count in the status.
        return tr("Выполнено"), tr("Выполнено замен: ") + status.removeprefix("Выполнено замен: ")
    status = tr(status)
    if "command" in entry:
        return status, entry["command"]
    if "location" in entry:
        return status, entry["location"]
    for key, text in (("bytes", "Размер: {} Б"), ("item_count", "Показано элементов: {}"),
                      ("replacements", "Количество замен: {}"), ("tab_count", "Вкладок: {}")):
        if key in entry:
            return status, tr(text).format(entry[key])
    if entry["name"] == "terminal_tab" and entry.get("shell"):
        return status, tr("Оболочка: {}").format(entry["shell"])
    return status, None  # Older records may have no detail.


def tool_title(entry):
    if "reason" in entry:
        return entry["name"]
    if entry["name"] in agent.SHELL_TOOLS:
        if "action" in entry:
            title = tr(TAB_ACTIONS[entry["action"]])
        else:
            # Commands saved before per-tab shell selection always ran in Bash.
            title = tr("Команда {}").format(entry.get("shell", "Bash"))
        if entry.get("tab_id"):
            title += f" · #{entry['tab_id']}"
        return title
    return f"{tr(agent.TOOLS[entry['name']][0])} · {entry['path']}"


def remember_expansion(widget, states, key, default=False):
    def remember(widget, _):
        states[key] = widget.get_expanded()

    widget.set_expanded(states.get(key, default))
    widget.connect("notify::expanded", remember)


def tool_row(entry, states, index):
    line = row(9)
    status, detail = action_summary(entry)
    failed = entry["status"].startswith("Ошибка")
    image = icon("dialog-warning" if failed else TOOL_ICONS[entry["name"]])
    image.add_css_class("error" if failed else "accent")
    line.append(image)
    line.append(label(f"{tool_title(entry)} — {status}", "tool-text", wrap=True,
                      wrap_mode=Pango.WrapMode.WORD_CHAR, hexpand=True, selectable=detail is None))
    if detail is None:
        return line
    value = label(detail, "tool-detail", wrap=True, selectable=True, wrap_mode=Pango.WrapMode.WORD_CHAR)
    if "command" in entry or "location" in entry:
        value.add_css_class("monospace")
    if "command" in entry and (len(detail) > 400 or detail.count("\n") >= 6):
        value = scroll(value, max_content_height=180, propagate_natural_height=True)
    expander = Gtk.Expander(label_widget=line, child=value, css_classes=["tool-action"])
    remember_expansion(expander, states, ("action", index))
    return expander


class ThinkingText(Markdown):
    def __init__(self, active):
        super().__init__(streaming=active, parser=parse_reasoning)
        self.add_css_class("thinking-text")
        self.source = ""

    def update(self, text):
        if text == self.source:
            return
        self.source = text
        super().update(text.strip("\r\n"))


class Answer(Gtk.Box):
    def __init__(self, message, active, retry, *, show_thinking=True, expand_thinking=True, states=None):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        head = row(9)
        self.lamp = Gtk.Overlay(child=icon("logo", 30), valign=CENTER)
        if active:
            self.lamp.add_overlay(Gtk.Box(css_classes=["lamp-glow"], can_target=False))
        head.append(self.lamp)
        head.append(truncated(message["model"], "heading"))
        self.append(head)
        self.active = active
        self.show_thinking = show_thinking
        self.expand_thinking = expand_thinking
        self.states = states if states is not None else {}
        self.flow = column(12)
        self.append(self.flow)
        self.rendered = 0
        self.last_kind = None
        if "steps" not in message:
            # Ordinary replies and chats saved before event ordering was recorded.
            if message.get("actions"):
                actions = column(6, css_classes=["tool-log"])
                for index, entry in enumerate(message["actions"]):
                    actions.append(tool_row(entry, self.states, index))
                self.flow.append(actions)
            if self.show_thinking:
                self.add_thinking()
            self.body = Markdown()
            self.flow.append(self.body)
        self.wait = row(8)
        if active:
            self.wait.append(Adw.Spinner(width_request=18, height_request=18, valign=CENTER))
        self.state = label(tr("Готовлю ответ…"), "dim-label", wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR)
        self.wait.append(self.state)
        self.wait.set_visible(active)
        self.append(self.wait)
        self.update(message)
        if active:
            return
        if message.get("error"):
            self.append(label(tr(message["error"]), "error", wrap=True, selectable=True,
                              wrap_mode=Pango.WrapMode.WORD_CHAR))
        actions = row(4)
        if message["content"]:
            actions.append(copy_button(message["content"]))
        if retry:
            actions.append(button("view-refresh", tr("Сгенерировать заново"), retry, "flat", "compact"))
        info = message.get("stats", "")
        info = info.replace("ток./с", tr("ток./с")).replace("ток.", tr("ток."))
        if message.get("stopped"):
            info = tr("Генерация остановлена")
        actions.append(label(info, "caption", "dim-label", margin_start=6))
        self.append(actions)

    def add_thinking(self):
        self.thinking = ThinkingText(self.active)
        self.disclosure = Gtk.Expander(label=tr("Рассуждения"), child=self.thinking)
        remember_expansion(self.disclosure, self.states, ("thinking", self.rendered), self.expand_thinking)
        self.flow.append(self.disclosure)

    def show_tool(self, entry):
        self.wait.set_visible(True)
        self.state.set_text(tool_title(entry) + "…")
        self.state.add_css_class("tool-text")

    def update_steps(self, message):
        # Only the last text span can grow. Keep earlier widgets and open expanders mounted.
        steps = message["steps"]
        start = self.rendered - 1 if self.last_kind in ("thinking", "content") else self.rendered
        for i in range(start, len(steps)):
            step = steps[i]
            kind = step["kind"]
            if kind == "content":
                if i == self.rendered:
                    self.body = Markdown()
                    self.flow.append(self.body)
                self.body.update(timeline.text_for(message, step))
            elif kind == "thinking" and self.show_thinking:
                if i == self.rendered:
                    self.add_thinking()
                self.thinking.update(timeline.text_for(message, step))
            elif kind == "action":
                if self.last_kind != "action":
                    self.actions = column(6, css_classes=["tool-log"])
                    self.flow.append(self.actions)
                index = step["index"]
                self.actions.append(tool_row(message["actions"][index], self.states, index))
            elif kind == "question":
                if self.active and "answer" not in step:
                    break  # The interactive card shows the question until it is answered.
                line = row(9)
                line.append(icon("dialog-question"))
                line.append(label(step["question"], "question-text", wrap=True, selectable=True,
                                  wrap_mode=Pango.WrapMode.WORD_CHAR))
                self.flow.append(line)
                if step.get("answer"):
                    self.flow.append(question({"content": step["answer"]}, None))
                elif "answer" in step:
                    self.flow.append(label(tr("Вопрос пропущен"), "dim-label", halign=END))
            self.rendered = i + 1
            self.last_kind = kind
        self.flow.set_visible(self.flow.get_first_child() is not None)
        self.wait.set_visible(self.active and (self.last_kind != "content" or steps[-1].get("progress", False)))
        self.state.remove_css_class("tool-text")
        thinking = self.show_thinking and self.last_kind == "thinking"
        self.state.set_text(tr("Размышляю…") if thinking else tr("Готовлю ответ…"))

    def update(self, message):
        if "steps" in message:
            self.update_steps(message)
            return
        if self.show_thinking:
            thinking = message.get("thinking")
            self.disclosure.set_visible(bool(thinking))
            if thinking:
                self.thinking.update(thinking)
                self.state.set_text(tr("Размышляю…"))
        text = message["content"]
        self.body.set_visible(bool(text))
        self.wait.set_visible(bool(self.wait.get_visible() and not text))
        if text:
            self.body.update(text)
