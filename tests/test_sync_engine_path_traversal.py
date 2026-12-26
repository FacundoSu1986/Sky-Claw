"""P0.7 R-04 — path traversal guard in _extract_nexus_id.

_extract_nexus_id builds a filesystem path from the caller-supplied
``mod_name`` string.  Without validation, a crafted name like
``../../etc/passwd`` silently escapes the mods root and reads arbitrary
files.

``assert_safe_component`` from path_validator.py already exists and
covers exactly this; it was simply never imported in sync_engine.py.

Contracts:
- Traversal-containing names return None before any FS access.
- Normal mod names with an embedded numeric ID are unaffected.
- The FS branch (meta.ini) is blocked for traversal inputs even when
  the crafted target file exists on disk.
"""

from __future__ import annotations

import pathlib

import pytest

from sky_claw.app.orchestrator.sync_engine import _extract_nexus_id


class TestExtractNexusIdPathTraversal:
    """Verifies that assert_safe_component blocks out-of-bounds FS access in _extract_nexus_id."""

    def test_traversal_blocked_even_when_crafted_file_exists(self, tmp_path: pathlib.Path) -> None:
        """Guard must return None before touching the FS, even when the target file exists.

        Without assert_safe_component, _extract_nexus_id("../../evil", mods_dir)
        constructs <mods_dir>/../../evil/meta.ini — an arbitrary read.

        This test confirms the guard blocks the traversal; without it the
        function would return 9999 (read from the crafted meta.ini).
        """
        # The traversal lands in tmp_path.
        mods_dir = tmp_path / "MO2" / "mods"
        mods_dir.mkdir(parents=True)

        # Create the "evil" meta.ini that the traversal would reach:
        # tmp_path / "MO2" / "mods" / "../../evil" / "meta.ini"
        # resolves to tmp_path / "evil" / "meta.ini"
        evil_dir = tmp_path / "evil"
        evil_dir.mkdir()
        (evil_dir / "meta.ini").write_text("[General]\nmodid=9999\n", encoding="utf-8")

        # The guard must reject this before any FS access.
        result = _extract_nexus_id("../../evil", mods_dir)
        assert result is None, (
            f"Path traversal not blocked — _extract_nexus_id('../../evil') "
            f"read an out-of-bounds meta.ini and returned {result!r} instead of None"
        )

    @pytest.mark.parametrize(
        "malicious",
        [
            "../../etc/passwd",
            "..\\Windows\\System32",
            "../secret",
            "mod\x00name",
            "mod\x01name",
        ],
    )
    def test_traversal_inputs_return_none(self, tmp_path: pathlib.Path, malicious: str) -> None:
        """assert_safe_component must reject these before any FS access."""
        result = _extract_nexus_id(malicious, tmp_path)
        assert result is None, f"_extract_nexus_id({malicious!r}) should return None, got {result!r}"

    def test_valid_name_with_numeric_id_still_works(self, tmp_path: pathlib.Path) -> None:
        """Normal mod names with an embedded numeric ID are unaffected."""
        result = _extract_nexus_id("SomePlugin-12345-1-0", tmp_path)
        assert result == 12345
