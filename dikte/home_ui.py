"""Task-first native desktop window backed by the application controllers."""

import datetime
import re
import shutil
import time

from PyQt6.QtCore import QEvent, QPoint, QRectF, Qt, QSize, QTimer
from PyQt6.QtGui import (
    QActionGroup, QColor, QFont, QFontMetrics, QIcon, QPainter, QPen, QPixmap,
)
from PyQt6.QtWidgets import (
    QAbstractItemView, QApplication, QBoxLayout, QButtonGroup, QDialog, QFrame,
    QGridLayout, QHBoxLayout, QLabel,
    QListWidget, QListWidgetItem, QPlainTextEdit, QProgressBar, QPushButton, QScrollArea, QSizePolicy,
    QStackedWidget, QTextBrowser, QToolButton, QVBoxLayout, QWidget,
)

from . import api, assistant, audio, cleanup, config as cfg, ggml, hotkey, overlay, profiles
from .i18n import t
from .settings_ui import (CLEANUP_PROVIDERS, CODEX_SANDBOXES, PERMISSION_MODES, UNRESTRICTED,
                          UNRESTRICTED_LINE, _retryable, agent_name, history_brief, history_context, history_kind, history_title)
from .setup_ui import SetupDialog
from . import theme
from . import widgets


def _label(text="", name="", centered=False):
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    label.setObjectName(name)
    if centered:
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    return label


def _button(text, callback, name=""):
    button = QPushButton(text)
    button.setObjectName(name)
    button.setAutoDefault(False)
    button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
    button.clicked.connect(callback)
    return button


def microphone_icon(recording=False, color="#172434"):
    """A scalable microphone outline, independent of the desktop icon theme."""
    pixmap = QPixmap(80, 80)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QPen(QColor(color), 4, Qt.PenStyle.SolidLine,
                        Qt.PenCapStyle.RoundCap))
    if recording:
        painter.setBrush(QColor(color))
        painter.drawRoundedRect(26, 26, 28, 28, 3, 3)
    else:
        painter.drawRoundedRect(32, 12, 16, 36, 8, 8)
        painter.drawArc(22, 28, 36, 30, 180 * 16, 180 * 16)
        painter.drawLine(40, 58, 40, 68)
    painter.end()
    return QIcon(pixmap)


def relative_time(stamp, now=None):
    """"Just now" for the last minute, then the way the history list says it."""
    now = now or datetime.datetime.now()
    try:
        when = datetime.datetime.fromisoformat(str(stamp).strip())
    except ValueError:
        return widgets.short_time(stamp, now)
    if datetime.timedelta(0) <= now - when < datetime.timedelta(minutes=1):
        return t("Just now")
    return widgets.short_time(stamp, now)


# The window's margin on either side of its pages.
MARGIN = 20
# The capture button, the height of the pills beside it, and the gap to them:
# the larger one, or down to the smaller where a large font needs the room.
DISC, PILL, PILL_GAPS = 112, 36, (14, 8)
# The window width from which Dictation puts the recent entries beside it.
WIDE_DICTATION = 1100
# How many of them are read; the column shows as many as it has room for.
RECENT_ROWS = 30
# The window width from which the two ways to set up sit side by side.
WIDE_SETUP = 560
# The narrowest the profile chip is cut to before it takes a line of its own.
CHIP_MIN = 130
# The window height under which the empty assistant page gives one example.
LOW = 560
# The room under a notice above the record button, the lines' own gap aside.
NOTICE_GAP = 4
# Between the lines around the record button, between the meter and the button
# it belongs to, and between the shortcut line and the card under it, far
# enough for the line not to read as that card's caption.
LINE_GAP, STATE_GAP, CARD_GAP = 6, 16, 24
KEYCAP_AIR = 4
# Between the rows of a page (_template).
PAGE_GAP = 10
# The history list's width when the reading pane sits beside it.
HISTORY_LIST = 440


def settings_icon(color="#B2C1D1"):
    pixmap = QPixmap(48, 48)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QPen(QColor(color), 3, Qt.PenStyle.SolidLine,
                        Qt.PenCapStyle.RoundCap))
    painter.translate(24, 24)
    painter.drawEllipse(-12, -12, 24, 24)
    painter.drawEllipse(-4, -4, 8, 8)
    for _ in range(8):
        painter.drawLine(0, -12, 0, -17)
        painter.rotate(45)
    painter.end()
    return QIcon(pixmap)


def _model_location(model, provider, local_state=None):
    model = model or t("Model not selected")
    if provider == "local":
        kind = ggml.accel_kind(local_state or {})
        location = t("Local GPU") if kind == "gpu" else t("Local CPU") if kind == "cpu" else t("Local")
    else:
        location = "CLI" if provider in ("claude", "codex", "agy") else "API"
    return f"{model} ({location})"


def processing_locations(conf, mode="dictation", file_cleanup=None, file_timestamps=None):
    """Display configured model IDs and observed local acceleration, never keys."""
    parts = processing_parts(conf, mode, file_cleanup, file_timestamps)
    location = t("Dictation: {sound} / Cleanup: {text}", sound=parts["sound"], text=parts["text"])
    if "minutes" in parts:
        location += " / " + t("Minutes: {model}", model=parts["minutes"])
    elif "assistant" in parts:
        location += " / " + t("Assistant: {model}", model=parts["assistant"])
    return location


def short_model(full):
    """"openai/whisper-1 (API)" as a chip says it: "whisper-1 · API"."""
    match = re.match(r"^(.*) \(([^()]*)\)$", full)
    if not match:
        return full
    return f"{match.group(1).rsplit('/', 1)[-1]} · {match.group(2)}"


def where_label(provider, service=""):
    """Where a job runs, in a word or two: the service, the program, or this
    computer. The model itself is for the tooltip."""
    if provider == "local":
        return t("This computer")
    names = {value: label for label, value in CLEANUP_PROVIDERS}
    names.update({"claude": "Claude Code", "codex": "Codex", "agy": "Antigravity"})
    return service or t(names.get(provider, provider))


def speech_model(conf, mode="dictation", file_timestamps=None):
    """(target, model id) for the speech model `mode` will run: the
    timestamped one for a meeting or a timestamped file. The id may be
    empty (a custom server left to pick, or nothing chosen yet)."""
    target = conf.transcribe_target()
    model = target.model
    timestamps = conf["file_timestamps"] if file_timestamps is None else file_timestamps
    if mode == "meeting" or (mode == "file" and timestamps):
        model = api.timestamp_model(target.provider, target.model, target.file_model, target.preset)
    return target, (model or "").strip()


def model_name(model, provider=""):
    """A model id the way a chip says it: "openai/whisper-1" is "Whisper 1",
    the local "ggml-large-v3-turbo-q5_0.bin" is "Whisper Large v3 Turbo"."""
    return ggml.model_title(model) if provider == "local" else widgets.model_label(model)


def _rewrite_location(conf, local, *, role="cleanup"):
    provider = cleanup.provider(conf, role=role)
    model = cleanup.model(conf, role=role)
    if provider in ("codex", "agy") and not conf[f"{role}_{provider}_model"].strip():
        model = t("{name} default model", name="Codex" if provider == "codex" else "Antigravity")
    elif provider == "custom" and not conf.custom_target("cleanup").model:
        model = (t("{name} default model", name=t("Custom server"))
                 if conf.custom_preset("cleanup") == "other" else t("Model not selected"))
    return _model_location(model, provider, local)


def processing_parts(conf, mode="dictation", file_cleanup=None, file_timestamps=None):
    """Each model a mode uses, as "model (where)"; keyed by its job."""
    target, sound_model = speech_model(conf, mode, file_timestamps)
    local = ggml.state()
    if target.provider == "custom" and target.preset == "other" and not sound_model:
        sound_model = t("{name} default model", name=target.service)
    sound = _model_location(sound_model, target.provider, local.get("whisper"))
    enabled = conf["cleanup_enabled"]
    if mode == "file":
        enabled = conf["file_cleanup"] if file_cleanup is None else file_cleanup
    elif mode == "meeting":
        enabled = conf["meeting_cleanup"]
    elif mode == "ask":
        enabled = conf["assistant_cleanup"]
    text = _rewrite_location(conf, local.get("llama")) if enabled else t("Editing off")
    parts = {"sound": sound, "text": text}
    if mode == "meeting":
        parts["minutes"] = _rewrite_location(conf, local.get("llama"), role="meeting")
    elif mode == "ask":
        provider = assistant.provider(conf)
        parts["assistant"] = _model_location(assistant_model(conf), provider)
    return parts


def assistant_model(conf):
    """The agent's model as a person reads it: a CLI or a server of your own
    left to choose is its default model, and a gateway preset with none chosen
    is empty (the caller says "not selected")."""
    provider = assistant.provider(conf)
    if provider in ("codex", "agy") and not conf[f"assistant_{provider}_model"].strip():
        return t("{name} default model", name=assistant.display_name(conf))
    if provider == "custom":
        target = conf.custom_target("assistant")
        if target.model:
            return target.model
        if target.preset == "other":
            return t("{name} default model", name=t("Custom server"))
        return ""
    return assistant.model(conf)


class CaptureButton(QPushButton):
    """The round record button. While the recording is being transcribed it
    is progress and no button: a ring turns, so waiting reads as working
    rather than stuck, and the seconds so far stand inside it."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._angle = 0
        self.elapsed = ""
        self._spin = QTimer(self)
        self._spin.setInterval(40)
        self._spin.timeout.connect(self._turn)

    def set_live(self, role):
        """The disc in the colour of what goes on: "rec" while it records,
        "warn" while that is paused, "busy" while the last recording is on its
        way (no colour of its own, so that the ring stands out), "" otherwise."""
        if (self.property("live") or "") != role:
            self.setProperty("live", role)
            self.style().unpolish(self)
            self.style().polish(self)

    def set_busy(self, busy, elapsed=""):
        if elapsed != self.elapsed:
            self.elapsed = elapsed
            self.update()
        if busy and not self._spin.isActive():
            self._spin.start()
        elif not busy and self._spin.isActive():
            self._spin.stop()
            self.update()

    @property
    def busy(self):
        return self._spin.isActive()

    def _turn(self):
        self._angle = (self._angle - 12) % 360
        self.update()

    def paintEvent(self, event):
        super().paintEvent(event)
        if not self._spin.isActive():
            return
        colors = widgets.colors_for(self)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(colors["accent"]), 5, Qt.PenStyle.SolidLine,
                            Qt.PenCapStyle.RoundCap))
        rect = QRectF(self.rect()).adjusted(3, 3, -3, -3)
        painter.drawArc(rect, self._angle * 16, 100 * 16)
        # The size of a heading, as the state over it has.
        font = widgets.tabular(self.font())
        font.setPointSizeF(font.pointSizeF() + 6)
        painter.setFont(font)
        painter.setPen(QColor(colors["text"]))
        painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self.elapsed)
        painter.end()


class Spinner(QWidget):
    """A small turning arc beside words that say what is going on; it turns
    only while it is on screen."""

    def __init__(self, size=16, parent=None):
        super().__init__(parent)
        self.setFixedSize(size, size)
        self._angle = 90
        self._spin = QTimer(self)
        self._spin.setInterval(40)
        self._spin.timeout.connect(self._turn)

    def _turn(self):
        self._angle = (self._angle - 12) % 360
        self.update()

    def showEvent(self, event):
        self._spin.start()
        super().showEvent(event)

    def hideEvent(self, event):
        self._spin.stop()
        super().hideEvent(event)

    def paintEvent(self, _event):
        colors = widgets.colors_for(self)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5)
        for color, start, span in ((colors["border"], 0, 360), (colors["accent"], self._angle, 110)):
            painter.setPen(QPen(QColor(color), 2.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.drawArc(rect, start * 16, span * 16)
        painter.end()


def _pill(name, words, callback, danger=False):
    """A button beside the main one while something records: an icon and its
    word."""
    button = widgets.body_sized(_button(words, callback, "pillDanger" if danger else "pill"))
    button.setIconSize(QSize(18, 18))
    button.glyph = name
    return button


def _pill_width(button, *words):
    """The width of a pill that says the longest of `words`."""
    metrics = button.fontMetrics()
    return max(metrics.horizontalAdvance(t(word)) for word in words) + button.iconSize().width()


class SplitPill(QToolButton):
    """A red pill with a second way behind the arrow at its right end. A press
    on the word does what it says; the other takes a second press, in the
    menu."""

    ARROW = 24

    def __init__(self, name, words, callback, parent=None):
        super().__init__(parent)
        self.setObjectName("pillDanger")
        self.setText(words)
        self.setIconSize(QSize(18, 18))
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        self.setMenu(widgets.Menu(self, button=self))
        self.menu().setToolTipsVisible(True)
        self.glyph = name
        self.clicked.connect(callback)
        widgets.body_sized(self)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Down:
            self.showMenu()
            return
        super().keyPressEvent(event)

    def paintEvent(self, event):
        super().paintEvent(event)
        size = 12
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.translate(self.width() - self.ARROW / 2 - 2, self.height() / 2)
        painter.rotate(90)
        painter.drawPixmap(QRectF(-size / 2, -size / 2, size, size),
                           widgets.glyph_pixmap("chevron", widgets.colors_for(self)["danger"], size),
                           QRectF(0, 0, 2 * size, 2 * size))
        painter.end()


def _turns(*buttons, size):
    """Buttons that take turns in one place, all of one size. Hidden, the
    place stays, so the button beside it never moves."""
    slot = QStackedWidget()
    for button in buttons:
        button.setFixedSize(size)
        slot.addWidget(button)
    slot.setFixedSize(size)
    policy = slot.sizePolicy()
    policy.setRetainSizeWhenHidden(True)
    slot.setSizePolicy(policy)
    return slot


class _FitLayout(QVBoxLayout):
    """A page layout that fills the window rather than asking for the height
    its wrapped labels would like. Those pages hold a list and a reader that
    scroll on their own; a page that scrolled as well would put the reader's
    buttons below the fold (one scroller, not two). The page still scrolls
    once the window is smaller than its minimum."""

    def hasHeightForWidth(self):
        return False


class SetupTile(QPushButton):
    """One way to get started: an icon in a tinted badge, a title, the one
    line that decides between it and the other, and an arrow, since the whole
    tile is one button. The one that fits this computer says "Recommended"
    beside its title and has the accent's edge."""

    def __init__(self, glyph, title, line, callback, recommended=False, parent=None):
        super().__init__(parent)
        self.setObjectName("tile")
        self.setProperty("recommended", recommended)
        self.setAutoDefault(False)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName(title)
        self.setAccessibleDescription(f"{line} {t('Recommended')}" if recommended else line)
        row = QHBoxLayout(self)
        row.setContentsMargins(16, 20, 12, 20)
        row.setSpacing(14)
        row.addWidget(widgets.Badge(glyph, "accent", 44), 0, Qt.AlignmentFlag.AlignVCenter)
        text = QVBoxLayout()
        text.setSpacing(5)
        self.title = _label(title, "tiletitle")
        self.title.setWordWrap(False)
        self.line = _label(line, "muted")
        self.recommended = _label(t("Recommended"), "badgeText", True)
        self.recommended.setWordWrap(False)
        self.recommended.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Maximum)
        # Its height is the title line's in both, so the lines under it are level.
        policy = self.recommended.sizePolicy()
        policy.setRetainSizeWhenHidden(True)
        self.recommended.setSizePolicy(policy)
        self.recommended.setVisible(recommended)
        arrow = widgets.GlyphLabel("chevron", "muted", 18)
        for label in (self.title, self.line, self.recommended, arrow):
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        # On one line, or the second under the first in a narrow tile.
        top = widgets.FlowLayout(spacing=4, across=8)
        top.addWidget(self.title)
        top.addWidget(self.recommended)
        # The badge, the words and the arrow on one middle line.
        text.addStretch(1)
        text.addLayout(top)
        text.addWidget(self.line)
        text.addStretch(1)
        row.addLayout(text, 1)
        row.addWidget(arrow, 0, Qt.AlignmentFlag.AlignVCenter)
        policy = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)
        self.clicked.connect(callback)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return max(self.layout().heightForWidth(width), self.layout().minimumSize().height())

    def sizeHint(self):
        return self.layout().sizeHint()

    def minimumSizeHint(self):
        return self.layout().minimumSize()


def conversation(rows, minutes, since=None, limit=6):
    """The assistant exchanges of the conversation still running: the newest
    command, and the ones before it that came within `minutes` of each other,
    the way the assistant itself carries a conversation on. Questions about
    a selection are answered on their own and are left out, as are commands
    from before `since` (a new conversation started here)."""
    def when(row):
        try:
            return datetime.datetime.fromisoformat(str(row.get("ts", "")).strip())
        except ValueError:
            return None
    asks = [row for row in rows if row.get("mode") == "ask" and "assist" not in row
            and not row.get("failed")]
    if since is not None:
        asks = [row for row in asks if (when(row) or since) > since]
    if not asks:
        return []
    thread = [asks[-1]]
    if minutes > 0:
        for row in reversed(asks[:-1]):
            older, newer = when(row), when(thread[0])
            if (older is None or newer is None or len(thread) >= limit
                    or (newer - older).total_seconds() > minutes * 60):
                break
            thread.insert(0, row)
    return thread


class ChatThread(QScrollArea):
    """The running conversation with the assistant: each question as a tinted
    block, each reply as a card under it, newest at the bottom. While an
    answer is on its way, what the assistant is doing stands in its place."""

    # What a copy button has around its glyph.
    AROUND = 6

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setAccessibleName(t("Conversation"))
        body = QWidget()
        body.setObjectName("thread")
        self.column = QVBoxLayout(body)
        self.column.setContentsMargins(0, 0, 0, 0)
        self.column.setSpacing(10)
        self.setWidget(body)
        widgets.SteadyBar(self)
        self._status = None
        self._spec = None
        self._plain = ""
        self._bubbles = []
        # Kept at the newest exchange while the cards settle their heights,
        # until the user scrolls back on purpose.
        self._stick = True
        bar = self.verticalScrollBar()
        bar.rangeChanged.connect(lambda *_: self._stick and self._to_end())
        bar.actionTriggered.connect(self._scrolled_by_hand)

    def _fit_bubbles(self):
        """Each question as wide as its text, up to three quarters of the
        thread; wrapped labels otherwise settle on a narrow guess."""
        room = int(self.viewport().width() * 0.75) - 28
        for label in self._bubbles:
            try:
                width = label.fontMetrics().horizontalAdvance(label.text()) + 4
                label.setMinimumWidth(max(40, min(width, room)))
            except RuntimeError:
                pass

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_bubbles()

    def _clear(self):
        self._bubbles = []
        self._status = None
        while self.column.count():
            item = self.column.takeAt(0)
            if item.widget():
                item.widget().hide()
                item.widget().deleteLater()
            elif item.layout():
                while item.layout().count():
                    inner = item.layout().takeAt(0)
                    if inner.widget():
                        inner.widget().hide()
                        inner.widget().deleteLater()

    def _question(self, text):
        bubble = QFrame()
        bubble.setObjectName("bubble")
        inside = QVBoxLayout(bubble)
        inside.setContentsMargins(14, 8, 14, 8)
        label = _label(text)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        label.setAccessibleName(t("You asked: {question}", question=text))
        inside.addWidget(label)
        bubble.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred)
        self._bubbles.append(label)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.addSpacing(56)
        row.addStretch(1)
        row.addWidget(bubble)
        self.column.addLayout(row)

    def _answer(self, text, meta):
        card = QFrame()
        card.setObjectName("result")
        inside = QVBoxLayout(card)
        # The copy button is larger than its glyph, and it is the glyph that
        # ends where the text does, on the right and at the bottom.
        inside.setContentsMargins(widgets.CARD_PAD, widgets.CARD_PAD - 4,
                                  widgets.CARD_PAD - self.AROUND, widgets.CARD_PAD - 4 - self.AROUND)
        inside.setSpacing(6)
        label = _label(text)
        label.setContentsMargins(0, 0, self.AROUND, 0)
        # A long answer reads at the line length every transcript does. The
        # card is what is capped: a label narrower than its card is given the
        # height its text would take at the card's width, and loses a line.
        card.setMaximumWidth(widgets.READING_MAX + 2 * widgets.CARD_PAD)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse
                                      | Qt.TextInteractionFlag.TextSelectableByKeyboard)
        label.setAccessibleName(t("Assistant reply"))
        label.setAccessibleDescription(text)
        inside.addWidget(label)
        actions = QHBoxLayout()
        actions.addWidget(_label(meta, "meta"), 1)
        copy = widgets.GlyphButton("copy", t("Copy this reply"))
        copy.setObjectName("plain")
        copy.clicked.connect(lambda: self._copy(copy, text))
        actions.addWidget(copy)
        inside.addLayout(actions)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(card, 1)
        row.addStretch(0)
        self.column.addLayout(row)

    @staticmethod
    def _copy(button, text):
        """Copy a reply, with a check in place of the glyph for a moment."""
        QApplication.clipboard().setText(text)

        def show(name):
            try:
                button.name = name
                button.restyle()
            except RuntimeError:
                pass  # the conversation moved on while the timer ran
        show("check")
        QTimer.singleShot(1500, lambda: show("copy"))

    def _working(self):
        """Where the next answer will be: a spinner and what is being done."""
        row = QHBoxLayout()
        row.setContentsMargins(widgets.CARD_PAD, 4, 0, 4)
        row.setSpacing(10)
        row.addWidget(Spinner(), 0, Qt.AlignmentFlag.AlignVCenter)
        self._status = _label()
        self._status.setWordWrap(False)
        row.addWidget(self._status, 1, Qt.AlignmentFlag.AlignVCenter)
        self.column.addLayout(row)

    def set_status(self, words, clock=""):
        """What the assistant is doing now, and for how long; the clock is
        left out of what a screen reader is told."""
        if self._status is not None:
            self._status.setText(words + clock)
            if self._status.accessibleName() != words:
                self._status.setAccessibleName(words)

    def status(self):
        return self._status.text() if self._status is not None else ""

    def set_thread(self, exchanges, pending=None, busy=False):
        """`exchanges` are (question, answer, meta). While `busy`, `pending`
        (the question on its way) follows them, and under it set_status."""
        spec = (tuple(exchanges), pending, busy)
        if spec == self._spec:
            return
        self._spec = spec
        self._clear()
        plain = []
        for question, answer, meta in exchanges:
            if question:
                self._question(question)
                plain.append(question)
            self._answer(answer, meta)
            plain.append(answer)
        if busy and pending:
            self._question(pending)
            plain.append(pending)
        if busy:
            self._working()
        self.column.addStretch(1)
        self._plain = "\n\n".join(plain)
        self._fit_bubbles()
        # Newest at the bottom, and the bottom in view.
        self._stick = True
        QTimer.singleShot(0, self._to_end)

    def _scrolled_by_hand(self, *_):
        # After the scroll has moved: whether it ended at the bottom.
        QTimer.singleShot(0, self._settle_stick)

    def _settle_stick(self):
        bar = self.verticalScrollBar()
        self._stick = bar.value() >= bar.maximum()

    def _to_end(self):
        try:
            bar = self.verticalScrollBar()
            bar.setValue(bar.maximum())
        except RuntimeError:
            pass

    def text(self):
        return self._plain


# Under this width the home window leaves out what it can do without.
NARROW = 540

# How long a meeting source may stay silent before the page says so.
SILENT_SECONDS = 5
# A level under this is no sound at all, as far as the meters are concerned.
QUIET = 0.05


class HomeWindow(QWidget):
    """Own navigation and presentation; recording and processing stay in Dikte."""

    MODES = (("dictation", "Dictation", "mic"), ("file", "File", "doc"),
             ("meeting", "Meeting", "meeting"), ("ask", "Assistant", "sparkle"),
             ("history", "History", "history"))

    def __init__(self, controller, settings):
        super().__init__()
        self.controller = controller
        self.conf = controller.conf
        self.settings = settings
        self.mode = "dictation"
        self._last_result = None
        self._last_answer = None
        # The entry whose text the Latest text box was last given.
        self._shown_result = None
        self._busy_since = None
        self._ask_since = None
        self._failure_row = None
        # The settings page a failure sends to, "" for one that needs none.
        self._account_page = ""
        self._warned = False
        self._exchanges = []
        self._reset_at = None
        self._invite = False
        self._heard_at = {}
        # Since when a dictation or a command is listened to, and whether
        # anything was heard in it yet (_deaf).
        self._voice_since, self._voice_heard = None, False
        # Whether a running dictation leaves Latest text no room (_fit_latest).
        self._crowded = False
        # Whether its card takes the height the page has left (_share_height).
        self._card_fills = False
        self._meeting_was = "idle"
        self.setObjectName("home")
        self.setWindowTitle("Dikte")
        theme.apply(self, self.conf["theme"])
        self._theme_name = None
        root = QVBoxLayout(self)
        # The room a page keeps for its scroll bar lies in the margin on the
        # right, so the pages themselves end where the tab bar does.
        # At the bottom each page brings its own margin (_template), so one
        # that scrolls runs on to the window's edge.
        root.setContentsMargins(MARGIN, 16, MARGIN - widgets.SCROLL_BAR, 0)
        root.setSpacing(12)
        navigation = self.navigation = QHBoxLayout()
        navigation.setSpacing(8)
        self.mode_group = QButtonGroup(self)
        self.mode_buttons = {}
        # One segmented control rather than five boxed buttons: the row says
        # where you are without weighing more than the page under it. History
        # is a segment like the others.
        self.segments = QFrame()
        self.segments.setObjectName("segments")
        segments = QHBoxLayout(self.segments)
        segments.setContentsMargins(3, 3, 3, 3)
        segments.setSpacing(2)
        for name, title, _glyph in self.MODES:
            button = _button(t(title), lambda checked=False, name=name: self.show_mode(name), "mode")
            button.setCheckable(True)
            button.setIconSize(QSize(16, 16))
            button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            self.mode_group.addButton(button)
            segments.addWidget(button, 1)
            self.mode_buttons[name] = button
        navigation.addWidget(self.segments, 1)
        self.settings_button = _button("", controller.open_settings, "settings")
        self.settings_button.setIcon(settings_icon())
        self.settings_button.setIconSize(QSize(20, 20))
        self.settings_button.setFixedWidth(38)
        self.settings_button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Minimum)
        self.settings_button.setToolTip(t("Settings"))
        self.settings_button.setAccessibleName(t("Settings"))
        navigation.addWidget(self.settings_button)
        root.addLayout(navigation)
        self.pages = QStackedWidget()
        root.addWidget(self.pages, 1)
        self.mode_pages = {}
        # One width for every tab, and the tab bar above capped to the same
        # (_center_navigation), so nothing moves sideways between tabs.
        self.mode_pages["dictation"] = self._scrolled(self._capture_page())
        self._dictation_page = self.mode_pages["dictation"].widget()
        self.mode_pages["file"] = self._scrolled(self._file_page())
        self.mode_pages["meeting"] = self._scrolled(self._meeting_page())
        # Its conversation scrolls on its own, and has the margin for its bar.
        self.mode_pages["ask"] = self._scrolled(
            self._assistant_page(), widgets.PAGE_MAX + widgets.SCROLL_BAR, steady=False)
        self.mode_pages["history"] = self._scrolled(self._history_page())
        for page in self.mode_pages.values():
            self.pages.addWidget(page)
        # Only while no speech model is chosen (_refresh_models): the ones in
        # use are listed under Models.
        self.footer = widgets.ChipRow(max_width=260)
        self.footer.setContentsMargins(0, 0, widgets.SCROLL_BAR, 14)
        root.addWidget(self.footer)
        self._timer = QTimer(self)
        self._timer.setInterval(500)
        self._timer.timeout.connect(self.refresh)
        self._timer.start()
        # The meters move at the pace of the sound, not of the status line;
        # this one runs only while something records.
        self._meter_timer = QTimer(self)
        self._meter_timer.setInterval(50)
        self._meter_timer.timeout.connect(self._feed_meters)
        settings.applied.connect(self.refresh)
        settings.applied.connect(self._refresh_setup_hint)
        settings.shortcuts_changed.connect(self._refresh_setup_hint)
        settings.file_cleanup.toggled.connect(self.refresh)
        settings.file_timestamps.toggled.connect(self.refresh)
        settings.transcriber.finished.connect(self.refresh_results)
        settings.history.model().rowsRemoved.connect(self.refresh_results)
        settings.history.model().modelReset.connect(self.refresh_results)
        self.resize(720, 640)
        screen = self.screen()
        if screen:
            room = screen.availableGeometry()
            self.resize(min(720, room.width() - 40), min(640, room.height() - 80))
        self.setMinimumSize(440, 380)
        self._refresh_setup_hint()
        self.show_mode("dictation")
        self.refresh_results()

    @staticmethod
    def _scrolled(page, cap=widgets.PAGE_MAX, steady=True):
        page.setMaximumWidth(cap)
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        area.setFrameShape(QFrame.Shape.NoFrame)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        area.setWidget(page)
        if steady:
            widgets.SteadyBar(area)
        return area

    @staticmethod
    def _template(headline, *rows, fit=False):
        """The page every task shares: a headline (or None), then its rows."""
        page = QWidget()
        layout = _FitLayout(page) if fit else QVBoxLayout(page)
        layout.setContentsMargins(0, 6, 0, MARGIN)
        layout.setSpacing(PAGE_GAP)
        if headline is not None:
            layout.addWidget(headline)
        for row in rows:
            if isinstance(row, tuple):
                layout.addWidget(row[0], row[1])
            elif isinstance(row, QHBoxLayout):
                layout.addLayout(row)
            elif row.maximumWidth() < 16777215:
                # Against the left edge with the title, not centred, and as
                # wide as its cap allows.
                line = QHBoxLayout()
                line.setContentsMargins(0, 0, 0, 0)
                line.addWidget(row, 1)
                line.addStretch(0)
                layout.addLayout(line)
            else:
                layout.addWidget(row)
        return page, layout

    @staticmethod
    def _centered(*items):
        row = QHBoxLayout()
        row.setSpacing(14)
        row.addStretch(1)
        for item in items:
            row.addWidget(item, 0, Qt.AlignmentFlag.AlignVCenter)
        row.addStretch(1)
        return row

    @staticmethod
    def _card(*items):
        """A result card with the padding every card uses (widgets.card)."""
        return widgets.card(*items)

    def _source_button(self):
        button = _button(t("Change microphone"), self._change_microphone, "accent")
        button.setToolTip(t("Opens Recording and pasting. The next recording uses the "
                            "microphone chosen there."))
        widgets.roomy(button)
        button.hide()
        return button

    def _capture_page(self):
        self.capture_status = _label("", "heading")
        # The level of what the microphone hears, under the clock, while it
        # records: the same levels the corner indicator draws.
        self.capture_meter = widgets.LevelMeter(role="rec")
        self.capture_meter.setFixedWidth(320)
        # Its line is there without it too, so that the state stays on one
        # line from recording to transcribing.
        policy = self.capture_meter.sizePolicy()
        policy.setRetainSizeWhenHidden(True)
        self.capture_meter.setSizePolicy(policy)
        self.capture_meter.hide()
        # What the next dictation uses: picking by the program in front, the
        # profile chosen by hand, and a translation if it makes one. A menu
        # switches it, the way Use this profile does under Settings.
        # Parented from the start: shown before it is placed in a layout,
        # a parentless chip would come up as a window of its own.
        self.profile_chip = QToolButton(self)
        self.profile_chip.setObjectName("profilechip")
        self.profile_chip.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.profile_chip.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.profile_chip.setIconSize(QSize(14, 14))
        self.profile_chip.setCursor(Qt.CursorShape.PointingHandCursor)
        self.profile_menu = widgets.Menu(self.profile_chip, button=self.profile_chip)
        self.profile_menu.aboutToShow.connect(self._fill_profile_menu)
        self.profile_chip.setMenu(self.profile_menu)
        self.profile_chip.hide()
        # The state and its meter right over the capture button, on its axis,
        # in a strip that keeps its height while there is nothing to say: the
        # button stays under the pointer that just pressed it.
        self.capture_header = widgets.StateHeader(self.capture_status, [self.capture_meter])
        self.capture_button = CaptureButton()
        self.capture_button.setObjectName("capture")
        self.capture_button.setAutoDefault(False)
        self.capture_button.clicked.connect(self._press)
        self._mic_icon = microphone_icon()
        self._stop_icon = microphone_icon(recording=True)
        self.capture_button.setIcon(self._mic_icon)
        self.capture_button.setIconSize(QSize(44, 44))
        self.capture_button.setFixedSize(DISC, DISC)
        # Pause on one side of the button, and on the other everything that
        # throws the recording away: Discard, which can be taken back for a
        # moment, and behind its arrow Start over, which cannot. While the
        # last one is on its way the same two places hold a new recording and
        # the way to stop.
        self.pause_button = _pill("pause", t("Pause"), self._pause)
        self.cancel_button = SplitPill("trash", t("Discard"), self._cancel_capture)
        self.start_over_action = self.cancel_button.menu().addAction(
            t("Start over"), self._start_over)
        self.start_over_action.setToolTip(t("Discard this recording and record again"))
        self.again_button = _pill("mic", t("Record new"), self._capture)
        self.stop_button = _pill("close", t("Cancel"), self._stop_transcription)
        self.stop_button.setToolTip(t("Stops here. The recording stays in the history."))
        size = QSize(max(_pill_width(self.pause_button, "Pause", "Resume", "Record new", "Cancel") + 40,
                         _pill_width(self.cancel_button, "Discard") + 26 + SplitPill.ARROW), PILL)
        self.left_slot = _turns(self.pause_button, self.again_button, size=size)
        self.right_slot = _turns(self.cancel_button, self.stop_button, size=size)
        self.capture_row = QWidget()
        capture_column = self._capture_column = QVBoxLayout(self.capture_row)
        capture_column.setContentsMargins(0, 0, 0, 0)
        capture_column.setSpacing(LINE_GAP)
        self._capture_buttons = QWidget()
        self._capture_buttons.setLayout(self._centered(
            self.left_slot, self.capture_button, self.right_slot))
        # The strip: the state at its head, level with the profile chip at its
        # right end, or under it where the two would meet
        # (_place_profile_chip). In the state's place, while nothing records,
        # how the last dictation ended.
        self._capture_strip = QWidget()
        self._capture_top = QGridLayout(self._capture_strip)
        self._capture_top.setContentsMargins(0, 0, 0, 0)
        self._capture_top.setVerticalSpacing(7)
        self._capture_top.setRowStretch(2, 1)
        self.capture_header.setContentsMargins(0, 0, 0, STATE_GAP - LINE_GAP)
        self._capture_top.addWidget(self.capture_header, 1, 0, 2, 1, Qt.AlignmentFlag.AlignTop)
        self._capture_top.addWidget(self.profile_chip, 0, 0, Qt.AlignmentFlag.AlignRight
                                    | Qt.AlignmentFlag.AlignTop)
        self._chip_place = None
        self._chip_words = ""
        capture_column.addWidget(self._capture_strip)
        capture_column.addWidget(self._capture_buttons)
        # What the button does, in a word: Record, then where a stop from here
        # puts the text, which is not where the shortcut under it does.
        self.capture_action = _label("", "action", True)
        self.capture_action.setWordWrap(False)
        policy = self.capture_action.sizePolicy()
        policy.setRetainSizeWhenHidden(True)
        self.capture_action.setSizePolicy(policy)
        capture_column.addWidget(self.capture_action)
        # The shortcut as keycaps and where its text goes, one line; right
        # after setup the same line carries the invitation instead.
        self.capture_hint = widgets.KeyHint()
        self.capture_shortcut = self.capture_hint
        # How the last dictation ended: a plain line when it went well, a
        # notice strip when it did not, which stays until the next one so a
        # failure is not gone with the indicator that announced it. A failure
        # offers what can be done about it right there.
        self.capture_error = widgets.StatusLine()
        self.capture_error.setContentsMargins(0, 0, 0, NOTICE_GAP)
        self.capture_error.line.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.capture_retry = _button(t("Try again"), self._retry_failure, "link")
        self.capture_error.notice.add_action(self.capture_retry)
        self.capture_details = _button(t("Show in history"), self._show_failure, "link")
        self.capture_error.notice.add_action(self.capture_details)
        self.capture_undo = _button(t("Undo"), self._restore_discarded, "link")
        self.capture_undo.setToolTip(t("Transcribe it after all; the text is copied."))
        self.capture_error.notice.add_action(self.capture_undo)
        # Over the button, in the room the state has while something records:
        # neither the button nor the shortcut under it moves when one comes.
        self._capture_top.addWidget(self.capture_error, 2, 0, Qt.AlignmentFlag.AlignBottom)
        # In the meter's place while no sound arrives: a meter that shows none
        # says less than the way to another microphone.
        self.capture_source = self._source_button()
        self._capture_top.addWidget(self.capture_source, 2, 0, Qt.AlignmentFlag.AlignBottom
                                    | Qt.AlignmentFlag.AlignHCenter)
        # A key the desktop does not have yet is installed from here
        # (_show_hint).
        self.setup_shortcut = _button("", self._set_up_shortcut, "accent")
        widgets.roomy(self.setup_shortcut)
        self._key_state = "live"
        self._capture_line = QWidget()
        hint = self._hint_row = QBoxLayout(QBoxLayout.Direction.LeftToRight, self._capture_line)
        hint.setContentsMargins(0, 0, 0, 0)
        hint.setSpacing(14)
        hint.addStretch(1)
        for part in (self.capture_hint, self.setup_shortcut):
            hint.addWidget(part, 0, Qt.AlignmentFlag.AlignCenter)
        hint.addStretch(1)
        # The line is as tall as the button it can hold, a little over its
        # keycaps, which is part of the distance to the card.
        under = CARD_GAP - KEYCAP_AIR - PAGE_GAP
        self._capture_line.setContentsMargins(0, 0, 0, under)
        self._capture_line.setMinimumHeight(self.setup_shortcut.sizeHint().height() + under)

        # First run: nothing can transcribe yet, so the page offers the ways
        # to set that up instead of a microphone that cannot work. Two of
        # them, side by side: one is all it takes.
        self.setup_tile = QWidget()
        tiles = QVBoxLayout(self.setup_tile)
        tiles.setContentsMargins(0, 0, 0, 0)
        tiles.setSpacing(20)
        self.welcome = _label(t("Where should your speech become text?"), "editortitle", True)
        # What it is for, before the choice: the key, as the page has it later.
        self.welcome_hint = widgets.KeyHint()
        asked = QVBoxLayout()
        asked.setSpacing(8)
        asked.addWidget(self.welcome)
        asked.addWidget(self.welcome_hint)
        tiles.addLayout(asked)
        # A graphics card is what makes a local model keep up with speech.
        # The one that suits this computer comes first.
        graphics = bool(ggml.accelerator())
        self.setup_tiles = [
            SetupTile("chip", t("On this computer"),
                      t("Free, your voice stays here."),
                      lambda: self._setup("local"), recommended=graphics),
            SetupTile("key", t("Cloud service"),
                      t("Fast, needs the service's key."),
                      lambda: self._setup("cloud"), recommended=not graphics),
        ]
        if not graphics:
            self.setup_tiles.reverse()
        self._setup_ways = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self._setup_ways.setSpacing(widgets.GROUP_GAP)
        for tile in self.setup_tiles:
            self._setup_ways.addWidget(tile, 1)
        tiles.addLayout(self._setup_ways)
        # Kept under its old name: the first tile is the setup action.
        self.setup_button = self.setup_tiles[0]

        top = QHBoxLayout()
        self.latest_head = _label(t("Latest text"), "section")
        top.addWidget(self.latest_head)
        top.addStretch(1)
        # A dictation that finished while the box held edits: said here, in
        # the title row, and shown only when asked for (_set_result).
        self.latest_pending = QFrame()
        self.latest_pending.setObjectName("bubble")
        pending = QHBoxLayout(self.latest_pending)
        pending.setContentsMargins(6, 2, 8, 2)
        pending.setSpacing(6)
        pending.addWidget(widgets.Badge("mic", "accent", 20), 0, Qt.AlignmentFlag.AlignVCenter)
        self.latest_pending_label = _label(t("New text ready"))
        self.latest_pending_label.setWordWrap(False)
        pending.addWidget(self.latest_pending_label, 0, Qt.AlignmentFlag.AlignVCenter)
        self.latest_pending_show = _button(t("Show"), self._show_pending, "link")
        self.latest_pending_show.setToolTip(t("Replace your edits with the new text"))
        pending.addWidget(self.latest_pending_show, 0, Qt.AlignmentFlag.AlignVCenter)
        self.latest_pending.hide()
        top.addWidget(self.latest_pending)
        # Editable for this session: a misheard word is put right here before
        # copying. The history keeps the transcript as it came.
        self.latest_text = QPlainTextEdit()
        self.latest_text.setObjectName("latest")
        widgets.cap_reading(self.latest_text)
        widgets.EdgeFades(self.latest_text, "surface")
        self.latest_text.setReadOnly(True)
        self.latest_text.setAccessibleName(t("Latest text"))
        self.latest_text.setToolTip(t("Edit before copying. Enter copies; Shift+Enter starts a new line."))
        self.latest_text.setPlaceholderText(t("Your first transcript will appear here."))
        # As tall as its text, up to a cap (_fit_latest): no reserved empty
        # lines above the actions.
        self.latest_text.setMinimumHeight(40)
        self.latest_text.setMaximumHeight(110)
        self.latest_text.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.latest_text.installEventFilter(self)
        self.latest_warning = _label()
        actions = QHBoxLayout()
        self.latest_time = _label("", "meta")
        actions.addWidget(self.latest_time, 1)
        self.copy_button = _button(t("Copy"), self._copy_latest)
        # "Copied" for a moment after a copy, without the button changing width.
        self._copied_timer = QTimer(self)
        self._copied_timer.setSingleShot(True)
        self._copied_timer.setInterval(1500)
        self._copied_timer.timeout.connect(lambda: self.copy_button.setText(t("Copy")))
        self.open_button = _button(t("Open"), lambda: self._open_text(
            self.latest_text.toPlainText(), title=self.latest_time.text(),
            about=self._dated(self._shown_result or {})))
        self.open_button.setToolTip(t("Open text"))
        self.revert_button = _button(t("Revert"), self._revert_latest)
        self.revert_button.setToolTip(t("Put the transcript back"))
        self.revert_button.hide()
        # Shown only under a translation: the text above is not what was said.
        self.original_button = _button(t("Copy original"), self._copy_original)
        self.original_button.setToolTip(t(
            "Copy the transcript as it was heard, before it was translated."))
        self.original_button.hide()
        # The order every result card uses: Copy, then the rest.
        actions.addWidget(self.copy_button)
        actions.addWidget(self.open_button)
        actions.addWidget(self.revert_button)
        actions.addWidget(self.original_button)
        # As tall as its rows in every window: wide, it stands on the bottom
        # edge of the Recent column and the capture area gets the rest
        # (_share_height).
        # Or, in one column, down to the bottom of the page, with what is left
        # between the text and its actions.
        self.latest_card = self._card(top, self.latest_text, self.latest_warning, actions)
        self.latest_card.layout().insertStretch(self.latest_card.layout().count() - 1, 1)
        # That tall before the first text, it says so the way every other
        # empty card does (_fit_latest).
        self.latest_empty = widgets.EmptyState(
            "doc", t("Your first transcript will appear here."), framed=False)
        self.latest_empty.hide()
        self.latest_card.layout().addWidget(self.latest_empty, 1000)
        # Under a short text, in the room it leaves: the ones before it, a
        # line each, as many as fit whole (_fit_latest).
        self.earlier_list = widgets.row_list(QListWidget(), badges=False, inline=True)
        rows = self.earlier_list.itemDelegate()
        rows.COLUMN, rows.at_end, rows.leads = 0.7, True, True
        # From the edge the text over them starts at.
        rows.PAD_H = widgets.EDITOR_INSET
        self.earlier_list.setAccessibleName(t("Recent"))
        self.earlier_list.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.earlier_list.itemClicked.connect(self._open_recent)
        self.earlier_list.itemActivated.connect(self._open_recent)
        self.earlier_list.installEventFilter(self)
        rule = QFrame()
        rule.setObjectName("rule")
        self.earlier = QWidget()
        self.earlier.flush = True
        earlier = QVBoxLayout(self.earlier)
        earlier.setContentsMargins(0, 4, 0, 0)
        earlier.setSpacing(2)
        ruled = QHBoxLayout()
        ruled.setContentsMargins(widgets.EDITOR_INSET, 0, widgets.EDITOR_INSET, 0)
        ruled.addWidget(rule)
        earlier.addLayout(ruled)
        earlier.addWidget(self.earlier_list)
        self.earlier.hide()
        widgets.card_add(self.latest_card.layout(), self.earlier)
        # Only now: the card setting the box's margin is a change of text too.
        self.latest_text.textChanged.connect(self._latest_edited)
        widgets.roomy(self.copy_button, self.open_button, self.revert_button, self.original_button)
        self.copy_button.setMinimumWidth(max(self.copy_button.sizeHint().width(),
                                             self.copy_button.fontMetrics().horizontalAdvance(t("Copied"))
                                             + self.copy_button.sizeHint().width()
                                             - self.copy_button.fontMetrics().horizontalAdvance(t("Copy"))))
        actions.setSpacing(widgets.BUTTON_GAP)
        main, layout = self._template(None, self.setup_tile, self.capture_row,
                                      self._capture_line, self.latest_card)
        layout.addStretch(1)
        # The free height goes under the page, or around the capture area or
        # the first run's tiles where those are centred (_share_height).
        layout.insertStretch(0, 0)
        layout.insertStretch(layout.count() - 2, 0)
        # Beside the Recent column the capture area is centred in the height
        # and the profile chip stands in the corner over it, not halfway down.
        self._chip_corner = QWidget()
        corner = QHBoxLayout(self._chip_corner)
        corner.setContentsMargins(0, 0, 0, 0)
        corner.addStretch(1)
        self._chip_corner.hide()
        layout.insertWidget(0, self._chip_corner)
        self._dictation_layout = layout

        # A wide window: the latest entries beside the capture area, each one
        # a way into the history.
        self.recent_list = widgets.row_list(QListWidget(), lines=2)
        self.recent_list.setAccessibleName(t("Recent"))
        self.recent_list.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        # As tall as the column, with as many whole rows as fit in it.
        self.recent_list.installEventFilter(self)
        self.recent_list.itemClicked.connect(self._open_recent)
        self.recent_list.itemActivated.connect(self._open_recent)
        recent_top = QHBoxLayout()
        recent_top.addWidget(_label(t("Recent"), "section"))
        recent_top.addStretch(1)
        self.recent_all = _button(t("Show all"), lambda: self.show_mode("history"), "link")
        recent_top.addWidget(self.recent_all)
        self.recent_list.flush = True
        self.recent_card = self._card(recent_top, (self.recent_list, 1))
        self.recent_panel = QWidget()
        recent_column = QVBoxLayout(self.recent_panel)
        recent_column.setContentsMargins(0, 6, 0, MARGIN)
        recent_column.addWidget(self.recent_card, 1)
        self.recent_panel.setFixedWidth(380)
        self.recent_panel.hide()
        page = QWidget()
        row = QHBoxLayout(page)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(28)
        row.addWidget(main, 100)
        row.addWidget(self.recent_panel, 0)
        self._dictation_main = main
        return page

    def _file_page(self):
        # No title: the tab says what the page is, and the page's own state
        # (a file transcribing) is in its card.
        files = self.settings.task_pages["file"]
        files.show()
        page, _layout = self._template(None, (files, 1), fit=True)
        return page

    def _meeting_page(self):
        # The state and its action on one row: what this page is read for is
        # the minutes, which get the height. The line under them is there
        # while the page is empty or something has to be set up first.
        self.meeting_status = _label("", "heading")
        self.meeting_hint = _label("", "muted")
        # Behind that line, the way to call off the minutes being written
        # while another meeting is read; the reader has it otherwise.
        self.meeting_stop = _button(t("Stop the minutes"), self.settings._stop_minutes, "link")
        self.meeting_stop.setToolTip(self.settings.minutes_working.button.toolTip())
        self.meeting_note = QWidget()
        note = QHBoxLayout(self.meeting_note)
        note.setContentsMargins(0, 0, 0, 0)
        note.setSpacing(widgets.GROUP_GAP)
        note.addWidget(self.meeting_stop)
        note.addStretch(0)
        note.addWidget(self.meeting_hint, 1)
        # While the minutes are written: how far cannot be told, that it is
        # moving can.
        self.meeting_progress = QProgressBar()
        self.meeting_progress.setRange(0, 0)
        self.meeting_progress.setTextVisible(False)
        self.meeting_progress.setFixedSize(260, 6)
        self.meeting_progress.setAccessibleName(t("Progress"))
        # In the reader while the minutes are written: the stage and how long
        # it has taken, right over the bar.
        self.meeting_stage = _label("", "action", True)
        waiting = self.settings.minutes_working
        for part in (self.meeting_stage, self.meeting_progress):
            waiting.layout().insertWidget(waiting.layout().indexOf(waiting.label), part, 0,
                                          Qt.AlignmentFlag.AlignHCenter)
        self.meeting_stage.setWordWrap(False)
        waiting.label.setObjectName("muted")
        self.meeting_progress.hide()
        self._meeting_since = None
        self.meeting_button = _button(t("Record a meeting"), self._meeting, "primary")
        self.meeting_cancel = _pill("trash", t("Discard"), self._cancel_meeting, danger=True)
        self.meeting_cancel.setProperty("plain", True)
        self.meeting_cancel.setFixedWidth(_pill_width(self.meeting_cancel, "Discard") + 40)
        # Ends the recording and keeps it, under the meters that say it runs.
        self.meeting_finish = _button(t("Stop and write up"), self._meeting, "primary")
        widgets.roomy(self.meeting_finish)
        # While it records: both sides, each with its own meter, so a source
        # that is not arriving shows before an hour of it is lost.
        # As many bars as the indicator keeps levels, so the row is full.
        self.mic_meter = widgets.LevelMeter(bars=overlay.BARS, role="rec", height=44)
        self.system_meter = widgets.LevelMeter(bars=overlay.BARS, role="them", height=44)
        self.mic_meter.setAccessibleName(t("Microphone"))
        self.system_meter.setAccessibleName(t("Other side"))
        # The live panel, shown in the reader while the recording's row is
        # the one picked: a meter for each side and the two ways to end it, in
        # the middle of the reader.
        self.meeting_live = QWidget()
        live = QVBoxLayout(self.meeting_live)
        live.setContentsMargins(widgets.EDITOR_INSET, 0, widgets.EDITOR_INSET, 0)
        live.setSpacing(10)
        live.addStretch(1)
        # One line per side, the names in a column so both meters start at
        # the same x.
        sides_box = QWidget()
        sides_box.setMaximumWidth(620)
        sides = QGridLayout(sides_box)
        sides.setContentsMargins(0, 0, 0, 0)
        sides.setHorizontalSpacing(14)
        sides.setVerticalSpacing(10)
        self.meeting_sides = {}
        for index, (side, name, meter) in enumerate((
                ("mine", t("Microphone"), self.mic_meter),
                ("theirs", t("Other side"), self.system_meter))):
            title = self.meeting_sides[side] = _label(name)
            title.setWordWrap(False)
            sides.addWidget(title, index, 0, Qt.AlignmentFlag.AlignVCenter)
            sides.addWidget(meter, index, 1)
        sides.setColumnStretch(1, 1)
        middle = QHBoxLayout()
        middle.addStretch(0)
        middle.addWidget(sides_box, 1)
        middle.addStretch(0)
        self.meeting_silence = widgets.Notice()
        self.meeting_source = self.meeting_silence.add_action(
            _button(t("Change source"), self._change_source, "link"))
        self.meeting_source.setToolTip(t("Opens the meeting settings. The next recording uses "
                                         "the source chosen there."))
        # Over the meters it is about, with its line kept while it says
        # nothing: they must not move when a side falls silent.
        policy = self.meeting_silence.sizePolicy()
        policy.setRetainSizeWhenHidden(True)
        self.meeting_silence.setSizePolicy(policy)
        self.meeting_silence.hide()
        self.meeting_silence.setMaximumWidth(sides_box.maximumWidth())
        quiet = QHBoxLayout()
        quiet.addStretch(0)
        quiet.addWidget(self.meeting_silence, 1)
        quiet.addStretch(0)
        live.addLayout(quiet)
        live.addLayout(middle)
        live.addSpacing(10)
        ends = self._meeting_ends = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        ends.setSpacing(widgets.GROUP_GAP)
        ends.addStretch(1)
        for button in (self.meeting_finish, self.meeting_cancel):
            ends.addWidget(button, 0, Qt.AlignmentFlag.AlignCenter)
        ends.addStretch(1)
        live.addLayout(ends)
        live.addStretch(2)
        # It shares the reader with the minutes: its height must not become
        # the reader's minimum, or the list above loses its rows while
        # nothing records.
        self.meeting_live.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Ignored)
        self.meeting_meters = self.meeting_live
        widgets.roomy(self.meeting_button)
        self.meeting_button.setMinimumWidth(widgets.PRIMARY_MIN)
        self.meeting_dot = widgets.Dot("rec")
        self.meeting_dot.hide()
        header = self.meeting_header = widgets.StateHeader(
            self.meeting_status, [self.meeting_note], [self.meeting_button], centred=False,
            mark=self.meeting_dot)
        header.grid.setVerticalSpacing(0)
        self.meeting_error = widgets.StatusLine()
        self.meeting_undo = _button(t("Undo"), self._restore_meeting, "link")
        self.meeting_undo.setToolTip(t("Keep the recording after all and write its minutes."))
        self.meeting_error.notice.add_action(self.meeting_undo)
        minutes = self.settings.task_pages["minutes"]
        minutes.setMinimumHeight(230)
        minutes.show()
        self.settings.set_live_panel(self.meeting_live)
        # Open, as in History: the minutes in a window of their own, for
        # reading at length.
        self.minutes_open = _button(t("Open"), self._open_minutes)
        widgets.roomy(self.minutes_open)
        self.minutes_open.setToolTip(t("Open the minutes in a window"))
        actions = self.settings.minutes_actions
        actions.insertWidget(actions.indexOf(self.settings.minutes_copy) + 1, self.minutes_open)
        self.settings.minutes_shown.connect(self._sync_minutes_open)
        self.settings.minutes_split.arranged = lambda _wide: self._sync_minutes_open()
        self._sync_minutes_open()
        # With no meeting yet, the empty card has the button.
        self.settings.minutes_empty.button.clicked.connect(self._meeting)
        widgets.set_role(self.settings.minutes_empty.button, "primary")
        for button in (self.meeting_button, self.meeting_finish,
                       self.settings.minutes_empty.button):
            button.setProperty("live", True)
        page, _layout = self._template(header, self.meeting_error, (minutes, 1), fit=True)
        return page

    def _assistant_page(self):
        self.ask_status = _label("", "heading")
        self.ask_status.setWordWrap(False)
        self.ask_dot = widgets.Dot("rec")
        self.ask_dot.hide()
        self.ask_meter = widgets.LevelMeter(role="ask")
        self.ask_meter.setFixedWidth(320)
        self.ask_meter.hide()
        # How it runs, one row over the conversation; each opens the settings
        # it is chosen in.
        self.ask_scope = widgets.ChipRow(max_width=190)
        self.ask_button = _button("", self._ask, "primary")
        self.ask_pause = _pill("pause", t("Pause"), self._pause)
        self.ask_cancel = _pill("trash", t("Discard"), self._cancel_ask, danger=True)
        for button in (self.ask_pause, self.ask_cancel):
            button.setProperty("plain", True)
            # Three words in a row have to fit the smallest window's card.
            button.setFixedWidth(_pill_width(button, "Pause", "Resume", "Discard") + 24)
        # A running request is stopped, not thrown away. Its button takes the
        # place and the size of the one it replaces, so nothing in the row
        # moves while the answer is on its way.
        self.ask_stop = _button(t("Cancel"), self._cancel_ask)
        self.ask_stop.setToolTip(t("Cancel request"))
        self.ask_stop.setAccessibleName(t("Cancel request"))
        self.ask_action = QStackedWidget()
        for button in (self.ask_button, self.ask_stop):
            button.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
            self.ask_action.addWidget(button)
        self.ask_action.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        # The plus says it in a word too: a lone + beside Ask by voice read
        # as "ask more".
        self.ask_new = widgets.GlyphAction("plus", t("New"), t("Start a new conversation"))
        self.ask_new.clicked.connect(self._new_conversation)
        widgets.roomy(self.ask_button, self.ask_stop, self.ask_new)
        # The primary action of the page, wide enough to read as one.
        for button in (self.ask_button, self.ask_stop):
            button.setMinimumWidth(widgets.PRIMARY_MIN)
        # Pills, like the ones around them while it records, so that no button
        # changes its shape from one state to the next.
        for button in (self.ask_button, self.ask_stop, self.ask_new):
            button.setProperty("live", True)
        # Under the conversation, which grows downwards: the newest reply and
        # what to do next are at one end, and the buttons keep their place.
        # The meter, or while no sound arrives the way to another microphone,
        # in one place of one height: the buttons under it do not move.
        self.ask_source = self._source_button()
        self.ask_level = QWidget()
        self.ask_level.setFixedSize(320, max(26, self.ask_source.sizeHint().height()))
        level = QVBoxLayout(self.ask_level)
        level.setContentsMargins(0, 0, 0, 0)
        level.addWidget(self.ask_meter, 0, Qt.AlignmentFlag.AlignCenter)
        level.addWidget(self.ask_source, 0, Qt.AlignmentFlag.AlignCenter)
        self.ask_level.hide()
        header = self.ask_header = widgets.StateHeader(
            self.ask_status, [self.ask_level],
            [self.ask_pause, self.ask_action, self.ask_cancel, self.ask_new], mark=self.ask_dot)
        self.ask_error = widgets.StatusLine()
        self.ask_thread = ChatThread()
        widgets.EdgeFades(self.ask_thread)
        # Before the first question the invitation and the buttons stand
        # together in a card, where the other tabs' empty cards have theirs
        # (_refresh_ask).
        self.ask_empty = widgets.EmptyState(
            "sparkle", t("Say for example:"), framed=False)
        self.ask_empty.label.setObjectName("muted")
        # Plain lines, since a click on one would do nothing.
        examples = QVBoxLayout()
        examples.setContentsMargins(0, 0, 0, 8)
        examples.setSpacing(8)
        self.ask_examples = [_label("", "", True) for _ in range(3)]
        for example in self.ask_examples:
            examples.addWidget(example)
        self.ask_empty.layout().insertLayout(
            self.ask_empty.layout().indexOf(self.ask_empty.label) + 1, examples)
        for part in (self.ask_scope, self.ask_empty, self.ask_error, header):
            part.setContentsMargins(0, 0, widgets.SCROLL_BAR, 0)
        self.ask_pane = QFrame()
        pane = self._ask_column = _FitLayout(self.ask_pane)
        pane.setContentsMargins(0, 0, 0, 0)
        pane.setSpacing(10)
        pane.addStretch(0)
        pane.addWidget(self.ask_empty)
        pane.addWidget(self.ask_thread, 1)
        pane.addWidget(self.ask_error)
        pane.addWidget(header)
        pane.addStretch(0)
        page, self._ask_layout = self._template(None, fit=True)
        self._ask_layout.addWidget(self.ask_scope)
        self._ask_layout.addWidget(self.ask_pane, 1)
        self._ask_wide = False
        self._ask_frame = ""
        return page

    def _frame_ask(self, empty):
        """The card every empty tab shows while nothing has been asked, a
        frame round the conversation in a wide window, and none in a small
        one, where the width goes to the replies."""
        frame = "card" if empty else "pane" if self._ask_wide else ""
        if frame == self._ask_frame:
            return
        self._ask_frame = frame
        widgets.set_role(self.ask_pane, frame)
        pad, bar = (widgets.CARD_PAD, widgets.SCROLL_BAR) if frame else (0, 0)
        # Without a frame round it, the conversation keeps clear of the chips.
        self._ask_column.setContentsMargins(pad, pad or PAGE_GAP, pad - bar, pad)
        margins = self._ask_layout.contentsMargins()
        self._ask_layout.setContentsMargins(0, margins.top(), bar, margins.bottom())
        self.ask_scope.setContentsMargins(0, 0, 0 if frame else widgets.SCROLL_BAR, 0)

    def _history_page(self):
        # No title: the list is the page, its search over it, and each row
        # copies itself. A wide window reads the selected entry beside it,
        # selectable a word at a time; narrow, Open does that in a window.
        history = self.settings.task_pages["history"]
        history.show()
        self.settings.history_action.connect(self._history_action)
        self.history_text = QPlainTextEdit()
        self.history_text.setReadOnly(True)
        self.history_text.setAccessibleName(t("Selected entry"))
        self.history_text.setPlaceholderText(t("Select an entry to read it."))
        widgets.cap_reading(self.history_text)
        reader_actions = QHBoxLayout()
        reader_actions.setSpacing(widgets.BUTTON_GAP)
        self.history_meta = _label("", "meta")
        reader_actions.addStretch(1)
        self.history_reader_copy = _button(t("Copy"), self._copy_reader)
        self.history_reader_copy.setToolTip(t("Copy the whole entry"))
        widgets.roomy(self.history_reader_copy)
        reader_actions.addWidget(self.history_reader_copy)
        # Laid out as the minutes are: what it is over the text, and what can
        # be done with it under a line at the bottom.
        rule = QFrame()
        rule.setObjectName("rule")
        self.history_reader = self._card(self.history_meta, (self.history_text, 1),
                                         widgets.under(rule), reader_actions)
        widgets.EdgeFades(self.history_text, "surface")
        self.history_reader.hide()
        self.settings.history.itemSelectionChanged.connect(self._fill_reader)
        self.settings.lists_changed.connect(self._arrange_history)
        self.history_reader_copy.setEnabled(False)
        page, layout = self._template(None, fit=True)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(widgets.GROUP_GAP)
        row.addWidget(history, 1)
        row.addWidget(self.history_reader, 0)
        layout.addLayout(row, 1)
        return page

    def _reader_rows(self):
        return [row for row in self.settings._selected_rows() if not row.get("failed")]

    def _fill_reader(self):
        """The selected entries in the reading pane, newest first, as Open
        would show them."""
        try:
            rows = self._reader_rows()
            if rows:
                self._read_last = rows
            elif self.settings.history.count() and not self.settings.history_listed():
                # A search that finds nothing takes the row away, not the
                # entry somebody is reading, unless it was deleted.
                kept = self.settings.history_rows()
                rows = [row for row in getattr(self, "_read_last", []) if row in kept]
            self.history_text.setPlainText("\n\n".join(row.get("text", "") for row in rows))
            self.history_meta.setText(
                history_brief(rows[0]) if len(rows) == 1
                else t("{count} entries", count=len(rows)) if rows else "")
            self.history_reader_copy.setEnabled(bool(rows))
        except RuntimeError:
            pass  # the window went while the list reloaded

    def _copy_reader(self):
        text = self.history_text.toPlainText()
        if text:
            QApplication.clipboard().setText(text)

    def _arrange_history(self):
        """The reading pane beside the list once the window is wide; the
        list keeps a row's width and the pane takes the rest, also while a
        search finds nothing. With no entry at all there is no pane: the line
        saying so gets the whole page."""
        wide = self.width() >= WIDE_DICTATION
        # As wide as the list beside the pane, whether the pane is there or
        # not: it must not grow while somebody types in it.
        self.settings.history_search.setMaximumWidth(HISTORY_LIST if wide else 16777215)
        wide = wide and bool(self.settings.history.count())
        if wide == self.history_reader.isVisibleTo(self.mode_pages["history"].widget()):
            if wide:
                self._fill_reader()
                if self.mode == "history" and self.settings.history_listed():
                    self._select_first_entry()
            return
        self.history_reader.setVisible(wide)
        history = self.settings.task_pages["history"]
        if wide:
            history.setFixedWidth(HISTORY_LIST)
            if self.mode == "history":
                self._select_first_entry()
        else:
            history.setMinimumWidth(0)
            history.setMaximumWidth(16777215)

    def _follow_newest(self):
        if self.mode == "history" and self.history_reader.isVisibleTo(
                self.mode_pages["history"].widget()):
            self._select_first_entry()

    def _select_first_entry(self):
        """Wide, the pane reads the newest entry until another is picked,
        rather than standing empty beside the list. A row picked this way
        rather than by hand gives way to a newer one on the next visit."""
        history = self.settings.history
        picked = {cfg._row_key(row) for row in self.settings._selected_rows()}
        if picked and picked != {getattr(self, "_auto_pick", None)}:
            return
        for number in range(history.count()):
            item = history.item(number)
            if not item.isHidden():
                history.clearSelection()
                history.setCurrentRow(number)
                self._auto_pick = cfg._row_key(item.data(Qt.ItemDataRole.UserRole) or {})
                break

    def _history_action(self, action):
        """What a history row asks of the window: its text in a window of its
        own, or for a failed entry with no recording left, say it again or
        look at the connection."""
        if action == "open":
            self._open_selected()
        elif action == "check":
            self._open_setup("api")
        elif action == "minutes":
            self._open_setup(self.settings.show_minutes_model())
        elif action == "record":
            self.show_mode("dictation")
            self._capture()

    def _show_failure(self):
        """What the strip's last link does: the settings where an account or
        a key stands in the way, and otherwise the dictation it is about,
        selected in the history."""
        stopped = self._stopped_row()
        if stopped:
            key = cfg._row_key(stopped)
            self._select_in_history(lambda row: cfg._row_key(row) == key)
        elif self._account_page:
            self._open_setup(self._account_page)
        elif self._warned:
            self._select_in_history(lambda row: row.get("mode") != "ask")
        else:
            self._select_in_history(lambda row: bool(row.get("failed")))

    def _stopped_row(self):
        """The history row of the transcription stopped here, while the page
        says so; after a retry it need not be the newest one."""
        messages = getattr(self.controller, "home_messages", {})
        return messages.get("dictation") and messages.get("dictation_stopped")

    def _restore_discarded(self):
        self.controller.restore_discarded()
        self.refresh()

    def _select_in_history(self, wanted):
        """History, with the newest row `wanted` accepts selected and
        scrolled into view; the search is cleared so the row is there."""
        self.show_mode("history")
        self.settings.history_search.clear()
        history = self.settings.history
        for number in range(history.count()):
            item = history.item(number)
            if wanted(item.data(Qt.ItemDataRole.UserRole) or {}):
                history.clearSelection()
                history.setCurrentRow(number)
                history.scrollToItem(item, QAbstractItemView.ScrollHint.PositionAtCenter)
                history.setFocus()
                break

    def _retry_failure(self):
        """The banner's own action: the kept recording again, or a new one."""
        row = self._stopped_row() or self._failure_row
        if row and _retryable(row):
            messages = getattr(self.controller, "home_messages", None)
            if isinstance(messages, dict):
                messages["dictation"] = ""
            self.settings.retry_requested.emit(row)
        else:
            self._capture()
        self.refresh()

    def _copy_original(self):
        # The entry on screen, not one waiting behind the New text pill.
        QApplication.clipboard().setText((self._shown_result or {}).get("raw", ""))

    def _open_selected(self, *_):
        rows = self.settings._selected_rows()
        if rows:
            title = history_brief(rows[0]) if len(rows) == 1 else ""
            self._open_text("\n\n".join(row.get("text", "") for row in rows
                                         if not row.get("failed")), title=title,
                            about=self._dated(rows[0]) if title
                            else t("{count} entries", count=len(rows)))

    @staticmethod
    def _dated(row):
        """The line under a history row with its day said, today as well."""
        stamp = row.get("ts", "")
        return widgets.day_time(stamp) + history_brief(row)[len(widgets.short_time(stamp)):]

    def _sync_minutes_open(self):
        """Open goes with Copy, and recording another meeting is not the main
        thing to do while the one picked still waits for its minutes."""
        copy = self.settings.minutes_copy
        self.minutes_open.setEnabled(copy.isEnabled())
        # Beside the list the reader is as large as that window.
        self.minutes_open.setVisible(not copy.isHidden() and not self.settings.minutes_split.wide)
        widgets.set_role(self.meeting_button,
                         "" if self.settings.minutes_waiting() else "primary")
        self._place_meeting_finish()

    def _place_meeting_finish(self):
        """The recording is ended where it is watched; over the list there is
        a button for that only while another meeting is being read."""
        watched = (self.controller.meeting_state == "recording"
                   and self.settings.minutes_reader.currentWidget() is self.meeting_live)
        focused = self.meeting_button.hasFocus()
        self.meeting_button.setVisible(bool(self.settings.minutes_list.count()) and not watched)
        if watched and focused:
            self.meeting_finish.setFocus()
        self.meeting_header.fit()

    def _arrange_meeting_ends(self):
        """The two ways to end a meeting side by side, or one under the other
        where a large font leaves no room for that."""
        room = self.width() - 2 * (MARGIN + widgets.CARD_PAD)
        wanted = (self.meeting_finish.sizeHint().width() + self._meeting_ends.spacing()
                  + self.meeting_cancel.width())
        self._meeting_ends.setDirection(QBoxLayout.Direction.LeftToRight if wanted <= room
                                        else QBoxLayout.Direction.TopToBottom)
        # The title's line keeps its height without the button on it.
        self.meeting_status.setMinimumHeight(self.meeting_button.sizeHint().height())

    def _open_minutes(self):
        self._open_text(self.settings._minutes_text, markdown=True, title=t("Minutes"))

    def _open_text(self, text, markdown=False, title="", about=""):
        """`text` in a window of its own, under `about` if there is any."""
        if not text:
            return
        document = QDialog(self)
        document.setWindowTitle(title or t("Transcript"))
        document.resize(680, 560)
        theme.apply(document, self.conf["theme"])
        layout = QVBoxLayout(document)
        layout.setContentsMargins(*[widgets.DIALOG_PAD] * 4)
        layout.setSpacing(widgets.GROUP_GAP)
        if markdown:
            editor = widgets.guard_links(QTextBrowser())
            editor.setHtml(self.settings._minutes_html(text, editor.font(),
                                                       theme.palette(self.conf["theme"])))
        else:
            editor = QPlainTextEdit()
            editor.setReadOnly(True)
            editor.setPlainText(text)
        widgets.cap_reading(editor)
        if about:
            layout.addWidget(_label(about, "meta"))
        layout.addWidget(editor)
        copy = _button(t("Copy"), lambda: QApplication.clipboard().setText(text), "primary")
        close = _button(t("Close"), document.close)
        widgets.roomy(copy, close)
        layout.addLayout(widgets.dialog_buttons(close, copy))
        # The keyboard starts on what the window is for; in the text it would
        # draw a frame around something that cannot be typed in.
        copy.setFocus()
        document.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        document.show()

    def show_mode(self, mode):
        if mode not in self.mode_pages:
            return
        self.mode = mode
        self.pages.setCurrentWidget(self.mode_pages[mode])
        self.mode_buttons[mode].setChecked(True)
        # Read again on the way in, so the lists need no Reload button.
        if mode == "history":
            self.settings._load_history()
            self._follow_newest()
        elif mode == "meeting":
            self.settings._load_minutes()
            # The newest one open, rather than a reader asking for a choice.
            if self.settings._selected_meeting() is None and self.settings.minutes_list.count() \
                    and self.controller.meeting_state != "recording":
                self.settings.minutes_list.setCurrentRow(0)
        self.refresh()

    def showEvent(self, event):
        super().showEvent(event)
        self._timer.start()
        self.refresh_results()
        self._refresh_setup_hint()

    def hideEvent(self, event):
        self._timer.stop()
        self._meter_timer.stop()
        super().hideEvent(event)

    def refresh_results(self, *_):
        rows = cfg.read_history(self.conf["history_limit"])
        # A failed dictation has no text to show; the failure itself is on the
        # status line, and its retry lives in the history.
        result = next((row for row in reversed(rows)
                       if row.get("mode") != "ask" and not row.get("failed")), {})
        answer = next((row for row in reversed(rows) if row.get("mode") == "ask"), {})
        # The newest dictation, if it failed: what the banner's action acts on.
        newest = next((row for row in reversed(rows) if row.get("mode") != "ask"), {})
        self._failure_row = newest if newest.get("failed") else None
        self._exchanges = [
            (row.get("question") or row.get("raw") or "", row.get("text") or "",
             widgets.meta_line(relative_time(row["ts"]) if row.get("ts") else "",
                               agent_name(row.get("assistant"), "")))
            for row in conversation(rows, self.conf["assistant_session_minutes"],
                                    self._reset_at)]
        self._set_result(result, answer)
        # The newest text is in the box beside the list already.
        latest = cfg._row_key(result) if result else None
        before = [row for row in reversed(rows) if cfg._row_key(row) != latest]
        self._fill_recent(before[:RECENT_ROWS])
        self._fill_earlier([row for row in before if row.get("mode") != "ask"
                            and not row.get("failed")][:RECENT_ROWS])
        self._show_thread()
        self._follow_newest()

    def _fill_recent(self, rows):
        keys = [cfg._row_key(row) for row in rows]
        if keys == getattr(self, "_recent_keys", None):
            return
        self._recent_keys = keys
        self.recent_list.clear()
        for row in rows:
            text = history_title(row)
            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, row)
            item.setData(widgets.META_ROLE, history_brief(row))
            item.setData(widgets.BODY_ROLE, text)
            item.setData(widgets.KIND_ROLE, history_kind(row))
            item.setToolTip(t("Open in History"))
            self.recent_list.addItem(item)
        self._arrange_dictation()
        self._fit_recent()

    def _fill_earlier(self, rows):
        keys = [(cfg._row_key(row), relative_time(row.get("ts", ""))) for row in rows]
        if keys == getattr(self, "_earlier_keys", None):
            return
        self._earlier_keys = keys
        self.earlier_list.clear()
        for row in rows:
            text = history_title(row)
            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, row)
            item.setData(widgets.BODY_ROLE, text)
            item.setData(widgets.META_ROLE, relative_time(row.get("ts", "")))
            item.setToolTip(t("Open in History"))
            self.earlier_list.addItem(item)
        QTimer.singleShot(0, self._fit_latest)

    def _fit_earlier(self, room):
        """The earlier texts in the `room` under the latest one, or none."""
        listing = self.earlier_list
        margins, step = self.earlier.layout().contentsMargins(), listing.sizeHintForRow(0)
        room -= (margins.top() + 1 + self.earlier.layout().spacing()
                 + self.latest_card.layout().spacing())
        count = min(listing.count(), room // step) if step > 0 else 0
        for row in range(listing.count()):
            listing.setRowHidden(row, row >= count)
        if count > 0:
            listing.setFixedHeight(count * step)
        self.earlier.setVisible(count > 0)

    def _fit_recent(self):
        """As many whole rows as the column has room for: no scroll bar, no
        row cut in half."""
        try:
            room = self.recent_list.viewport().height()
            used = 0
            for row in range(self.recent_list.count()):
                used += self.recent_list.sizeHintForRow(row)
                self.recent_list.setRowHidden(row, used > room)
        except RuntimeError:
            pass  # the window went while the timer ran

    def _open_recent(self, item):
        """The entry clicked in Recent, selected in the history."""
        key = cfg._row_key(item.data(Qt.ItemDataRole.UserRole) or {})
        self._select_in_history(lambda row: cfg._row_key(row) == key)

    def _arrange_dictation(self):
        """Recent entries beside the capture area once the window is wide, and
        a frame around the conversation with the assistant."""
        wide = self.width() >= WIDE_DICTATION
        self._setup_ways.setDirection(QBoxLayout.Direction.LeftToRight
                                      if self.width() >= WIDE_SETUP
                                      else QBoxLayout.Direction.TopToBottom)
        beside = wide and self.recent_list.count() > 0 and not getattr(self, "_first_run", False)
        self.recent_panel.setVisible(beside)
        self._share_height(beside)
        QTimer.singleShot(0, self._fit_latest)
        QTimer.singleShot(0, self._place_profile_chip)
        if wide != self._ask_wide:
            self._ask_wide = wide
            self.refresh()
        if wide:
            QTimer.singleShot(0, self._fit_recent)

    def _share_height(self, beside):
        """Who gets the height the page does not need. Beside the Recent
        column the capture area does, centred in it, and the Latest text card
        ends where that column does. In one column it is left under the page,
        except at first run, where the question stands in the middle.
        Everywhere else the card takes all of it and ends where the cards of
        the other tabs do; the share under the page is for a card that has made
        way."""
        first_run = getattr(self, "_first_run", False)
        above, between, under = ((1, 1, 0) if beside else (1, 0, 1) if first_run
                                 else (0, 0, 1))
        self._card_fills = not (beside or first_run)
        self._dictation_layout.setStretchFactor(self.latest_card,
                                                1000 if self._card_fills else 0)
        self._chip_corner.setVisible(beside)
        layout = self._dictation_layout
        for index, share in ((1, above), (layout.count() - 3, between),
                             (layout.count() - 1, under)):
            layout.setStretch(index, share)

    def _center_navigation(self):
        """The tab bar as wide as the pages under it, centred over them."""
        margins = self.layout().contentsMargins()
        room = self.width() - margins.left() - margins.right()
        room -= widgets.SCROLL_BAR
        side = max(0, (room - widgets.PAGE_MAX) // 2)
        self.navigation.setContentsMargins(side, 0, side + widgets.SCROLL_BAR, 0)
        # The names before their icons, where there is no room for both, and
        # then each as wide as its name asks for.
        roomy = self.width() >= NARROW
        bold = QFont(self.font())
        bold.setWeight(QFont.Weight.DemiBold)
        metrics = QFontMetrics(bold)
        for button in self.mode_buttons.values():
            button.setIconSize(QSize(16, 16) if roomy else QSize(0, 0))
            button.parentWidget().layout().setStretchFactor(
                button, 1 if roomy else metrics.horizontalAdvance(button.text()) + 12)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._center_navigation()
        self._arrange_dictation()
        QTimer.singleShot(0, self._fit_latest)
        self._arrange_history()
        # The gaps beside the button give way before a word does.
        spare = self.width() - 2 * MARGIN - DISC - 2 * self.left_slot.width()
        self._capture_buttons.layout().setSpacing(max(PILL_GAPS[1], min(PILL_GAPS[0], spare // 2)))
        self._frame_ask(self._ask_frame == "card")
        self._arrange_meeting_ends()
        self._arrange_hint()
        if self.ask_scope.max_width != self._chip_room():
            self.refresh()

    def eventFilter(self, watched, event):
        if watched is getattr(self, "latest_text", None) and event.type() == QEvent.Type.KeyPress:
            if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not watched.isReadOnly():
                if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                    # A real newline, not the line separator Qt would insert.
                    watched.insertPlainText("\n")
                else:
                    self._copy_latest()
                return True
        elif watched is getattr(self, "latest_text", None) and event.type() == QEvent.Type.Resize:
            if event.size().width() != event.oldSize().width():
                QTimer.singleShot(0, self._fit_latest)
        elif watched is getattr(self, "recent_list", None) and event.type() == QEvent.Type.Resize:
            QTimer.singleShot(0, self._fit_recent)
        elif watched in (getattr(self, "recent_list", None), getattr(self, "earlier_list", None)):
            # The keyboard is on a row or nowhere: the lists have no frame of
            # their own to show it.
            if event.type() == QEvent.Type.FocusIn and event.reason() in (
                    Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason):
                watched.setCurrentRow(0)
            elif event.type() == QEvent.Type.FocusOut:
                watched.setCurrentRow(-1)
        return super().eventFilter(watched, event)

    def _latest_dirty(self):
        """Whether the latest text box holds edits of its own."""
        shown = self._shown_result or {}
        return bool(shown.get("text")) and self.latest_text.toPlainText() != shown.get("text", "")

    def _latest_edited(self):
        dirty = self._latest_dirty()
        self.revert_button.setVisible(dirty)
        # Before the first text the card is its one line, with nothing to press.
        filled = dirty or bool(self.latest_text.toPlainText())
        for part in (self.latest_time, self.copy_button, self.open_button):
            part.setVisible(filled)
        self.copy_button.setEnabled(bool(self.latest_text.toPlainText()))
        self.open_button.setEnabled(bool(self.latest_text.toPlainText()))
        self._fit_latest()

    def _copy_latest(self):
        """The box as it is now, edits and all, with a moment of "Copied"."""
        text = self.latest_text.toPlainText()
        if not text:
            return
        QApplication.clipboard().setText(text)
        self.copy_button.setText(t("Copied"))
        self._copied_timer.start()

    def _revert_latest(self):
        self.latest_text.setPlainText((self._shown_result or {}).get("text", ""))

    def _show_pending(self):
        """Drop the edits for the dictation that finished under them."""
        self._show_result(self._last_result or {})

    def _set_result(self, result, answer):
        if result != self._last_result:
            self._last_result = dict(result)
            if result == self._shown_result:
                self.latest_pending.hide()
            elif self._latest_dirty():
                # Never over the user's edits: newer text waits for Show. An
                # older entry (the newest one deleted) is not new text at all.
                if result.get("ts", "") > (self._shown_result or {}).get("ts", ""):
                    self.latest_pending.show()
            else:
                self._show_result(result)
        if answer != self._last_answer:
            self._last_answer = dict(answer)

    def _show_result(self, result):
        """Put `result` in the Latest text card, replacing whatever is there."""
        self._shown_result = dict(result)
        self.latest_pending.hide()
        self.latest_text.setPlainText(result.get("text", ""))
        # Nothing to edit before the first transcript.
        self.latest_text.setReadOnly(not result.get("text"))
        QTimer.singleShot(0, self._fit_latest)
        # When, in a word, and the marks that change how the text reads:
        # the profile and a translation. The exact time and the program
        # are the history's.
        self.latest_time.setText(widgets.meta_line(
            relative_time(result["ts"]) if result.get("ts") else "",
            *history_context(result)))
        self.original_button.setVisible(bool(result.get("translate_to")
                                             and result.get("raw")))
        self.latest_warning.setText(result.get("cleanup_error", ""))
        self.latest_warning.setVisible(bool(self.latest_warning.text()))
        self._latest_edited()

    def _restyle(self):
        """Theme-coloured glyphs, drawn again for the theme now in use."""
        theme.apply(self, self._theme_name)
        colors = theme.palette(self._theme_name)
        self._mic_icon = microphone_icon(color=colors["accent_text"])
        self._stop_icon = microphone_icon(recording=True, color=colors["accent_text"])
        self._held_icon = microphone_icon(recording=True, color=colors["on_warn"])
        self.settings_button.setIcon(settings_icon(colors["muted"]))
        for name, _title, glyph in self.MODES:
            icon = QIcon()
            for ratio in (1.0, 2.0):
                icon.addPixmap(widgets.glyph_pixmap(glyph, colors["muted"], 16, ratio),
                               QIcon.Mode.Normal, QIcon.State.Off)
                icon.addPixmap(widgets.glyph_pixmap(glyph, colors["accent"], 16, ratio),
                               QIcon.Mode.Normal, QIcon.State.On)
            self.mode_buttons[name].setIcon(icon)
        self.profile_chip.setIcon(widgets.glyph("profile", colors["muted"], 14))
        self.settings.restyle_minutes()
        self.start_over_action.setIcon(widgets.glyph("retry", colors["text"], 16))
        for button in (self.pause_button, self.cancel_button, self.again_button, self.stop_button,
                       self.ask_pause, self.ask_cancel, self.meeting_cancel):
            role = "danger" if button.objectName() == "pillDanger" else "text"
            button.setIcon(widgets.glyph(button.glyph, colors[role], 18))
        for painted in self.findChildren(widgets.PAINTED):
            painted.restyle()
        for meter in self.findChildren(widgets.LevelMeter):
            meter.update()

    @staticmethod
    def _announce(label, words):
        """What a state title says to a screen reader: the state in words,
        changed only when the state changes. A label with a name of its own
        is not re-announced as its clock ticks."""
        if label.accessibleName() != words:
            label.setAccessibleName(words)

    def _shortcut_words(self):
        # As a keyboard says it, whatever case it was stored in.
        return " + ".join(part.strip()[:1].upper() + part.strip()[1:]
                          for part in self.conf["shortcut"].split("+") if part.strip())

    def refresh(self, *_):
        app, conf = self.controller, self.conf
        if self._theme_name != conf["theme"]:
            self._theme_name = conf["theme"]
            self._restyle()
        messages = getattr(app, "home_messages", {})
        ready = conf.transcribe_ready()
        recording = app.state == "recording"
        busy = app.state == "busy"
        if busy and self._busy_since is None:
            self._busy_since = time.monotonic()
        elif not busy:
            self._busy_since = None
        # Idle, the page has no title: the tab already says where you are.
        # A recording or a transcription says so, with its clock; first run
        # has its question over the setup tiles.
        title = ""
        deaf = self._deaf(recording or app.ask_state == "recording", app.paused)
        words = t("Ready to speak") if ready else t("Set up transcription")
        if recording:
            seconds = int(app._recorded_seconds())
            title = words = (t("Paused") if app.paused else t("No sound") if deaf
                             else t("Recording now"))
            title += "  " + widgets.clock(seconds)
        elif busy:
            # Its seconds are in the button's place (CaptureButton).
            title = words = (t("Stopping…") if getattr(app, "stopping", False) is True
                             else messages.get("dictation_stage") or t("Transcribing…"))
        self.capture_status.setText(title)
        self._warn(self.capture_status, recording and deaf)
        self._announce(self.capture_status, words)
        # What pressing the button does now, said the same under it and to a
        # screen reader. Pressing it puts this window in front of whatever the
        # text was meant for, so the button always copies (_capture); pasting
        # is the shortcut's, and the line under the button says so.
        if recording:
            action = t("Stop, copy to the clipboard")
        elif busy:
            action = t("Transcribing…").rstrip("…")
        else:
            action = t("Record") if ready else t("Set up transcription")
        self.capture_button.setAccessibleName(action)
        self.capture_button.setIcon(QIcon() if busy else self._mic_icon if not recording
                                    else self._held_icon if app.paused else self._stop_icon)
        self.capture_button.setToolTip(t("Stopping here copies the text.") if recording
                                       else action)
        first_run = not ready and not recording and not busy
        # Busy, it only shows progress and does nothing (_press), but stays
        # enabled: disabling it would send the keyboard's focus elsewhere.
        self.capture_button.setEnabled((recording or busy or not app.recording) and not first_run)
        self.capture_button.set_busy(busy, t("{seconds} s", seconds=int(
            time.monotonic() - self._busy_since)) if busy else "")
        self.capture_button.set_live(("warn" if app.paused else "rec") if recording
                                     else "busy" if busy else "")
        self.capture_action.setText(action)
        self.capture_action.setVisible(not busy)
        # First run: the ways to set up, and none of what they unlock yet.
        self.capture_row.setVisible(not first_run)
        self.setup_tile.setVisible(first_run)
        keys = self._keys()
        self.welcome_hint.set(keys, t("to dictate in any program.") if keys
                              else t("Then speak in any program and your words are typed there."),
                              before=t("Then press") if keys else "")
        if not (recording or busy):
            self._crowded = False
        self.latest_card.setVisible(not first_run and not self._crowded)
        self._capture_line.setVisible(not first_run)
        if first_run != getattr(self, "_first_run", None):
            self._first_run = first_run
            self._arrange_dictation()
        for slot, shown in ((self.left_slot, self.pause_button if recording else self.again_button),
                            (self.right_slot, self.cancel_button if recording else self.stop_button)):
            slot.setCurrentWidget(shown)
            slot.setVisible(recording or busy)
        self.again_button.setEnabled(not app.recording)
        self.stop_button.setEnabled(not getattr(app, "stopping", False))
        self.capture_meter.setVisible(recording and not deaf)
        self.capture_source.setVisible(recording and deaf)
        # Paused: the meter holds still in the paused colour, as the corner
        # indicator does, rather than looking like a live red capture.
        self.capture_meter.set_role("warn" if recording and app.paused else "rec")
        self.pause_button.setText(t("Resume") if app.paused else t("Pause"))
        colors = theme.palette(self._theme_name)
        glyph = "play" if app.paused else "pause"
        if self.pause_button.glyph != glyph:
            self.pause_button.glyph = glyph
            self.pause_button.setIcon(widgets.glyph(glyph, colors["text"], 18))
        warning = ""
        if conf["cleanup_enabled"] and conf["cleanup_provider"] == "local" and not conf.local_llm_ready():
            warning = t("The local editing model is missing. Set it up in Settings; the original transcript is kept if editing fails.")
        message = messages.get("dictation", "")
        if message or recording or busy:
            self._invite = False
        # The shortcut line says what the key does once it works; until then,
        # what it waits for, and right after setup it is the invitation.
        from_button = getattr(app, "paste_override", {}).get("dictation") is False
        self._show_hint(invite=self._invite and not message and not warning,
                        recording=recording, pastes=conf["auto_paste"] and not from_button)
        undo = not recording and not busy and bool(getattr(app, "discarded", bool)())
        stopped = None if undo else self._stopped_row()
        if undo or stopped:
            failed = False
            self.capture_error.set("", t("Recording discarded.") if undo else message, tone="info")
        else:
            failed = self._say(self.capture_error, message, warning,
                               t("The local editing model is missing."),
                               lead=messages.get("dictation_outcome", ""))
        self.capture_undo.setVisible(undo)
        # The state of a run has that room while there is one.
        if recording or busy:
            self.capture_error.hide()
        # While the text is on its way the shortcut has nothing to do, and one
        # that does not work yet cannot stop this recording: the line goes,
        # keeping its height so nothing below it jumps.
        idle_key = busy or recording and self._key_state != "live"
        self._set_hint_shown(ready and not idle_key, keep=idle_key)
        QTimer.singleShot(0, self._fit_latest)
        self._refresh_profile_chip(first_run)
        row = stopped or failed and self._failure_row
        kept = bool(row and _retryable(row))
        self.capture_retry.setText(t("Try again") if kept else t("Record again"))
        self.capture_retry.setToolTip(
            t("Transcribe the kept recording again.") if kept
            else t("The recording is gone; dictate it again."))
        self.capture_retry.setVisible(bool(failed or stopped) and ready)
        # A text that arrived with a warning is in the history like any other.
        warned = self._warned = not failed and not undo and message.startswith(
            t("Completed with a warning: {error}", error=""))
        self._account_page = ("" if not (failed or warned) or not widgets.account_problem(message)
                              else "api" if failed else "editing")
        self.capture_details.setText(t("Open settings") if self._account_page
                                     else t("Show in history"))
        self.capture_details.setVisible(bool(failed or warned or stopped))
        self._refresh_models()
        self._refresh_meeting(messages, ready)
        self._refresh_ask(messages, ready, deaf)
        # Titles and the buttons beside them changed: the corner chip and the
        # action rows find their place again.
        for header in (self.capture_header, self.meeting_header, self.ask_header):
            header.fit()
        live = recording or app.meeting_state == "recording" or app.ask_state == "recording"
        if live and not self._meter_timer.isActive() and self.isVisible():
            self._meter_timer.start()
        elif not live and self._meter_timer.isActive():
            self._meter_timer.stop()

    def _deaf(self, live, paused):
        """Whether the recording going on has brought no sound at all in its
        first seconds: a microphone that is off or the wrong one. Once
        something was heard, a pause for thought is no reason to warn."""
        if not live:
            self._voice_since, self._voice_heard = None, False
            return False
        now = time.monotonic()
        if self._voice_since is None or (paused and not self._voice_heard):
            self._voice_since = now
        return not self._voice_heard and now - self._voice_since >= SILENT_SECONDS

    @staticmethod
    def _warn(label, on):
        """A state title in the colour of a warning, or in its own."""
        role = "warn" if on else ""
        if (label.property("role") or "") != role:
            label.setProperty("role", role)
            label.style().unpolish(label)
            label.style().polish(label)

    def _keys(self):
        """The dictation shortcut as the keys printed on a keyboard."""
        return [part for part in self._shortcut_words().split(" + ") if part]

    def _destination(self, shortcut, recording=False, pastes=None):
        """What the shortcut does, in the words after its keycaps: how it
        starts and stops, or while a recording runs, how it stops this one."""
        if not shortcut:
            return t("Assign a shortcut to dictate into any program.")
        pastes = self.conf["auto_paste"] if pastes is None else pastes
        if recording:
            return (t("to stop and paste where you are writing") if pastes
                    else t("to stop and copy"))
        if self.conf["auto_paste"]:
            return t("to start, again to stop and paste")
        return t("to start, again to stop and copy")

    def _show_hint(self, invite=False, recording=False, pastes=None):
        """The line under the record button: the shortcut and where its text
        goes, or what it still waits for before it works; just after setup,
        the invitation to try it."""
        keys = self._keys()
        waits = {"login": t("works after you log in again"),
                 "missing": t("is not installed yet")}.get(self._key_state)
        if keys and waits:
            self.capture_hint.set(keys, waits)
        elif invite and keys:
            self.capture_hint.set(keys, t("in any program and start talking."),
                                  before=t("All set. Press"))
        else:
            self.capture_hint.set(keys, self._destination(" + ".join(keys), recording, pastes))
        # A key somebody took off on purpose is not asked for again.
        self.setup_shortcut.setVisible(self._key_state != "live" and not recording
                                       and bool(keys or invite))
        self._arrange_hint()

    def _arrange_hint(self):
        """The button after the shortcut line, or under it where the two do
        not fit side by side: the line is a sentence and is never cut."""
        need = (self.capture_hint.sizeHint().width() + self._hint_row.spacing()
                + self.setup_shortcut.sizeHint().width())
        under = not self.setup_shortcut.isHidden() and need > self.width() - 2 * MARGIN
        way = QBoxLayout.Direction.TopToBottom if under else QBoxLayout.Direction.LeftToRight
        if self._hint_row.direction() != way:
            self._hint_row.setDirection(way)
            self._hint_row.setSpacing(8 if under else 14)
            for index in (0, self._hint_row.count() - 1):
                self._hint_row.setStretch(index, 0 if under else 1)
            widgets.relayout(self._capture_line)

    def _set_hint_shown(self, shown, keep=False):
        """Show or hide the shortcut line; with `keep` it holds its height."""
        policy = self.capture_hint.sizePolicy()
        if policy.retainSizeWhenHidden() != keep:
            policy.setRetainSizeWhenHidden(keep)
            self.capture_hint.setSizePolicy(policy)
        self.capture_hint.setVisible(shown)

    def _refresh_setup_hint(self):
        """What the key that starts a dictation in any program still waits
        for, for the line under the record button. Asked for when the window
        comes up and when the key changes, not on every refresh: the answer is
        read from the desktop's own files."""
        keys = self._keys()
        self._key_state = self.settings.shortcut_state("toggle") if keys else "missing"
        waits = self._key_state == "login"
        # Right under Record, so it says that it is the shortcut it starts.
        self.setup_shortcut.setText(t("Use the shortcut now") if waits else t("Install now")
                                    if keys else t("Assign shortcut"))
        self.setup_shortcut.setToolTip(
            self.settings._listener_tip() if waits else t("Works after you log in again.")
            if keys and hotkey.shortcut_needs_restart() else "")
        self.refresh()

    def _fit_latest(self):
        """The latest text as tall as its lines, up to a cap: a short
        dictation leaves no empty lines above its actions, and in a small
        window a long one scrolls in its box before the page has to."""
        try:
            editor = self.latest_text
            empty = not (self._shown_result or {}).get("text")
            if self.latest_empty.isHidden() == empty:
                self.latest_empty.setVisible(empty)
                self.latest_head.setVisible(not empty)
                editor.setVisible(not empty)
            text = editor.toPlainText() or editor.placeholderText()
            room = editor.viewport().width() - 2 * editor.document().documentMargin()
            metrics = editor.fontMetrics()
            height = metrics.boundingRect(0, 0, max(40, int(room)), 100000,
                                          int(Qt.TextFlag.TextWordWrap), text).height()
            # Not laid out yet, the two heights have nothing to do with each
            # other; this runs again once they do.
            chrome = (max(0, editor.height() - editor.viewport().height())
                      + 2 * editor.document().documentMargin() + 2)
            # A card of its own height still has air round its one line.
            self.latest_empty.setMinimumHeight(0 if self._card_fills else 130)
            if empty or not self._card_fills:
                self.earlier.hide()
            if self.recent_panel.isVisibleTo(self._dictation_page):
                # What the capture area leaves, however short the window is.
                layout = self._dictation_layout
                rest = layout.minimumSize().height() - editor.height()
                room = self.mode_pages["dictation"].viewport().height() - rest
                cap = max(2 * metrics.lineSpacing() + chrome, min(room, 360))
            else:
                area = self.mode_pages["dictation"]
                # What changed above the card, laid out from the inside out.
                self._capture_column.activate()
                self._dictation_layout.activate()
                # Under the shortcut line, whether the card is there or not.
                line = self._capture_line
                top = line.mapTo(self._dictation_page, QPoint(0, line.height())).y() + PAGE_GAP
                around = (self.latest_card.minimumSizeHint().height() if empty
                          else self.latest_card.sizeHint().height() - editor.height())
                if not self.earlier.isHidden():
                    around -= (self.earlier.sizeHint().height()
                               + self.latest_card.layout().spacing())
                room = area.viewport().height() - top - around - MARGIN
                # A running dictation comes first: the card is whole or gone.
                crowded = (self.controller.state in ("recording", "busy")
                           and room < (0 if empty else 2 * metrics.lineSpacing() + chrome))
                if crowded != self._crowded:
                    self._crowded = crowded
                    self.latest_card.setVisible(not crowded)
                cap = max(2 * metrics.lineSpacing() + chrome,
                          room if self._card_fills else min(room, 360))
            if not self._card_fills:
                # Whole lines: a cut one would look like the end of the text.
                # Down to the buttons, the fade over it says that it goes on.
                cap = int((cap - chrome) // metrics.lineSpacing()) * metrics.lineSpacing() + chrome
            editor.setFixedHeight(int(max(metrics.lineSpacing() + chrome,
                                          min(cap, height + chrome))))
            if self._card_fills and not empty:
                self._fit_earlier(int(room) - editor.height())
        except RuntimeError:
            pass  # the window went while the timer ran

    def _place_profile_chip(self):
        """The profile chip at the right end of the state's line, which stays
        on the button's axis: a long profile name loses its end where the two
        would meet, and in a very narrow window the chip takes a line of its
        own over the state. Beside the Recent column it has the corner of
        the page instead. Whichever it is, the strip is tall enough for what
        it holds while recording and for a notice, whatever it shows now."""
        try:
            chip = self.profile_chip
            shown = not chip.isHidden()
            corner = not self._chip_corner.isHidden()
            line = self.capture_status.fontMetrics()
            # What the state says at its longest, so the chip does not move
            # or change its words when a recording starts.
            state = max(line.horizontalAdvance(words) for words in (
                t("Transcribing…"), t("Recording now") + "  00:00", t("Paused") + "  00:00"))
            room = (self.capture_row.width() - state) // 2 - widgets.GROUP_GAP
            up = room >= CHIP_MIN
            place = "corner" if corner else "state" if up else "over"
            if place != "state":
                room = self.capture_row.width()
            metrics = chip.fontMetrics()
            room -= chip.sizeHint().width() - metrics.horizontalAdvance(chip.text())
            label = t("Profile: {profile}", profile=self._chip_words)
            if metrics.horizontalAdvance(label) > room:
                # The name says more than the word before it.
                label = metrics.elidedText(self._chip_words, Qt.TextElideMode.ElideRight,
                                           max(20, room))
            if chip.text() != label:
                chip.setText(label)
            if place != self._chip_place:
                self._chip_place = place
                self._capture_top.removeWidget(chip)
                self._chip_corner.layout().removeWidget(chip)
                if corner:
                    self._chip_corner.layout().addWidget(chip)
                else:
                    self._capture_top.addWidget(chip, 1 if up else 0, 0, Qt.AlignmentFlag.AlignRight
                                                | Qt.AlignmentFlag.AlignTop)
                chip.setVisible(shown)
            # The state on the middle line of the chip beside it.
            ends = chip.sizeHint().height()
            head = max(line.height() + 2, ends)
            margins = self._chip_corner.layout().contentsMargins()
            self._chip_corner.setMinimumHeight(margins.top() + ends)
            self.capture_status.setMinimumHeight(head)
            height = (head + self.capture_header.grid.verticalSpacing()
                      + self.capture_meter.height() + STATE_GAP - LINE_GAP)
            gap = self._capture_top.verticalSpacing()
            beside = ends + gap if shown and place != "corner" else 0
            if place == "over" and shown:
                height += ends + gap
            notice = self.capture_error.notice.minimumSizeHint().height()
            source = self.capture_source.sizeHint().height()
            height = max(height, beside + gap + notice + NOTICE_GAP,
                         height - self.capture_meter.height() - STATE_GAP + LINE_GAP
                         + gap + source + NOTICE_GAP)
            if self._capture_strip.minimumHeight() != height:
                self._capture_strip.setMinimumHeight(height)
            # The card under it was measured before the strip had this height.
            QTimer.singleShot(0, self._fit_latest)
        except RuntimeError:
            pass  # the window went while the timer ran

    def _profile_choice(self):
        """What the next dictation uses: (words on the chip, tooltip), from
        the settings as they are stored, never from the last result."""
        conf = self.conf
        named = profiles.named_profiles(conf)
        chosen = profiles.override(conf)
        from .profiles_ui import ProfilesEditor
        automatic = (not chosen and conf["profile_by_app"]
                     and ProfilesEditor.matching_available()
                     and any(p["apps"] or p["sites"] for p in named))
        if chosen:
            name, profile = chosen["name"], chosen
        elif automatic:
            name, profile = t("Automatic"), None
        else:
            name, profile = t("Default"), profiles.default_profile(conf)
        words = name
        code = profile.get("translate_to") if profile else ""
        if code and conf["translation_enabled"]:
            words = f"{name} \u2192 {t(profiles.language_name(code))}"
        tip = (t("Picks a profile by the program in front.") if automatic
               else t("Next dictation uses: {profile}", profile=words))
        return words, tip, bool(named or code)

    def _refresh_profile_chip(self, first_run=False):
        words, tip, useful = self._profile_choice()
        self.profile_chip.setVisible(useful and not first_run)
        self._chip_words = words
        self._place_profile_chip()
        self.profile_chip.setToolTip(widgets.plain_tip(tip))
        self.profile_chip.setAccessibleName(t("Profile for the next dictation: {profile}",
                                              profile=words))

    def _fill_profile_menu(self):
        """The menu under the chip: back to Automatic or Default, each
        named profile, and the way to the profiles themselves."""
        menu = self.profile_menu
        menu.clear()
        # One group per opening; the last one goes with it, or they pile up.
        if getattr(self, "_profile_group", None) is not None:
            self._profile_group.deleteLater()
        group = self._profile_group = QActionGroup(menu)
        group.setExclusive(True)
        conf = self.conf
        chosen = profiles.override(conf)
        from .profiles_ui import ProfilesEditor
        automatic = (conf["profile_by_app"] and ProfilesEditor.matching_available()
                     and any(p["apps"] or p["sites"] for p in profiles.named_profiles(conf)))
        entries = [(t("Automatic") if automatic else t("Default"), "")]
        entries += [(p["name"], p["name"]) for p in profiles.named_profiles(conf)]
        for label, name in entries:
            action = menu.addAction(label)
            action.setCheckable(True)
            action.setChecked((chosen["name"] if chosen else "") == name)
            group.addAction(action)
            action.triggered.connect(lambda _=False, name=name: self._use_profile(name))
        menu.addSeparator()
        menu.addAction(t("Edit profiles…"), lambda: self._open_setup("profiles"))

    def _use_profile(self, name):
        self.settings.use_profile_now(name)
        self.refresh()

    def _feed_meters(self):
        """Hand the meters the levels the indicators are drawing right now."""
        app = self.controller
        overlay = getattr(app, "overlay", None)
        # Paused, the meter holds the last levels it had (refresh greys it).
        if (app.state == "recording" and getattr(app, "recorder_owner", "") != "ask"
                and not app.paused):
            self.capture_meter.set_levels(getattr(overlay, "levels", ()))
            self._voice_heard |= self.capture_meter.peak() > QUIET
        if app.ask_state == "recording":
            self.ask_meter.set_levels(getattr(getattr(app, "ask_overlay", None), "levels", ()))
            self._voice_heard |= self.ask_meter.peak() > QUIET
        if app.meeting_state == "recording":
            self.mic_meter.set_levels(getattr(overlay, "levels", ()))
            self.system_meter.set_levels(getattr(overlay, "levels2", ()))
            now = time.monotonic()
            for key, meter in (("mine", self.mic_meter), ("theirs", self.system_meter)):
                if meter.peak() > QUIET:
                    self._heard_at[key] = now

    @staticmethod
    def _say(status, message, warning="", brief="", failed="", lead=""):
        """How a run ended, on `status`: a failure or a warning as a notice
        strip (the whole message in its tooltip), anything else as a plain
        line. `failed` is what a failure is called, with "{reason}" in it;
        `lead` is what a warning says first, before what caused it. True when
        it was a failure."""
        failure = t("Failed: {error}", error="")
        caution = t("Completed with a warning: {error}", error="")
        if message.startswith(failure):
            detail = message[len(failure):].strip()
            reason = detail.splitlines()[0].strip() if detail else ""
            reason = widgets.without_code(reason)
            status.set("", (failed or t("Transcription failed. {reason}")).replace(
                "{reason}", reason).strip(), detail or message, "danger")
            status._full = message
            return True
        if message.startswith(caution):
            cause = widgets.without_code(message[len(caution):].strip().split("\n")[0])
            if lead:
                # The text is there, so the rest of the message ("try again")
                # would only mislead.
                cause = f"{lead} {widgets.first_sentence(cause)}"
            status.set("", cause, message)
            return False
        if message:
            status.set(message)
        elif warning:
            status.set("", brief or warning, warning)
        else:
            status.set()
        return False

    def _refresh_models(self):
        conf = self.conf
        mode = self.mode if self.mode in ("file", "meeting", "ask") else "dictation"
        file_cleanup = self.settings.file_cleanup.isChecked()
        file_timestamps = self.settings.file_timestamps.isChecked()
        details = processing_locations(conf, mode, file_cleanup, file_timestamps)
        target, model = speech_model(conf, mode, file_timestamps)
        # The speech model that will run, by its short name; where it runs,
        # the full ids and the rest of the chain (cleanup, minutes, the
        # assistant) in the tooltip. Shown only while there is none to run.
        missing = False
        if model:
            name = model_name(model, target.provider)
        elif target.provider == "custom" and target.preset in ("", "other"):
            # Only a server of your own picks for itself; a gateway preset
            # with no model is one still to be chosen.
            name = t("Server default")
        else:
            name, missing = t("Model not selected"), True
        where = where_label(target.provider, "" if target.provider == "local"
                            else t(target.service))
        tooltip = "\n".join([t("Provider: {service}", service=where)]
                            + [part.strip() for part in details.split(" / ")])
        self.footer.set_chips([("mic", t("Speech: {model}", model=name), tooltip)], tooltip)
        self.footer.setVisible(missing and self.mode != "history"
                               and not getattr(self, "_first_run", False))

    def _refresh_meeting(self, messages, ready):
        app = self.controller
        state = app.meeting_state
        supported = audio.sound().meetings
        hint = t("Records your microphone and the other side.")
        tip = t("Record your microphone and the other participants. Use headphones.")
        if not supported:
            hint = tip = t("Meeting recording is not supported on this system. You can still transcribe a file.")
        elif audio.sound() is audio.COREAUDIO:
            hint = t("Needs BlackHole or Loopback on macOS.")
            tip = t("On macOS, set up BlackHole or Loopback and select the system audio source in Settings first.")
        # Idle, the title is how many meetings the list holds. Recording and
        # writing up are states, and say so.
        settings = self.settings
        listed = settings.minutes_count()
        title, words = "", t("Meeting")
        if listed:
            title = words = (t("1 meeting") if listed == 1
                             else t("{count} meetings", count=listed))
        recording = state == "recording"
        if state != "idle" and self._meeting_was == "idle":
            # Its row says when it began, as every other one does; that it
            # records, and for how long, is over the list and in the reader.
            began = (datetime.datetime.now()
                     - datetime.timedelta(milliseconds=app.meeting_elapsed.elapsed()))
            self._meeting_began = widgets.day_time(began.strftime("%Y-%m-%d %H:%M"))
        if recording:
            seconds = int(app.meeting_elapsed.elapsed() / 1000)
            words = t("Recording now")
            title = words + "  " + widgets.clock(seconds)
            if self._meeting_was != "recording":
                # Both sides start out as heard, so the warning waits the
                # full stretch before it speaks up.
                now = time.monotonic()
                self._heard_at = {"mine": now, "theirs": now}
            settings.set_live_meeting(t("New meeting"), self._meeting_began)
        elif state == "working":
            settings.set_live_meeting(
                t("New meeting"), widgets.meta_line(self._meeting_began, t("writing the minutes")),
                working=True)
        else:
            settings.set_live_meeting("")
        self._meeting_was = state
        # A meeting written up again from its own row keeps the page busy the
        # same way, though nothing was recorded just now.
        working = settings.sync_minutes_work() or state == "working"
        elsewhere = False
        if working:
            if self._meeting_since is None:
                self._meeting_since = time.monotonic()
            stopping = getattr(settings.meetings, "stopping", False)
            stage = (t("Stopping…") if stopping else
                     (app.meeting_message if state == "working"
                      else settings.minutes_step) or t("Writing the meeting up…"))
            clock = "  " + t("{seconds} s", seconds=int(time.monotonic() - self._meeting_since))
            self.meeting_stage.setText(stage + clock)
            self._announce(self.meeting_stage, stage)
            for button in (settings.minutes_working.button, self.meeting_stop):
                button.setEnabled(getattr(settings.meetings, "busy", False) and not stopping)
            if settings.minutes_reader.currentWidget() is not settings.minutes_working:
                # Another meeting is being read meanwhile.
                words, title, elsewhere = stage, stage + clock, True
        else:
            self._meeting_since = None
        needs = not supported
        if (supported and self.conf["meeting_provider"] == "openrouter"
                and not self.conf.openrouter_key()):
            needs = True
            hint = t("Connect OpenRouter in Settings to write minutes.")
            tip = t("Connect OpenRouter in Settings to write minutes. The recording is kept if writing fails.")
        self.meeting_status.setText(title)
        self.meeting_dot.setVisible(recording)
        self._announce(self.meeting_status, words)
        # Why the button beside it cannot be pressed just now.
        waits = state == "working"
        self.meeting_hint.setText(t("You can record again once the minutes are done.") if waits
                                  else hint)
        self.meeting_hint.setToolTip("" if waits else tip)
        # Right under that button, at its end of the line.
        self.meeting_hint.setWordWrap(not waits)
        for index, share in ((1, int(waits)), (2, int(not waits))):
            self.meeting_note.layout().setStretch(index, share)
        # Once there are meetings to read, what the button does is its tooltip.
        # With no meeting to list, the card in the middle has it and the button.
        empty = not settings.minutes_list.count()
        self.meeting_hint.setVisible(waits or needs and not (recording or working or empty))
        self.meeting_stop.setVisible(elsewhere)
        self.meeting_note.setVisible(not (self.meeting_hint.isHidden()
                                          and self.meeting_stop.isHidden()))
        self.meeting_progress.setVisible(working)
        quiet = self._quiet_sides() if recording else ()
        for side, title in self.meeting_sides.items():
            widgets.set_role(title, "warning" if side in quiet else "")
        silent = self._silent_sources() if recording else ""
        self.meeting_silence.set(silent)
        self.meeting_button.setText(t("Stop and write up") if recording else t("Record a meeting") if ready else t("Set up transcription"))
        self.meeting_button.setToolTip(
            "" if recording else t("The minutes being written have to finish first.")
            if state == "working" else tip)
        self.meeting_button.setEnabled(supported and state != "working")
        self._place_meeting_finish()
        card = settings.minutes_empty
        card.say(t("No meetings yet.") + "\n" + hint, True)
        card.button.setText(self.meeting_button.text())
        card.button.setToolTip(self.meeting_button.toolTip())
        card.button.setEnabled(self.meeting_button.isEnabled())
        undo = state == "idle" and bool(getattr(app, "discarded_meeting", bool)())
        self.meeting_undo.setVisible(undo)
        if undo:
            self.meeting_error.set("", t("Recording discarded."), tone="info")
            return
        message = messages.get("meeting", "")
        # The failed meeting's own strip says it where the meeting is read.
        if working or settings.minutes_failure():
            message = ""
        self._say(self.meeting_error, message, failed=t("The meeting failed. {reason}"))

    def _quiet_sides(self):
        now = time.monotonic()
        return {key for key, when in self._heard_at.items() if now - when >= SILENT_SECONDS}

    def _silent_sources(self):
        quiet = self._quiet_sides()
        if quiet == {"mine", "theirs"}:
            return t("No sound from either side.")
        if "mine" in quiet:
            return t("No sound from the microphone.")
        if "theirs" in quiet:
            return t("No system audio yet. Is the other side playing?")
        return ""

    def _refresh_ask(self, messages, ready, deaf=False):
        app, conf = self.controller, self.conf
        provider = conf["assistant_provider"]
        if provider == "claude":
            permission = {"auto": t("Automatic permission decisions"),
                          "manual": t("Only actions that need no permission")}.get(conf["assistant_permission_mode"], conf["assistant_permission_mode"])
        elif provider == "codex":
            permission = {"workspace-write": t("Read files; write in the working directory"),
                          "read-only": t("Read only")}.get(conf["assistant_codex_sandbox"], conf["assistant_codex_sandbox"])
        elif provider == "agy":
            permission = t("Uses the CLI's configured permissions")
        else:
            permission = t("Chat provider; no local command execution")
        # The chip says it in the words of the settings, or shorter in a small
        # window; its tooltip in full. Whatever it says is never cut.
        small = self._chip_room() < 100
        mode = {"claude": conf["assistant_permission_mode"],
                "codex": conf["assistant_codex_sandbox"]}.get(provider, provider)
        brief = {value: t(label) for label, value, _tip in PERMISSION_MODES + CODEX_SANDBOXES}
        brief["agy"] = t("CLI rules")
        if small:
            brief.update({"auto": t("With checks"), "manual": t("Safe only"),
                          "workspace-write": t("Writes in folder"), "read-only": t("Reads only")})
        short = brief.get(mode, permission if provider in ("claude", "codex") else t("Chat only"))
        free = mode in UNRESTRICTED
        if free:
            permission = t(UNRESTRICTED_LINE)
        shortcut = conf["assistant_shortcut"]
        # Bound methods, not lambdas: the row compares its chips to skip
        # rebuilding them on every refresh.
        chips = [("warning" if free else "shield", short if small or free
                  else t("Permission: {permission}", permission=short),
                  permission if free else t("Permissions: {permission}", permission=permission),
                  self._change_assistant, "risk" if free else "whole"),
                 ("keyboard", shortcut or t("Assign shortcut"),
                  t("Shortcut: {shortcut}", shortcut=shortcut) if shortcut
                  else t("No shortcut yet. Opens the Shortcuts settings."),
                  self._assign_shortcut, "spare")]
        # Who answers comes first, at every width; a small window leaves the
        # shortcut out for it.
        model = assistant_model(conf) or t("Model not selected")
        who = assistant.display_name(conf)
        name = widgets.model_label(model)
        chips.insert(0, ("sparkle", name if small or name.startswith(who)
                         else widgets.meta_line(who, name),
                         widgets.meta_line(who, model), self._change_assistant))
        if provider in ("claude", "codex", "agy"):
            directory = assistant.working_dir(conf)
            # The folder's own name; the way to it is in the tooltip.
            folder = re.split(r"[\\/]", directory.rstrip("\\/"))[-1] or directory
            chips.append(("folder", folder, t("Working directory: {directory}", directory=directory),
                          self._change_assistant))
        self.ask_scope.max_width = self._chip_room()
        self.ask_scope.set_chips(chips, t(
            "A spoken command goes to the assistant. Its reply is copied without automatic pasting."))
        state = app.ask_state
        recording = state == "recording"
        busy = state == "busy"
        if busy and self._ask_since is None:
            self._ask_since = time.monotonic()
        elif not busy:
            self._ask_since = None
        # Idle, no title: the tab names the page.
        title, words = "", t("Assistant")
        if recording:
            title = words = (t("Paused") if app.paused else t("No sound") if deaf
                             else t("Recording now"))
            title += "  " + widgets.clock(int(app._recorded_seconds()))
        elif busy:
            words = self._ask_stage(messages.get("ask_stage") or t("Thinking…"))
        self.ask_status.setText(title)
        self._warn(self.ask_status, recording and deaf)
        self.ask_dot.setVisible(recording and not app.paused)
        self._announce(self.ask_status, words)
        self.ask_level.setVisible(recording)
        self.ask_meter.setVisible(recording and not deaf)
        self.ask_source.setVisible(recording and deaf)
        self.ask_meter.set_role("warn" if recording and app.paused else "ask")
        available = self._assistant_available()
        self.ask_button.setText(t("Stop and send") if recording else t("Set up transcription") if not ready else t("Ask by voice") if available else t("Set up assistant"))
        self.ask_button.setEnabled(recording or (state == "idle" and not app.recording))
        self.ask_action.setCurrentWidget(self.ask_stop if busy else self.ask_button)
        self.ask_pause.setVisible(recording)
        self.ask_pause.setText(t("Resume") if app.paused else t("Pause"))
        glyph = "play" if app.paused else "pause"
        if self.ask_pause.glyph != glyph:
            self.ask_pause.glyph = glyph
            self.ask_pause.setIcon(widgets.glyph(glyph, theme.palette(self._theme_name)["text"], 18))
        # The bin throws a recording away; the X stops a request.
        self.ask_cancel.setVisible(recording)
        self.ask_stop.setVisible(busy)
        # With nothing said yet there is no conversation to leave behind.
        said = bool(self._exchanges)
        self.ask_new.setVisible(said and not recording)
        self.ask_new.setEnabled(not busy)
        empty = not said and not busy
        self.ask_thread.setVisible(not empty)
        self.ask_empty.setVisible(empty and not recording)
        self._frame_ask(empty)
        above, below = widgets.IN_CARD if empty else (0, 0)
        self._ask_column.setStretch(0, above)
        self._ask_column.setStretch(self._ask_column.count() - 1, below)
        self._show_examples(provider in ("claude", "codex", "agy"))
        self._show_thread()
        if busy:
            # Where the answer will be, not over the buttons.
            self.ask_thread.set_status(words, t(", {seconds} s", seconds=int(
                time.monotonic() - self._ask_since)))
        self._say(self.ask_error, messages.get("ask", ""),
                  "" if available else t("Install the selected assistant CLI or configure its connection in Settings."),
                  t("The assistant is not set up yet."))

    def _show_examples(self, acts):
        """Requests for the empty conversation, the last one only for an
        assistant that `acts` on this computer; one where the window is low."""
        said = (t("“Write a short invitation to Thursday's meeting.”"),
                t("“Suggest three titles for a video about coffee.”"),
                t("“Summarize the latest changes in this folder.”") if acts
                else t("“Explain inflation in two sentences.”"))
        for index, (example, words) in enumerate(zip(self.ask_examples, said)):
            example.setText(words)
            example.setVisible(index == 0 or self.height() >= LOW)

    def _chip_room(self):
        """How long the words on one chip of the assistant's row may be; the
        row cuts them shorter where there is less room than for all."""
        return 260 if self._ask_wide else 190 if self.width() >= 600 else 96

    def _ask_stage(self, stage):
        """A stage of a request as a sentence: who is doing it where that is
        the assistant ("Claude is reading files"), and as it came where it is
        Dikte's own ("Transcribing")."""
        words = stage.rstrip("….\u2026 ")
        if stage in {t(doing) for doing in assistant.STAGES}:
            return t("{name} is {stage}", name=assistant.display_name(self.conf),
                     stage=widgets.lower_first(words))
        return words

    def _show_thread(self):
        """The conversation: the exchanges so far, and while the next answer
        is on its way, its question and where it has got to."""
        messages = getattr(self.controller, "home_messages", {})
        busy = self.controller.ask_state == "busy"
        self.ask_thread.set_thread(
            self._exchanges, pending=messages.get("ask_question") if busy else None,
            busy=busy)

    def _new_conversation(self):
        self.controller.reset_conversation()
        # What was said before belongs to the conversation that just ended.
        self._reset_at = datetime.datetime.now()
        self.refresh_results()
        self.refresh()

    def _assistant_available(self):
        provider = self.conf["assistant_provider"]
        binary = assistant.executable(provider)
        if binary:
            return bool(shutil.which(binary))
        if provider == "custom":
            target = self.conf.custom_target("assistant")
            return bool(target.base_url) and (target.preset == "other" or bool(target.api_key))
        return bool(self.conf.openrouter_key())

    def _assign_shortcut(self):
        self._open_setup("shortcuts")

    def _change_microphone(self):
        self.settings.show_source("recording")
        self.controller.open_settings()

    def _change_source(self):
        """The source of a meeting that brings nothing, or the first of two."""
        self.settings.show_source("meeting", other="mine" not in self._quiet_sides())
        self.controller.open_settings()

    def _change_assistant(self):
        self._open_setup("assistant")

    def _set_up_shortcut(self):
        """Install the dictation key right here, or have an installed one work
        before the next login; with none chosen, go to where one is."""
        if self._key_state == "login":
            self.settings.work_now()
        elif self._keys():
            self.settings._install_shortcut("toggle")
        else:
            self._assign_shortcut()

    def _open_setup(self, page="api"):
        """Settings, opened on the page that fixes what is missing."""
        self.settings.show_page(page)
        self.controller.open_settings()

    def _setup(self, route):
        """The focused setup for one way of transcribing."""
        # Not deleted on close: a download it started may still be winding
        # down and reporting to it. The previous one goes once it is idle.
        previous = getattr(self, "_setup_dialog", None)
        if previous is not None and not previous.busy():
            previous.deleteLater()
        dialog = SetupDialog(self.settings, route, self, open_full=self.controller.open_settings)
        dialog.finished_setup.connect(self._set_up)
        self._setup_dialog = dialog
        dialog.open()
        return dialog

    def _set_up(self):
        """Back from a setup that worked: the microphone, and an invitation."""
        self._invite = True
        self._refresh_setup_hint()
        self.show_mode("dictation")
        self.refresh()

    def _press(self):
        """The large button: record, or stop and copy. While the last one is
        on its way it is no button, so that a double click on stop does not
        start another recording."""
        if self.controller.state != "busy":
            self._capture()

    def _stop_transcription(self):
        self.controller.stop_transcription()
        self.refresh()

    def _capture(self):
        app = self.controller
        if app.state == "recording":
            # Clicking Stop puts this window in front of the original target.
            app.paste_override["dictation"] = False
            app.stop()
        elif not app.recording:
            if not self.conf.transcribe_ready():
                self._open_setup("api")
                return
            app.paste_override["dictation"] = False
            app.start()
            if app.state != "recording":
                app.paste_override.pop("dictation", None)
        self.refresh()

    def _ask(self):
        app = self.controller
        if app.ask_state == "recording":
            app.paste_override["ask"] = False
            app.stop_ask()
        elif app.ask_state == "idle" and not app.recording:
            if not self.conf.transcribe_ready():
                self._open_setup("api")
                return
            if not self._assistant_available():
                self._open_setup("assistant")
                return
            app.paste_override["ask"] = False
            app.start_ask()
            if app.ask_state != "recording":
                app.paste_override.pop("ask", None)
        self.refresh()

    def _pause(self):
        self.controller._toggle_pause()
        self.refresh()

    def _cancel_capture(self):
        if self.controller.state == "recording":
            self.controller._cancel()
        self.refresh()

    def _start_over(self):
        if self.controller.state == "recording":
            self.controller._start_over()
        self.refresh()

    def _cancel_ask(self):
        self.controller.cancel_ask()
        self.refresh()

    def _meeting(self):
        if not audio.sound().meetings:
            return
        if not self.conf.transcribe_ready() and self.controller.meeting_state == "idle":
            self._open_setup("api")
        else:
            self.controller._toggle_meeting()
        self.refresh()

    def _cancel_meeting(self):
        self.controller.cancel_meeting()
        self.refresh()

    def _restore_meeting(self):
        self.controller.restore_meeting()
        self.refresh()
