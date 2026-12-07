#!/usr/bin/env python3
"""Emit the GitHub Actions addon build matrix as a single-line output."""

from __future__ import annotations

import json
import os
import sys

ADDON_MATRIX = [
    {
        "addon": "node",
        "cache_bust_arg": "NODE_CACHE_BUST",
        "needs_node": False,
        "smoke_cmd": (
            "microdnf -y install --setopt=install_weak_deps=0 --nodocs libatomic >/dev/null && "
            "/opt/smoke-addon/bin/node --version && "
            "/opt/smoke-addon/bin/npm --version"
        ),
    },
    {
        "addon": "claude",
        "cache_bust_arg": "CLAUDE_CACHE_BUST",
        "needs_node": False,
        "smoke_cmd": "/opt/smoke-addon/bin/claude --version",
    },
    {
        "addon": "codex",
        "cache_bust_arg": "CODEX_CACHE_BUST",
        "needs_node": True,
        "smoke_cmd": (
            "microdnf -y install --setopt=install_weak_deps=0 --nodocs libatomic >/dev/null && "
            'PATH="/opt/smoke-node/bin:/opt/smoke-addon/bin:$PATH" codex --version'
        ),
    },
    {
        "addon": "pi",
        "cache_bust_arg": "PI_CACHE_BUST",
        "needs_node": True,
        "smoke_cmd": (
            "microdnf -y install --setopt=install_weak_deps=0 --nodocs libatomic >/dev/null && "
            'PATH="/opt/smoke-node/bin:/opt/smoke-addon/bin:$PATH" pi --version'
        ),
    },
    {
        "addon": "agy",
        "cache_bust_arg": "AGY_CACHE_BUST",
        "needs_node": False,
        "smoke_cmd": "/opt/smoke-addon/bin/agy --version",
    },
    {
        "addon": "chromium",
        "cache_bust_arg": "CHROMIUM_CACHE_BUST",
        "needs_node": True,
        "smoke_cmd": (
            "microdnf -y install --setopt=install_weak_deps=0 --nodocs libatomic >/dev/null && "
            "bash -eu -c '"
            "source /opt/smoke-addon/env.sh; "
            'test "$PLAYWRIGHT_BROWSERS_PATH" = "/opt/smoke-addon/ms-playwright"; '
            "test -x /opt/smoke-addon/bin/chromium; "
            'PATH="/opt/smoke-node/bin:$PATH" node -e "require(\\"playwright\\")"'
            "'"
        ),
    },
    {
        "addon": "service",
        "cache_bust_arg": "SERVICE_CACHE_BUST",
        "needs_node": False,
        "smoke_cmd": "/opt/smoke-addon/bin/podman --version",
    },
]


def select_entries(event_name: str, selected_addon: str) -> list[dict]:
    """Return the matrix entries to build for the triggering GitHub event."""
    if event_name != "workflow_dispatch" or selected_addon in ("", "all"):
        return list(ADDON_MATRIX)
    matches = [entry for entry in ADDON_MATRIX if entry["addon"] == selected_addon]
    if not matches:
        valid = ", ".join(entry["addon"] for entry in ADDON_MATRIX)
        raise ValueError(f"Unknown addon {selected_addon!r}; expected 'all' or one of: {valid}")
    return matches


def main() -> int:
    event_name = os.environ.get("EVENT_NAME", "").strip()
    selected_addon = os.environ.get("SELECTED_ADDON", "all").strip()
    try:
        entries = select_entries(event_name, selected_addon)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    payload = json.dumps({"include": entries}, separators=(",", ":"))
    print(f"matrix={payload}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
