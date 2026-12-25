"""The small recording indicator that appears in a screen corner without taking focus."""

import math
import os
import sys

from PyQt6.QtCore import Qt, QTimer, QRectF, QPointF
from PyQt6.QtGui import QColor, QCursor, QFont, QPainter, QPainterPath, QPen, QFontMetrics
from PyQt6.QtWidgets import QWidget, QApplication

from . import mac_window
from . import theme
from .i18n import t

BARS = 22
HEIGHT = 48
NOTE_HEIGHT = 18   # a line under a recording that says what came with it
NOTE_LINES = 2     # how many of them a note may take before it is elided
MIN_WIDTH = 210
MAX_WIDTH = 460
ERROR_HEIGHT = 58   # a failure's two lines
MARGIN = 28
GAP = 10        # between two indicators sharing a corner
FOLLOW_EVERY = 8   # ticks between two looks for the pointer: about four a second
# How long a recording may go without its first block of sound before the
# indicator says the microphone is still opening. See Overlay.opening.
OPENING_AFTER_MS = 250

STATE_ROLES = {"recording": "rec", "asking": "ask", "meeting": "rec", "busy": "accent",
               "done": "ok", "warning": "warn", "error": "err"}
LIVE = ("recording", "asking", "meeting")


# KWin's interface, kept once one has been built. See _compositor_screen.
_kwin = None


def _compositor_screen():
    """The screen KWin says the session is on, or None where nothing says.

    Wayland tells a client where the pointer is only while it is over one of
    that client's own windows, and the indicator is never under the pointer, so
    QCursor.pos() answers with a stale point or, when the pointer has never
    been over a window of ours, with the origin. Either way the indicator lands
    in the corner of whichever screen holds 0,0 instead of the one being worked
    on, and on a two-monitor desk that is the wrong screen most of the time.
    KWin does know, and it names outputs the way Qt names screens, by
    connector, natively and through XWayland alike. No other Wayland desktop
    answers this, so the rest are left with the pointer, which is right on X11
    and wrong on Wayland exactly as before.

    What it answers with is the active output, which is the one under the
    pointer only where Plasma is set to let the active screen follow the mouse.
    Under the default, click to focus, it is the focused window's screen, so
    the indicator lands where the typing is going rather than where the mouse
    was left. Which is why nothing here, and nothing in the settings window,
    promises the pointer.
    """
    global _kwin
    if _kwin is None or not _kwin.isValid():
        # Which also leaves macOS and Windows out, where nothing sets it and
        # the pointer can be asked where it is like anywhere else.
        desktop = os.environ.get("XDG_CURRENT_DESKTOP", "").lower()
        if "kde" not in desktop and "plasma" not in desktop:
            return None
        try:
            from PyQt6.QtDBus import QDBusConnection, QDBusInterface
            _kwin = QDBusInterface("org.kde.KWin", "/KWin", "org.kde.KWin",
                                   QDBusConnection.sessionBus())
        except Exception:
            return None
        if not _kwin.isValid():
            return None
        # A compositor busy enough not to answer in a fifth of a second is one
        # the indicator should stop waiting for, not one it should freeze with.
        _kwin.setTimeout(200)
    answer = _kwin.call("activeOutputName").arguments()
    name = answer[0] if answer else ""
    return next((item for item in QApplication.screens() if item.name() == name),
                None)


def active_screen():
    """The screen being worked on: KWin's answer, else the pointer's, else
    the primary one. What a window opened from the tray should come up on."""
    return (_compositor_screen()
            or QApplication.screenAt(QCursor.pos())
            or QApplication.primaryScreen())


class Overlay(QWidget):
    """One indicator. Give it `below` and it stacks on top of that one instead
    of covering it, which is what lets a dictation and a command to the agent be
    under way at the same time and still both be visible."""

    def __init__(self, corner="bottom-left", below=None, dismissable=False,
                 screen_name="", follow_pointer=False, theme_name=theme.DEFAULT):
        super().__init__(None)
        self.set_theme(theme_name)
        self.corner = corner
        self.screen_name = screen_name
        # Whether it goes on following the pointer once it is up, rather than
        # settling on the screen it appeared on.
        self.follow_pointer = follow_pointer
        self.below = below
        # A job that can run for ten minutes should not have to be watched for
        # ten minutes. Clicking such an indicator puts the progress away; the
        # work carries on and its result still shows up.
        self.dismissable = dismissable
        self.muted = False
        self._stacked = False
        # A pause is not a state of its own: what is on screen is still the
        # recording, held. Keeping it beside the state is what lets the ribbon
        # stay where the pause found it instead of being cleared and rebuilt.
        self.paused = False
        # A recording is on screen from the key press, but the microphone only
        # hears anything once the capture program has opened it. Where that is
        # at once there is nothing to say: parec hands over its first block
        # within a tenth of a second. Where it is not (about a second on
        # Windows, where ffmpeg asks DirectShow for the device every time) the
        # ribbon says it is opening rather than pulsing, or the words spoken
        # into that second are lost while the indicator says they are being
        # taken down. `heard` is the first block having arrived, `opening` the
        # wait for it having gone on long enough to be said.
        self.heard = True
        self.opening = False
        self.state = "idle"
        self.message = ""
        self.note = ""   # a line under a recording; see set_note
        # Under a failure's title: why, and what can be done about it.
        self.reason = self.remedy = ""
        self.levels = [0.0] * BARS
        self.levels2 = [0.0] * BARS   # the other side, while a meeting records
        self.seconds = 0.0
        self._phase = 0.0
        self._concealed = True
        self._shown_on = ""   # the screen it was last put on, by name
        self._looks = 0       # ticks since the pointer was last looked for

        flags = (
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        if sys.platform not in ("darwin", "win32"):
            # It is the window manager that would otherwise move this out of
            # the corner. macOS has no such hint, and Qt warns about it;
            # Windows places tool windows where they ask to be anyway.
            flags |= Qt.WindowType.X11BypassWindowManagerHint
        # One that can be clicked away has to receive the click, which means it
        # also swallows one aimed at whatever is underneath it. The rest stay
        # transparent to the mouse, as an indicator should be. It has to be this
        # flag and not WA_TransparentForMouseEvents: on a top-level window the
        # attribute only makes Qt drop the event it already took, so the click
        # never reaches the window below. The flag is the one that tells the
        # display server the window has no input region at all. It is read when
        # the window is created and cannot be turned off later without the
        # window being torn down and built again. Concealed indicators are
        # unmapped in _conceal so they cannot intercept clicks.
        if dismissable:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            # It is never the active window, which is where Qt keeps tooltips.
            self.setAttribute(Qt.WidgetAttribute.WA_AlwaysShowToolTips)
        else:
            flags |= Qt.WindowType.WindowTransparentForInput
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.resize(MIN_WIDTH, HEIGHT)

        self._anim = QTimer(self)
        self._anim.setInterval(33)
        self._anim.timeout.connect(self._tick)

        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self._conceal)

        self._opening_timer = QTimer(self)
        self._opening_timer.setSingleShot(True)
        self._opening_timer.setInterval(OPENING_AFTER_MS)
        self._opening_timer.timeout.connect(self._still_opening)

    # ---- public API --------------------------------------------------

    def show_recording(self, asking=False):
        """The same ribbon either way, in a different colour when what is being
        recorded is a command for Claude rather than something to paste."""
        self.state = "asking" if asking else "recording"
        self.message = ""
        self.note = ""
        self.seconds = 0.0
        self.levels = [0.0] * BARS
        self.paused = False
        self.heard = False
        self.opening = False
        self.muted = False   # a new run starts visible, whatever the last one did
        self._hide_timer.stop()
        self._appear()
        self._opening_timer.start()

    def set_note(self, note):
        """A short line under the recording's ribbon, gone with the recording.

        A question about the selection says here what was read, while there
        is still time to cancel before anything is sent.
        """
        self.note = note
        if self.state in LIVE and not self._concealed:
            self._resize_to_content()
            self._reposition()
        self.update()

    def show_meeting(self):
        """Both channels at once: your voice up, the other side down."""
        self.state = "meeting"
        self.message = ""
        self.seconds = 0.0
        self.levels = [0.0] * BARS
        self.levels2 = [0.0] * BARS
        self.paused = False
        # Its levels come through push_levels, and it runs for an hour: one
        # second at the start of it is not what gets lost.
        self.heard = True
        self.opening = False
        self._opening_timer.stop()
        self._hide_timer.stop()
        self._appear()

    def show_busy(self, message):
        # Muted: the stages keep arriving and are simply not drawn. The state is
        # left alone as well, so nothing repaints the box back onto the screen.
        if self.muted:
            self.message = message
            return
        self.state = "busy"
        self.message = message
        self._hide_timer.stop()
        self._appear()

    def show_done(self, message="", msec=2000):
        self._finish("done", message, msec)

    def show_warning(self, message, msec=9000):
        """Finished, but something the user should know about went wrong."""
        self._finish("warning", message, msec)

    def show_error(self, message, msec=6000, title="", remedy=""):
        """A failure. With a `title` (what failed) the message goes under it,
        smaller, followed by the `remedy`, which is never the part cut off."""
        self._finish("error", title or message, msec, message if title else "", remedy)

    def _finish(self, state, message, msec, reason="", remedy=""):
        """An outcome always shows, even one that was told to be quiet: waving
        the progress away asks not to be watched, not to be kept in the dark."""
        self.muted = False
        self.reason, self.remedy = reason, remedy
        self.state = state
        self.message = message
        self._appear()
        self._hide_timer.start(msec)

    def dismiss(self):
        self._hide_timer.stop()
        self._conceal()

    def mousePressEvent(self, event):
        # Only a job in progress can be waved away. A recording is short and
        # ending it by accident would cost the words; an outcome goes on its own.
        if self.dismissable and self.state == "busy":
            self.muted = True
            self.dismiss()
        event.accept()

    @property
    def showing(self):
        """Visible and actually painting something."""
        return self.isVisible() and not self._concealed

    def push_level(self, level):
        if not self.heard:
            # The first block of sound: from here on the microphone is hearing.
            self.heard = True
            self._opening_timer.stop()
            self._set_opening(False)
        self.levels = self.levels[1:] + [level]

    def push_levels(self, mine, theirs):
        self.levels = self.levels[1:] + [mine]
        self.levels2 = self.levels2[1:] + [theirs]

    def set_seconds(self, seconds):
        self.seconds = seconds

    def set_paused(self, paused):
        """Held, or taking sound in again.

        Everything about the ribbon says a recording is running: a dot that
        pulses, bars that move, a clock that counts. A pause that only stopped
        the sound would leave all three saying the words are still going in, so
        it is the ribbon that has to say otherwise.
        """
        self.paused = bool(paused)
        self._say_state()
        self.update()

    # ---- internals -----------------------------------------------------

    def _still_opening(self):
        """No sound yet and the wait is long enough to notice: say so."""
        if not self.heard and self.state in LIVE:
            self._set_opening(True)

    def _set_opening(self, opening):
        if opening == self.opening:
            return
        self.opening = opening
        # A recording stopped before any sound came has moved on to another
        # state, which has its own words and its own width.
        if self.state not in LIVE:
            return
        self._say_state()
        if not self._concealed:
            self._resize_to_content()
            self._reposition()
        self.update()

    def _say_state(self):
        """The indicator's state in words, for a screen reader: its name is
        the state, its description the message. Set on a transition only,
        never per frame or per tick of the clock. PyQt6 wraps none of Qt's
        accessibility event classes, so the announcement is the name-change
        event Qt raises itself whenever the name changes."""
        names = {"recording": t("Recording"), "asking": t("Recording a command"),
                 "meeting": t("Recording a meeting"), "busy": t("Working"),
                 "done": t("Done"), "warning": t("Warning"), "error": t("Failed")}
        name = names.get(self.state, "")
        if self.opening and self.state in LIVE:
            name = t("Opening the microphone…")
        if self.paused and self.state in LIVE:
            name = t("Paused")
        description = self.message or self.note
        if self._explained:
            # The title is the state already.
            name = f"{self.message}. {self.reason} {self.remedy}".strip()
        elif name and description and self.state not in LIVE:
            name = f"{name}. {description}"
        if self.accessibleDescription() != description:
            self.setAccessibleDescription(description)
        if name and self.accessibleName() != name:
            self.setAccessibleName(name)

    def _appear(self):
        self._say_state()
        self.setToolTip(t("Hide; the work goes on") if self._can_dismiss else "")
        self._resize_to_content()
        self._reposition()
        if not self.isVisible():
            self.show()
        if sys.platform == "darwin":
            # After show(), because the window it works on does not exist until
            # then, and every time, because a window Qt rebuilt has the setting
            # again at its default.
            mac_window.keep_on_screen(self)
        if self._concealed:
            self.raise_()
            self._concealed = False
        if not self._anim.isActive():
            self._anim.start()

    def _conceal(self):
        """Unmap the window so bare X11 desktops do not show a black rectangle."""
        self._anim.stop()
        self.state = "hidden"
        self._concealed = True
        self.hide()

    def _resize_to_content(self):
        height = HEIGHT
        if self.state in LIVE:
            # A meeting runs long enough to need an hours field.
            width = MIN_WIDTH + (24 if self.state == "meeting" else 0)
            if self.opening:
                metrics = QFontMetrics(self._label_font())
                width = max(width, min(MAX_WIDTH, metrics.horizontalAdvance(
                    t("Opening the microphone…")) + 76))
            if self.note:
                metrics = QFontMetrics(self._note_font())
                lines = self._note_lines()
                width = max(width, min(MAX_WIDTH, 32 + max(
                    metrics.horizontalAdvance(line) for line in lines)))
                height += NOTE_HEIGHT * len(lines)
        else:
            metrics = QFontMetrics(self._label_font())
            extra = 76 + (18 if self._can_dismiss else 0)
            wanted = metrics.horizontalAdvance(self.message)
            if self._explained:
                wanted = max(wanted, QFontMetrics(self._note_font()).horizontalAdvance(
                    f"{self.reason} {self.remedy}".strip()))
                height = ERROR_HEIGHT
            width = max(MIN_WIDTH, min(MAX_WIDTH, wanted + extra))
        self.resize(width, height)

    def _screen(self):
        """The screen this indicator belongs on right now.

        The one the settings name, or, when none is named or it is not plugged
        in right now, where the user actually is. Names are connector names on
        X11 and model names on macOS, where two identical monitors can share
        one; the first then wins.

        One stacking on another belongs on that one's screen and nowhere else.
        Asked for itself it would answer where the user is now, which is not
        where the ribbon it stacks on was put a minute ago, and the pair would
        end up a monitor apart with this one raised over nothing.
        """
        if self.below is not None and self.below.showing:
            under = next((item for item in QApplication.screens()
                          if item.name() == self.below._shown_on), None)
            if under is not None:
                return under
        named = next(
            (item for item in QApplication.screens() if item.name() == self.screen_name),
            None,
        )
        return named or active_screen()

    def _wandered_off(self):
        """Whether the pointer has left the screen the indicator is on.

        Only asked while it is following, and only every few ticks: the answer
        costs a word with the compositor, and a hand moving a mouse across a
        desk is slow next to a 33 ms ribbon. Every tick for one that stacks on
        another, where the answer is free and waiting a third of a second for
        it would leave the pair split over two monitors for that long.
        """
        if not self.follow_pointer or self.screen_name:
            return False
        if self.below is None or not self.below.showing:
            self._looks = (self._looks + 1) % FOLLOW_EVERY
            if self._looks:
                return False
        return self._screen().name() != self._shown_on

    def _reposition(self):
        screen = self._screen()
        self._shown_on = screen.name()
        area = screen.availableGeometry()
        left = "left" in self.corner
        top = "top" in self.corner
        self._stacked = self.below is not None and self.below.showing
        # Stack away from the edge the corner sits on, so the pair grows into the
        # screen rather than off it.
        step = (self.below.height() + GAP) if self._stacked else 0
        x = area.left() + MARGIN if left else area.right() - self.width() - MARGIN
        y = (area.top() + MARGIN + step if top
             else area.bottom() - self.height() - MARGIN - step)
        self.move(int(x), int(y))

    def _tick(self):
        self._phase += 0.12
        # The one underneath can come and go while this one is up; drop back to
        # the corner when it does rather than leaving a gap where it was. And
        # the screen under the pointer can change while it is up too.
        moved = self.below is not None and self.below.showing != self._stacked
        if moved or self._wandered_off():
            self._reposition()
        if self.state in LIVE and not self.paused:
            # keep the ribbon moving even through a pause in speech
            self.levels = self.levels[1:] + [self.levels[-1] * 0.72]
            if self.state == "meeting":
                self.levels2 = self.levels2[1:] + [self.levels2[-1] * 0.72]
        self.update()

    def _label_font(self):
        font = QFont(self.font())
        font.setPointSizeF(10.5)
        return font

    def _note_font(self):
        font = QFont(self.font())
        font.setPointSizeF(9.0)
        return font

    # ---- painting --------------------------------------------------

    def set_theme(self, name):
        self.colors = {key: QColor(value) for key, value in theme.palette(name).items()}
        # What is recorded has its colours in the theme (rec, ask, them).
        states = (dict(ok="#187B4B", err="#BD2735", warn="#946000") if name == "light" else
                  dict(ok="#50CD8C", err="#F0645A", warn="#F0B450"))
        self.colors.update({key: QColor(value) for key, value in states.items()})
        self.update()

    def paintEvent(self, _event):
        if self.state == "hidden":
            return  # translucent window, nothing drawn means nothing shown

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(0.5, 0.5, self.width() - 1, self.height() - 1)

        path = QPainterPath()
        path.addRoundedRect(rect, 12, 12)
        painter.fillPath(path, self.colors["base"])
        painter.setPen(QPen(self.colors["border"], 1))
        painter.drawPath(path)

        accent = self.colors[STATE_ROLES.get(self.state, "muted")]
        if self._held:
            accent = self.colors["warn"]
        self._draw_indicator(painter, accent)

        if self.state in LIVE:
            if self.opening:
                self._draw_message(painter, t("Opening the microphone…"))
            else:
                self._draw_waveform(painter, accent)
                self._draw_time(painter)
            if self.note:
                self._draw_note(painter)
        elif self._explained:
            self._draw_failure(painter)
        else:
            self._draw_message(painter)
            if self._can_dismiss:
                self._draw_dismiss(painter)

    @property
    def _explained(self):
        """A failure with its reason on a line of its own."""
        return self.state == "error" and bool(self.reason)

    @property
    def _held(self):
        """A recording that is paused. Nothing else can be."""
        return self.paused and self.state in LIVE

    def _draw_indicator(self, painter, accent):
        cx, cy = 26.0, HEIGHT / 2
        painter.setPen(Qt.PenStyle.NoPen)
        if self._held:
            # The two bars everything that plays sound uses, and no glow: a
            # pulse is what says a recording is live.
            painter.setBrush(accent)
            for offset in (-4.4, 1.4):
                painter.drawRoundedRect(
                    QRectF(cx + offset, cy - 6.5, 3.0, 13.0), 1.2, 1.2
                )
        elif self.state in LIVE and self.opening:
            # Turning in the recording's colour: no pulse until there is sound.
            self._draw_spinner(painter, cx, cy, accent)
        elif self.state in LIVE:
            pulse = 0.62 + 0.38 * (0.5 + 0.5 * math.sin(self._phase * 1.6))
            glow = QColor(accent)
            glow.setAlphaF(0.22 * pulse)
            painter.setBrush(glow)
            painter.drawEllipse(QPointF(cx, cy), 13 * pulse, 13 * pulse)
            painter.setBrush(accent)
            if self.state == "asking":
                # A sparkle rather than the dot, so the assistant reads apart
                # from a dictation by its shape as well as its colour.
                star = QPainterPath(QPointF(cx, cy - 8))
                star.quadTo(cx + 1.1, cy - 1.1, cx + 8, cy)
                star.quadTo(cx + 1.1, cy + 1.1, cx, cy + 8)
                star.quadTo(cx - 1.1, cy + 1.1, cx - 8, cy)
                star.quadTo(cx - 1.1, cy - 1.1, cx, cy - 8)
                painter.drawPath(star)
            else:
                painter.drawEllipse(QPointF(cx, cy), 5.5, 5.5)
        elif self.state == "busy":
            self._draw_spinner(painter, cx, cy, accent)
        elif self.state == "done":
            pen = QPen(accent, 2.4)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            painter.drawPolyline(
                QPointF(cx - 7, cy), QPointF(cx - 2, cy + 5.5), QPointF(cx + 7.5, cy - 6)
            )
        else:
            # A warning or an error: the app's own glyph in a tinted circle,
            # the badge the same notice wears inside the windows.
            cy = self.height() / 2
            self._draw_badge(painter, cx, cy, "warning" if self.state == "warning" else "failed",
                             QColor(accent))

    def _draw_spinner(self, painter, cx, cy, accent):
        painter.setBrush(Qt.BrushStyle.NoBrush)
        pen = QPen(QColor(accent), 2.4)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        span = 100 * 16
        start = int(-self._phase * 320) % (360 * 16)
        painter.drawArc(QRectF(cx - 8, cy - 8, 16, 16), start, span)

    def _draw_badge(self, painter, cx, cy, name, tone, size=28):
        from . import widgets
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(widgets.mix(QColor(self.colors["base"]).name(), tone.name(), 0.22)))
        painter.drawEllipse(QPointF(cx, cy), size / 2, size / 2)
        icon = round(size * 0.55)
        ratio = self.devicePixelRatioF() or 1.0
        pixmap = widgets.glyph_pixmap(name, tone.name(), icon, max(2.0, ratio))
        painter.drawPixmap(QRectF(cx - icon / 2, cy - icon / 2, icon, icon), pixmap,
                           QRectF(pixmap.rect()))

    def _bars(self):
        """(x of the first bar, bar width, distance between two bars)."""
        # A meeting's clock carries an hours field, so it needs more room and
        # the ribbon has to stop earlier.
        left = 46.0
        right = self.width() - (74.0 if self.state == "meeting" else 58.0)
        bar_w = 2.6
        gap = (right - left - BARS * bar_w) / max(1, BARS - 1)
        return left, bar_w, bar_w + gap

    def _bar_colour(self, shaped, accent):
        color = QColor(accent if shaped > 0.04 else self.colors["muted"])
        color.setAlphaF(0.35 + 0.65 * min(1.0, shaped * 2.2))
        return color

    def _draw_waveform(self, painter, accent=None):
        accent = accent if accent is not None else self.colors["rec"]
        if self.state == "meeting":
            self._draw_dual_waveform(painter)
            return
        left, bar_w, step = self._bars()
        mid = HEIGHT / 2
        painter.setPen(Qt.PenStyle.NoPen)
        for i, level in enumerate(self.levels):
            # Paused, a flat line in the paused colour: nothing is heard.
            shaped = 0.0 if self.paused else min(1.0, level ** 0.55)
            h = 3.0 + shaped * 26.0
            painter.setBrush(QColor(accent) if self.paused else self._bar_colour(shaped, accent))
            painter.drawRoundedRect(
                QRectF(left + i * step, mid - h / 2, bar_w, h), 1.3, 1.3
            )

    def _draw_dual_waveform(self, painter):
        """Your microphone above the line, what the speakers play below it.

        Seeing both move is the whole check that a meeting is being captured
        properly: one silent half means that side is not reaching the recording.
        """
        left, bar_w, step = self._bars()
        mid = HEIGHT / 2
        painter.setPen(Qt.PenStyle.NoPen)
        for i, (mine, theirs) in enumerate(zip(self.levels, self.levels2)):
            x = left + i * step
            for level, accent, up in ((mine, self.colors["rec"], True), (theirs, self.colors["them"], False)):
                shaped = min(1.0, level ** 0.55)
                h = 2.0 + shaped * 12.0
                y = mid - 1.5 - h if up else mid + 1.5
                painter.setBrush(self._bar_colour(shaped, accent))
                painter.drawRoundedRect(QRectF(x, y, bar_w, h), 1.3, 1.3)

    def _draw_time(self, painter):
        from . import widgets
        font = widgets.tabular(QFont(self.font()))
        font.setPointSizeF(10.0)
        painter.setFont(font)
        painter.setPen(self.colors["muted"])
        text = widgets.clock(self.seconds)
        width = 62 if self.seconds >= 3600 else 44
        painter.drawText(
            QRectF(self.width() - width - 12, 0, width, HEIGHT),
            int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight),
            text,
        )

    @property
    def _can_dismiss(self):
        return self.dismissable and self.state == "busy"

    def _draw_dismiss(self, painter):
        """A faint bar on the right, the sign for putting a window away: without
        it there is nothing to say the box can be clicked away, and a feature
        nobody can see is not one. Not a cross, which would promise to stop
        the work."""
        cx, cy = self.width() - 18.0, HEIGHT / 2
        pen = QPen(QColor(self.colors["muted"]), 1.6)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawLine(QPointF(cx - 5, cy + 4), QPointF(cx + 5, cy + 4))

    def _draw_message(self, painter, message=None):
        message = self.message if message is None else message
        painter.setFont(self._label_font())
        # The words in the text colour, readable on any backdrop; the icon on
        # the left carries the red or the amber.
        painter.setPen(self.colors["text"])
        # Leave the bar its corner rather than running the text under it.
        box = QRectF(46, 0, self.width() - 60 - (18 if self._can_dismiss else 0),
                     HEIGHT)
        metrics = QFontMetrics(self._label_font())
        text = metrics.elidedText(message, Qt.TextElideMode.ElideRight, int(box.width()))
        painter.drawText(
            box, int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), text
        )

    def _draw_failure(self, painter):
        """What failed, and under it why and what to do about it."""
        left, room = 46, self.width() - 60
        flags = int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
        title, note = QFontMetrics(self._label_font()), QFontMetrics(self._note_font())
        top = (self.height() - title.height() - note.height() - 2) / 2
        painter.setFont(self._label_font())
        painter.setPen(self.colors["text"])
        painter.drawText(QRectF(left, top, room, title.height()), flags,
                         title.elidedText(self.message, Qt.TextElideMode.ElideRight, room))
        remedy = f" {self.remedy}" if self.remedy else ""
        # A long reason gives way; the way out of it stays whole.
        text = note.elidedText(self.reason, Qt.TextElideMode.ElideRight,
                               max(0, room - note.horizontalAdvance(remedy))) + remedy
        painter.setFont(self._note_font())
        painter.setPen(self.colors["muted"])
        painter.drawText(QRectF(left, top + title.height() + 2, room, note.height()), flags, text)

    def _note_lines(self):
        """The note broken at words to fit the widest indicator, NOTE_LINES at
        most, the last one elided if it still runs over. A selection's preview
        sits at the end, so it is the part that gives way, never the count."""
        metrics = QFontMetrics(self._note_font())
        room = MAX_WIDTH - 32
        lines, words = [], self.note.split(" ")
        while words and len(lines) < NOTE_LINES - 1:
            line = words.pop(0)
            while words and metrics.horizontalAdvance(f"{line} {words[0]}") <= room:
                line += " " + words.pop(0)
            if metrics.horizontalAdvance(line) > room:
                words.insert(0, line)   # one word too long for a line alone
                break
            lines.append(line)
        if words:
            lines.append(metrics.elidedText(" ".join(words),
                                            Qt.TextElideMode.ElideRight, room))
        return lines

    def _draw_note(self, painter):
        painter.setFont(self._note_font())
        painter.setPen(self.colors["muted"])
        flags = int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
        for index, line in enumerate(self._note_lines()):
            box = QRectF(16, HEIGHT - 8 + index * NOTE_HEIGHT,
                         self.width() - 32, NOTE_HEIGHT)
            painter.drawText(box, flags, line)
