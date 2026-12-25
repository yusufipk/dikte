"""Built-in desktop palettes shared by windows and recording indicators."""

import re
from pathlib import Path

from PyQt6.QtGui import QColor, QPalette

DEFAULT = "nord"
NAMES = {"nord": "Nord", "dark": "Classic dark", "light": "Classic light", "dracula": "Dracula"}

# Nord keeps the original blue workspace colors for existing installations.
PALETTES = {
    "nord": dict(base="#172434", surface="#213247", border="#3C5168", text="#F1F5FA",
                 muted="#B2C1D1", accent="#A5C7FA", accent_text="#172434", hover="#2B4059",
                 disabled_text="#8998A9", disabled_bg="#1C2B3D", capture_disabled="#687B93",
                 outline="#6F86A2", danger="#F08A8F"),
    "dark": dict(base="#101010", surface="#202020", border="#474747", text="#F5F5F5",
                 muted="#BBBBBB", accent="#DDDDDD", accent_text="#101010", hover="#303030",
                 disabled_text="#888888", disabled_bg="#181818", capture_disabled="#606060",
                 outline="#777777", danger="#FF8A8A"),
    "light": dict(base="#FFFFFF", surface="#F2F4F7", border="#B6BEC9", text="#1D2633",
                  muted="#526174", accent="#285DB5", accent_text="#FFFFFF", hover="#E2E7EF",
                  disabled_text="#687385", disabled_bg="#E9EDF2", capture_disabled="#91A8CD",
                  outline="#7A8597", danger="#B42318"),
    "dracula": dict(base="#282A36", surface="#303341", border="#626787", text="#F8F8F2",
                    muted="#BBC0D9", accent="#BD93F9", accent_text="#282A36", hover="#44475A",
                    disabled_text="#9096B0", disabled_bg="#282A36", capture_disabled="#706483",
                    outline="#8288AD", danger="#FF6E6E"),
}


WARN = {"nord": "#EBCB8B", "dark": "#E8C170", "light": "#8F5F00", "dracula": "#F1FA8C"}

# A paused recording's button: the amber of WARN as a surface. The light theme's
# is dark enough for text, and filled it would be a brown.
WARN_FILL = {"light": ("#F2B233", "#1D2633")}

# What is being recorded, the same colour in the window and in the indicator: a
# dictation or your side of a meeting (`rec`), a command for the assistant
# (`ask`) and what the speakers play (`them`).
SOUND = dict(rec="#F04E52", ask="#968CFF", them="#6EBEFF")
SOUND_LIGHT = dict(rec="#D52E3F", ask="#7048B4", them="#2460A0")

# Classic dark has a grey accent, the colour of its text: a link there is told
# from the words around it by a line under it instead of by its colour.
LINK_LINE = {"dark": "underline"}

# The focus frame of a filled button: the role that stands out from the fill
# and from the card around it.
RING = {"light": "text", "dracula": "text"}

# How far a card's edge leans from its fill towards the text colour. On the
# dark themes a filled card already stands out from the background; on white
# the light grey fill alone barely does, so the light theme draws a visible
# edge and the others a faint one.
CARD_EDGE = {"nord": 0.06, "dark": 0.08, "light": 0.16, "dracula": 0.06}

# What a notice strip is washed into and how strongly: the card fill on the
# dark themes. On white that grey turns the wash muddy, so the light theme
# tints the white itself, faintly, and leaves the rest to the edge and icon.
NOTICE = {"light": ("base", 0.08)}


def _mix(a, b, amount):
    a, b = a.lstrip("#"), b.lstrip("#")
    return "#" + "".join(
        f"{round(int(a[i:i + 2], 16) + (int(b[i:i + 2], 16) - int(a[i:i + 2], 16)) * amount):02X}"
        for i in (0, 2, 4))


def palette(name=DEFAULT):
    """The theme's colours, plus the tints derived from them: `tint` is the
    accent washed into the surface (a selected item), `danger_tint` the same
    for the danger colour."""
    colors = dict(PALETTES.get(name, PALETTES[DEFAULT]))
    colors["tint"] = _mix(colors["surface"], colors["accent"], 0.22)
    under, amount = NOTICE.get(name, ("surface", 0.18))
    colors["danger_tint"] = _mix(colors[under], colors["danger"], amount)
    # The selected home tab: the accent washed into the background, so the
    # solid accent stays for the one primary action on a screen.
    colors["tab"] = _mix(colors["base"], colors["accent"], 0.17)
    # The same on the track the home tabs sit in, where it has to stand out
    # from the track and still carry the text colour at full contrast.
    colors["selected_tab"] = _mix(colors["surface"], colors["accent"], 0.14)
    # A warning is amber in every theme; the danger colour stays for failures.
    colors["warn"] = WARN.get(name, WARN[DEFAULT])
    colors["warn_tint"] = _mix(colors[under], colors["warn"], amount)
    colors["warn_fill"], colors["on_warn"] = WARN_FILL.get(
        name, (colors["warn"], colors["accent_text"]))
    colors.update(SOUND_LIGHT if name == "light" else SOUND)
    # The edge of a filled card, so it separates from the window in every theme.
    colors["card_edge"] = _mix(colors["surface"], colors["text"],
                               CARD_EDGE.get(name, CARD_EDGE[DEFAULT]))
    # The track behind the home tabs: one segmented control, not five boxes.
    colors["track"] = _mix(colors["base"], colors["surface"], 0.7)
    colors["ring"] = colors[RING.get(name, "outline")]
    # Apply with nothing to apply: still shaped and placed as the primary
    # button, so the footer does not change its layout when an edit arrives.
    colors["primary_idle"] = _mix(colors["surface"], colors["accent"], 0.12)
    return colors


_STYLE = """
QWidget { color: @text; font-size: {+0}; }
QDialog, QWidget#home, QScrollArea, QScrollArea > QWidget > QWidget {
    background: @base;
}
QLabel { background: transparent; }
QLabel#brand { font-size: {+6}; font-weight: 700; }
QLabel#heading { font-size: {+6}; font-weight: 500; }
QLabel#heading[role="warn"] { color: @warn; }
QLabel#pagetitle { font-size: {+4}; font-weight: 600; }
QLabel#muted, QLabel#footer { color: @muted; }
QLabel#footer { padding: 4px 0; }
QLabel#models { color: @muted; font-size: {-1}; }
QFrame#result { background: @surface; border: 1px solid @card_edge; border-radius: 12px; }
QFrame#bubble { background: @tint; border-radius: 12px; }
QPushButton#tile {
    background: @surface; border: 1px solid @card_edge; border-radius: 12px;
    padding: 0; text-align: left;
}
QPushButton#tile[recommended="true"] { border-color: @accent; }
QPushButton#tile:hover { background: @hover; border-color: @accent; }
QPushButton#tile:focus { border: 2px solid @accent; }
QLabel#tiletitle { font-weight: 600; }
QLabel#warning { color: @warn; }
QFrame#segments { background: @track; border: 1px solid @card_edge; border-radius: 10px; }
QPushButton {
    background: @surface; border: 1px solid @border; border-radius: 7px;
    padding: 6px 10px; min-height: 18px;
}
QPushButton:hover { background: @hover; }
QPushButton:pressed, QPushButton:checked { background: @border; }
QPushButton:focus, QComboBox:focus, QLineEdit:focus, QPlainTextEdit:focus,
QTextBrowser:focus, QListWidget:focus { border: 2px solid @accent; }
QPushButton:disabled { color: @disabled_text; background: @disabled_bg; }
QPushButton#primary {
    background: @accent; color: @accent_text; border-color: @accent; font-weight: 600;
}
QPushButton#primary:hover { background: @accent; border-color: @text; }
/* The accent of every other focus frame would not show on a fill of it. */
QPushButton#primary:focus { border: 3px solid @ring; padding: 4px 8px; }
QPushButton#primary[roomy="true"]:focus { padding: 4px 14px; }
QPushButton#primary[footer="true"]:focus { padding: 5px 14px; }
/* Still shaped as the primary button: a pale fill until it can be pressed. */
QPushButton#primary:disabled {
    background: @primary_idle; color: @disabled_text; border: 1px solid @primary_idle;
}
QPushButton#primary[footer="true"] { padding: 7px 16px; }
/* The next step, on a page whose primary action is something else. */
QPushButton#accent { background: transparent; color: @accent; border-color: @accent; font-weight: 600; }
QPushButton#accent:hover { background: @tab; }
QPushButton[roomy="true"] { padding: 6px 16px; }
QPushButton#accent[roomy="true"] { padding: 2px 14px; }
QPushButton[opens="true"] { padding-right: 32px; }
QToolButton#tool[roomy="true"] { padding: 5px 14px 5px 11px; }
QPushButton#ghost {
    background: transparent; border: 1px solid @border; padding: 7px 14px;
}
QPushButton#ghost:hover { background: @hover; }
QPushButton#ghost:disabled { background: transparent; border-color: @border; color: @disabled_text; }
QPushButton#segment {
    background: @surface; border: 1px solid @outline; border-radius: 0; padding: 5px 14px;
}
QPushButton#segment[edge="first"] { border-top-left-radius: 7px; border-bottom-left-radius: 7px; }
QPushButton#segment[edge="last"] {
    border-top-right-radius: 7px; border-bottom-right-radius: 7px; border-left: none;
}
QPushButton#segment:hover { background: @hover; }
QPushButton#segment:checked { background: @tab; color: @accent; font-weight: 600; }
QPushButton#quiet { background: transparent; border: 1px solid transparent; }
QPushButton#quiet:hover { background: @hover; }
QPushButton#quiet:disabled { background: transparent; border-color: transparent; color: @disabled_text; }
QPushButton#link {
    background: transparent; border: none; color: @accent; padding: 2px 0; text-align: left;
    text-decoration: @link_line;
}
QPushButton#link:hover { text-decoration: underline; }
QPushButton#link:focus { border: none; text-decoration: underline; }
QPushButton#capture {
    background: @accent; color: @accent_text; border: 6px solid @surface;
    border-radius: 56px; padding: 0;
    min-width: 100px; max-width: 100px; min-height: 100px; max-height: 100px;
}
QPushButton#capture[live="rec"] { background: @rec; }
QPushButton#capture[live="warn"] { background: @warn_fill; }
/* The last recording is on its way: progress, and nothing to press. */
QPushButton#capture[live="busy"] { background: @surface; border-color: @card_edge; }
QPushButton#capture[live="busy"]:focus { border-color: @text; }
QPushButton#capture:focus { border-color: @text; }
QPushButton#capture:disabled { background: @capture_disabled; }
QPushButton#mode {
    border: 1px solid transparent; background: transparent; border-radius: 7px;
    padding: 5px 4px; color: @muted;
}
QPushButton#mode:hover { background: @hover; color: @text; }
QPushButton#mode:checked {
    background: @selected_tab; color: @text; border-color: @card_edge; font-weight: 600;
}
QPushButton#mode:focus { border: 2px solid @accent; }
/* Beside the tabs: their height, their corners and their edge. */
QPushButton#settings {
    background: @track; border-color: @card_edge; border-radius: 10px;
    padding: 0; min-height: 30px; min-width: 32px;
}
QPushButton#settings:hover { background: @hover; }
QPushButton#settings:focus { border: 2px solid @accent; }
QToolButton#disclosure {
    background: transparent; border: none; border-radius: 5px;
    padding: 2px 7px 2px 0; text-align: left; min-height: 20px;
}
QToolButton#disclosure:hover { background: @hover; }
QToolButton#disclosure:focus { border: 1px solid @accent; }
QGroupBox {
    border: 1px solid @border; border-radius: 10px;
    margin-top: 22px; padding: 6px 4px 2px 4px;
}
QGroupBox::title {
    subcontrol-origin: margin; subcontrol-position: top left;
    left: 2px; top: 2px; padding: 0; font-weight: 600;
}
QLineEdit, QPlainTextEdit, QTextBrowser, QListWidget, QComboBox, QSpinBox {
    background: @surface; border: 1px solid @outline; border-radius: 6px;
    padding: 5px 7px; selection-background-color: @accent; selection-color: @accent_text;
}
/* The combo box too: the field inside it takes its colours from the box. */
QLineEdit, QPlainTextEdit, QTextBrowser, QComboBox { placeholder-text-color: @muted; }
QLineEdit:disabled, QPlainTextEdit:disabled { placeholder-text-color: @disabled_text; }
QLineEdit:disabled, QPlainTextEdit:disabled, QListWidget:disabled,
QComboBox:disabled, QSpinBox:disabled {
    color: @disabled_text; background: @disabled_bg; border-color: @border;
}
/* Two more than a line edit's: its text keeps a margin of its own. */
QComboBox { padding-left: 9px; padding-right: 28px; min-height: 18px; }
/* Qt takes the arrow's width off the field of an editable one by itself. */
QComboBox:editable { padding-left: 7px; padding-right: 2px; }
QComboBox::drop-down {
    subcontrol-origin: border; subcontrol-position: top right;
    width: 26px; border: none; background: transparent;
}
QComboBox::down-arrow { image: url("__ICONS__/chevron-down@icon_suffix.svg"); width: 12px; height: 12px; }
/* Greyed out it is still a list, not a field to type in. */
QComboBox::down-arrow:disabled { image: url("__ICONS__/chevron-down-off@icon_suffix.svg"); }
QSpinBox { padding: 3px 20px 4px 0; min-height: 18px; }
QSpinBox > QLineEdit { border: none; background: transparent; padding: 0; }
QSpinBox::up-button, QSpinBox::down-button {
    subcontrol-origin: border; width: 20px; border: none; background: transparent;
}
QSpinBox::up-button { subcontrol-position: top right; border-top-right-radius: 5px; }
QSpinBox::down-button { subcontrol-position: bottom right; border-bottom-right-radius: 5px; }
QSpinBox::up-button:hover, QSpinBox::down-button:hover { background: @border; }
QSpinBox::up-arrow { image: url("__ICONS__/chevron-up@icon_suffix.svg"); width: 10px; height: 10px; }
QSpinBox::down-arrow { image: url("__ICONS__/chevron-down@icon_suffix.svg"); width: 10px; height: 10px; }
QProgressBar { background: @border; border: none; border-radius: 3px; }
QProgressBar::chunk { background: @accent; border-radius: 3px; }
QCheckBox { spacing: 7px; }
QCheckBox::indicator {
    width: 14px; height: 14px; border: 1px solid @outline;
    border-radius: 4px; background: @surface;
}
QCheckBox::indicator:hover { border-color: @accent; }
QCheckBox::indicator:checked {
    background: @accent; border-color: @accent;
    image: url("__ICONS__/check@icon_suffix.svg");
}
QCheckBox:focus::indicator { border-color: @text; }
QCheckBox:disabled { color: @disabled_text; }
QCheckBox::indicator:disabled { background: @disabled_bg; border-color: @disabled_text; }
QCheckBox::indicator:checked:disabled { background: @disabled_text; }
QComboBox QAbstractItemView { background: @surface; color: @text; selection-background-color: @border; }
QTableWidget {
    background: @surface; color: @text; border: 1px solid @border; border-radius: 5px;
    gridline-color: @border; alternate-background-color: @hover;
    selection-background-color: @accent; selection-color: @accent_text;
}
QTableWidget:focus { border: 2px solid @accent; }
QTableWidget::item { padding: 2px 4px; }
QTableWidget::item:selected { background: @accent; color: @accent_text; }
QHeaderView { background: @surface; }
QHeaderView::section {
    background: @base; color: @muted; border: none;
    border-right: 1px solid @border; border-bottom: 1px solid @border;
    padding: 5px 7px; font-weight: 600;
}
QTableCornerButton::section { background: @base; border: none; }
QTabWidget::pane { border: none; }
QTabBar::tab { background: @surface; padding: 10px; }
QTabBar::tab:selected { background: @border; }
QMenu { background: @surface; color: @text; border: 1px solid @border; padding: 4px; }
/* Only where the window under it lets the corners show through (widgets.Menu). */
QMenu[round="true"] { border-radius: 10px; }
QMenu::item { padding: 7px 14px 7px 10px; border-radius: 6px; }
QMenu::item:selected { background: @border; }
QMenu::item:disabled { color: @disabled_text; background: transparent; }
QMenu::icon { padding-left: 8px; }
QMenu::indicator { width: 16px; height: 16px; margin-left: 8px; }
QMenu::indicator:checked { image: url("__ICONS__/tick@icon_suffix.svg"); }
QMenu::separator { height: 1px; background: @border; margin: 4px 6px; }
QToolTip { background: @surface; color: @text; border: 1px solid @accent; }
QListWidget#nav {
    background: transparent; border: none; padding: 0; outline: 0;
}
QListWidget#nav:focus { border: none; }
QListWidget#nav::item {
    padding: 8px 10px; margin: 1px 0; border-radius: 8px; color: @muted;
}
QListWidget#nav::item:hover { background: @hover; color: @text; }
QListWidget#nav::item:selected { background: @tint; color: @text; }
QListWidget { outline: 0; }
QListWidget::item { padding: 5px 8px; border-radius: 6px; }
QListWidget::item:hover { background: @hover; }
QListWidget::item:selected { background: @tint; color: @text; }
QListWidget#rows { padding: 2px; outline: 0; }
QListWidget#rows::item { border: none; }
QFrame#result QListWidget#rows { background: transparent; border: none; padding: 0; }
QListWidget#rows[card="true"] {
    background: @surface; border: 1px solid @card_edge; border-radius: 12px; padding: 4px;
}
QListWidget#rows[card="true"]:focus { border: 2px solid @accent; }
/* Inside a titled box, whose frame is the list's own. */
QListWidget#rows[card="false"] {
    background: transparent; border: 2px solid transparent; border-radius: 8px; padding: 0;
}
QListWidget#rows[card="false"]:focus { border-color: @accent; }
QFrame#card { background: @surface; border: 1px solid @card_edge; border-radius: 12px; }
/* A frame around cards: it has the window's own colour, so they stand out. */
QFrame#pane { background: transparent; border: 1px solid @card_edge; border-radius: 12px; }
QSplitter#panes::handle { background: transparent; }
QFrame#sectionbox { border: 1px solid @border; border-radius: 10px; }
QFrame#card QLineEdit { background: @base; }
QFrame#card QPlainTextEdit, QFrame#card QTextBrowser {
    background: transparent; border: 2px solid transparent; border-radius: 8px; padding: 6px;
}
QFrame#result QPlainTextEdit[readOnly="true"], QFrame#result QTextBrowser {
    background: transparent; border: 2px solid transparent; border-radius: 8px; padding: 6px;
}
QFrame#card QPlainTextEdit:focus, QFrame#card QTextBrowser:focus,
QFrame#result QPlainTextEdit[readOnly="true"]:focus {
    border: 2px solid @accent; border-radius: 8px;
}
QFrame#result QPlainTextEdit#latest {
    background: transparent; border: 2px solid transparent; border-radius: 8px; padding: 6px;
}
QFrame#result QPlainTextEdit#latest:hover { border-color: @border; }
QFrame#result QPlainTextEdit#latest:focus { border-color: @accent; }
QPlainTextEdit[dim="true"] { color: @muted; }
QPlainTextEdit#original { background: @base; color: @muted; border-color: @border; }
QFrame#notice { background: @warn_tint; border: 1px solid @warn; border-radius: 8px; }
QFrame#noticeDanger { background: @danger_tint; border: 1px solid @danger; border-radius: 8px; }
QFrame#noticeInfo { background: @surface; border: 1px solid @outline; border-radius: 8px; }
/* The one compact button: 24 px, as tall as the strip's badge. */
QFrame#notice QPushButton#link, QFrame#noticeInfo QPushButton#link,
QFrame#noticeDanger QPushButton#link {
    background: transparent; border: 1px solid @outline; border-radius: 6px;
    padding: 2px 8px; color: @text; text-decoration: none;
}
QFrame#notice QPushButton#link:hover, QFrame#noticeInfo QPushButton#link:hover,
QFrame#noticeDanger QPushButton#link:hover { background: @hover; }
QFrame#notice QPushButton#link:focus, QFrame#noticeInfo QPushButton#link:focus,
QFrame#noticeDanger QPushButton#link:focus { border: 2px solid @text; padding: 1px 7px; }
QFrame#noticeDanger QToolButton#more {
    background: transparent; border: 1px solid @outline; border-radius: 6px;
    padding: 2px 6px; min-height: 18px;
}
QFrame#noticeDanger QToolButton#more:hover { background: @hover; }
QFrame#noticeDanger QToolButton#more:focus { border: 2px solid @text; padding: 1px 5px; }
QGroupBox#flat { border: none; margin-top: 0; padding: 0; }
QFrame#rule { background: @border; max-height: 1px; min-height: 1px; border: none; }
QFrame#vrule { background: @border; max-width: 1px; min-width: 1px; border: none; }
QLabel#section { font-weight: 600; font-size: {+2}; }
QLabel#meta { color: @muted; font-size: {-1}; }
QLabel#danger { color: @danger; }
QLabel#errorhead { color: @danger; font-weight: 600; }
QLabel#editortitle { font-size: {+3}; font-weight: 600; }
QLabel#keycap {
    background: @surface; border: 1px solid @outline; border-bottom-width: 2px;
    border-radius: 5px; padding: 1px 7px; font-size: {-1}; font-weight: 600;
}
QLabel#action { font-weight: 600; }
QLabel#badgeText {
    background: @tint; color: @text; border-radius: 8px; padding: 2px 9px;
    font-size: {-1}; font-weight: 600;
}
/* Its dashes are drawn by DropZone: Qt gives a dashed border solid corners. */
QFrame#dropzone { background: transparent; border: none; }
QLabel#chiptext { color: @muted; font-size: {-1}; }
QToolButton#chiplink {
    background: @surface; border: 1px solid @border; border-radius: 12px;
    color: @text; font-size: {-1}; padding: 2px 5px 2px 8px;
}
QToolButton#chiplink[opens="true"] { padding-right: 20px; }
QToolButton#chiplink:hover { background: @hover; border-color: @outline; }
/* An assistant that may do anything. */
QToolButton#chiplink[risk="true"] { background: @warn_tint; border-color: @warn; color: @warn; }
QToolButton#chiplink[risk="true"]:hover { border-color: @warn; }
QToolButton#profilechip {
    background: @surface; border: 1px solid @border; border-radius: 13px;
    color: @text; font-size: {-1}; padding: 3px 24px 3px 8px;
}
QToolButton#profilechip:hover { background: @hover; border-color: @outline; }
QToolButton#profilechip:focus { border: 1px solid @accent; }
QToolButton#profilechip::menu-indicator {
    image: url("__ICONS__/chevron-down@icon_suffix.svg"); width: 10px; height: 10px;
    subcontrol-origin: padding; subcontrol-position: center right; right: 9px;
}
QToolButton#chiplink:focus { border: 1px solid @accent; }
QPushButton#destructive { color: @danger; border-color: @danger; background: transparent; }
QPushButton#destructive:hover { background: @danger_tint; }
QPushButton#destructive:disabled { color: @disabled_text; border-color: @border; background: transparent; }
/* Beside the main button while something records: an icon and its word. */
QPushButton#pill, QPushButton#pillDanger, QToolButton#pillDanger {
    background: @surface; border: 1px solid @outline; border-radius: 18px;
    padding: 0 12px; min-height: 34px;
}
QPushButton#pillDanger, QToolButton#pillDanger { border-color: @danger; color: @danger; }
/* Its menu behind a line at its right end; the arrow is drawn by SplitPill, in
   the button's own colour. */
QToolButton#pillDanger { padding: 0 24px 0 11px; min-height: 31px; }
QToolButton#pillDanger::menu-button {
    subcontrol-origin: border; subcontrol-position: center right; width: 25px;
    background: transparent; border: none; border-left: 1px solid @danger;
    border-top-right-radius: 17px; border-bottom-right-radius: 17px;
}
QToolButton#pillDanger::menu-button:hover { background: @danger_tint; }
QToolButton#pillDanger::menu-arrow { image: none; width: 0; height: 0; }
/* In a row with ordinary buttons they have their height. */
QPushButton#pill[plain="true"], QPushButton#pillDanger[plain="true"] {
    border-radius: 16px; padding: 6px 10px; min-height: 18px;
}
/* What starts and ends a recording has the shape of the buttons around it. */
QPushButton[live="true"] { border-radius: 16px; }
QPushButton#pill:hover { background: @hover; }
QPushButton#pillDanger:hover, QToolButton#pillDanger:hover { background: @danger_tint; }
QPushButton#pill:focus { border: 2px solid @accent; }
QPushButton#pillDanger:focus, QToolButton#pillDanger:focus { border: 2px solid @danger; }
QToolButton#more, QToolButton#tool {
    background: @surface; border: 1px solid @border; border-radius: 7px;
    padding: 4px 8px; min-height: 19px;
}
QToolButton#more:hover, QToolButton#tool:hover { background: @hover; }
QToolButton#tool[danger="true"] { border-color: @danger; background: transparent; }
QToolButton#tool[danger="true"]:hover { background: @danger_tint; }
QToolButton#more::menu-indicator { image: none; width: 0; }
QToolButton#more:focus, QToolButton#tool:focus { border: 2px solid @accent; }
QToolButton#more:disabled, QToolButton#tool:disabled { color: @disabled_text; background: @disabled_bg; }
/* An icon that stands in a row or a card without a frame of its own. */
QToolButton#plain {
    background: transparent; border: 1px solid transparent; border-radius: 7px; padding: 5px;
}
QToolButton#plain:hover { background: @hover; }
QToolButton#plain:focus { border: 1px solid @accent; }
QPushButton::menu-indicator {
    image: url("__ICONS__/chevron-down@icon_suffix.svg"); width: 12px; height: 12px;
    subcontrol-origin: padding; subcontrol-position: center right; right: 10px;
}
QToolButton#info {
    background: transparent; border: 1px solid transparent; border-radius: 10px; padding: 1px;
}
QToolButton#info:hover { background: @hover; }
QToolButton#info:focus { border: 1px solid @accent; }
QLabel:disabled { color: @disabled_text; }
/* Scroll bars take the colour of whatever they sit on (the window, a card),
   never a band of their own; the corner between two bars does the same. The
   handle is slim and keeps clear of what it scrolls; the whole width takes the
   pointer. */
QScrollBar:vertical { background: transparent; width: 14px; }
QScrollBar::handle:vertical {
    background: @border; min-height: 24px; border-radius: 3px; margin: 1px 1px 1px 7px;
}
QScrollBar::handle:vertical:hover, QScrollBar::handle:vertical:pressed,
QScrollBar::handle:horizontal:hover, QScrollBar::handle:horizontal:pressed {
    background: @outline;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
QScrollBar:horizontal { background: transparent; height: 14px; }
QScrollBar::handle:horizontal {
    background: @border; min-width: 24px; border-radius: 3px; margin: 7px 1px 1px 1px;
}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0; }
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal { background: transparent; }
QAbstractScrollArea::corner { background: transparent; border: none; }
"""


# The body text size the type scale is built on when nothing else is known,
# and the smallest it gets: captions sit a point under it.
BODY_POINTS = 10.0


def _sizes(style, body):
    """Every "{+2}" in `style` as a point size that far from `body`: headings
    and captions keep their place above and below the text around them at
    whatever size the desktop has chosen, rather than a fixed pixel size that
    a large font overtakes."""
    body = body if body and body > 0 else BODY_POINTS
    return re.sub(r"\{([+-]\d+(?:\.\d+)?)\}",
                  lambda match: f"{max(6.0, body + float(match.group(1))):g}pt", style)


def stylesheet(name=DEFAULT, body=None):
    """The stylesheet for theme `name`, its type scale built on `body` (the
    point size of the text it is applied to)."""
    colors = palette(name)
    # The arrows, the check of a box and the tick of a menu are files, drawn
    # in each theme's muted, accent_text and text colours; Nord's have no
    # suffix.
    suffix = f"-{name}" if name in PALETTES and name != "nord" else ""
    result = _sizes(_STYLE, body).replace("@icon_suffix", suffix)
    result = result.replace("@link_line", LINK_LINE.get(name, "none"))
    for role, color in sorted(colors.items(), key=lambda item: -len(item[0])):
        result = result.replace("@" + role, color)
    return result.replace("__ICONS__", (Path(__file__).parent / "icons").as_posix())


def apply(widget, name=DEFAULT):
    colors = palette(name)
    native = QPalette(widget.palette())
    for role, color in (
        (QPalette.ColorRole.Window, "base"), (QPalette.ColorRole.Base, "surface"),
        (QPalette.ColorRole.AlternateBase, "hover"), (QPalette.ColorRole.Button, "surface"),
        (QPalette.ColorRole.WindowText, "text"), (QPalette.ColorRole.Text, "text"),
        (QPalette.ColorRole.ButtonText, "text"), (QPalette.ColorRole.PlaceholderText, "muted"),
        (QPalette.ColorRole.Highlight, "accent"), (QPalette.ColorRole.HighlightedText, "accent_text"),
    ):
        native.setColor(role, QColor(colors[color]))
    widget.setPalette(native)
    # Read by the painted widgets (list rows, glyphs) that draw their own
    # colours rather than going through the stylesheet.
    widget.setProperty("dikte_theme", name if name in PALETTES else DEFAULT)
    widget.setStyleSheet(stylesheet(name, max(BODY_POINTS, widget.font().pointSizeF())))
