"""The Android app ships copies of the dictation cleanup prompts.

It cannot import config.py, so the texts are files in its assets. This keeps
them from drifting: a change to a prompt here fails until the copy is updated
too (see android/README.md for the one command that does it).
"""

import pathlib
import unittest

from dikte import config

ASSETS = pathlib.Path(__file__).resolve().parent.parent / "android/app/src/main/assets/prompts"

COPIES = {
    "cleanup_en.txt": config.CLEANUP_PROMPT_EN,
    "cleanup_tr.txt": config.CLEANUP_PROMPT_TR,
    "glossary_en.txt": config.GLOSSARY_RULE_EN,
    "glossary_tr.txt": config.GLOSSARY_RULE_TR,
}


class AndroidPrompts(unittest.TestCase):
    def test_copies_match_the_desktop(self):
        for name, text in COPIES.items():
            with self.subTest(name):
                self.assertEqual((ASSETS / name).read_text(encoding="utf-8"), text)


if __name__ == "__main__":
    unittest.main()
