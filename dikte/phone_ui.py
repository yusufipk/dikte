"""The settings as a QR code on screen, for the Android app's Scan QR button.

The same link `dikte phone` prints in a terminal (phone.link), drawn by
qr.matrix so no external tool is needed. The code carries API keys: it is
only ever painted into this window, never written to a file or the clipboard.
"""

from PyQt6.QtCore import QEvent, Qt
from PyQt6.QtGui import QColor, QImage, QPainter, QPixmap
from PyQt6.QtWidgets import QDialog, QLabel, QPushButton, QVBoxLayout

from . import phone, qr, widgets
from .i18n import t

QUIET = 4  # modules of white around the code, as the standard asks
SIZE = 360  # logical pixels the code aims for; the module size is whole
# Qt 6.6 and later; older ones still redraw for the screen in showEvent.
DPR_CHANGE = getattr(QEvent.Type, "DevicePixelRatioChange", None)


def picture(text, dpr=1.0):
    """The code as a black on white pixmap, every module a whole number of
    device pixels so a camera sees sharp edges at any display scale."""
    grid = qr.matrix(text, "L")
    count = len(grid) + 2 * QUIET
    scale = max(2, int(SIZE * dpr) // count)
    side = count * scale
    image = QImage(side, side, QImage.Format.Format_RGB32)
    image.fill(QColor("white"))
    painter = QPainter(image)
    black = QColor("black")
    for y, row in enumerate(grid):
        for x, dark in enumerate(row):
            if dark:
                painter.fillRect((x + QUIET) * scale, (y + QUIET) * scale, scale, scale, black)
    painter.end()
    pixmap = QPixmap.fromImage(image)
    pixmap.setDevicePixelRatio(dpr)
    return pixmap


def notes(conf, trimmed, unsaved):
    """What the code leaves out, one translated sentence each."""
    out = [t(line) for line in phone.notes(conf)]
    if trimmed:
        out.append(t("The dictionary is too long for one code and was left out."))
    if unsaved:
        out.append(t("Unsaved changes are not in the code."))
    return out


class PhoneDialog(QDialog):
    def __init__(self, conf, unsaved=False, parent=None):
        super().__init__(parent)
        self.setWindowTitle(t("Transfer to the phone"))
        column = QVBoxLayout(self)
        column.setContentsMargins(*[widgets.DIALOG_PAD] * 4)
        column.setSpacing(10)
        heading = QLabel(t("Connect the phone"))
        heading.setObjectName("editortitle")
        column.addWidget(heading)
        self.hint = QLabel(t("Open Dikte on the phone and tap Scan QR."))
        self.hint.setObjectName("muted")
        self.hint.setWordWrap(True)
        column.addWidget(self.hint)

        self.link, trimmed = phone.link(conf)
        self.code = QLabel()
        self.code.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.code.setToolTip(t("Do not share a picture of it."))
        # Drawn for the parent's screen now, and again for the screen the
        # dialog actually lands on (see showEvent and changeEvent).
        self._draw(parent.devicePixelRatioF() if parent is not None else 1.0)
        column.addWidget(self.code)

        # Said on screen, not only in a tooltip: a photo of this window is
        # the way the keys would leak, and nobody hovers before taking one.
        self.secret = widgets.Notice()
        self.secret.set(t("The code holds your API keys."), t("Do not share a picture of it."))
        column.addWidget(self.secret)

        self.status = widgets.StatusLine()
        said = notes(conf, trimmed, unsaved)
        if said:
            self.status.set(" ".join(said))
        column.addWidget(self.status)

        close = QPushButton(t("Close"))
        close.setDefault(True)
        close.clicked.connect(self.accept)
        column.addLayout(widgets.dialog_buttons(close))
        self.setMinimumWidth(420)
        # The pixmap holds the keys; it goes with the dialog, not with the
        # settings window the dialog is parented to.
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)

    def _draw(self, dpr):
        if getattr(self, "_dpr", None) != dpr:
            self._dpr = dpr
            self.code.setPixmap(picture(self.link, dpr))

    def showEvent(self, event):
        super().showEvent(event)
        self._draw(self.devicePixelRatioF())

    def changeEvent(self, event):
        super().changeEvent(event)
        if DPR_CHANGE is not None and event.type() == DPR_CHANGE:
            self._draw(self.devicePixelRatioF())
