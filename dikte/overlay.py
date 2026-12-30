"""The small recording indicator that appears in a screen corner without taking focus."""

import math
import os
import sys
import time

from PyQt6.QtCore import (QAbstractAnimation, QEasingCurve, QEvent, QPoint, QPointF, QRect,
                          QRectF, Qt, QTimer, QVariantAnimation, pyqtSignal)
from PyQt6.QtGui import (QColor, QCursor, QFont, QFontMetrics, QGuiApplication, QPainter,
                         QPainterPath, QPen, QPixmap)
from PyQt6.QtWidgets import QApplication, QLabel, QStyle, QToolTip, QWidget

from . import mac_window
from . import profiles
from . import theme
from .i18n import t

BARS = 22
HEIGHT = 48
NOTE_HEIGHT = 18   # a line under a recording that says what came with it
NOTE_LINES = 2     # how many of them a note may take before it is elided
MIN_WIDTH = 210
MAX_WIDTH = 460
BUSY_WIDTH = 560   # for a progress line that names two picks and a language
MARGIN = 28
LEAST_MARGIN = 8   # on a screen too narrow for the lengths and the whole of it
GAP = 10        # between two indicators sharing a corner
FOLLOW_EVERY = 8   # 33 ms maintenance intervals between pointer checks
# How long a recording may go without its first block of sound before the
# indicator says the microphone is still opening. See Overlay.opening.
OPENING_AFTER_MS = 250

# What picking a length does to the dictation being spoken, on its tooltip. See
# Overlay.offer_lengths. Normal and Full say what goes, in the same words, so
# that the difference can be read off the two. Nothing here promises that
# repetition stays under Full: the cleanup instruction may still remove it.
LENGTH_TIPS = {
    "short": "Says the same in fewer words.",
    "normal": "Drops filler and repetition.",
    "long": "Drops filler only and does not shorten your phrasing.",
}
# Normal without the built-in cleanup instruction, which is what drops those.
PLAIN_NORMAL_TIP = "Leaves the length as it comes out."
# The same for the formality, and what a click on the marked one does.
FORMALITY_TIPS = {
    "casual": "Relaxed, like a message to a colleague.",
    "neutral": "Neither chatty nor stiff.",
    "formal": "Like a professional email.",
}
FORMALITY_OFF_TIP = "Click again to keep your own tone."
TIP_GAP = 8          # from the bar, and from the edge of the screen, to a tooltip
TIP_MS = 10000       # how long one stays under a pointer that does not move
LENGTH_HEIGHT = 28   # the control in the bar; a click counts over the whole bar's height
LENGTH_PAD = 8       # on either side of a word
LENGTH_INSET = 2     # from the end of a length to its mark
LENGTH_WIDTH = 36    # the least a length takes, however short its word
LENGTH_GAP = 6       # from the recording's part of the bar to the control
LENGTH_EDGE = 8      # from the control to the end of the bar
STYLE_GAP = 12       # between the lengths and the formality
RIBBON = 162         # what the recording takes beside them: 14 bars and the clock
LEAST_RIBBON = 130   # and what it keeps of that on a narrow screen: seven bars
BAR_STEP = 4.8       # the closest two of the ribbon's bars may stand beside them
# How long a bar that was clickable keeps its shape and its clicks once the
# recording is over. See Overlay._let_go.
LET_GO_AFTER_MS = 300
DRAW_IN_MS = 150     # and how long it then takes to draw in
FADED = 0.45         # what is left of the lengths on it until then

STATE_ROLES = {"recording": "rec", "asking": "ask", "meeting": "rec", "busy": "accent",
               "done": "ok", "warning": "warn", "error": "err"}
LIVE = ("recording", "asking", "meeting")


def reduce_motion():
    if sys.platform == "darwin":
        return mac_window.reduce_motion()
    hints = QGuiApplication.styleHints()
    accessibility = getattr(hints, "accessibility", None)
    if accessibility is not None:
        motion = getattr(accessibility(), "motionPreference", None)
        if motion is not None:
            return motion() == Qt.MotionPreference.ReducedMotion
    return QApplication.style().styleHint(QStyle.StyleHint.SH_Widget_Animation_Duration) == 0


def can_offer_lengths():
    """Whether a click on the indicator leaves the focus where it is.

    A Wayland compositor gives it to the window that was clicked, whatever that
    window asks for, and the text would no longer land where it was meant to.
    Dikte runs under XWayland wherever there is one, so this is rarely so.
    """
    return not QGuiApplication.platformName().startswith("wayland")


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


class LengthTip(QLabel):
    """What a choice does, in the look of the bar it belongs to. QToolTip is a
    square window placed by the pointer, and neither can be changed from here."""

    def __init__(self, parent):
        super().__init__(parent, Qt.WindowType.ToolTip
                         | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.WindowStaysOnTopHint
                         | Qt.WindowType.WindowTransparentForInput
                         | Qt.WindowType.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setFont(QToolTip.font())
        self.setContentsMargins(10, 6, 10, 6)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(TIP_MS)
        self._timer.timeout.connect(self.hide)

    def say(self, text, colors):
        self._fill, self._edge = colors["surface"], colors["border"]
        palette = self.palette()
        palette.setColor(self.foregroundRole(), colors["text"])
        self.setPalette(palette)
        self.setText(text)
        self.resize(self.sizeHint())   # adjustSize() stops at a part of the screen
        self._timer.start()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(self._edge, 1))
        painter.setBrush(self._fill)
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 8, 8)
        painter.end()
        super().paintEvent(event)


class Overlay(QWidget):
    """One indicator. Give it `below` and it stacks on top of that one instead
    of covering it, which is what lets a dictation and a command to the agent be
    under way at the same time and still both be visible."""

    # A length clicked while a dictation is recorded: a key of LENGTHS.
    length_picked = pyqtSignal(str)
    # And a formality, or "" when the marked one was clicked off.
    formality_picked = pyqtSignal(str)

    def __init__(self, corner="bottom-left", below=None, dismissable=False,
                 screen_name="", follow_pointer=False, theme_name=theme.DEFAULT):
        super().__init__(None)
        self.set_theme(theme_name)
        self.corner = corner
        self.screen_name = screen_name
        # Whether it goes on following the pointer once it is up, rather than
        # settling on the screen it appeared on.
        self._follow_pointer = follow_pointer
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
        self.levels = [0.0] * BARS
        self.levels2 = [0.0] * BARS   # the other side, while a meeting records
        self.seconds = 0.0
        self._phase = 0.0
        self._last_tick = time.monotonic()
        self._wave_time = 0.0
        self._wave_offset = 0.0
        self._wave_history = []
        self._wave_history2 = []
        self._job_time = 0.0
        self._concealed = True
        self._shown_on = ""   # the screen it was last put on, by name
        self._looks = 0       # maintenance intervals since the last pointer check
        # Which length is marked beside the ribbon, "" while that is not known
        # yet, or None while none are offered. See offer_lengths.
        self.length = None
        self.formality = ""       # the one marked, "" for none
        self._styled = True       # whether the screen has room for it; see _reposition
        self._bare = MIN_WIDTH    # how wide the bar is without it
        self._tidied = True       # by the built-in instruction; see PLAIN_NORMAL_TIP
        self._takes_clicks = dismissable   # the window on screen, as it is now
        self._clicks_size = None   # and the area X11 was given then; see _take_clicks
        self._margin = MARGIN     # to the edges of the screen; see _reposition
        self._hovered = ""        # the choice under the pointer
        self._cleared = ""        # one just clicked off, plain until the pointer leaves it
        self._tip = None          # a LengthTip, once one was asked for
        self._next_line = ""      # see expect()
        # (key, word, its width, its box's) for each choice, as last measured.
        self._length_words = []
        self._formality_words = []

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
        # the window is created; a change of it later goes through
        # _set_clickable and _take_clicks. A fading indicator gives up its
        # input region before it is unmapped.
        if dismissable:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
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

        self._letting_go = QTimer(self)
        self._letting_go.setSingleShot(True)
        self._letting_go.setInterval(LET_GO_AFTER_MS)
        self._letting_go.timeout.connect(self._let_go)

        self._drawing_in = QVariantAnimation(self)
        self._drawing_in.setDuration(DRAW_IN_MS)
        self._drawing_in.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._drawing_in.valueChanged.connect(lambda _across: self.update())
        self._drawing_in.finished.connect(self._drawn_in)
        self._finishing_width = False
        self.presence = 0.0
        self._reduced_motion = False
        self._last_picture = None
        self._presence_anim = QVariantAnimation(self)
        self._presence_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._presence_anim.valueChanged.connect(self._presence_changed)
        self._presence_anim.finished.connect(self._presence_finished)
        self._old_picture = None
        self._state_anim = QVariantAnimation(self)
        self._state_anim.setStartValue(0.0)
        self._state_anim.setEndValue(1.0)
        self._state_anim.setDuration(140)
        self._state_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._state_anim.valueChanged.connect(lambda _value: self.update())
        self._state_anim.finished.connect(self._state_finished)

    # ---- public API --------------------------------------------------

    @property
    def follow_pointer(self):
        return self._follow_pointer

    @follow_pointer.setter
    def follow_pointer(self, value):
        self._follow_pointer = value
        self._schedule_ticks()

    def show_recording(self, asking=False):
        """The same ribbon either way, in a different colour when what is being
        recorded is a command for Claude rather than something to paste."""
        self._remember_picture()
        self.state = "asking" if asking else "recording"
        self.message = ""
        self.note = ""
        self.seconds = 0.0
        self.levels = [0.0] * BARS
        self._wave_time = 0.0
        self._wave_offset = 0.0
        self._wave_history = []
        self._wave_history2 = []
        self.paused = False
        self.heard = False
        self.opening = False
        self.muted = False   # a new run starts visible, whatever the last one did
        self._hide_timer.stop()
        self._appear()
        self._transition()
        self._opening_timer.start()

    def offer_lengths(self, length, tidied=True, formality=""):
        """Show the lengths beside a dictation's ribbon, `length` marked, and
        the formality after them, or with None show nothing, which is how it
        starts.

        Called before a recording for the bar it comes up as, and again when
        the profile it starts from has been found out; until then it is "" and
        none is marked. Only a dictation shows them: a command, a meeting and
        an outcome have no length to choose. `tidied` is whether the built-in
        cleanup instruction is what the text goes through, which decides what
        Normal can say it does.
        """
        self._tidied = tidied
        if (length, formality) == (self.length, self.formality):
            return
        before, self.length, self.formality = self.choosing, length, formality
        if self._concealed or self.state != "recording":
            return
        if before != self.choosing:
            self._appear()
        self._say_state()
        self.update()

    def expect(self, line):
        """The progress line that will follow the first one after this
        recording. The bar draws in to a width that holds both, so that it
        changes once and not again when the second line comes."""
        self._next_line = line

    @property
    def choosing(self):
        """Whether the lengths are on the bar."""
        return self.state == "recording" and self.length is not None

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
        self._remember_picture()
        self.state = "meeting"
        self.message = ""
        self.seconds = 0.0
        self.levels = [0.0] * BARS
        self.levels2 = [0.0] * BARS
        self._wave_time = 0.0
        self._wave_offset = 0.0
        self._wave_history = []
        self._wave_history2 = []
        self.paused = False
        # Its levels come through push_levels, and it runs for an hour: one
        # second at the start of it is not what gets lost.
        self.heard = True
        self.opening = False
        self._opening_timer.stop()
        self._hide_timer.stop()
        self._appear()
        self._transition()

    def show_busy(self, message):
        # Muted: the stages keep arriving and are simply not drawn. The state is
        # left alone as well, so nothing repaints the box back onto the screen.
        if self.muted:
            self.message = message
            return
        self._remember_picture()
        self.state = "busy"
        self.message = message
        self._hide_timer.stop()
        self._appear()
        self._transition()

    def show_done(self, message="", msec=2000):
        self._finish("done", message, msec)

    def show_warning(self, message, msec=9000):
        """Finished, but something the user should know about went wrong."""
        self._finish("warning", message, msec)

    def show_error(self, message, msec=6000):
        self._finish("error", message, msec)

    def _finish(self, state, message, msec):
        """An outcome always shows, even one that was told to be quiet: waving
        the progress away asks not to be watched, not to be kept in the dark."""
        self.muted = False
        self._remember_picture()
        self.state = state
        self.message = message
        self._appear()
        self._transition()
        self._hide_timer.start(msec)

    def dismiss(self, immediate=False):
        self._hide_timer.stop()
        self._conceal(immediate)
        if immediate:
            self._presence_anim.stop()
            self.presence = 0.0
            self._last_picture = None
            self.hide()

    def mousePressEvent(self, event):
        if self._concealed:
            event.ignore()
            return
        # Only a job in progress can be waved away. A recording is short and
        # ending it by accident would cost the words; an outcome goes on its own.
        if self.dismissable and self.state == "busy":
            self.muted = True
            self.dismiss()
        elif event.button() == Qt.MouseButton.LeftButton:
            # On the press, not the release: the hand is back on its work
            # sooner, and a wrong length is put right by another click.
            self._hide_tip()
            self._pick(event.position().x())
        event.accept()

    def _pick(self, x):
        key = self._choice_at(x)
        if key and key == self.formality:
            # The marked one goes off again: having none is a choice too, and
            # it has no word of its own on the bar. Only on the word itself,
            # as a click beside it picks and must not take away.
            box = next(box for name, _word, box in self._formality_boxes() if name == key)
            if not box.left() <= x - self._paint_offset() < box.right():
                return
            self.formality, self._cleared = "", key
            picked, value = self.formality_picked, ""
        elif key in profiles.FORMALITY_NAMES:
            self.formality, self._cleared = key, ""
            picked, value = self.formality_picked, key
        elif key and key != self.length:
            self.length = key
            picked, value = self.length_picked, key
        else:
            return
        self._say_state()
        self.update()
        picked.emit(value)

    def mouseDoubleClickEvent(self, event):
        # The second press of a double click, which would take the formality
        # the first one picked off again.
        if self._choice_at(event.position().x()) in profiles.FORMALITY_NAMES:
            event.accept()
        else:
            self.mousePressEvent(event)

    def mouseMoveEvent(self, event):
        self._hover(self._choice_at(event.position().x()))

    def leaveEvent(self, _event):
        self._hover("")

    def event(self, event):
        if event.type() == QEvent.Type.ToolTip and self.choosing:
            key = self._choice_at(event.pos().x())
            boxes = self._length_boxes() + self._formality_boxes()
            box = next((box for name, _word, box in boxes if name == key), None)
            if box is None:
                self._hide_tip()
            else:
                box = box.translated(self._paint_offset(), 0)
                self._show_tip(self._tip_for(key, box.left() <= event.pos().x() < box.right()),
                               box)
            return True
        return super().event(event)

    def _tip_for(self, key, inside):
        if key in FORMALITY_TIPS:
            off = key == self.formality and inside   # as in _pick()
            return t(FORMALITY_OFF_TIP if off else FORMALITY_TIPS[key])
        return t(PLAIN_NORMAL_TIP if key == "normal" and not self._tidied
                 else LENGTH_TIPS[key])

    def _hide_tip(self):
        if self._tip is not None:
            self._tip.hide()

    def _show_tip(self, text, box):
        """The tooltip off the bar, on its side facing the middle of the
        screen: opened at the pointer it covers the words it explains. It stays
        between the ends of the bar, to read as a part of it; a wider one
        starts at the end nearest the screen's edge."""
        if self._tip is None:
            self._tip = LengthTip(self)
        tip = self._tip
        tip.say(text, self.colors)
        area = self._screen().availableGeometry()
        first, last = self.x(), self.x() + self.width() - tip.width()
        if first <= last:
            middle = self.mapToGlobal(box.center().toPoint()).x()
            x = max(first, min(middle - tip.width() // 2, last))
        else:
            x = first if "left" in self.corner else last
        x = max(area.left() + TIP_GAP, min(x, area.right() + 1 - TIP_GAP - tip.width()))
        y = (self.y() + self.height() + TIP_GAP if "top" in self.corner
             else self.y() - TIP_GAP - tip.height())
        # Not move(), which places the frame a platform may put around it.
        tip.setGeometry(QRect(QPoint(x, y), tip.size()))
        tip.show()
        if sys.platform == "darwin":
            mac_window.keep_on_screen(tip)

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
        self._shift_levels(level)

    def push_levels(self, mine, theirs):
        self._shift_levels(mine, theirs)

    def _shift_levels(self, mine, theirs=None):
        # Keep the dropped samples until the painted ribbon catches up.
        self._wave_history = (self._wave_history + self.levels[:1])[-4:]
        self.levels = self.levels[1:] + [mine]
        if theirs is not None:
            self._wave_history2 = (self._wave_history2 + self.levels2[:1])[-4:]
            self.levels2 = self.levels2[1:] + [theirs]
        self._wave_offset = min(4.0, self._wave_offset + 1.0)

    def set_seconds(self, seconds):
        self.seconds = seconds

    def set_paused(self, paused):
        """Held, or taking sound in again.

        Everything about the ribbon says a recording is running: a dot that
        pulses, bars that move, a clock that counts. A pause that only stopped
        the sound would leave all three saying the words are still going in, so
        it is the ribbon that has to say otherwise.
        """
        if self.paused == bool(paused):
            return
        self._remember_picture()
        self.paused = bool(paused)
        self._say_state()
        self._transition()
        self._schedule_ticks()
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
        if self.choosing:
            marked = [(name, words[key]) for name, words, key in (
                ("Text length", profiles.LENGTH_NAMES, self.length),
                ("Formality", profiles.FORMALITY_NAMES, self.formality)) if key]
            description = ", ".join(t("{name}: {value}", name=t(name), value=t(word))
                                    for name, word in marked) or description
        if name and description and self.state not in LIVE:
            name = f"{name}. {description}"
        if self.accessibleDescription() != description:
            self.setAccessibleDescription(description)
        if name and self.accessibleName() != name:
            self.setAccessibleName(name)

    def _hover(self, key):
        if self.dismissable or key == self._hovered:
            return
        self._hovered = key
        self._cleared = ""
        self._hide_tip()
        if key:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        else:
            self.unsetCursor()
        self.update()

    def _set_clickable(self):
        """Take the mouse while there are lengths to click; True when the
        window was rebuilt for it.

        Changing the widget's own flag takes the window down until the next
        show(), and _appear then hands it the clicks. That is kept to the moment a bar comes up. Once a recording is
        over the bar stays on screen with its progress and its outcome, and
        must not blink in between: _let_go changes the live window instead.
        """
        if self.dismissable:
            return False
        if not self._concealed and self.state not in LIVE:
            if self._takes_clicks and not self._letting_go.isActive():
                self._letting_go.start()
            return False
        self._letting_go.stop()
        self._drawing_in.stop()
        through = Qt.WindowType.WindowTransparentForInput
        if bool(self.windowFlags() & through) == self.choosing:
            self.setWindowFlag(through, not self.choosing)
            self.setMouseTracking(self.choosing)
            self.setAttribute(Qt.WidgetAttribute.WA_AlwaysShowToolTips, self.choosing)
            self._takes_clicks = False
            self._clicks_size = None
            return True
        return False

    def _take_clicks(self, on):
        """Turn the clicks on or off in the window as it stands. The platform
        plugins act on a flag changed on a live QWindow (the input shape on
        X11, WS_EX_TRANSPARENT on Windows, ignoresMouseEvents on macOS), and
        where one did not, the bar would only keep the clicks it had.

        X11 is given the area of the moment and keeps to it, so a bar that
        changes its size has to hand it over again, and Qt passes on only a
        flag that changed."""
        self._takes_clicks = on
        told_once = on and QGuiApplication.platformName() == "xcb"
        self._clicks_size = self._area() if told_once else None
        handle = self.windowHandle()
        if handle is not None:
            if on:
                handle.setFlag(Qt.WindowType.WindowTransparentForInput, True)
            handle.setFlag(Qt.WindowType.WindowTransparentForInput, not on)

    def _area(self):
        return self.size(), self.devicePixelRatioF()   # X11 counts real pixels

    def _outgrew_clicks(self):
        return self._clicks_size is not None and self._clicks_size != self._area()

    def _let_go(self):
        """The recording has been over for a moment: let the clicks through
        again and draw in. Not at once, because a click aimed at a length as
        the recording ended would land in the window under the bar and move
        the caret there, right before the text is pasted.

        Only what is painted draws in, and the window follows at the end: a
        window resized and moved on every frame shivers in the right corners.
        """
        self._take_clicks(False)
        if sys.platform == "darwin":
            mac_window.keep_on_screen(self)
        if self._reduced_motion:
            self._drawn_in()
            return
        self._drawing_in.setStartValue(float(self.width()))
        self._drawing_in.setEndValue(float(self._wanted))
        self._drawing_in.start()

    def _drawn_in(self):
        self._finishing_width = True
        self._resize_to_content()
        self._reposition()
        self._finishing_width = False
        self.update()

    def _appear(self):
        was_concealed = self._concealed
        if was_concealed:
            self._reduced_motion = reduce_motion()
        if self.state != "busy":
            self._next_line = ""
        self._say_state()
        rebuilt = self._set_clickable()
        if not self.choosing:
            self._hover("")
            self._hide_tip()
        self._resize_to_content()
        self._reposition()
        if not self.isVisible():
            self.show()
        if self.choosing and (not self._takes_clicks or self._outgrew_clicks()):
            # After the resize and after show(): X11 is given the clickable
            # area as the window is now, and a hidden one still has the size
            # it was hidden with.
            self._take_clicks(True)
        elif self.dismissable and not self._takes_clicks:
            self._take_clicks(True)
        if sys.platform == "darwin":
            # After show(), because the window it works on does not exist until
            # then, and every time, because a window Qt rebuilt has the setting
            # again at its default.
            mac_window.keep_on_screen(self)
        if self._concealed or rebuilt:
            self.raise_()
            self._concealed = False
        if was_concealed:
            self._last_picture = None
            self._animate_presence(1.0)
        self._schedule_ticks()

    def _presence_changed(self, value):
        self.presence = float(value)
        self.update()

    def _remember_picture(self):
        if self._concealed or self._reduced_motion:
            self._old_picture = None
            return
        presence, self.presence = self.presence, 1.0
        self._old_picture = self.grab()
        self.presence = presence

    def _transition(self):
        self._state_anim.stop()
        if not self._reduced_motion and (self._old_picture is not None or self.state == "done"):
            self._state_anim.setDuration(180 if self.state == "done" else 140)
            self._state_anim.start()

    def _state_finished(self):
        self._old_picture = None
        self.update()

    def _presence_finished(self):
        if self._concealed:
            self.hide()
            self._last_picture = None

    def _animate_presence(self, target):
        self._presence_anim.stop()
        if self._reduced_motion or QGuiApplication.platformName() == "xcb":
            self._presence_changed(target)
            if target == 0:
                self._presence_finished()
            return
        start = self.presence
        self._presence_anim.blockSignals(True)
        self._presence_anim.setDuration(160 if target else 120)
        self._presence_anim.setStartValue(start)
        self._presence_anim.setEndValue(target)
        self._presence_anim.blockSignals(False)
        self._presence_anim.start()

    def _conceal(self, immediate=False):
        """Give up clicks at once and unmap, immediately on bare X11."""
        if self._concealed:
            return
        fade = not immediate and not self._reduced_motion and QGuiApplication.platformName() != "xcb"
        if fade:
            # Capture at full opacity so the exit can continue an entrance.
            presence, self.presence = self.presence, 1.0
            self._last_picture = self.grab()
            self.presence = presence
        self._anim.stop()
        self._hide_timer.stop()
        self._opening_timer.stop()
        self._letting_go.stop()
        self._drawing_in.stop()
        self._state_anim.stop()
        self._old_picture = None
        self._hover("")   # a window hidden under the pointer is not always told it left
        self._hide_tip()
        if self._tip is not None:
            self._tip._timer.stop()
        self._next_line = ""
        self.state = "hidden"
        self._concealed = True
        self._take_clicks(False)
        if fade:
            self._animate_presence(0.0)
        else:
            self._presence_anim.stop()
            self.presence = 0.0
            self.hide()

    def _resize_to_content(self):
        before = self._across()
        height = HEIGHT
        if self.state in LIVE:
            # A meeting runs long enough to need an hours field.
            width = MIN_WIDTH + (24 if self.state == "meeting" else 0)
            metrics = QFontMetrics(self._label_font())
            if self.choosing:
                # Always the room the opening line needs, so that the lengths
                # do not move once the sound arrives, which is just when
                # somebody may be aiming at one.
                width = max(RIBBON, metrics.horizontalAdvance(t("Mic opening…")) + 48)
            elif self.opening:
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
            words = max(metrics.horizontalAdvance(self.message),
                        metrics.horizontalAdvance(self._next_line))
            width = max(MIN_WIDTH, min(MAX_WIDTH, words + extra))
            if self.state == "busy" and words + extra > MAX_WIDTH:
                room = self._screen().availableGeometry().width() - 2 * MARGIN
                width = max(width, min(BUSY_WIDTH, room, words + extra))
        if self.choosing:
            self._measure_choices()
            self._bare = width + LENGTH_GAP + self._lengths_width() + LENGTH_EDGE
            width = self._bare + self._formality_width()
        self._wanted = width
        if self._shrinking:
            self._drawing_in.setEndValue(float(width))
        elif (not self._concealed and not self._reduced_motion and not self._finishing_width
              and not self._letting_go.isActive() and width != before):
            self._drawing_in.setStartValue(float(before))
            self._drawing_in.setEndValue(float(width))
            self._drawing_in.start()
        if self._shrinking or self._letting_go.isActive():
            width = max(width, self.width())
        self.resize(width, height)

    @property
    def _shrinking(self):
        return self._drawing_in.state() != QAbstractAnimation.State.Stopped

    def _across(self):
        """How wide the bar is painted: as wide as its window, except while it
        changes width."""
        return self._drawing_in.currentValue() if self._shrinking else self.width()

    def _paint_offset(self):
        return self.width() - self._across() if "right" in self.corner else 0

    def _opening_line(self):
        """What is waited for, beside the turning spinner. The lengths leave it
        less room, and on a narrow screen less than its shorter form needs; a
        screen reader is told the whole of it."""
        if not self.choosing:
            return t("Opening the microphone…")
        line = t("Mic opening…")
        fits = QFontMetrics(self._label_font()).horizontalAdvance(line)
        return line if 46 + fits <= self._beside_lengths() else t("Opening…")

    def _measure_choices(self):
        metrics = QFontMetrics(self._length_font(True))

        def measure(names):
            for key, word in names.items():
                room = metrics.horizontalAdvance(t(word))
                yield key, t(word), room, max(LENGTH_WIDTH, room + 2 * LENGTH_PAD)
        self._length_words = list(measure(profiles.LENGTH_NAMES))
        self._formality_words = list(measure(profiles.FORMALITY_NAMES))

    def _lengths_width(self):
        return sum(width for _key, _word, _room, width in self._length_words)

    def _formality_width(self):
        """What the formality and the gap before it take, 0 without room."""
        if not self._styled:
            return 0
        return STYLE_GAP + sum(width for *_word, width in self._formality_words)

    def _ribbon_width(self):
        """How much of the bar the recording itself has: all of it, unless the
        lengths are beside it."""
        return self._beside_lengths() if self._sharing else self._across()

    @property
    def _settling(self):
        """The moment after a recording in which the bar keeps its shape. The
        lengths are still there, faded, rather than an empty half, and the
        progress is said where the recording was."""
        return self.state == "busy" and self.length is not None and self._letting_go.isActive()

    @property
    def _sharing(self):
        """Whether the recording's part of the bar has the lengths beside it."""
        return self.choosing or self._settling

    def _beside_lengths(self):
        return max(min(LEAST_RIBBON, self.width()),
                   self.width() - LENGTH_GAP - self._lengths_width()
                   - self._formality_width() - LENGTH_EDGE)

    def _fading(self):
        """How strongly the lengths are still painted once the recording is
        over: faded while it settles, then out as the bar draws in. Not then
        where the progress needs their room."""
        if self._settling:
            return FADED
        if self.state != "busy" or self.length is None or not self._shrinking:
            return 0.0
        start, end = self._drawing_in.startValue(), self._drawing_in.endValue()
        words = QFontMetrics(self._label_font()).horizontalAdvance(self.message)
        if start <= end or 46 + words > self._beside_lengths() + LENGTH_GAP - 2:
            return 0.0
        return FADED * (self._across() - end) / (start - end)

    def _length_boxes(self):
        """(key, word, box) for each length on the bar. Where the screen is
        too narrow, the space around the words goes before the words do."""
        left = self._beside_lengths() + LENGTH_GAP
        room = max(0, self.width() - LENGTH_EDGE - self._formality_width() - left)
        words = sum(word_room for _key, _word, word_room, _width in self._length_words)
        squeezed = room < self._lengths_width()
        spare = max(0.0, (room - words) / max(1, len(self._length_words)))
        scale = min(1.0, room / max(1, words))
        boxes = []
        for key, word, word_room, width in self._length_words:
            across = word_room * scale + spare if squeezed else width
            boxes.append((key, word, QRectF(left, (HEIGHT - LENGTH_HEIGHT) / 2,
                                            across, LENGTH_HEIGHT)))
            left += across
        return boxes

    def _formality_boxes(self):
        """The same for the formality. It is only there where the bar has all
        the room it wants, so its words are never squeezed."""
        if not self._styled:
            return []
        left, boxes = self._length_boxes()[-1][2].right() + STYLE_GAP, []
        for key, word, _word_room, width in self._formality_words:
            boxes.append((key, word, QRectF(left, (HEIGHT - LENGTH_HEIGHT) / 2,
                                            width, LENGTH_HEIGHT)))
            left += width
        return boxes

    def _choice_at(self, x):
        """The length or the formality a click at `x` picks. The first and the
        last reach past their boxes, the last one to the end of the bar: a
        pointer overshoots, and a click there has nothing else it could mean.
        The gap between the two groups goes half to each."""
        x -= self._paint_offset()
        if not self.choosing or not self._ribbon_width() <= x < self._across():
            return ""
        lengths, formality = self._length_boxes(), self._formality_boxes()
        boxes = lengths
        if formality and x >= formality[0][2].left() - STYLE_GAP / 2:
            boxes = formality
        return next((key for key, _word, box in boxes if x < box.right()), boxes[-1][0])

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
        if self.below is not None and self.below.isVisible():
            under = next((item for item in QApplication.screens()
                          if item.name() == self.below._shown_on), None)
            if under is not None:
                return under
        named = next(
            (item for item in QApplication.screens() if item.name() == self.screen_name),
            None,
        )
        return named or active_screen()

    def _wandered_off(self, steps=1):
        """Whether the pointer has left the screen the indicator is on.

        The compositor is asked about four times a second. A stacked indicator
        checks its neighbour at each 33 ms maintenance interval instead.
        """
        if not self.follow_pointer or self.screen_name:
            return False
        if self.below is None or not self.below.isVisible():
            self._looks += steps
            if self._looks < FOLLOW_EVERY:
                return False
            self._looks %= FOLLOW_EVERY
        return self._screen().name() != self._shown_on

    def _reposition(self):
        screen = self._screen()
        self._shown_on = screen.name()
        area = screen.availableGeometry()
        if self.choosing:
            # Never wider than the screen it is on: the formality gives way
            # first, then the space beside the bar, then the ribbon.
            self._styled = True
            self._styled = (self._bare + self._formality_width()
                            <= area.width() - 2 * LEAST_MARGIN)
            self._wanted = self._bare + self._formality_width()
            self._margin = max(LEAST_MARGIN, min(MARGIN, (area.width() - self._wanted) // 2))
            wanted = min(self._wanted, max(MIN_WIDTH, area.width() - 2 * self._margin))
            if self._shrinking:
                self._drawing_in.setEndValue(float(wanted))
                wanted = max(wanted, self.width())
            self.resize(wanted, self.height())
        elif not self._shrinking and not self._letting_go.isActive():
            self._margin = MARGIN
        left = "left" in self.corner
        top = "top" in self.corner
        self._stacked = self.below is not None and self.below.isVisible()
        # Stack away from the edge the corner sits on, so the pair grows into the
        # screen rather than off it.
        step = (self.below.height() + GAP) if self._stacked else 0
        x = (area.left() + self._margin if left
             else area.right() - self.width() - self._margin)
        y = (area.top() + MARGIN + step if top
             else area.bottom() - self.height() - MARGIN - step)
        self.move(int(x), int(y))

    def _tick(self):
        now = time.monotonic()
        elapsed = max(0.0, now - self._last_tick)
        self._last_tick = now
        self._phase += 0.12 * elapsed / 0.033
        # The one underneath can come and go while this one is up; drop back to
        # the corner when it does rather than leaving a gap where it was. And
        # the screen under the pointer can change while it is up too.
        self._job_time += elapsed
        if self._job_time >= 0.033:
            steps = int(self._job_time / 0.033)
            self._job_time -= steps * 0.033
            moved = self.below is not None and self.below.isVisible() != self._stacked
            if moved or self._wandered_off(steps):
                self._reposition()
            if self.choosing and self._outgrew_clicks():
                self._take_clicks(True)
        if self.state in LIVE and not self.paused:
            # keep the ribbon moving even through a pause in speech
            self._wave_offset = max(0.0, self._wave_offset - elapsed * (1 / 0.033 + 1 / 0.064))
            self._wave_time += elapsed
            steps = int(self._wave_time / 0.033)
            self._wave_time -= steps * 0.033
            for _ in range(min(steps, BARS)):
                self._shift_levels(self.levels[-1] * 0.72,
                                   self.levels2[-1] * 0.72 if self.state == "meeting" else None)
            if steps > BARS:
                decay = 0.72 ** (steps - BARS)
                self.levels = [level * decay for level in self.levels]
                if self.state == "meeting":
                    self.levels2 = [level * decay for level in self.levels2]
            if steps > 4:
                self._wave_history = []
                self._wave_history2 = []
                self._wave_offset = 0.0
        if self.state == "busy" or (self.state in LIVE and not self.paused):
            self.update()

    def _schedule_ticks(self):
        if self._concealed:
            self._anim.stop()
            return
        moving = self.state in LIVE and not self.paused
        if (not moving and self.state != "busy" and not self.choosing
                and not self.follow_pointer and self.below is None):
            self._anim.stop()
            return
        self._anim.setInterval(33 if self._reduced_motion or not moving else 16)
        self._last_tick = time.monotonic()
        self._anim.start()

    def _smooth_levels(self, levels):
        if self._reduced_motion:
            return levels
        history = self._wave_history2 if levels is self.levels2 else self._wave_history
        samples = history + levels
        result = []
        for i in range(BARS):
            position = len(history) + i - min(self._wave_offset, len(history))
            index = int(position)
            fraction = position - index
            a, b = samples[index], samples[min(index + 1, len(samples) - 1)]
            result.append(a + (b - a) * fraction)
        return result

    def _label_font(self):
        font = QFont(self.font())
        font.setPointSizeF(10.5)
        return font

    def _note_font(self):
        font = QFont(self.font())
        font.setPointSizeF(9.0)
        return font

    def _length_font(self, marked):
        font = QFont(self.font())
        font.setPointSizeF(9.5)
        if marked:
            # A step lighter cannot be told from the plain words at this size.
            font.setWeight(QFont.Weight.DemiBold)
        return font

    # ---- painting --------------------------------------------------

    def set_theme(self, name):
        self.colors = {key: QColor(value) for key, value in theme.palette(name).items()}
        states = (dict(rec="#D52E3F", ok="#187B4B", err="#BD2735", warn="#946000",
                       them="#2460A0", ask="#7048B4") if name == "light" else
                  dict(rec="#F04E52", ok="#50CD8C", err="#F0645A", warn="#F0B450",
                       them="#6EBEFF", ask="#968CFF"))
        self.colors.update({key: QColor(value) for key, value in states.items()})
        # The marked length: a fill alone, as an edge would outshout the
        # recording's red dot, but a stronger one than the home tabs' `tab`,
        # because it is read from the corner of the eye. On white the same
        # share of the accent is a pale tint, so the light theme takes more.
        from . import widgets
        base, accent = self.colors["base"].name(), self.colors["accent"].name()
        strong, held = (0.42, 0.30) if name == "light" else (0.28, 0.18)
        self.colors["mark"] = QColor(widgets.mix(base, accent, strong))
        # And while the recording is held, when the pause should lead.
        self.colors["mark_held"] = QColor(widgets.mix(base, accent, held))
        # Under the pointer: a wash, far enough from the mark to not be one.
        self.colors["lit"] = QColor(widgets.mix(
            self.colors["track"].name(), accent, 0.10))
        self.colors["text_held"] = QColor(widgets.mix(
            self.colors["muted"].name(), self.colors["text"].name(), 0.4))
        self.update()

    def paintEvent(self, _event):
        if self.state == "hidden" and self._last_picture is None:
            return  # translucent window, nothing drawn means nothing shown

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        transitioning = self._state_anim.state() != QAbstractAnimation.State.Stopped
        if self.state != "hidden" and self.presence == 1.0 and not transitioning:
            self._paint_picture(painter)
            return
        if self.state == "hidden":
            picture = self._last_picture
        else:
            ratio = self.devicePixelRatioF()
            picture = QPixmap(self.size() * ratio)
            picture.setDevicePixelRatio(ratio)
            picture.fill(Qt.GlobalColor.transparent)
            layer = QPainter(picture)
            layer.setRenderHint(QPainter.RenderHint.Antialiasing)
            self._paint_picture(layer)
            layer.end()
            if self._old_picture is not None and transitioning:
                progress = min(1.0, self._state_anim.currentTime() / 140)
                eased = self._state_anim.easingCurve().valueForProgress(progress)
                blended = QPixmap(picture.size())
                blended.setDevicePixelRatio(ratio)
                blended.fill(Qt.GlobalColor.transparent)
                layer = QPainter(blended)
                if self._shrinking:
                    across = self._across()
                    clip = QPainterPath()
                    clip.addRoundedRect(QRectF(self._paint_offset() + 0.5, 0.5, across - 1,
                                              self.height() - 1), 12, 12)
                    layer.setClipPath(clip)
                layer.setCompositionMode(QPainter.CompositionMode.CompositionMode_Plus)
                layer.setOpacity(1.0 - eased)
                offset = self.width() - self._old_picture.width() / self._old_picture.devicePixelRatioF()
                layer.drawPixmap(int(offset) if "right" in self.corner else 0, 0, self._old_picture)
                weight = QPainter(picture)
                weight.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
                weight.fillRect(QRectF(0, 0, self.width(), self.height()),
                                QColor(0, 0, 0, round(eased * 255)))
                weight.end()
                layer.setOpacity(1.0)
                layer.drawPixmap(0, 0, picture)
                layer.end()
                picture = blended
        painter.setOpacity(self.presence)
        scale = 0.96 + 0.04 * self.presence
        x = self.width() if "right" in self.corner else 0
        y = self.height() if "bottom" in self.corner else 0
        painter.translate(x, y)
        painter.scale(scale, scale)
        painter.translate(-x, -y)
        painter.drawPixmap(0, 0, picture)

    def _paint_picture(self, painter):
        across = self._across()
        painter.translate(self._paint_offset(), 0)
        rect = QRectF(0.5, 0.5, across - 1, self.height() - 1)

        path = QPainterPath()
        path.addRoundedRect(rect, 12, 12)
        painter.fillPath(path, self.colors["base"])
        painter.setPen(QPen(self.colors["border"], 1))
        painter.drawPath(path)
        painter.setClipPath(path)

        accent = self.colors[STATE_ROLES.get(self.state, "muted")]
        if self._held:
            accent = self.colors["warn"]
        self._draw_indicator(painter, accent)

        if self.state in LIVE:
            if self.opening:
                self._draw_message(painter, self._opening_line())
            else:
                self._draw_waveform(painter, accent)
                self._draw_time(painter)
            if self.choosing:
                self._draw_choices(painter)
            if self.note:
                self._draw_note(painter)
        else:
            self._draw_message(painter)
            faded = self._fading()
            if faded:
                painter.save()
                painter.setOpacity(faded)
                self._draw_choices(painter)
                painter.restore()
            if self._can_dismiss:
                self._draw_dismiss(painter)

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
            start, middle, end = (QPointF(cx - 7, cy), QPointF(cx - 2, cy + 5.5),
                                  QPointF(cx + 7.5, cy - 6))
            progress = (self._state_anim.currentTime() / 180
                        if self._state_anim.state() != QAbstractAnimation.State.Stopped else 1)
            if progress < 0.4:
                painter.drawLine(start, start + (middle - start) * (progress / 0.4))
            else:
                painter.drawPolyline(start, middle, middle + (end - middle) * ((progress - 0.4) / 0.6))
        else:
            # A warning or an error: the app's own glyph in a tinted circle,
            # the badge the same notice wears inside the windows.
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
        """(x of the first bar, bar width, distance between two bars, how many
        fit). All of them do, except beside the lengths, where the oldest go
        rather than all of them running together."""
        # A meeting's clock carries an hours field, so it needs more room and
        # the ribbon has to stop earlier.
        left = 46.0
        right = self._ribbon_width() - (74.0 if self.state == "meeting" else
                                        51.0 if self.choosing else 58.0)
        bar_w = 2.6
        count = BARS
        if self.choosing:
            # The last one needs no gap after it.
            count = max(2, min(BARS, int((right - left - bar_w) / BAR_STEP) + 1))
        gap = (right - left - count * bar_w) / max(1, count - 1)
        return left, bar_w, bar_w + gap, count

    def _bar_colour(self, shaped, accent):
        color = QColor(accent if shaped > 0.04 else self.colors["muted"])
        color.setAlphaF(0.35 + 0.65 * min(1.0, shaped * 2.2))
        return color

    def _draw_waveform(self, painter, accent=None):
        accent = accent if accent is not None else self.colors["rec"]
        if self.state == "meeting":
            self._draw_dual_waveform(painter)
            return
        left, bar_w, step, count = self._bars()
        mid = HEIGHT / 2
        painter.setPen(Qt.PenStyle.NoPen)
        for i, level in enumerate(self._smooth_levels(self.levels)[-count:]):
            shaped = min(1.0, level ** 0.55)
            h = 3.0 + shaped * 26.0
            painter.setBrush(self._bar_colour(shaped, accent))
            painter.drawRoundedRect(
                QRectF(left + i * step, mid - h / 2, bar_w, h), 1.3, 1.3
            )

    def _draw_dual_waveform(self, painter):
        """Your microphone above the line, what the speakers play below it.

        Seeing both move is the whole check that a meeting is being captured
        properly: one silent half means that side is not reaching the recording.
        """
        left, bar_w, step, _count = self._bars()
        mid = HEIGHT / 2
        painter.setPen(Qt.PenStyle.NoPen)
        for i, (mine, theirs) in enumerate(zip(self._smooth_levels(self.levels),
                                               self._smooth_levels(self.levels2))):
            x = left + i * step
            for level, accent, up in ((mine, self.colors["rec"], True), (theirs, self.colors["them"], False)):
                shaped = min(1.0, level ** 0.55)
                h = 2.0 + shaped * 12.0
                y = mid - 1.5 - h if up else mid + 1.5
                painter.setBrush(self._bar_colour(shaped, accent))
                painter.drawRoundedRect(QRectF(x, y, bar_w, h), 1.3, 1.3)

    def _draw_time(self, painter):
        font = QFont(self.font())
        font.setPointSizeF(10.0)
        font.setFamilies(["monospace"])
        painter.setFont(font)
        # Beside the lengths the clock outranks them, unless it stands still.
        painter.setPen(self.colors["text" if self.choosing and not self.paused else "muted"])
        mins, secs = divmod(int(self.seconds), 60)
        hours, mins = divmod(mins, 60)
        text = f"{hours}:{mins:02d}:{secs:02d}" if hours else f"{mins}:{secs:02d}"
        width = 62 if hours else 44
        # Beside the lengths there is a gap after it already.
        painter.drawText(
            QRectF(self._ribbon_width() - width - (5 if self.choosing else 12), 0, width, HEIGHT),
            int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight),
            text,
        )

    def _draw_choices(self, painter):
        self._draw_choice(painter, self._length_boxes(), self.length)
        if self._styled:
            self._draw_choice(painter, self._formality_boxes(), self.formality)

    def _draw_choice(self, painter, boxes, chosen):
        """One segmented control, as the home window draws its tabs: a track,
        and the marked word filled in it a little heavier and
        in full colour, so it reads as marked by more than its colour. Under
        the pointer a word is lit on a faint wash, without an edge, which is
        how the home window draws a selected tab. A pause turns the mark down
        until the pointer is back."""
        track = boxes[0][2].united(boxes[-1][2])
        painter.setPen(QPen(self.colors["card_edge"], 1))
        painter.setBrush(self.colors["track"])
        painter.drawRoundedRect(track.adjusted(0.5, 0.5, -0.5, -0.5), 8, 8)
        # Squeezed, the marks move apart less so that no word touches its own.
        roomy = self._styled or track.width() >= self._lengths_width()
        inset = LENGTH_INSET if roomy else 1
        held = "_held" if self._held and not self._hovered else ""
        for key, word, box in boxes:
            marked = key == chosen
            hovered = key == self._hovered and key != self._cleared
            pill = box.adjusted(inset, 3, -inset, -3)
            if marked or hovered:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(self.colors["mark" + held if marked else "lit"])
                painter.drawRoundedRect(pill, 5.5, 5.5)
            painter.setPen(self.colors["text" + held if marked else
                                       "text" if hovered else "muted"])
            font = self._length_font(marked)
            painter.setFont(font)
            painter.drawText(box, int(Qt.AlignmentFlag.AlignCenter),
                             QFontMetrics(font).elidedText(
                                 word, Qt.TextElideMode.ElideRight, math.ceil(box.width())))

    @property
    def _can_dismiss(self):
        return self.dismissable and self.state == "busy"

    def _draw_dismiss(self, painter):
        """A faint cross on the right: without it there is nothing to say the
        box can be clicked away, and a feature nobody can see is not one."""
        cx, cy = self.width() - 18.0, HEIGHT / 2
        pen = QPen(QColor(self.colors["muted"]), 1.6)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawLine(QPointF(cx - 4, cy - 4), QPointF(cx + 4, cy + 4))
        painter.drawLine(QPointF(cx + 4, cy - 4), QPointF(cx - 4, cy + 4))

    def _draw_message(self, painter, message=None):
        message = self.message if message is None else message
        painter.setFont(self._label_font())
        # The words in the text colour, readable on any backdrop; the icon on
        # the left carries the red or the amber.
        painter.setPen(self.colors["text"])
        # Leave the cross its corner rather than running the text under it, and
        # beside the lengths use the room up to the gap before them.
        end = 0 if self._sharing else 14 + (18 if self._can_dismiss else 0)
        box = QRectF(46, 0, self._ribbon_width() - 46 - end, HEIGHT)
        metrics = QFontMetrics(self._label_font())
        text = metrics.elidedText(message, Qt.TextElideMode.ElideRight, int(box.width()))
        painter.drawText(
            box, int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), text
        )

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
