"""The text lengths and the formality on the recording indicator: what a click
means for the dictation being spoken and the ones after it, and that nothing
about it can cost that dictation."""

import contextlib
import io
import threading
from unittest import mock

from PyQt6.QtCore import QEvent, QPoint, QPointF, QRect, Qt
from PyQt6.QtGui import QHelpEvent, QMouseEvent
from PyQt6.QtWidgets import QApplication

from dikte import api, app, config as cfg, i18n, overlay, profiles, profiles_ui, settings_ui, theme, worker
from tests.support import DikteTest, make_wav, speech
from tests.test_worker import ChainBase

# One application for the whole run; Qt allows no second one.
_app = QApplication.instance() or QApplication([])

THROUGH = Qt.WindowType.WindowTransparentForInput
CONCISE = "Where two phrasings say the same thing"
COMPLETE = "Keep the speaker's full phrasing"


def click(widget, x, button=Qt.MouseButton.LeftButton, y=24):
    point = QPointF(x, y)
    widget.mousePressEvent(QMouseEvent(
        QEvent.Type.MouseButtonPress, point, point, button, button,
        Qt.KeyboardModifier.NoModifier))


def click_length(widget, key):
    boxes = widget._length_boxes() + widget._formality_boxes()
    box = next(box for name, _word, box in boxes if name == key)
    click(widget, box.center().x())


class Choices(DikteTest):
    """The length as a part of a recording's Choice."""

    def choice(self, **values):
        self.conf = self.config(**values)
        return profiles.choose(self.conf)

    def prompt(self, choice, **kwargs):
        return self.conf.cleanup_prompt(profile=choice, **kwargs)

    def test_the_names_are_the_ones_the_indicator_draws(self):
        self.assertEqual(list(profiles.LENGTH_NAMES), list(profiles.LENGTHS))
        self.assertEqual(set(overlay.LENGTH_TIPS), set(profiles.LENGTHS))
        self.assertEqual(set(profiles.LENGTH_RESULTS), set(profiles.LENGTHS))
        for names in (profiles.FORMALITY_NAMES, profiles.FORMALITY_RESULTS,
                      overlay.FORMALITY_TIPS):
            self.assertEqual(tuple(names), profiles.STYLE["formality"])
        # The bar tells the two groups apart by the key alone.
        self.assertFalse(set(profiles.FORMALITY_NAMES) & set(profiles.LENGTHS))

    def test_the_profile_editor_calls_them_the_same(self):
        labels = profiles_ui.STYLE_LABELS["brevity"][1]
        for key, brevity in profiles.LENGTHS.items():
            self.assertEqual(labels[brevity], profiles.LENGTH_NAMES[key])

    def test_the_progress_line_names_a_pick(self):
        stage = worker.Pipeline._cleanup_stage
        chat = self.choice(profiles=[{"name": "Chat"}], profile_override="Chat")
        german = self.choice(profile_default={"translate_to": "de"})
        for choice, length, line in (
                (self.choice(), "", "Cleaning up…"),
                (self.choice(), "short", "Cleaning up, keeping it short…"),
                (chat, "", "Cleaning up (Chat)…"),
                (chat, "long", "Cleaning up (Chat), keeping the full wording…"),
                (german, "", "Translating into German…"),
                (german, "short", "Translating into German, keeping it short…")):
            with self.subTest(line=line):
                self.assertEqual(stage(profiles.with_length(choice, length)), line)

    def test_the_progress_line_names_the_formality_too(self):
        plain = self.choice()   # reading a config sets the language
        self.addCleanup(i18n.set_language, i18n.language())
        for language, length, formality, line in (
                ("en", "", "formal", "Cleaning up, in a formal tone…"),
                ("en", "short", "casual", "Cleaning up, keeping it short, in a casual tone…"),
                ("en", "", "", "Cleaning up…"),
                ("tr", "", "formal", "Resmi bir dille temizleniyor…"),
                ("tr", "short", "neutral", "Kısaltılarak, nötr bir dille temizleniyor…")):
            with self.subTest(line=line):
                i18n.set_language(language)
                choice = profiles.with_formality(profiles.with_length(plain, length), formality)
                self.assertEqual(worker.Pipeline._cleanup_stage(choice), line)

    def test_a_formality_replaces_the_profiles_and_nothing_else(self):
        choice = self.choice(profile_default={
            "style": {"brevity": "complete", "formality": "formal"}})
        prompt = self.prompt(profiles.with_formality(choice, "casual"))
        self.assertIn("relaxed, conversational register", prompt)
        self.assertNotIn("formal register", prompt)
        self.assertIn(COMPLETE, prompt)
        # None is a pick too, and not the same as not picking.
        off = profiles.with_formality(choice, "")
        self.assertEqual((off.formality, off.style), ("", {"brevity": "complete"}))
        self.assertEqual(profiles.formality_of(choice), "formal")
        self.assertEqual(profiles.formality_of(off), "")
        for broken in (None, "rude", ["formal"], 3):
            with self.subTest(formality=broken):
                self.assertIs(profiles.with_formality(choice, broken), choice)

    def test_translating_without_cleanup_follows_a_picked_formality(self):
        choice = self.choice(cleanup_enabled=False, profile_default={
            "style": {"brevity": "complete", "formality": "formal"}, "translate_to": "de"})
        self.assertEqual(profiles.formality_of(choice, tidying=False), "")
        self.assertEqual(self.prompt(profiles.with_formality(choice, "")), self.prompt(choice))
        prompt = self.prompt(profiles.with_formality(choice, "casual"))
        self.assertIn("relaxed, conversational register", prompt)
        self.assertNotIn(COMPLETE, prompt)

    def test_a_pick_is_written_into_its_own_profile(self):
        conf = self.config(profile_default={"style": {"sentences": "short"}}, profiles=[
            {"id": "aa", "name": "Chat", "apps": ["slack"], "style": {"brevity": "complete"}},
            {"name": "Older"}])
        older = profiles.by_name(conf, "Older")["id"]   # stored before there were ids
        for ident, style in (("", {"brevity": "concise"}), ("aa", {"brevity": ""}),
                             (older, {"formality": "formal"})):
            self.assertTrue(profiles.keep(conf, ident, style))
            self.assertFalse(profiles.keep(conf, ident, style))   # as it already is
        self.assertFalse(profiles.keep(conf, "gone", {"brevity": "concise"}))
        self.assertEqual(profiles.default_profile(conf)["style"],
                         {"sentences": "short", "brevity": "concise"})
        chat, old = profiles.named_profiles(conf)
        self.assertEqual((chat["style"], chat["apps"]), ({}, ["slack"]))
        self.assertEqual((old["style"], old["id"]), ({"formality": "formal"}, older))

    def test_no_preference_wins_over_a_learned_one(self):
        learned = {"brevity": "concise", "sentences": "short"}
        for learning, left in ((True, {"sentences": "short"}), (False, learned)):
            with self.subTest(learning=learning):
                conf = self.config(style_learning=learning, profile_default={"learned": learned})
                profiles.keep(conf, "", {"brevity": ""})
                self.assertEqual(profiles.length_of(profiles.choose(conf)), "normal")
                self.assertEqual(profiles.default_profile(conf)["learned"], left)

    def test_the_progress_line_is_one_sentence_in_turkish(self):
        stage = worker.Pipeline._cleanup_stage
        chat = self.choice(profiles=[{"name": "İş"}], profile_override="İş")
        german = self.choice(profile_default={"translate_to": "de"})
        plain = self.choice()   # reading a config sets the language
        self.addCleanup(i18n.set_language, i18n.language())
        i18n.set_language("tr")
        for choice, length, line in (
                (plain, "short", "Kısaltılarak temizleniyor…"),
                (plain, "normal", "Normal uzunlukta temizleniyor…"),
                (chat, "long", "Tam uzunlukta temizleniyor (İş)…"),
                (german, "short", "Kısaltılarak Almanca diline çevriliyor…")):
            with self.subTest(line=line):
                self.assertEqual(stage(profiles.with_length(choice, length)), line)

    def test_it_starts_from_what_the_profile_says(self):
        for brevity, length in (("concise", "short"), (None, "normal"), ("complete", "long")):
            style = {"brevity": brevity} if brevity else {}
            with self.subTest(length=length):
                choice = self.choice(profile_default={"style": style})
                self.assertEqual(profiles.length_of(choice), length)

    def test_a_pick_replaces_the_brevity_and_nothing_else(self):
        choice = self.choice(profile_default={
            "style": {"brevity": "complete", "formality": "formal"},
            "instruction": "Write numbers as digits"})
        prompt = self.prompt(profiles.with_length(choice, "short"))
        self.assertIn(CONCISE, prompt)
        self.assertNotIn(COMPLETE, prompt)
        self.assertIn("formal register", prompt)
        self.assertIn("Write numbers as digits", prompt)

    def test_normal_takes_the_profiles_brevity_off(self):
        choice = self.choice(profile_default={"style": {"brevity": "concise"}})
        picked = profiles.with_length(choice, "normal")
        self.assertEqual(profiles.length_of(picked), "normal")
        self.assertNotIn(CONCISE, self.prompt(picked))

    def test_no_pick_and_a_broken_one_change_nothing(self):
        choice = self.choice()
        for length in ("", None, "huge", ["short"], 3):
            with self.subTest(length=length):
                self.assertIs(profiles.with_length(choice, length), choice)
        self.assertIsNone(profiles.with_length(None, "short"))

    def test_a_pick_counts_even_with_the_profile_style_switched_off(self):
        choice = self.choice(profile_style=False,
                             profile_default={"style": {"brevity": "complete"}})
        self.assertEqual(profiles.length_of(choice), "normal")
        self.assertIn(CONCISE, self.prompt(profiles.with_length(choice, "short")))

    def test_translating_without_cleanup_follows_the_pick_alone(self):
        choice = self.choice(cleanup_enabled=False, profile_default={
            "style": {"brevity": "complete", "formality": "formal"}, "translate_to": "de"})
        self.assertEqual(profiles.length_of(choice, tidying=False), "normal")
        for speech in ("en", "tr"):
            untouched = self.prompt(choice, speech=speech)
            for length in ("", "normal"):
                self.assertEqual(self.prompt(profiles.with_length(choice, length),
                                             speech=speech), untouched)
        prompt = self.prompt(profiles.with_length(choice, "short"))
        self.assertIn(CONCISE, prompt)
        self.assertNotIn("formal register", prompt)


class Row(ChainBase):
    """The length has to outlive a run that failed."""

    def test_a_failed_dictation_is_retried_at_the_length_picked_for_it(self):
        choice = profiles.with_length(profiles.choose(self.conf), "short")
        self.run_chain(profile=choice, transcribe_error=api.ApiError("bad key"))
        row = cfg.read_history()[0]
        self.assertEqual(row["length"], "short")
        self.assertEqual(profiles.again(self.conf, row).style, {"brevity": "concise"})

    def test_a_retry_has_the_formality_picked_for_it(self):
        self.conf["profile_default"] = {"style": {"formality": "formal"}}
        for picked, style in (("casual", {"formality": "casual"}), ("", {})):
            with self.subTest(picked=picked):
                # A failed run takes the recording it was given with it.
                self.wav = make_wav(self.path("clip.wav"), speech(2.0))
                choice = profiles.with_formality(profiles.choose(self.conf), picked)
                self.run_chain(profile=choice, transcribe_error=api.ApiError("bad key"))
                row = cfg.read_history()[-1]
                self.assertEqual(row["formality"], picked)
                self.assertEqual(profiles.again(self.conf, row).style, style)

    def test_a_row_without_a_pick_is_the_row_it_always_was(self):
        self.run_chain(profile=profiles.choose(self.conf))
        self.assertNotIn("length", cfg.read_history()[0])
        self.assertNotIn("formality", cfg.read_history()[0])


class Bar(DikteTest):
    def bar(self, length="normal", width=1920, **kwargs):
        widget = overlay.Overlay(**kwargs)
        self.addCleanup(widget.deleteLater)
        self.addCleanup(widget.close)
        self.area = QRect(100, 50, width, 1080)
        screen = mock.Mock()
        screen.name.return_value = "sample"
        screen.availableGeometry.return_value = self.area
        self.enterContext(mock.patch.object(widget, "_screen", return_value=screen))
        # The machine running the tests may have Reduce Motion turned on.
        self.enterContext(mock.patch.object(overlay, "reduce_motion", return_value=False))
        self.picked, self.toned = [], []
        widget.length_picked.connect(self.picked.append)
        widget.formality_picked.connect(self.toned.append)
        widget.offer_lengths(length)
        return widget

    def assertThrough(self, widget, through):
        self.assertEqual(bool(widget.windowFlags() & THROUGH), through)
        # Whatever else changes, the keyboard stays with the target window.
        self.assertTrue(widget.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus)
        self.assertTrue(widget.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)
        self.assertTrue(widget.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating))
        self.assertEqual(widget.focusPolicy(), Qt.FocusPolicy.NoFocus)

    def draw_in(self, widget):
        """The moment after a recording and the drawing in that follows it."""
        widget._letting_go.stop()
        widget._let_go()
        widget._drawing_in.setCurrentTime(overlay.DRAW_IN_MS)

    def test_clipped_choices_cannot_be_clicked_or_hovered(self):
        for corner in ("bottom-left", "bottom-right"):
            with self.subTest(corner=corner):
                widget = self.bar(corner=corner)
                widget.show_recording()
                short = widget._length_boxes()[0][2].center().x()
                formal = widget._formality_boxes()[-1][2].center().x()
                widget._drawing_in.setStartValue(short + 5)
                widget._drawing_in.setEndValue(float(widget.width()))
                widget._drawing_in.start()
                widget._drawing_in.pause()
                widget._drawing_in.setCurrentTime(0)
                hidden = formal if "left" in corner else short
                point = QPointF(hidden, 24)
                widget.mouseMoveEvent(QMouseEvent(
                    QEvent.Type.MouseMove, point, point, Qt.MouseButton.NoButton,
                    Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier))
                click(widget, hidden)
                self.assertEqual(widget._hovered, "")
                self.assertEqual((self.picked, self.toned), ([], []))
                visible = short + widget._paint_offset()
                point = QPointF(visible, 24)
                widget.mouseMoveEvent(QMouseEvent(
                    QEvent.Type.MouseMove, point, point, Qt.MouseButton.NoButton,
                    Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier))
                click(widget, visible)
                self.assertEqual(widget._hovered, "short")
                self.assertEqual(self.picked, ["short"])

    def test_offered_nothing_it_is_the_bar_it_always_was(self):
        widget = self.bar(None)
        with mock.patch.object(widget, "setWindowFlag") as rebuilt:
            widget.show_recording()
            widget.push_level(0.4)
            widget.grab()
            click(widget, 150)
            widget.show_busy("Transcribing…")
            widget.show_done("Pasted")
            widget.dismiss()
            widget.show_recording()
        rebuilt.assert_not_called()
        self.assertThrough(widget, True)
        self.assertEqual(widget.width(), overlay.MIN_WIDTH)
        self.assertEqual(widget._ribbon_width(), widget.width())
        self.assertEqual(self.picked, [])

    def test_a_click_picks_a_length_and_the_recording_goes_on(self):
        widget = self.bar("normal")
        widget.show_recording()
        self.assertThrough(widget, False)
        self.assertEqual(widget.height(), overlay.HEIGHT)
        for key in ("short", "long", "normal"):
            click_length(widget, key)
            self.assertEqual((widget.length, widget.state), (key, "recording"))
            self.assertTrue(widget.showing)
            widget.grab()
        self.assertEqual(self.picked, ["short", "long", "normal"])

    def test_only_a_left_click_on_another_length_says_anything(self):
        widget = self.bar("short")
        widget.show_recording()
        click(widget, 26)                      # the red dot
        click(widget, 130)                     # the clock
        click_length(widget, "short")          # already marked
        long = widget._length_boxes()[2][2].center().x()
        click(widget, long, Qt.MouseButton.RightButton)
        self.assertEqual((self.picked, widget.state), ([], "recording"))
        # The whole height of the bar counts, not only the control drawn in it.
        click(widget, long, y=2)
        self.assertEqual(self.picked, ["long"])
        # So does the gap before the first one, and the half of the gap before
        # the formality that is nearer.
        click_length(widget, "normal")
        click(widget, widget._length_boxes()[-1][2].right() + overlay.STYLE_GAP / 2 - 1)
        click(widget, widget._length_boxes()[0][2].left() - 3)
        self.assertEqual(self.picked, ["long", "normal", "long", "short"])
        self.assertEqual(self.toned, [])
        # And the end of the bar, where a pointer aimed at the last word
        # overshoots.
        click(widget, widget._formality_boxes()[0][2].left() - overlay.STYLE_GAP / 2 + 1)
        click(widget, widget.width() - 1)
        self.assertEqual(self.toned, ["casual", "formal"])
        # Which picks and never takes away: only the marked word itself does.
        self.ask_tip(widget, widget.width() - 2)
        self.assertEqual(widget._tip.text(), overlay.FORMALITY_TIPS["formal"])
        click(widget, widget.width() - 1)
        self.assertEqual((self.toned, widget.formality), (["casual", "formal"], "formal"))

    def test_the_formality_is_one_of_three_or_none(self):
        widget = self.bar("normal")
        widget.show_recording()
        self.assertEqual(widget.accessibleDescription(), "Text length: Normal")
        for key, marked in (("casual", "casual"), ("formal", "formal"), ("formal", ""),
                            ("neutral", "neutral")):
            click_length(widget, key)
            self.assertEqual((widget.formality, widget.length), (marked, "normal"))
            widget.grab()
        self.assertEqual((self.toned, self.picked), (["casual", "formal", "", "neutral"], []))
        self.assertEqual(widget.accessibleDescription(),
                         "Text length: Normal, Formality: Neutral")
        self.assertEqual(widget.state, "recording")

    def test_a_long_progress_line_stays_on_the_screen(self):
        line = "Translating into Portuguese, keeping a normal length, in a neutral tone…"
        for width in (1920, 540):
            with self.subTest(width=width):
                widget = self.bar(None, width=width)
                widget.show_busy(line)
                self.assertTrue(self.area.contains(widget.geometry()))
                self.assertLessEqual(widget.width(), overlay.BUSY_WIDTH)
        widget.show_done(line)
        widget._drawing_in.setCurrentTime(overlay.DRAW_IN_MS)
        self.assertLessEqual(widget.width(), overlay.MAX_WIDTH)

    def test_a_formality_clicked_off_looks_off_under_the_pointer(self):
        def word(widget):
            box = widget._formality_boxes()[1][2].toRect()
            return widget.grab(box).toImage()

        widget = self.bar("normal")
        widget.show_recording()
        widget._presence_anim.setCurrentTime(160)
        widget._anim.stop()
        plain = word(widget)
        widget._hover("neutral")
        lit = word(widget)
        self.assertNotEqual(lit, plain)
        click_length(widget, "neutral")
        click_length(widget, "neutral")
        self.assertEqual(word(widget), plain)
        # The pointer coming back to it lights it as any other.
        widget._hover("formal")
        widget._hover("neutral")
        self.assertEqual(word(widget), lit)

    def test_a_double_click_does_not_take_it_off_again(self):
        def twice(key):
            click_length(widget, key)
            boxes = widget._length_boxes() + widget._formality_boxes()
            point = next(box for name, _word, box in boxes if name == key).center()
            widget.mouseDoubleClickEvent(QMouseEvent(
                QEvent.Type.MouseButtonDblClick, point, point, Qt.MouseButton.LeftButton,
                Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
        widget = self.bar("normal")
        widget.show_recording()
        twice("formal")
        twice("short")
        self.assertEqual((self.toned, self.picked), (["formal"], ["short"]))

    def test_without_room_for_it_the_formality_stays_away(self):
        widget = self.bar(width=340)
        widget.show_recording()
        self.assertEqual(widget._formality_boxes(), [])
        click(widget, widget.width() - 1)
        self.assertEqual((self.picked, self.toned), (["long"], []))
        narrow = widget.width()
        # And is there once the bar moves to a screen that has the room.
        widget._screen().availableGeometry.return_value = QRect(100, 50, 1920, 1080)
        widget._reposition()
        self.assertGreater(widget.width(), narrow)
        self.assertEqual(len(widget._formality_boxes()), 3)
        self.assertGreater(widget.width(), widget._formality_boxes()[-1][2].right())

    def test_a_pause_keeps_them(self):
        widget = self.bar()
        widget.show_recording()
        widget.set_paused(True)
        click_length(widget, "long")
        self.assertTrue(widget.paused)
        self.assertEqual(self.picked, ["long"])
        widget.grab()

    def test_a_pause_turns_the_mark_down_until_the_pointer_is_back(self):
        def fill(widget):
            box = widget._length_boxes()[0][2]
            picture = widget.grab().toImage()
            ratio = picture.devicePixelRatio()
            return picture.pixelColor(round((box.left() + 5) * ratio),
                                      round(box.center().y() * ratio)).name()

        widget = self.bar("short")
        widget.show_recording()
        widget._presence_anim.setCurrentTime(160)
        self.assertEqual(fill(widget), widget.colors["mark"].name())
        # The one under the pointer is only lit.
        widget.offer_lengths("long")
        widget._hover("short")
        self.assertEqual(fill(widget), widget.colors["lit"].name())
        widget._hover("")
        widget.offer_lengths("short")
        widget.set_paused(True)
        widget._state_anim.setCurrentTime(140)
        self.assertEqual(fill(widget), widget.colors["mark_held"].name())
        widget._hover("normal")
        self.assertEqual(fill(widget), widget.colors["mark"].name())

    def test_only_a_dictation_shows_them(self):
        widget = self.bar()
        for show in (lambda: widget.show_recording(asking=True), widget.show_meeting,
                     lambda: widget.show_busy("Transcribing…"),
                     lambda: widget.show_done("Pasted"), lambda: widget.show_error("No")):
            widget.dismiss()
            show()
            with self.subTest(state=widget.state):
                self.assertFalse(widget.choosing)
                self.assertThrough(widget, True)
                click(widget, widget.width() - 40)
                widget.grab()
        self.assertEqual(self.picked, [])

    def test_the_window_is_not_rebuilt_between_a_recording_and_its_outcome(self):
        widget = self.bar()
        widget.show_recording()
        with mock.patch.object(widget, "setWindowFlag") as rebuilt:
            widget.show_busy("Transcribing…")
            self.assertLive(widget, False)
            widget._letting_go.timeout.emit()
            self.assertLive(widget, True)
            widget.show_done("Pasted")
            self.assertLive(widget, True)
            # The next dictation, on a bar still showing the one before it.
            widget.show_recording()
            self.assertLive(widget, False)
            click_length(widget, "long")
            # X11 fixes the clickable area at the size the bar has when its
            # clicks come back, so that has to be the full one.
            # Asked of the window and not of the widget, which already has its
            # new size while the hidden window still has the old one.
            take = widget._take_clicks
            for hidden in (False, True):
                sizes = []
                widget.show_busy("Transcribing…")
                self.draw_in(widget)
                if hidden:
                    widget.dismiss()
                with mock.patch.object(widget, "_take_clicks", side_effect=lambda on: (
                        sizes.append((on, widget.windowHandle().width())), take(on))):
                    widget.show_recording()
                with self.subTest(hidden=hidden):
                    self.assertGreater(widget.width(), overlay.MIN_WIDTH)
                    self.assertEqual(sizes, [(True, widget.width())])
                    self.assertLive(widget, False)
        self.assertEqual(self.picked, ["long"])
        rebuilt.assert_not_called()
        # A meeting coming up on the same bar takes no clicks.
        widget.show_meeting()
        self.assertThrough(widget, True)
        self.assertLive(widget, True)
        self.assertTrue(widget.isVisible())

    def clicks_taken(self, widget, act):
        """What the window was told while `act` ran: (through, its width)."""
        told = []
        take = widget._take_clicks

        def spy(on):
            handle = widget.windowHandle()
            with mock.patch.object(handle, "setFlag", side_effect=lambda _flag, through: (
                    told.append((through, handle.width())))):
                take(on)

        with mock.patch.object(widget, "_take_clicks", side_effect=spy):
            act()
        return told

    def test_a_bar_that_was_another_one_before_is_clickable_all_over(self):
        """X11 is given the area while the window still has the size of what it
        showed before, so it has to be given again once the bar is up."""
        for before in ("show_recording", "show_meeting", "show_error"):
            with self.subTest(before=before):
                widget = self.bar(None)
                getattr(widget, before)(*["No"] if before == "show_error" else [])
                widget.dismiss()
                widget.offer_lengths("normal")
                # Off and on, because Qt passes on only what changed.
                self.assertEqual(self.clicks_taken(widget, widget.show_recording),
                                 [(True, widget.width()), (False, widget.width())])
                self.assertGreater(widget.width(), overlay.MIN_WIDTH)

    def test_the_clickable_area_grows_with_the_bar(self):
        """X11 keeps it at the size the bar had when it was given."""
        widget = self.bar(width=300)
        with mock.patch.object(overlay.QGuiApplication, "platformName", return_value="xcb"):
            widget.show_recording()
            narrow = widget.width()
            self.assertEqual(self.clicks_taken(widget, widget._tick), [])
            widget._screen().availableGeometry.return_value = QRect(100, 50, 1920, 1080)
            widget._reposition()
            self.assertGreater(widget.width(), narrow)
            again = [(True, widget.width()), (False, widget.width())]
            widget._last_tick -= 0.034
            self.assertEqual(self.clicks_taken(widget, widget._tick), again)
            self.assertEqual(self.clicks_taken(widget, widget._tick), [])
            # A screen with another scale: as wide in points, not in pixels.
            with mock.patch.object(widget, "devicePixelRatioF", return_value=2.0):
                widget._last_tick -= 0.034
                self.assertEqual(self.clicks_taken(widget, widget._tick), again)

    def assertLive(self, widget, through):
        """What the window on screen has, which the widget's flags do not say."""
        self.assertEqual(bool(widget.windowHandle().flags() & THROUGH), through)

    def test_it_holds_its_shape_for_a_moment_after_the_recording(self):
        """A click aimed at a length just then must not reach the window below."""
        widget = self.bar(corner="bottom-left")
        widget.show_recording()
        wide = widget.geometry()
        widget.show_busy("Transcribing…")
        widget.show_busy("Cleaning up…")
        self.assertTrue(widget._letting_go.isActive())
        self.assertEqual(widget.geometry(), wide)
        self.assertLive(widget, False)
        click(widget, widget.width() - 20)
        self.assertEqual(self.picked, [])
        self.draw_in(widget)
        self.assertEqual(widget.width(), overlay.MIN_WIDTH)
        self.assertLive(widget, True)
        # One put away before that moment is over is through when it is back.
        widget.show_recording()
        widget.show_busy("Transcribing…")
        widget.dismiss()
        self.assertFalse(widget._letting_go.isActive())
        widget.show_busy("Transcribing…")
        self.assertLive(widget, True)
        self.assertEqual(widget.width(), overlay.MIN_WIDTH)

    def test_it_draws_in_while_the_clicks_already_go_through(self):
        for corner in ("bottom-left", "bottom-right"):
            with self.subTest(corner=corner):
                widget = self.bar(corner=corner)
                widget.show_recording()
                widget._presence_anim.setCurrentTime(160)
                wide = widget.geometry()
                widget.show_busy("Transcribing…")
                widget._state_anim.setCurrentTime(140)
                widget._letting_go.stop()
                widget._let_go()
                self.assertLive(widget, True)
                widget._drawing_in.pause()
                widget._drawing_in.setCurrentTime(overlay.DRAW_IN_MS // 3)
                # Only the painting narrows until it is over, towards the corner.
                self.assertEqual(widget.geometry(), wide)
                self.assertTrue(overlay.MIN_WIDTH < widget._across() < wide.width())
                picture = widget.grab().toImage()
                left = picture.pixelColor(4, picture.height() // 2).alpha()
                right = picture.pixelColor(picture.width() - 5, picture.height() // 2).alpha()
                self.assertEqual((left > 0, right > 0),
                                 (corner == "bottom-left", corner == "bottom-right"))
                # A stage that comes in the middle of it keeps the room it needs.
                widget.show_busy("Cleaning up (A profile with a long name)…")
                wanted = widget._wanted
                self.assertGreater(wanted, overlay.MIN_WIDTH)
                widget._drawing_in.setCurrentTime(overlay.DRAW_IN_MS)
                self.assertEqual(widget.width(), wanted)

    def test_it_draws_in_once_for_the_two_lines_that_follow(self):
        first, second = "Transcribing…", "Cleaning up, keeping it short…"
        widget = self.bar()
        widget.show_recording()
        widget.expect(second)
        widget.show_busy(first)
        self.draw_in(widget)
        width = widget.width()
        widget.show_busy(second)
        self.assertEqual(widget.width(), width)
        self.assertGreater(width, overlay.MIN_WIDTH)
        # The outcome has the width of its own words, and so has the next bar
        # that nobody told what to expect.
        widget.show_done("Pasted")
        widget._drawing_in.setCurrentTime(overlay.DRAW_IN_MS)
        self.assertEqual(widget.width(), overlay.MIN_WIDTH)
        widget.show_busy(first)
        self.assertEqual(widget.width(), overlay.MIN_WIDTH)

    def test_a_recording_that_starts_while_it_draws_in_has_the_whole_bar(self):
        widget = self.bar()
        widget.show_recording()
        wide = widget.geometry()
        widget.show_busy("Transcribing…")
        widget._letting_go.stop()
        widget._let_go()
        widget.show_recording()
        self.assertEqual((widget.geometry(), widget._across()), (wide, wide.width()))
        self.assertLive(widget, False)
        widget.show_busy("Transcribing…")
        widget._letting_go.stop()
        widget._let_go()
        widget.dismiss()
        self.assertFalse(widget._shrinking)
        widget.show_done("Pasted")
        self.assertEqual(widget.width(), overlay.MIN_WIDTH)

    def test_each_length_says_what_it_does(self):
        widget = self.bar()
        widget.show_recording()
        self.assertTrue(widget.testAttribute(Qt.WidgetAttribute.WA_AlwaysShowToolTips))
        for key, _word, box in widget._length_boxes():
            self.ask_tip(widget, box.center().x())
            self.assertTrue(widget._tip.isVisible())
            self.assertEqual(widget._tip.text(), overlay.LENGTH_TIPS[key])
            if key == "normal":
                # Without the built-in instruction nothing says that
                # filler and repetition go.
                widget.offer_lengths("normal", tidied=False)
                self.ask_tip(widget, box.center().x())
                self.assertEqual(widget._tip.text(), overlay.PLAIN_NORMAL_TIP)
        for key, _word, box in widget._formality_boxes():
            self.ask_tip(widget, box.center().x())
            self.assertEqual(widget._tip.text(), overlay.FORMALITY_TIPS[key])
            click_length(widget, key)
            self.ask_tip(widget, box.center().x())
            self.assertEqual(widget._tip.text(), overlay.FORMALITY_OFF_TIP)
        self.ask_tip(widget, 26)   # the red dot has nothing to say
        self.assertFalse(widget._tip.isVisible())

    def ask_tip(self, widget, x):
        point = QPoint(round(x), 24)
        QApplication.sendEvent(widget, QHelpEvent(
            QEvent.Type.ToolTip, point, widget.mapToGlobal(point)))

    def test_a_tooltip_goes_with_what_it_was_about(self):
        def left(widget):
            QApplication.sendEvent(widget, QEvent(QEvent.Type.Leave))

        for name, end in {
                "left": left, "moved on": lambda widget: widget._hover("long"),
                "clicked": lambda widget: click_length(widget, "long"),
                "stopped": lambda widget: widget.show_busy("Transcribing…"),
                "put away": lambda widget: widget.dismiss(),
                "ran out": lambda widget: widget._tip._timer.timeout.emit()}.items():
            with self.subTest(end=name):
                widget = self.bar("normal")
                widget.show_recording()
                widget._hover("short")
                self.ask_tip(widget, widget._length_boxes()[0][2].center().x())
                tip = widget._tip
                self.assertTrue(tip.isVisible())
                # It takes neither the clicks nor the keyboard.
                self.assertTrue(tip.windowFlags() & THROUGH)
                self.assertTrue(tip.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus)
                self.assertTrue(tip.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating))
                end(widget)
                self.assertFalse(tip.isVisible())

    def test_a_length_found_out_late_is_marked_without_moving_anything(self):
        widget = self.bar(None)
        widget.offer_lengths("")
        widget.show_recording()
        widget.grab()
        before = widget.geometry()
        self.assertEqual(widget.accessibleDescription(), "")
        widget.offer_lengths("long")
        self.assertEqual(widget.geometry(), before)
        self.assertEqual(widget.accessibleDescription(), "Text length: Full")

    def test_the_lengths_fade_with_the_bar_after_the_recording(self):
        """No empty half while it keeps its shape, and the pick still to be
        seen, beside what is going on now."""
        def right_half(widget):
            picture = widget.grab().toImage()
            half = picture.width() // 2
            return picture.copy(half, 0, picture.width() - half, picture.height())

        widget = self.bar("short")
        widget.show_recording()
        widget._presence_anim.setCurrentTime(160)
        widget._anim.stop()
        boxes = widget._length_boxes()
        widget.show_busy("Working…")
        widget._state_anim.setCurrentTime(140)
        widget._anim.stop()
        self.assertEqual(widget._fading(), overlay.FADED)
        # Not with a Mock, which would keep the painter alive after its paint
        # device is gone and take the process down later.
        drawn = []
        with mock.patch.object(widget, "_draw_message", lambda *_a: drawn.append("words")), \
                mock.patch.object(widget, "_draw_waveform", lambda *_a: drawn.append("level")):
            widget.grab()
        self.assertEqual(set(drawn), {"words"})
        # Nothing of it moves, however long the words of the stage are.
        self.assertEqual(widget._length_boxes(), boxes)
        short = right_half(widget)
        widget.length = "long"
        self.assertNotEqual(right_half(widget), short)   # which one is marked shows
        widget._letting_go.stop()
        widget._let_go()
        widget._drawing_in.pause()
        widget._drawing_in.setCurrentTime(overlay.DRAW_IN_MS // 3)
        self.assertTrue(0 < widget._fading() < overlay.FADED)
        # A stage that needs their room has it.
        widget.show_busy("Cleaning up (A profile with a long name)…")
        self.assertEqual(widget._fading(), 0)
        widget.show_busy("Working…")
        widget._drawing_in.setCurrentTime(overlay.DRAW_IN_MS)
        self.assertEqual(widget._fading(), 0)
        # An outcome is not the end of the recording's bar.
        widget.show_recording()
        widget.show_done("Pasted")
        self.assertEqual(widget._fading(), 0)

    def test_a_tooltip_never_covers_the_bar(self):
        for corner in ("top-left", "top-right", "bottom-left", "bottom-right"):
            widget = self.bar(corner=corner)
            widget.show_recording()
            for key, _word, box in widget._length_boxes() + widget._formality_boxes():
                with self.subTest(corner=corner, key=key):
                    self.ask_tip(widget, box.center().x())
                    tip = widget._tip
                    self.assertTrue(tip.isVisible())
                    self.assertFalse(tip.geometry().intersects(widget.geometry()))
                    self.assertTrue(self.area.contains(tip.geometry()))
                    # Between the ends of the bar, or flush with the outer one.
                    ends = (tip.geometry().left() - widget.geometry().left(),
                            widget.geometry().right() - tip.geometry().right())
                    if tip.width() <= widget.width():
                        self.assertGreaterEqual(min(ends), 0)
                    else:
                        self.assertEqual(ends[0 if "left" in corner else 1], 0)

    def test_a_click_before_the_length_is_known_settles_it(self):
        widget = self.bar(None)
        widget.offer_lengths("")
        widget.show_recording()
        click_length(widget, "normal")
        self.assertEqual(self.picked, ["normal"])
        self.assertEqual(widget.accessibleDescription(), "Text length: Normal")

    def test_offered_only_once_the_recording_is_up(self):
        """Cleanup off: whether the profile translates is found out late."""
        widget = self.bar(None)
        widget.show_recording()
        widget.offer_lengths("normal")
        self.assertTrue(widget.choosing and widget.isVisible())
        self.assertThrough(widget, False)

    def test_the_lengths_stay_put_when_the_sound_arrives(self):
        for language in ("en", "tr"):
            i18n.set_language(language)
            widget = self.bar()
            widget.show_recording()
            before = widget.geometry()
            widget._still_opening()
            widget.grab()
            self.assertEqual(widget.geometry(), before)
            self.assertEqual(widget._opening_line(), i18n.t("Mic opening…"))
            widget.push_level(0.5)
            self.assertEqual(widget.geometry(), before)
            self.assertLessEqual(widget.width() - widget._formality_width(),
                                 overlay.MAX_WIDTH)

    def test_every_corner_and_a_narrow_screen_keep_it_on_the_screen(self):
        i18n.set_language("tr")
        for corner in ("top-left", "top-right", "bottom-left", "bottom-right"):
            for width in (1920, 800, 340, 320):
                with self.subTest(corner=corner, width=width):
                    widget = self.bar(corner=corner, width=width)
                    widget.show_recording()
                    self.assertTrue(self.area.contains(widget.geometry()))
                    widget.grab()
                    # Still a level to read, a clock, and whole words.
                    self.assertGreaterEqual(widget._bars()[-1], 14 if width >= 800 else 7)
                    left, bar, step, count = widget._bars()
                    self.assertLess(left + (count - 1) * step + bar, widget._ribbon_width() - 45)
                    metrics = overlay.QFontMetrics(widget._length_font(True))
                    for _key, word, box in widget._length_boxes():
                        self.assertGreaterEqual(box.width(), metrics.horizontalAdvance(word))
                    metrics = overlay.QFontMetrics(widget._label_font())
                    self.assertLessEqual(metrics.horizontalAdvance(widget._opening_line()),
                                         widget._ribbon_width() - 46)
                    click_length(widget, "long")
                    self.assertEqual(self.picked, ["long"])

    def test_longer_words_make_a_wider_bar_not_a_cut_one(self):
        widget = self.bar()
        widget.show_recording()
        usual = widget.width()
        words = {"Short": "Kısaltılmış", "Normal": "Olduğu gibi", "Full": "Ayrıntılı"}
        with mock.patch.object(overlay, "t", side_effect=lambda text, **_k: words.get(text, text)):
            widget.show_recording()
        self.assertGreater(widget.width(), usual)
        for _key, word, box in widget._length_boxes():
            room = overlay.QFontMetrics(widget._length_font(True)).horizontalAdvance(word)
            self.assertGreaterEqual(box.width(), room)

    def test_the_pointer_marks_what_a_click_would_pick(self):
        widget = self.bar()
        widget.show_recording()
        self.assertTrue(widget.hasMouseTracking())
        point = widget._length_boxes()[2][2].center()
        widget.mouseMoveEvent(QMouseEvent(
            QEvent.Type.MouseMove, point, point, Qt.MouseButton.NoButton,
            Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier))
        self.assertEqual(widget._hovered, "long")
        self.assertEqual(widget.cursor().shape(), Qt.CursorShape.PointingHandCursor)
        widget.grab()
        # Hidden under the pointer, it comes up again with nothing lit.
        widget.dismiss()
        self.assertEqual(widget._hovered, "")
        self.assertEqual(widget.cursor().shape(), Qt.CursorShape.ArrowCursor)

    def test_the_words_are_readable_in_every_theme(self):
        def light(color):
            parts = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
                     for c in (color.redF(), color.greenF(), color.blueF())]
            return 0.2126 * parts[0] + 0.7152 * parts[1] + 0.0722 * parts[2]
        for name in theme.NAMES:
            colors = overlay.Overlay(theme_name=name).colors
            # The words, and the fill that says which length is marked: its
            # weight and colour say so too, so it only has to be seen.
            for front, behind, least in (
                    ("muted", "track", 4.5), ("text", "hover", 4.5), ("text", "mark", 4.5),
                    ("text", "base", 4.5), ("mark", "track", 1.35), ("text", "lit", 4.5),
                    # Under the pointer is not marked, not even beside a mark
                    # that a pause has turned down.
                    ("mark", "lit", 1.25), ("text", "surface", 4.5),
                    # Held, it is quieter, but still the one that is marked.
                    ("text_held", "mark_held", 4.5), ("mark_held", "track", 1.12)):
                with self.subTest(theme=name, front=front, behind=behind):
                    high, low = sorted((light(colors[front]), light(colors[behind])), reverse=True)
                    self.assertGreaterEqual((high + 0.05) / (low + 0.05), least)


class Recording(DikteTest):
    """From the click to the job, with the real indicator and the real lookup."""

    def dikte(self, **values):
        target = app.Dikte.__new__(app.Dikte)
        target.conf = self.config(**{"overlay_lengths": True, "max_seconds": 60, **values})
        target.state, target.ask_state = app.IDLE, app.IDLE
        target.recorder_owner = None
        target._paused_ms = target._paused_at = target._run_id = 0
        target.paused = target._heard = False
        target._stop_held_since = None
        target._transcripts_pending, target._queued_retries = 0, app.collections.deque()
        target.paste_override, target.home_messages, target._waiters = {}, {}, {}
        target.front_before = target.profile_before = None
        # Muting the speakers while recording (PR 175) looks at these.
        target._muted, target._unmuting, target._held_cues = False, 0, []
        target._start_cue_run, target._meeting_pending = None, False
        target.meeting_state = app.M_IDLE
        for name in ("ticker", "recorder", "cues", "ask_overlay", "pipeline", "tray", "elapsed",
                     "output_mute"):
            setattr(target, name, mock.Mock())
        target.elapsed.elapsed.return_value = 5000
        target.recorder.active = True
        for name in ("_refresh_tray", "_give_the_front_back"):
            setattr(target, name, mock.Mock())
        target.last_toggle = {}
        target._the_front = mock.Mock(return_value=None)
        target.overlay = overlay.Overlay()
        self.addCleanup(target.overlay.deleteLater)
        self.addCleanup(target.overlay.close)
        target.overlay.length_picked.connect(target._on_length_picked)
        target.overlay.formality_picked.connect(target._on_formality_picked)
        target.settings_window = None
        return target

    def job(self, target):
        """What the pipeline was handed, resolved the way it resolves it."""
        self.assertEqual(target.recorder.stop.call_count, 1)
        target._on_recorded("speech.wav", 5.0, [])
        target.pipeline.run.assert_called_once()
        return target.pipeline.run.call_args.kwargs["profile"].result()

    def test_the_pick_reaches_the_job_however_the_recording_ends(self):
        def limit(target):
            target.elapsed.elapsed.return_value = 61000
            target._tick()

        def resumed(target):
            target._set_paused(True)
            target._set_paused(False)
            target.stop()

        def paused(target):
            target._set_paused(True)
            target.stop()

        ends = {"shortcut": lambda target: target._toggle(),
                "window": lambda target: target.stop(), "limit": limit,
                "died": lambda target: target._on_recorder_died(),
                "resumed": resumed, "paused": paused}
        for name, end in ends.items():
            with self.subTest(end=name):
                target = self.dikte(profile_default={"style": {"brevity": "complete"}})
                target.start()
                self.assertEqual(target.overlay.length, "long")
                click_length(target.overlay, "short")
                self.assertEqual(target.state, app.RECORDING)
                target.recorder.stop.assert_not_called()
                end(target)
                choice = self.job(target)
                self.assertEqual((choice.length, choice.style), ("short", {"brevity": "concise"}))
                # And the next one starts from it.
                target.start()
                self.assertEqual(target.overlay.length, "short")

    def test_a_pick_is_there_again_next_time(self):
        target = self.dikte()
        target.start()
        for key in ("short", "formal"):
            click_length(target.overlay, key)
        target.stop()
        choice = self.job(target)
        self.assertEqual(choice.style, {"brevity": "concise", "formality": "formal"})
        # In the file, for a Dikte that is started again.
        stored = cfg.Config()
        self.assertEqual(profiles.choose(stored).style, choice.style)
        target.start()
        self.assertEqual((target.overlay.length, target.overlay.formality), ("short", "formal"))
        # A mark that nobody touched is no pick of this dictation.
        self.assertEqual(target.profile_before.peek().formality, None)
        click_length(target.overlay, "normal")
        click_length(target.overlay, "formal")   # off again
        self.assertEqual(profiles.choose(cfg.Config()).style, {})

    def test_each_profile_remembers_its_own(self):
        target = self.dikte(profiles=[{"id": "aa", "name": "Chat"}, {"id": "bb", "name": "Mail"}],
                            profile_override="Mail")
        target.start()
        click_length(target.overlay, "formal")
        chat, mail = profiles.named_profiles(target.conf)
        self.assertEqual((chat["style"], mail["style"]), ({}, {"formality": "formal"}))
        self.assertEqual(profiles.default_profile(target.conf)["style"], {})

    def test_where_the_style_is_not_applied_a_pick_changes_no_profile(self):
        german = {"translate_to": "de"}
        for values in ({"profile_style": False},
                       {"cleanup_enabled": False, "profile_default": german}):
            with self.subTest(values=values):
                target = self.dikte(**values)
                before = dict(target.conf.data)
                target.start()
                click_length(target.overlay, "short")
                click_length(target.overlay, "formal")
                self.assertEqual(target.conf.data, before)
                target.stop()
                self.assertEqual(self.job(target).style,
                                 {"brevity": "concise", "formality": "formal"})

    def test_a_pick_that_cannot_be_saved_still_counts_for_this_one(self):
        target = self.dikte()
        target.start()
        with mock.patch.object(target.conf, "save", side_effect=OSError("full")), \
                contextlib.redirect_stderr(io.StringIO()):
            click_length(target.overlay, "short")
        self.assertEqual(target.state, app.RECORDING)
        target.stop()
        self.assertEqual(self.job(target).length, "short")

    def test_the_indicator_is_told_the_line_a_pick_leads_to(self):
        target = self.dikte()
        target.start()
        click_length(target.overlay, "short")
        target.stop()
        self.assertEqual(target.overlay._next_line, "Cleaning up, keeping it short…")
        target = self.dikte()
        target.start()
        target.stop()
        self.assertEqual(target.overlay._next_line, "")
        # And never at the cost of the recording.
        target = self.dikte()
        target.start()
        click_length(target.overlay, "long")
        with mock.patch.object(target.overlay, "expect", side_effect=ValueError("no")), \
                contextlib.redirect_stderr(io.StringIO()):
            target.stop()
        self.assertEqual(self.job(target).length, "long")

    def test_untouched_the_job_is_the_job_it_always_was(self):
        target = self.dikte()
        target.start()
        target.stop()
        self.assertEqual(self.job(target), profiles.choose(target.conf))

    def test_starting_over_keeps_the_length(self):
        target = self.dikte()
        target.start()
        click_length(target.overlay, "short")
        with mock.patch.object(app.QTimer, "singleShot", side_effect=lambda _ms, fn: fn()):
            target._start_over()
        self.assertEqual((target.state, target.overlay.length), (app.RECORDING, "short"))
        target.stop()
        self.assertEqual(self.job(target).length, "short")

    def test_what_is_offered_follows_the_settings(self):
        german = {"translate_to": "de"}
        for values, offered in (
                ({"overlay_lengths": False}, None),
                ({}, "normal"),
                ({"cleanup_prompt": "Only fix the spelling."}, "normal"),
                ({"cleanup_enabled": False}, None),
                ({"cleanup_enabled": False, "profile_default": german}, "normal"),
                ({"cleanup_enabled": False, "profile_default": german,
                  "translation_enabled": False}, None)):
            with self.subTest(values=values):
                target = self.dikte(**values)
                target.start()
                self.assertEqual(target.overlay.length, offered)
                self.assertEqual(target.overlay._tidied, not values.get("cleanup_prompt")
                                 and values.get("cleanup_enabled", True))
                self.assertEqual(target.state, app.RECORDING)

    def test_nothing_is_offered_where_a_click_takes_the_focus(self):
        for platform, offered in (("xcb", "normal"), ("wayland", None), ("wayland-egl", None)):
            with self.subTest(platform=platform), mock.patch.object(
                    overlay.QGuiApplication, "platformName", return_value=platform):
                target = self.dikte()
                target.start()
                self.assertEqual(target.overlay.length, offered)
                self.assertEqual(target.state, app.RECORDING)

    def test_a_profile_still_being_looked_up(self):
        """The recording waits for nothing, the mark comes when it is known,
        and a click made before that wins over it."""
        chat = [{"name": "Chat", "apps": ["slack"], "style": {"brevity": "concise"}}]
        for picked in ("", "long"):
            with self.subTest(picked=picked):
                gate = threading.Event()
                self.addCleanup(gate.set)
                target = self.dikte(profiles=chat)
                with mock.patch.object(app.frontapp, "program_name",
                                       side_effect=lambda _f, gate=gate: gate.wait(5) and "slack"):
                    target.start()
                    target._tick()
                    # On the bar, but none is marked until it is known.
                    self.assertEqual(target.overlay.length, "")
                    self.assertTrue(target.overlay.choosing)
                    if picked:
                        click_length(target.overlay, picked)
                        target._tick()
                        self.assertEqual(target.overlay.length, picked)
                    gate.set()
                    target.profile_before._thread.join(5)
                target._tick()
                self.assertEqual(target.overlay.length, picked or "short")
                self.assertFalse(target._lengths_pending)
                target.stop()
                choice = self.job(target)
                self.assertEqual((choice.name, choice.length), ("Chat", picked))
                # Kept in the profile it turned out to be, and in no other.
                self.assertEqual(profiles.named_profiles(target.conf)[0]["style"],
                                 {"brevity": "complete" if picked else "concise"})
                self.assertEqual(profiles.default_profile(target.conf)["style"], {})

    def slow(self, gate, **chat):
        """A dictation under a profile that is not found out before `gate`."""
        self.addCleanup(gate.set)
        target = self.dikte(profiles=[{"id": "aa", "name": "Chat", "apps": ["slack"], **chat}])
        self.enterContext(mock.patch.object(
            app.frontapp, "program_name", side_effect=lambda _f: gate.wait(5) and "slack"))
        target.start()
        return target

    def test_a_pick_is_kept_though_the_recording_ended_before_the_profile_was_known(self):
        gate = threading.Event()
        target = self.slow(gate)
        click_length(target.overlay, "short")
        target.stop()
        later = []
        with mock.patch.object(app.QTimer, "singleShot",
                               side_effect=lambda _ms, fn: later.append(fn)):
            target._on_recorded("speech.wav", 5.0, [])
            later.pop()()   # still not known
            lookup = target.pipeline.run.call_args.kwargs["profile"]
            gate.set()
            lookup._thread.join(5)
            later.pop()()
        self.assertEqual(later, [])
        self.assertEqual(profiles.named_profiles(cfg.Config())[0]["style"], {"brevity": "concise"})

    def test_a_pick_kept_late_does_not_replace_a_newer_one(self):
        gate = threading.Event()
        target = self.slow(gate)
        click_length(target.overlay, "short")
        target.stop()
        later = []
        with mock.patch.object(app.QTimer, "singleShot",
                               side_effect=lambda _ms, fn: later.append(fn)):
            target._on_recorded("speech.wav", 5.0, [])
            first = target.pipeline.run.call_args.kwargs["profile"]
            gate.set()
            first._thread.join(5)
            target.start()
            target.profile_before._thread.join(5)
            target._tick()
            click_length(target.overlay, "long")
            later.pop()()
        self.assertEqual(profiles.named_profiles(target.conf)[0]["style"], {"brevity": "complete"})

    def test_a_click_taken_back_before_the_profile_is_known_is_no_pick(self):
        gate = threading.Event()
        target = self.slow(gate, style={"formality": "casual"})
        click_length(target.overlay, "formal")
        click_length(target.overlay, "formal")
        gate.set()
        target.profile_before._thread.join(5)
        target._tick()
        self.assertEqual(target.overlay.formality, "casual")
        self.assertEqual(profiles.named_profiles(target.conf)[0]["style"], {"formality": "casual"})
        target.stop()
        self.assertEqual(self.job(target).style, {"formality": "casual"})

    def test_a_click_writes_only_what_it_picked(self):
        target = self.dikte()
        target.start()
        click_length(target.overlay, "formal")
        target.conf["profile_default"] = {"style": {"formality": "casual"}}   # in Settings
        click_length(target.overlay, "short")
        self.assertEqual(profiles.default_profile(target.conf)["style"],
                         {"formality": "casual", "brevity": "concise"})

    def test_an_open_settings_window_hears_of_a_pick(self):
        target = self.dikte()
        target.settings_window = mock.Mock(spec=settings_ui.SettingsWindow)
        target.start()
        click_length(target.overlay, "short")
        target.settings_window.adopt_picks.assert_called_once_with("", {"brevity": "concise"})
        self.assertEqual(profiles.default_profile(cfg.Config())["style"], {"brevity": "concise"})
        # It has to, even when the file could not be written: the config has it.
        with mock.patch.object(target.conf, "save", side_effect=OSError("full")), \
                contextlib.redirect_stderr(io.StringIO()):
            click_length(target.overlay, "formal")
        target.settings_window.adopt_picks.assert_called_with("", {"formality": "formal"})

    def test_trouble_with_the_lengths_never_costs_the_recording(self):
        target = self.dikte()
        target.overlay.length = "short"   # what the recording before it had
        with mock.patch.object(app.profiles, "length_of", side_effect=ValueError("no")), \
                contextlib.redirect_stderr(io.StringIO()):
            target.start()
        self.assertEqual((target.state, target.overlay.length), (app.RECORDING, None))
        target.stop()
        self.assertIsNotNone(self.job(target))
        # A click arriving after the hand-over has nothing left to change.
        target._on_length_picked("short")
        target._on_formality_picked("formal")


if __name__ == "__main__":
    import unittest
    unittest.main()
