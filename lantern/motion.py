"""Short, frame-clock driven transitions for sending a chat message."""

from math import exp

from .ui import Gdk, Gtk, Pango, column
from gi.repository import Graphene, Gsk


# Milliseconds from the first frame of the welcome transition.
SCENERY_GONE = 200
LIGHT_PEAK = 360
LAMP_LANDED = 720


def smooth(t):
    t = min(1, max(0, t))
    return t * t * (3 - 2 * t)


def point(x, y):
    return Graphene.Point().init(x, y)


def glow_stops():
    stops = []
    for offset, color in [(0, "#fffff2ff"), (.05, "#fff8cfe0"), (.12, "#ffda7982"),
                          (.28, "#ffc35649"), (.6, "#ffb4521c"), (1, "#ffa74600")]:
        rgba = Gdk.RGBA()
        rgba.parse(color)
        stop = Gsk.ColorStop()
        stop.offset, stop.color = offset, rgba
        stops.append(stop)
    return stops


class SendOverlay(Gtk.Overlay):
    """Draw the actual prompt above the scroller while it leaves the composer."""

    def __init__(self, content, scroller):
        super().__init__(child=content, overflow=Gtk.Overflow.HIDDEN)
        self.scroller = scroller
        self.adj = scroller.get_vadjustment()
        self.active = False
        self.scrolling = False
        self.slot = self.intro = self.lamp = self.destination = self.draft = None
        self.connect("unmap", lambda *_: self.stop())

    def begin(self, composer, lamp):
        self.stop()
        if not self.get_mapped() or not self.get_settings().props.gtk_enable_animations:
            return
        has_text = bool(composer.buffer.get_char_count())
        source = composer.input_scroll if has_text else composer.attachments
        ok, self.origin = source.compute_point(self, point(0, 0))
        if not ok:
            return
        self.text_offset = point(0, 0)
        if has_text:
            baseline = composer.text.create_pango_layout("Ag").get_baseline() / Pango.SCALE
            _, self.text_offset = composer.text.compute_point(
                source, point(0, composer.text.get_top_margin() + baseline))
        self.draft = Gtk.WidgetPaintable.new(source).get_current_image()
        self.placeholder = composer.placeholder
        self.placeholder.set_opacity(0)
        if lamp and lamp.get_mapped():
            # Cross-fade to the lamp alone so its brightness stays constant
            # while the mountains, trees and welcome controls disappear.
            self.intro = Gtk.WidgetPaintable.new(self.scroller).get_current_image()
            self.lamp = Gtk.WidgetPaintable.new(lamp).get_current_image()
            _, self.lamp_origin = lamp.compute_point(self, point(0, 0))
            self.stops = glow_stops()
        self.duration = LAMP_LANDED if self.intro else 420
        self.elapsed = self.velocity = 0
        self.previous = None
        self.active = True
        self.callback = self.add_tick_callback(self.frame)

    def place(self, bubble):
        # A fast reply can rebuild the chat mid-flight. Always use the current
        # widgets and their real allocation, including attachments and wrapping.
        self.slot = column(opacity=0, can_target=False)
        self.slot.append(bubble)
        return self.slot

    def aim_at(self, lamp):
        # A reply can be rebuilt while the lamp is moving. Keep its space
        # allocated, but only draw the travelling copy until it arrives.
        self.destination = lamp
        lamp.add_css_class("lamp-flying")

    def reveal_reply(self, opacity=None):
        # A reply and its approval card can arrive before the prompt lands.
        if not self.slot:
            return
        if opacity is None:
            # Leave room for the travelling lamp before fading in the name.
            fade_ms = 115 if self.destination else 140
            opacity = smooth(1 - (self.duration - self.elapsed) / fade_ms)
        child = self.slot.get_next_sibling()
        while child:
            child.set_opacity(opacity)
            child.set_can_target(opacity > .5)
            child = child.get_next_sibling()

    def land(self):
        self.placeholder.set_opacity(1)
        if self.slot:
            self.slot.set_opacity(1)
            self.slot.set_can_target(True)
        if self.destination:
            self.destination.remove_css_class("lamp-flying")
        self.reveal_reply(1)
        self.slot = self.intro = self.lamp = self.destination = self.draft = None
        self.queue_draw()

    def stop(self):
        if not self.active:
            return
        self.active = False
        self.remove_tick_callback(self.callback)
        self.land()

    def frame(self, widget, clock):
        now = clock.get_frame_time()
        dt = (now - self.previous) / 1000 if self.previous is not None else 0
        self.previous = now
        self.elapsed += dt
        # Critically damped motion follows a moving bottom without restarting
        # the scroll when new response text arrives or the input shrinks.
        target = self.adj.get_upper() - self.adj.get_page_size()
        offset = self.adj.get_value() - target
        rate = .022
        decay = exp(-rate * dt)
        step = (self.velocity + rate * offset) * dt
        self.velocity = (self.velocity - rate * step) * decay
        remaining = (offset + step) * decay
        settled = abs(remaining) < .5
        self.scrolling = True
        self.adj.set_value(target if settled else target + remaining)
        self.scrolling = False
        if self.elapsed >= self.duration:
            if self.slot:
                self.land()
            self.active = not settled
            return self.active
        self.placeholder.set_opacity(smooth((self.elapsed - 65) / 110))
        self.reveal_reply()
        self.queue_draw()
        return True

    def do_snapshot(self, snapshot):
        Gtk.Overlay.do_snapshot(self, snapshot)
        if not self.active or not self.slot:
            return
        _, view = self.scroller.compute_bounds(self)
        if self.destination:
            self.draw_light(snapshot, view)

        # Draw once, outside the viewport clip, then hand the bubble back to
        # the normal chat layout at exactly the same position.
        bubble = self.slot.get_first_child()
        _, slot = self.slot.compute_point(self, point(0, 0))
        # Match the first baseline even though the sent message has more leading.
        prompt = bubble.prompt_anchor
        baseline = prompt.get_layout().get_baseline() / Pango.SCALE if isinstance(prompt, Gtk.Label) else 0
        _, anchor = prompt.compute_point(self, point(0, baseline))
        t = min(1, self.elapsed / self.duration)
        # If the user sent from far up in history, the destination may still
        # be below the viewport. Never let it pull the text down off screen.
        bottom = view.get_y() + view.get_height()
        x0 = self.origin.x + self.text_offset.x
        y0 = self.origin.y + self.text_offset.y
        x = x0 + (anchor.x - x0) * smooth(t)
        # Keep the prompt below the lantern at peak brightness.
        rise = smooth(t ** (1.65 if self.intro else .84))
        y = y0 + (min(bottom, anchor.y) - y0) * rise
        clip = Graphene.Rect().init(0, view.get_y(), self.get_width(),
                                    view.get_height() + (self.get_height() - bottom) * (1 - smooth(t)))
        snapshot.push_clip(clip)
        if self.elapsed < 130:
            snapshot.push_cross_fade(smooth(self.elapsed / 130))
            self.paint(snapshot, self.draft, x - self.text_offset.x, y - self.text_offset.y)
            snapshot.pop()
        snapshot.save()
        snapshot.translate(point(x + slot.x - anchor.x, y + slot.y - anchor.y))
        self.slot.snapshot_child(bubble, snapshot)
        snapshot.restore()
        if self.elapsed < 130:
            snapshot.pop()
        snapshot.pop()

    @staticmethod
    def paint(snapshot, image, x, y, size=None):
        snapshot.save()
        snapshot.translate(point(x, y))
        image.snapshot(snapshot, size or image.get_intrinsic_width(), size or image.get_intrinsic_height())
        snapshot.restore()

    def draw_light(self, snapshot, view):
        ms = self.elapsed
        snapshot.push_clip(view)
        if ms < SCENERY_GONE:
            snapshot.push_cross_fade(smooth(ms / SCENERY_GONE))
            self.paint(snapshot, self.intro, view.get_x(), view.get_y())
            snapshot.pop()
            self.paint(snapshot, self.lamp, self.lamp_origin.x, self.lamp_origin.y)
            snapshot.pop()
        else:
            # Follow the live allocation, including scrolling and line wrapping.
            _, dest = self.destination.compute_bounds(self)
            flight = (ms - LIGHT_PEAK) / (LAMP_LANDED - LIGHT_PEAK)
            travel = smooth(flight)
            # Reach the left margin first so that even a wide prompt can
            # pass the lamp on its way up in a narrow window.
            across = smooth(flight / min(.84, .55 + view.get_width() / 3600))
            start = self.lamp.get_intrinsic_width()
            size = start + (dest.get_width() - start) * across
            x = self.lamp_origin.x + (dest.get_x() - self.lamp_origin.x) * across
            y = self.lamp_origin.y + (dest.get_y() - self.lamp_origin.y) * travel
            y -= 4 * travel * (1 - travel) * min(26, view.get_height() * .06)
            self.paint(snapshot, self.lamp, x, y, size)
            light = point(x + size / 2, y + size * .57)
            power = smooth((ms - SCENERY_GONE) / (LIGHT_PEAK - SCENERY_GONE))
            brightness = power * (1 - travel)
            radius = (100 + min(312, view.get_width() * .42) * power) * size / start
            snapshot.push_opacity(brightness)
            snapshot.append_radial_gradient(view, light, radius, radius, 0, 1, self.stops)
            snapshot.pop()
        snapshot.pop()
