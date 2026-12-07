#!/usr/bin/env python3
"""Verify world-readable/executable (a+rX) permissions in an exported addon tar stream."""

from __future__ import annotations

import sys
import tarfile
from typing import BinaryIO

_SYNTHETIC_TOP_LEVEL = frozenset({".dockerenv", "dev", "etc", "proc", "sys"})


def _normalize(name: str) -> str:
    cleaned = name
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    cleaned = cleaned.strip("/")
    return "" if cleaned == "." else cleaned


def _is_synthetic(norm: str) -> bool:
    if not norm:
        return True
    head = norm.split("/", 1)[0]
    return head in _SYNTHETIC_TOP_LEVEL


def check_tar_stream(stream: BinaryIO) -> list[str]:
    """Return permission error messages for real addon entries in *stream*."""
    errors: list[str] = []
    checked = 0
    with tarfile.open(fileobj=stream, mode="r|*") as tf:
        for member in tf:
            norm = _normalize(member.name)
            if _is_synthetic(norm) or member.issym() or member.islnk():
                continue
            checked += 1
            if member.isdir():
                if (member.mode & 0o555) != 0o555:
                    errors.append(f"{norm}: dir mode {oct(member.mode)} missing a+rX")
            elif member.isreg():
                if (member.mode & 0o444) != 0o444:
                    errors.append(f"{norm}: file mode {oct(member.mode)} missing a+r")
                if (member.mode & 0o111) and (member.mode & 0o111) != 0o111:
                    errors.append(f"{norm}: executable mode {oct(member.mode)} missing a+x")
            else:
                errors.append(f"{norm}: unsupported tar entry type {member.type!r}")
    if checked == 0:
        errors.append("archive contained zero addon files or directories")
    return errors


def main() -> int:
    errors = check_tar_stream(sys.stdin.buffer)
    if errors:
        for err in errors:
            sys.stderr.write(f"permission check failed: {err}\n")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
