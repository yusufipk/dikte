"""The two editors behind the dictionary and the writing profiles in Settings.

Kept out of settings_ui.py, which is long enough, and built the way the rest of
that window expects: each editor holds its own working copy, is read into the
form by load() and written back by store() when the window's Apply runs, and
reports what it holds through values() so the window can tell that something
is unsaved. The boxes inside an editor are marked as the editor's own (owned()),
because a search field or the box showing the selected profile changes without
anything having been edited.
"""

import copy
import itertools
import threading

from PyQt6.QtCore import QEvent, QObject, QPoint, QRect, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog,
    QFormLayout, QHBoxLayout, QInputDialog,
    QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPlainTextEdit,
    QPushButton, QScrollArea, QStyledItemDelegate, QToolButton, QVBoxLayout, QWidget,
)

from . import dictionary
from . import frontapp
from . import profiles
from . import widgets
from .i18n import t

_OWNED = "dikte_editor"

# The rows the list of profiles shows before it scrolls: stacked, and the
# least it asks for beside the editor, whose height it otherwise takes.
LIST_ROWS = 6
SIDE_ROWS = 4
# How much of the editor comes into view when a profile is picked above it.
OPENED = 230
# Between two boxes side by side, as on the other pages (widgets.Columns).
PAIR_GAP = 22
# The stretch of a part that takes the room up to its own maximum, over the 1
# of the empty space after it, which gets the rest.
FILL = 1000

# What each preference value is called on screen.
STYLE_LABELS = {
    "formality": ("Formality", {"casual": "Casual", "neutral": "Neutral",
                                "formal": "Formal"}),
    "sentences": ("Sentence length", {"short": "Short", "long": "Longer"}),
    "punctuation": ("Punctuation", {"minimal": "Light",
                                    "expressive": "Expressive"}),
    "brevity": ("Shorten the text", {"concise": "Yes", "complete": "No"}),
}


class _Relay(QObject):
    """Where a program lookup reports back. One for the whole application and
    never deleted, so a thread finishing after its editor has gone emits on
    something that still exists; the editor's own connection goes with it."""

    found = pyqtSignal(object, str)
    # A question's number, the program in front, and its title when it is a
    # browser: what Add site reads after its countdown.
    titled = pyqtSignal(object, str, str)
    # Whether GNOME's Window Calls extension answered, once it has been asked.
    probed = pyqtSignal(object)


_RELAY = []
# Whether the GNOME extension has been asked about in this session.
_PROBE = {"started": False}
# Every question asked, numbered across all editors: an address can be reused
# by a new editor, a number from this never is.
_QUESTIONS = itertools.count(1)


def _relay():
    if not _RELAY:
        _RELAY.append(_Relay())
    return _RELAY[0]


def owned(widget):
    """Whether a box belongs to one of these editors rather than to the form."""
    while widget is not None:
        if widget.property(_OWNED):
            return True
        widget = widget.parentWidget()
    return False


def _label(text):
    label = QLabel(text)
    label.setWordWrap(True)
    label.setTextFormat(Qt.TextFormat.PlainText)
    return label


def _muted(text=""):
    label = _label(text)
    label.setObjectName("muted")
    return label


def _row(*widgets):
    row = QHBoxLayout()
    for widget in widgets:
        row.addWidget(widget)
    row.addStretch()
    return row


# Programs whose own spelling a capital letter does not give.
_PROGRAMS = {"kmail": "KMail", "code": "VS Code", "vscode": "VS Code", "libreoffice": "LibreOffice",
             "whatsapp": "WhatsApp", "gimp": "GIMP", "phpstorm": "PhpStorm", "pycharm": "PyCharm"}


def program_title(name):
    """What a program is called by its name in the process list
    ("telegram-desktop" is Telegram), for a list to be read rather than
    matched against."""
    short = name.strip()
    if short.lower().endswith(".exe"):
        short = short[:-4]
    if short.count(".") > 1:  # org.kde.kate
        short = short.rsplit(".", 1)[1]
    for tail in ("-desktop", "-bin", "-stable"):
        short = short.removesuffix(tail)
    if short.lower() in _PROGRAMS:
        return _PROGRAMS[short.lower()]
    # One with capitals of its own already says how it is written.
    return short if short != short.lower() else short[:1].upper() + short[1:]


def style_summary(style):
    """"Formality: Casual, Sentence length: Short", for a set of preferences."""
    parts = []
    for key, (title, values) in STYLE_LABELS.items():
        if key in style:
            parts.append(t("{name}: {value}", name=t(title),
                           value=t(values[style[key]])))
    return ", ".join(parts)


# --- the dictionary ---------------------------------------------------------

class EntryDialog(QDialog):
    """One dictionary record, in the words and the order of the list: the
    word as it should be written, and what is heard for it. `record` gives it
    back the way it is stored, where the heard form is the term and the word
    its spelling."""

    def __init__(self, parent=None, term="", spelling=""):
        super().__init__(parent)
        title = t("Edit word") if term else t("Add a word")
        self.setWindowTitle(title)
        column = QVBoxLayout(self)
        column.setContentsMargins(*[widgets.DIALOG_PAD] * 4)
        column.setSpacing(10)
        heading = QLabel(title)
        heading.setObjectName("editortitle")
        column.addWidget(heading)
        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        form.setVerticalSpacing(9)
        form.setHorizontalSpacing(14)
        column.addLayout(form)
        self._given = (term, spelling)
        self.word = QLineEdit(spelling or term)
        self.word.setPlaceholderText(t("e.g. Dikte"))
        self.heard = QLineEdit(term if spelling not in ("", term) else "")
        self.heard.setPlaceholderText(t("Optional"))
        self.heard.setToolTip(t(
            "Only for a word that keeps coming out wrong: what is written now. "
            "The cleanup model is told to write the word above instead."))
        self._shown = (self.word.text(), self.heard.text())
        form.addRow(t("Word"), self.word)
        form.addRow(t("When heard as"), self.heard)
        self.cancel_button = QPushButton(t("Cancel"))
        self.cancel_button.setAutoDefault(False)
        self.cancel_button.clicked.connect(self.reject)
        self.save_button = QPushButton(t("Save"))
        self.save_button.setObjectName("primary")
        self.save_button.setDefault(True)
        self.save_button.clicked.connect(self.accept)
        self.button_row = widgets.dialog_buttons(self.cancel_button, self.save_button)
        column.addSpacing(12)
        column.addLayout(self.button_row)
        self.setMinimumWidth(420)

    def record(self):
        """(term, spelling) as the dictionary stores them."""
        word, heard = self.word.text(), self.heard.text()
        if (word, heard) == self._shown:
            return self._given
        if heard.strip() and word.strip():
            return heard, word
        return (word if word.strip() else heard), ""


class _Heads(QWidget):
    """What the two columns of an inline list hold, over them: the first is as
    wide as the delegate makes it (RowDelegate.COLUMN)."""

    def __init__(self, first, second, inset, parent=None):
        super().__init__(parent)
        self.inset = inset
        row = QHBoxLayout(self)
        row.setContentsMargins(inset, 4, inset, 0)
        row.setSpacing(0)
        self.first = QLabel(first)
        for label in (self.first, QLabel(second)):
            label.setObjectName("meta")
            row.addWidget(label, 0 if label is self.first else 1)

    def resizeEvent(self, event):
        self.first.setFixedWidth(int((self.width() - 2 * self.inset)
                                     * widgets.RowDelegate.COLUMN))
        super().resizeEvent(event)


class DictionaryEditor(QWidget):
    """The personal dictionary as a list of records, with learning's switch."""

    changed = pyqtSignal()

    FILTERS = (("All", ""), ("Auto-added", dictionary.AUTO),
               ("Manually added", dictionary.MANUAL))
    # The rows the list grows to before it scrolls, in a window with room for
    # them: its share of the height the page has, and never fewer than the
    # least. Past that it ends half way down a row.
    MIN_ROWS, MAX_ROWS = 5, 10
    SHARE = 0.5
    # How far the marked row reaches past the words on either side: the list's
    # edge and the padding of its rows. Everything else is set in by as much,
    # so all of it starts at one x.
    INSET = widgets.RowDelegate.PAD_H + 2

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setProperty(_OWNED, True)
        self._entries = []
        self._loaded = []
        self._cleared = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        inset = (self.INSET, 0, self.INSET, 0)
        # One sentence on screen; how it is used is in the tooltip.
        intro = _label(t("Names and terms you use; they help transcription and cleanup."))
        intro.setToolTip(t(
            "Names and terms you say often. They go to the transcription model "
            "as a hint, and to the cleanup model as a glossary, so it can "
            "repair the ones that still come out wrong. Every profile uses "
            "the same dictionary, and so do audio files and meetings."))
        intro.setContentsMargins(*inset)
        layout.addWidget(intro)

        self.search = QLineEdit()
        self.search.setPlaceholderText(t("Search"))
        widgets.clearable(self.search, t("Clear search"))
        self.search.textChanged.connect(self._show)
        self.filter = QComboBox()
        for label, value in self.FILTERS:
            self.filter.addItem(t(label), value)
        self.filter.currentIndexChanged.connect(self._show)
        # In a small window the search keeps room for a word, and the filter
        # shows its choice shortened.
        self.search.setMinimumWidth(150)
        self.filter.setMinimumWidth(100)
        self.filter.view().setMinimumWidth(self.filter.sizeHint().width())
        widgets.ElidedCombo(self.filter)
        # One way in, in the words it has before the first one too. Each row
        # edits and deletes itself; the one action over all of them waits
        # under More.
        self.add_button = widgets.GlyphAction("plus", t("Add a word"))
        self.add_button.clicked.connect(self._add)
        more = self.more_button = widgets.GlyphButton("more", t("More"))
        more.setObjectName("more")
        more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = widgets.Menu(more, button=more)
        self.clear_auto_button = menu.addAction(t("Clear auto-learned"))
        self.clear_auto_button.triggered.connect(self.clear_auto)
        more.setMenu(menu)
        self.toolbar = QWidget()
        top = QHBoxLayout(self.toolbar)
        top.setContentsMargins(self.INSET, 6, self.INSET, 0)
        top.setSpacing(6)
        top.addWidget(self.search, 1)
        top.addWidget(self.filter)
        top.addWidget(self.add_button)
        top.addWidget(more)
        layout.addWidget(self.toolbar)

        # One line each: the word as it is written, what it is heard as in a
        # column of its own, named over the list, and at the end whether it
        # was learned.
        self.heads = _Heads(t("Word"), t("When heard as"), self.INSET)
        layout.addWidget(self.heads)
        self.list = widgets.row_list(QListWidget(), lines=1, actions=(
            ("edit", t("Edit…"), self._edit_row),
            ("trash", t("Delete"), self._delete_row)), badges=False, inline=True)
        self.list.itemDelegate().resting = True
        self.max_rows = self.MAX_ROWS
        self.list.setProperty("card", False)  # the box around it is the one frame
        self.list.setAccessibleName(t("Dictionary"))
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.list.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.list.itemDoubleClicked.connect(lambda *_: self._edit())
        delete_key = QShortcut(QKeySequence.StandardKey.Delete, self.list)
        delete_key.setContext(Qt.ShortcutContext.WidgetShortcut)
        delete_key.activated.connect(self.delete_selected)
        self.fades = widgets.EdgeFades(self.list)
        self.list.currentItemChanged.connect(self._reveal)
        self._viewport = None
        layout.addWidget(self.list)
        self.empty = _muted(t("No results."))
        self.empty.setContentsMargins(*inset)
        layout.addWidget(self.empty)
        # With no word at all there is nothing to search: one way in, said.
        self.first_row = QWidget()
        first = QHBoxLayout(self.first_row)
        first.setContentsMargins(self.INSET, 6, self.INSET, 6)
        self.first = widgets.GlyphAction("plus", t("Add a word"))
        self.first.clicked.connect(self._add)
        first.addWidget(self.first)
        first.addStretch(1)
        layout.addWidget(self.first_row)

        self.learning = QCheckBox(t("Learn names and terms from my dictations"))
        self.learning.toggled.connect(lambda *_: self.changed.emit())
        learn = QHBoxLayout()
        learn.setContentsMargins(self.INSET, 10, self.INSET, 0)
        learn.addWidget(self.learning, 1)
        layout.addLayout(learn)
        layout.addStretch(1)
        self.column = layout
        self.learning.setToolTip(t("Learns after three dictations, on this computer.") + " " + t(
            "Only ordinary dictations are read, and only once they have been "
            "cleaned up and finished without a warning: never meetings, files, "
            "the assistant, translations, the clipboard or other programs. A name "
            "written with a capital in the middle of a sentence is added after "
            "it has come through three dictations unchanged, marked Auto. So is a "
            "misheard word the cleanup puts right the same way three times "
            "(Klod Kod to Claude Code), with what it was heard as. Until then "
            "what is being counted is kept in the dictionary file. A learned "
            "entry you delete is not learned again. The learning runs on this "
            "computer; what it adds is sent to the models with the rest of the "
            "dictionary."))

    # ---- the form ---------------------------------------------------------

    def load(self, conf):
        self._entries = dictionary.records(conf)
        self._loaded = [dict(r) for r in self._entries]
        self._cleared = False
        self.learning.setChecked(bool(conf["dictionary_learning"]))
        self._show()

    def values(self):
        return [[(r["term"], r["spelling"], r["source"]) for r in self._entries],
                self.learning.isChecked()]

    def store(self, conf):
        """Put the edits into `conf`. Returns what commit() writes once the
        window has saved config.json, or None when the records are unchanged:
        an Apply that edited nothing leaves the dictionary as it was stored,
        down to the commas."""
        conf["dictionary_learning"] = self.learning.isChecked()
        # The names still being counted are words out of dictations, kept
        # only for learning: they go when learning is off, or when the user
        # cleared what it learned.
        forget = self._cleared or not self.learning.isChecked()
        if self._entries == self._loaded:
            return (None, forget)
        return (dictionary.save(conf, self._entries, self._loaded), forget)

    @staticmethod
    def commit(stored):
        if stored is None:
            return
        pending, forget = stored
        if pending is not None:
            dictionary.write(pending, forget)
        elif forget:
            dictionary.forget_pending()

    # ---- editing ----------------------------------------------------------

    def entries(self):
        return list(self._entries)

    def add_entry(self, term, spelling="", source=dictionary.MANUAL):
        """Add one record per comma-separated piece; False when nothing was
        added because each one is already there."""
        added = False
        for piece in dictionary.split(term) or []:
            record = dictionary.entry(piece, spelling, source)
            if record is None or self._index(record["term"]) is not None:
                continue
            self._entries.append(record)
            added = True
        if added:
            self._show()
            self.changed.emit()
        return added

    def edit_entry(self, index, term, spelling=""):
        """Correct a record. A record the user corrected is theirs now, so an
        Auto mark is taken off it."""
        record = dictionary.entry(term, spelling)
        if record is None or not 0 <= index < len(self._entries):
            return False
        old = self._entries[index]
        if (old["term"], old["spelling"]) == (record["term"], record["spelling"]):
            return True
        # Only a change of word can collide: two equal terms migrated from the
        # old text stay editable, each one on its own.
        renamed = dictionary.fold(record["term"]) != dictionary.fold(old["term"])
        if renamed and self._index(record["term"], skip=index) is not None:
            return False
        record["breaks"] = old.get("breaks", 0)
        self._entries[index] = record
        self._show()
        self.changed.emit()
        return True

    def delete_entries(self, indexes):
        """Remove records. A line break that stood before one moves on to the
        record after it, so deleting a word does not join two lines."""
        doomed = set(indexes)
        kept, carry = [], 0
        for i, record in enumerate(self._entries):
            if i in doomed:
                carry = max(carry, record.get("breaks", 0))
                continue
            if carry and kept:
                record = dict(record, breaks=max(record.get("breaks", 0), carry))
            carry = 0
            kept.append(record)
        if kept:
            kept[0] = dict(kept[0], breaks=0)
        self._entries = kept
        self._show()
        self.changed.emit()

    def delete_selected(self):
        self.delete_entries(self._selected())

    def clear_auto(self):
        if not any(r["source"] == dictionary.AUTO for r in self._entries):
            return
        self._entries = dictionary.clear_auto(self._entries)
        self._cleared = True
        self._show()
        self.changed.emit()

    def _index(self, term, skip=None):
        """The first other record with this term, folded the way the
        dictionary folds it (Turkish's dotted I included)."""
        key = dictionary.fold(term)
        for i, record in enumerate(self._entries):
            if i != skip and dictionary.fold(record["term"]) == key:
                return i
        return None

    def _selected(self):
        return sorted(item.data(Qt.ItemDataRole.UserRole)
                      for item in self.list.selectedItems())

    def _edit_row(self, row):
        """The pencil on a row: edit that one, whatever else is selected."""
        item = self.list.item(row)
        if item is not None:
            self.list.clearSelection()
            item.setSelected(True)
            self._edit()

    def _delete_row(self, row):
        item = self.list.item(row)
        if item is not None:
            self.delete_entries([item.data(Qt.ItemDataRole.UserRole)])

    def _add(self):
        dialog = EntryDialog(self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.add_entry(*dialog.record())

    def _edit(self):
        chosen = self._selected()
        if not chosen:
            return
        record = self._entries[chosen[0]]
        dialog = EntryDialog(self, record["term"], record["spelling"])
        if dialog.exec() == QDialog.DialogCode.Accepted:
            if not self.edit_entry(chosen[0], *dialog.record()):
                QMessageBox.information(self, t("Dictionary"), t(
                    "That word is already in the dictionary."))

    def visible(self):
        """The records the search and the filter let through, as indexes."""
        needle = self.search.text().strip().casefold()
        wanted = self.filter.currentData() or ""
        out = []
        for i, record in enumerate(self._entries):
            if wanted and record["source"] != wanted:
                continue
            if needle and needle not in record["term"].casefold() \
                    and needle not in record["spelling"].casefold():
                continue
            out.append(i)
        return out

    @staticmethod
    def describe(record):
        """What a row says after the word it writes: what is heard for it,
        when that is something else."""
        return record["term"] if record["spelling"] not in ("", record["term"]) else ""

    def _show(self, *_):
        shown = self.visible()
        self.list.clear()
        for index in shown:
            record = self._entries[index]
            written = record["spelling"] or record["term"]
            meta = self.describe(record)
            # By hand is what an entry is unless it says otherwise; only the
            # learned ones carry a mark.
            tag = t("Auto") if record["source"] == dictionary.AUTO else ""
            item = QListWidgetItem(widgets.meta_line(written, meta, tag))
            item.setData(Qt.ItemDataRole.UserRole, index)
            item.setData(widgets.BODY_ROLE, written)
            item.setData(widgets.META_ROLE, meta)
            item.setData(widgets.TAG_ROLE, tag)
            item.setToolTip(widgets.plain_tip(f"{meta} \u2192 {written}" if meta else written))
            self.list.addItem(item)
        self.heads.setVisible(any(self.describe(self._entries[index]) for index in shown))
        self.clear_auto_button.setEnabled(
            any(r["source"] == dictionary.AUTO for r in self._entries))
        self.toolbar.setVisible(bool(self._entries))
        self.first_row.setVisible(not self._entries)
        self.empty.setVisible(bool(self._entries) and not shown)
        self.list.setVisible(bool(shown))
        QTimer.singleShot(0, self._fit)

    def set_max_rows(self, rows):
        """How many rows the list shows before it scrolls, or 0 for as many
        as the height it is given has room for."""
        if rows != self.max_rows:
            self.max_rows = rows
            self._fit()

    def _fit(self):
        """As tall as its rows, up to max_rows of them or what the window has
        room for; past that it scrolls."""
        try:
            fills = not self.max_rows and self.list.count() > 0
            self.column.setStretchFactor(self.list, 1 if fills else 0)
            self.column.setStretch(self.column.count() - 1, 0 if fills else 1)
            if fills:
                self.list.setMinimumHeight(180)
                self.list.setMaximumHeight(16777215)
                return
            rows = [self.list.sizeHintForRow(i) for i in range(self.list.count())]
            most = self.max_rows
            if self._viewport is not None and rows:
                fitting = int(self._viewport.height() * self.SHARE / max(1, rows[0]))
                most = min(most, max(self.MIN_ROWS, fitting))
            # Half of the next row, under the fade, says that it scrolls.
            more = rows[most] // 2 if len(rows) > most else 0
            height = self.list.frameWidth() * 2 + sum(rows[:most]) + more
            if self.list.height() != height or self.list.minimumHeight() != height:
                self.list.setFixedHeight(height)
                # The boxes around it keep the height it had otherwise, and
                # what stands under it would lie over its last row.
                widgets.relayout(self)
        except RuntimeError:
            pass  # the editor went while the timer ran

    def showEvent(self, event):
        super().showEvent(event)
        area = self.parentWidget()
        while area is not None and not isinstance(area, QScrollArea):
            area = area.parentWidget()
        if area is not None and self._viewport is None:
            self._viewport = area.viewport()
            self._viewport.installEventFilter(self)
            self._fit()

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Resize and event.size().height() != event.oldSize().height():
            QTimer.singleShot(0, self._fit)
        return super().eventFilter(watched, event)

    def _reveal(self, item, _old=None):
        """The row picked with the keyboard clear of the faded edges. Under
        the mouse the rows stay put, for the second half of a double click."""
        if item is not None and not QApplication.mouseButtons():
            QTimer.singleShot(0, self._reveal_current)

    def _reveal_current(self):
        try:
            item = self.list.currentItem()
            if item is not None:
                self.fades.reveal(self.list.visualItemRect(item))
        except RuntimeError:
            pass  # the editor went while the timer ran


# --- the profiles -----------------------------------------------------------

class _RemovableDelegate(QStyledItemDelegate):
    """List rows with an x at the right end that removes the row.

    The text stays editable in place (double-click); only a press on the x
    removes, so a slip of the mouse on the text does nothing.
    """

    SIZE = 18

    def __init__(self, view, remove):
        super().__init__(view)
        self.view = view
        self.remove = remove

    def _cross(self, rect):
        return QRect(rect.right() - self.SIZE - 6,
                     rect.center().y() - self.SIZE // 2, self.SIZE, self.SIZE)

    def paint(self, painter, option, index):
        super().paint(painter, option, index)
        if not self.view.isEnabled():
            return
        colors = widgets.colors_for(self.view)
        painter.drawPixmap(self._cross(option.rect),
                           widgets.glyph_pixmap("close", colors["muted"], self.SIZE))

    def eventFilter(self, viewport, event):
        if event.type() == QEvent.Type.MouseButtonPress:
            index = self.view.indexAt(event.position().toPoint())
            if index.isValid() and self._cross(self.view.visualRect(index)).contains(
                    event.position().toPoint()):
                self.remove(index.row())
                return True
        return super().eventFilter(viewport, event)



class ProfilesEditor(QWidget):
    """The Default profile, the named ones, and the switches over all of them."""

    changed = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setProperty(_OWNED, True)
        self._default = profiles.clean({}, named=False)
        self._named = []
        self._filling = False
        self._was_unavailable = False
        self._site_question = None
        self._site_target = None
        self._countdown = 0
        self._countdown_timer = QTimer(self)
        self._countdown_timer.setInterval(1000)
        self._countdown_timer.timeout.connect(self._tick)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)

        # The profile dictation uses is one choice, over the list, and marked
        # in it; picking a row only opens it for editing. "" is the Default
        # profile, or picking by the program in front when _by_app is on.
        self._override = ""
        self._by_app = True
        # What this desktop cannot tell about the program in front: one notice
        # for the whole page. Hidden while there is nothing to say.
        self.detection = widgets.Notice()
        self.detection.set(self.detection_text())
        layout.addWidget(self.detection)

        self.use_style = QCheckBox(t("Write in the style of the profile"))
        self.use_style.setToolTip(t(
            "Adds the profile's preferences to the dictation cleanup "
            "instruction. A cleanup instruction of your own replaces the "
            "built-in one, and the style is still added after it; switch this "
            "off to use your own instruction alone. Applies to every profile."))
        self.use = QComboBox()
        self.use.setAccessibleName(t("Profile in use"))
        self.use.setToolTip(t(
            "The program in front is looked up when a recording starts. "
            "When it cannot be found out or no profile lists it, the Default "
            "profile is used, and the history names the profile and the program."))
        self.translation = QCheckBox(t("Translate where the profile says so"))
        self.translation.setToolTip(t(
            "The translation is made after the recording, by the cleanup "
            "model, before the text is pasted. It is not live. If it fails, "
            "the original transcript is copied and nothing is pasted."))
        self.style_learning = QCheckBox(t("Use learned styles"))
        self.style_learning.setToolTip(t(
            "Paste something you wrote, or a dictation and the way you "
            "corrected it. It is read on this computer and not kept: only the "
            "preferences found in it are, shown above, and a choice you made "
            "yourself always wins over a learned one."))
        for box in (self.use_style, self.translation, self.style_learning):
            box.toggled.connect(self._switched)
        self.use.activated.connect(self._use_chosen)
        # First on the page, over the list and the editor: what holds for
        # dictation as a whole, whichever profile is open for editing. Where
        # one of the switches being off leaves a part of that profile unused,
        # a line in its place says so (_off_note).
        self.in_use, self.use_form = widgets.section(t("Profile in use"))
        self.use_form.addRow(t("Profile"), self.use)
        self.use_form.addRow(self.use_style)
        self.use_form.addRow(self.translation)
        layout.addWidget(self.in_use)

        # The list of profiles and under it the way to add one. What can be
        # done to a profile is on its row.
        self.list = QListWidget()
        self.list.setAccessibleName(t("Profiles"))
        self.list.setToolTip(t(
            "A profile says how a dictation should read, and can translate it. "
            "The Default profile is used unless a named profile lists the "
            "program in front when the recording starts. Files, meetings and "
            "the assistant are never changed by a profile."))
        self.list.currentRowChanged.connect(self._selected)
        for opened in (self.list.itemClicked, self.list.itemActivated):
            opened.connect(self._show_editor)
        # A name with its programs under it, muted, as the history lists them,
        # its initial in the badge and a check on the one in use.
        widgets.row_list(self.list, lines=1, marks=True, slots=1, actions=self._row_actions)
        self.list.setProperty("card", False)  # the box around it is the one frame
        self.add_button = widgets.GlyphAction("plus", t("New profile"))
        self.add_button.clicked.connect(self._add)
        widgets.roomy(self.add_button)
        self.row_menu = widgets.Menu(self.list)
        self.rename_action = self.row_menu.addAction(t("Rename…"), self._rename)
        self.remove_action = self.row_menu.addAction(t("Delete"), self.remove_current)
        # The same from the keyboard and with the right button.
        for keys, callback in ((Qt.Key.Key_F2, self._rename),
                               (QKeySequence.StandardKey.Delete, self.remove_current)):
            pressed = QShortcut(QKeySequence(keys), self.list)
            pressed.setContext(Qt.ShortcutContext.WidgetShortcut)
            pressed.activated.connect(callback)
        self.list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._list_menu)
        side, _form = widgets.section(t("All profiles"))
        self.side = side
        # The list takes the height there is, up to its last row; what the
        # box has left over it goes under the button.
        side.inside.insertWidget(0, self.list, FILL)
        side.inside.insertSpacing(1, 8)
        # With Default alone the box says what a profile is for, in the middle
        # of the room left, over the same button (_show_invitation).
        self.invitation = _label(t("Choose a writing style for each program."))
        self.invitation.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.invitation.setContentsMargins(14, 0, 14, 8)
        side.inside.insertStretch(2, 0)
        side.inside.insertWidget(3, self.invitation)
        under = self._add_row = QHBoxLayout()
        under.setContentsMargins(14, 0, 14, 0)
        under.addStretch(0)
        under.addWidget(self.add_button)
        under.addStretch(1)
        side.inside.insertLayout(4, under)
        # The rows bring a margin of their own, so the marked one can be wider
        # than its words; the button lines up with their badges.
        side.inside.setContentsMargins(6, 6, 6, 12)

        # Matching: when this profile is the one used. Its rules live in a form
        # of their own, so that where nothing can say which program is in
        # front they fold behind one row and can still be looked at.
        self.matching, matching_form = widgets.section(t("Matching"))
        self.rules = QWidget()
        form = QFormLayout(self.rules)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        form.setContentsMargins(0, 0, 0, 0)
        form.setVerticalSpacing(widgets.ROW_GAP)
        form.setHorizontalSpacing(14)
        self.rules_disclosure = widgets.Disclosure(
            t("Saved rules (not used on this desktop)"), self.rules)
        matching_form.addRow(self.rules_disclosure)
        # Programs and sites work the same way: a field and Add, or a button
        # that reads the name from the window in front, and under them what is
        # listed, each with a cross to take it off again.
        self.apps = self._names(self._remove_app_at, self.remove_selected_apps)
        self.apps.setAccessibleName(t("Programs"))
        self.app_edit = QLineEdit()
        self.app_edit.setPlaceholderText(t("e.g. thunderbird, outlook"))
        self.app_edit.setToolTip(t(
            "The program's name as the system knows it; “From an open "
            "program…” finds it. A browser counts as one program whatever "
            "site is open in it."))
        # A name typed is not lost when the field is left without Add.
        self.app_edit.editingFinished.connect(self._leave_app_edit)
        self.apps_label = QLabel(t("Programs"))
        self.add_app_button = QPushButton(t("Add"))
        self.add_app_button.setAccessibleName(t("Add the program"))
        self.add_app_button.clicked.connect(self._add_typed_app)
        self.find_button = QToolButton()
        self.find_button.setObjectName("tool")
        self.find_button.setText(t("From an open program…"))
        self.find_button.setToolTip(t(
            "Counts down three seconds: switch to the program in the "
            "meantime, and it is added here."))
        self.find_button.clicked.connect(self._find_program)
        self.found = _muted()
        self.found.hide()
        programs = QVBoxLayout()
        programs.setContentsMargins(0, 0, 0, 0)
        programs.setSpacing(6)
        programs.addWidget(widgets.FieldRow(self.app_edit, self.add_app_button,
                                            self.find_button))
        programs.addWidget(self.apps)
        programs.addWidget(self.found)
        self.programs_box = QWidget()
        self.programs_box.setLayout(programs)
        form.addRow(self.apps_label, self.programs_box)

        # Sites: keywords looked for in a browser's window title.
        self.sites = self._names(self._remove_site_at, self.remove_selected_sites)
        self.sites.setAccessibleName(t("Sites"))
        self.sites.itemChanged.connect(self._site_renamed)
        self.site_edit = QLineEdit()
        self.site_edit.setPlaceholderText(t("e.g. WhatsApp, Gmail, YouTube"))
        # As with a program's name; Enter ends the typing too.
        self.site_edit.editingFinished.connect(self._leave_site_edit)
        for field in (self.app_edit, self.site_edit):
            field.textChanged.connect(lambda *_: self.changed.emit())
        self.add_site_button = QPushButton(t("Add"))
        self.add_site_button.setAccessibleName(t("Add the site"))
        self.add_site_button.clicked.connect(self._add_typed_site)
        self.read_site_button = QToolButton()
        self.read_site_button.setObjectName("tool")
        self.read_site_button.setText(t("From an open tab…"))
        self.read_site_button.setToolTip(t(
            "Counts down three seconds: switch to the browser tab in the "
            "meantime, and the site is read from its title."))
        self.read_site_button.clicked.connect(self.start_site_countdown)
        self.site_status = _muted()
        self.site_status.hide()
        self.sites_note = _muted(self.sites_text())
        self.sites.setToolTip(self.sites_tooltip())
        self.sites_note.setToolTip(self.sites_tooltip())
        sites = QVBoxLayout()
        sites.setSpacing(6)
        sites.addWidget(widgets.FieldRow(self.site_edit, self.add_site_button,
                                         self.read_site_button))
        sites.addWidget(self.sites)
        sites.addWidget(self.site_status)
        sites.addWidget(self.sites_note)
        self.sites_label = QLabel(t("Sites"))
        self.sites_box = QWidget()
        sites.setContentsMargins(0, 0, 0, 0)
        self.sites_box.setLayout(sites)
        form.addRow(self.sites_label, self.sites_box)
        self.editor_form = form

        # How the text of this profile reads, under the profile's name. While
        # a switch over every profile is off its fields do nothing: a line
        # says so in their place and turns it back on.
        self.writing, form = widgets.section("")
        self.editor_title = self.writing.heading
        self.editor_title.setTextFormat(Qt.TextFormat.PlainText)
        self.editor_title.setWordWrap(True)
        self.style_off = self._off_note(t("Profile styles are off."), self.use_style)
        self.translation_off = self._off_note(t("Translation is off."), self.translation)
        form.addRow(self.style_off)
        self.style_boxes = {}
        for key, (title, values) in STYLE_LABELS.items():
            box = QComboBox()
            box.addItem(t("No preference"), "")
            for value in profiles.STYLE[key]:
                box.addItem(t(values[value]), value)
            box.currentIndexChanged.connect(self._edited)
            self.style_boxes[key] = box
            form.addRow(t(title), box)
        # Two lines of it in view: an instruction is a sentence, not a name.
        self.instruction = widgets.body_sized(QPlainTextEdit())
        self.instruction.setPlaceholderText(t("e.g. Write numbers as digits"))
        self.instruction.setTabChangesFocus(True)
        self.instruction.setFixedHeight(2 * self.instruction.fontMetrics().lineSpacing() + 24)
        self.instruction.textChanged.connect(self._edited)
        form.addRow(t("Extra instructions"), self.instruction)
        self.target = QComboBox()
        self.target.addItem(t("Off"), "")
        for code, english, _turkish in profiles.LANGUAGES:
            self.target.addItem(t(english), code)
        self.target.currentIndexChanged.connect(self._edited)
        form.addRow(t("Translate into"), self.target)
        form.addRow(self.translation_off)
        self.learned = _muted()
        self.reset_learned = QPushButton(t("Reset learned style"))
        self.reset_learned.clicked.connect(self.reset_learned_style)
        form.addRow(QLabel(), self.learned)
        form.addRow(QLabel(), self.reset_learned)
        self.writing_form = form

        # Learning from examples: optional, so collapsed until wanted. The
        # fields are greyed out until its switch is on.
        self.teach = QWidget()
        teach = QVBoxLayout(self.teach)
        teach.setContentsMargins(0, 0, 0, 0)

        def titled(words, field):
            """`field` under its name, which stays when something is typed."""
            name = QLabel(words)
            name.setBuddy(field)
            field.setAccessibleName(words)
            column = QVBoxLayout()
            column.setSpacing(4)
            column.addWidget(name)
            column.addWidget(field)
            return column
        self.examples = QPlainTextEdit()
        self.examples.setPlaceholderText(t("e.g. an email you wrote"))
        self.examples.setToolTip(t("Paste your own writing; only the preferences "
                                   "found in it are kept."))
        self.examples.setMaximumHeight(90)
        teach.addLayout(titled(t("Examples of your own writing"), self.examples))
        self.before = QPlainTextEdit()
        self.before.setPlaceholderText(t("Optional"))
        self.before.setMaximumHeight(60)
        self.after = QPlainTextEdit()
        self.after.setPlaceholderText(t("Optional"))
        self.after.setMaximumHeight(60)
        pair = QHBoxLayout()
        pair.addLayout(titled(t("What Dikte wrote"), self.before))
        pair.addLayout(titled(t("What you corrected it to"), self.after))
        teach.addLayout(pair)
        self.learn_button = QPushButton(t("Learn from these"))
        self.learn_button.clicked.connect(self.learn_from_examples)
        self.learn_result = _muted()
        teach.addLayout(_row(self.learn_button, self.learn_result))
        learning = QWidget()
        learning_column = QVBoxLayout(learning)
        learning_column.setContentsMargins(0, 2, 0, 4)
        learning_column.setSpacing(8)
        learning_column.addWidget(self.style_learning)
        learning_column.addWidget(self.teach)
        self.learning = widgets.Disclosure(t("Learn the style from examples"), learning)
        self.writing.inside.insertSpacing(1, 8)
        self.writing.inside.insertWidget(2, self.learning)

        widgets.label_column(self.forms())
        # The list beside how a profile writes, both boxes of one height, and
        # under the pair what the profile is matched by, over the whole width.
        # Only the page scrolls, as every other page does.
        self.split = widgets.Split(side, self.writing, side=290, threshold=660, fit_first=True)
        self.split.arranged = self._arranged
        layout.addWidget(self.split)
        layout.addWidget(self.matching)
        layout.addStretch(1)
        self._aligning = False
        self.list.installEventFilter(self)

        self._find_timer = QTimer(self)
        self._find_timer.setInterval(1000)
        self._find_timer.timeout.connect(self._find_tick)
        self._find_target, self._find_left = None, 0
        # Any edit can change what is in use: a program listed for a profile
        # is what turns picking by program into more than Default.
        self.changed.connect(self._mark_active)
        _relay().found.connect(self._found)
        _relay().titled.connect(self._titled)
        _relay().probed.connect(self._probed)
        if (frontapp.backend() is frontapp._gnome
                and frontapp.gnome_extension["present"] is None
                and not _PROBE["started"]):
            # Asked once a session, off this thread, so the note can say
            # whether the extension is there rather than guess from a folder
            # name. An answer that never comes is not asked for again by
            # every editor that opens after it.
            _PROBE["started"] = True
            relay = _relay()
            threading.Thread(target=lambda: relay.probed.emit(frontapp.probe_gnome()),
                             daemon=True).start()
        self._asked = 0

    # ---- the form ---------------------------------------------------------

    def forms(self):
        """The forms whose labels share one column."""
        return [self.use_form, self.writing_form, self.editor_form]

    def load(self, conf):
        self._filling = True
        self._default = profiles.default_profile(conf)
        self._named = profiles.named_profiles(conf)
        self.use_style.setChecked(bool(conf["profile_style"]))
        self._by_app = bool(conf["profile_by_app"])
        self.translation.setChecked(bool(conf["translation_enabled"]))
        self.style_learning.setChecked(bool(conf["style_learning"]))
        chosen = conf["profile_override"] if isinstance(conf["profile_override"], str) else ""
        # Matched without regard to case, as profiles.override() matches it.
        self._override = next((name for name in self.profile_names()
                               if chosen and name.casefold() == chosen.casefold()), "")
        self._fill_list(0)
        self._filling = False
        self._selected(self.list.currentRow())
        self._sync_switches()

    def values(self):
        # Copies: the window keeps the last saved values to compare with, and
        # the profiles are edited in place.
        return copy.deepcopy([self._default, self._named, self.use_style.isChecked(),
                self._by_app, self.translation.isChecked(),
                self.style_learning.isChecked(), self._override])

    def store(self, conf):
        # Only what differs: an Apply that touched no profile leaves them
        # stored the way they were, rather than rewritten in their clean form.
        if self._default != profiles.default_profile(conf):
            conf["profile_default"] = copy.deepcopy(self._default)
        if self._named != profiles.named_profiles(conf):
            conf["profiles"] = copy.deepcopy(self._named)
        conf["profile_style"] = self.use_style.isChecked()
        conf["profile_by_app"] = self._by_app
        conf["translation_enabled"] = self.translation.isChecked()
        conf["style_learning"] = self.style_learning.isChecked()
        conf["profile_override"] = self._override

    @staticmethod
    def detection_text():
        """What this session can tell about the program in front."""
        backend = frontapp.backend()
        if backend is frontapp._unknown:
            return t("Per-application profiles are not available on this desktop.")
        if backend is frontapp._kde_wayland and not frontapp.shutil.which("kdotool"):
            return t("On KDE Plasma under Wayland, per-application profiles need "
                     "kdotool installed.")
        if backend is frontapp._x11 and not frontapp.shutil.which("xprop"):
            return t("On X11, per-application profiles need xprop installed.")
        if backend is frontapp._gnome and frontapp.gnome_extension["present"] is False:
            return t("On GNOME, per-application profiles need the “Window "
                     "Calls” GNOME Shell extension installed.")
        # Nothing to warn about: how the lookup works is the by-app tooltip.
        return ""

    @staticmethod
    def sites_text():
        """The one line shown under the sites."""
        if frontapp.backend() is frontapp._macos:
            return t("Site matching is not available on macOS.")
        return t("Matches the site's name in the browser tab's title.")

    @staticmethod
    def sites_tooltip():
        """What reading a site involves, in full."""
        if frontapp.backend() is frontapp._macos:
            return t("Site matching is not available on macOS: reading another "
                     "program's window title needs a permission Dikte does not "
                     "ask for. Programs still match.")
        return t("When a dictation starts in a browser, its window title is read "
                 "once to match these sites. A site matches the site's name in "
                 "the title, not the text of the page. Titles are never saved: "
                 "the history keeps only the site that matched. A site wins over "
                 "a program, so a browser listed above is used for every other "
                 "site.")

    # ---- programs and sites -----------------------------------------------

    @staticmethod
    def _names(remove, remove_selected):
        """A list of names, each with a cross that removes it; Delete removes
        the selected ones."""
        view = QListWidget()
        view.setItemDelegate(_RemovableDelegate(view, remove))
        view.viewport().installEventFilter(view.itemDelegate())
        view.setMouseTracking(True)
        view.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        remove_key = QShortcut(QKeySequence.StandardKey.Delete, view)
        remove_key.setContext(Qt.ShortcutContext.WidgetShortcut)
        remove_key.activated.connect(remove_selected)
        return view

    def add_apps(self, text, profile=None):
        """List the programs in `text`, separated by commas, for a named
        profile (the selected one by default); returns the ones that were not
        listed yet."""
        profile = self.current() if profile is None else profile
        if not any(profile is p for p in self._named):
            return []
        new = [name for name in profiles.clean({"apps": text})["apps"]
               if name not in profile["apps"]]
        if new:
            self._set_apps(profile, profile["apps"] + new)
        return new

    def _set_apps(self, profile, names):
        profile["apps"] = profiles.clean({"apps": names})["apps"]
        if profile is self.current():
            self._fill_apps(profile)
        self.changed.emit()

    def remove_selected_apps(self):
        rows = {self.apps.row(item) for item in self.apps.selectedItems()}
        profile = self.current()
        if profile is not self._default and rows:
            self._set_apps(profile, [name for i, name in enumerate(profile["apps"])
                                     if i not in rows])

    def _remove_app_at(self, row):
        """The x on a program's row."""
        profile = self.current()
        if profile is not self._default and 0 <= row < len(profile["apps"]):
            self._set_apps(profile, [name for i, name in enumerate(profile["apps"]) if i != row])

    def _add_typed_app(self):
        text = self.app_edit.text()
        if text.strip():
            self.add_apps(text)
            self.app_edit.clear()

    def _leave_app_edit(self):
        # On the way to the button that reads a name, what was typed waits.
        if QApplication.focusWidget() is not self.find_button:
            self._add_typed_app()

    def _fill_apps(self, profile):
        self.apps.clear()
        for name in profile.get("apps", []):
            # As a name to read; what is matched is in its tooltip.
            item = QListWidgetItem(program_title(name))
            item.setToolTip(widgets.plain_tip(name))
            self.apps.addItem(item)
        self._fit_names(self.apps)

    def add_site(self, keyword, profile=None):
        """Add a keyword to a named profile (the selected one by default);
        False when it is empty, already there, or the profile is Default."""
        profile = self.current() if profile is None else profile
        if profile is self._default or not any(profile is p for p in self._named):
            return False
        keyword = " ".join((keyword or "").split())[:60]
        if not keyword or profiles.fold(keyword) in (
                profiles.fold(s) for s in profile["sites"]):
            return False
        profile["sites"] = profile["sites"] + [keyword]
        if profile is self.current():
            self._fill_sites(profile)
        self.changed.emit()
        return True

    def remove_selected_sites(self):
        profile = self.current()
        rows = {self.sites.row(item) for item in self.sites.selectedItems()}
        if profile is self._default or not rows:
            return
        profile["sites"] = [s for i, s in enumerate(profile["sites"]) if i not in rows]
        self._fill_sites(profile)
        self.changed.emit()

    def _remove_site_at(self, row):
        """The x on a site's row."""
        profile = self.current()
        if profile is self._default or not 0 <= row < len(profile["sites"]):
            return
        profile["sites"] = [s for i, s in enumerate(profile["sites"]) if i != row]
        self._fill_sites(profile)
        self.changed.emit()

    def _add_typed_site(self):
        if self.add_site(self.site_edit.text()):
            self.site_edit.clear()
            self._status("")

    def _leave_site_edit(self):
        if QApplication.focusWidget() is not self.read_site_button:
            self._add_typed_site()

    def typing(self):
        """What is in the two fields and not added yet: an edit as well."""
        return self.app_edit.text().strip(), self.site_edit.text().strip()

    def take_typed(self):
        """Add the program and the site still in their fields: saving counts
        as leaving them, also where a click on a button does not."""
        self._add_typed_app()
        self._add_typed_site()

    def _site_renamed(self, item):
        """A keyword edited in place in the list."""
        if self._filling:
            return
        profile = self.current()
        if profile is self._default:
            return
        sites = [self.sites.item(i).text() for i in range(self.sites.count())]
        profile["sites"] = profiles.clean({"sites": sites})["sites"]
        self._fill_sites(profile)
        self.changed.emit()

    def start_site_countdown(self):
        """Give the user three seconds to bring the tab forward, counting them
        out loud, then read the window in front."""
        if self.current() is self._default:
            return
        self._site_target = self.current()
        self._countdown = 3
        self.read_site_button.setEnabled(False)
        self._show_countdown()
        self._countdown_timer.start()

    def _show_countdown(self):
        self._status(t("Switch to the tab… {seconds}",
                       seconds=self._countdown))

    def _tick(self):
        self._countdown -= 1
        if self._countdown > 0:
            self._show_countdown()
            return
        self._countdown_timer.stop()
        self._status(t("Reading the window in front…"))
        self._read_site()

    def _read_site(self):
        """Off the main thread, like the program in front, and answered
        through the same relay."""
        self._site_question = next(_QUESTIONS)
        asked, relay = self._site_question, _relay()

        def work():
            program, title = frontapp.front(None, profiles.is_browser)
            relay.titled.emit(asked, program, title)

        threading.Thread(target=work, daemon=True).start()

    def _titled(self, asked, program, title):
        if asked != self._site_question:
            return
        self._site_question = None
        # Only back on for a named profile: Default has no sites to add to.
        self.read_site_button.setEnabled(self.current() is not self._default)
        target, self._site_target = self._site_target, None
        if target is None or not any(target is p for p in self._named):
            # Removed, or the settings reloaded, while the countdown ran.
            self._status(t("The profile changed meanwhile; nothing was added."))
            return
        if not program:
            self._status(t("The program in front could not be found out."))
            return
        if not profiles.is_browser(program):
            self._status(t("{name} is not a browser Dikte knows.", name=program),
                         t("List it under Programs instead."))
            return
        keyword = profiles.propose_site(title)
        if not keyword:
            # A blank tab, or a title that is only the browser's own name:
            # never add the browser as a site.
            self._status(t("No site in the title; open the site's tab first."),
                         t("Read from {browser}.", browser=program))
            return
        # Shown so the user can see where the keyword came from. Only on
        # screen: the title is not stored anywhere.
        added = target is not None and self.add_site(keyword, target)
        read = t("Read from {browser}: “{title}”. Double-click a site to change it.",
                 browser=program, title=title)
        self._status(t("Added “{site}”.", site=keyword) if added
                     else t("“{site}” is already listed.", site=keyword), read)

    def _status(self, line, detail=""):
        """The one line under the sites, with what lies behind it, a web
        page's own title in it, in its tooltip."""
        self.site_status.setText(line)
        self.site_status.setVisible(bool(line))
        self.site_status.setToolTip(widgets.plain_tip(detail))

    def _fill_sites(self, profile):
        filling, self._filling = self._filling, True
        self.sites.clear()
        for keyword in profile.get("sites", []):
            item = QListWidgetItem(keyword)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsEditable)
            self.sites.addItem(item)
        self._filling = filling
        self._fit_names(self.sites)

    @staticmethod
    def _fit_names(view):
        """A list of names as tall as its rows, up to four of them, and not
        there at all while it is empty."""
        view.setVisible(view.count() > 0)
        row = view.sizeHintForRow(0) if view.count() else 0
        if row <= 0:
            row = view.fontMetrics().height() + 12
        view.setFixedHeight(row * min(4, max(1, view.count())) + view.frameWidth() * 2)
        widgets.relayout(view.parentWidget())

    # ---- the profiles -----------------------------------------------------

    def profile_names(self):
        return [p["name"] for p in self._named]

    def _taken(self, name, skip=None):
        """Whether a name would be confused with another profile, or with
        Default in either language."""
        key = name.casefold()
        if key in ("default", t("Default").casefold()):
            return True
        return any(n.casefold() == key for i, n in enumerate(self.profile_names())
                   if i != skip)

    def add_profile(self, name):
        name = " ".join((name or "").split())[:60]
        if not name or self._taken(name):
            return False
        self._named.append(profiles.clean({"name": name, "id": profiles.new_id()}))
        self._fill_list(len(self._named))
        self.changed.emit()
        return True

    def rename_current(self, name):
        index = self.list.currentRow() - 1
        name = " ".join((name or "").split())[:60]
        if index < 0 or not name:
            return False
        if self._taken(name, skip=index):
            return False
        old = self._named[index]["name"]
        self._named[index]["name"] = name
        if self._override == old:
            self._override = name
        self._fill_list(index + 1)
        self.changed.emit()
        return True

    def remove_current(self):
        index = self.list.currentRow() - 1
        if index < 0:
            return False
        gone = self._named.pop(index)
        # Removing the profile in use falls back to the Default, or to
        # picking by program where that is on.
        if self._override == gone["name"]:
            self._override = ""
        self._fill_list(min(index + 1, len(self._named)))
        self.changed.emit()
        return True

    def current(self):
        """The profile being edited: the Default one at row 0."""
        index = self.list.currentRow()
        if index <= 0 or index > len(self._named):
            return self._default
        return self._named[index - 1]

    def select(self, row):
        self.list.setCurrentRow(row)

    def reset_learned_style(self):
        profile = self.current()
        if profile["learned"]:
            profile["learned"] = {}
            self._selected(self.list.currentRow())
            self.changed.emit()

    def learn_from_examples(self):
        """Read the pasted text into the selected profile's learned style, then
        empty the boxes: the text was lent for this, not given to keep. Kept
        when nothing was found in it, for the user to add to."""
        before = self.before.toPlainText().strip()
        after = self.after.toPlainText().strip()
        corrections = [(before, after)] if before and after else []
        found = profiles.learn_style([self.examples.toPlainText()], corrections)
        if not found:
            # Left in place, so that a few more sentences can be added to them.
            self.learn_result.setText(t("Not enough to learn from; paste a few "
                                        "more sentences."))
            return {}
        for box in (self.examples, self.before, self.after):
            box.clear()
        profile = self.current()
        profile["learned"] = dict(profile["learned"], **found)
        self.learn_result.setText(t("Learned: {preferences}",
                                    preferences=style_summary(found)))
        self._selected(self.list.currentRow())
        self.changed.emit()
        return found

    def _list_item(self, item, profile):
        """A profile's row: its name, and what it is matched by as muted meta."""
        if profile is self._default:
            name, meta, shown = t("Default"), t("When nothing else matches"), []
        else:
            name = profile["name"]
            # As names to read, and in the tooltip as they are matched.
            matched = profile.get("apps", []) + profile.get("sites", [])
            shown = ([program_title(app) for app in profile.get("apps", [])]
                     + profile.get("sites", []))
            meta = ", ".join(matched) or t("Chosen by hand")
        # Picked by program, no single one is in use.
        active = self.active_profile() is profile and not (
            profile is self._default and self.automatic())
        item.setText(name)
        item.setToolTip(widgets.plain_tip(
            widgets.meta_line(meta, t("In use") if active else "")))
        item.setData(Qt.ItemDataRole.AccessibleTextRole,
                     widgets.meta_line(name, meta, t("In use") if active else ""))
        item.setData(widgets.BODY_ROLE, name)
        item.setData(widgets.META_ROLE, shown or meta)
        item.setData(widgets.KIND_ROLE, "profile")
        item.setData(widgets.LETTER_ROLE, name)
        item.setData(widgets.CHECK_ROLE, active)

    def _fill_list(self, row):
        with_signals = self.list.blockSignals(True)
        self.list.clear()
        for profile in [self._default] + self._named:
            item = QListWidgetItem()
            self._list_item(item, profile)
            self.list.addItem(item)
        self.list.blockSignals(with_signals)
        self._show_invitation()
        self._queue_align()
        self.list.setCurrentRow(max(0, min(row, len(self._named))))
        self._selected(self.list.currentRow())

    def _show_invitation(self):
        """What a profile is for, while there is none besides Default."""
        first = not self._named
        self.invitation.setVisible(first)
        self.side.inside.setStretch(2, int(first))
        self._add_row.setStretch(0, int(first))

    def _arranged(self, wide):
        """Side by side or stacked: the list sized again."""
        self.split.box.setSpacing(PAIR_GAP if wide else 4)
        # Over the editor a profile is one line, its programs in a column of
        # their own, so that more of the editor is in view under the list.
        self.list.itemDelegate().inline = not wide
        self.list.scheduleDelayedItemsLayout()
        self._queue_align()

    def _show_editor(self, *_):
        """Stacked, the editor is under the list and mostly below the fold: a
        profile picked with the mouse or Enter brings its start into view."""
        area = self.parentWidget()
        while area is not None and not isinstance(area, QScrollArea):
            area = area.parentWidget()
        if area is None or self.split.wide:
            return
        top = self.writing.mapTo(area.widget(), QPoint(0, 0)).y()
        area.ensureVisible(0, top + OPENED, 0, 0)
        area.ensureVisible(0, top, 0, 0)

    def eventFilter(self, watched, event):
        if event.type() in (QEvent.Type.Resize, QEvent.Type.Show):
            self._queue_align()
        return super().eventFilter(watched, event)

    def _queue_align(self):
        if not self._aligning:
            self._aligning = True
            QTimer.singleShot(0, self._align)

    def _align(self):
        """The list as tall as its rows: stacked up to LIST_ROWS of them, and
        beside the editor as many as its height has room for, which is never
        fewer than SIDE_ROWS."""
        self._aligning = False
        try:
            wide = self.split.wide
            rows = max(1, self.list.count())
            whole = widgets.rows_height(self.list, rows if wide else min(LIST_ROWS, rows))
            least = widgets.rows_height(self.list, min(SIDE_ROWS, rows)) if wide else whole
            if (self.list.minimumHeight(), self.list.maximumHeight()) != (least, whole):
                self.list.setMinimumHeight(least)
                self.list.setMaximumHeight(whole)
            # One width, so that the two fields end at one x as well.
            reads = (self.find_button, self.read_site_button)
            width = max(button.sizeHint().width() for button in reads)
            for button in reads:
                button.setMinimumWidth(width)
            self._fit_names(self.apps)
            self._fit_names(self.sites)
        except RuntimeError:
            pass  # the editor went while the timer ran

    @staticmethod
    def matching_available():
        """Whether this desktop can say which program is in front at all."""
        return frontapp.backend() is not frontapp._unknown

    def _automatic(self):
        """Whether the empty choice picks a profile by the program in front,
        or only ever means the Default profile."""
        return self.matching_available() and self._by_app

    def active_profile(self):
        """The profile dictation uses unless the program in front picks one."""
        return next((profile for profile in self._named
                     if profile["name"] == self._override), self._default)

    # What the choice of the profile in use holds besides the names.
    AUTOMATIC, DEFAULT = object(), object()

    def _fill_use(self):
        """The choice again, from the profiles and what is in use: picking by
        the program in front (where this desktop can tell), Default, and each
        profile by its name."""
        self.use.clear()
        if self.matching_available():
            self.use.addItem(t("Automatic, by program"), self.AUTOMATIC)
        self.use.addItem(t("Default"), self.DEFAULT)
        for name in self.profile_names():
            self.use.addItem(name, name)
        # By position: two of the entries are markers, not values Qt compares.
        kinds = [self.use.itemData(row) for row in range(self.use.count())]
        chosen = self._override or (self.AUTOMATIC if self._automatic() else self.DEFAULT)
        self.use.setCurrentIndex(kinds.index(chosen) if chosen in kinds else 0)

    def _use_chosen(self, row):
        """The choice made in the box."""
        chosen = self.use.itemData(row)
        by_app = {self.AUTOMATIC: True, self.DEFAULT: False}.get(chosen, self._by_app)
        if chosen is self.DEFAULT and not self.matching_available():
            by_app = self._by_app  # kept for a desktop that can
        name = chosen if isinstance(chosen, str) else ""
        if (name, by_app) != (self._override, self._by_app):
            self._override, self._by_app = name, by_app
            self._mark_active()
            self.changed.emit()

    def use_profile(self, name):
        """Make the named profile the one dictation uses, or with "" go back
        to Default (or to picking by the program in front, where that is on).
        What the home window's profile chip does."""
        if name and name not in self.profile_names():
            name = ""
        if name == self._override:
            return
        self._override = name
        self._mark_active()
        self.changed.emit()

    def automatic(self):
        """Whether no override means picking by the program in front."""
        return self._automatic() and any(
            profile.get("apps") or profile.get("sites") for profile in self._named)

    def _mark_active(self):
        """The check in the list and the choice over it, again."""
        for row, profile in enumerate([self._default] + self._named):
            item = self.list.item(row)
            if item is not None:
                self._list_item(item, profile)
        self._fill_use()

    def _off_note(self, words, switch):
        """`words` with a link that turns `switch` back on."""
        holder = QWidget()
        row = QHBoxLayout(holder)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        note = _muted(words)
        note.setWordWrap(False)
        row.addWidget(note)
        turn_on = QPushButton(t("Turn on"))
        turn_on.setObjectName("link")
        turn_on.setAutoDefault(False)
        turn_on.setCursor(Qt.CursorShape.PointingHandCursor)
        turn_on.setAccessibleName(t("Turn on: {name}", name=switch.text()))
        turn_on.clicked.connect(lambda: switch.setChecked(True))
        row.addWidget(turn_on)
        row.addStretch(1)
        return holder

    def _selected(self, _row=None):
        profile = self.current()
        named = profile is not self._default
        self._filling = True
        self.editor_title.setText(t("{name} profile", name=profile["name"]) if named
                                  else t("Default profile"))
        if named:
            self.matching.heading.setText(t("Where the {name} profile is used",
                                            name=profile["name"]))
        matching = self.matching_available()
        self.app_edit.clear()
        self.site_edit.clear()
        self._fill_apps(profile)
        if self._find_target is None:
            self.found.setText("")
        for widget in (self.apps, self.app_edit, self.add_app_button, self.apps_label):
            widget.setEnabled(named and matching)
        self.find_button.setEnabled(named and matching and not self._finding())
        # Default is what is used when nothing matches: it has nothing to be
        # matched by, so no Matching box at all. Where matching cannot work,
        # the rules fold behind one row and stay there to be looked at.
        self.matching.setVisible(named)
        self.rules_disclosure.button.setVisible(not matching)
        if matching:
            self.rules_disclosure.set_expanded(True)
        elif not self._was_unavailable:
            self.rules_disclosure.set_expanded(False)
        self._was_unavailable = not matching
        self._fill_sites(profile)
        for widget in (self.sites, self.site_edit, self.add_site_button,
                       self.sites_label):
            widget.setEnabled(named and matching)
        self._show_found_row()
        # Not while a countdown or a reading is under way: a second one would
        # start on top of it.
        busy = self._countdown_timer.isActive() or self._site_question is not None
        self.read_site_button.setEnabled(named and matching and not busy)
        for key, box in self.style_boxes.items():
            index = box.findData(profile["style"].get(key, ""))
            box.setCurrentIndex(max(0, index))
        self.instruction.setPlainText(profile["instruction"])
        self.target.setCurrentIndex(max(0, self.target.findData(profile["translate_to"])))
        learned = style_summary(profile["learned"])
        self.learned.setText(t("Learned from your examples: {preferences}",
                               preferences=learned) if learned else "")
        self.writing_form.setRowVisible(self.learned, bool(learned))
        self.writing_form.setRowVisible(self.reset_learned, bool(learned))
        self.rename_action.setEnabled(named)
        self.remove_action.setEnabled(named)
        self._fill_use()
        if profile["learned"] and not self.style_learning.isChecked():
            self.learning.set_expanded(True)
        self._filling = False

    def _edited(self, *_):
        if self._filling:
            return
        profile = self.current()
        if profile is not self._default:
            item = self.list.currentItem()
            if item is not None:
                self._list_item(item, profile)
        profile["style"] = {key: box.currentData()
                            for key, box in self.style_boxes.items()
                            if box.currentData()}
        # One line in the instructions sent, however it was typed.
        profile["instruction"] = " ".join(self.instruction.toPlainText().split())[:2000]
        profile["translate_to"] = self.target.currentData() or ""
        self.changed.emit()

    def _switched(self, *_):
        self._sync_switches()
        if not self._filling:
            self.changed.emit()

    def _sync_switches(self):
        self.writing_form.setRowVisible(self.style_off, not self.use_style.isChecked())
        self.writing_form.setRowVisible(self.translation_off, not self.translation.isChecked())
        for field, switch in [(field, self.use_style) for field in (
                *self.style_boxes.values(), self.instruction)] + [(self.target, self.translation)]:
            self.writing_form.setRowVisible(field, switch.isChecked())
        self.teach.setEnabled(self.style_learning.isChecked())

    def _row_actions(self, index):
        """What a row offers: Rename and Delete behind its dots. Default can
        be neither."""
        return [("more", t("More"), self._row_more)] if index.row() > 0 else []

    def _row_more(self, number):
        self.select(number)
        rect = self.list.visualRect(self.list.model().index(number, 0))
        spot = self.list.itemDelegate().action_rects(rect, [None])[-1]
        self.row_menu.popup(self.list.viewport().mapToGlobal(spot.bottomLeft()))

    def _list_menu(self, point):
        row = self.list.indexAt(point).row()
        if row > 0:
            self.select(row)
            self.row_menu.popup(self.list.viewport().mapToGlobal(point))

    def _add(self):
        name, ok = QInputDialog.getText(self, t("Add profile"), t("Name"))
        if ok and not self.add_profile(name):
            QMessageBox.information(self, t("Profiles"), t(
                "A profile needs a name of its own."))

    def _rename(self):
        profile = self.current()
        if profile is self._default:
            return
        name, ok = QInputDialog.getText(self, t("Rename profile"), t("Name"),
                                        text=profile["name"])
        if ok and not self.rename_current(name):
            QMessageBox.information(self, t("Profiles"), t(
                "A profile needs a name of its own."))

    def _show_found_row(self):
        """The line under Programs only while it has something to say."""
        self.found.setVisible(bool(self.found.text()))

    def _finding(self):
        """Whether the program in front is about to be asked for."""
        return self._find_timer.isActive()

    def _find_program(self):
        if self.current() is self._default:
            return
        self._find_target, self._find_left = self.current(), 3
        self.find_button.setEnabled(False)
        self._say_find()
        self._find_timer.start()

    def _say_find(self):
        self.found.setText(t("Switch to the program… {seconds}", seconds=self._find_left))
        self._show_found_row()

    def _find_tick(self):
        self._find_left -= 1
        if self._find_left > 0:
            self._say_find()
            return
        self._find_timer.stop()
        self.find_button.setEnabled(self.current() is not self._default
                                    and self.matching_available())
        self._show_found()

    def _show_found(self):
        """Ask on a thread of its own: the asking is up to three subprocesses,
        and this is the main thread. The answer comes back through a signal."""
        self._asked = next(_QUESTIONS)
        asked, relay = self._asked, _relay()

        def work():
            relay.found.emit(asked, frontapp.program_name())

        threading.Thread(target=work, daemon=True).start()

    def _probed(self, _present):
        try:
            # Hidden while it has nothing to say; shown once the answer names
            # something missing, even if the editor was built before it came.
            self.detection.set(self.detection_text())
        except RuntimeError:
            pass  # an editor already deleted on the C++ side

    def _found(self, asked, name):
        # Only this editor's newest question: a slow earlier one must not land
        # on top of it, and another editor's is not this one's to show.
        if asked != self._asked:
            return
        target, self._find_target = self._find_target, None
        if not name:
            said = t("The program in front could not be found out.")
        elif target is None or not any(target is p for p in self._named):
            # Removed, or the settings reloaded, while the countdown ran.
            said = t("The profile changed meanwhile; nothing was added.")
        else:
            added = self.add_apps(name, target)
            shown = program_title(added[0] if added else name)
            said = (t("Added “{site}”.", site=shown) if added
                    else t("“{site}” is already listed.", site=shown))
        self.found.setText(said)
        self._show_found_row()
