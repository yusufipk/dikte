"""Menu-bar activation behavior, without constructing the whole application."""

import sys
import types
import unittest
from typing import cast
from unittest import mock

from PyQt6.QtCore import QPoint, QRect
from PyQt6.QtWidgets import (  # type: ignore[import-not-found]
    QApplication,
    QMenu,
    QSystemTrayIcon,
)

from dikte import app


_qt_app = QApplication.instance() or QApplication([])


class TrayClicks(unittest.TestCase):
    @staticmethod
    def target(*, recording=False, ask_state=app.IDLE):
        calls = []
        target = types.SimpleNamespace(
            recording=recording,
            ask_state=ask_state,
            menu=object(),
            tray=mock.Mock(),
            open_settings=lambda: calls.append("settings"),
            _toggle=lambda: calls.append("toggle"),
            _toggle_ask=lambda: calls.append("ask"),
        )
        return target, calls

    def test_macos_does_not_attach_the_native_context_menu(self):
        self.assertFalse(app._uses_native_tray_context_menu("darwin"))

    @unittest.skipUnless(sys.platform == "darwin", "requires macOS Qt")
    def test_native_menu_symbol_is_exported(self):
        self.assertTrue(callable(app.mac_window._native_menu()))

    def test_an_idle_macos_left_click_starts_dictation_only(self):
        target, calls = self.target()
        with mock.patch.object(sys, "platform", "darwin"):
            app.Dikte._tray_clicked(
                cast(app.Dikte, target), QSystemTrayIcon.ActivationReason.Trigger,
            )
        self.assertEqual(calls, ["toggle"])

    def test_a_macos_right_click_opens_the_menu_only(self):
        target, calls = self.target()
        target.menu = QMenu()
        target.menu.aboutToShow.connect(lambda: calls.append("refresh"))

        def popup(menu, _geometry):
            self.assertIs(menu, target.menu)
            menu.aboutToShow.emit()
            calls.append("menu")
            return True

        with (mock.patch.object(sys, "platform", "darwin"),
              mock.patch.object(app.mac_window, "popup_tray_menu", side_effect=popup) as show):
            app.Dikte._tray_clicked(
                cast(app.Dikte, target), QSystemTrayIcon.ActivationReason.Context,
            )
            app.Dikte._tray_clicked(
                cast(app.Dikte, target), QSystemTrayIcon.ActivationReason.Trigger,
            )
        show.assert_called_once_with(target.menu, target.tray.geometry.return_value)
        self.assertEqual(calls, ["refresh", "menu", "toggle"])

    def test_native_popup_uses_tray_geometry_on_either_screen(self):
        api = mock.Mock()
        popup = mock.Mock(return_value=False)  # dismissed without a choice
        api._as.return_value = popup
        api.selector.side_effect = lambda name: name
        native = mock.Mock(return_value=123)
        menu = object()
        primary = mock.Mock()
        primary.geometry.return_value = QRect(0, 0, 1440, 900)
        screen = mock.Mock()
        with (mock.patch.object(app.mac_window, "_appkit", return_value=api),
              mock.patch.object(app.mac_window, "_native_menu", return_value=native),
              mock.patch.object(app.mac_window.sip, "unwrapinstance", return_value=456),
              mock.patch.object(app.mac_window.QGuiApplication, "primaryScreen", return_value=primary),
              mock.patch.object(app.mac_window.QGuiApplication, "screenAt", return_value=screen)):
            for rect, expected in ((QRect(100, 0, 20, 30), (100, 870)),
                                   (QRect(-500, -300, 20, 30), (-500, 1170))):
                screen.geometry.return_value = QRect(rect.x(), rect.y(), 1000, 800)
                screen.availableGeometry.return_value = QRect(rect.x(), rect.y() + 30, 1000, 770)
                self.assertTrue(app.mac_window.popup_tray_menu(menu, rect))
                args = popup.call_args.args
                self.assertEqual((args[3].x, args[3].y), expected)
                self.assertEqual(args[:3], (123, b"popUpMenuPositioningItem:atLocation:inView:", None))
        self.assertEqual(native.call_count, 2)

    def test_invalid_geometry_uses_mouse_position(self):
        api = mock.Mock()
        point = app.mac_window._Point(19, 28)
        mouse = mock.Mock(return_value=point)
        popup = mock.Mock()
        api._as.side_effect = [mouse, popup]
        with (mock.patch.object(app.mac_window, "_appkit", return_value=api),
              mock.patch.object(app.mac_window, "_native_menu", return_value=lambda _: 123),
              mock.patch.object(app.mac_window.sip, "unwrapinstance"),
              mock.patch.object(app.mac_window.QGuiApplication, "primaryScreen")):
            self.assertTrue(app.mac_window.popup_tray_menu(object(), QRect()))
        self.assertIs(popup.call_args.args[3], point)

    def test_missing_symbol_or_null_menu_falls_back_once(self):
        for failure in (AttributeError("missing symbol"), None):
            with self.subTest(failure=failure):
                target, calls = self.target()
                target.menu = mock.Mock()
                native = mock.Mock(return_value=failure)
                loader = mock.Mock(side_effect=failure) if failure else mock.Mock(return_value=native)
                with (mock.patch.object(sys, "platform", "darwin"),
                      mock.patch.object(app.mac_window, "_appkit"),
                      mock.patch.object(app.mac_window, "_native_menu", loader),
                      mock.patch.object(app.mac_window.sip, "unwrapinstance"),
                      mock.patch.object(app.QCursor, "pos", return_value=QPoint(7, 8))):
                    app.Dikte._tray_clicked(target, QSystemTrayIcon.ActivationReason.Context)
                target.menu.popup.assert_called_once_with(QPoint(7, 8))
                self.assertEqual(calls, [])

    def test_missing_appkit_falls_back_once(self):
        target, _ = self.target()
        target.menu = mock.Mock()
        with (mock.patch.object(sys, "platform", "darwin"),
              mock.patch.object(app.mac_window, "_appkit", side_effect=OSError("no runtime")),
              mock.patch.object(app.QCursor, "pos", return_value=QPoint(7, 8))):
            app.Dikte._tray_clicked(target, QSystemTrayIcon.ActivationReason.Context)
        target.menu.popup.assert_called_once_with(QPoint(7, 8))

    def test_dismissing_native_menu_does_not_fall_back(self):
        target, _ = self.target()
        target.menu = mock.Mock()
        api = mock.Mock()
        api._as.return_value = mock.Mock(return_value=False)
        with (mock.patch.object(sys, "platform", "darwin"),
              mock.patch.object(app.mac_window, "_appkit", return_value=api),
              mock.patch.object(app.mac_window, "_native_menu", return_value=lambda _: 123),
              mock.patch.object(app.mac_window.sip, "unwrapinstance"),
              mock.patch.object(app.mac_window.QGuiApplication, "primaryScreen", return_value=None)):
            app.Dikte._tray_clicked(target, QSystemTrayIcon.ActivationReason.Context)
        target.menu.popup.assert_not_called()

    def test_a_recording_macos_left_click_stops_dictation(self):
        target, calls = self.target(recording=True)
        with mock.patch.object(sys, "platform", "darwin"):
            app.Dikte._tray_clicked(
                cast(app.Dikte, target), QSystemTrayIcon.ActivationReason.Trigger,
            )
        self.assertEqual(calls, ["toggle"])

    def test_a_recording_macos_left_click_stops_the_agent_capture(self):
        target, calls = self.target(recording=True, ask_state=app.RECORDING)
        with mock.patch.object(sys, "platform", "darwin"):
            app.Dikte._tray_clicked(
                cast(app.Dikte, target), QSystemTrayIcon.ActivationReason.Trigger,
            )
        self.assertEqual(calls, ["ask"])

    def test_other_platforms_keep_left_click_recording(self):
        target, calls = self.target()
        with mock.patch.object(sys, "platform", "linux"):
            app.Dikte._tray_clicked(
                cast(app.Dikte, target), QSystemTrayIcon.ActivationReason.Trigger,
            )
        self.assertEqual(calls, ["toggle"])

    def test_rebuilding_the_tray_does_not_duplicate_activation_handling(self):
        target = app.Dikte.__new__(app.Dikte)
        target.app = types.SimpleNamespace(quit=lambda: None)
        target.tray = QSystemTrayIcon()
        target._refresh_update = lambda: None
        target._set_icon = lambda name: None
        calls = []
        target._tray_clicked = lambda reason: calls.append(reason)
        target.tray.activated.connect(target._tray_clicked)

        app.Dikte._build_tray(target)
        app.Dikte._build_tray(target)
        target.tray.activated.emit(QSystemTrayIcon.ActivationReason.Trigger)

        self.assertEqual(calls, [QSystemTrayIcon.ActivationReason.Trigger])

    def test_other_platforms_attach_the_menu_once(self):
        for platform in ("linux", "win32"):
            with self.subTest(platform=platform), mock.patch.object(sys, "platform", platform):
                target = app.Dikte.__new__(app.Dikte)
                target.app = types.SimpleNamespace(quit=lambda: None)
                target.tray = mock.Mock()
                target._refresh_update = lambda: None
                target._set_icon = lambda name: None
                app.Dikte._build_tray(target)
                target.tray.setContextMenu.assert_called_once_with(target.menu)


if __name__ == "__main__":
    unittest.main()
