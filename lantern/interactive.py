"""Interactive host terminals, including the user-facing side of agent tabs."""

import os

import gi

from . import shell
from .i18n import tr
from .ui import Adw, Gdk, Gio, GLib, Gtk, Pango, button

gi.require_version("Vte", "3.91")
from gi.repository import Vte


class Terminal(Gtk.Overlay):
    def __init__(self, tabs, workspace, shell_name, tab=None):
        super().__init__()
        self.tabs = tabs
        self.tab = tab
        self.workspace = workspace
        self.shell_name = shell_name
        self.cancel = Gio.Cancellable()
        self.pid = None
        self.started = False
        self.console = Vte.Terminal(hexpand=True, vexpand=True, margin_top=8, margin_bottom=8,
                                    margin_start=10, margin_end=8)
        self.console.set_scrollback_lines(10000)
        fg, bg = Gdk.RGBA(), Gdk.RGBA()
        fg.parse("#eeeeee")
        bg.parse("#000000")
        self.console.set_colors(fg, bg, None)
        font = Pango.FontDescription.from_string(Adw.StyleManager.get_default().get_monospace_font_name())
        # Preserve the desktop font, with a fallback for decorated prompts.
        font.set_family(font.get_family() + ",JetBrainsMono Nerd Font Mono,Symbols Nerd Font Mono")
        self.console.set_font(font)
        keys = Gtk.EventControllerKey()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self.shortcut)
        self.console.add_controller(keys)
        self.console.connect("child-exited", self.exited)
        self.set_child(self.console)
        if tab:
            self.action = button("media-playback-stop", "", self.stop_command, "circular", "destructive-action")
            self.action.set_halign(Gtk.Align.END)
            self.action.set_valign(Gtk.Align.END)
            self.action.set_margin_bottom(12)
            self.action.set_margin_end(12)
            self.action.set_visible(False)
            self.add_overlay(self.action)
            self.input_handler = self.console.connect("commit", self.user_input)
            self.pending = []
            self.ready = False
            self.written = 0

    def update_language(self):
        title = f"{self.shell_name} · {self.workspace.name}"
        if self.tab:
            self.action.set_tooltip_text(tr("Остановить"))
            if not self.tab.manual:
                title = f"{tr('Агент')} #{self.tab.id} · {self.shell_name}"
        self.page.set_title(title)
        details = tr("{} · система").format(self.shell_name) + "\n" + str(self.workspace.host_root)
        self.page.set_tooltip(GLib.markup_escape_text(details))

    def start(self):
        # Zsh and prompt plugins measure the PTY on startup. Wait until the
        # panel has allocated its first real grid instead of the default 80×24.
        self.console.add_tick_callback(self.launch)

    def launch(self, console, _clock):
        if self.cancel.is_cancelled() or self.started:
            return False
        if not console.get_width() and _clock is not None:
            return True
        self.started = True
        try:
            cwd, argv, fds = shell.interactive_launch(self.workspace, self.shell_name)
        except (ValueError, OSError) as exc:
            self.failed(tr(str(exc)))
            return False
        # The Flatpak host helper claims the controlling TTY for the shell.
        # flatpak-spawn itself must leave it available for that session.
        flags = Vte.PtyFlags.NO_CTTY if shell.FLATPAK else Vte.PtyFlags.DEFAULT
        self.console.spawn_with_fds_async(
            flags, cwd, argv, ["TERM=xterm-256color", "COLORTERM=truecolor"],
            fds, [3] if fds else [], GLib.SpawnFlags.DEFAULT, None, None, -1,
            self.cancel, self.spawned, None)
        return False

    def spawned(self, terminal, pid, error, _data):
        if self.cancel.is_cancelled():
            return
        if error:
            self.failed(error.message)
        else:
            self.pid = pid
            if self.tab:
                self.prompt_handler = terminal.connect("contents-changed", self.prompt_ready)
                GLib.timeout_add(1000, self.prompt_ready)

    def prompt_ready(self, *_):
        if self.ready or self.cancel.is_cancelled():
            return False
        self.console.disconnect(self.prompt_handler)
        self.ready = True
        for event in self.pending:
            self.display(event)
        self.pending.clear()
        return False

    def user_input(self, *_):
        # A draft, password prompt or editor must never receive agent input.
        # Once the user takes over, only they can drive this terminal.
        if not self.tab.manual and not self.page.get_loading():
            with self.tab.session.lock:
                self.tab.manual = True
            self.update_language()

    def stop_command(self):
        self.tab.cancel.set()

    def agent_event(self, event):
        if event.command is not None or event.done:
            busy = not event.done
            self.page.set_loading(busy)
            self.action.set_visible(busy)
            self.console.set_input_enabled(not busy and (not self.ready or self.pid is not None))
            if self is self.tabs.current:
                self.tabs.selected()
        if self.ready:
            self.display(event)
        else:
            # Background pages may never get a frame until selected.
            self.pending.append(event)
            if not self.get_mapped() and not self.started:
                self.launch(self.console, None)

    def display(self, event):
        # VTE.feed paints terminal output. Never send a model command into
        # the user's PTY, and never scrape the screen for the model's reply.
        if event.command is not None:
            self.written = 0
            text = event.command + "\n"
        else:
            text = event.output[self.written:]
            self.written = len(event.output)
        if text:
            self.console.feed(text.replace("\n", "\r\n").encode())
        if event.done and not self.tab.manual and self.pid:
            # Ask the idle shell to draw its own prompt, including plugins.
            with self.console.handler_block(self.input_handler):
                self.console.feed_child(b"\r")

    def failed(self, message):
        self.pid = None
        self.console.set_input_enabled(False)
        self.tabs.window.toast(message)
        if self.tab and not self.ready:
            self.ready = True
            for event in self.pending:
                self.display(event)
            self.pending.clear()

    def exited(self, terminal, status):
        self.pid = None
        if self.cancel.is_cancelled():
            return
        if status:
            self.failed(tr("Оболочка {} завершилась с ошибкой.").format(self.shell_name))
        else:
            self.tabs.view.close_page(self.page)

    @property
    def running(self):
        if self.tab:
            if not self.tab.done.is_set():
                return True
            if not self.tab.manual:
                return False
        # Confirm before closing a foreground job. A sandbox cannot see the
        # host's process group, so err on the side of keeping that tab open.
        pty = self.console.get_pty()
        if not self.pid or not pty:
            return False
        try:
            return os.tcgetpgrp(pty.get_fd()) != self.pid
        except OSError:
            return True

    def stop(self):
        self.cancel.cancel()
        if self.tab:
            self.tab.session.close(self.tab)
        # Release the widget so VTE hangs up the session and reaps its child.
        if self.console:
            self.set_child(None)
            self.console = None

    def focus_input(self):
        self.console.grab_focus()

    def shortcut(self, _, key, code, mods):
        state = mods & Gtk.accelerator_get_default_mod_mask()
        if self.tab and self.page.get_loading() and state == Gdk.ModifierType.CONTROL_MASK and key == Gdk.KEY_c:
            self.tab.interrupt.set()
            return True
        if state == Gdk.ModifierType.CONTROL_MASK and key == Gdk.KEY_grave:
            self.tabs.window.toggle_terminal()
            return True
        if state == Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.SHIFT_MASK:
            if key in (Gdk.KEY_C, Gdk.KEY_c):
                self.console.copy_clipboard_format(Vte.Format.TEXT)
                return True
            if key in (Gdk.KEY_V, Gdk.KEY_v):
                self.console.paste_clipboard()
                return True
        return False

    def clear_output(self):
        if self.tab:
            with self.tab.session.lock:
                if self.tab.done.is_set():
                    self.tab.result.pop("output", None)
        # Erase scrollback and move the current input line to the top without
        # injecting keystrokes into the process or resetting its terminal modes.
        col, row = self.console.get_cursor_position()
        top = self.console.get_vadjustment().get_upper() - self.console.get_row_count()
        lines = max(0, row - int(top))
        scroll = f"\033[{lines}S" if lines else ""
        self.console.feed(f"{scroll}\033[1;{col + 1}H\033[3J".encode())
        self.focus_input()
