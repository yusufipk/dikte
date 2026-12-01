"""Copy the desktop's dictation cleanup prompts into the Android app's assets.

Run from the repository root: python3 android/sync-prompts.py
"""

import ast
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
FILES = {
    "CLEANUP_PROMPT_EN": "cleanup_en.txt",
    "CLEANUP_PROMPT_TR": "cleanup_tr.txt",
    "GLOSSARY_RULE_EN": "glossary_en.txt",
    "GLOSSARY_RULE_TR": "glossary_tr.txt",
}

# Read as source rather than imported, so no PyQt is needed to run it.
tree = ast.parse((ROOT / "dikte/config.py").read_text(encoding="utf-8"))
out = ROOT / "android/app/src/main/assets/prompts"
out.mkdir(parents=True, exist_ok=True)
for node in tree.body:
    if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") in FILES:
        name = FILES[node.targets[0].id]
        (out / name).write_text(ast.literal_eval(node.value), encoding="utf-8")
        print(name)
