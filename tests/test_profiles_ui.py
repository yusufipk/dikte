"""The dictionary and profile editors, on Qt's offscreen platform, and what the
history shows about a row made under a profile."""

from unittest import mock

from PyQt6.QtWidgets import QApplication, QLabel, QPushButton, QScrollArea

from dikte import config as cfg
from dikte import dictionary
from dikte import frontapp
from dikte import profiles_ui
from dikte import settings_ui
from dikte import widgets
from tests.support import DikteTest

_app = QApplication.instance() or QApplication([])


class Dictionary(DikteTest):
    def editor(self, conf):
        editor = profiles_ui.DictionaryEditor()
        self.addCleanup(editor.deleteLater)
        editor.load(conf)
        return editor

    def terms(self, editor):
        return [r["term"] for r in editor.entries()]

    def test_the_old_text_arrives_as_records(self):
        editor = self.editor(self.config(transcribe_prompt="Paraşüt, OpenFrame"))
        self.assertEqual(self.terms(editor), ["Paraşüt", "OpenFrame"])
        self.assertEqual(editor.list.count(), 2)

    def test_the_ways_in_are_on_show(self):
        editor = self.editor(self.config(transcribe_prompt="Paraşüt, OpenFrame"))
        self.assertEqual(editor.add_button.text(), "Add a word")
        # Each row shows that it can be edited, before the pointer finds it.
        self.assertTrue(editor.list.itemDelegate().resting)

    def test_add_edit_delete(self):
        editor = self.editor(self.config())
        self.assertTrue(editor.add_entry("kube control", "kubectl"))
        self.assertTrue(editor.add_entry("Dikte, OpenFrame"))
        self.assertFalse(editor.add_entry("dikte"))
        self.assertEqual(self.terms(editor), ["kube control", "Dikte", "OpenFrame"])
        self.assertTrue(editor.edit_entry(1, "Dikte", "DIKTE"))
        self.assertEqual(editor.entries()[1]["spelling"], "DIKTE")
        self.assertFalse(editor.edit_entry(1, "OpenFrame"))
        editor.delete_entries([0])
        self.assertEqual(self.terms(editor), ["Dikte", "OpenFrame"])

    def test_search_and_the_source_filter(self):
        editor = self.editor(self.config())
        editor.add_entry("Paraşüt")
        editor.add_entry("Claude Code", source=dictionary.AUTO)
        editor.filter.setCurrentIndex(editor.filter.findData(dictionary.AUTO))
        self.assertEqual(editor.visible(), [1])
        editor.filter.setCurrentIndex(editor.filter.findData(dictionary.MANUAL))
        self.assertEqual(editor.visible(), [0])
        editor.filter.setCurrentIndex(0)
        editor.search.setText("claude")
        self.assertEqual(editor.visible(), [1])

    def test_turkish_dotted_capitals_count_as_the_same_word(self):
        editor = self.editor(self.config())
        editor.add_entry("İstanbul")
        self.assertFalse(editor.add_entry("istanbul"))

    def test_the_second_of_two_equal_terms_can_be_edited(self):
        editor = self.editor(self.config(transcribe_prompt="Dikte, dikte"))
        self.assertTrue(editor.edit_entry(1, "dikte", "DIKTE"))
        self.assertEqual(editor.entries()[1]["spelling"], "DIKTE")

    def test_an_auto_entry_corrected_by_hand_is_manual(self):
        editor = self.editor(self.config())
        editor.add_entry("Claud", source=dictionary.AUTO)
        editor.edit_entry(0, "Claude")
        self.assertEqual(editor.entries()[0]["source"], dictionary.MANUAL)

    def test_clear_auto_learned(self):
        editor = self.editor(self.config())
        editor.add_entry("Paraşüt")
        editor.add_entry("Claude Code", source=dictionary.AUTO)
        editor.clear_auto()
        self.assertEqual(self.terms(editor), ["Paraşüt"])
        self.assertFalse(editor.clear_auto_button.isEnabled())

    def test_an_untouched_store_leaves_the_text_alone(self):
        conf = self.config(transcribe_prompt="Paraşüt\nOpenFrame")
        conf["dictionary_learning"] = True
        editor = self.editor(conf)
        self.assertEqual(editor.store(conf), (None, False))
        self.assertEqual(conf["transcribe_prompt"], "Paraşüt\nOpenFrame")

    def test_deleting_a_word_does_not_join_two_lines(self):
        editor = self.editor(self.config(transcribe_prompt="A\nB, C"))
        editor.delete_entries([1])
        self.assertEqual(dictionary.render_hint(editor.entries()), "A\nC")

    def test_learning_off_or_cleared_forgets_the_names_being_counted(self):
        conf = self.config(dictionary_learning=True)
        dictionary.learn(conf, "It runs on OpenFrame now.", "It runs on OpenFrame now.")
        editor = self.editor(conf)
        editor.learning.setChecked(False)
        editor.commit(editor.store(conf))
        self.assertEqual(dictionary._read_file()["pending"], {})
        dictionary.learn(conf, "It runs on OpenFrame now.", "It runs on OpenFrame now.")
        conf["dictionary_learning"] = True
        editor = self.editor(conf)
        editor.add_entry("Claude", source=dictionary.AUTO)
        editor.clear_auto()
        editor.commit(editor.store(conf))
        self.assertEqual(dictionary._read_file()["pending"], {})


    def test_a_dictionary_with_no_words_is_one_way_in(self):
        editor = self.editor(self.config())
        self.assertTrue(editor.toolbar.isHidden())
        self.assertTrue(editor.empty.isHidden())
        self.assertFalse(editor.first_row.isHidden())
        self.assertEqual(editor.first.text(), "Add a word")
        editor.add_entry("Paraşüt")
        self.assertFalse(editor.toolbar.isHidden())
        self.assertTrue(editor.first_row.isHidden())
        # A search that finds nothing is not an empty dictionary.
        editor.search.setText("claude")
        self.assertFalse(editor.toolbar.isHidden())
        self.assertFalse(editor.empty.isHidden())
        self.assertTrue(editor.first_row.isHidden())


def use(editor, words):
    """Pick an entry of the Profile in use box, as a click on it does."""
    row = editor.use.findText(words)
    editor.use.setCurrentIndex(row)
    editor.use.activated.emit(row)


class Profiles(DikteTest):
    def editor(self, conf):
        editor = profiles_ui.ProfilesEditor()
        self.addCleanup(editor.deleteLater)
        editor.load(conf)
        return editor

    def test_a_named_profile_with_programs_style_and_a_language(self):
        conf = self.config()
        editor = self.editor(conf)
        self.assertTrue(editor.add_profile("Email"))
        self.assertFalse(editor.add_profile("email"))
        self.assertFalse(editor.add_profile("Default"))
        editor.app_edit.setText("Thunderbird, outlook.exe")
        editor._add_typed_app()
        self.assertEqual(editor.app_edit.text(), "")
        box = editor.style_boxes["formality"]
        box.setCurrentIndex(box.findData("formal"))
        editor.target.setCurrentIndex(editor.target.findData("de"))
        use(editor, "Email")
        editor.store(conf)
        stored = conf["profiles"][0]
        self.assertEqual(stored["name"], "Email")
        self.assertEqual(stored["apps"], ["thunderbird", "outlook"])
        self.assertEqual(stored["style"], {"formality": "formal"})
        self.assertEqual(stored["translate_to"], "de")
        self.assertEqual(conf["profile_override"], "Email")
        self.assertEqual(conf["profile_default"], {})

    def test_the_default_profile_lists_no_programs(self):
        editor = self.editor(self.config())
        editor.select(0)
        self.assertFalse(editor.app_edit.isEnabled())
        self.assertEqual(editor.add_apps("thunderbird"), [])
        self.assertFalse(editor.remove_action.isEnabled())
        self.assertFalse(editor.rename_action.isEnabled())

    def test_rename_keeps_the_override_pointing_at_it(self):
        conf = self.config(profiles=[{"name": "Mail"}], profile_override="Mail")
        editor = self.editor(conf)
        editor.select(1)
        self.assertTrue(editor.rename_current("Email"))
        editor.store(conf)
        self.assertEqual(conf["profile_override"], "Email")

    def test_removing_the_overridden_profile_falls_back_to_automatic(self):
        conf = self.config(profiles=[{"name": "Mail"}], profile_override="Mail")
        editor = self.editor(conf)
        editor.select(1)
        editor.remove_current()
        editor.store(conf)
        self.assertEqual((conf["profiles"], conf["profile_override"]), ([], ""))

    def test_examples_are_read_then_forgotten(self):
        conf = self.config(style_learning=True)
        editor = self.editor(conf)
        editor.examples.setPlainText(
            "Hey, thanks for the fix. I'm gonna test it now. Looks good to me. "
            "Ping me later!")
        found = editor.learn_from_examples()
        self.assertEqual(found["formality"], "casual")
        self.assertEqual(editor.examples.toPlainText(), "")
        self.assertIn("Casual", editor.learned.text())
        editor.store(conf)
        self.assertEqual(conf["profile_default"]["learned"]["formality"], "casual")
        # An explicit choice is kept beside it, and wins in the prompt.
        editor.reset_learned_style()
        editor.store(conf)
        self.assertEqual(conf["profile_default"]["learned"], {})

    def test_too_little_to_learn_from_is_left_to_add_to(self):
        editor = self.editor(self.config(style_learning=True))
        editor.examples.setPlainText("Ok.")
        self.assertEqual(editor.learn_from_examples(), {})
        self.assertEqual(editor.examples.toPlainText(), "Ok.")

    def test_the_override_is_found_whatever_its_case(self):
        """profiles.override() matches without regard to case, so the box
        must show the same profile a dictation would use."""
        conf = self.config(profiles=[{"name": "Chat"}], profile_override="chat")
        editor = self.editor(conf)
        self.assertEqual(editor.active_profile()["name"], "Chat")

    def test_switches_round_trip(self):
        conf = self.config(profile_style=False, profile_by_app=False,
                           translation_enabled=False, style_learning=True)
        editor = self.editor(conf)
        self.assertFalse(editor.writing_form.isRowVisible(editor.style_boxes["formality"]))
        self.assertFalse(editor.writing_form.isRowVisible(editor.target))
        self.assertTrue(editor.teach.isEnabled())
        conf2 = self.config()
        editor.store(conf2)
        self.assertEqual((conf2["profile_style"], conf2["profile_by_app"],
                          conf2["translation_enabled"], conf2["style_learning"]),
                         (False, False, False, True))

    def test_the_detection_note_names_what_this_desktop_can_do(self):
        with mock.patch.object(frontapp, "backend", return_value=frontapp._unknown):
            self.assertIn("not available on this desktop",
                          profiles_ui.ProfilesEditor.detection_text())
        with mock.patch.object(frontapp, "backend",
                               return_value=frontapp._kde_wayland), \
                mock.patch.object(frontapp.shutil, "which", return_value=None):
            self.assertEqual(
                profiles_ui.ProfilesEditor.detection_text(),
                "On KDE Plasma under Wayland, per-application profiles need "
                "kdotool installed.")
        with mock.patch.object(frontapp, "backend",
                               return_value=frontapp._kde_wayland), \
                mock.patch.object(frontapp.shutil, "which",
                                  return_value="/usr/bin/kdotool"):
            self.assertNotIn("kdotool", profiles_ui.ProfilesEditor.detection_text())

    def test_x11_without_xprop_says_so(self):
        with mock.patch.object(frontapp, "backend", return_value=frontapp._x11), \
                mock.patch.object(frontapp.shutil, "which", return_value=None):
            self.assertEqual(profiles_ui.ProfilesEditor.detection_text(),
                             "On X11, per-application profiles need xprop installed.")
        with mock.patch.object(frontapp, "backend", return_value=frontapp._x11), \
                mock.patch.object(frontapp.shutil, "which", return_value="/usr/bin/xprop"):
            self.assertEqual(profiles_ui.ProfilesEditor.detection_text(), "")

    def test_the_kdotool_note_is_translated(self):
        from dikte import i18n
        i18n.set_language("tr")
        with mock.patch.object(frontapp, "backend",
                               return_value=frontapp._kde_wayland), \
                mock.patch.object(frontapp.shutil, "which", return_value=None):
            self.assertIn("kdotool kurulu olmalı",
                          profiles_ui.ProfilesEditor.detection_text())

    def test_find_the_program_name(self):
        editor = self.editor(self.config(profiles=[{"name": "Work"}]))
        with mock.patch.object(frontapp, "backend", return_value=frontapp._kde_wayland), \
                mock.patch.object(profiles_ui.threading, "Thread") as thread, \
                mock.patch.object(frontapp, "program_name", return_value="slack"):
            editor.select(1)
            editor.find_button.click()
            self.assertFalse(editor.find_button.isEnabled())
            for left in ("3", "2", "1"):
                self.assertIn(left, editor.found.text())
                editor._find_tick()
            self.assertTrue(editor.find_button.isEnabled())
            # Off the main thread: the asking is handed to a thread.
            thread.return_value.start.assert_called_once_with()
            thread.call_args.kwargs["target"]()
        QApplication.processEvents()
        self.assertEqual(editor.found.text(), "Added “Slack”.")
        self.assertEqual(editor.current()["apps"], ["slack"])

    def test_a_program_found_goes_to_the_profile_that_asked(self):
        editor = self.editor(self.config(profiles=[{"name": "Work"}, {"name": "Home"}]))
        editor.select(1)
        with mock.patch.object(profiles_ui.threading, "Thread"):
            editor._find_target = editor.current()
            editor._show_found()
            editor.select(2)
            editor._found(editor._asked, "slack")
            self.assertEqual([p["apps"] for p in editor._named], [["slack"], []])
            # Removed meanwhile: nobody to give it to.
            editor._find_target = editor.current()
            editor._show_found()
            editor.remove_current()
            editor._found(editor._asked, "kmail")
        self.assertIn("nothing was added", editor.found.text())
        self.assertEqual([p["apps"] for p in editor._named], [["slack"]])

    def test_programs_are_listed_by_name_and_taken_off_one_by_one(self):
        editor = self.editor(self.config(profiles=[
            {"name": "Mail", "apps": ["thunderbird", "telegram-desktop"]}]))
        changes = []
        editor.changed.connect(lambda: changes.append(1))
        editor.select(1)
        self.assertEqual([editor.apps.item(row).text() for row in range(2)],
                         ["Thunderbird", "Telegram"])
        self.assertEqual(editor.apps.item(1).toolTip(), "telegram-desktop")
        self.assertEqual(changes, [])
        editor._remove_app_at(0)
        self.assertEqual(editor.current()["apps"], ["telegram-desktop"])
        editor.apps.item(0).setSelected(True)
        editor.remove_selected_apps()
        self.assertEqual(editor.current()["apps"], [])
        self.assertTrue(editor.apps.isHidden())
        self.assertEqual(len(changes), 2)

    def test_a_program_typed_and_left_is_not_lost(self):
        editor = self.editor(self.config(profiles=[{"name": "Mail"}]))
        editor.select(1)
        editor.app_edit.setText("kmail, kmail")
        editor.app_edit.editingFinished.emit()
        self.assertEqual(editor.current()["apps"], ["kmail"])
        # On the way to the button that reads a name it waits.
        editor.app_edit.setText("slack")
        with mock.patch.object(profiles_ui.QApplication, "focusWidget",
                               return_value=editor.find_button):
            editor.app_edit.editingFinished.emit()
        self.assertEqual(editor.current()["apps"], ["kmail"])

    def test_a_late_answer_to_an_older_question_is_dropped(self):
        editor = self.editor(self.config(profiles=[{"name": "Work"}]))
        editor.select(1)
        editor._find_target = editor.current()
        with mock.patch.object(profiles_ui.threading, "Thread"):
            editor._show_found()
            first = editor._asked
            editor._show_found()
        self.assertNotEqual(first, editor._asked)
        editor._found(first, "firefox")
        self.assertEqual(editor.found.text(), "")
        self.assertEqual(editor.current()["apps"], [])
        other = self.editor(self.config())
        with mock.patch.object(profiles_ui.threading, "Thread"):
            other._show_found()
        # Numbers are never shared, whichever editor asked.
        self.assertNotEqual(other._asked, editor._asked)
        editor._found(editor._asked, "slack")
        self.assertEqual(editor.current()["apps"], ["slack"])

    def test_the_answer_goes_through_a_relay_that_outlives_the_editor(self):
        editor = self.editor(self.config())
        relay = profiles_ui._relay()
        with mock.patch.object(profiles_ui.threading, "Thread") as thread, \
                mock.patch.object(frontapp, "program_name", return_value="slack"):
            editor._show_found()
            work = thread.call_args.kwargs["target"]
        editor.deleteLater()
        QApplication.processEvents()
        with mock.patch.object(frontapp, "program_name", return_value="slack"):
            work()  # the editor is gone; the relay is not
        QApplication.processEvents()
        self.assertIs(profiles_ui._relay(), relay)


class HistoryMarks(DikteTest):
    def test_a_row_without_profiles_says_nothing_more(self):
        self.assertEqual(settings_ui.history_marks({"text": "x"}), "")

    def test_profile_and_translation_are_named(self):
        marks = settings_ui.history_marks({"profile": "", "translate_to": "de",
                                           "translated": True})
        self.assertIn("profile: Default", marks)
        self.assertIn("translated into German", marks)
        self.assertNotIn("program", marks)
        self.assertIn("(program unknown)",
                      settings_ui.history_marks({"profile": "", "program": ""}))
        self.assertIn("(slack)",
                      settings_ui.history_marks({"profile": "", "program": "slack"}))
        self.assertEqual(settings_ui.history_marks({"translate_to": ["de"]}), "")
        failed = settings_ui.history_marks({"profile": "Email", "translate_to": "de",
                                            "translated": False})
        self.assertIn("profile: Email", failed)
        self.assertIn("failed", failed)


class Owned(DikteTest):
    def test_boxes_inside_an_editor_are_its_own(self):
        editor = profiles_ui.DictionaryEditor()
        self.addCleanup(editor.deleteLater)
        self.assertTrue(profiles_ui.owned(editor.search))
        other = profiles_ui.QLineEdit()
        self.addCleanup(other.deleteLater)
        self.assertFalse(profiles_ui.owned(other))

    def test_nothing_is_written_when_nothing_was_stored(self):
        conf = self.config(profile_default={"style": {"formality": "formal"},
                                            "junk": 1})
        editor = profiles_ui.ProfilesEditor()
        self.addCleanup(editor.deleteLater)
        editor.load(conf)
        editor.store(conf)
        self.assertEqual(conf["profile_default"],
                         {"style": {"formality": "formal"}, "junk": 1})
        self.assertFalse(cfg.CONFIG_FILE.exists())


class CorrectionEntries(DikteTest):
    def test_an_entry_from_a_correction_says_what_it_was_heard_as(self):
        editor = profiles_ui.DictionaryEditor()
        self.addCleanup(editor.deleteLater)
        editor.load(self.config())
        editor._entries.append(dictionary.entry("klod kod", "Claude Code", dictionary.AUTO))
        editor._show()
        item = editor.list.item(0)
        self.assertEqual([item.data(role) for role in (
            widgets.BODY_ROLE, widgets.META_ROLE, widgets.TAG_ROLE)],
            ["Claude Code", "klod kod", "Auto"])
        editor.edit_entry(0, "klod kod", "Claude-Code")
        self.assertEqual(editor.entries()[0]["spelling"], "Claude-Code")
        editor.delete_entries([0])
        self.assertEqual(editor.entries(), [])


class NoWallsOfText(DikteTest):
    """At most one sentence of text on screen per control; the rest belongs
    in tooltips."""

    def sentences(self, text):
        import re
        return len(re.findall(r"[.!?](?:\s|$)", text.strip()))

    def test_every_label_in_the_editors_is_one_sentence(self):
        from PyQt6.QtWidgets import QCheckBox, QLabel
        from dikte import i18n
        for language in ("en", "tr"):
            i18n.set_language(language)
            for editor in (profiles_ui.DictionaryEditor(), profiles_ui.ProfilesEditor()):
                self.addCleanup(editor.deleteLater)
                editor.load(self.config())
                for widget in editor.findChildren((QLabel, QCheckBox)):
                    with self.subTest(language=language, text=widget.text()[:40]):
                        self.assertLessEqual(self.sentences(widget.text()), 1)

    def test_the_long_explanations_are_tooltips(self):
        editor = profiles_ui.DictionaryEditor()
        self.addCleanup(editor.deleteLater)
        self.assertIn("three dictations unchanged", editor.learning.toolTip())
        # Pin a backend that reads titles: on macOS the sites tooltip says
        # site matching is unavailable instead.
        with mock.patch.object(frontapp, "backend", return_value=frontapp._unknown):
            profile_editor = profiles_ui.ProfilesEditor()
        self.addCleanup(profile_editor.deleteLater)
        self.assertIn("looked up when a recording starts", profile_editor.use.toolTip())
        self.assertIn("not kept", profile_editor.style_learning.toolTip())
        self.assertIn("Titles are never saved", profile_editor.sites.toolTip())

    def test_macos_explains_why_sites_do_not_match(self):
        with mock.patch.object(frontapp, "backend", return_value=frontapp._macos):
            self.assertIn("not available on macOS", profiles_ui.ProfilesEditor.sites_tooltip())
            self.assertIn("not available on macOS", profiles_ui.ProfilesEditor.sites_text())


class ActiveProfile(DikteTest):
    """Editing a profile and using it are two things, chosen in one place."""

    def editor(self, conf):
        editor = profiles_ui.ProfilesEditor()
        self.addCleanup(editor.deleteLater)
        editor.load(conf)
        return editor

    def test_the_profile_in_use_carries_the_check(self):
        editor = self.editor(self.config(profiles=[{"name": "Mail"}, {"name": "Chat"}],
                                         profile_override="chat"))
        checks = [bool(editor.list.item(row).data(widgets.CHECK_ROLE))
                  for row in range(editor.list.count())]
        self.assertEqual(checks, [False, False, True])
        # The box over the list says the same, whichever profile is open.
        for row in (2, 1):
            editor.select(row)
            self.assertEqual(editor.use.currentText(), "Chat")

    def test_choosing_a_profile_moves_the_check_and_is_stored(self):
        conf = self.config(profiles=[{"name": "Mail"}])
        editor = self.editor(conf)
        changed = []
        editor.changed.connect(lambda: changed.append(True))
        use(editor, "Mail")
        self.assertTrue(changed)
        self.assertTrue(editor.list.item(1).data(widgets.CHECK_ROLE))
        self.assertFalse(editor.list.item(0).data(widgets.CHECK_ROLE))
        editor.store(conf)
        self.assertEqual(conf["profile_override"], "Mail")
        # Back to Default: the override is cleared.
        use(editor, "Default")
        editor.store(conf)
        self.assertEqual(conf["profile_override"], "")

    def test_badges_show_each_profiles_initial(self):
        editor = self.editor(self.config(profiles=[{"name": "Mail"}, {"name": "chat"}]))
        letters = [editor.list.item(row).data(widgets.LETTER_ROLE)
                   for row in range(editor.list.count())]
        self.assertEqual(letters, ["Default", "Mail", "chat"])

    def test_a_switch_that_is_off_is_named_in_the_place_of_its_fields(self):
        editor = self.editor(self.config(
            profiles=[{"name": "Mail", "translate_to": "de"}], profile_style=False,
            translation_enabled=False))
        form = editor.writing_form
        for note, fields, switch in (
                (editor.style_off, (*editor.style_boxes.values(), editor.instruction),
                 editor.use_style),
                (editor.translation_off, (editor.target,), editor.translation)):
            self.assertTrue(form.isRowVisible(note))
            self.assertFalse(any(form.isRowVisible(field) for field in fields))
            note.findChild(QPushButton).click()
            self.assertTrue(switch.isChecked())
            self.assertFalse(form.isRowVisible(note))
            self.assertTrue(all(form.isRowVisible(field) for field in fields))
        conf = self.config()
        editor.store(conf)
        self.assertTrue(conf["profile_style"] and conf["translation_enabled"])

    def test_picking_by_program_leaves_no_single_profile_in_use(self):
        with mock.patch.object(profiles_ui.ProfilesEditor, "matching_available",
                               return_value=True):
            editor = self.editor(self.config(profiles=[{"name": "Mail", "apps": ["thunderbird"]}],
                                             profile_by_app=True))
            self.assertEqual(editor.use.currentText(), "Automatic, by program")
            self.assertFalse(editor.list.item(0).data(widgets.CHECK_ROLE))
            use(editor, "Default")
            self.assertTrue(editor.list.item(0).data(widgets.CHECK_ROLE))
            conf = self.config()
            editor.store(conf)
            self.assertEqual((conf["profile_by_app"], conf["profile_override"]), (False, ""))
            # A profile by its name leaves alone what Automatic was set to.
            use(editor, "Automatic, by program")
            use(editor, "Mail")
            editor.store(conf)
            self.assertEqual((conf["profile_by_app"], conf["profile_override"]), (True, "Mail"))

    def test_example_fields_come_with_learned_styles(self):
        editor = self.editor(self.config(style_learning=False))
        editor.learning.set_expanded(True)
        self.assertFalse(editor.teach.isEnabled())
        editor.style_learning.click()
        self.assertTrue(editor.teach.isEnabled())

    def test_no_translation_is_called_off(self):
        editor = self.editor(self.config())
        self.assertEqual(editor.target.itemText(0), "Off")
        self.assertEqual(editor.target.itemData(0), "")


class ProfilesLayout(DikteTest):
    def editor(self, conf):
        editor = profiles_ui.ProfilesEditor()
        self.addCleanup(editor.deleteLater)
        editor.load(conf)
        return editor

    def test_unavailable_matching_is_said_once_and_folded(self):
        with mock.patch.object(frontapp, "backend", return_value=frontapp._unknown):
            editor = self.editor(self.config(profiles=[{"name": "Mail", "apps": ["thunderbird"]}],
                                             profile_by_app=True))
            editor.select(1)
            # Nothing can pick by program here, so Default is simply in use.
            self.assertFalse(editor._automatic())
            self.assertEqual(editor.use.findText("Automatic, by program"), -1)
            self.assertEqual(editor.use.currentText(), "Default")
            self.assertFalse(editor.rules_disclosure.expanded())
            self.assertEqual(editor.apps.item(0).toolTip(), "thunderbird")
            notices = [n for n in editor.findChildren(widgets.Notice) if not n.isHidden()]
            self.assertEqual(len(notices), 1)
            conf = self.config()
            editor.store(conf)
            # Kept for a desktop that can match.
            self.assertTrue(conf["profile_by_app"])

    def test_writing_comes_first_and_default_has_no_matching(self):
        with mock.patch.object(frontapp, "backend", return_value=frontapp._x11), \
                mock.patch.object(frontapp.shutil, "which", return_value="/usr/bin/xprop"):
            editor = self.editor(self.config(profiles=[{"name": "Mail"}], profile_by_app=True))
            self.assertTrue(editor._automatic())
            editor.select(0)
            self.assertTrue(editor.matching.isHidden())
            editor.select(1)
            self.assertEqual(editor.editor_title.text(), "Mail profile")
            column = editor.matching.parentWidget().layout()
            self.assertLess(column.indexOf(editor.split), column.indexOf(editor.matching))
            self.assertTrue(editor.split.isAncestorOf(editor.writing))
            self.assertTrue(editor.rules_disclosure.button.isHidden())

    def test_a_row_lists_as_much_picked_as_not(self):
        editor = self.editor(self.config(profiles=[
            {"name": "Mail", "apps": ["thunderbird", "kmail", "evolution", "geary"]}]))
        editor.resize(500, 700)
        editor.show()
        self.addCleanup(editor.hide)
        rooms = []
        for row in (0, 1):
            editor.list.setCurrentRow(row)
            for _ in range(5):
                _app.processEvents()
            with mock.patch.object(widgets, "fitting", side_effect=widgets.fitting) as fitting:
                editor.list.grab()
            rooms.append({call.args[2] for call in fitting.call_args_list})
        self.assertTrue(rooms[0])
        self.assertEqual(rooms[0], rooms[1])

    def test_the_fields_for_programs_and_sites_end_together(self):
        editor = self.editor(self.config(profiles=[{"name": "Mail"}]))
        editor.resize(700, 700)
        editor.show()
        self.addCleanup(editor.hide)
        for _ in range(5):
            _app.processEvents()
        self.assertEqual(editor.find_button.minimumWidth(),
                         editor.read_site_button.minimumWidth())
        self.assertGreaterEqual(editor.find_button.minimumWidth(), max(
            editor.find_button.sizeHint().width(), editor.read_site_button.sizeHint().width()))

    def test_side_by_side_the_list_lines_up_with_the_editor(self):
        editor = self.editor(self.config(profiles=[{"name": "Mail"}]))
        editor.resize(1100, 700)
        editor.show()
        self.addCleanup(editor.hide)
        for _ in range(5):
            _app.processEvents()
        self.assertTrue(editor.split.wide)

        def top(widget):
            return widget.mapTo(editor, widget.rect().topLeft()).y()

        def bottom(widget):
            return top(widget) + widget.height()
        # What holds for every profile is over both, across the page.
        self.assertLess(bottom(editor.in_use.frame), top(editor.side.heading))
        self.assertEqual(editor.in_use.width(), editor.split.width())
        for row in range(editor.list.count()):
            with self.subTest(row=row):  # a named one has its programs below
                editor.select(row)
                for _ in range(8):
                    _app.processEvents()
                self.assertEqual(top(editor.side.heading), top(editor.editor_title))
                self.assertEqual(top(editor.side.frame), top(editor.writing.frame))
                self.assertEqual(bottom(editor.side.frame), bottom(editor.writing.frame))
                if row:
                    self.assertGreater(top(editor.matching.frame), bottom(editor.side.frame))
                    self.assertEqual(editor.matching.frame.width(), editor.split.width())

        editor.resize(560, 700)
        for _ in range(5):
            _app.processEvents()
        self.assertFalse(editor.split.wide)
        self.assertLess(bottom(editor.side.frame), top(editor.editor_title))

    def test_an_instruction_is_stored_as_one_line(self):
        editor = self.editor(self.config(profiles=[{"name": "Mail"}]))
        editor.select(1)
        editor.instruction.setPlainText("Keep it short.\nSign off\n")
        self.assertEqual(editor.current()["instruction"], "Keep it short. Sign off")

    def test_stacked_only_the_page_scrolls(self):
        names = [{"name": f"Profile {index}"} for index in range(4)]
        editor = self.editor(self.config(profiles=names))
        editor.resize(560, 700)
        editor.show()
        self.addCleanup(editor.hide)
        for _ in range(8):
            _app.processEvents()
        self.assertFalse(editor.split.wide)
        self.assertEqual(editor.list.verticalScrollBar().maximum(), 0)
        self.assertEqual(editor.findChildren(QScrollArea), [])

    def test_a_profile_picked_in_a_narrow_window_brings_its_editor_into_view(self):
        editor = self.editor(self.config(profiles=[{"name": f"Profile {index}"}
                                                   for index in range(6)]))
        area = QScrollArea()
        self.addCleanup(area.deleteLater)
        area.setWidgetResizable(True)
        area.setWidget(editor)
        area.resize(560, 420)
        area.show()
        for _ in range(8):
            _app.processEvents()
        self.assertFalse(editor.split.wide)
        # The keyboard moves through the list without losing it.
        editor.list.setCurrentRow(1)
        self.assertEqual(area.verticalScrollBar().value(), 0)
        editor.list.itemClicked.emit(editor.list.item(1))
        top = editor.writing.mapTo(area.viewport(), editor.writing.rect().topLeft()).y()
        self.assertGreaterEqual(top, 0)
        self.assertLess(top, area.viewport().height() / 2)


class ProgramNames(DikteTest):
    def test_a_program_is_listed_by_the_name_people_read(self):
        for name, title in (("telegram-desktop", "Telegram"), ("kmail", "KMail"),
                            ("thunderbird", "Thunderbird"), ("OUTLOOK.EXE", "OUTLOOK"),
                            ("org.kde.kate", "Kate"), ("Slack", "Slack")):
            self.assertEqual(profiles_ui.program_title(name), title)

    def test_a_row_shows_whole_names_and_how_many_more(self):
        class Metrics:
            @staticmethod
            def horizontalAdvance(text):
                return len(text)
        parts = ["Thunderbird", "KMail", "Gmail", "Outlook"]
        self.assertEqual(widgets.fitting(parts, Metrics, 100), ", ".join(parts))
        self.assertEqual(widgets.fitting(parts, Metrics, 22), "Thunderbird, KMail +2")
        self.assertEqual(widgets.fitting(parts, Metrics, 3), "Thunderbird")

    def test_the_first_profile_is_invited_in_the_box_that_lists_them(self):
        editor = profiles_ui.ProfilesEditor()
        self.addCleanup(editor.deleteLater)
        editor.load(self.config())
        self.assertFalse(editor.invitation.isHidden())
        editor.add_profile("Mail")
        self.assertTrue(editor.invitation.isHidden())
        editor.remove_current()
        self.assertFalse(editor.invitation.isHidden())

    def test_a_field_for_examples_keeps_its_name_once_it_is_filled(self):
        editor = profiles_ui.ProfilesEditor()
        self.addCleanup(editor.deleteLater)
        names = {label.buddy(): label.text() for label in editor.teach.findChildren(QLabel)
                 if label.buddy()}
        for field in (editor.examples, editor.before, editor.after):
            self.assertEqual(names[field], field.accessibleName())
            self.assertTrue(names[field])

    def test_a_switch_that_is_off_takes_the_labels_too(self):
        editor = profiles_ui.ProfilesEditor()
        self.addCleanup(editor.deleteLater)
        editor.load(self.config())
        for on in (False, True):
            editor.use_style.setChecked(on)
            label = editor.writing_form.labelForField(editor.instruction)
            self.assertEqual(label.isHidden(), not on)
