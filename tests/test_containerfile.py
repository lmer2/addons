"""Static and script-behavior tests for standalone OCI overlay addons."""

from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlparse

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
CONTAINERFILE = REPO_ROOT / "Containerfile"
README = REPO_ROOT / "README.md"
WORKFLOW = REPO_ROOT / ".github/workflows/publish.yml"
SELECT_MATRIX = REPO_ROOT / "scripts/select_matrix.py"

EXPECTED_ADDONS = (
    "node",
    "claude",
    "codex",
    "pi",
    "agy",
    "chromium",
    "service",
)

EXCLUDED_TOOLS = (
    "mise",
    "docker-ce",
    "actionlint",
)

ALLOWED_PUBLIC_HOSTS = {
    "github.com",
    "ghcr.io",
    "nodejs.org",
    "claude.ai",
    "antigravity.google",
    "www.apache.org",
}


def _collapse_continuations(text: str) -> list[str]:
    """Collapse backslash-continued lines into logical Containerfile lines."""
    logical: list[str] = []
    buf: list[str] = []
    for raw_line in text.splitlines():
        stripped = raw_line.rstrip()
        if stripped.endswith("\\"):
            buf.append(stripped[:-1].strip())
        else:
            buf.append(stripped.strip())
            logical.append(" ".join(part for part in buf if part))
            buf.clear()
    if buf:
        logical.append(" ".join(part for part in buf if part))
    return logical


def _extract_stage(text: str, stage_header: str) -> str:
    """Return all lines belonging to the stage starting with `stage_header`."""
    lines = text.splitlines()
    start_idx = None
    for idx, line in enumerate(lines):
        if line.strip() == stage_header:
            start_idx = idx
            break
    assert start_idx is not None, f"Missing stage header: {stage_header!r}"

    collected = [lines[start_idx]]
    for line in lines[start_idx + 1 :]:
        if re.match(r"^\s*FROM\s+", line):
            break
        collected.append(line)
    return "\n".join(collected)


def _extract_chromium_shim_script(containerfile_text: str) -> str:
    """Extract the strict 1-match chromium symlink snippet from Containerfile."""
    match = re.search(
        r"RUN (set -eu; \\\n\s+matches=\"\$\(find /opt/addons/chromium/ms-playwright.*?ln -sfn .*?/opt/addons/chromium/bin/chromium; \\\n\s+test -x /opt/addons/chromium/bin/chromium)",
        containerfile_text,
        re.DOTALL,
    )
    assert match is not None, "Could not locate chromium symlink snippet in Containerfile"
    return match.group(1)


def _extract_chromium_env_sh(containerfile_text: str) -> str:
    """Extract the chromium env.sh heredoc body from Containerfile."""
    match = re.search(
        r"RUN cat <<'EOF' > /opt/addons/chromium/env\.sh\n(.*?)\nEOF",
        containerfile_text,
        re.DOTALL,
    )
    assert match is not None, "Could not locate chromium env.sh heredoc in Containerfile"
    return match.group(1) + "\n"


def _extract_service_wrapper(containerfile_text: str) -> str:
    """Extract the podman-remote wrapper script generated in service-builder."""
    match = re.search(
        r"printf '%s\\n' \\\n(.*?)\n\s*> /opt/addons/service/bin/podman-remote;",
        containerfile_text,
        re.DOTALL,
    )
    assert match is not None, "Could not locate service wrapper printf block in Containerfile"
    raw_lines = [line.rstrip(" \\").strip() for line in match.group(1).splitlines()]
    parsed = [ast.literal_eval(line) for line in raw_lines if line]
    return "\n".join(parsed) + "\n"


def test_expected_scratch_targets_and_oci_labels() -> None:
    text = CONTAINERFILE.read_text(encoding="utf-8")
    for addon in EXPECTED_ADDONS:
        stage = _extract_stage(text, f"FROM scratch AS {addon}")
        assert 'LABEL org.opencontainers.image.source="https://github.com/lmer2/addons"' in stage
        assert 'LABEL org.opencontainers.image.licenses="Apache-2.0"' in stage
        assert f'LABEL org.opencontainers.image.title="addons-{addon}"' in stage
        assert f"COPY --from={addon}-builder /opt/addons/{addon} /" in stage


def test_microdnf_and_npm_cleanup_hygiene() -> None:
    text = CONTAINERFILE.read_text(encoding="utf-8")
    logical_lines = _collapse_continuations(text)

    microdnf_installs = [line for line in logical_lines if "microdnf" in line and "install" in line]
    assert microdnf_installs, "Expected microdnf install steps in Containerfile"
    for line in microdnf_installs:
        assert "--setopt=install_weak_deps=0" in line, line
        assert "--nodocs" in line, line
        assert "microdnf clean all" in line, line
        assert "rm -rf /var/cache/dnf /var/cache/yum" in line, line

    npm_installs = [line for line in logical_lines if "npm install -g" in line]
    assert npm_installs, "Expected global npm install steps in Containerfile"
    for line in npm_installs:
        assert "rm -rf /root/.npm" in line, line


def test_claude_target_is_vanilla_without_plugins() -> None:
    text = CONTAINERFILE.read_text(encoding="utf-8")
    builder_stage = _extract_stage(text, "FROM oraclelinux:9-slim-fips AS claude-builder")
    scratch_stage = _extract_stage(text, "FROM scratch AS claude")
    combined = f"{builder_stage}\n{scratch_stage}".lower()
    assert "claude plugin" not in combined
    assert "plugins" not in combined
    assert "marketplace" not in combined
    assert re.search(r"\bgit\b", combined) is None


def test_public_files_exclude_unused_tools_and_only_use_allowed_hosts() -> None:
    for path in (CONTAINERFILE, README, WORKFLOW, SELECT_MATRIX):
        content = path.read_text(encoding="utf-8")
        lower = content.lower()
        for token in EXCLUDED_TOOLS:
            assert token not in lower, f"Excluded tool token {token!r} found in {path}"
        for url in re.findall(r"https?://[^\s\"'<>`)]+", content):
            host = urlparse(url).hostname
            assert host in ALLOWED_PUBLIC_HOSTS, f"Unexpected host {host!r} from {url!r} in {path}"


def test_chromium_symlink_discovery_edge_cases(tmp_path: Path) -> None:
    snippet = _extract_chromium_shim_script(CONTAINERFILE.read_text(encoding="utf-8"))

    def run_snippet(addon_dir: Path) -> subprocess.CompletedProcess[str]:
        rewritten = snippet.replace("/opt/addons/chromium", str(addon_dir))
        return subprocess.run(
            ["sh", "-c", rewritten],
            text=True,
            capture_output=True,
            check=False,
        )

    # 0 matches -> fails clearly
    zero_dir = tmp_path / "zero"
    (zero_dir / "ms-playwright").mkdir(parents=True)
    (zero_dir / "bin").mkdir(parents=True)
    res_zero = run_snippet(zero_dir)
    assert res_zero.returncode != 0
    assert "found 0:" in res_zero.stderr

    # 2 matches -> fails clearly
    two_dir = tmp_path / "two"
    (two_dir / "bin").mkdir(parents=True)
    for ver in ("chromium-1000", "chromium-2000"):
        chrome = two_dir / "ms-playwright" / ver / "chrome-linux64" / "chrome"
        chrome.parent.mkdir(parents=True)
        chrome.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        chrome.chmod(0o755)
    res_two = run_snippet(two_dir)
    assert res_two.returncode != 0
    assert "found 2:" in res_two.stderr

    # 1 match -> creates relative symlink that survives relocation
    one_dir = tmp_path / "one"
    (one_dir / "bin").mkdir(parents=True)
    chrome = one_dir / "ms-playwright" / "chromium-1155" / "chrome-linux64" / "chrome"
    chrome.parent.mkdir(parents=True)
    chrome.write_text("#!/bin/sh\necho chrome-ok\n", encoding="utf-8")
    chrome.chmod(0o755)
    res_one = run_snippet(one_dir)
    assert res_one.returncode == 0, res_one.stderr

    symlink_path = one_dir / "bin" / "chromium"
    assert symlink_path.is_symlink()
    link_target = os.readlink(symlink_path)
    assert not link_target.startswith("/"), f"Expected relative symlink, got {link_target!r}"
    assert link_target == "../ms-playwright/chromium-1155/chrome-linux64/chrome"

    relocated_dir = tmp_path / "relocated"
    shutil.move(str(one_dir), str(relocated_dir))
    relocated_run = subprocess.run(
        [str(relocated_dir / "bin" / "chromium")],
        text=True,
        capture_output=True,
        check=True,
    )
    assert relocated_run.stdout.strip() == "chrome-ok"


def test_chromium_env_sh_is_relocatable(tmp_path: Path) -> None:
    env_sh_body = _extract_chromium_env_sh(CONTAINERFILE.read_text(encoding="utf-8"))
    custom_mount = tmp_path / "custom-browser-mount"
    custom_mount.mkdir(parents=True)
    env_file = custom_mount / "env.sh"
    env_file.write_text(env_sh_body, encoding="utf-8")

    # Empty NODE_PATH initially
    clean_env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
    out_empty = subprocess.run(
        [
            "bash",
            "-eu",
            "-c",
            'source "$1"; printf "%s\\n%s\\n%s\\n" "$PLAYWRIGHT_BROWSERS_PATH" "$NODE_PATH" "${_addon_dir-UNSET}"',
            "_",
            str(env_file),
        ],
        env=clean_env,
        text=True,
        capture_output=True,
        check=True,
    )
    lines_empty = out_empty.stdout.splitlines()
    assert lines_empty == [
        f"{custom_mount}/ms-playwright",
        f"{custom_mount}/lib/node_modules",
        "UNSET",
    ]

    # Existing NODE_PATH preserved after addon path
    existing_env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "NODE_PATH": "/existing/mods"}
    out_existing = subprocess.run(
        [
            "bash",
            "-eu",
            "-c",
            'source "$1"; printf "%s\\n%s\\n" "$PLAYWRIGHT_BROWSERS_PATH" "$NODE_PATH"',
            "_",
            str(env_file),
        ],
        env=existing_env,
        text=True,
        capture_output=True,
        check=True,
    )
    assert out_existing.stdout.splitlines() == [
        f"{custom_mount}/ms-playwright",
        f"{custom_mount}/lib/node_modules:/existing/mods",
    ]


def test_service_wrapper_is_relocatable_and_no_env_sh(tmp_path: Path) -> None:
    containerfile_text = CONTAINERFILE.read_text(encoding="utf-8")
    assert "service/env.sh" not in containerfile_text

    wrapper = _extract_service_wrapper(containerfile_text)
    mount = tmp_path / "custom-service"
    (mount / "bin").mkdir(parents=True)
    (mount / "libexec").mkdir(parents=True)
    (mount / "lib").mkdir(parents=True)

    wrapper_path = mount / "bin" / "podman-remote"
    wrapper_path.write_text(wrapper, encoding="utf-8")
    wrapper_path.chmod(0o755)
    podman_link = mount / "bin" / "podman"
    podman_link.symlink_to("podman-remote")

    real_bin = mount / "libexec" / "podman-remote"
    real_bin.write_text(
        '#!/bin/sh\nprintf "LD=%s\\nARGS=%s\\n" "$LD_LIBRARY_PATH" "$*"\n',
        encoding="utf-8",
    )
    real_bin.chmod(0o755)

    # Empty LD_LIBRARY_PATH via symlink
    base_env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
    res_direct = subprocess.run(
        [str(podman_link), "--remote", "ps", "-a"],
        env=base_env,
        text=True,
        capture_output=True,
        check=True,
    )
    assert res_direct.stdout.splitlines() == [
        f"LD={mount}/lib",
        "ARGS=--remote ps -a",
    ]

    # Existing LD_LIBRARY_PATH via PATH lookup
    with_ld_env = {
        "PATH": f"{mount / 'bin'}:{base_env['PATH']}",
        "LD_LIBRARY_PATH": "/usr/local/lib",
    }
    res_path = subprocess.run(
        ["podman", "version"],
        env=with_ld_env,
        text=True,
        capture_output=True,
        check=True,
    )
    assert res_path.stdout.splitlines() == [
        f"LD={mount}/lib:/usr/local/lib",
        "ARGS=version",
    ]


def test_publish_workflow_structure() -> None:
    data = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    assert isinstance(data, dict)

    on_cfg = data.get("on") or data.get(True)
    assert isinstance(on_cfg, dict)
    assert "schedule" in on_cfg
    assert "workflow_dispatch" in on_cfg
    dispatch_options = on_cfg["workflow_dispatch"]["inputs"]["addon"]["options"]
    assert dispatch_options == ["all", *EXPECTED_ADDONS]

    test_job = data["jobs"]["test"]
    assert test_job["outputs"]["matrix"] == "${{ steps.select.outputs.matrix }}"

    build_job = data["jobs"]["build"]
    assert "if" not in build_job or "matrix." not in str(build_job["if"])
    assert build_job["strategy"]["fail-fast"] is False
    assert build_job["strategy"]["matrix"] == "${{ fromJSON(needs.test.outputs.matrix) }}"

    base_env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
    all_res = subprocess.run(
        [sys.executable, str(SELECT_MATRIX)],
        env={**base_env, "EVENT_NAME": "push", "SELECTED_ADDON": ""},
        text=True,
        capture_output=True,
        check=True,
    )
    prefix = "matrix="
    assert all_res.stdout.startswith(prefix)
    all_matrix = json.loads(all_res.stdout[len(prefix) :].strip())
    assert [entry["addon"] for entry in all_matrix["include"]] == list(EXPECTED_ADDONS)

    single_res = subprocess.run(
        [sys.executable, str(SELECT_MATRIX)],
        env={**base_env, "EVENT_NAME": "workflow_dispatch", "SELECTED_ADDON": "claude"},
        text=True,
        capture_output=True,
        check=True,
    )
    single_matrix = json.loads(single_res.stdout[len(prefix) :].strip())
    assert [entry["addon"] for entry in single_matrix["include"]] == ["claude"]

    bad_res = subprocess.run(
        [sys.executable, str(SELECT_MATRIX)],
        env={**base_env, "EVENT_NAME": "workflow_dispatch", "SELECTED_ADDON": "bogus"},
        text=True,
        capture_output=True,
        check=False,
    )
    assert bad_res.returncode != 0
