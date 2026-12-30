import base64
import json
import os
import tempfile
import threading
import unittest
from unittest.mock import patch
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from lantern import ollama
from lantern.store import UI_SCALES, Store, export_markdown

requires_display = unittest.skipUnless(os.environ.get("LANTERN_TEST_UI"), "Требуется графический сеанс")


def widgets(parent):
    child = parent.get_first_child()
    while child:
        yield child
        yield from widgets(child)
        child = child.get_next_sibling()


def screen(terminal):
    from lantern.interactive import Vte
    return terminal.console.get_text_format(Vte.Format.TEXT).rstrip()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.server.request_path = self.path
        self.send_response(200)
        self.end_headers()
        if self.path.endswith("/api/ps"):
            self.wfile.write(b'{"models":[{"name":"other","context_length":2048},'
                             b'{"name":"a:1","context_length":8192}]}')
            return
        self.wfile.write(b'{"models":[{"name":"a:1"},{"name":"b:2","size":1000}]}')

    def do_POST(self):
        self.server.request_path = self.path
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.send_response(200)
        self.end_headers()
        if self.path.endswith("/api/show"):
            self.wfile.write(b'{"capabilities":["completion","tools","thinking"],'
                             b'"thinking":{"values":[false,true],"default":false}}' if body["model"] == "b:2"
                             else b'{"capabilities":["completion"]}')
            return
        self.server.body = body
        reply = self.server.reply
        self.wfile.write(reply(body) if callable(reply) else reply)


class TestTransport(unittest.TestCase):
    app = None

    def setUp(self):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server = f"http://127.0.0.1:{self.httpd.server_port}/ollama"
        threading.Thread(target=self.httpd.serve_forever, args=(.03,), daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)

    def test_address(self):
        self.assertEqual(ollama.normalize(" localhost:11434/api/ "), "http://localhost:11434")
        self.assertEqual(ollama.normalize("https://[::1]:8888/ai/"), "https://[::1]:8888/ai")
        for bad in ["", "http://", "ftp://server", "a:x", "a:99999", "a b", "a?k=t",
                    "https://user:pass@server"]:
            with self.assertRaises(ValueError):
                ollama.normalize(bad)

    def test_cloud(self):
        self.assertTrue(ollama.is_cloud({"name": "a", "remote_host": "https://ollama.com"}))
        self.assertFalse(ollama.is_cloud({"name": "a"}))

    def test_tags(self):
        data = ollama.models(self.server)
        self.assertEqual(list(data), ["a:1", "b:2"])
        self.assertEqual(self.httpd.request_path, "/ollama/api/tags")

    def test_running_context(self):
        self.assertEqual(ollama.running_context(self.server, "a:1"), 8192)
        self.assertEqual(self.httpd.request_path, "/ollama/api/ps")
        self.assertIsNone(ollama.running_context(self.server, "b:2"))

    def test_tools_capability_and_unrequested_call(self):
        features = ollama.model_features(self.server, "b:2")
        self.assertIn("tools", features["capabilities"])
        self.assertIs(ollama.thinking_default(features), False)
        self.assertEqual(self.httpd.request_path, "/ollama/api/show")
        self.assertNotIn("tools", ollama.model_features(self.server, "a:1")["capabilities"])
        self.httpd.reply = b'{"message":{"tool_calls":[{}]},"done":true}\n'
        with self.assertRaises(ollama.OllamaError):
            ollama.Stream().run(self.server, {}, lambda _: None)

    def test_chat(self):
        self.httpd.reply = (
            b'{"message":{"thinking":"hmm"}}\n'
            b'{"message":{"content":"**Hello**"}}\n'
            b'{"done":true,"eval_count":1}\n'
        )
        events = []
        history = [
            {"role": "user", "content": "вопрос"},
            {"role": "assistant", "content": "ответ", "thinking": "private", "model": "other"},
            {"role": "user", "content": "test", "files": [
                {"name": "a.txt", "text": "source"}, {"name": "a.png", "image": "abcd"},
            ]},
        ]
        body = ollama.payload("a:1", history, dict(system="rules", temperature=.2, context=8192))
        ollama.Stream().run(self.server, body, events.append)
        self.assertEqual(self.httpd.request_path, "/ollama/api/chat")
        self.assertEqual(self.httpd.body["messages"], [
            {"role": "system", "content": "rules"},
            {"role": "user", "content": "вопрос"},
            {"role": "assistant", "content": "ответ"},
            {"role": "user", "content": "test\n\n--- a.txt ---\nsource", "images": ["abcd"]},
        ])
        self.assertEqual(self.httpd.body["options"], {"temperature": .2, "num_ctx": 8192})
        self.assertNotIn("think", self.httpd.body)
        self.assertEqual(events[1]["message"]["content"], "**Hello**")
        self.assertTrue(events[-1]["done"])

    def test_thinking_capabilities(self):
        self.assertIsNone(ollama.thinking_default({"capabilities": ["tools"]}))
        self.assertIsNone(ollama.thinking_default({"capabilities": ["thinking"], "thinking": {"values": [False]}}))
        self.assertTrue(ollama.thinking_default({"capabilities": ["thinking"]}))
        self.assertTrue(ollama.thinking_default({"thinking": {"values": ["low", "high"], "default": "high"}}))

    def test_error_and_truncated_stream(self):
        for body in [b'{"error":"missing model"}\n', b'{"message":{"content":"incomplete"}}\n',
                     b'not json', b'{"message":false}']:
            self.httpd.reply = body
            with self.assertRaises(ollama.OllamaError):
                ollama.Stream().run(self.server, {}, lambda _: None)

    def test_cancel(self):
        self.httpd.reply = b'{"message":{"content":"one"}}\n{"message":{"content":"two"}}\n'
        stream = ollama.Stream()
        events = []

        def cancel(event):
            events.append(event)
            stream.cancel()

        stream.run(self.server, {}, cancel)
        self.assertEqual(len(events), 1)

    def open_window(self):
        from lantern import shell
        from lantern.app import Application, Window
        from lantern.ui import Gio, GLib

        def wait_until(predicate):
            loop = GLib.MainLoop()

            def poll():
                if predicate():
                    loop.quit()
                    return False
                return True

            poll_id = GLib.timeout_add(20, poll)
            deadline = GLib.timeout_add_seconds(5, loop.quit)
            loop.run()
            if predicate():
                GLib.source_remove(deadline)
            else:
                GLib.source_remove(poll_id)
                self.fail("Истекло время ожидания интерфейса")

        self.httpd.reply = b'{"message":{"content":"## Answer"}}\n{"done":true}\n'
        if self.app is None:
            type(self).app = Application()
            self.app.set_flags(Gio.ApplicationFlags.NON_UNIQUE)
            self.app.register(None)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        # Never execute the developer's startup files or write test commands
        # to their history, even when the shell is launched outside Flatpak.
        launch = shell.interactive_launch

        def test_launch(workspace, name):
            cwd, argv, fds = launch(workspace, name)
            index = argv.index("/usr/bin/bash")
            argv[index:index] = ["/usr/bin/env", f"HOME={directory.name}", f"ZDOTDIR={directory.name}",
                                 "HISTFILE=/dev/null", "ENV=/dev/null"]
            return cwd, argv, fds

        self.enterContext(patch.object(shell, "interactive_launch", test_launch))
        command_env = shell._command_env

        def test_env(system_path):
            return {**command_env(system_path), "HOME": directory.name, "ZDOTDIR": directory.name}

        self.enterContext(patch.object(shell, "_command_env", test_env))
        Path(directory.name, ".bashrc").write_text("PS1='test> '\n")
        store = Store(directory.name)
        store.select(self.server, "a:1")
        store.db.close()
        window = Window(self.app, directory.name)
        window.present()

        def close():
            window.close()
            wait_until(lambda: not window.get_visible())

        self.addCleanup(close)
        wait_until(lambda: not window.loading)
        return window, directory, wait_until

    @requires_display
    def test_drop_attachments(self):
        from lantern.ui import Gdk, Gio, Gtk

        window, directory, wait_until = self.open_window()
        composer = window.composer
        files = []
        # A tiny, self-contained PNG fixture, also available inside Flatpak.
        png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=")
        for name, data in [("пример.py", "текст".encode()), ("data.bin", b"\x00\xff"), ("sample.png", png)]:
            path = Path(directory.name, name)
            path.write_bytes(data)
            files.append(Gio.File.new_for_path(str(path)))
        composer.insert("Запрос")
        target = composer.drop_target
        target.emit("enter", 10., 20.)
        self.assertTrue(composer.drop_hint.get_visible())
        self.assertTrue(target.emit("drop", Gdk.FileList.new_from_array(files), 10., 20.))
        self.assertFalse(composer.drop_hint.get_visible())
        self.assertFalse(composer.submit.get_sensitive())
        window.send()
        self.assertFalse(window.busy)
        wait_until(lambda: not composer.pending_files)
        self.assertEqual([f["name"] for f in composer.files], ["пример.py", "data.bin", "sample.png"])
        self.assertEqual(composer.value(), "Запрос")
        self.assertTrue(composer.submit.get_sensitive())
        self.assertEqual(len([w for w in widgets(composer.attachments) if isinstance(w, Gtk.Picture)]), 1)
        with patch.object(window, "toast") as toast:
            target.emit("drop", Gdk.FileList.new_from_array(files), 0., 0.)
            wait_until(lambda: not composer.pending_files)
            self.assertEqual(len(composer.files), 4)
            self.assertFalse(composer.attach.get_sensitive())
            toast.assert_called_once()
        composer.remove_file(composer.files[-1])
        window.send()
        wait_until(lambda: not window.busy)
        message = self.httpd.body["messages"][-1]
        self.assertIn("--- пример.py ---\nтекст", message["content"])
        self.assertIn("--- data.bin (Base64) ---\nAP8=", message["content"])
        self.assertEqual(base64.b64decode(message["images"][0]), png)
        self.assertNotIn(directory.name, str(message))
        window.edit()
        self.assertEqual(len(composer.files), 3)

    @requires_display
    def test_paste_image_and_text(self):
        from lantern.ui import Gdk, GLib, GObject, Gtk

        window, _, wait_until = self.open_window()
        composer = window.composer
        text = composer.text
        clipboard = text.get_clipboard()
        self.addCleanup(clipboard.set_content, None)
        clipboard.set("Описание")
        text.emit("paste-clipboard")
        wait_until(lambda: composer.value() == "Описание")
        self.assertFalse(composer.files)
        texture = Gdk.MemoryTexture.new(2, 1, Gdk.MemoryFormat.R8G8B8A8,
                                        GLib.Bytes.new(b"\xff\x80\x00\xff" * 2), 8)
        clipboard.set(GObject.Value(Gdk.Texture, texture))
        text.emit("paste-clipboard")
        self.assertFalse(composer.submit.get_sensitive())
        wait_until(lambda: not composer.pending_files)
        self.assertEqual(composer.value(), "Описание")
        self.assertEqual(len(composer.files), 1)
        image = composer.files[0]["image"]
        self.assertTrue(base64.b64decode(image).startswith(b"\x89PNG"))
        picture, = [w for w in widgets(composer.attachments) if isinstance(w, Gtk.Picture)]
        self.assertIsInstance(picture.get_paintable(), Gdk.Texture)
        window.send()
        wait_until(lambda: not window.busy)
        self.assertEqual(self.httpd.body["messages"][-1], {"role": "user", "content": "Описание", "images": [image]})
        self.assertEqual(len([w for w in widgets(window.turn) if isinstance(w, Gtk.Picture)]), 1)
        text.emit("paste-clipboard")
        window.new_chat()
        clipboard.set("Новый чат")
        text.emit("paste-clipboard")
        wait_until(lambda: composer.value() == "Новый чат")
        self.assertFalse(composer.files)

    @requires_display
    def test_invalid_and_stale_drop(self):
        from lantern import attachments
        from lantern.ui import Gio, Gtk

        window, directory, wait_until = self.open_window()
        composer = window.composer
        path = Path(directory.name, "too-big.bin")
        path.write_bytes(b"\x00" * (attachments.MAX_FILE + 1))
        with patch.object(window, "toast") as toast:
            composer.add_files([Gio.File.new_for_path(directory.name), Gio.File.new_for_path(str(path)),
                                Gio.File.new_for_uri("https://example.org/photo.png")])
            wait_until(lambda: not composer.pending_files)
            self.assertEqual(toast.call_count, 3)
            self.assertFalse(composer.files)
        self.assertIsNone(attachments.preview("не изображение"))
        self.assertIsNone(attachments.preview("AAAA"))
        path.write_text("test")
        composer.drop_target.emit("drop", Gio.File.new_for_path(str(path)), 0., 0.)
        self.assertTrue(composer.pending_files)
        window.new_chat()
        self.assertFalse(composer.pending_files)
        composer.add_files([Gio.File.new_for_path(str(path))])
        wait_until(lambda: not composer.pending_files)
        self.assertEqual(len(composer.files), 1)
        self.assertFalse(any(isinstance(w, Gtk.Picture) for w in widgets(composer.attachments)))

    @requires_display
    def test_photo_formats_and_preview(self):
        from lantern import attachments
        from lantern.ui import Gio
        from gi.repository import GdkPixbuf

        pixbuf = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 12, 8)
        pixbuf.fill(0xFF7700FF)
        with tempfile.TemporaryDirectory() as directory:
            for fmt, name, signature in (("jpeg", "photo.jpg", b"\xff\xd8"), ("bmp", "photo.bmp", b"\x89PNG")):
                ok, data = pixbuf.save_to_bufferv(fmt, [], [])
                self.assertTrue(ok)
                path = Path(directory, name)
                path.write_bytes(data)
                item = attachments.read_file(Gio.File.new_for_path(str(path)))
                self.assertEqual(item["name"], name)
                self.assertTrue(base64.b64decode(item["image"]).startswith(signature))
                texture = attachments.preview(item["image"])
                self.assertEqual(max(texture.get_width(), texture.get_height()), 96)

    @requires_display
    def test_send_motion_and_scroll(self):
        window, _, wait_until = self.open_window()
        settings = window.get_settings().props
        self.addCleanup(setattr, settings, "gtk_enable_animations", settings.gtk_enable_animations)
        settings.gtk_enable_animations = True
        wait_until(lambda: window.lamp.get_mapped() and window.lamp.get_width() > 0)
        motion = window.motion
        window.send()
        self.assertFalse(motion.active)
        window.composer.insert("Первый вопрос")
        window.send()
        self.assertTrue(window.busy)
        self.assertTrue(motion.active)
        self.assertIsNotNone(motion.intro)
        self.assertIsNotNone(motion.lamp)
        self.assertIs(motion.destination, window.answer.lamp)
        self.assertTrue(window.answer.lamp.has_css_class("lamp-flying"))
        self.assertEqual(motion.slot.get_opacity(), 0)
        self.assertEqual(window.composer.value(), "")
        wait_until(lambda: not motion.active and not window.busy)
        self.assertIsNone(motion.intro)
        self.assertIsNone(motion.lamp)
        self.assertIsNone(motion.destination)
        self.assertFalse(window.answer.lamp.has_css_class("lamp-flying"))
        self.assertIsNone(motion.draft)
        self.assertEqual(window.answer.get_opacity(), 1)
        self.assertTrue(window.answer.get_can_target())
        self.assertEqual(window.composer.placeholder.get_opacity(), 1)

        # A quick reply rebuilds the view mid-flight. Even a tall prompt
        # should land with its first line visible, rather than at the end.
        adj = window.adjustment
        values = []
        adj.connect("value-changed", lambda a: values.append(a.get_value()))
        window.composer.insert("Следующий вопрос\n" * 42)
        window.send()
        self.assertTrue(motion.active)
        self.assertIsNone(motion.intro)
        wait_until(lambda: not motion.active and not window.busy)
        bottom = adj.get_upper() - adj.get_page_size()
        self.assertGreater(bottom, 0)
        self.assertTrue(any(0 < value < adj.get_value() for value in values))
        self.assertLess(adj.get_value(), bottom)
        prompt = window.turn.get_first_child()
        self.assertAlmostEqual(prompt.compute_bounds(window.scroller)[1].get_y(), 18, delta=1)
        self.assertTrue(window.jump.get_visible())
        window.jump.emit("clicked")
        self.assertAlmostEqual(adj.get_value(), bottom, delta=1)
        self.assertFalse(window.jump.get_visible())

        # The user's scroll takes priority over automatic following.
        window.composer.insert("Ещё один вопрос")
        window.send()
        adj.set_value(0)
        self.assertFalse(motion.active)
        self.assertIsNone(window.scroll_target)
        wait_until(lambda: not window.busy)
        self.assertEqual(adj.get_value(), 0)

    @requires_display
    def test_prompt_stays_at_top_as_reply_grows(self):
        window, _, wait_until = self.open_window()
        self.enterContext(patch("lantern.app.Job.run", lambda job: None))
        adj = window.adjustment

        def send(text):
            window.composer.insert(text)
            window.send()
            return window.jobs[window.chat["id"]].events

        def aligned():
            prompt = window.turn.get_first_child()
            return abs(prompt.compute_bounds(window.scroller)[1].get_y() - 18) < 1

        events = send("Привет")
        events.put({"message": {"content": "Привет!"}})
        events.put(None)
        wait_until(lambda: not window.motion.active and not window.busy)
        events = send("Расскажи подробнее")
        wait_until(lambda: not window.motion.active and adj.get_value() > 0 and aligned())
        self.assertFalse(window.jump.get_visible())
        # A short previous exchange shouldn't leave an empty page in history.
        self.assertLess(adj.get_value(), adj.get_page_size())
        start = adj.get_value()
        page = adj.get_page_size()
        window.set_default_size(1100, 960)
        wait_until(lambda: adj.get_page_size() > page and aligned())
        self.assertAlmostEqual(adj.get_value(), start, delta=1)

        events.put({"message": {"content": "Подробный ответ.\n\n" * 60}})
        wait_until(lambda: window.jump.get_visible())
        self.assertTrue(aligned())
        adj.set_value(start / 2)
        events.put({"message": {"content": "Продолжение.\n\n" * 20}})
        events.put(None)
        wait_until(lambda: not window.busy)
        self.assertAlmostEqual(adj.get_value(), start / 2, delta=1)

        events = send("Ещё один вопрос")
        events.put({"message": {"content": "Готово"}})
        events.put(None)
        wait_until(lambda: not window.motion.active and not window.busy and aligned())
        self.assertAlmostEqual(adj.get_value(), adj.get_upper() - adj.get_page_size(), delta=1)
        self.assertFalse(window.jump.get_visible())

    @requires_display
    def test_reasoning_lamp(self):
        window, _, wait_until = self.open_window()
        settings = window.get_settings().props
        self.addCleanup(setattr, settings, "gtk_enable_animations", settings.gtk_enable_animations)
        settings.gtk_enable_animations = True
        # Feed the stream one phase at a time, independently of frame timing.
        self.enterContext(patch("lantern.app.Job.run", lambda job: None))
        wait_until(lambda: window.lamp.get_width() > 0)
        for first in (True, False):
            window.composer.insert("Вопрос")
            window.send()
            job = window.jobs[window.chat["id"]]
            lamp = window.answer.lamp
            self.assertEqual(lamp.has_css_class("lamp-flying"), first)
            self.assertFalse(lamp.has_css_class("reasoning"))
            job.events.put({"message": {"thinking": "План"}})
            wait_until(lambda: not window.motion.active and lamp.has_css_class("reasoning"))
            self.assertFalse(lamp.has_css_class("lamp-flying"))
            if first:
                job.events.put({"message": {"content": "Ответ"}})
                wait_until(lambda: not lamp.has_css_class("reasoning"))
                self.assertTrue(window.busy)
                job.events.put(None)
                wait_until(lambda: not window.busy)
            else:
                window.stop()
            self.assertFalse(window.answer.lamp.has_css_class("reasoning"))

        for local, system in ((True, False), (False, True)):
            window.store.preferences(send_animations=local)
            settings.gtk_enable_animations = system
            window.composer.insert("Без подсветки")
            window.send()
            window.jobs[window.chat["id"]].events.put({"message": {"thinking": "План"}})
            wait_until(lambda: window.answer.disclosure.get_visible())
            self.assertFalse(window.answer.lamp.has_css_class("reasoning"))
            window.stop()

    @requires_display
    def test_send_motion_switch_chat_and_reduced_motion(self):
        window, _, wait_until = self.open_window()
        settings = window.get_settings().props
        self.addCleanup(setattr, settings, "gtk_enable_animations", settings.gtk_enable_animations)
        settings.gtk_enable_animations = True
        window.composer.set_draft("", [{"name": "note.txt", "text": "Test"}])
        window.send()
        self.assertTrue(window.motion.active)
        ident = window.chat["id"]
        window.new_chat()
        self.assertFalse(window.motion.active)
        self.assertIsNone(window.motion.slot)
        self.assertEqual(window.composer.placeholder.get_opacity(), 1)
        wait_until(lambda: not window.jobs)
        window.open_chat(ident)
        self.assertFalse(window.motion.active)
        window.retry()
        self.assertFalse(window.motion.active)
        wait_until(lambda: not window.busy)

        settings.gtk_enable_animations = False
        window.new_chat()
        window.composer.insert("Без анимации")
        window.send()
        self.assertFalse(window.motion.active)
        self.assertEqual(window.answer.get_opacity(), 1)
        wait_until(lambda: not window.busy)
        self.assertEqual(window.chat["messages"][0]["content"], "Без анимации")

    @requires_display
    def test_send_animation_preference(self):
        from lantern import dialogs
        from lantern.ui import Adw, Gtk

        window, directory, wait_until = self.open_window()
        settings = window.get_settings().props
        self.addCleanup(setattr, settings, "gtk_enable_animations", settings.gtk_enable_animations)
        settings.gtk_enable_animations = True

        def toggle(apply):
            dialogs.preferences(window)
            dialog = window.get_visible_dialog()
            switch = next(w for w in widgets(dialog) if isinstance(w, Adw.SwitchRow)
                          and w.get_title() == "Анимация отправки сообщений")
            self.assertEqual(switch.get_active(), window.store.settings["send_animations"])
            switch.set_active(not switch.get_active())
            if apply:
                save = next(w for w in widgets(dialog) if isinstance(w, Gtk.Button) and w.get_label() == "Применить")
                save.emit("clicked")
            else:
                dialog.close()
            wait_until(lambda: not window.get_visible_dialog())

        toggle(apply=False)
        self.assertTrue(window.store.settings["send_animations"])
        toggle(apply=True)
        store = Store(directory.name)
        self.addCleanup(store.db.close)
        self.assertFalse(store.settings["send_animations"])
        for text in ("Первое сообщение", "Следующее сообщение\n" * 42):
            window.composer.insert(text)
            window.send()
            self.assertFalse(window.motion.active)
            self.assertEqual(window.answer.get_opacity(), 1)
            wait_until(lambda: not window.busy)
        adj = window.adjustment
        wait_until(lambda: adj.get_value() > 0 and
                   abs(window.turn.compute_bounds(window.scroller)[1].get_y() - 18) < 1)
        self.assertLess(adj.get_value(), adj.get_upper() - adj.get_page_size())
        toggle(apply=True)
        window.composer.insert("Снова с анимацией")
        window.send()
        self.assertTrue(window.motion.active)
        wait_until(lambda: not window.busy and not window.motion.active)

    @requires_display
    def test_ui_scale(self):
        from lantern import dialogs
        from lantern.ui import Adw, Gtk

        window, directory, wait_until = self.open_window()
        window.composer.insert("Keep this draft")
        window.toggle_sidebar()
        settings = window.get_settings()
        base = self.app.desktop_dpi
        self.assertEqual(settings.props.gtk_xft_dpi, round(base * 1.1))

        def preferences():
            dialogs.preferences(window)
            dialog = window.get_visible_dialog()
            scale = next(w for w in widgets(dialog) if isinstance(w, Adw.ComboRow)
                         and w.get_title() == "Масштаб интерфейса")
            return dialog, scale

        dialog, scale = preferences()
        self.assertEqual(UI_SCALES[scale.get_selected()], 110)
        scale.set_selected(UI_SCALES.index(150))
        self.assertEqual(settings.props.gtk_xft_dpi, round(base * 1.5))
        self.assertEqual(window.store.settings["ui_scale"], 110)
        dialog.close()
        wait_until(lambda: not window.get_visible_dialog())
        self.assertEqual(settings.props.gtk_xft_dpi, round(base * 1.1))
        self.assertFalse(window.split.get_show_sidebar())

        dialog, scale = preferences()
        scale.set_selected(UI_SCALES.index(100))
        self.assertEqual(settings.props.gtk_xft_dpi, base)
        scale.set_selected(UI_SCALES.index(125))
        save = next(w for w in widgets(dialog) if isinstance(w, Gtk.Button) and w.get_label() == "Применить")
        save.emit("clicked")
        wait_until(lambda: not window.get_visible_dialog())
        self.assertEqual(settings.props.gtk_xft_dpi, round(base * 1.25))
        self.assertEqual(window.composer.value(), "Keep this draft")
        store = Store(directory.name)
        self.addCleanup(store.db.close)
        self.assertEqual(store.settings["ui_scale"], 125)

    @requires_display
    def test_composer_resize(self):
        window, _, wait_until = self.open_window()
        composer = window.composer
        window.set_default_size(380, 520)
        window.set_ui_scale(150)
        wait_until(lambda: composer.input_scroll.get_max_content_height() == 120 and composer.submit.get_mapped())
        self.assertLessEqual(composer.get_width(), window.get_width())
        self.assertTrue(composer.terminal_button.get_mapped())
        self.assertGreater(window.thread.get_maximum_size(), 820)
        small_width = composer.get_width()
        composer.insert("line\n" * 25)
        wait_until(lambda: composer.input_scroll.get_height() == 120)
        window.set_ui_scale(110)
        window.set_default_size(1100, 740)
        wait_until(lambda: composer.input_scroll.get_height() == 190)
        self.assertGreater(composer.get_width(), small_width)
        self.assertEqual(composer.value(), "line\n" * 25)

    @requires_display
    def test_terminal_shell_picker(self):
        from lantern import agent, dialogs
        from lantern.ui import Adw, Gtk

        window, directory, wait_until = self.open_window()
        window.open_terminal(agent.Workspace(directory.name))
        tabs, first = window.terminals, window.terminal
        wait_until(lambda: "test>" in screen(first))
        first.console.feed_child(b"draft")
        wait_until(lambda: "draft" in screen(first))
        self.assertEqual(first.shell_name, "Bash")
        wait_until(tabs.plus.get_mapped)
        picker = tabs.plus.get_ancestor(Gtk.PopoverBin)
        self.assertTrue(picker.get_handle_input())
        picker.popup()
        menu = picker.get_popover()

        def find_sh():
            return next((w.get_ancestor(Gtk.Button) for w in widgets(menu)
                         if isinstance(w, Gtk.Label) and w.get_text() == "sh"), None)

        wait_until(find_sh)
        find_sh().emit("clicked")
        manual = window.terminal
        self.assertEqual(manual.shell_name, "sh")
        self.assertIs(manual.workspace, first.workspace)
        self.assertEqual(window.store.settings["default_shell"], "Bash")
        wait_until(lambda: manual.pid)
        manual.console.feed_child(b"echo $0\r")
        wait_until(lambda: "\n/bin/sh" in screen(manual))

        dialogs.preferences(window)
        dialog = window.get_visible_dialog()
        shells = next(w for w in widgets(dialog) if isinstance(w, Adw.ComboRow)
                      and w.get_title() == "Оболочка по умолчанию")
        wait_until(shells.get_sensitive)
        model = shells.get_model()
        shells.set_selected(next(i for i in range(model.get_n_items()) if model.get_string(i) == "sh"))
        save = next(w for w in widgets(dialog) if isinstance(w, Gtk.Button) and w.get_label() == "Применить")
        save.emit("clicked")
        wait_until(lambda: not window.get_visible_dialog())
        tabs.view.set_selected_page(first.page)
        tabs.plus.emit("clicked")
        self.assertEqual(window.terminal.shell_name, "sh")
        self.assertEqual(first.shell_name, "Bash")
        self.assertIn("test> draft", screen(first))
        store = Store(directory.name)
        self.addCleanup(store.db.close)
        self.assertEqual(store.settings["default_shell"], "sh")

    @requires_display
    def test_interactive_zsh(self):
        from lantern import agent, shell

        if "Zsh" not in shell.available_shells():
            self.skipTest("Zsh is not installed")
        window, directory, wait_until = self.open_window()
        root = Path(directory.name)
        (root / ".zshrc").write_text(
            "PROMPT='%F{magenta}Lantern%f > '\n"
            "alias report='print -r -- $TERM:$COLORTERM:${PWD:t}:$sample'\n")
        (root / "folder").mkdir()
        window.store.preferences(default_shell="Zsh")
        window.open_terminal(agent.Workspace(root))
        term = window.terminal
        wait_until(lambda: "Lantern >" in screen(term))
        self.assertNotIn("no job control", screen(term))
        term.console.feed_child(b"cd folder\rsample=saved\r")
        wait_until(lambda: screen(term).count("Lantern >") >= 3)
        window.toggle_terminal()
        window.toggle_terminal()
        term.console.feed_child(b"report\r")
        wait_until(lambda: "xterm-256color:truecolor:folder:saved" in screen(term))
        term.clear_output()
        wait_until(lambda: "saved" not in screen(term) and "Lantern >" in screen(term))
        term.console.feed_child(b"sleep 30\r")
        wait_until(lambda: term.running)
        term.console.feed_child(b"\x03")
        wait_until(lambda: screen(term).count("Lantern >") >= 2)
        window.open_terminal(agent.Workspace(root / "folder"))
        self.assertIsNot(window.terminal, term)
        self.assertEqual(window.terminal.shell_name, "Zsh")
        self.assertEqual(term.workspace.root, root)
        wait_until(lambda: "Lantern >" in screen(window.terminal))
        window.terminal.console.feed_child(b"exit 0\r")
        wait_until(lambda: window.terminal is term)
        term.console.feed_child(b"exit 0\r")
        wait_until(lambda: window.terminal is None)

    @requires_display
    def test_agent_terminal_uses_configured_zsh(self):
        from lantern import agent, shell
        from lantern.ui import GLib

        if "Zsh" not in shell.available_shells():
            self.skipTest("Zsh is not installed")
        window, directory, wait_until = self.open_window()
        root = Path(directory.name)
        (root / ".zshrc").write_text(
            "print private-startup\nPROMPT='%F{cyan}Lantern%f > '\n"
            "alias configured='print profile-loaded'\n")
        workspace = agent.Workspace(root, enabled={"run_command"})
        session = agent.Session(workspace, lambda e: GLib.idle_add(window.agent_command, e),
                                default_shell=lambda: "Zsh")
        self.addCleanup(session.cancel)
        cancel = threading.Event()
        target = session.control({"action": "new"}, cancel)
        response = session.run({**target, "command": "configured"}, cancel)
        self.assertEqual(response["output"], "profile-loaded\n")
        wait_until(lambda: window.terminal and screen(window.terminal).count("Lantern >") >= 2)
        terminal = window.terminal
        self.assertIn("private-startup", screen(terminal))
        self.assertIn("Lantern > configured\nprofile-loaded", screen(terminal))
        self.assertFalse(terminal.tab.manual)
        terminal.console.feed_child(b"print personal-input\r")
        wait_until(lambda: "\npersonal-input\n" in screen(terminal))
        self.assertTrue(terminal.tab.manual)
        snapshot = session.control({**target, "action": "read"}, cancel)
        self.assertEqual(snapshot["output"], "profile-loaded\n")
        self.assertIn("error", session.run({**target, "command": "echo unwanted"}, cancel))

    @requires_display
    def test_terminal_resize(self):
        from lantern import agent

        window, directory, wait_until = self.open_window()
        window.set_default_size(1600, 800)
        window.open_terminal(agent.Workspace(directory.name))
        tabs = window.terminals
        wait_until(lambda: window.get_width() > 1500 and window.split.get_width() + tabs.get_width() == window.pane.get_width())
        initial = tabs.get_width()
        bounds = tabs.handle.compute_bounds(window)[1]
        tabs.drag.emit("drag-begin", bounds.get_x() + 4, 200)
        tabs.drag.emit("drag-update", -180, 0)
        tabs.drag.emit("drag-end", -180, 0)
        wait_until(lambda: tabs.get_width() > initial + 175 and window.split.get_collapsed())
        store = Store(directory.name)
        self.addCleanup(store.db.close)
        self.assertEqual(store.settings["terminal_width"], window.pane.get_max_sidebar_width())
        window.set_default_size(1050, 800)
        wait_until(lambda: window.get_width() < 1050 and tabs.get_width() < initial)
        self.assertGreaterEqual(window.split.get_width(), window.split.props.width_request)
        window.set_default_size(1600, 800)
        wait_until(lambda: tabs.get_width() > initial + 175)
        tabs.reset_width(None, 2, 0, 0)
        wait_until(lambda: tabs.get_width() == initial and window.split.get_show_sidebar())
        self.assertIsNone(window.store.settings["terminal_width"])

    @requires_display
    def test_sidebar_with_terminal(self):
        from lantern import agent

        window, directory, wait_until = self.open_window()
        history = window.split
        self.assertTrue(history.get_show_sidebar())
        window.toggle_sidebar()
        window.open_terminal(agent.Workspace(directory.name))
        wait_until(history.get_collapsed)
        window.toggle_terminal()
        wait_until(lambda: not history.get_collapsed() and not window.terminals.get_mapped())
        self.assertFalse(history.get_show_sidebar())

        window.toggle_sidebar()
        wait_until(lambda: history.get_content().get_width() < history.get_width())
        window.toggle_terminal()
        wait_until(history.get_collapsed)
        self.assertFalse(history.get_show_sidebar())
        window.toggle_sidebar()
        self.assertTrue(history.get_show_sidebar())
        window.new_chat()
        self.assertFalse(history.get_show_sidebar())
        window.toggle_terminal()
        wait_until(lambda: not history.get_collapsed())
        self.assertTrue(history.get_show_sidebar())

    @requires_display
    def test_history_menu(self):
        from lantern.ui import Gtk

        window, directory, wait_until = self.open_window()
        window.select_model("b:2")
        wait_until(window.composer.agent_button.get_sensitive)
        window.set_workspace(directory.name)
        wait_until(lambda: window.workspace)
        self.httpd.reply = (
            b'{"message":{"tool_calls":[{"function":{"name":"create_file",'
            b'"arguments":{"path":"pending.txt","content":"test"}}}]},"done":true}\n'
        )
        window.composer.insert("Background")
        window.send()
        ident = window.chat["id"]
        job = window.jobs[ident]
        wait_until(lambda: job.pending)
        window.new_chat()
        active = window.chat
        window.composer.insert("Keep this draft")

        def menu():
            row = window.recent.get_last_child()
            self.assertTrue(row.get_handle_input())
            wait_until(row.get_mapped)
            row.popup()
            popup = row.get_popover()
            wait_until(popup.get_visible)
            return popup.get_child()

        def respond(choice):
            dialog = window.get_visible_dialog()
            dialog.set_close_response(choice)
            dialog.close()
            wait_until(lambda: not window.get_visible_dialog())

        actions = menu()
        rename = actions.get_first_child()
        self.assertIs(rename.get_next_sibling().get_next_sibling(), actions.get_last_child())
        rename.emit("clicked")
        entry = window.get_visible_dialog().get_extra_child()
        self.assertEqual(entry.get_text(), "Background")
        entry.set_text("Renamed")
        respond("save")
        self.assertEqual(job.chat["title"], "Renamed")
        self.assertEqual(window.store.load(ident)["title"], "Renamed")
        self.assertTrue(job.pending)

        exported = []
        window.export = exported.append
        menu().get_first_child().get_next_sibling().emit("clicked")
        self.assertEqual(exported, [ident])
        menu().get_last_child().emit("clicked")
        self.assertEqual(window.get_visible_dialog().get_body(), "Renamed")
        respond("cancel")
        self.assertIn(ident, window.jobs)
        menu().get_last_child().emit("clicked")
        respond("delete")
        self.assertTrue(job.stream.cancelled.is_set())
        self.assertNotIn(ident, window.jobs)
        self.assertFalse(window.store.history(window.server))
        self.assertFalse((Path(directory.name) / "pending.txt").exists())
        self.assertIs(window.chat, active)
        self.assertEqual(window.composer.value(), "Keep this draft")

    @requires_display
    def test_thinking_controls(self):
        from lantern import dialogs
        from lantern.conversation import Answer
        from lantern.ui import Adw, Gtk

        window, directory, wait_until = self.open_window()
        window.select_model("b:2")
        button = window.composer.agent_button
        menu = window.composer.agent_menu
        thinking = window.composer.thinking_button
        wait_until(thinking.get_sensitive)
        self.assertIs(button.get_next_sibling(), thinking)
        self.assertTrue(button.get_sensitive())
        self.assertFalse(thinking.get_active())
        self.assertIsNone(window.store.thinking_mode(window.server, "b:2"))
        thinking.emit("clicked")
        self.assertTrue(thinking.get_active())
        self.assertFalse(menu.get_visible())
        self.assertIsNone(window.workspace)
        self.httpd.reply = (b'{"message":{"thinking":"reason "}}\n' * 2048
                            + b'{"message":{"content":"answer"},"done":true}\n')
        window.composer.insert("Test")
        window.send()
        self.assertFalse(thinking.get_sensitive())
        wait_until(lambda: window.answer.disclosure.get_visible())
        self.assertTrue(window.busy)
        self.assertTrue(window.answer.wait.get_mapped())
        self.assertTrue(window.answer.disclosure.get_expanded())
        self.assertLessEqual(len(window.answer.thinking.get_last_child().get_last_child().get_text()), 2048)
        window.answer.disclosure.set_expanded(False)
        wait_until(lambda: not window.busy)
        self.assertIs(self.httpd.body["think"], True)
        self.assertNotIn("tools", self.httpd.body)
        self.assertFalse(window.answer.disclosure.get_expanded())
        window.open_chat(window.chat["id"])
        self.assertTrue(window.answer.disclosure.get_expanded())
        self.httpd.reply = b'{"message":{"content":"answer"},"done":true}\n'

        def display_settings(show, expanded):
            dialogs.preferences(window)
            dialog = window.get_visible_dialog()
            switch = next(w for w in widgets(dialog) if isinstance(w, Adw.SwitchRow)
                          and w.get_title() == "Показывать рассуждения")
            combo = next(w for w in widgets(dialog) if isinstance(w, Adw.ComboRow)
                         and w.get_title() == "Состояние по умолчанию")
            switch.set_active(show)
            self.assertEqual(combo.get_sensitive(), show)
            if show:
                combo.set_selected(0 if expanded else 1)
            save = next(w for w in widgets(dialog) if isinstance(w, Gtk.Button) and w.get_label() == "Применить")
            save.emit("clicked")
            wait_until(lambda: not window.get_visible_dialog())

        display_settings(True, False)
        self.assertFalse(window.answer.disclosure.get_expanded())
        display_settings(False, False)
        self.assertFalse(any(isinstance(w, Gtk.Expander) for w in widgets(window.answer)))
        self.assertEqual(window.answer.body.get_first_child().get_text(), "answer")
        self.assertTrue(window.thinking_mode)
        self.assertEqual(window.chat["messages"][-1]["thinking"], "reason " * 2048)
        display_settings(True, True)
        self.assertTrue(window.answer.disclosure.get_expanded())
        self.assertEqual(window.answer.thinking.get_first_child().get_text(), ("reason " * 2048).strip())
        thinking.emit("clicked")
        window.retry()
        wait_until(lambda: not window.busy)
        self.assertIs(self.httpd.body["think"], False)
        window.models["c"] = {"capabilities": ["thinking"], "thinking": {"values": [False, True]}}
        window.select_model("c")
        self.assertFalse(button.get_sensitive())
        self.assertTrue(thinking.get_sensitive())
        self.assertTrue(thinking.get_active())
        self.assertIsNone(window.store.thinking_mode(window.server, "c"))
        thinking.emit("clicked")
        window.retry()
        wait_until(lambda: not window.busy)
        self.assertIs(self.httpd.body["think"], False)
        self.assertNotIn("tools", self.httpd.body)
        thinking.emit("clicked")
        window.select_model("b:2")
        self.assertFalse(thinking.get_active())
        self.assertTrue(button.get_sensitive())
        window.select_model("a:1")
        self.assertFalse(thinking.get_sensitive())
        window.retry()
        wait_until(lambda: not window.busy)
        self.assertNotIn("think", self.httpd.body)

        message = {"model": "b:2", "content": "", "thinking": "", "steps": []}
        answer = Answer(message, True, None, show_thinking=False)
        spinner = answer.wait.get_first_child()
        self.assertIsInstance(spinner, Adw.Spinner)
        message.update(thinking="reason", steps=[{"kind": "thinking", "start": 0, "end": 6}])
        answer.update(message)
        self.assertTrue(answer.wait.get_visible())
        self.assertFalse(answer.flow.get_visible())
        answer.wait.set_visible(False)
        answer.show_tool({"name": "read_file", "path": "notes"})
        self.assertTrue(answer.wait.get_visible())
        self.assertIs(answer.wait.get_first_child(), spinner)

    @requires_display
    def test_context_usage(self):
        window, _, wait_until = self.open_window()
        composer = window.composer
        composer.insert("test" * 100)
        self.assertFalse(composer.context_row.get_visible())
        self.httpd.reply = (b'{"message":{"content":"OK"},"done":true,'
                            b'"prompt_eval_count":2000,"eval_count":48}\n')
        window.send()
        wait_until(lambda: not window.busy and composer.context_bar.get_fraction() == .25)
        self.assertTrue(composer.context_row.get_visible())
        self.assertEqual(composer.context_label.get_text(), "Контекст: 2048 / 8192 · 25.0%")
        ident = window.chat["id"]
        window.new_chat()
        self.assertFalse(composer.context_row.get_visible())
        window.open_chat(ident)
        self.assertTrue(composer.context_row.get_visible())
        self.assertEqual(composer.context_bar.get_fraction(), .25)
        composer.insert("draft" * 100)
        self.assertEqual(composer.context_label.get_text(), "Контекст: 2048 / 8192 · 25.0%")
        window.select_model("b:2")
        self.assertFalse(composer.context_row.get_visible())
        self.httpd.reply = b'{"message":{"content":"OK"},"done":true,"eval_count":15}\n'
        window.send()
        wait_until(lambda: not window.busy)
        self.assertFalse(composer.context_row.get_visible())
        self.httpd.reply = b'{"message":{"content":"OK"},"done":true,"prompt_eval_count":50,"eval_count":15}\n'
        window.retry()
        wait_until(lambda: not window.busy)
        self.assertEqual(composer.context_label.get_text(), "Контекст: 65 ток.")
        self.assertFalse(composer.context_bar.get_visible())
        window.store.preferences(context=4096)
        composer.insert("Next")
        window.send()
        self.assertEqual(composer.context_label.get_text(), "Контекст: 65 ток.")
        wait_until(lambda: not window.busy)
        self.assertEqual(composer.context_bar.get_fraction(), 65 / 4096)
        self.assertTrue(composer.context_bar.get_visible())

    @requires_display
    def test_command_details_are_plain_text_and_stay_local(self):
        from lantern.conversation import Answer
        from lantern.ui import Gtk

        window, _, _ = self.open_window()
        command = "printf '%s' '<b>&</b>'\n" * 25
        old = {"name": "run_command", "status": "Выполнено", "tab_id": 7}
        message = {"role": "assistant", "model": "a:1", "content": "Done",
                   "actions": [old, {**old, "command": command}]}
        answer = Answer(message, False, None, show_thinking=False)
        action, = [w for w in widgets(answer) if w.has_css_class("tool-action")]
        self.assertFalse(action.get_expanded())
        action.set_expanded(True)
        detail, = [w for w in widgets(action) if w.has_css_class("tool-detail")]
        self.assertIsInstance(detail, Gtk.Label)
        self.assertEqual(detail.get_text(), command)
        self.assertTrue(detail.get_selectable())
        self.assertNotIn("printf", export_markdown({"title": "Test", "messages": [message]}))
        self.assertNotIn("printf", str(ollama.payload("a:1", [message], window.store.settings)))

    @requires_display
    def test_agent_timeline(self):
        from lantern.conversation import Answer
        from lantern.ui import Gtk

        def labels(parent):
            return [w.get_text() for w in widgets(parent) if isinstance(w, Gtk.Label)]

        def actions(parent):
            return [w for w in widgets(parent) if w.has_css_class("tool-action")]

        def thoughts(parent):
            return [w for w in widgets(parent) if isinstance(w, Gtk.Expander) and not w.has_css_class("tool-action")]

        def response(*messages, prompt=100):
            final = {"done": True, "prompt_eval_count": prompt, "eval_count": 10}
            events = [{"message": m} for m in messages] + [final]
            return b"".join(json.dumps(event).encode() + b"\n" for event in events)

        def tool(name, **args):
            return {"tool_calls": [{"function": {"name": name, "arguments": args}}]}

        window, directory, wait_until = self.open_window()
        window.select_model("b:2")
        wait_until(window.composer.agent_button.get_sensitive)
        window.composer.thinking_button.emit("clicked")
        window.set_workspace(directory.name)
        wait_until(lambda: window.workspace)
        window.workspace.confirmation = "never"
        self.assertTrue(window.composer.thinking_button.get_active())
        (Path(directory.name) / "notes").write_text("private file contents")
        rounds = iter([
            response({"thinking": "**first thought**"}, {"content": "I will "}, {"content": "check."},
                     tool("list_directory", path=".")),
            response({"content": "Found **notes**."}, tool("ask_user", question="Which format?", options=["A", "B"])),
            response({"thinking": "second thought"}, tool("read_file", path="notes"),
                     tool("report_progress", message="Checking the format.")),
            response(tool("ask_user", question="Which language?", options=["English", "Russian"])),
            response({"content": "## Finished"}, prompt=300),
        ])
        self.httpd.reply = lambda _: next(rounds)
        window.composer.insert("Review notes")
        window.send()
        ident = window.chat["id"]
        job = window.jobs[ident]
        wait_until(lambda: job.pending)
        self.assertEqual(job.pending.args["question"], "Which format?")
        self.assertFalse(window.answer.lamp.has_css_class("reasoning"))
        self.assertEqual(window.composer.context_label.get_text(), "Контекст: 110 ток.")
        self.assertIn("first thought", labels(window.answer.flow))
        self.assertIs(self.httpd.body["think"], True)
        self.assertIn("I will check.", labels(window.answer.flow))
        self.assertIn("Found notes.", labels(window.answer.flow))
        card = window.turn.get_last_child()
        entry = next(w for w in widgets(card) if isinstance(w, Gtk.Entry))
        entry.set_text("Custom format")
        window.new_chat()
        window.open_chat(ident)
        card = window.turn.get_last_child()
        entry = next(w for w in widgets(card) if isinstance(w, Gtk.Entry))
        self.assertEqual(entry.get_text(), "Custom format")
        first = window.answer.disclosure
        self.assertTrue(first.get_expanded())
        first.set_expanded(False)
        listing, = actions(window.answer.flow)
        self.assertFalse(listing.get_expanded())
        listing.set_expanded(True)
        self.assertIn("Показано элементов:", listing.get_child().get_text())
        entry.emit("activate")
        wait_until(lambda: job.pending)
        self.assertFalse(first.get_expanded())
        self.assertTrue(window.answer.disclosure.get_expanded())
        self.assertEqual(job.pending.args["question"], "Which language?")
        self.assertIn("Custom format", labels(window.answer.flow))
        card = window.turn.get_last_child()
        option = next(w for w in widgets(card) if isinstance(w, Gtk.Button) and "English" in labels(w))
        option.emit("clicked")
        wait_until(lambda: not window.busy)
        self.assertEqual(window.composer.context_label.get_text(), "Контекст: 310 ток.")
        self.assertEqual(json.loads(self.httpd.body["messages"][-1]["content"]), {"answer": "English"})
        self.assertIs(self.httpd.body["think"], True)
        self.assertEqual([w.get_expanded() for w in thoughts(window.answer.flow)], [False, True])
        self.assertEqual([w.get_expanded() for w in actions(window.answer.flow)], [True, False])
        window.open_chat(ident)
        saved = window.chat["messages"][-1]
        self.assertEqual([s["kind"] for s in saved["steps"]],
                         ["thinking", "content", "action", "content", "question", "thinking", "action",
                          "content", "question", "content"])
        self.assertNotIn("private file contents", str(saved))
        self.assertEqual(saved["content"], "I will check.\n\nFound **notes**.\n\nChecking the format.\n\n## Finished")
        flow = window.answer.flow
        text = labels(flow)
        ordered = ["I will check.", "Показать содержимое папки · . — Выполнено", "Found notes.",
                   "Which format?", "Custom format", "Прочитать файл · notes — Выполнено",
                   "Checking the format.", "Which language?", "English", "Finished"]
        self.assertEqual([s for s in text if s in ordered], ordered)
        expanders = thoughts(flow)
        listing, read = actions(flow)
        self.assertFalse(listing.get_expanded() or read.get_expanded())
        read.set_expanded(True)
        self.assertEqual(read.get_child().get_text(), "Размер: 21 Б")
        self.assertTrue(read.get_child().get_selectable())
        self.assertIn("first thought", text)
        self.assertEqual(len(expanders), 2)
        self.assertTrue(all(w.get_expanded() and w.get_child().has_css_class("thinking-text") for w in expanders))
        tool_labels = [w for w in widgets(flow) if w.has_css_class("tool-text")]
        self.assertEqual(len(tool_labels), 2)
        self.assertFalse(any(w.has_css_class("caption") for w in tool_labels))
        previous = Answer({k: v for k, v in saved.items() if k != "steps"}, False, None)
        self.assertTrue(previous.disclosure.get_expanded())
        self.assertTrue(previous.thinking.has_css_class("thinking-text"))
        self.assertIn("Прочитать файл · notes — Выполнено", labels(previous))
        hidden = Answer(saved, False, None, show_thinking=False)
        self.assertFalse(thoughts(hidden))
        self.assertEqual(len(actions(hidden)), 2)
        self.assertEqual([s for s in labels(hidden) if s in ordered], ordered)
        collapsed = Answer(saved, False, None, expand_thinking=False)
        self.assertFalse(any(w.get_expanded() for w in widgets(collapsed) if isinstance(w, Gtk.Expander)))
        exported = export_markdown(window.chat)
        self.assertIn("Which format?\n\n## Вы\n\nCustom format", exported)
        self.assertNotIn("first thought", exported)
        window.set_workspace(directory.name)
        wait_until(lambda: window.workspace)
        self.httpd.reply = response({"content": "OK"})
        window.composer.insert("Continue")
        window.send()
        wait_until(lambda: not window.busy)
        history = self.httpd.body["messages"]
        self.assertEqual([m["content"] for m in history if m["role"] == "user"],
                         ["Review notes", "Custom format", "English", "Continue"])
        for secret in ("first thought", "private file contents", "workspace_key"):
            self.assertNotIn(secret, str(history))

    @requires_display
    def test_chat_window(self):
        from lantern import agent, dialogs
        from lantern.ui import Adw, Gtk

        window, directory, wait_until = self.open_window()
        self.assertEqual(window.accent, "purple")
        self.assertFalse(window.composer.agent_button.get_sensitive())
        window.store.preferences(accent="green")
        window.update_theme()
        self.assertTrue(window.has_css_class("accent-green"))
        self.assertFalse(window.has_css_class("accent-purple"))
        self.assertIn("b:2", window.models)
        window.select_model("b:2")
        window.composer.insert("Тест")
        window.composer.submit.emit("clicked")
        self.assertTrue(window.busy)
        ident = window.chat["id"]
        window.new_chat()
        wait_until(lambda: not window.jobs)
        window.open_chat(ident)
        self.assertEqual(window.answer.body.get_first_child().get_text(), "Answer")
        self.assertEqual(self.httpd.body["model"], "b:2")
        self.assertNotIn("tools", self.httpd.body)
        window.edit()
        window.composer.set_draft("Изменено")
        window.send()
        wait_until(lambda: not window.busy)
        self.assertEqual(self.httpd.body["messages"], [{"role": "user", "content": "Изменено"}])
        window.retry()
        window.stop()
        self.assertTrue(window.chat["messages"][-1]["stopped"])
        wait_until(window.composer.agent_button.get_sensitive)
        menu = window.composer.agent_menu
        button = window.composer.agent_button
        original = dialogs.choose_folder
        workspace_type = agent.Workspace
        release = threading.Event()

        def slow_workspace(*args, **kwargs):
            release.wait(5)
            return workspace_type(*args, **kwargs)

        agent.Workspace = slow_workspace
        dialogs.choose_folder = lambda parent, title, selected: selected(directory.name)
        try:
            button.popup()
            wait_until(menu.get_visible)
            menu.checks["terminal"].set_active(True)
            self.assertFalse(menu.get_visible())
            self.assertEqual(window.pending_workspace.enabled, {"run_command"})
            window.composer.insert("Без инструментов")
            self.assertFalse(window.composer.submit.get_sensitive())
            window.send()
            self.assertFalse(window.busy)
            button.popup()
            wait_until(menu.get_visible)
            self.assertTrue(menu.footer.get_visible())
            menu.checks["terminal"].set_active(False)
            menu.confirmation.set_selected(1)
            self.assertIsNone(window.workspace)
            button.popdown()
        finally:
            release.set()
            agent.Workspace = workspace_type
            dialogs.choose_folder = original
        wait_until(lambda: window.workspace)
        self.assertFalse(window.workspace.enabled)
        self.assertEqual(window.workspace.confirmation, "files")
        self.assertTrue(window.composer.submit.get_sensitive())
        window.send()
        wait_until(lambda: not window.busy)
        self.assertNotIn("tools", self.httpd.body)
        window.set_workspace(directory.name)
        wait_until(lambda: window.workspace)
        self.httpd.reply = (
            b'{"message":{"tool_calls":[{"function":{"name":"create_file",'
            b'"arguments":{"path":"result.txt","content":"approved"}}}]},"done":true}\n'
        )
        window.composer.insert("Создай файл")
        window.send()
        job = window.jobs[ident]
        wait_until(lambda: job.pending)
        self.assertFalse((Path(directory.name) / "result.txt").exists())
        self.assertIn("tools", self.httpd.body)
        window.new_chat()
        self.assertIsNone(window.workspace)
        window.decide(job, job.pending, True)
        self.assertIsNotNone(job.pending)
        window.open_chat(ident)
        self.httpd.reply = b'{"message":{"content":"Done"},"done":true}\n'
        window.turn.get_last_child().get_last_child().get_last_child().emit("clicked")
        wait_until(lambda: not window.busy)
        self.assertEqual((Path(directory.name) / "result.txt").read_text(), "approved")
        self.assertEqual(self.httpd.body["messages"][-1]["role"], "tool")
        saved = window.store.load(ident)["messages"][-1]
        self.assertEqual(saved["actions"][0]["status"], "Выполнено")
        self.assertEqual(saved["content"], "Done")
        window.composer.terminal_button.emit("clicked")
        terminal = window.terminal
        self.assertTrue(window.pane.get_show_sidebar())
        self.assertIsNone(window.get_visible_dialog())
        wait_until(lambda: "test>" in screen(terminal))
        terminal.console.feed_child(b"echo 'local only'\r")
        wait_until(lambda: "\nlocal only\ntest>" in screen(terminal))
        terminal.console.feed_child(b"draft\x1b[A")
        wait_until(lambda: screen(terminal).endswith("echo 'local only'"))
        terminal.console.feed_child(b"\x1b[B")
        wait_until(lambda: screen(terminal).endswith("draft"))
        self.assertNotIn("run_command", window.workspace.enabled)
        window.toggle_terminal()
        self.assertFalse(window.pane.get_show_sidebar())
        window.toggle_terminal()
        self.assertIs(terminal, window.terminal)
        window.toggle_terminal()
        wait_until(lambda: not window.terminals.get_mapped())
        menu.popup()
        wait_until(menu.get_visible)
        self.assertEqual(menu.confirmation.get_selected(), 0)
        menu.confirmation.set_selected(2)
        self.assertEqual(window.workspace.confirmation, "commands")
        menu.confirmation.set_selected(0)
        menu.checks["terminal"].set_active(True)
        menu.checks["document-open"].set_active(False)
        self.assertIn("run_command", window.workspace.enabled)
        self.assertNotIn("read_file", window.workspace.enabled)
        menu.popdown()

        def terminal_reply(body):
            last = body["messages"][-1]
            if last["role"] != "tool":
                tool = {"name": "terminal_tab", "arguments": {"action": "new"}}
            elif last["tool_name"] == "terminal_tab":
                number = json.loads(last["content"])["tab_id"]
                tool = {"name": "run_command", "arguments": {"command": "echo hidden-value", "tab_id": str(number)}}
            else:
                tab = json.loads(body["messages"][-3]["content"])
                tool = {"name": "run_command", "arguments": {"command": "cat result.txt", "tab_id": tab["tab_id"]}}
            return json.dumps({"message": {"tool_calls": [{"function": tool}]}, "done": True}).encode() + b"\n"

        self.httpd.reply = terminal_reply
        window.store.preferences(default_shell="sh")
        window.composer.insert("Прочитай через терминал")
        window.send()
        job = window.jobs[ident]
        wait_until(lambda: job.pending)
        feedback = json.loads(self.httpd.body["messages"][-1]["content"])
        self.assertEqual(feedback["code"], "invalid_arguments")
        self.assertIn("tab_id", feedback["error"])
        self.assertEqual(job.pending.args["command"], "cat result.txt")
        self.assertNotIn("read_file", [t["function"]["name"] for t in self.httpd.body["tools"]])
        self.assertFalse(window.pane.get_show_sidebar())
        tab_id = job.pending.args["tab_id"]
        agent_terminal = next(p.get_child() for p in window.terminals.pages() if p.get_child().tab)
        self.assertEqual(agent_terminal.tab.id, tab_id)
        self.assertEqual(agent_terminal.shell_name, "sh")
        self.assertIn("· sh", agent_terminal.page.get_title())
        self.assertEqual(job.pending.shell_name, "sh")
        self.assertIn("Выполнить команду sh?", [w.get_text() for w in widgets(window.messages)
                                               if isinstance(w, Gtk.Label)])
        window.store.preferences(default_shell="Bash")
        # Viewing another page during approval cannot change the approved target.
        window.toggle_terminal()
        window.terminals.view.set_selected_page(agent_terminal.page)
        window.terminals.view.set_selected_page(terminal.page)
        self.httpd.reply = b'{"message":{"content":"OK"},"done":true}\n'
        window.turn.get_last_child().get_last_child().get_last_child().emit("clicked")
        wait_until(lambda: not window.busy)
        result = json.loads(self.httpd.body["messages"][-1]["content"])
        self.assertEqual(result, {"output": "approved", "exit_code": 0, "running": False, "tab_id": tab_id})
        self.assertNotIn("local only", str(self.httpd.body))
        self.assertTrue(window.pane.get_show_sidebar())
        self.assertIs(window.terminal, terminal)
        window.terminals.view.set_selected_page(agent_terminal.page)
        wait_until(lambda: "cat result.txt\napproved" in screen(agent_terminal))
        self.assertNotIn("local only", screen(agent_terminal))
        window.terminals.view.set_selected_page(terminal.page)
        self.assertNotIn("approved", screen(terminal))
        self.assertIn("local only", screen(terminal))
        self.assertTrue(screen(terminal).endswith("draft"))
        # A hidden panel still opens on the command's own tab.
        session = job.session
        cancelled = threading.Event()
        window.toggle_terminal()
        window.split.set_show_sidebar(False)
        running = session.run({"command": "echo partial; sleep 30", "tab_id": tab_id}, cancelled)
        self.assertEqual(running["tab_id"], tab_id)
        wait_until(lambda: "partial" in screen(agent_terminal))
        self.assertTrue(window.pane.get_show_sidebar())
        self.assertIs(window.terminal, agent_terminal)
        self.assertTrue(agent_terminal.page.get_loading())
        self.assertFalse(agent_terminal.console.get_input_enabled())
        self.assertTrue(agent_terminal.action.get_visible())
        window.terminals.view.set_selected_page(terminal.page)
        terminal.console.feed_child(b"\x15echo concurrent\r")
        wait_until(lambda: "\nconcurrent\ntest>" in screen(terminal))
        self.assertNotIn("partial", screen(terminal))
        window.terminals.view.set_selected_page(agent_terminal.page)
        opened = session.control({"action": "new"}, cancelled)
        wait_until(lambda: len(window.terminals.pages()) == 3)
        self.assertIs(window.terminal, agent_terminal)
        extra = next(p.get_child() for p in window.terminals.pages()
                     if p.get_child().tab and p.get_child().tab.id == opened["tab_id"])
        self.assertEqual(extra.shell_name, "Bash")
        self.assertEqual(agent_terminal.shell_name, "sh")
        window.store.preferences(default_shell="sh")
        other = session.run({"command": "echo another", **opened}, cancelled)
        self.assertEqual(other["tab_id"], opened["tab_id"])
        wait_until(lambda: not extra.running and not extra.page.get_loading())
        self.assertIs(window.terminal, agent_terminal)
        self.assertTrue(agent_terminal.page.get_loading())
        self.assertFalse(agent_terminal.console.get_input_enabled())
        self.assertTrue(extra.console.get_input_enabled())
        self.assertNotIn("another", screen(agent_terminal))
        self.assertNotIn("partial", screen(extra))
        window.terminals.view.set_selected_page(extra.page)
        wait_until(lambda: "echo another\nanother" in screen(extra))
        snapshot = session.control({"action": "read", "tab_id": tab_id}, cancelled)
        self.assertEqual(snapshot["output"], "partial\n")
        wait_until(lambda: window.terminal is extra)
        window.terminals.view.set_selected_page(agent_terminal.page)
        agent_terminal.action.emit("clicked")
        wait_until(lambda: not agent_terminal.running and agent_terminal.console.get_input_enabled())
        wait_until(lambda: "Остановлено" in screen(agent_terminal))
        window.terminals.view.close_page(extra.page)
        wait_until(lambda: other["tab_id"] not in session.tabs)
        window.terminals.plus.emit("clicked")
        manual = window.terminal
        self.assertIsNone(manual.tab)
        self.assertEqual(manual.shell_name, "sh")
        wait_until(lambda: manual.pid)
        self.assertNotIn("concurrent", screen(manual))
        manual.console.feed_child(b"exit 0\r")
        wait_until(lambda: manual.page not in window.terminals.pages())
        window.terminals.view.set_selected_page(terminal.page)
        window.toggle_terminal()
        wait_until(lambda: not window.terminals.get_mapped())
        self.assertFalse(window.split.get_show_sidebar())
        saved = window.store.load(ident)["messages"][-1]
        self.assertEqual([entry.get("tab_id") for entry in saved["actions"]], [tab_id, None, tab_id])
        self.assertEqual(saved["actions"][1]["name"], "run_command")
        self.assertNotIn("hidden-value", str(saved))
        self.assertNotIn("error", saved)
        self.assertEqual(saved["actions"][-1]["status"], "Выполнено")
        self.assertEqual(saved["actions"][-1]["command"], "cat result.txt")
        new_tab, invalid, command = [w for w in widgets(window.answer.flow) if w.has_css_class("tool-action")]
        self.assertEqual(new_tab.get_child().get_text(), "Оболочка: sh")
        self.assertFalse(command.get_expanded())
        command.set_expanded(True)
        self.assertEqual(command.get_child().get_text(), "cat result.txt")
        self.assertFalse(invalid.get_expanded())
        self.assertNotIn("approved", str(saved))
        self.httpd.reply = (
            b'{"message":{"tool_calls":[{"function":{"name":"edit_file","arguments":'
            b'{"path":"result.txt","edits":[{"old":"app","new":"imp"},{"old":"ed","new":"e"}]}}}]},'
            b'"done":true}\n'
        )
        window.composer.insert("Измени два фрагмента")
        window.send()
        job = window.jobs[ident]
        wait_until(lambda: job.pending)
        self.assertEqual((Path(directory.name) / "result.txt").read_text(), "approved")
        self.httpd.reply = b'{"message":{"content":"Done"},"done":true}\n'
        window.turn.get_last_child().get_last_child().get_last_child().emit("clicked")
        wait_until(lambda: not window.busy)
        self.assertEqual((Path(directory.name) / "result.txt").read_text(), "improve")
        self.assertEqual(json.loads(self.httpd.body["messages"][-1]["content"])["replacements"], 2)
        # A -> B -> A, even with matching basenames, including a reload from SQLite.
        second = Path(directory.name) / Path(directory.name).name
        second.mkdir()
        window.set_workspace(second)
        wait_until(lambda: window.workspace)
        self.assertEqual(terminal.workspace.root, Path(directory.name))
        window.composer.insert("Только во второй папке")
        window.send()
        wait_until(lambda: not window.busy)
        self.assertEqual([m["content"] for m in self.httpd.body["messages"] if m["role"] != "system"],
                         ["Только во второй папке"])
        window.new_chat()
        window.open_chat(ident)
        window.set_workspace(directory.name)
        wait_until(lambda: window.workspace)
        window.composer.insert("Возврат")
        window.send()
        wait_until(lambda: not window.busy)
        prompts = [m["content"] for m in self.httpd.body["messages"] if m["role"] == "user"]
        self.assertEqual(prompts, ["Создай файл", "Прочитай через терминал", "Измени два фрагмента", "Возврат"])
        self.assertNotIn("workspace_key", str(self.httpd.body))

        def language_dialog(title):
            dialogs.preferences(window)
            dialog = window.get_visible_dialog()
            selector = next(w for w in widgets(dialog) if isinstance(w, Adw.ComboRow) and w.get_title() == title)
            return dialog, selector

        def storage_dialog():
            button.popup()
            wait_until(menu.get_visible)
            menu.storage_button.emit("clicked")
            wait_until(window.get_visible_dialog)
            return window.get_visible_dialog()

        folder = window.workspace
        folder.confirmation = "never"
        dialog = storage_dialog()
        dialog.close()
        wait_until(lambda: not window.get_visible_dialog())
        self.assertIs(window.workspace, folder)
        self.assertEqual(folder.confirmation, "never")
        dialog = storage_dialog()
        allow = next(w for w in widgets(dialog) if isinstance(w, Gtk.Button) and w.get_label() == "Разрешить")
        allow.emit("clicked")
        wait_until(lambda: not window.get_visible_dialog() and window.workspace is not None)
        self.assertTrue(window.workspace.full_access)
        self.assertEqual(window.workspace.confirmation, "always")
        self.assertEqual(window.workspace.enabled, folder.enabled)
        self.assertEqual(window.composer.agent_label.get_text(), "Всё хранилище")
        self.assertTrue(menu.storage_mark.get_visible())
        window.composer.insert("Всё хранилище")
        window.send()
        wait_until(lambda: not window.busy)
        self.assertEqual([m["content"] for m in self.httpd.body["messages"] if m["role"] == "user"],
                         ["Всё хранилище"])
        self.assertEqual(window.store.load(ident)["messages"][-2]["workspace_name"], "/")
        window.set_workspace(directory.name)
        wait_until(lambda: window.workspace)
        self.assertEqual(window.workspace.key, folder.key)
        self.assertFalse(menu.storage_mark.get_visible())

        workspace = window.workspace
        window.open_terminal(workspace)
        terminal.console.feed_child(b"ls")
        wait_until(lambda: screen(terminal).endswith("test> ls"))
        files = [{"name": "заметки.txt", "text": "Новый чат"}]
        window.composer.set_draft("Привет", files)
        window.chat["messages"][-1]["stats"] = "12 ток.  ·  7.5 ток./с"
        for title, index, button, expected in [
                ("Язык интерфейса", 1, "Применить", "Agent"),
                ("Interface language", 0, "Apply", "Агент")]:
            dialog, selector = language_dialog(title)
            selector.set_selected(index)
            save = next(w for w in widgets(dialog) if isinstance(w, Gtk.Button) and w.get_label() == button)
            save.emit("clicked")
            wait_until(lambda: not window.get_visible_dialog())
            self.assertEqual(window.composer.agent_label.get_text(), f"{expected} · {workspace.name}")
            self.assertEqual(window.composer.value(), "Привет")
            self.assertEqual(window.composer.files, files)
            self.assertIs(window.workspace, workspace)
            self.assertIs(window.terminal, terminal)
            self.assertTrue(screen(terminal).endswith("test> ls"))
            self.assertEqual(window.chat["id"], ident)
            labels = [w.get_text() for w in widgets(window.messages) if isinstance(w, Gtk.Label)]
            self.assertIn("run_command — " + ("Failed" if index else "Ошибка"), labels)
            invalid = next(w for w in widgets(window.messages) if w.has_css_class("tool-action")
                           and "tab_id" in w.get_child().get_text())
            self.assertEqual(invalid.get_child().get_text(), "tab_id must be a positive integer without quotes." if index
                             else "tab_id должен быть целым числом от 1 без кавычек.")
            if index == 1:
                self.assertIn("12 tokens  ·  7.5 tokens/s", labels)
                self.assertIn(f"sh command · #{tab_id} — Completed", labels)
                menu_labels = [w.get_text() for w in widgets(window.composer.agent_menu) if isinstance(w, Gtk.Label)]
                self.assertIn("Edit files", menu_labels)
                self.assertIn("All storage", menu_labels)
                self.assertNotIn("Thinking", menu_labels)
                self.assertEqual(window.chat["messages"][-1]["stats"], "12 ток.  ·  7.5 ток./с")
        dialog, selector = language_dialog("Язык интерфейса")
        selector.set_selected(1)
        dialog.close()
        wait_until(lambda: not window.get_visible_dialog())
        self.assertEqual(window.store.settings["language"], "ru")
        self.assertEqual(window.composer.placeholder.get_text(), "Напишите сообщение…")
        window.select_model("a:1")
        self.assertIsNone(window.workspace)
        window.connect_server("http://other", {"c": {}}, "c")
        self.assertEqual(window.chat["messages"], [])
        self.assertEqual(window.store.history("http://other"), [])


class TestStore(unittest.TestCase):
    def test_invalid_terminal_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(directory)
            store.preferences(default_shell=["/tmp/shell"], terminal_width=-100)
            store.db.close()
            store = Store(directory)
            self.addCleanup(store.db.close)
            self.assertEqual(store.settings["default_shell"], "Bash")
            self.assertIsNone(store.settings["terminal_width"])

    def test_invalid_ui_scale(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(directory)
            store.preferences(ui_scale=0)
            store.db.close()
            store = Store(directory)
            self.addCleanup(store.db.close)
            self.assertEqual(store.settings["ui_scale"], 110)

    def test_late_context_limit(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(directory)
            chat = dict(server="http://a", title="Test", model="one",
                        messages=[{"role": "assistant", "content": "Answer"}])
            saved = store.save(chat)
            store.rename(chat["id"], "New title")
            self.assertTrue(store.save_context_limit(chat["id"], saved, 4096))
            self.assertEqual(store.load(chat["id"])["title"], "New title")
            self.assertEqual(store.load(chat["id"])["messages"][-1]["context_limit"], 4096)
            chat["messages"][-1] = {"role": "assistant", "content": "Retry"}
            store.save(chat)
            self.assertFalse(store.save_context_limit(chat["id"], saved, 8192))
            self.assertNotIn("context_limit", store.load(chat["id"])["messages"][-1])
            store.db.close()

    def test_language_and_export(self):
        from lantern.i18n import DEFAULT_LANGUAGE, set_language, tr
        self.addCleanup(set_language, DEFAULT_LANGUAGE)
        with tempfile.TemporaryDirectory() as directory:
            store = Store(directory)
            self.assertEqual(store.settings["language"], "ru")
            store.preferences(language="en")
            store.db.close()
            store = Store(directory)
            self.addCleanup(store.db.close)
            self.assertEqual(store.settings["language"], "en")
            set_language(store.settings["language"])
            chat = {"title": "Мой чат", "messages": [
                {"role": "user", "content": "Новый чат", "files": [{"name": "файл.txt"}]}]}
            self.assertEqual(export_markdown(chat), "# Мой чат\n\n## You\n\nНовый чат\n\nAttachment: файл.txt\n")
            self.assertEqual(tr(ollama.error_text(TimeoutError())), "The server timed out. Try again.")

    def test_persistence(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(directory)
            store.select("http://a", "one")
            store.set_thinking_mode("http://a", "one", False)
            store.set_thinking_mode("http://b", "one", True)
            store.preferences(accent="teal", show_thinking=False, expand_thinking=False)
            chat = dict(server="http://a", title="Тест", model="one", messages=[
                {"role": "user", "content": "Задача"},
                {"role": "assistant", "model": "one", "content": "**Ответ**"},
            ])
            store.save(chat)
            store.db.close()
            store = Store(directory)
            self.assertEqual(store.settings["accent"], "teal")
            self.assertFalse(store.settings["show_thinking"])
            self.assertFalse(store.settings["expand_thinking"])
            self.assertIs(store.thinking_mode("http://a", "one"), False)
            self.assertIs(store.thinking_mode("http://b", "one"), True)
            self.assertIsNone(store.thinking_mode("http://a", "two"))
            self.assertEqual(store.settings["models"]["http://a"], "one")
            store.select("http://b", "two")
            self.assertFalse(store.history("http://b"))
            self.assertEqual(len(store.history("http://a")), 1)
            self.assertIn("## one\n\n**Ответ**", export_markdown(store.load(chat["id"])))
            store.delete(chat["id"])
            self.assertFalse(store.history("http://a"))
            store.db.close()
