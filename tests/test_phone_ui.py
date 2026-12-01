"""The settings window's QR code for the Android app."""

from PyQt6.QtWidgets import QApplication

from dikte import i18n
from dikte import phone
from dikte import phone_ui
from dikte import qr
from tests.support import DikteTest

_app = QApplication.instance() or QApplication([])


class Picture(DikteTest):
    def test_every_module_is_a_whole_number_of_pixels_with_a_quiet_zone(self):
        link = phone.SCHEME + "z" + "A" * 1500
        count = len(qr.matrix(link, "L")) + 2 * phone_ui.QUIET
        for dpr in (1.0, 1.25, 2.0):
            image = phone_ui.picture(link, dpr).toImage()
            self.assertEqual(image.width(), image.height())
            self.assertEqual(image.width() % count, 0)
            self.assertGreaterEqual(image.width() // count, 2)
            # The corner is quiet zone, and the finder pattern starts four
            # modules in.
            scale = image.width() // count
            self.assertEqual(image.pixelColor(0, 0).name(), "#ffffff")
            inside = phone_ui.QUIET * scale
            self.assertEqual(image.pixelColor(inside, inside).name(), "#000000")


class Dialog(DikteTest):
    def test_it_draws_the_code_and_says_what_is_left_out(self):
        conf = self.config(transcribe_provider="local", cleanup_provider="claude")
        dialog = phone_ui.PhoneDialog(conf, unsaved=True)
        self.addCleanup(dialog.deleteLater)
        self.assertFalse(dialog.code.pixmap().isNull())
        said = dialog.status.text()
        for line in phone.notes(conf):
            self.assertIn(line, said)
        self.assertIn("Unsaved changes are not in the code.", said)

    def test_a_complete_setup_has_nothing_to_say(self):
        conf = self.config(transcribe_provider="openrouter", openrouter_api_key="k",
                           cleanup_provider="openrouter")
        dialog = phone_ui.PhoneDialog(conf)
        self.addCleanup(dialog.deleteLater)
        self.assertEqual(dialog.status.text(), "")

    def test_the_notes_are_translated(self):
        conf = self.config(transcribe_provider="local", cleanup_provider="claude")
        # After the config, which sets the language it was saved with.
        i18n.set_language("tr")
        for line in phone_ui.notes(conf, trimmed=True, unsaved=True):
            self.assertNotIn(line, (*phone.notes(conf),
                                    "The dictionary is too long for one code and was left out.",
                                    "Unsaved changes are not in the code."))
