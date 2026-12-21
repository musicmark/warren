"""Keep the documentation honest: every command it mentions exists, every local link resolves."""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import warren  # noqa: E402

DOCS = [ROOT / "README.md", ROOT / "README.ko.md", ROOT / "skill" / "SKILL.md", *sorted((ROOT / "docs").glob("*.md"))]


# Commands confirmed by their owners but developed on other branches. Once they are merged this set is ignored
# (they are then real subcommands); delete it after the merge.
CONFIRMED_ELSEWHERE = {"doctor", "version", "completion"}


def _subcommands() -> set[str]:
    p = warren.build_parser()
    sub = next(a for a in p._actions if a.__class__.__name__ == "_SubParsersAction")
    return set(sub.choices)


@pytest.mark.parametrize("doc", DOCS, ids=lambda p: p.relative_to(ROOT).as_posix())
def test_every_mentioned_command_exists(doc: Path) -> None:
    text = doc.read_text(encoding="utf-8")
    known = _subcommands() | CONFIRMED_ELSEWHERE
    used = set(re.findall(r"(?<![\w/.-])(?:wrn|ast) ([a-z][a-z-]*)", text))
    # prose like "ast command" / "wrn finds" is not a subcommand call: only check names that look like one
    unknown = sorted(u for u in used if u not in known and u not in {"command", "finds", "is", "and", "or", "the"})
    assert not unknown, f"{doc.name} mentions commands that do not exist: {unknown}"


def test_command_reference_covers_every_subcommand() -> None:
    ref = (ROOT / "docs" / "commands.md").read_text(encoding="utf-8")
    missing = sorted(c for c in _subcommands() if f"## `wrn {c}`" not in ref)
    assert not missing, f"docs/commands.md lacks {missing}: run `python docs/gen_commands.py`"


@pytest.mark.parametrize("doc", DOCS, ids=lambda p: p.relative_to(ROOT).as_posix())
def test_links_into_docs_and_skill_resolve(doc: Path) -> None:
    text = doc.read_text(encoding="utf-8")
    bad = []
    for target in re.findall(r"\]\(([^)#\s]+)(?:#[^)]*)?\)", text):
        if "://" in target or target.startswith("mailto:") or "/img/" in target:  # screenshots come from agent/app
            continue
        path = (doc.parent / target).resolve()
        # repo files owned elsewhere (LICENSE, SECURITY.md, pyproject.toml) are checked by their owners' tests
        if path.is_relative_to(ROOT / "docs") or path.is_relative_to(ROOT / "skill") or path.suffix == ".md" and path.parent == ROOT \
                and path.name.startswith("README"):
            if not path.exists():
                bad.append(target)
    assert not bad, f"{doc.name} links to missing files: {bad}"


def test_skill_frontmatter() -> None:
    text = (ROOT / "skill" / "SKILL.md").read_text(encoding="utf-8")
    assert text.startswith("---\nname: warren\ndescription: ")
