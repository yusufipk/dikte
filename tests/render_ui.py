"""Capture native Qt client areas with isolated settings and sample data.

Run with python -m tests.render_ui --output DIRECTORY. CI explicitly selects
xcb, cocoa or windows before importing the test package; the default local
test backend remains offscreen. No audio, API request or input is generated.
Window decorations, native file dialogs and compositor effects are excluded.
"""

import argparse
import html
import json
import platform
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from PyQt6.QtCore import QCoreApplication, QEvent, QPoint, QRect, QT_VERSION_STR, Qt
from PyQt6.QtGui import QFontInfo, QHelpEvent
from PyQt6.QtWidgets import QApplication, QLabel, QLineEdit, QScrollArea, QWidget

from tests.test_ui import Settings
from dikte import config as cfg, i18n, overlay, profiles, settings_ui, theme, worker
from dikte.home_ui import HomeWindow

SAMPLE = "Bir sonraki sürüm için kayıt kontrollerini tamamlayalım. Ayarları gözden geçirip uygulamayı üç platformda da deneyelim."
CASES = (
    ("dictation", 620, 560), ("dictation-wide", 1900, 1000),
    ("file", 620, 640), ("meeting", 680, 760), ("ask", 680, 640),
    ("settings-general", 720, 760),
    ("settings-api", 720, 760), ("settings-assistant", 720, 760),
    ("settings-shortcuts", 720, 640), ("overlay", 220, 48),
    # The text lengths and the formality on the indicator: as each one, before the profile is
    # known, under the pointer, paused, opening, squeezed on a narrow screen,
    # just stopped, halfway through drawing in to its right corner, and gone
    # again while the text is being worked on. The tooltip of the first length
    # above a bar in a bottom corner, and of the last below one in a top corner.
    # Once in English, whose words are the longer ones.
    ("overlay-short", 0, 0), ("overlay-normal", 0, 0), ("overlay-long", 0, 0),
    ("overlay-unknown", 0, 0), ("overlay-hover", 0, 0), ("overlay-paused", 0, 0),
    ("overlay-opening", 0, 0), ("overlay-narrow", 0, 0), ("overlay-busy", 0, 0),
    ("overlay-stopped", 0, 0), ("overlay-cleaning", 0, 0), ("overlay-tooltip", 0, 0),
    ("overlay-tooltip-top", 0, 0),
    ("overlay-shrinking", 0, 0), ("overlay-english", 0, 0),
    # With a formality marked, and the tooltip of the marked one.
    ("overlay-formal", 0, 0), ("overlay-formal-paused", 0, 0),
    ("overlay-casual-english", 0, 0), ("overlay-tooltip-formal", 0, 0),
    ("settings-general-lengths", 720, 760), ("settings-general-lengths-wide", 1500, 1000),
    ("settings-general-lengths-unused", 720, 760),
    ("settings-general-lengths-unused-wide", 1500, 1000), ("settings-profiles", 720, 760),
    # The smallest window: the link to the lengths goes under their box.
    ("settings-profiles-narrow", 520, 760), ("settings-general-lengths-narrow", 520, 760),
    ("settings-profiles-focus", 720, 760),
    # Just led there by the link on the profiles page.
    ("settings-general-arrived", 720, 760),
)


def settle():
    for _ in range(5):
        QApplication.processEvents()


def capture(widget, path, width, height):
    # Native styles and fonts still render; monitor size does not constrain
    # wide-window cases, and the runner's other windows cannot cover them.
    widget.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    widget.resize(width, height)
    widget.show()
    settle()
    pixmap = widget.grab()
    if pixmap.isNull() or not pixmap.save(str(path), "PNG"):
        raise RuntimeError(f"Could not capture {path.name}")
    font = QFontInfo(widget.font())
    result = {
        "file": path.name, "requested_size": [width, height],
        "logical_size": [widget.width(), widget.height()],
        "pixel_size": [pixmap.width(), pixmap.height()],
        "device_pixel_ratio": pixmap.devicePixelRatio(),
        "font": font.family(), "font_points": font.pointSizeF(),
        "horizontal_overflow": [],
    }
    for area in widget.findChildren(QScrollArea):
        if area.isVisible() and area.horizontalScrollBar().maximum() > 0:
            result["horizontal_overflow"].append(area.horizontalScrollBar().maximum())
    widget.hide()
    print(f"Captured {path.name}: {result['logical_size']}, {font.family()}", flush=True)
    return result


def sample_screen(indicator, width):
    """A screen of a known size: the offscreen one is too narrow for the whole
    bar at 2x, and the bar gives way to the screen it is on."""
    screen = mock.Mock()
    screen.name.return_value = "sample"
    screen.availableGeometry.return_value = QRect(0, 0, width, 1080)
    return mock.patch.object(indicator, "_screen", return_value=screen)


def show_lengths(indicator, case, conf):
    """A dictation's indicator with the text lengths on it, as `case` says."""
    indicator.dismiss()
    indicator.corner = {"overlay-shrinking": "bottom-right",
                        "overlay-tooltip-top": "top-right"}.get(case, "bottom-left")
    indicator.offer_lengths({"overlay-short": "short", "overlay-long": "long",
                             "overlay-unknown": ""}.get(case, "normal"),
                            formality="formal" if "formal" in case else
                            "casual" if "casual" in case else "")
    with sample_screen(indicator, 320 if case == "overlay-narrow" else 1920):
        indicator.show_recording()
        indicator._anim.stop()
        if case == "overlay-opening":
            indicator._still_opening()
        else:
            indicator.push_level(0.2)
        indicator.set_seconds(12)
        indicator.levels = [0.15, 0.3, 0.7, 0.4] * (overlay.BARS // 4) + [0.2] * (overlay.BARS % 4)
        indicator.set_paused(case.endswith("-paused"))
        if case == "overlay-hover":
            indicator._hover("long")
        if case in ("overlay-stopped", "overlay-shrinking", "overlay-busy", "overlay-cleaning"):
            line = worker.Pipeline._cleanup_stage(
                profiles.with_length(profiles.choose(conf), "short"))
            if case == "overlay-cleaning":
                indicator.expect(line)
            indicator.show_busy(i18n.t("Transcribing…"))
            indicator._anim.stop()
            if case == "overlay-stopped":
                # Not to run out before the picture is taken.
                indicator._letting_go.start(60000)
            else:
                indicator._letting_go.stop()
                indicator._let_go()
                # Held at a third of the way for the picture, or taken to its end.
                indicator._drawing_in.pause()
                indicator._drawing_in.setCurrentTime(
                    overlay.DRAW_IN_MS // (3 if case == "overlay-shrinking" else 1))
            if case == "overlay-cleaning":
                indicator.show_busy(line)
                indicator._anim.stop()
        indicator._presence_anim.setCurrentTime(indicator._presence_anim.duration())
        indicator._state_anim.setCurrentTime(indicator._state_anim.duration())
        if case != "overlay-shrinking" and indicator._shrinking:
            indicator._drawing_in.setCurrentTime(overlay.DRAW_IN_MS)


def with_tooltip(indicator, index):
    """The bar and the tooltip of one choice, a window of its own, together as
    they lie on the screen."""
    key, _word, box = (indicator._length_boxes() + indicator._formality_boxes())[index]
    point = QPoint(round(box.center().x()), 24)
    indicator._hover(key)
    with sample_screen(indicator, 1920):
        QApplication.sendEvent(indicator, QHelpEvent(
            QEvent.Type.ToolTip, point, indicator.mapToGlobal(point)))
    tip = indicator._tip
    area = indicator.geometry().united(tip.geometry()).adjusted(-12, -12, 12, 12)
    desk = QWidget()
    desk.setStyleSheet("background: #808080")
    desk.resize(area.size())
    for window in (indicator, tip):
        picture = QLabel(desk)
        picture.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        picture.setPixmap(window.grab())
        picture.setGeometry(window.geometry().translated(-area.topLeft()))
    return desk


def capture_theme(name, output):
    harness = Settings("runTest")
    # Keep the actual platform's application branches as well as Qt's style.
    harness.platform = sys.platform
    harness.setUp()
    try:
        harness.enterContext(mock.patch.object(settings_ui.SettingsWindow, "_sources_once", return_value=[]))
        conf = harness.config(
            theme=name, ui_language="tr", transcribe_provider="openrouter",
            openrouter_api_key="screenshot-only", openrouter_transcribe_model="openai/whisper-1",
            cleanup_provider="openrouter", assistant_provider="openrouter",
        )
        i18n.set_language("tr")
        cfg.append_history({"ts": "2026-09-09 14:32:00", "duration": 18,
                            "elapsed": 2, "text": SAMPLE, "raw": SAMPLE})
        settings = harness.window(conf)
        settings.keep_audio.setText("Ses kayıtlarını sakla (örnek kayıt klasörü)")
        settings.assistant_dir.setPlaceholderText("Proje klasörü")
        for field in settings.findChildren(QLineEdit):
            if field.isReadOnly() and "__main__.py toggle" in field.text():
                field.setText("dikte toggle")
        settings._saved_form = settings._form_values()
        settings._show_dirty()
        controller = SimpleNamespace(
            conf=conf, state="idle", ask_state="idle", meeting_state="idle",
            recording=False, paused=False, home_messages={}, meeting_message="",
            paste_override={}, meeting_elapsed=SimpleNamespace(elapsed=lambda: 12000),
            _recorded_seconds=lambda: 12, open_settings=settings.show,
        )
        for method in ("reset_conversation", "_toggle_pause", "_cancel", "_start_over", "cancel_ask",
                       "cancel_meeting", "_toggle_meeting", "start", "stop", "start_ask", "stop_ask"):
            setattr(controller, method, mock.Mock())
        home = HomeWindow(controller, settings)
        harness.addCleanup(home.deleteLater)
        harness.addCleanup(home.close)
        home._timer.stop()
        settings.file_label.setText("örnek-kayıt.wav")
        settings.file_output.setPlainText(SAMPLE)
        indicator = overlay.Overlay(theme_name=name)
        harness.addCleanup(indicator.deleteLater)
        harness.addCleanup(indicator.close)
        images = []
        for case, width, height in CASES:
            i18n.set_language("en" if case.endswith("-english") else "tr")
            if case.startswith("settings-general-lengths"):
                settings.show_page("general")
                settings.overlay_lengths.setChecked(True)
                settings.cleanup_enabled.setChecked(not "unused" in case)
                widget = settings
            elif case.startswith("settings-"):
                # The link to the setting is only there while that is off.
                settings.overlay_lengths.setChecked(not case.endswith(("-focus", "-arrived")))
                settings.cleanup_enabled.setChecked(True)
                settings.show_page(case.removeprefix("settings-").removesuffix("-narrow")
                                   .removesuffix("-focus").removesuffix("-arrived"))
                if case.endswith("-arrived"):
                    settings._go_to("general", settings.overlay_lengths)
                if case.endswith("-focus"):
                    # A window off the screen is never made the active one.
                    settings.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
                    settings.show()
                    settings.profiles_editor.indicator_link.setFocus()
                    QApplication.setActiveWindow(settings)
                widget = settings
            elif case == "overlay":
                indicator.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
                indicator.show_recording()
                indicator._presence_anim.setCurrentTime(indicator._presence_anim.duration())
                indicator._anim.stop()
                indicator.set_seconds(12)
                indicator.levels = [0.15, 0.3, 0.7, 0.4] * (overlay.BARS // 4) + [0.2] * (overlay.BARS % 4)
                widget = indicator
                width, height = indicator.width(), indicator.height()
            elif case.startswith("overlay-"):
                show_lengths(indicator, case, conf)
                widget = (with_tooltip(indicator, -1 if case.endswith(("top", "formal")) else 0)
                          if "tooltip" in case else indicator)
                width, height = widget.width(), widget.height()
            else:
                home.show_mode("dictation" if case == "dictation-wide" else case)
                widget = home
            images.append(capture(widget, output / f"{name}-{case}.png", width, height))
        return images
    finally:
        harness.doCleanups()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--expect-platform")
    args = parser.parse_args()
    app = QApplication.instance()
    backend = app.platformName()
    if args.expect_platform and backend != args.expect_platform:
        parser.error(f"Expected {args.expect_platform}, got {backend}")
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    manifest = {
        "system": platform.system(), "python": platform.python_version(),
        "qt": QT_VERSION_STR, "qpa_backend": backend,
        "qt_style": app.style().objectName(), "language": "tr",
        "scope": "Native Qt client-area renders with sample data and isolated settings. No real recording, API call, window decorations, native file dialogs or compositor validation.",
        "images": [],
    }
    for name in theme.NAMES:
        manifest["images"].extend(capture_theme(name, output))
        (output / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    title = f"Dikte: {manifest['system']} / {backend} / Qt {QT_VERSION_STR}"
    cards = "".join(
        f'<figure><a href="{entry["file"]}"><img loading="lazy" src="{entry["file"]}"></a><figcaption>{html.escape(entry["file"])}</figcaption></figure>'
        for entry in manifest["images"]
    )
    (output / "index.html").write_text(
        '<!doctype html><meta charset="utf-8"><title>' + html.escape(title) + '</title>'
        '<style>body{font:16px system-ui;background:#eee;color:#222;margin:24px}main{display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:20px}figure{margin:0}img{width:100%;height:340px;object-fit:contain;object-position:top}figcaption{padding:8px}</style>'
        '<h1>' + html.escape(title) + '</h1><p>' + html.escape(manifest["scope"]) + '</p><main>' + cards + '</main>',
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
