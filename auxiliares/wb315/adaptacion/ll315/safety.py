# SPDX-License-Identifier: GPL-3.0-or-later
# Sky-Claw Sidecar Research, modified 2026-12-26.
# Standalone path validation. Removed unused local destination and constant.
import stat


def regular(path):
    for part in (path, *path.parents):
        try:
            metadata = part.lstat()
        except FileNotFoundError:
            continue
        if (
            stat.S_ISLNK(metadata.st_mode)
            or metadata.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise ValueError(f"reparse point o symlink: {part}")
