"""Packaging checks: pyproject.toml stays in step with the flat modules and warren.__version__."""
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PYPROJECT = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
sys.path.insert(0, str(ROOT))


def _toml():
    try:
        import tomllib  # Python 3.11+
    except ImportError:
        pytest.skip("tomllib needs Python 3.11+")
    return tomllib.loads(PYPROJECT)


def test_version_is_single_sourced_from_warren():
    import warren
    assert re.fullmatch(r"\d+\.\d+\.\d+([.-]?\w+)?", warren.__version__)
    data = _toml()
    assert "version" in data["project"]["dynamic"]
    assert "version" not in data["project"]
    assert data["tool"]["setuptools"]["dynamic"]["version"] == {"attr": "warren.__version__"}


def test_every_flat_module_is_packaged():
    data = _toml()
    packaged = set(data["tool"]["setuptools"]["py-modules"])
    on_disk = {p.stem for p in ROOT.glob("*.py") if not p.name.startswith(("test_", "conftest"))}
    assert packaged == on_disk


def test_console_scripts_and_no_runtime_deps():
    data = _toml()
    assert data["project"]["scripts"] == {"wrn": "warren:main"}
    assert data["project"].get("dependencies", []) == []
    assert data["project"]["requires-python"] == ">=3.9"


def test_entry_point_returns_exit_code(capsys):
    import warren
    with pytest.raises(SystemExit) as e:
        warren.main(["--help"])
    assert e.value.code == 0
    assert "usage:" in capsys.readouterr().out


def test_changelog_mentions_current_version():
    import warren
    text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert f"## [{warren.__version__}]" in text


def test_no_write_text_newline_argument():
    """Path.write_text(newline=...) needs Python 3.10; Warren supports 3.9."""
    for f in [*ROOT.glob("*.py"), *ROOT.glob("*/*.py")]:
        bad = re.search(r"\.write_text\(.*, newline=", f.read_text(encoding="utf-8"))
        assert not bad, f"{f.name}: {bad and bad.group(0)}"


def test_long_non_ascii_lines_need_a_coding_line():
    """Python 3.9 on Windows reads scripts in 512-byte pieces and rejects a UTF-8 character cut in half,
    unless the file declares its encoding: `python warren.py` then fails with a SyntaxError."""
    for path in ROOT.glob("*.py"):
        lines = path.read_bytes().split(b"\n")
        if any(len(line) > 500 and not line.isascii() for line in lines):
            assert any(re.match(rb"#.*coding[:=]\s*utf-8", line) for line in lines[:2]), path.name
