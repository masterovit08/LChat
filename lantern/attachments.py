"""Prepare user-selected attachments off the GTK thread."""

import base64
import hashlib
import threading
from collections import OrderedDict
from pathlib import Path

import gi

gi.require_version("Gly", "2")
gi.require_version("GlyGtk4", "2")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Gdk, GdkPixbuf, Gio, GLib, Gly, GlyGtk4

from .i18n import tr


MAX_FILES = 4
MAX_IMAGE = 8 * 1024 * 1024
MAX_FILE = 256 * 1024
PREVIEW_SIZE = 96
PREVIEW_CACHE = OrderedDict()
PREVIEW_LOCK = threading.Lock()
PREVIEW_LIMIT = 48


def encoded(data):
    return base64.b64encode(data).decode("ascii")


def scaled_texture(data):
    stream = Gio.MemoryInputStream.new_from_bytes(GLib.Bytes.new(data))
    pixbuf = GdkPixbuf.Pixbuf.new_from_stream_at_scale(stream, PREVIEW_SIZE, PREVIEW_SIZE, True)
    return Gdk.Texture.new_for_pixbuf(pixbuf)


def cache_preview(text, data):
    key = hashlib.sha256(text.encode("utf-8")).digest()
    try:
        texture = scaled_texture(data)
    except (GLib.Error, ValueError):
        return
    with PREVIEW_LOCK:
        PREVIEW_CACHE[key] = texture
        PREVIEW_CACHE.move_to_end(key)
        while len(PREVIEW_CACHE) > PREVIEW_LIMIT:
            PREVIEW_CACHE.popitem(last=False)


def preview(text):
    """Small image for a draft or sent message, shared between both views."""
    key = hashlib.sha256(text.encode("utf-8")).digest()
    with PREVIEW_LOCK:
        if key in PREVIEW_CACHE:
            PREVIEW_CACHE.move_to_end(key)
            return PREVIEW_CACHE[key]
    try:
        data = base64.b64decode(text, validate=True)
        texture = scaled_texture(data)
    except (GLib.Error, ValueError):
        return None
    with PREVIEW_LOCK:
        PREVIEW_CACHE[key] = texture
        while len(PREVIEW_CACHE) > PREVIEW_LIMIT:
            PREVIEW_CACHE.popitem(last=False)
    return texture


def image_item(name, texture, original=None):
    if texture.get_width() * texture.get_height() > 40_000_000:
        raise ValueError(tr("Изображение превышает 40 мегапикселей"))
    data = original if original is not None else texture.save_to_png_bytes().get_data()
    if len(data) > MAX_IMAGE:
        raise ValueError(tr("Размер изображения ограничен 8 МБ"))
    text = encoded(data)
    cache_preview(text, data)
    return {"name": name, "image": text}


def read_file(file):
    location = file.get_path()
    if not location:
        raise ValueError(tr("Выберите локальный файл"))
    path = Path(location)
    if not path.is_file():
        raise ValueError(tr("Можно читать только обычные файлы."))
    with path.open("rb") as stream:
        data = stream.read(MAX_IMAGE + 1)

    mime, _ = Gio.content_type_guess(None, data[:4096])
    if mime.startswith("image/") and mime != "image/svg+xml":
        if len(data) > MAX_IMAGE:
            raise ValueError(tr("Размер изображения ограничен 8 МБ"))
        try:
            image = Gly.Loader.new_for_bytes(GLib.Bytes.new(data)).load()
            if image.get_width() * image.get_height() > 40_000_000:
                raise ValueError(tr("Изображение превышает 40 мегапикселей"))
            texture = GlyGtk4.frame_get_texture(image.next_frame())
        except GLib.Error as exc:
            raise ValueError(tr("Не удалось открыть изображение")) from exc
        # Preserve the original bytes for formats already supported by Ollama.
        original = data if mime in ("image/png", "image/jpeg", "image/webp") else None
        return image_item(path.name, texture, original)

    if len(data) > MAX_FILE:
        raise ValueError(tr("Размер файла ограничен 256 КБ"))
    if b"\x00" not in data:
        try:
            return {"name": path.name, "text": data.decode("utf-8-sig")}
        except UnicodeDecodeError:
            pass
    return {"name": path.name, "binary": encoded(data)}
