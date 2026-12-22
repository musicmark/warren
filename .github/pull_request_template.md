## What and why

<!-- What does this change, and what problem does it solve? Link issues with "Fixes #123". -->

## How it was tested

<!-- Commands you ran, OSes you tried. -->

## Checklist

- [ ] `python -m pytest -q` passes, and new behaviour has tests
- [ ] Standard library only; works on Python 3.9+
- [ ] New `subprocess` calls pass `**NO_WINDOW` (no console window flashes on Windows)
- [ ] Existing flags and JSON formats still work, or the change is explained in `CHANGELOG.md`
- [ ] User-facing changes are noted under `Unreleased` in `CHANGELOG.md`
- [ ] No secrets, personal data or machine-specific paths
