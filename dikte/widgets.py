"""Small building blocks shared by the home window and Settings.

Glyphs are drawn here rather than taken from the desktop's icon theme, which
differs on every system and is missing entirely on Windows and macOS. Every
colour comes from the active theme (theme.palette), so the same code serves
Nord, Dracula, Classic dark and Classic light.
"""

import datetime
import html
import re
import sys
from typing import ClassVar

from PyQt6 import sip
from PyQt6.QtCore import QEvent, QObject, QPoint, QPointF, QRect, QRectF, QSize, QSizeF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import (QAction, QColor, QFont, QFontMetrics, QIcon, QKeySequence, QPainter, QPainterPath,
                         QLinearGradient, QPalette, QPen, QPixmap, QSyntaxHighlighter, QTextOption, QValidator)
from PyQt6.QtWidgets import (
    QBoxLayout, QFormLayout, QFrame, QGridLayout, QHBoxLayout, QLabel, QLayout, QLineEdit, QMenu, QPlainTextEdit,
    QPushButton, QScrollArea, QTextEdit,
    QSizePolicy, QSpinBox, QSplitter, QSplitterHandle, QStyle, QStyledItemDelegate, QStyleOptionComboBox, QStylePainter,
    QToolButton, QVBoxLayout, QWidget, QWidgetItem,
)

from . import i18n, theme
from .i18n import t

# Item data roles the row delegate reads. The display text stays on the item
# as well, for accessibility and for anything that reads item.text().
META_ROLE = Qt.ItemDataRole.UserRole + 11
BODY_ROLE = Qt.ItemDataRole.UserRole + 12
KIND_ROLE = Qt.ItemDataRole.UserRole + 13
# A letter drawn in the badge instead of the KIND_ROLE glyph (a profile's
# initial), and a check mark at the row's right end (the profile in use).
LETTER_ROLE = Qt.ItemDataRole.UserRole + 14
CHECK_ROLE = Qt.ItemDataRole.UserRole + 15
# A word in a pill at the right end of an inline row.
TAG_ROLE = Qt.ItemDataRole.UserRole + 16
# The word over the first row of a group ("Today"), and whether a row is the
# last one of its group, which has no line under it.
DAY_ROLE = Qt.ItemDataRole.UserRole + 17
LAST_ROLE = Qt.ItemDataRole.UserRole + 18

# ---- the layout system ------------------------------------------------------
# One set of measures for every window, so a card, a page and a form start
# their text at the same place wherever they appear.

# The widest a home tab grows; the tab bar above it is capped the same.
PAGE_MAX = 1180
# The longest line of running text (a transcript, minutes, an answer).
READING_MAX = 760
# The inside of every card: its heading, its body text and its buttons all
# start this far from the card's edge.
CARD_PAD = 16
# What a read-only text box inside a card takes before its first letter (its
# focus border and padding). The card's own margin is reduced by it, so the
# letters still start at CARD_PAD.
EDITOR_INSET = 8
# Every field of a form ends at the right edge of its box, and a button after
# it shares that width. Only a number box is shorter, clearly so, and all of
# them alike.
NUMBER_WIDTH = 170
# A form's label column: as wide as the longest label up to this, wrapping
# past it, worked out once for all pages of Settings.
LABEL_MAX = 134
# Between the parts of a meta line ("Today 10:44 · 18 s · Team chat").
META_SEP = "  ·  "
# The home tabs' spacing scale, so every row of controls breathes the same:
# between chips, between buttons, and between a row of chips or lines and
# the buttons under it.
CHIP_GAP = 8
BUTTON_GAP = 10
GROUP_GAP = 14
# A page's primary action is never narrower than this.
PRIMARY_MIN = 140
# How wide the vertical scroll bar is (theme: QScrollBar:vertical).
SCROLL_BAR = 14
# How much accent a row's tag has while its row is the selected one.
PICKED_TAG = 0.36
# The margin inside every dialog.
DIALOG_PAD = 20


def roomy(*buttons):
    """Give buttons the home tabs' horizontal padding (theme: roomy)."""
    for button in buttons:
        button.setProperty("roomy", True)
        button.style().unpolish(button)
        button.style().polish(button)


def set_role(widget, name):
    """Give `widget` another object name, and with it another look."""
    if widget.objectName() != name:
        widget.setObjectName(name)
        widget.style().unpolish(widget)
        widget.style().polish(widget)


def without_code(text):
    """An error the way a person reads it: without the status code a service
    answered with, which the tooltip keeps."""
    return re.sub(r"\s*\(HTTP \d{3}\)", "", text or "").strip()


def account_problem(text):
    """What stands between the user and a service that answered `text`:
    "credit", "key", or "" for anything that trying again may solve. Read off
    the status code every such message carries (api.explain)."""
    found = re.search(r"\(HTTP (401|402|403)\)", text or "")
    return "" if not found else "credit" if found.group(1) == "402" else "key"


def lower_first(text):
    """`text` to go on a sentence with, its first letter small, the Turkish
    dotted and dotless i kept apart."""
    turkish = {"I": "\u0131", "\u0130": "i"} if i18n.language() == "tr" else {}
    return turkish.get(text[:1], text[:1].lower()) + text[1:]


def _folded(text):
    """`text` for a search that does not care about case, and for each letter
    of it where that letter came from. The four Turkish i's count as one:
    str.casefold() gives İ a dot of its own and never meets ı and I, so
    "istanbul" would not find "İstanbul"."""
    letters, places = [], []
    for place, letter in enumerate(text):
        small = "i" if letter in "Iİı" else letter.casefold()
        letters.append(small)
        places += [place] * len(small)
    return "".join(letters), places


def found(needle, text):
    """Where `needle` stands in `text`, case aside: (start, end) pairs."""
    wanted, (inside, places) = _folded(needle.strip())[0], _folded(text)
    spans, at = [], inside.find(wanted) if wanted else -1
    while at >= 0:
        spans.append((places[at], places[at + len(wanted) - 1] + 1))
        at = inside.find(wanted, at + len(wanted))
    return spans


def first_sentence(text):
    """The first sentence of `text`: a full stop inside a model's name or a
    number does not end one."""
    return re.split(r"(?<=[.!?])\s+", (text or "").strip(), maxsplit=1)[0]


def clock(seconds):
    """How long something has been running, the way every window and the
    indicator write it: "0:12", "12:34", "1:02:03"."""
    minutes, seconds = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return (f"{hours}:{minutes:02d}:{seconds:02d}" if hours
            else f"{minutes}:{seconds:02d}")


def tabular(font):
    """`font` with figures of one width, so a running clock stands still."""
    if hasattr(font, "setFeature"):  # Qt 6.7
        font.setFeature(QFont.Tag("tnum"), 1)
    return font


# How a model's id is written where it is only read: the words that are not
# simply capitalised, and the aliases that leave their maker out.
_MODEL_WORDS = {"gpt": "GPT", "mai": "MAI", "oss": "OSS", "openai": "OpenAI", "deepseek": "DeepSeek"}
_MODEL_ALIASES = {"sonnet": "Claude Sonnet", "opus": "Claude Opus", "haiku": "Claude Haiku",
                  "fable": "Claude Fable"}


def model_label(model):
    """A hosted model's id as people call the model, without its maker:
    "google/gemini-3.5-flash-lite" is "Gemini 3.5 Flash Lite",
    "openai/whisper-1" is "Whisper 1". Words somebody wrote as words ("Codex's
    own default") stay as they are."""
    name = (model or "").strip()
    if " " in name:
        return name
    name = name.replace("\\", "/").rsplit("/", 1)[-1]
    if name.lower() in _MODEL_ALIASES:
        return _MODEL_ALIASES[name.lower()]
    words = [word if re.fullmatch(r"v\d+", word) else
             word.upper() if re.fullmatch(r"\d+b", word) else
             _MODEL_WORDS.get(word.lower(), word[:1].upper() + word[1:])
             for word in name.split("-") if word]
    # A GPT's number is part of its name: "GPT-4o Transcribe".
    return re.sub(r"\bGPT (?=\d)", "GPT-", " ".join(words))


def meta_line(*parts):
    """The parts of a meta line that say something, joined the one way every
    list, card and reader joins them."""
    return META_SEP.join(str(part).strip() for part in parts if part and str(part).strip())


def colors_for(widget):
    """The palette of the theme the widget's window was given."""
    name = None
    while widget is not None and not name:
        name = widget.property("dikte_theme")
        widget = widget.parentWidget()
    return theme.palette(name or theme.DEFAULT)


# ---- glyphs ----------------------------------------------------------------

def _draw(painter, name, color):
    """Draw glyph `name` on a 24 x 24 grid."""
    pen = QPen(QColor(color), 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
               Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    p = painter
    if name == "general":
        for y, knob in ((6, 15), (12, 8), (18, 13)):
            p.drawLine(QPointF(4, y), QPointF(20, y))
            p.setBrush(QColor(color))
            p.drawEllipse(QPointF(knob, y), 2.2, 2.2)
            p.setBrush(Qt.BrushStyle.NoBrush)
    elif name == "display":
        p.drawRoundedRect(QRectF(3, 4, 18, 12), 2, 2)
        p.drawLine(QPointF(12, 16), QPointF(12, 20))
        p.drawLine(QPointF(8, 20), QPointF(16, 20))
    elif name == "key":
        p.drawEllipse(QPointF(8, 12), 4, 4)
        p.drawLine(QPointF(12, 12), QPointF(21, 12))
        p.drawLine(QPointF(17, 12), QPointF(17, 15.5))
        p.drawLine(QPointF(20, 12), QPointF(20, 15))
    elif name == "shield":
        path = QPainterPath(QPointF(12, 3))
        path.lineTo(19.5, 6)
        path.lineTo(19.5, 11.5)
        path.quadTo(19.5, 18, 12, 21)
        path.quadTo(4.5, 18, 4.5, 11.5)
        path.lineTo(4.5, 6)
        path.closeSubpath()
        p.drawPath(path)
    elif name == "edit":
        path = QPainterPath(QPointF(5, 19))
        path.lineTo(5.6, 15.4)
        path.lineTo(15.5, 5.5)
        path.lineTo(18.5, 8.5)
        path.lineTo(8.6, 18.4)
        path.closeSubpath()
        p.drawPath(path)
        p.drawLine(QPointF(13.5, 7.5), QPointF(16.5, 10.5))
    elif name == "profile":
        p.drawEllipse(QPointF(12, 8.5), 3.6, 3.6)
        p.drawArc(QRectF(5, 14, 14, 12), 0, 180 * 16)
    elif name == "sparkle":
        path = QPainterPath(QPointF(12, 3))
        path.quadTo(13.2, 10.8, 21, 12)
        path.quadTo(13.2, 13.2, 12, 21)
        path.quadTo(10.8, 13.2, 3, 12)
        path.quadTo(10.8, 10.8, 12, 3)
        p.setBrush(QColor(color))
        p.drawPath(path)
    elif name == "meeting":
        p.drawEllipse(QPointF(8.5, 8.5), 3, 3)
        p.drawEllipse(QPointF(16, 9.5), 2.6, 2.6)
        p.drawArc(QRectF(2.5, 14, 12, 10), 0, 180 * 16)
        p.drawArc(QRectF(11.5, 15, 10, 8), 20 * 16, 160 * 16)
    elif name == "keyboard":
        p.drawRoundedRect(QRectF(2.5, 6, 19, 12), 2, 2)
        p.setBrush(QColor(color))
        for x in (6.5, 10, 13.5, 17):
            p.drawEllipse(QPointF(x, 10), 0.8, 0.8)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawLine(QPointF(8, 14.2), QPointF(16, 14.2))
    elif name == "mic":
        p.drawRoundedRect(QRectF(9, 3, 6, 11), 3, 3)
        p.drawArc(QRectF(5.5, 6.5, 13, 11), 200 * 16, 140 * 16)
        p.drawLine(QPointF(12, 17.5), QPointF(12, 21))
    elif name == "globe":
        p.drawEllipse(QPointF(12, 12), 8.5, 8.5)
        p.drawEllipse(QPointF(12, 12), 3.8, 8.5)
        p.drawLine(QPointF(3.5, 12), QPointF(20.5, 12))
    elif name in ("failed", "close"):
        if name == "failed":
            p.drawEllipse(QPointF(12, 12), 8.5, 8.5)
            a, b = 8.6, 15.4
        else:
            a, b = 7, 17
        p.drawLine(QPointF(a, a), QPointF(b, b))
        p.drawLine(QPointF(b, a), QPointF(a, b))
    elif name == "pause":
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(color))
        p.drawRoundedRect(QRectF(7, 5.5, 3.4, 13), 1.2, 1.2)
        p.drawRoundedRect(QRectF(13.6, 5.5, 3.4, 13), 1.2, 1.2)
    elif name == "play":
        path = QPainterPath(QPointF(8, 5.5))
        path.lineTo(18.5, 12)
        path.lineTo(8, 18.5)
        path.closeSubpath()
        p.setBrush(QColor(color))
        p.drawPath(path)
    elif name == "stopped":
        p.setBrush(QColor(color))
        p.drawRoundedRect(QRectF(7.5, 7.5, 9, 9), 1.2, 1.2)
    elif name == "trash":
        p.drawLine(QPointF(4.5, 7), QPointF(19.5, 7))
        p.drawLine(QPointF(9.5, 7), QPointF(10.2, 4.2))
        p.drawLine(QPointF(10.2, 4.2), QPointF(13.8, 4.2))
        p.drawLine(QPointF(13.8, 4.2), QPointF(14.5, 7))
        path = QPainterPath(QPointF(6.5, 7))
        path.lineTo(7.6, 19.5)
        path.lineTo(16.4, 19.5)
        path.lineTo(17.5, 7)
        p.drawPath(path)
    elif name == "history":
        p.drawEllipse(QPointF(12, 12), 8.5, 8.5)
        p.drawLine(QPointF(12, 7), QPointF(12, 12))
        p.drawLine(QPointF(12, 12), QPointF(15.5, 14))
    elif name == "search":
        p.drawEllipse(QPointF(10.5, 10.5), 6, 6)
        p.drawLine(QPointF(15, 15), QPointF(20, 20))
    elif name == "more":
        p.setBrush(QColor(color))
        p.setPen(Qt.PenStyle.NoPen)
        for x in (6, 12, 18):
            p.drawEllipse(QPointF(x, 12), 1.8, 1.8)
    elif name == "info":
        p.drawEllipse(QPointF(12, 12), 8.5, 8.5)
        p.drawLine(QPointF(12, 11), QPointF(12, 16.5))
        p.setBrush(QColor(color))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QPointF(12, 7.6), 1.2, 1.2)
    elif name == "doc":
        path = QPainterPath(QPointF(6, 3.5))
        path.lineTo(14, 3.5)
        path.lineTo(18.5, 8)
        path.lineTo(18.5, 20.5)
        path.lineTo(6, 20.5)
        path.closeSubpath()
        p.drawPath(path)
        for y in (11, 14.5, 18):
            p.drawLine(QPointF(9, y), QPointF(15.5, y))
    elif name == "audio":
        # A sound's outline, louder in the middle.
        for x, half in ((4, 2), (8, 5.5), (12, 8.5), (16, 4.5), (20, 2)):
            p.drawLine(QPointF(x, 12 - half), QPointF(x, 12 + half))
    elif name == "folder":
        path = QPainterPath(QPointF(3.5, 19))
        path.lineTo(3.5, 5.5)
        path.lineTo(9.5, 5.5)
        path.lineTo(11.5, 8)
        path.lineTo(20.5, 8)
        path.lineTo(20.5, 19)
        path.closeSubpath()
        p.drawPath(path)
    elif name == "pick":
        p.drawEllipse(QPointF(12, 12), 6.5, 6.5)
        for a, b in (((12, 2.5), (12, 6)), ((12, 18), (12, 21.5)),
                     ((2.5, 12), (6, 12)), ((18, 12), (21.5, 12))):
            p.drawLine(QPointF(*a), QPointF(*b))
        p.setBrush(QColor(color))
        p.drawEllipse(QPointF(12, 12), 1.4, 1.4)
    elif name == "chip":
        # A processor: what "on this computer" runs on.
        p.drawRoundedRect(QRectF(6.5, 6.5, 11, 11), 2, 2)
        p.drawRoundedRect(QRectF(9.5, 9.5, 5, 5), 1, 1)
        for at in (9.5, 14.5):
            p.drawLine(QPointF(at, 3), QPointF(at, 6.5))
            p.drawLine(QPointF(at, 17.5), QPointF(at, 21))
            p.drawLine(QPointF(3, at), QPointF(6.5, at))
            p.drawLine(QPointF(17.5, at), QPointF(21, at))
    elif name == "chevron":
        p.drawPolyline(QPointF(9.5, 6), QPointF(15.5, 12), QPointF(9.5, 18))
    elif name in ("fold", "unfold"):
        # A disclosure's arrow, closed and open, from the left edge of its
        # box so that it starts where the labels around it do.
        points = ((3, 3), (13, 12), (3, 21)) if name == "fold" else ((2, 8), (9, 16), (16, 8))
        p.setPen(QPen(QColor(color), 3.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                      Qt.PenJoinStyle.RoundJoin))
        p.drawPolyline(*(QPointF(*point) for point in points))
    elif name == "check":
        p.drawPolyline(QPointF(5, 12.5), QPointF(10, 17.5), QPointF(19, 7))
    elif name == "copy":
        p.drawRoundedRect(QRectF(8.5, 8.5, 11.5, 12), 2, 2)
        path = QPainterPath(QPointF(15.5, 8.5))
        path.lineTo(15.5, 5.5)
        path.quadTo(15.5, 4, 14, 4)
        path.lineTo(5.5, 4)
        path.quadTo(4, 4, 4, 5.5)
        path.lineTo(4, 15)
        path.quadTo(4, 16.5, 5.5, 16.5)
        path.lineTo(8.5, 16.5)
        p.drawPath(path)
    elif name == "retry":
        p.drawArc(QRectF(4.5, 4.5, 15, 15), 60 * 16, 280 * 16)
        path = QPainterPath(QPointF(16.2, 2.8))
        path.lineTo(16.2, 6.8)
        path.lineTo(12.2, 6.8)
        p.drawPath(path)
    elif name == "plus":
        p.drawLine(QPointF(12, 5), QPointF(12, 19))
        p.drawLine(QPointF(5, 12), QPointF(19, 12))
    elif name == "warning":
        path = QPainterPath(QPointF(12, 3.5))
        path.lineTo(21, 19.5)
        path.lineTo(3, 19.5)
        path.closeSubpath()
        p.drawPath(path)
        p.drawLine(QPointF(12, 9.5), QPointF(12, 14))
        p.setBrush(QColor(color))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QPointF(12, 16.8), 1.1, 1.1)


def glyph_pixmap(name, color, size=20, ratio=2.0, dot=None, aside=False):
    """Glyph `name` as a pixmap; `dot` adds a small filled circle of that
    colour in the top right corner. With `aside` the pixmap is wider than the
    glyph and the dot sits beside it rather than on it (an unsaved page in the
    sidebar), so it never covers a stroke; every icon of a list drawn this way
    has the same width, dot or not, and their labels stay in line."""
    width = size + round(size * 0.45) if aside else size
    pixmap = QPixmap(int(width * ratio), int(size * ratio))
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.scale(size / 24, size / 24)
    _draw(painter, name, color)
    if dot:
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(dot))
        if aside:
            painter.drawEllipse(QPointF(24 * width / size - 4.5, 5), 3.2, 3.2)
        else:
            painter.drawEllipse(QPointF(20.5, 3.5), 3.5, 3.5)
    painter.end()
    return pixmap


def glyph(name, color, size=20, dot=None, aside=False, selected=None):
    """Glyph `name` as an icon. In a selected list row it is drawn in
    `selected` (by default the same colour), never in the tint Qt mixes from
    the desktop's own highlight."""
    icon = QIcon()
    for ratio in (1.0, 2.0, 3.0):
        icon.addPixmap(glyph_pixmap(name, color, size, ratio, dot, aside))
        icon.addPixmap(glyph_pixmap(name, selected or color, size, ratio, dot, aside),
                       QIcon.Mode.Selected)
    return icon


def letter_pixmap(letter, color, size=16, ratio=2.0, font=None):
    """A single letter drawn like a glyph: a profile's initial in its badge."""
    pixmap = QPixmap(int(size * ratio), int(size * ratio))
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    face = QFont(font) if font is not None else QFont()
    face.setBold(True)
    face.setPixelSize(round(size * 0.82))
    painter.setFont(face)
    painter.setPen(QColor(color))
    painter.drawText(QRectF(0, 0, size, size), Qt.AlignmentFlag.AlignCenter, letter[:1].upper())
    painter.end()
    return pixmap


def mix(a, b, amount):
    """Colour `a` moved `amount` of the way towards `b`, as #RRGGBB."""
    a, b = QColor(a), QColor(b)
    return QColor(round(a.red() + (b.red() - a.red()) * amount),
                  round(a.green() + (b.green() - a.green()) * amount),
                  round(a.blue() + (b.blue() - a.blue()) * amount)).name()


# ---- small widgets ----------------------------------------------------------

class GlyphLabel(QLabel):
    """A glyph in a label, recoloured whenever the theme changes."""

    def __init__(self, name, role="muted", size=18, parent=None):
        super().__init__(parent)
        self.name, self.role, self.size_ = name, role, size
        self.setFixedSize(size + 2, size + 2)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.restyle()

    def set_glyph(self, name, role):
        if (name, role) != (self.name, self.role):
            self.name, self.role = name, role
            self.restyle()

    def restyle(self):
        self.setPixmap(glyph_pixmap(self.name, colors_for(self)[self.role], self.size_))

    def showEvent(self, event):
        self.restyle()
        super().showEvent(event)


def plain_tip(text):
    """`text` for a tooltip, shown as it is typed. Qt draws a tooltip that
    looks like markup as markup, and a file name, a program's title or a
    server's answer can look like it, down to a picture it would go and fetch.
    Text without a tag in it is left alone."""
    text = str(text or "")
    if "<" not in text:
        return text
    return ("<qt><div style='white-space:pre-wrap'>" + html.escape(text)
            + "</div></qt>")


class GlyphButton(QToolButton):
    """An icon-only tool button whose glyph follows the theme. The words are
    its tooltip and its accessible name."""

    def __init__(self, name, text, role="text", parent=None):
        super().__init__(parent)
        self.name, self.role = name, role
        self.setObjectName("tool")
        self.setToolTip(plain_tip(text))
        self.setAccessibleName(text)
        self.setIconSize(QSize(16, 16))
        self.restyle()

    def restyle(self):
        self.setIcon(glyph(self.name, colors_for(self)[self.role], self.iconSize().height()))

    def showEvent(self, event):
        self.restyle()
        super().showEvent(event)


class GlyphAction(QPushButton):
    """A button with a glyph before its word, the two centred as one: a tool
    button keeps them at its left end instead."""

    def __init__(self, name, text, tooltip="", role="text", parent=None):
        super().__init__(text, parent)
        self.name, self.role = name, role
        self.setAutoDefault(False)
        self.setToolTip(plain_tip(tooltip))
        self.setAccessibleName(tooltip or text)
        self.setIconSize(QSize(16, 16))
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.restyle()

    def restyle(self):
        colors = colors_for(self)
        icon = glyph(self.name, colors[self.role], 16)
        for ratio in (1.0, 2.0, 3.0):
            icon.addPixmap(glyph_pixmap(self.name, colors["disabled_text"], 16, ratio),
                           QIcon.Mode.Disabled)
        self.setIcon(icon)

    def showEvent(self, event):
        self.restyle()
        super().showEvent(event)


class FieldAction(QAction):
    """A glyph at the end of a line edit, or at its start with `leading`, that
    follows the theme. With a callback it is a button."""

    def __init__(self, field, name, text="", callback=None, leading=False):
        super().__init__(field)
        self.field, self.name = field, name
        self.setText(text)
        self.setToolTip(text)
        if callback is not None:
            self.triggered.connect(lambda *_: callback())
        self.restyle()
        field.addAction(self, QLineEdit.ActionPosition.LeadingPosition if leading
                        else QLineEdit.ActionPosition.TrailingPosition)

    def restyle(self):
        self.setIcon(glyph(self.name, colors_for(self.field)["muted"], 16))


def clearable(field, text):
    """A cross in a search field, there while the field has something in it."""
    cross = FieldAction(field, "close", text, field.clear)
    field.textChanged.connect(lambda words: cross.setVisible(bool(words)))
    cross.setVisible(bool(field.text()))
    return cross


class Menu(QMenu):
    """A menu with round corners. With a `button` it opens a little under it,
    or over it where there is no room, and ends where the button does. More
    buttons can share it (`buttons`): it opens at the one that is pressed."""

    GAP = 4

    def __init__(self, parent=None, button=None):
        super().__init__(parent)
        self.buttons = [button] if button is not None else []
        self.setProperty("round", True)
        # A frame and a shadow of the system's own would be square.
        self.setWindowFlags(self.windowFlags() | Qt.WindowType.FramelessWindowHint
                            | Qt.WindowType.NoDropShadowWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

    def _button(self):
        return next((each for each in self.buttons if each.isDown()), self.buttons[0])

    def spot(self):
        """Where it stands under its button, on a screen with room for it."""
        button = self._button()
        return button.mapToGlobal(QPoint(button.width() - self.width(),
                                         button.height() + self.GAP))

    def place(self):
        """Move to its place at the button, once it has its size."""
        if not self.buttons:
            return
        spot, button = self.spot(), self._button()
        room = button.screen().availableGeometry()
        spot.setX(max(room.left(), min(spot.x(), room.right() + 1 - self.width())))
        over = spot.y() - 2 * self.GAP - button.height() - self.height()
        if spot.y() + self.height() > room.bottom() + 1 and over >= room.top():
            spot.setY(over)
        self.move(spot)

    def showEvent(self, event):
        self.place()
        super().showEvent(event)


class InfoIcon(GlyphButton):
    """An (i) beside a control with the explanation in its tooltip. It takes
    the keyboard focus like any button: hovering shows the text, and so do a
    click, Enter and Space; Escape puts it away. `topic` names what it
    explains, for a screen reader ("More about Cleanup instructions")."""

    def __init__(self, tooltip, parent=None, topic=""):
        super().__init__("info", tooltip, "muted", parent)
        self.setObjectName("info")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.WhatsThisCursor)
        self.setAutoRaise(True)
        self.topic = topic
        self.set_text(tooltip)
        self.clicked.connect(self.reveal)

    def set_text(self, tooltip):
        self.setToolTip(plain_tip(tooltip))
        self.setAccessibleName(t("More about {topic}", topic=self.topic) if self.topic
                               else t("More information"))
        self.setAccessibleDescription(tooltip)

    def reveal(self):
        from PyQt6.QtWidgets import QToolTip
        QToolTip.showText(self.mapToGlobal(self.rect().bottomLeft()), self.toolTip(), self)

    def keyPressEvent(self, event):
        from PyQt6.QtWidgets import QToolTip
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.reveal()
            return
        if event.key() == Qt.Key.Key_Escape and QToolTip.isVisible():
            QToolTip.hideText()
            return
        super().keyPressEvent(event)


class Dot(QWidget):
    """A filled circle in the colour of what goes on: this is live."""

    def __init__(self, role="rec", size=12, parent=None):
        super().__init__(parent)
        self.role = role
        self.setFixedSize(size, size)

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(colors_for(self)[self.role]))
        painter.drawEllipse(QRectF(self.rect()))
        painter.end()


class Badge(QLabel):
    """An icon in a small tinted circle, for icon tiles and list rows."""

    def __init__(self, name, role="accent", size=36, parent=None, strength=0.22):
        super().__init__(parent)
        self.name, self.role = name, role
        self.strength = strength
        self.setFixedSize(size, size)
        self.setObjectName("badge")
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.restyle()

    def restyle(self):
        colors = colors_for(self)
        tone = {"danger": colors["danger"], "warning": colors["warn"]}.get(
            self.role, colors["accent"])
        self.setStyleSheet(
            f"QLabel#badge {{ background: {mix(colors['surface'], tone, self.strength)}; "
            f"border-radius: {self.width() // 2}px; }}")
        self.setPixmap(glyph_pixmap(self.name, tone, round(self.width() * 0.5)))

    def showEvent(self, event):
        self.restyle()
        super().showEvent(event)


# What a theme change has to draw again: they take their colours from the
# palette as they are made.
PAINTED = (GlyphLabel, GlyphButton, GlyphAction, FieldAction, Badge)


def stand_high(column, on):
    """With `on`, the height that what stands between the first and the last
    stretch of `column` leaves goes round it so that it is a little above the
    middle, where the eye takes the middle to be."""
    column.setStretch(0, 2 if on else 0)
    column.setStretch(column.count() - 1, 3 if on else 0)


class Middle(QHBoxLayout):
    """One widget across the width, or in the middle of it once capped."""

    def __init__(self, widget):
        super().__init__()
        self.setContentsMargins(0, 0, 0, 0)
        self.setSpacing(0)
        self.addStretch(0)
        self.addWidget(widget, 1000)
        self.addStretch(0)
        self.widget_ = widget

    def cap(self, width=0):
        self.widget_.setMaximumWidth(width or 16777215)
        self.setStretch(0, int(bool(width)))
        self.setStretch(2, int(bool(width)))


# The room over and under what stands alone in a card: next to the card's own
# edges anything further from the middle looks misplaced.
IN_CARD = 4, 5


class EmptyState(QFrame):
    """What a list says while it has nothing in it: a glyph, one line and, if
    something can be done about it, a button, in the middle of the card the
    list would fill. On a wide page the card stays small and stands a little
    above the middle: a full size one would be a frame around one line.
    `framed` False leaves the card out, for one that stands in a card already
    or on the bare page. `other` is a second button before the first, hidden
    until something shows it."""

    # The width from which the card stops filling its place, and its size then.
    FILLS, CARD = 760, QSize(720, 400)

    def __init__(self, name, text="", action="", callback=None, parent=None, framed=True):
        super().__init__(parent)
        holder = self
        self.card = None
        if framed:
            holder = self.card = QFrame()
            holder.setObjectName("card")
            self._rows = QVBoxLayout(self)
            self._rows.setContentsMargins(0, 0, 0, 0)
            self._rows.setSpacing(0)
            self._rows.addStretch(0)
            self._middle = Middle(holder)
            self._rows.addLayout(self._middle, 1000)
            self._rows.addStretch(0)
        column = QVBoxLayout(holder)
        pad = CARD_PAD if framed else 0
        column.setContentsMargins(pad, pad, pad, pad)
        column.setSpacing(GROUP_GAP)
        column.addStretch(IN_CARD[0])
        self.badge = Badge(name, "accent", 44)
        column.addWidget(self.badge, 0, Qt.AlignmentFlag.AlignHCenter)
        self.label = QLabel(text)
        self.label.setTextFormat(Qt.TextFormat.PlainText)
        self.label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.label.setWordWrap(True)
        column.addWidget(self.label)
        self.button = QPushButton(action)
        self.other = QPushButton()
        buttons = self.buttons = QHBoxLayout()
        buttons.setSpacing(BUTTON_GAP)
        buttons.addStretch(1)
        for button in (self.button, self.other):
            button.setAutoDefault(False)
            button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            buttons.addWidget(button)
        buttons.addStretch(1)
        roomy(self.button, self.other)
        if callback is not None:
            self.button.clicked.connect(callback)
        column.addLayout(buttons)
        column.addStretch(IN_CARD[1])
        self.button.setVisible(bool(action))
        self.other.hide()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.card is not None:
            small = event.size().width() > self.FILLS
            self._middle.cap(self.CARD.width() if small else 0)
            self.card.setMaximumHeight(self.CARD.height() if small else 16777215)
            stand_high(self._rows, small)

    def add_action(self, button):
        """A small button after the others, inside the centred row."""
        self.buttons.insertWidget(self.buttons.count() - 1, button)

    def say(self, text, action=False, glyph=""):
        self.label.setText(text)
        self.button.setVisible(action)
        if glyph and glyph != self.badge.name:
            self.badge.name = glyph
            self.badge.restyle()


class ElidedCombo(QObject):
    """Ends the text of a closed combo box in an ellipsis when it is longer
    than the box. Under a stylesheet Qt cuts it at the edge instead, in the
    middle of a letter. The list that drops down shows every entry whole.
    A text made of parts (meta_line) loses whole parts from its end first, so
    what is left reads as it should. A box that can be typed in shows the
    start of its text instead of its end while nobody types in it."""

    def __init__(self, box):
        super().__init__(box)
        self.box = box
        box.installEventFilter(self)

    @staticmethod
    def fitted(text, metrics, room):
        """As much of `text` as `room` holds."""
        parts = text.split(META_SEP)
        while len(parts) > 1 and metrics.horizontalAdvance(META_SEP.join(parts)) > room:
            parts.pop()
        return metrics.elidedText(META_SEP.join(parts), Qt.TextElideMode.ElideRight, room)

    def eventFilter(self, watched, event):
        if watched is not self.box:
            return False
        if watched.isEditable():
            if event.type() in (QEvent.Type.Resize, QEvent.Type.Show, QEvent.Type.FocusOut):
                watched.lineEdit().setCursorPosition(0)
            return False
        if event.type() != QEvent.Type.Paint:
            return False
        option = QStyleOptionComboBox()
        watched.initStyleOption(option)
        style = watched.style()
        room = style.subControlRect(QStyle.ComplexControl.CC_ComboBox, option,
                                    QStyle.SubControl.SC_ComboBoxEditField, watched).width()
        shown = self.fitted(option.currentText, option.fontMetrics, room - 6)
        if shown == option.currentText:
            return False
        option.currentText = shown
        painter = QStylePainter(watched)
        painter.drawComplexControl(QStyle.ComplexControl.CC_ComboBox, option)
        painter.drawControl(QStyle.ControlElement.CE_ComboBoxLabel, option)
        painter.end()
        return True


class ModelNames(QObject):
    """Shows the model in a box that can be typed in by the name people know
    it by ("Gemini 3.5 Flash Lite"), as every other place does. The text of
    the box stays the id that is sent: it comes up as soon as somebody types
    or clicks into the field, stands beside each name in the list, and is
    the first line of the tooltip."""

    MOVING = (Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Home, Qt.Key.Key_End,
              Qt.Key.Key_Backspace, Qt.Key.Key_Delete)
    WIDEST = 520

    class Rows(QStyledItemDelegate):
        """A name, and the id behind it muted at the right end."""

        def initStyleOption(self, option, index):
            super().initStyleOption(option, index)
            option.text = model_label(option.text)

        def paint(self, painter, option, index):
            super().paint(painter, option, index)
            full = index.data() or ""
            name = model_label(full)
            room = (option.rect.width() - 28
                    - option.fontMetrics.horizontalAdvance(name) - GROUP_GAP)
            if name == full or room < 60:
                return
            painter.save()
            painter.setPen(QColor(colors_for(self.parent())["muted"]))
            painter.drawText(option.rect.adjusted(0, 0, -10, 0),
                             Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                             option.fontMetrics.elidedText(
                                 full, Qt.TextElideMode.ElideLeft, room))
            painter.restore()

    def __init__(self, box):
        super().__init__(box)
        self.box, self.typing = box, False
        box.installEventFilter(self)
        box.lineEdit().installEventFilter(self)
        box.view().setItemDelegate(self.Rows(box))
        box.activated.connect(self._picked)
        for changed in (box.model().rowsInserted, box.model().modelReset):
            changed.connect(self._widen)
        self._widen()

    def name(self):
        """The name on show, or "" while the id itself is."""
        text = self.box.currentText().strip()
        label = model_label(text)
        return "" if self.typing or label == text else label

    def _picked(self, *_):
        self.typing = False
        self.box.lineEdit().update()

    def _widen(self, *_):
        """Room in the list for the longest name with its id beside it."""
        metrics, widest = self.box.fontMetrics(), 0
        for row in range(self.box.count()):
            full = self.box.itemText(row)
            widest = max(widest, sum(metrics.horizontalAdvance(words)
                                     for words in {full, model_label(full)}))
        self.box.view().setMinimumWidth(min(self.WIDEST, widest + 72))

    def eventFilter(self, watched, event):
        if sip.isdeleted(self.box):
            return False  # the field goes after the box it is in
        field, kind = self.box.lineEdit(), event.type()
        if kind == QEvent.Type.ToolTip and self.name():
            from PyQt6.QtWidgets import QToolTip
            QToolTip.showText(event.globalPos(), plain_tip("\n".join(
                part for part in (self.box.currentText().strip(), self.box.toolTip()) if part)),
                self.box)
            return True
        if watched is not field:
            return False
        if kind == QEvent.Type.MouseButtonPress or kind == QEvent.Type.KeyPress and (
                event.text().isprintable() and event.text() or event.key() in self.MOVING):
            self.typing = True
            field.update()
        elif kind == QEvent.Type.FocusOut and event.reason() != Qt.FocusReason.PopupFocusReason:
            self.typing = False
            field.update()
        elif kind == QEvent.Type.Paint and self.name():
            self._paint(field)
            return True
        return False

    def _paint(self, field):
        margins = field.textMargins()
        # Two pixels in, where the field's own text starts.
        rect = field.contentsRect().adjusted(margins.left() + 2, 0, -margins.right() - 2, 0)
        painter = QPainter(field)
        painter.setFont(field.font())
        painter.setPen(field.palette().color(
            QPalette.ColorGroup.Normal if field.isEnabled() else QPalette.ColorGroup.Disabled,
            QPalette.ColorRole.Text))
        painter.drawText(rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                         field.fontMetrics().elidedText(self.name(), Qt.TextElideMode.ElideRight,
                                                        rect.width()))
        painter.end()


class Notice(QFrame):
    """A one-line notice strip: an icon in a tinted badge, a short text, and
    the details in the tooltip. `tone` is one of TONES. In a strip narrower
    than STACK_BELOW the buttons go on a line of their own where the text
    would wrap beside them."""

    STACK_BELOW = 480

    # The look and the glyph of each tone.
    TONES: ClassVar[dict] = {"warning": ("notice", "warning"), "danger": ("noticeDanger", "failed"),
                             "info": ("noticeInfo", "info"), "success": ("noticeInfo", "check")}

    def __init__(self, text="", tooltip="", tone="warning", parent=None):
        super().__init__(parent)
        self.tone = tone
        look, sign = self.TONES[tone]
        self.setObjectName(look)
        self.box = QBoxLayout(QBoxLayout.Direction.LeftToRight, self)
        self.box.setContentsMargins(8, 5, 10, 5)
        self.box.setSpacing(8)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.box.addLayout(row, 1)
        # On a strip washed in the same tone, so the circle is a step darker.
        self.badge = Badge(sign, tone, 24, strength=0.34)
        row.addWidget(self.badge, 0, Qt.AlignmentFlag.AlignVCenter)
        self.label = QLabel()
        self.label.setTextFormat(Qt.TextFormat.PlainText)
        self.label.setWordWrap(True)
        row.addWidget(self.label, 1, Qt.AlignmentFlag.AlignVCenter)
        self.actions = QHBoxLayout()
        self.actions.setSpacing(8)
        self.actions.addStretch(0)
        self.box.addLayout(self.actions)
        self.set(text, tooltip)

    def set(self, text, tooltip=""):
        self.label.setText(text)
        self.arrange()
        for part in (self, self.label):
            part.setToolTip(plain_tip(tooltip))
        self.setAccessibleName(text)
        self.setVisible(bool(text))

    def set_tone(self, tone):
        if self.tone == tone:
            return
        self.tone = tone
        look, sign = self.TONES[tone]
        self.badge.name, self.badge.role = sign, tone
        self.badge.restyle()
        set_role(self, look)

    def text(self):
        return self.label.text()

    def add_action(self, button):
        """A button at the right end of the strip."""
        self.actions.addWidget(button, 0, Qt.AlignmentFlag.AlignVCenter)
        button.installEventFilter(self)
        return button

    def eventFilter(self, watched, event):
        if event.type() in (QEvent.Type.ShowToParent, QEvent.Type.HideToParent):
            self.arrange()
        return False

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if event.size().width() != event.oldSize().width():
            QTimer.singleShot(0, self.arrange)

    def stacked(self):
        """Whether the buttons are under the words."""
        return self.box.direction() == QBoxLayout.Direction.TopToBottom

    def arrange(self):
        """The buttons beside the words, or under them."""
        try:
            buttons = [self.actions.itemAt(index).widget()
                       for index in range(1, self.actions.count())]
            shown = [button for button in buttons if not button.isHidden()]
            margins = self.box.contentsMargins()
            room = (self.width() - margins.left() - margins.right() - self.badge.width()
                    - 2 * self.box.spacing()
                    - sum(button.sizeHint().width() + self.actions.spacing() for button in shown))
            words = self.label.fontMetrics().horizontalAdvance(self.label.text())
            under = bool(shown) and self.width() < self.STACK_BELOW and words > room
            if under != self.stacked():
                self.box.setDirection(QBoxLayout.Direction.TopToBottom if under
                                      else QBoxLayout.Direction.LeftToRight)
                self.box.setSpacing(4 if under else 8)
                relayout(self)
        except RuntimeError:
            pass  # the window went while the timer ran


class StatusLine(QWidget):
    """A status under a control: a plain muted line, a notice strip, or both.
    The line can start with a glyph, a tick for something that is in order.

    `text()` is everything it says in full, the details a notice keeps in its
    tooltip included, so a reader of the state (or a test) never has to know
    which half a sentence went to.
    """

    def __init__(self, parent=None, muted=True):
        super().__init__(parent)
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(6)
        self.line = QLabel()
        self.line.setTextFormat(Qt.TextFormat.PlainText)
        self.line.setWordWrap(True)
        if muted:
            self.line.setObjectName("muted")
        self.sign = GlyphLabel("check", "accent", 16)
        said = QHBoxLayout()
        said.setSpacing(5)
        said.addWidget(self.sign)
        said.addWidget(self.line, 1)
        column.addLayout(said)
        self.notice = Notice()
        column.addWidget(self.notice)
        self._full = ""
        self.set()

    def set(self, line="", warning="", detail="", tone="warning", sign=""):
        """`line` as plain text, after the glyph `sign` if there is one;
        `warning` in a notice strip, `detail` in its tooltip."""
        if sign:
            self.sign.set_glyph(sign, "accent")
        self.sign.setVisible(bool(line and sign))
        self.line.setText(line)
        self.line.setVisible(bool(line))
        self.notice.set_tone(tone)
        self.notice.set(warning, detail or warning)
        self._full = "\n".join(part for part in (line, detail or warning) if part)
        self.setVisible(bool(line or warning))

    def setText(self, text):
        self.set(text)

    def warn(self, text, detail=""):
        self.set("", text, detail)

    def text(self):
        return self._full


class FlowLayout(QLayout):
    """Widgets side by side that move on to the next line when the width runs
    out, so a large font or a long translation wraps a row of buttons rather
    than cutting their labels short. `across` is the gap between two on one
    line, where it is not the one between the lines."""

    def __init__(self, parent=None, spacing=6, align_right=False, across=None):
        super().__init__(parent)
        self._items = []
        self._gap = spacing
        self._across = spacing if across is None else across
        # Result actions sit at the right end of their card, in every card.
        self.align_right = align_right
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item):
        self._items.append(item)

    def insertWidget(self, index, widget):
        """As QBoxLayout's, for callers that add a button of their own."""
        self.addChildWidget(widget)
        self._items.insert(max(0, min(index, len(self._items))), QWidgetItem(widget))
        self.invalidate()

    def count(self):
        return len(self._items)

    def itemAt(self, index):
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index):
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self):
        return Qt.Orientation(0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._arrange(QRect(0, 0, width, 0), move=False)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._arrange(rect, move=True)

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        # As wide as the widest button: narrower than that, one would be cut.
        size = QSize()
        for item in self._items:
            if not item.isEmpty():
                size = size.expandedTo(item.sizeHint())
        margins = self.contentsMargins()
        return size + QSize(margins.left() + margins.right(),
                            margins.top() + margins.bottom())

    def _arrange(self, rect, move):
        """Lay the items out in `rect`, or only measure; the height used."""
        margins = self.contentsMargins()
        area = rect.adjusted(margins.left(), margins.top(),
                             -margins.right(), -margins.bottom())
        lines, line, x = [], [], area.x()
        for item in self._items:
            if item.isEmpty():
                continue  # a hidden button takes no room
            size = item.sizeHint()
            if line and x + size.width() > area.right() + 1:
                lines.append(line)
                line, x = [], area.x()
            line.append((item, size))
            x += size.width() + self._across
        if line:
            lines.append(line)
        y = area.y()
        for index, line in enumerate(lines):
            height = max(size.height() for _item, size in line)
            used = sum(size.width() for _item, size in line) + self._across * (len(line) - 1)
            x = area.x() + (max(0, area.width() - used) if self.align_right else 0)
            if move:
                for item, size in line:
                    # On one middle line, whatever their heights.
                    item.setGeometry(QRect(x, y + (height - size.height()) // 2,
                                           size.width(), size.height()))
                    x += size.width() + self._across
            y += height + (self._gap if index < len(lines) - 1 else 0)
        return y - rect.y() + margins.bottom()


# The space above a section's heading. With the 4 px between a page's blocks
# it makes one 24 px gap between every two sections on every page.
SECTION_GAP = 20
# Between the rows of a section's form.
ROW_GAP = 10


def section(title):
    """A titled block of form rows: a bold heading above a framed form.
    Returns the block (to add, show and hide) and its form. Forms nested in
    the block (an Advanced disclosure) are listed on `box.subforms`, so their
    labels can share the block's label column."""
    box = QWidget()
    column = QVBoxLayout(box)
    column.setContentsMargins(0, SECTION_GAP, 0, 0)
    column.setSpacing(6)
    heading = QLabel(title)
    heading.setObjectName("section")
    column.addWidget(heading)
    frame = QFrame()
    frame.setObjectName("sectionbox")
    # Beside a taller neighbour (Columns) the card takes the extra height and
    # its rows stay at the top; elsewhere nothing gives it more than it asks.
    column.addWidget(frame, 1)
    # The rows over a stretch, so that height goes below them rather than
    # into the gaps between them. The form is a widget's own layout, not one
    # nested in the card's: a nested layout is not told when a row in it is
    # shown or hidden, and would go on reporting its old height.
    inside = QVBoxLayout(frame)
    inside.setContentsMargins(CARD_PAD, 12, CARD_PAD, 12)
    inside.setSpacing(0)
    rows = QWidget()
    form = QFormLayout(rows)
    inside.addWidget(rows)
    inside.addStretch(1)
    box.form = form
    box.inside = inside
    box.frame = frame
    box.heading = heading
    box.subforms = []
    form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
    form.setContentsMargins(0, 0, 0, 0)
    form.setVerticalSpacing(ROW_GAP)
    form.setHorizontalSpacing(14)
    return box, form


def subform(box):
    """A form to nest inside `box`'s form (in a disclosure), laid out like it."""
    holder = QWidget()
    form = QFormLayout(holder)
    form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
    form.setContentsMargins(0, 0, 0, 0)
    form.setVerticalSpacing(ROW_GAP)
    form.setHorizontalSpacing(14)
    box.subforms.append(form)
    return holder, form


def available_width(widget):
    """The width `widget` may take, read from the scroll area it sits in.

    A box that chooses its own layout from its own width locks itself in:
    once two columns make the page wider than the window, the page stays that
    wide and the box keeps measuring two columns' worth. The viewport is what
    the window actually has; the page margins around `widget` come off it."""
    parent = widget.parentWidget()
    area = None
    while parent is not None:
        if isinstance(parent, QScrollArea):
            area = parent
            break
        parent = parent.parentWidget()
    if area is None or area.widget() is None:
        return widget.width()
    page = area.widget()
    room = min(area.viewport().width(), page.maximumWidth())
    return room - max(0, page.width() - widget.width())


class SteadyBar(QObject):
    """Keeps the room of a scroll area's vertical bar free while there is no
    bar, so nothing in it changes width when one comes or goes."""

    def __init__(self, area):
        super().__init__(area)
        self.area = area
        # The bar sits in a holder of the area's own, which is what Qt hides.
        area.verticalScrollBar().parentWidget().installEventFilter(self)
        self._sync()

    def _sync(self):
        bar = self.area.verticalScrollBar()
        free = 0 if bar.isVisibleTo(self.area) else SCROLL_BAR
        if self.area.viewportMargins().right() != free:
            self.area.setViewportMargins(0, 0, free, 0)

    def eventFilter(self, _bar, event):
        # The two change in one step: the width inside never does.
        if not sip.isdeleted(self.area) and event.type() in (QEvent.Type.Show, QEvent.Type.Hide,
                            QEvent.Type.ShowToParent, QEvent.Type.HideToParent):
            self._sync()
        return False


class EdgeFades(QObject):
    """A soft edge at the top and the bottom of a scroll area with more to
    scroll to there, so that what the edge cuts reads as going on. `role` is
    the colour the area lies on: the window's own, or a card's."""

    DEPTH = 18

    def __init__(self, area, role="base"):
        super().__init__(area)
        self.area = area
        self.edges = [_Fade(area, top, role) for top in (True, False)]
        bar = area.verticalScrollBar()
        bar.valueChanged.connect(self.sync)
        bar.rangeChanged.connect(self.sync)
        area.viewport().installEventFilter(self)
        self.sync()

    def sync(self, *_):
        view, bar = self.area.viewport().geometry(), self.area.verticalScrollBar()
        for edge in self.edges:
            y = view.top() if edge.top else view.bottom() + 1 - self.DEPTH
            edge.setGeometry(view.left(), y, view.width(), self.DEPTH)
            edge.setVisible(bar.value() > bar.minimum() if edge.top
                            else bar.value() < bar.maximum())
            edge.raise_()

    def reveal(self, rect):
        """Scroll on until `rect`, in the viewport's own coordinates, is clear
        of the edges: a row under one looks switched off."""
        bar, height = self.area.verticalScrollBar(), self.area.viewport().height()
        below = rect.bottom() + 1 - (height - self.DEPTH)
        above = self.DEPTH - rect.top()
        if below > 0 and bar.value() < bar.maximum():
            bar.setValue(bar.value() + below)
        elif above > 0 and bar.value() > bar.minimum():
            bar.setValue(bar.value() - above)

    def eventFilter(self, _viewport, event):
        if event.type() == QEvent.Type.Resize and not sip.isdeleted(self.area):
            self.sync()
        return False


class _Fade(QWidget):
    def __init__(self, area, top, role):
        super().__init__(area)
        self.top, self.role = top, role
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def paintEvent(self, _event):
        solid = QColor(colors_for(self)[self.role])
        clear = QColor(solid)
        clear.setAlpha(0)
        shade = QLinearGradient(0, 0, 0, self.height())
        shade.setColorAt(0, solid if self.top else clear)
        shade.setColorAt(1, clear if self.top else solid)
        painter = QPainter(self)
        painter.fillRect(self.rect(), shade)
        painter.end()


class _Responsive(QWidget):
    """A box that picks its arrangement from the room its scroll area has,
    and again whenever that room changes."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._viewport = None
        self.wide = None

    def _fits(self, width):
        raise NotImplementedError

    def _arrange(self, wide):
        raise NotImplementedError

    def _update(self):
        self._arrange(self._fits(available_width(self)))

    def _watch(self):
        parent = self.parentWidget()
        while parent is not None and not isinstance(parent, QScrollArea):
            parent = parent.parentWidget()
        viewport = parent.viewport() if parent is not None else None
        if viewport is not self._viewport:
            if self._viewport is not None:
                self._viewport.removeEventFilter(self)
            self._viewport = viewport
            if viewport is not None:
                viewport.installEventFilter(self)

    def eventFilter(self, watched, event):
        if watched is self._viewport and event.type() == QEvent.Type.Resize:
            self._update()
        return super().eventFilter(watched, event)

    def showEvent(self, event):
        self._watch()
        self._update()
        super().showEvent(event)

    def resizeEvent(self, event):
        self._watch()
        self._update()
        super().resizeEvent(event)


class Columns(_Responsive):
    """Sections in a two-column grid on a wide page and one column on a
    narrow one.

    `rows` is a list of tuples. A pair `(left, right)` puts two cells side by
    side in one row: their headings and cards start at the same top and both
    cards stretch to the taller one's height, so no column ends ragged. A
    single `(cell,)` spans the whole width. A cell is a widget or a list of
    widgets stacked in it (the ones shown take the cell's height between
    them, for a set of boxes of which one is visible at a time); `order` may
    name the stack or the widgets in it one by one. A widget
    whose "cell_stretch" property is 0 keeps its own height there, so a
    small box stacked under a big one leaves the slack to the big one.

    Two columns only when the room is past `threshold` and both columns fit
    at their minimum width; a longer translation stacks rather than running
    off the edge. Narrow, the cells follow `order` when given, and otherwise
    run down the left cells of each run of pairs and then their right cells,
    so the reading order is the one the page had as two plain columns.
    """

    def __init__(self, rows, threshold=860, spacing=22, order=None, parent=None):
        super().__init__(parent)
        self.threshold = threshold
        self.spacing = spacing
        # Called with True or False whenever the arrangement changes, for a
        # part that wants to be taller beside its neighbour than above it.
        self.on_arrange = None
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        # Sections bring their own gap above them, so rows need only a hair.
        self.grid.setVerticalSpacing(4)
        self._stacks = []
        self.set_rows(rows, order)

    def set_rows(self, rows, order=None):
        """Pair the sections up another way, for a page on which some of them
        come and go."""
        wide, self.wide = self.wide, None
        before, self._stacks = self._stacks, []
        self._stacked = {}
        self.rows = [tuple(self._cell(item) for item in row) for row in rows]
        cells = {id(item): cell for row, wrapped in zip(rows, self.rows)
                 for item, cell in zip(row, wrapped)}
        if order is not None:
            # A section named on its own leaves its stack while the page is
            # one column.
            self.order = [cells.get(id(item), item) for item in order]
        else:
            self.order, lefts, rights = [], [], []
            for row in self.rows + [()]:
                if len(row) == 2:
                    lefts.append(row[0])
                    rights.append(row[1])
                    continue
                self.order += lefts + rights + list(row)
                lefts, rights = [], []
        self._arrange(bool(wide))
        for stack in before:  # their sections have moved on by now
            stack.hide()
            stack.deleteLater()

    def _fill(self, stack):
        """Put a stack's sections in it, those the single column took out too."""
        for widget in self._stacked[stack]:
            stretch = widget.property("cell_stretch")
            stack.layout().addWidget(widget, 1 if stretch is None else int(stretch))

    def _cell(self, item):
        if not isinstance(item, (list, tuple)):
            return item
        # A child from the start: shown without a parent it would be a window.
        cell = QWidget(self)
        column = QVBoxLayout(cell)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(4)
        self._stacks.append(cell)
        self._stacked[cell] = list(item)
        self._fill(cell)
        return cell

    def _fits(self, width):
        def widest(cells):
            # A stack by what goes in it, which the single column may hold.
            parts = [part for cell in cells for part in self._stacked.get(cell, (cell,))]
            return max((part.minimumSizeHint().width() for part in parts
                        if not part.isHidden()), default=0)
        pairs = [row for row in self.rows if len(row) == 2]
        need = widest([row[0] for row in pairs]) + widest([row[1] for row in pairs])
        need = max(need + self.spacing,
                   widest([row[0] for row in self.rows if len(row) == 1]))
        return width >= self.threshold and width >= need

    def _arrange(self, wide):
        if wide == self.wide:
            return
        self.wide = wide
        while self.grid.count():
            self.grid.takeAt(0)
        for stack in self._stacks:
            whole = wide or stack in self.order
            if whole:
                self._fill(stack)
            stack.setVisible(whole)
        if wide:
            for index, row in enumerate(self.rows):
                if len(row) == 2:
                    self.grid.addWidget(row[0], index, 0)
                    self.grid.addWidget(row[1], index, 1)
                else:
                    self.grid.addWidget(row[0], index, 0, 1, 2)
        else:
            for index, cell in enumerate(self.order):
                self.grid.addWidget(cell, index, 0)
        # Equal halves side by side; stacked, the one column takes it all.
        self.grid.setHorizontalSpacing(self.spacing if wide else 0)
        self.grid.setColumnStretch(0, 1)
        self.grid.setColumnStretch(1, 1 if wide else 0)
        if self.on_arrange is not None:
            self.on_arrange(wide)


_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct",
           "Nov", "Dec")


def short_time(stamp, now=None):
    """"2026-11-08 14:32:05" the way a list says it: "14:32" today,
    "Yesterday 14:32", "3 Nov 14:32" this year and "3 Nov 2025 14:32" before
    that. Anything it cannot read is returned as it came."""
    try:
        when = datetime.datetime.fromisoformat(str(stamp).strip())
    except ValueError:
        return str(stamp)
    now = now or datetime.datetime.now()
    clock = when.strftime("%H:%M")
    if when.date() == now.date():
        return clock
    if when.date() == now.date() - datetime.timedelta(days=1):
        return t("Yesterday {time}", time=clock)
    day = t("{day} {month}", day=when.day, month=t(_MONTHS[when.month - 1]))
    return f"{day} {clock}" if when.year == now.year else f"{day} {when.year} {clock}"


def day_name(stamp, now=None):
    """The day of `stamp` as the word over a group of rows: "Today",
    "Yesterday", "3 Nov", and "3 Nov 2025" for another year; "" for one it
    cannot read."""
    try:
        when = datetime.datetime.fromisoformat(str(stamp).strip())
    except ValueError:
        return ""
    now = now or datetime.datetime.now()
    if when.date() == now.date():
        return t("Today")
    if when.date() == now.date() - datetime.timedelta(days=1):
        return t("Yesterday")
    day = t("{day} {month}", day=when.day, month=t(_MONTHS[when.month - 1]))
    return day if when.year == now.year else f"{day} {when.year}"


def day_time(stamp, now=None):
    """As short_time, for a reader that stands on its own: today is said as
    well ("Today 10:44")."""
    try:
        when = datetime.datetime.fromisoformat(str(stamp).strip())
    except ValueError:
        return str(stamp)
    now = now or datetime.datetime.now()
    if when.date() == now.date():
        return t("Today {time}", time=when.strftime("%H:%M"))
    return short_time(stamp, now)


class Chip(QLabel):
    """The text of a chip, elided in the middle past a maximum width."""

    def __init__(self, text="", tooltip="", parent=None, max_width=150):
        super().__init__(parent)
        self.max_width = max_width
        self.full = ""
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.set(text, tooltip)

    def set(self, text, tooltip=""):
        self.full = text
        self.setToolTip(plain_tip(tooltip or text))
        self.setAccessibleName(text)
        self._render()

    def _render(self):
        self.setText(self.fontMetrics().elidedText(
            self.full, Qt.TextElideMode.ElideMiddle, self.max_width))

    def showEvent(self, event):
        self._render()
        super().showEvent(event)


class ChipButton(QToolButton):
    """A chip that opens the settings it names: an arrow at its right end
    tells it from one that only says something. `role` "whole" is one whose
    words are never cut, "risk" one that is a warning as well, and "spare" one
    that a row too short for all of them leaves out."""

    ARROW = 12

    def __init__(self, name, text, role="", parent=None):
        super().__init__(parent)
        self.full, self.role = text, role
        self.kept = role in ("whole", "risk")
        self.setObjectName("chiplink")
        self.setProperty("opens", True)
        self.setProperty("risk", role == "risk")
        self.setIconSize(QSize(14, 14))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.setText(text)
        self.setAccessibleName(text)
        self.name = name

    def tone(self):
        return colors_for(self)["warn" if self.role == "risk" else "muted"]

    def restyle(self):
        if self.name:
            self.setIcon(glyph(self.name, self.tone(), 14))

    def words(self):
        """How long its words are, uncut."""
        self.ensurePolished()
        return self.fontMetrics().horizontalAdvance(self.full)

    def cut_to(self, room):
        # Whole in exactly its own room, where a rounded width would cut it.
        self.setText(self.full if room >= self.words() else self.fontMetrics().elidedText(
            self.full, Qt.TextElideMode.ElideRight, room))

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.drawPixmap(QRect(self.width() - self.ARROW - 5,
                                 (self.height() - self.ARROW) // 2, self.ARROW, self.ARROW),
                           glyph_pixmap("chevron", self.tone(), self.ARROW))
        painter.end()


class ChipRow(QWidget):
    """A centred row of glyph + text pairs. `set_chips` takes
    [(glyph, text, tooltip)] or [(glyph, text, tooltip, callback, role)], and
    the row's own tooltip holds the details. A fact is plain muted text; one
    with a callback is a small button with an edge that opens where it is
    chosen: a status and an action must not look alike. Where the row is too
    narrow for all of them the last button loses its end first; a "spare" one
    goes where that is not enough, and then the ones before it lose theirs.
    One that is "whole" or a "risk" (ChipButton) never does."""

    # The least of a button's words that still says something.
    LEAST = 24

    def __init__(self, parent=None, align=Qt.AlignmentFlag.AlignHCenter, max_width=150):
        super().__init__(parent)
        self.max_width = max_width
        self.layout_ = QHBoxLayout(self)
        self.layout_.setContentsMargins(0, 0, 0, 0)
        self.layout_.setSpacing(CHIP_GAP)
        self.align = align
        self._spec = None
        self.chips = []

    def set_align(self, align):
        """Line the chips up at the left or centre them, now and from now on."""
        if align == self.align:
            return
        self.align = align
        spec, self._spec = self._spec, None
        if spec is not None:
            self.set_chips(list(spec[0]), spec[1])

    def minimumSizeHint(self):
        # What does not fit is cut (_fit); the row never widens its page.
        return QSize(0, super().minimumSizeHint().height())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit()

    def _fit(self):
        buttons = [chip for chip in self.chips if isinstance(chip, ChipButton)]
        if not buttons:
            return
        rooms = {chip: chip.words() if chip.kept else min(chip.words(), self.max_width)
                 for chip in buttons}
        margins = self.layout_.contentsMargins()
        over = -(self.width() - margins.left() - margins.right())
        for chip, room in rooms.items():
            chip.cut_to(room)
            over += chip.sizeHint().width() + CHIP_GAP
        over -= CHIP_GAP
        give = {chip: 0 if chip.kept else max(0, room - self.LEAST)
                for chip, room in rooms.items()}
        for number, chip in enumerate(buttons):
            if chip.role == "spare":
                gone = over > sum(give[later] for later in buttons[number + 1:])
                chip.setHidden(gone)
                if gone:
                    over -= chip.sizeHint().width() + CHIP_GAP
                    give[chip] = 0
        for chip in reversed(buttons):
            if over <= 0:
                break
            if give[chip]:
                less = min(over, give[chip])
                chip.cut_to(rooms[chip] - less)
                over -= less

    def restyle(self):
        for chip in self.chips:
            if isinstance(chip, ChipButton):
                chip.restyle()

    def set_chips(self, chips, tooltip=""):
        self.setToolTip(plain_tip(tooltip))
        spec = (tuple(chips), tooltip, self.max_width)
        if spec == self._spec:
            return
        self._spec = spec
        while self.layout_.count():
            item = self.layout_.takeAt(0)
            if item.widget():
                # Hidden now, deleted later: deleteLater alone leaves the old
                # chips drawn beside the new ones until the event loop runs.
                item.widget().hide()
                item.widget().deleteLater()
        self.chips = []
        if self.align != Qt.AlignmentFlag.AlignLeft:
            self.layout_.addStretch(1)
        for name, text, tip, *rest in chips:
            callback = rest[0] if rest else None
            if callback is not None:
                button = ChipButton(name, text, rest[1] if len(rest) > 1 else "")
                button.setToolTip(plain_tip(tip or tooltip))
                button.clicked.connect(callback)
                self.layout_.addWidget(button)
                self.chips.append(button)
                continue
            holder = QFrame()
            row = QHBoxLayout(holder)
            row.setContentsMargins(0, 2, 8, 2)
            row.setSpacing(5)
            if name:
                row.addWidget(GlyphLabel(name, "muted", 14))
            chip = Chip(text, tip or tooltip, max_width=self.max_width)
            chip.setObjectName("chiptext")
            row.addWidget(chip)
            holder.setToolTip(plain_tip(tip or tooltip))
            self.layout_.addWidget(holder)
            self.chips.append(chip)
        self.layout_.addStretch(1)
        self.restyle()
        self._fit()

    def text(self):
        """What the chips say, with their tooltips, for tests and
        accessibility."""
        return "  ".join(f"{chip.full} ({chip.toolTip()})" for chip in self.chips)


PAINTED += (ChipRow,)


def relayout(widget):
    """Make every layout from `widget` up to its window measure again.

    Showing or hiding part of a card changes the card's height, but a parent
    that cached its children's size hints (a QFormLayout row, a column inside
    a scroll area) can go on placing its siblings as before until something
    resizes the window. Invalidating the chain makes the next layout pass
    start from the new heights."""
    while widget is not None:
        layout = widget.layout()
        if layout is not None:
            layout.invalidate()
        widget.updateGeometry()
        if widget.isWindow():
            break
        widget = widget.parentWidget()


class Disclosure(QWidget):
    """A collapsed section: a toggle with an arrow, and what it opens."""

    toggled = pyqtSignal(bool)

    def __init__(self, title, content, expanded=False, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        self.button = GlyphButton("fold", title, "muted")
        self.button.setObjectName("disclosure")
        self.button.setText(title)
        self.button.setToolTip("")
        self.button.setIconSize(QSize(10, 10))
        self.button.setCheckable(True)
        self.button.setAutoRaise(True)
        self.button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.button.toggled.connect(self.set_expanded)
        layout.addWidget(self.button)
        self.content = content
        layout.addWidget(content)
        self.set_expanded(expanded)

    def set_expanded(self, expanded):
        if self.button.isChecked() != expanded:
            self.button.setChecked(expanded)
            return
        self.button.name = "unfold" if expanded else "fold"
        self.button.restyle()
        self.content.setVisible(expanded)
        relayout(self)
        self.toggled.emit(expanded)

    def expanded(self):
        return self.button.isChecked()


# How the user left each stacked list and reader, as the list's share of the
# height, for as long as the application runs.
_SHARES = {}


def _chrome(view):
    """What a list's frame and padding take of its height."""
    if view.isVisible() and view.height() > view.viewport().height():
        return view.height() - view.viewport().height() + 2
    return view.frameWidth() * 2 + 12


def whole_rows(view, height):
    """The tallest height up to `height` that shows `view`'s rows from the
    top without cutting one in half, its frame included. A list that is
    empty, or whose rows all fit, keeps the height it was given."""
    frame = _chrome(view)
    used = frame
    for row in range(view.count()):
        if view.isRowHidden(row):
            continue
        step = view.sizeHintForRow(row)
        if used + step > height:
            return used if used > frame else height
        used += step
    return height


def rows_height(view, rows):
    """The height of the first `rows` visible rows, frame included."""
    used, counted = _chrome(view), 0
    for row in range(view.count()):
        if counted == rows:
            break
        if not view.isRowHidden(row):
            used += view.sizeHintForRow(row)
            counted += 1
    if not counted:
        used += 64 * rows  # empty: about what so many rows will take
    return used


class _Grip(QSplitterHandle):
    """The handle between two stacked panes, with a short bar in its middle
    that says it can be dragged."""

    SIZE = QSizeF(36, 3)

    def __init__(self, orientation, parent):
        super().__init__(orientation, parent)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)

    def paintEvent(self, _event):
        if not self.isEnabled() or self.orientation() != Qt.Orientation.Vertical:
            return
        bar = QRectF(QPointF(0, 0), self.SIZE)
        bar.moveCenter(QRectF(self.rect()).center())
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(colors_for(self)["muted" if self.underMouse() else "border"]))
        painter.drawRoundedRect(bar, 1.5, 1.5)
        painter.end()


class _Panes(QSplitter):
    def createHandle(self):
        return _Grip(self.orientation(), self)


class Split(_Responsive):
    """Two panes side by side on a wide page, stacked on a narrow one.

    `side` is the width of the first pane when they sit side by side. Stacked,
    `first_stacked_max` caps the first pane (a list) so the second (its
    reader) takes the rest of the height, and `stacked_max` caps the second
    instead where the first is the one that should grow.

    With `splitter` the stacked panes share a handle the user can drag: the
    list starts at `share` of the height, never below `min_rows` whole rows
    while the reader keeps `second_min`, always ends on a whole row, and the
    split is remembered under `name` for the session. While `folded` it is two
    rows tall, whatever was dragged, and the reader has the rest.
    """

    # The line under the last row in view and the hair under it: with more
    # rows below, they would lie right on the list's own edge.
    RULE = 4

    def __init__(self, first, second, side=300, threshold=860, stacked_max=None,
                 first_stacked_max=None, spacing=14, fit_first=False, parent=None,
                 splitter=False, name="", share=0.38, min_rows=3, second_min=150):
        super().__init__(parent)
        # Stacked, the first pane keeps the height it asks for and no more.
        self.fit_first = fit_first
        self.first, self.second = first, second
        self.side, self.threshold = side, threshold
        self.stacked_max = stacked_max
        self.first_stacked_max = first_stacked_max
        # Called with True or False after the panes are arranged again.
        self.arranged = None
        self.box = QBoxLayout(QBoxLayout.Direction.TopToBottom, self)
        self.box.setContentsMargins(0, 0, 0, 0)
        self.box.setSpacing(spacing)
        self.splitter = None
        if splitter:
            self.name, self.share = name, share
            self.min_rows, self.second_min = min_rows, second_min
            self.folded = False
            self.splitter = _Panes(Qt.Orientation.Vertical)
            self.splitter.setObjectName("panes")
            self.splitter.setChildrenCollapsible(False)
            self.splitter.setHandleWidth(spacing)
            self.splitter.addWidget(first)
            self.splitter.addWidget(second)
            self.splitter.splitterMoved.connect(self._moved)
            handle = self.splitter.handle(1)
            handle.setAccessibleName(t("Resize the list"))
            # Sized again once the splitter itself has its new height.
            self.splitter.installEventFilter(self)
            # And once the list's width settles: its rows change height with
            # it, and whole rows at the old width are cut rows at the new one.
            first.installEventFilter(self)
            # And once a scroll bar comes or goes: the rows rewrap to the
            # narrower viewport and change height under the split.
            bar = getattr(first, "verticalScrollBar", None)
            if bar is not None:
                bar().rangeChanged.connect(self._rows_changed)
            self.box.addWidget(self.splitter)
        else:
            self.box.addWidget(first)
            self.box.addWidget(second, 1)
            if fit_first:
                # The first pane's height is pinned to what it asks for, so
                # it has to be pinned again when it asks for more: a row
                # shown later (a status line, an option for another model)
                # would otherwise be squeezed out of something else in it.
                first.installEventFilter(self)
        self._arrange(False)

    def _fits(self, width):
        return width >= self.threshold

    def _arrange(self, wide):
        if wide == self.wide:
            return
        self.wide = wide
        big = 16777215
        if self.splitter is not None:
            self.splitter.setOrientation(Qt.Orientation.Horizontal if wide
                                         else Qt.Orientation.Vertical)
            # Side by side the list keeps its width; the handle only moves
            # the stacked split.
            self.splitter.handle(1).setEnabled(not wide and not self.folded)
            if wide:
                self.first.setFixedWidth(self.side)
                self.first.setMinimumHeight(0)
                self.splitter.setStretchFactor(0, 0)
                self.splitter.setStretchFactor(1, 1)
            else:
                self.first.setMinimumWidth(0)
                self.first.setMaximumWidth(big)
                self._place()
            if self.arranged is not None:
                self.arranged(wide)
            return
        if wide:
            self.box.setDirection(QBoxLayout.Direction.LeftToRight)
            self.first.setFixedWidth(self.side)
            self.first.setMaximumHeight(big)
            self.second.setMaximumHeight(big)
            self.box.setStretch(0, 0)
        else:
            self.box.setDirection(QBoxLayout.Direction.TopToBottom)
            self.first.setMinimumWidth(0)
            self.first.setMaximumWidth(big)
            self._fit_first()
            self.second.setMaximumHeight(self.stacked_max or big)
            self.box.setStretch(0, 1 if self.first_stacked_max is None and self.stacked_max else 0)
        if self.arranged is not None:
            self.arranged(wide)

    def _fit_first(self):
        """Stacked, cap the first pane at its own height (or at
        `first_stacked_max`), so the second pane takes the rest."""
        fitted = 16777215
        if self.fit_first:
            # Its rows may wrap, and then its height goes by its width.
            fitted = (self.first.heightForWidth(self.first.width()) if self.first.hasHeightForWidth()
                      else self.first.sizeHint().height())
        height = self.first_stacked_max or fitted
        if self.first.maximumHeight() != height:
            self.first.setMaximumHeight(height)

    def eventFilter(self, watched, event):
        if (watched is self.first and self.fit_first and self.splitter is None and not self.wide
                and (event.type() == QEvent.Type.LayoutRequest
                     or event.type() == QEvent.Type.Resize
                     and event.oldSize().width() != event.size().width())):
            # After the pane's own layout has taken the request, so its
            # size hint is the new one.
            QTimer.singleShot(0, self._refit)
        if event.type() == QEvent.Type.Resize and (
                watched is self.splitter
                or (watched is self.first
                    and event.oldSize().width() != event.size().width())):
            self._place()
        return super().eventFilter(watched, event)

    def _refit(self):
        if not self.wide:
            self._fit_first()

    def _snap(self, wanted, total):
        """The list's height for `wanted`: whole rows, at least `min_rows`
        of them while the reader keeps its minimum."""
        room = max(0, total - self.second_min)
        if self.folded:
            return rows_height(self.first, 2) - self.RULE
        floor = rows_height(self.first, self.min_rows)
        if floor > room:
            floor = min(room, whole_rows(self.first, room))
        height = min(max(wanted, floor), room) if room else wanted
        snapped = max(whole_rows(self.first, height), min(floor, height))
        if snapped < rows_height(self.first, self.first.count()):
            snapped -= self.RULE
        return snapped

    def fold(self, folded):
        if folded != self.folded:
            self.folded = folded
            self.splitter.handle(1).setEnabled(not folded and not self.wide)
            self._place()

    def _rows_changed(self, *_):
        # A bound method: Qt drops the call if the split is deleted first.
        QTimer.singleShot(0, self._place)

    def _place(self):
        """Size the stacked panes from the remembered share."""
        if self.splitter is None or self.wide:
            return
        total = self.splitter.height() - self.splitter.handleWidth()
        if total <= 0:
            return
        share = _SHARES.get(self.name, self.share)
        first = self._snap(int(total * share), total)
        sizes = [first, max(0, total - first)]
        if self.splitter.sizes() != sizes:
            self.splitter.setSizes(sizes)

    def _moved(self, position, _index):
        total = self.splitter.height() - self.splitter.handleWidth()
        if self.wide or total <= 0:
            return
        first = self._snap(position, total)
        if self.name:
            _SHARES[self.name] = position / total
        self.splitter.setSizes([first, max(0, total - first)])

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._place()

    def showEvent(self, event):
        super().showEvent(event)
        self._place()


# ---- list rows --------------------------------------------------------------

class RowDelegate(QStyledItemDelegate):
    """A list row with a leading badge, a muted meta line and the body.

    Reads META_ROLE, BODY_ROLE and KIND_ROLE (a glyph name; "failed" draws in
    the danger colour). Up to `lines` lines of body, elided after that, then
    the meta line under it: what a row says comes first, when and where second.

    Every row ends its text before the place of its actions, which are drawn
    on the one under the pointer and the selected ones: neither the height of
    a row nor where its lines break changes under the pointer. With `low`
    they stand at the end of the meta line instead, and the text has the whole
    width.

    A row with a DAY_ROLE starts a group: the word stands over it, outside
    what is marked when the row is selected.
    """

    PAD_V = 11
    PAD_H = 12
    BADGE = 30
    # A row of one line alone: a smaller badge, in the same place.
    SMALL_BADGE, SMALL_ROW = 24, 42
    # What a kind is drawn in, and as, where that is not itself in the accent.
    TONES: ClassVar[dict] = {"failed": "danger", "stopped": "muted", "live": "rec"}
    GLYPHS: ClassVar[dict] = {"live": "mic"}
    ACTION = 26
    # Where the meta column of inline rows starts, as a share of the row.
    COLUMN = 0.42

    def __init__(self, view, lines=2, actions=(), marks=False, badges=True, inline=False,
                 slots=0, flash=None, flash_word="", low=False):
        """`actions` are (glyph, tooltip, callback) drawn at the right end of
        the row under the pointer and on the selected row, each called with
        the row's index when pressed. It may also be a function of a row's
        model index returning that list, for rows whose actions differ; then
        `slots` is the most actions any row has.
        `flash` is a function of a row's index returning a short word to
        show in place of the actions (a confirmation), or ""; a row showing
        it keeps room for `flash_word`, the longest it says, so the word
        never lies over the row's text.
        `marks` keeps room at the right end of a row with a CHECK_ROLE.
        `badges` False leaves the leading badge out (a plain list of words);
        `inline` puts the meta text in a column of its own on the same line,
        for compact one-line rows, and a TAG_ROLE word at the right end.
        A META_ROLE that is a list shows as many of its parts as fit and how
        many more there are."""
        super().__init__(view)
        self.view = view
        self.lines = 1 if inline else lines
        self.actions = actions if callable(actions) else list(actions)
        self.slots = slots if callable(actions) else len(self.actions)
        self.flash = flash
        self.flash_word = flash_word
        self.marks = marks
        self.badges = badges
        self.inline = inline
        self.low = low
        # Whether every row shows its actions, muted, and not only the one
        # under the pointer: for a list that says nothing else about them.
        self.resting = False
        # Whether the meta text of an inline row ends at the row's right end
        # rather than starting in its column.
        self.at_end = False
        # Whether an inline row ends in an arrow: a click on it goes somewhere.
        self.leads = False
        # What a search looks for: marked wherever a row says it.
        self.needle = ""
        if self.slots:
            view.viewport().installEventFilter(self)

    def actions_for(self, index):
        """The actions of the row at `index`."""
        if callable(self.actions):
            return list(self.actions(index)) if index.isValid() else []
        return self.actions

    def _fonts(self, option):
        body = QFont(option.font)
        meta = QFont(body)
        meta.setPointSizeF(max(7.0, body.pointSizeF() - 1.0))
        return body, meta

    def _trailing(self, index, flashing=False):
        """What the right end of a row keeps free: the place of its actions,
        or of the confirmation shown over them, and its check mark, so the
        text never runs under any of them."""
        room = 24 if self.marks and index.data(CHECK_ROLE) else 0
        if self.slots and not self.low:
            actions = len(self.actions_for(index)) * (self.ACTION + 4)
            if flashing and self.flash_word:
                actions = max(actions, self._pill_size(self.view.font(), self.flash_word)[0])
            room += actions + 4 if actions else 0
        return room

    def _lead(self):
        """What the badge takes at the left end of a row, its gap included."""
        return self.BADGE + 12 if self.badges else 0

    def _text_width(self, width, index, flashing=False):
        return max(80, width - self.PAD_H * 2 - self._lead() - self._trailing(index, flashing))

    def _day_height(self, index):
        """What the word over the first row of a group takes of its height."""
        if not index.data(DAY_ROLE):
            return 0
        return QFontMetrics(self._pill_font(self.view.font())).height() + 14

    def action_rects(self, rect, actions=None):
        """Where each action of a row drawn in `rect` sits."""
        rects = []
        right = rect.right() - self.PAD_H
        top = (rect.bottom() - 6 - self.ACTION if self.low
               else rect.y() + (rect.height() - self.ACTION) // 2)
        for _ in (self.actions if actions is None else actions):
            rects.insert(0, QRect(right - self.ACTION, top, self.ACTION, self.ACTION))
            right -= self.ACTION + 4
        return rects

    def action_at(self, point):
        """The (row, action) under `point` in the viewport, or None."""
        index = self.view.indexAt(point)
        if not index.isValid():
            return None
        if self.flash and self.flash(index):
            return None  # the Copied pill covers the buttons for a moment
        actions = self.actions_for(index)
        for rect, action in zip(self.action_rects(self.view.visualRect(index), actions),
                                actions):
            if rect.contains(point):
                return index, action
        return None

    def eventFilter(self, viewport, event):
        kind = event.type()
        if kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick,
                    QEvent.Type.MouseButtonRelease) and self.slots \
                and event.button() == Qt.MouseButton.LeftButton:
            hit = self.action_at(event.position().toPoint())
            if hit is not None:
                # The press and a double click are the action's, not the
                # row's: they would select the row or activate it as well.
                if kind == QEvent.Type.MouseButtonRelease:
                    hit[1][2](hit[0].row())
                return True
        if kind == QEvent.Type.ToolTip and self.slots:
            from PyQt6.QtWidgets import QToolTip
            hit = self.action_at(event.pos())
            if hit is not None:
                QToolTip.showText(event.globalPos(), hit[1][1], self.view)
                return True
        return super().eventFilter(viewport, event)

    def _body_lines(self, text, metrics, width, most=0):
        """`text` broken into at most `most` lines (the delegate's own number
        unless given), the last one elided if it runs over."""
        if not text:
            return []
        most = most or self.lines
        words, lines, current = text.split(), [], ""
        for word in words:
            trial = (current + " " + word).strip()
            if metrics.horizontalAdvance(trial) <= width or not current:
                current = trial
            else:
                lines.append(current)
                current = word
                if len(lines) == most:
                    break
        if len(lines) < most and current:
            lines.append(current)
        lines = lines[:most]
        used = sum(len(line.split()) for line in lines)
        if used < len(words):
            lines[-1] = metrics.elidedText(lines[-1] + " " + " ".join(words[used:]),
                                           Qt.TextElideMode.ElideRight, width)
        return lines

    def sizeHint(self, option, index):
        body, meta = self._fonts(option)
        width = self._text_width(self.view.viewport().width(), index)
        if self.inline:
            pad = self.PAD_V - 1
            return QSize(width, max(pad * 2 + QFontMetrics(body).lineSpacing(),
                                    self.SMALL_ROW if self.badges else 0))
        lines = self._body_lines(index.data(BODY_ROLE) or "", QFontMetrics(body), width)
        # A row with nothing to say under its text has no meta line at all.
        under = QFontMetrics(meta).height() + 3 if index.data(META_ROLE) else 0
        height = (self.PAD_V * 2 + under
                  + QFontMetrics(body).lineSpacing() * max(1, len(lines)))
        least = (0 if not self.badges else self.BADGE + self.PAD_V * 2 if under
                 else self.SMALL_ROW)
        return QSize(width, max(height, least) + self._day_height(index))

    def _last(self, index):
        """Whether no row on show comes after the one at `index`."""
        return all(self.view.isRowHidden(row)
                   for row in range(index.row() + 1, index.model().rowCount()))

    def _mark_found(self, painter, rect, text, metrics, color, spans=None):
        """The words a search looks for, behind the text about to be drawn."""
        for start, end in found(self.needle, text) if spans is None else spans:
            x = rect.x() + metrics.horizontalAdvance(text[:start])
            wide = metrics.horizontalAdvance(text[start:end])
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(color))
            painter.drawRoundedRect(QRectF(x - 1, rect.y() + 1, wide + 2, rect.height() - 1), 3, 3)

    def paint(self, painter, option, index):
        colors = colors_for(self.view)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = option.rect
        day = self._day_height(index)
        if day:
            painter.setFont(self._pill_font(option.font))
            painter.setPen(QColor(colors["muted"]))
            painter.drawText(QRect(rect.x() + self.PAD_H, rect.y() + 8,
                                   rect.width() - 2 * self.PAD_H, day - 12),
                             Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                             index.data(DAY_ROLE))
            rect = rect.adjusted(0, day, 0, 0)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        if selected:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(mix(colors["surface"], colors["accent"], 0.2)))
            painter.drawRoundedRect(QRectF(rect.adjusted(3, 2, -3, -2)), 7, 7)
            painter.setBrush(QColor(colors["accent"]))
            painter.drawRoundedRect(QRectF(rect.x() + 3, rect.y() + 8, 3, rect.height() - 16),
                                    1.5, 1.5)
        elif hovered:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(colors["hover"]))
            painter.drawRoundedRect(QRectF(rect.adjusted(3, 2, -3, -2)), 7, 7)
        if not selected and not index.data(LAST_ROLE) and not self._last(index):
            painter.setPen(QPen(QColor(colors["border"]), 1))
            y = rect.bottom()
            painter.drawLine(rect.x() + self.PAD_H, y, rect.right() - self.PAD_H, y)
        kind = index.data(KIND_ROLE) or "mic"
        tone = colors[self.TONES.get(kind, "accent")]
        badge = QRectF(rect.x() + self.PAD_H, rect.y() + (rect.height() - self.BADGE) / 2,
                       self.BADGE, self.BADGE)
        disc = badge
        if self.inline or not index.data(META_ROLE):
            less = (self.BADGE - self.SMALL_BADGE) / 2
            disc = badge.adjusted(less, less, -less, -less)
        if self.badges:
            painter.setPen(Qt.PenStyle.NoPen)
            # On a selected row the background is already a wash of the
            # accent, so the badge takes a stronger one to stay a badge.
            painter.setBrush(QColor(mix(colors["surface"], tone, 0.42 if selected else 0.22)))
            painter.drawEllipse(disc)
            size = 16 if disc is badge else 14
            place = QRect(int(badge.center().x() - size / 2),
                          int(badge.center().y() - size / 2), size, size)
            letter = index.data(LETTER_ROLE)
            if letter:
                painter.drawPixmap(place, letter_pixmap(letter, tone, size, font=option.font))
            else:
                painter.drawPixmap(place, glyph_pixmap(self.GLYPHS.get(kind, kind), tone, size))
        flash = self.flash(index) if self.flash else ""
        acting = bool(self.slots and (hovered or selected or flash))
        if index.data(CHECK_ROLE):
            mark = 16
            aside = self._trailing(index, bool(flash)) - 24 if self.marks and acting else 0
            painter.drawPixmap(QRect(rect.right() - self.PAD_H - mark - max(0, aside),
                                     rect.center().y() - mark // 2, mark, mark),
                               glyph_pixmap("check", colors["accent"], mark))
        if flash:
            self._paint_flash(painter, rect, flash, option, colors, selected)
        elif acting or self.resting:
            actions = self.actions_for(index)
            for spot, (name, _tip, _callback) in zip(self.action_rects(rect, actions), actions):
                icon = 16
                tone = (colors["muted"] if not acting
                        else colors["danger"] if name == "trash"
                        else colors["accent"] if name == "check"
                        else colors["text"] if selected else colors["muted"])
                painter.drawPixmap(QRect(spot.center().x() - icon // 2 + 1,
                                         spot.center().y() - icon // 2 + 1, icon, icon),
                                   glyph_pixmap(name, tone, icon))
        body, meta = self._fonts(option)
        left = int(badge.right()) + 12 if self.badges else rect.x() + self.PAD_H
        width = self._text_width(rect.width(), index, bool(flash))
        meta_metrics, body_metrics = QFontMetrics(meta), QFontMetrics(body)
        if self.inline:
            self._paint_inline(painter, index, rect, left, body, meta, colors,
                               acting or self.resting, selected)
            painter.restore()
            return
        lines = self._body_lines(index.data(BODY_ROLE) or "", body_metrics,
                                 self._text_width(rect.width(), index))
        if flash and lines:
            lines = self._body_lines(index.data(BODY_ROLE), body_metrics, width, len(lines))
        under = meta_metrics.height() + 3 if index.data(META_ROLE) else 0
        block = under + body_metrics.lineSpacing() * max(1, len(lines))
        top = rect.y() + max(self.PAD_V, (rect.height() - block) // 2)
        mark = mix(colors["surface"], colors["accent"], 0.45 if selected else 0.3)
        painter.setFont(body)
        y, before = top, 0
        # Found in the text as a whole: what is looked for may wrap.
        spans = found(self.needle, " ".join(lines)) if self.needle else []
        for line in lines or [""]:
            place = QRect(left, y, width, body_metrics.lineSpacing())
            self._mark_found(painter, place, line, body_metrics, mark, [
                (max(0, start - before), min(len(line), end - before)) for start, end in spans
                if start < before + len(line) and end > before])
            painter.setPen(QColor(colors["text"]))
            painter.drawText(place, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                             line)
            y += body_metrics.lineSpacing()
            before += len(line) + 1
        painter.setFont(meta)
        tone = colors["danger"] if kind == "failed" else colors["muted"]
        said = index.data(META_ROLE) or ""
        if self.low and acting:
            width -= (self._pill_size(option.font, flash)[0] if flash else
                      len(self.actions_for(index)) * (self.ACTION + 4)) + 4
        if isinstance(said, list):
            said = fitting(said, meta_metrics, width)
        said = meta_metrics.elidedText(said, Qt.TextElideMode.ElideRight, width)
        place = QRect(left, y + 3, width, meta_metrics.height())
        if self.needle:
            self._mark_found(painter, place, said, meta_metrics, mark)
        # On the selected row's wash of the accent the muted tones need some
        # of the text colour to stay readable.
        painter.setPen(QColor(mix(tone, colors["text"], 0.35) if selected else tone))
        painter.drawText(place, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, said)
        painter.restore()

    @staticmethod
    def _pill_font(base):
        font = QFont(base)
        font.setPointSizeF(max(7.0, font.pointSizeF() - 1.0))
        font.setWeight(QFont.Weight.DemiBold)
        return font

    def _pill_size(self, base, word):
        """The width and height of the confirmation pill saying `word`."""
        metrics = QFontMetrics(self._pill_font(base))
        return 14 + 6 + metrics.horizontalAdvance(word) + 20, max(14, metrics.height()) + 10

    def _paint_flash(self, painter, rect, word, option, colors, selected):
        """A short confirmation (a check and a word) in a pill at the right
        end of the row, over whatever the row draws there."""
        font = self._pill_font(option.font)
        icon = 14
        width, height = self._pill_size(option.font, word)
        middle = rect.bottom() - 6 - self.ACTION / 2 if self.low else rect.center().y()
        pill = QRectF(rect.right() - self.PAD_H - width, middle - height / 2, width, height)
        back = mix(colors["surface"], colors["accent"], 0.2) if selected else colors["surface"]
        painter.setPen(QPen(QColor(colors["accent"]), 1))
        painter.setBrush(QColor(mix(back, colors["accent"], 0.18)))
        painter.drawRoundedRect(pill, height / 2, height / 2)
        x = int(pill.x()) + 10
        painter.drawPixmap(QRect(x, int(pill.center().y() - icon / 2), icon, icon),
                           glyph_pixmap("check", colors["accent"], icon))
        painter.setFont(font)
        painter.setPen(QColor(colors["text"]))
        painter.drawText(QRectF(x + icon + 6, pill.y(), width, pill.height()),
                         Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, word)

    def _paint_inline(self, painter, index, rect, left, body, meta, colors, acting,
                      selected=False):
        """One line: the body, the meta text muted in a column of its own, and
        the row's tag in a pill at the right end, before the actions."""
        middle = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        right = rect.right() - self.PAD_H - (
            self._trailing(index) if acting else 24 if self.marks and index.data(CHECK_ROLE) else 0)
        if self.leads:
            painter.drawPixmap(QRect(right - 11, rect.center().y() - 7, 16, 16),
                               glyph_pixmap("chevron", colors["muted"], 16))
            right -= 20
        tag = index.data(TAG_ROLE) or ""
        if tag:
            font = self._pill_font(body)
            metrics = QFontMetrics(font)
            wide, tall = metrics.horizontalAdvance(tag) + 14, metrics.height() + 2
            pill = QRectF(right - wide, rect.center().y() - tall / 2 + 0.5, wide, tall)
            painter.setPen(Qt.PenStyle.NoPen)
            # A step over the selected row's own wash.
            painter.setBrush(QColor(mix(colors["surface"], colors["accent"], PICKED_TAG)
                                    if selected else colors["tint"]))
            painter.drawRoundedRect(pill, tall / 2, tall / 2)
            painter.setFont(font)
            painter.setPen(QColor(colors["text"]))
            painter.drawText(pill, Qt.AlignmentFlag.AlignCenter, tag)
            right = int(pill.left()) - 10
        extra = index.data(META_ROLE) or ""
        if isinstance(extra, list) and not acting:
            # What a row lists does not change when it is picked.
            right -= self._trailing(index)
        # By the list's own width: a scroll bar must not move the column away
        # from the heading over it.
        column = left + int((self.view.width() - 2 * (self.PAD_H + 2)) * self.COLUMN)
        if isinstance(extra, list):
            extra = fitting(extra, QFontMetrics(meta), right - column)
        if self.at_end and extra:
            column = max(column, right - QFontMetrics(meta).horizontalAdvance(extra) - 1)
        # Muted needs some of the text colour on the selected row's wash.
        muted = mix(colors["muted"], colors["text"], 0.35) if selected else colors["muted"]
        for text, font, color, x, end in (
                (index.data(BODY_ROLE) or "", body, colors["text"], left,
                 column - 12 if extra else right),
                (extra, meta, muted, column, right)):
            if text and end - x > 20:
                painter.setFont(font)
                painter.setPen(QColor(color))
                painter.drawText(QRect(x, rect.y(), end - x, rect.height()), middle,
                                 QFontMetrics(font).elidedText(
                                     text, Qt.TextElideMode.ElideRight, end - x))


def fitting(parts, metrics, width):
    """As many of `parts` as fit in `width`, whole, and how many more there
    are ("Thunderbird, KMail +2"); the first is always there."""
    for count in range(len(parts), 0, -1):
        more = len(parts) - count
        words = ", ".join(parts[:count]) + (f" +{more}" if more else "")
        if metrics.horizontalAdvance(words) <= width:
            return words
    return ", ".join(parts[:1])


def row_list(view, lines=2, actions=(), marks=False, badges=True, inline=False,
             slots=0, flash=None, flash_word="", low=False):
    """Give a QListWidget the row delegate and the settings it relies on."""
    from PyQt6.QtWidgets import QListView
    view.setObjectName("rows")
    view.setItemDelegate(RowDelegate(view, lines, actions, marks, badges, inline,
                                     slots, flash, flash_word, low))
    view.setMouseTracking(True)
    view.setUniformItemSizes(False)
    view.setResizeMode(QListView.ResizeMode.Adjust)
    view.setVerticalScrollMode(QListView.ScrollMode.ScrollPerPixel)
    view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    view.setWordWrap(True)
    return view


# ---- live sound -------------------------------------------------------------

class LevelMeter(QWidget):
    """The recent input levels as a row of bars, the same levels the
    recording indicator draws. `set_levels` takes them as they are now; the
    meter keeps no clock of its own, so it moves only while somebody feeds it.

    A level under QUIET is drawn as a flat stub in the muted colour: what the
    page calls silence never shows as sound on the meter beside it. Paused
    (the "warn" role), every bar is a stub in that colour: nothing is heard.
    """

    QUIET = 0.05

    def __init__(self, bars=22, role="rec", parent=None, height=26):
        super().__init__(parent)
        self.role = role
        self.levels = [0.0] * bars
        self.setFixedHeight(height)
        self.setMinimumWidth(bars * 3)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        # Decoration for sighted users; the state title says the same in words.
        self.setAccessibleName(t("Input level"))

    def set_levels(self, levels):
        levels = list(levels)[-len(self.levels):]
        # Fewer levels than bars: the newest at the right end, as the
        # indicator draws them, with silence before them.
        levels = [0.0] * (len(self.levels) - len(levels)) + levels
        if levels != self.levels:
            self.levels = levels
            self.update()

    def set_role(self, role):
        """The colour role of the bars ("rec" live, "warn" paused)."""
        if role != self.role:
            self.role = role
            self.update()

    def peak(self, last=6):
        return max(self.levels[-last:], default=0.0)

    def paintEvent(self, _event):
        colors = colors_for(self)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        count = len(self.levels)
        width = self.width()
        step = width / max(1, count)
        # Bars that keep their proportion however wide the meter is stretched.
        bar = min(6.0, max(3.0, step * 0.4))
        step = (width - bar) / max(1, count - 1)
        mid = self.height() / 2
        tone = QColor(colors[self.role] if self.role in colors else colors["accent"])
        quiet = QColor(colors["muted"])
        for index, level in enumerate(self.levels):
            if level < self.QUIET or self.role == "warn":
                color = QColor(tone if self.role == "warn" else quiet)
                color.setAlphaF(1.0 if self.role == "warn" else 0.45)
                painter.setBrush(color)
                painter.drawRoundedRect(QRectF(index * step, mid - 1.5, bar, 3.0), 1.4, 1.4)
                continue
            shaped = min(1.0, max(0.0, level) ** 0.55)
            height = 3.0 + shaped * (self.height() - 5)
            color = QColor(tone)
            color.setAlphaF(0.35 + 0.65 * min(1.0, shaped * 2.2))
            painter.setBrush(color)
            painter.drawRoundedRect(QRectF(index * step, mid - height / 2, bar, height),
                                    1.4, 1.4)
        painter.end()


class FitColumn(QVBoxLayout):
    """A column that fills the scroll area it is in rather than asking for the
    height its wrapped labels would like, so a pane inside it that scrolls on
    its own does the scrolling (one scroller, not two)."""

    def hasHeightForWidth(self):
        return False


# ---- cards ------------------------------------------------------------------

def _is_editor(item):
    from PyQt6.QtWidgets import QPlainTextEdit, QTextEdit
    return isinstance(item, (QPlainTextEdit, QTextEdit))


def card_add(layout, item, stretch=0, index=None):
    """Put `item` into a card's layout so its first letter lands CARD_PAD in
    from the card's edge: a text box as it is (its own inset makes up the
    difference), anything else moved in by that inset."""
    if _is_editor(item):
        item.document().setDocumentMargin(0)
    elif isinstance(item, QLayout):
        margins = item.contentsMargins()
        item.setContentsMargins(EDITOR_INSET, margins.top(), EDITOR_INSET, margins.bottom())
    elif not getattr(item, "flush", False):
        margins = item.contentsMargins()
        item.setContentsMargins(EDITOR_INSET, margins.top(), EDITOR_INSET, margins.bottom())
    if index is None:
        if isinstance(item, QLayout):
            layout.addLayout(item, stretch)
        else:
            layout.addWidget(item, stretch)
    elif isinstance(item, QLayout):
        layout.insertLayout(index, item, stretch)
    else:
        layout.insertWidget(index, item, stretch)


def card(*items, name="result", spacing=8):
    """A filled card holding `items` (widgets, layouts or (item, stretch)),
    laid out with the one padding every card uses."""
    frame = QFrame()
    frame.setObjectName(name)
    layout = QVBoxLayout(frame)
    inner = CARD_PAD - EDITOR_INSET
    layout.setContentsMargins(inner, CARD_PAD - 4, inner, CARD_PAD - 4)
    layout.setSpacing(spacing)
    for item in items:
        item, stretch = item if isinstance(item, tuple) else (item, 0)
        card_add(layout, item, stretch)
    return frame


class _ReadingWidth(QWidget):
    """Keeps a text box's lines to READING_MAX by narrowing its viewport;
    the box itself, its frame and its scroll bar keep the full width."""

    def __init__(self, editor, width):
        super().__init__(editor)
        self.hide()
        self.editor, self.width_ = editor, width
        editor.installEventFilter(self)

    def eventFilter(self, watched, event):
        if watched is self.editor and event.type() == QEvent.Type.Resize:
            spare = event.size().width() - self.width_ - EDITOR_INSET * 2
            try:
                self.editor.setViewportMargins(0, 0, max(0, spare), 0)
            except RuntimeError:
                pass
        return False


def wrap_text(editor):
    """Running text that wraps at the box's width, anywhere if a word is
    longer than a line: a reading box never scrolls sideways."""
    if isinstance(editor, QPlainTextEdit):
        editor.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
    else:
        editor.setLineWrapMode(QTextEdit.LineWrapMode.WidgetWidth)
    editor.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
    editor.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    return editor


def cap_reading(editor, width=READING_MAX):
    """Never let a line of running text in `editor` run past `width`, and
    never let it scroll sideways (wrap_text)."""
    wrap_text(editor)
    editor._reading = _ReadingWidth(editor, width)
    return editor


# ---- small pieces of the home window ---------------------------------------

class MutedTimes(QSyntaxHighlighter):
    """The [00:00] a line of a transcript starts with, muted, so that the eye
    goes to the words; drawn only, the text is as it was."""

    TIME = re.compile(r"\[\d+:\d\d(?::\d\d)?\]")

    def __init__(self, editor):
        super().__init__(editor)
        self.editor = editor
        self.setDocument(editor.document())

    def highlightBlock(self, text):
        stamp = self.TIME.match(text)
        if stamp:
            self.setFormat(0, stamp.end(), QColor(colors_for(self.editor)["muted"]))

    def restyle(self):
        self.rehighlight()


PAINTED += (MutedTimes,)


class StateHeader(QWidget):
    """The head of a home tab: its state title, the lines under it (a meter,
    a hint, chips) and its actions.

    Centred, for a page that is a single column, the title and every line
    under it sit on the page's axis, the one the capture button is on, and
    the actions form a centred row under them: nothing moves sideways when
    the state changes. A `corner` widget (a small chip) sits at the top right
    without pulling the title off that axis, because the title keeps an equal
    margin on both sides; when the row has no room for that, the corner joins
    the row under the title instead.

    As a row, for a page whose panes sit side by side, the title and its
    lines start at the left and the actions end at the right, as a toolbar
    over both panes.

    A title is there only to say a state (recording, working): an empty
    title takes no room, and a header with nothing to show hides itself. A
    `mark` (a Dot) stands before it while its owner shows it."""

    GAP = 12

    def __init__(self, title, below=(), actions=(), corner=None, centred=True, parent=None,
                 mark=None):
        super().__init__(parent)
        self.title, self.below = title, list(below)
        self.head, self.mark = title, mark
        if mark is not None:
            self.head = QWidget()
            row = QHBoxLayout(self.head)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(BUTTON_GAP)
            row.addWidget(mark, 0, Qt.AlignmentFlag.AlignVCenter)
            row.addWidget(title, 1)
        self.actions, self.corner = list(actions), corner
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setHorizontalSpacing(10)
        self.grid.setVerticalSpacing(4)
        self.action_row = QWidget()
        self._row = QHBoxLayout(self.action_row)
        self._row.setContentsMargins(0, 0, 0, 0)
        self._row.setSpacing(BUTTON_GAP)
        for action in self.actions:
            self._row.addWidget(action, 0, Qt.AlignmentFlag.AlignVCenter)
        if corner is not None:
            corner.installEventFilter(self)
        # The widest the title has been: the corner's place is chosen for
        # that, so a longer state title does not send the chip back and forth.
        self._title_room = 0
        self.centred = None
        self._corner_up = None
        self.set_centred(centred)

    def set_centred(self, centred):
        if centred == self.centred:
            return
        self.centred = centred
        self._corner_up = None
        self._build()

    def _clear(self):
        while self.grid.count():
            self.grid.takeAt(0)

    def _build(self):
        self._clear()
        grid, centre = self.grid, Qt.AlignmentFlag.AlignHCenter
        left = Qt.AlignmentFlag.AlignLeft
        self.title.setAlignment((Qt.AlignmentFlag.AlignCenter if self.centred
                                 else left | Qt.AlignmentFlag.AlignVCenter))
        self.title.setContentsMargins(0, 0, 0, 0)
        if self.mark is not None and self.centred:
            # As wide as its words, so that the mark stands beside them.
            grid.addWidget(self.head, 0, 0, centre)
        else:
            grid.addWidget(self.head, 0, 0)
        for index, item in enumerate(self.below, 1):
            if isinstance(item, QLabel):
                item.setAlignment(centre if self.centred else left)
                grid.addWidget(item, index, 0)
            elif not self.centred:
                # A line of its own has the room under the buttons too.
                grid.addWidget(item, index, 0, 1, 2)
            elif item.maximumWidth() < 16777215:
                # A capped item (a meter) goes where the title's text is.
                grid.addWidget(item, index, 0, centre if self.centred else left)
            else:
                if hasattr(item, "set_align"):
                    item.set_align(centre if self.centred else left)
                grid.addWidget(item, index, 0)
        grid.setColumnStretch(0, 1)
        if self.centred:
            grid.setColumnStretch(1, 0)
            grid.addWidget(self.action_row, len(self.below) + 1, 0, centre)
        else:
            # On the title's line, whatever is under it.
            grid.addWidget(self.action_row, 0, 1, Qt.AlignmentFlag.AlignRight
                           | Qt.AlignmentFlag.AlignVCenter)
        self.fit()

    def fit(self):
        """Put the corner where it fits and the action row away when empty;
        cheap enough to call on every refresh."""
        corner = self.corner
        shown = corner is not None and not corner.isHidden()
        up = False
        if shown and self.centred:
            metrics = self.title.fontMetrics()
            self._title_room = max(self._title_room, metrics.horizontalAdvance(self.title.text()))
            reserve = corner.sizeHint().width() + self.GAP
            up = self.width() - 2 * reserve >= self._title_room + self.GAP
        if corner is not None and up != self._corner_up:
            self._corner_up = up
            self.grid.removeWidget(corner)
            self._row.removeWidget(corner)
            if up:
                self.grid.addWidget(corner, 0, 0, Qt.AlignmentFlag.AlignRight
                                    | Qt.AlignmentFlag.AlignVCenter)
            else:
                self._row.addWidget(corner, 0, Qt.AlignmentFlag.AlignVCenter)
            if shown:
                corner.show()
        reserve = corner.sizeHint().width() + self.GAP if (shown and up) else 0
        margins = self.title.contentsMargins()
        if margins.left() != reserve:
            self.title.setContentsMargins(reserve, 0, reserve, 0)
        in_row = list(self.actions) + ([corner] if corner is not None and not up else [])
        acting = any(not item.isHidden() for item in in_row)
        self.action_row.setVisible(acting)
        titled = bool(self.title.text())
        self.title.setVisible(titled)
        if self.head is not self.title:
            self.head.setVisible(titled)
        above = titled or any(not item.isHidden() for item in self.below)
        # Centred, the buttons sit a group gap under the lines above them;
        # with nothing above, they start at the top.
        gap = GROUP_GAP - self.grid.verticalSpacing() if self.centred and above else 0
        if self._row.contentsMargins().top() != gap:
            self._row.setContentsMargins(0, gap, 0, 0)
        self.setVisible(above or acting or (shown and up))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if event.size().width() != event.oldSize().width():
            self.fit()

    def eventFilter(self, watched, event):
        if watched is self.corner and event.type() in (
                QEvent.Type.Show, QEvent.Type.Hide, QEvent.Type.LayoutRequest):
            QTimer.singleShot(0, self._refit)
        return False

    def _refit(self):
        try:
            self.fit()
        except RuntimeError:
            pass  # the window went while the timer ran


class KeyHint(QWidget):
    """A shortcut as keycaps followed by a few words: [Ctrl] [Space] to start,
    again to stop and paste. Its accessible name says the same in a sentence."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.row = QHBoxLayout(self)
        self.row.setContentsMargins(0, 0, 0, 0)
        self.row.setSpacing(4)
        self._spec = None
        self._plain = ""

    def set(self, keys, words, before=""):
        """`before` is said ahead of the keys ("All set. Press"), `words`
        after them."""
        spec = (tuple(keys), words, before)
        if spec == self._spec:
            return
        self._spec = spec
        while self.row.count():
            item = self.row.takeAt(0)
            if item.widget():
                item.widget().hide()
                item.widget().deleteLater()
        self.row.addStretch(1)
        if before:
            lead = QLabel(before)
            lead.setObjectName("muted")
            lead.setTextFormat(Qt.TextFormat.PlainText)
            self.row.addWidget(lead, 0, Qt.AlignmentFlag.AlignVCenter)
            self.row.addSpacing(4)
        for key in keys:
            cap = QLabel(key)
            cap.setObjectName("keycap")
            cap.setTextFormat(Qt.TextFormat.PlainText)
            self.row.addWidget(cap, 0, Qt.AlignmentFlag.AlignVCenter)
        line = QLabel(words)
        line.setObjectName("muted")
        line.setTextFormat(Qt.TextFormat.PlainText)
        self.row.addSpacing(4 if keys else 0)
        self.row.addWidget(line, 0, Qt.AlignmentFlag.AlignVCenter)
        self.row.addStretch(1)
        # A layout counts new labels only once they are shown, which it does
        # later by itself; the line is measured right after this.
        for index in range(self.row.count()):
            label = self.row.itemAt(index).widget()
            if label:
                label.ensurePolished()
                label.show()
        self.row.invalidate()
        self._plain = " ".join(part for part in (before, " + ".join(keys), words) if part)
        self.setAccessibleName(self._plain)

    def text(self):
        return self._plain


class FileName(QLabel):
    """A file name that fits its width by losing the middle of its stem, so
    the end of the name and its extension stay readable
    ("workshop-inter…-03.m4a"). `text()` is always the whole name, which is
    also the tooltip. `prompt` is what it says before there is a file: a
    sentence, so it wraps instead of losing its middle."""

    def __init__(self, text="", parent=None, prompt=""):
        super().__init__(parent)
        self._full = ""
        self._prompt = prompt
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setMinimumWidth(60)
        self.setText(text)

    def setText(self, text):
        self._full = text or ""
        self.setToolTip(plain_tip(self._full))
        self.setAccessibleName(self._full)
        self._render()

    def text(self):
        return self._full

    def sizeHint(self):
        hint = super().sizeHint()
        # Wrapped, its height is the one _render claims for the width it has;
        # QLabel's own guess is for a width of its choosing.
        height = self.minimumHeight() if self.wordWrap() else hint.height()
        return QSize(self.fontMetrics().horizontalAdvance(self._full) + 4, height)

    def hasHeightForWidth(self):
        return False

    def _render(self):
        room = max(20, self.width())
        metrics = self.fontMetrics()
        full = self._full
        wraps = bool(full) and full == self._prompt
        self.setWordWrap(wraps)
        # Claimed as a minimum: the row it is in is measured before its width
        # is known, as if one line were enough.
        self.setMinimumHeight(metrics.boundingRect(
            QRect(0, 0, room, 0), int(Qt.TextFlag.TextWordWrap), full).height() if wraps else 0)
        if wraps or metrics.horizontalAdvance(full) <= room:
            shown = full
        else:
            stem, dot, ext = full.rpartition(".")
            if not dot or not stem or len(ext) > 6:
                shown = metrics.elidedText(full, Qt.TextElideMode.ElideMiddle, room)
            else:
                ext = "." + ext
                shown = metrics.elidedText(stem, Qt.TextElideMode.ElideMiddle,
                                           max(10, room - metrics.horizontalAdvance(ext))) + ext
        QLabel.setText(self, shown)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._render()


class DropZone(QFrame):
    """Where a file is chosen: dropped on it from a file manager, or picked
    with the button inside it. Emits `dropped` with the path.

    Wide, the badge, the name and the button share one row; narrower than
    STACK_BELOW the button goes under the name, so the name keeps the width.
    The zone is as tall as what it holds. In a column of its own (set_tall)
    the invitation is a bigger target, with all three in its middle one under
    the other. Once there is a file (set_loaded) the invitation is over: the
    dashes go, and the zone is the one row at every width."""

    dropped = pyqtSignal(str)
    STACK_BELOW = 400
    STACK_LOADED = 300
    TALL = 200
    DASH, GAP, RADIUS = 7, 5, 12

    def __init__(self, title, button, parent=None):
        super().__init__(parent)
        self.setObjectName("dropzone")
        self.setAcceptDrops(True)
        self.setProperty("over", False)
        self.flush = True
        self.button = button
        self.column = QVBoxLayout(self)
        self.column.setContentsMargins(CARD_PAD, 12, CARD_PAD, 12)
        self.column.setSpacing(10)
        self.column.addStretch(0)
        self.top = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.top.setSpacing(12)
        self.badge = Badge("audio", "accent", 36)
        self.top.addWidget(self.badge, 0, Qt.AlignmentFlag.AlignVCenter)
        self.title = FileName(title, prompt=title)
        self.title.setObjectName("tiletitle")
        # Under the name of a file, how long it is, once that is known.
        self.length = QLabel()
        self.length.setObjectName("meta")
        self.length.setTextFormat(Qt.TextFormat.PlainText)
        self.length.hide()
        self.words = QWidget()
        said = QVBoxLayout(self.words)
        said.setContentsMargins(0, 0, 0, 0)
        said.setSpacing(0)
        said.addWidget(self.title)
        said.addWidget(self.length)
        self.top.addWidget(self.words, 1, Qt.AlignmentFlag.AlignVCenter)
        self.top.addWidget(button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.column.addLayout(self.top)
        self.column.addStretch(0)
        self.stacked = self.tall = self.loaded = self.big = False
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        self.setMaximumHeight(180)

    def _arrange(self, stacked):
        if stacked == self.stacked:
            return
        self.stacked = stacked
        self.top.removeWidget(self.button)
        self.column.removeWidget(self.button)
        if stacked:
            self.column.insertWidget(self.column.count() - 1, self.button, 0,
                                     Qt.AlignmentFlag.AlignLeft)
        else:
            self.top.addWidget(self.button, 0, Qt.AlignmentFlag.AlignCenter)

    def set_loaded(self, loaded):
        """Whether the zone holds a file rather than the invitation to one."""
        if loaded != self.loaded:
            self.loaded = loaded
            self._shape()
            self.update()

    def set_length(self, seconds=0):
        """How long the file is, or nothing while it cannot be told."""
        self.length.setText(clock(round(seconds)) if seconds else "")
        self.length.setVisible(bool(seconds))

    def set_tall(self, tall):
        """In a column of its own, or over what the file turns into."""
        if tall != self.tall:
            self.tall = tall
            self._shape()

    def _stacks(self):
        """Whether the button goes under the name: a file's name says enough
        in less room than the invitation, which wraps."""
        return not self.big and self.width() < (self.STACK_LOADED if self.loaded
                                                else self.STACK_BELOW)

    def _shape(self):
        big = self.tall and not self.loaded
        if big == self.big:
            self._restack()
            return
        self.big = big
        self._arrange(self._stacks())
        self.top.setDirection(QBoxLayout.Direction.TopToBottom if big
                              else QBoxLayout.Direction.LeftToRight)
        self.top.setStretchFactor(self.words, 0 if big else 1)
        for part in (self.badge, self.button):
            self.top.setAlignment(part, Qt.AlignmentFlag.AlignCenter)
        self.top.setAlignment(self.words, Qt.AlignmentFlag(0) if big
                              else Qt.AlignmentFlag.AlignVCenter)
        self.title.setAlignment(Qt.AlignmentFlag.AlignCenter if big else
                                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        for index in (0, self.column.count() - 1):
            self.column.setStretch(index, 1 if big else 0)
        self.setMinimumHeight(self.TALL if big else 0)
        self.setMaximumHeight(self.TALL if big else 180)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed if big
                           else QSizePolicy.Policy.Maximum)

    def paintEvent(self, _event):
        """The outline by hand: a dashed border in the stylesheet has solid
        corners and joints that do not meet. The dashes are stretched a little
        so that a whole number of them goes round."""
        colors = colors_for(self)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        over, pen = self.property("over"), QPen(QColor(colors["outline"]), 1.6)
        outline = QPainterPath()
        outline.addRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), self.RADIUS, self.RADIUS)
        if over:
            pen.setColor(QColor(colors["accent"]))
        elif self.loaded:
            pen = QPen(QColor(colors["border"]), 1)
        if not self.loaded:
            step = self.DASH + self.GAP
            fit = outline.length() / max(1, round(outline.length() / step)) / step / pen.widthF()
            pen.setCapStyle(Qt.PenCapStyle.FlatCap)
            pen.setDashPattern([self.DASH * fit, self.GAP * fit])
        painter.setPen(pen)
        painter.setBrush(QColor(colors["tint" if over else "surface"]))
        painter.drawPath(outline)
        painter.end()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._stacks() != self.stacked:
            # After this resize has been handled, and from the width the
            # zone has by then: moving the button changes the zone's height,
            # which asks the parent to lay out again.
            QTimer.singleShot(0, self._restack)

    def _restack(self):
        self._arrange(self._stacks())

    def _paths(self, event):
        mime = event.mimeData()
        if not mime.hasUrls():
            return []
        return [url.toLocalFile() for url in mime.urls() if url.isLocalFile()]

    def _over(self, on):
        self.setProperty("over", on)
        self.update()

    def dragEnterEvent(self, event):
        if self._paths(event):
            event.acceptProposedAction()
            self._over(True)

    def dragLeaveEvent(self, event):
        self._over(False)
        super().dragLeaveEvent(event)

    def dropEvent(self, event):
        self._over(False)
        paths = self._paths(event)
        if paths:
            event.acceptProposedAction()
            self.dropped.emit(paths[0])

    def accept_drops(self, widget):
        """Let `widget` (the pane around the zone) take a dropped file as
        well, lighting the zone up while one is held over it."""
        widget.setAcceptDrops(True)
        widget.installEventFilter(self)

    def eventFilter(self, watched, event):
        kind = event.type()
        if kind == QEvent.Type.DragEnter:
            self.dragEnterEvent(event)
            return event.isAccepted()
        if kind == QEvent.Type.DragMove:
            if self._paths(event):
                event.acceptProposedAction()
                return True
        if kind == QEvent.Type.DragLeave:
            self._over(False)
        if kind == QEvent.Type.Drop:
            self.dropEvent(event)
            return True
        return super().eventFilter(watched, event)


# ---- dialogs ----------------------------------------------------------------

def dialog_buttons(*buttons, link=None):
    """A dialog's footer, the same in every window: what leaves it first, the
    primary action at the right end, and a `link` at the left. Built by hand
    rather than with a QDialogButtonBox, whose order follows the desktop."""
    row = QHBoxLayout()
    row.setSpacing(BUTTON_GAP)
    if link is not None:
        row.addWidget(link)
    row.addStretch(1)
    for button in buttons:
        row.addWidget(button)
    return row


# ---- forms ------------------------------------------------------------------

class FieldRow(QWidget):
    """A field with the buttons that fill it: beside it where that leaves the
    field `least` of the width, and otherwise on a line of their own under it."""

    def __init__(self, field, *buttons, least=200, parent=None):
        super().__init__(parent)
        self.field, self.buttons, self.least = field, buttons, least
        self.box = QBoxLayout(QBoxLayout.Direction.LeftToRight, self)
        self.box.setContentsMargins(0, 0, 0, 0)
        self.box.setSpacing(6)
        self.box.addWidget(field, 1)
        line = QHBoxLayout()
        line.setSpacing(6)
        for button in buttons:
            line.addWidget(button)
        line.addStretch(0)
        self.line = line
        self.box.addLayout(line)

    def under(self):
        return self.box.direction() == QBoxLayout.Direction.TopToBottom

    def minimumSizeHint(self):
        # The width of the arrangement that needs less, or the row could never
        # be made narrow enough to take it.
        hint = super().minimumSizeHint()
        return QSize(max(self.field.minimumSizeHint().width(), self.line.minimumSize().width()),
                     hint.height())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        QTimer.singleShot(0, self._fit)

    def _fit(self):
        room = self.width() - self.line.sizeHint().width() - self.box.spacing()
        under = room < self.least
        if under != self.under():
            self.box.setDirection(QBoxLayout.Direction.TopToBottom if under
                                  else QBoxLayout.Direction.LeftToRight)
            self.line.setStretch(self.line.count() - 1, 1 if under else 0)
            relayout(self)


class DurationBox(QSpinBox):
    """Seconds, said the way a person would: "5 min", "1 min 30 s", "45 s".
    The arrows go by whole minutes from a minute up and by quarters of one
    under it. A number typed without a unit is minutes, as the box shows it,
    and seconds after minutes: "1 min 30" is a minute and a half, as is "1.5".
    A length that is out of range becomes the nearest one allowed, and words
    that say none leave the length that was there before the typing."""

    # No more digits than any length of time needs, so a pasted wall of them
    # is refused instead of being worked out.
    PART = re.compile(r"\s*(\d{1,6}(?:[.,]\d{1,3})?)(?!\d)\s*([^\W\d_]*)\.?\s*")
    MINUTES = {"m", "min", "mins", "minute", "minutes", "dk", "dakika"}
    SECONDS = {"s", "sec", "secs", "second", "seconds", "sn", "saniye"}

    def __init__(self, parent=None):
        super().__init__(parent)
        self._before = None
        self.lineEdit().textEdited.connect(self._typing)
        self.editingFinished.connect(self._typed)

    def _typing(self):
        """The first digits typed are a length of their own ("30" on the way
        to "30 seconds"), so what the box held before them is remembered."""
        if self._before is None:
            self._before = self.value()

    def _typed(self):
        self._before = None

    def interpretText(self):
        super().interpretText()
        self._typed()

    def textFromValue(self, value):
        minutes, seconds = divmod(value, 60)
        return " ".join(part for part in (
            t("{minutes} min", minutes=minutes) if minutes else "",
            t("{seconds} s", seconds=seconds) if seconds or not minutes else "") if part)

    def _seconds(self, text):
        """The seconds `text` says, or None where it says nothing yet."""
        total, at, said = 0, 0, ""
        while at < len(text):
            part = self.PART.match(text, at)
            if part is None:
                return None
            # The dot casefold leaves behind the "i" of a Turkish capital.
            unit = part.group(2).casefold().replace("\u0307", "") or ("s" if said else "m")
            size = 60 if unit in self.MINUTES else 1 if unit in self.SECONDS else 0
            # Minutes, then seconds, each once.
            if not size or said == "seconds" or (said and size == 60):
                return None
            said = "minutes" if size == 60 else "seconds"
            total += float(part.group(1).replace(",", ".")) * size
            at = part.end()
        return round(total) if said else None

    def valueFromText(self, text):
        seconds = self._seconds(text)
        if seconds is None:
            return self.value() if self._before is None else self._before
        return seconds

    def fixup(self, text):
        return self.textFromValue(
            max(self.minimum(), min(self.maximum(), self.valueFromText(text))))

    def validate(self, text, position):
        seconds = self._seconds(text)
        if seconds is not None and self.minimum() <= seconds <= self.maximum():
            return QValidator.State.Acceptable, text, position
        return QValidator.State.Intermediate, text, position

    def stepBy(self, steps):
        value = self.value()
        for _ in range(abs(steps)):
            if steps > 0:
                step = 60 if value >= 60 else 15
                value = (value // step + 1) * step
            else:
                step = 60 if value > 60 else 15
                value = (value - 1) // step * step
        self.setValue(value)
        self._before = None
        self.selectAll()


def under(field, *notes):
    """`field` with what belongs to it (a status line, a note) right under it
    in the field column, so a line about one row is never read as another's.
    Hidden notes take no room."""
    holder = QWidget()
    holder.setProperty("under", True)
    column = QVBoxLayout(holder)
    column.setContentsMargins(0, 0, 0, 0)
    column.setSpacing(5)
    for item in (field, *notes):
        column.addWidget(item)
    return holder


class KeyRecorder(QObject):
    """Lets a combination be pressed in a box that can also be typed in: with
    a modifier held, or a function key alone, the keys are written the way
    Dikte stores them ("Ctrl+Alt+Space") instead of reaching the box. Plain
    letters are typed as ever, for a combination the desktop keeps to itself
    and never hands over, and copying and pasting text goes on working.
    `accepts` says whether this system can bind one."""

    EDITING = (QKeySequence.StandardKey.Copy, QKeySequence.StandardKey.Cut,
               QKeySequence.StandardKey.Paste, QKeySequence.StandardKey.SelectAll,
               QKeySequence.StandardKey.Undo)

    NAMES: ClassVar[dict] = {
        Qt.Key.Key_Space: "Space", Qt.Key.Key_Return: "Enter", Qt.Key.Key_Enter: "Enter",
        Qt.Key.Key_Insert: "Insert", Qt.Key.Key_Delete: "Delete", Qt.Key.Key_Home: "Home",
        Qt.Key.Key_End: "End", Qt.Key.Key_PageUp: "PgUp", Qt.Key.Key_PageDown: "PgDown",
        Qt.Key.Key_Up: "Up", Qt.Key.Key_Down: "Down", Qt.Key.Key_Left: "Left",
        Qt.Key.Key_Right: "Right", Qt.Key.Key_Backspace: "Backspace"}

    def __init__(self, box, accepts):
        super().__init__(box)
        self.box, self.accepts = box, accepts
        box.lineEdit().installEventFilter(self)

    @classmethod
    def words(cls, key, modifiers, mac=None):
        """The combination as text, or "" for keys that are typing."""
        mac = sys.platform == "darwin" if mac is None else mac
        held = Qt.KeyboardModifier
        # Qt swaps the two on a Mac: its Control is the Command key.
        order = (((held.ControlModifier, "Cmd"), (held.MetaModifier, "Ctrl"),
                  (held.AltModifier, "Option"), (held.ShiftModifier, "Shift")) if mac else
                 ((held.MetaModifier, "Meta"), (held.ControlModifier, "Ctrl"),
                  (held.AltModifier, "Alt"), (held.ShiftModifier, "Shift")))
        parts = [name for flag, name in order if modifiers & flag]
        function = Qt.Key.Key_F1 <= key <= Qt.Key.Key_F12
        if function:
            name = f"F{key - Qt.Key.Key_F1 + 1}"
        elif Qt.Key.Key_0 <= key <= Qt.Key.Key_9 or Qt.Key.Key_A <= key <= Qt.Key.Key_Z:
            name = chr(key)
        else:
            name = cls.NAMES.get(key, "")
        if not name or not function and not [part for part in parts if part != "Shift"]:
            return ""
        return "+".join([*parts, name])

    def eventFilter(self, field, event):
        if event.type() not in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress):
            return False
        if any(event.matches(standard) for standard in self.EDITING):
            return False
        combo = self.words(event.key(), event.modifiers())
        if not combo or not self.accepts(combo):
            return False
        event.accept()
        if event.type() == QEvent.Type.KeyPress:
            self.box.setCurrentText(combo)
        return True


def body_sized(widget):
    """Give `widget` the size of the interface's text now, for a width that is
    measured while a page is built: the stylesheet that sets the size reaches
    it only once the page is in its window."""
    font = widget.font()
    font.setPointSizeF(max(theme.BODY_POINTS, font.pointSizeF()))
    widget.setFont(font)
    return widget


def room_for_bold(button):
    """Room for the button's words in the heavier weight they take while it is
    checked: Qt sizes it for the regular one, and the end would be cut."""
    body_sized(button)
    regular = button.fontMetrics().horizontalAdvance(button.text())
    font = button.font()
    font.setWeight(QFont.Weight.DemiBold)
    bold = QFontMetrics(font).horizontalAdvance(button.text())
    button.setMinimumWidth(button.sizeHint().width() + max(0, bold - regular) + 4)


def _span_unlabelled(form):
    """Turn every row of `form` that has no label text into a spanning row."""
    row = 0
    while row < form.rowCount():
        label = form.itemAt(row, QFormLayout.ItemRole.LabelRole)
        field = form.itemAt(row, QFormLayout.ItemRole.FieldRole)
        text = label.widget().text() if label is not None and isinstance(
            label.widget(), QLabel) else None
        if field is not None and (label is None or text == ""):
            visible = form.isRowVisible(row)
            taken = form.takeRow(row)
            if taken.labelItem is not None and taken.labelItem.widget() is not None:
                taken.labelItem.widget().hide()
                taken.labelItem.widget().deleteLater()
            item = taken.fieldItem
            if item.widget() is not None:
                # A widget keeps its own visibility through the move. Hiding
                # the row instead would pin it hidden, and a widget that later
                # shows itself (a status line with something to say) would then
                # float outside the layout at a stale position.
                widget = item.widget()
                # The taken item has to go first. While it lives, Qt still
                # counts it as the widget's own, and the new one never hears
                # that the widget grew: an "Edit instructions" disclosure
                # opened later stays squeezed into the closed row's height.
                sip.delete(item)
                form.insertRow(row, widget)
            elif item.layout() is not None:
                form.insertRow(row, item.layout())
                form.setRowVisible(row, visible)
        row += 1


def align_form(forms):
    """One label column for `forms` (a section's form and those nested in
    it): unlabelled rows span, and every label gets one width (label_column).
    Returns that width."""
    for form in forms:
        _span_unlabelled(form)
    return label_column(forms)


def label_column(forms):
    """Every label of `forms` as wide as the longest one, wrapping past
    LABEL_MAX. Returns that width."""
    labels = []
    for form in forms:
        for row in range(form.rowCount()):
            item = form.itemAt(row, QFormLayout.ItemRole.LabelRole)
            if item is not None and isinstance(item.widget(), QLabel):
                labels.append(item.widget())
    if not labels:
        return 0
    width = min(LABEL_MAX, max(body_sized(label).sizeHint().width() for label in labels))
    for label in labels:
        label.setWordWrap(True)
        label.setFixedWidth(width)
    return width


WEB_SCHEMES = ("http", "https")


def guard_links(browser):
    """Let a rendered document open only web links.

    The minutes are written by a model and can carry any link it was talked
    into producing; Qt would hand any scheme to the desktop (smb:, search-ms:,
    custom protocol handlers). Links are opened here instead, and only when
    they point at the web."""
    from PyQt6.QtGui import QDesktopServices

    browser.setOpenLinks(False)
    browser.setOpenExternalLinks(False)

    def follow(url):
        if url.scheme().lower() in WEB_SCHEMES:
            QDesktopServices.openUrl(url)

    browser.anchorClicked.connect(follow)
    return browser
