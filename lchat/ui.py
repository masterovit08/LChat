from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk, Pango

from .i18n import tr
from . import APP_ID

ART = Path(__file__).parent / "art"
VERTICAL = Gtk.Orientation.VERTICAL
CENTER = Gtk.Align.CENTER
START = Gtk.Align.START
END = Gtk.Align.END

ACCENTS = {
    "system": "Как в системе", "blue": "Синий", "teal": "Бирюзовый",
    "green": "Зелёный", "yellow": "Жёлтый", "orange": "Оранжевый",
    "red": "Красный", "pink": "Розовый", "purple": "Фиолетовый", "slate": "Серо-синий",
}


def column(spacing=0, **kwargs):
    return Gtk.Box(orientation=VERTICAL, spacing=spacing, **kwargs)


def row(spacing=0, **kwargs):
    return Gtk.Box(spacing=spacing, **kwargs)


def clear(box):
    while child := box.get_first_child():
        box.remove(child)


def label(text, *classes, **kwargs):
    return Gtk.Label(label=text, xalign=0, css_classes=list(classes), **kwargs)


def truncated(text, *classes):
    return label(text, *classes, ellipsize=Pango.EllipsizeMode.END, hexpand=True)


def icon(name, size=None):
    if name in ("bulb", "code", "compare", "tune", "chat", "logo", "terminal"):
        filename = APP_ID + ".svg" if name == "logo" else name + "-symbolic.svg"
        image = Gtk.Image.new_from_file(str(ART / filename))
    else:
        image = Gtk.Image.new_from_icon_name(name + "-symbolic")
    if name == "logo":
        image.add_css_class("brand-art")
    if size is not None:
        image.set_pixel_size(size)
    else:
        image.add_css_class("ui-icon")
    return image


def button(name, tip, action, *classes):
    b = Gtk.Button(child=icon(name), tooltip_text=tip, valign=CENTER,
                   css_classes=list(classes or ("flat",)))
    b.connect("clicked", lambda _: action())
    return b


def scroll(child, **kwargs):
    return Gtk.ScrolledWindow(child=child, hscrollbar_policy=Gtk.PolicyType.NEVER, **kwargs)


def clipboard(widget, text):
    widget.get_clipboard().set(text)
    widget.set_child(icon("object-select"))
    GLib.timeout_add(1500, lambda: widget.set_child(icon("edit-copy")))


def copy_button(text):
    b = button("edit-copy", tr("Копировать"), lambda: clipboard(b, text), "flat", "compact")
    return b
