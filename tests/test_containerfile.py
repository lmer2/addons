"""Static and script-behavior tests for standalone OCI overlay addons."""

from __future__ import annotations

import ast
import io
import os
import re
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path
from urllib.parse import urlparse

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
CONTAINERFILE = REPO_ROOT / "Containerfile"
README = REPO_ROOT / "README.md"
WORKFLOW = REPO_ROOT / ".github/workflows/publish.yml"
SELECT_MATRIX = REPO_ROOT / "scripts/select_matrix.py"
CHECK_PERMS = REPO_ROOT / "scripts/check_addon_perms.py"
DOCKERIGNORE = REPO_ROOT / ".dockerignore"
GITIGNORE = REPO_ROOT / ".gitignore"

sys.path.insert(0, str(REPO_ROOT / "scripts"))
import check_addon_perms  # noqa: E402
import select_matrix  # noqa: E402

EXPECTED_ADDONS = (
    "node",
    "claude",
    "codex",
    "pi",
    "agy",
    "chromium",
    "service",
)

EXCLUDED_PUBLIC_TOKENS = (
    "mi" + "se",
    "docker" + "-ce",
    "action" + "lint",
    "super" + "powers",
    "master" + "plan",
    "20c" + ".com",
    "lmer" + "_cli",
    "lmer" + "_platform",
    "her" + "dr",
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
        builder_header = f"FROM oraclelinux:9-slim-fips AS {addon}-builder"
        builder_stage = _extract_stage(text, builder_header)
        assert f"chmod -R a+rX /opt/addons/{addon}" in builder_stage
        assert f"ARG {addon.upper()}_CACHE_BUST=0" in builder_stage

        stage = _extract_stage(text, f"FROM scratch AS {addon}")
        assert 'LABEL org.opencontainers.image.source="https://github.com/lmer2/addons"' in stage
        assert 'LABEL org.opencontainers.image.licenses="Apache-2.0"' in stage
        assert f'LABEL org.opencontainers.image.title="addons-{addon}"' in stage
        if addon == "claude":
            assert f"COPY --from={addon}-builder --chown=0:0 /opt/addons/{addon} /" in stage
        else:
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

    node_builder = _extract_stage(text, "FROM oraclelinux:9-slim-fips AS node-builder")
    assert "libatomic" in node_builder
    assert 'grep -F "  ${tarball}"' in node_builder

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


def test_public_files_exclude_internal_tokens_and_only_use_allowed_hosts() -> None:
    checked_paths = (
        CONTAINERFILE,
        README,
        WORKFLOW,
        SELECT_MATRIX,
        CHECK_PERMS,
        DOCKERIGNORE,
        GITIGNORE,
        Path(__file__),
    )
    for path in checked_paths:
        content = path.read_text(encoding="utf-8")
        lower = content.lower()
        for token in EXCLUDED_PUBLIC_TOKENS:
            assert token not in lower, f"Excluded token {token!r} found in {path}"
        for url in re.findall(r"https?://[^\s\"'<>`)]+", content):
            host = urlparse(url).hostname
            assert host in ALLOWED_PUBLIC_HOSTS, f"Unexpected host {host!r} from {url!r} in {path}"
        assert ("git" + "@") not in lower, f"Unexpected SSH remote in {path}"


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

    # 1 match + sibling chromium_headless_shell-* -> ignores headless shell, links chrome
    one_dir = tmp_path / "one"
    (one_dir / "bin").mkdir(parents=True)
    chrome = one_dir / "ms-playwright" / "chromium-1155" / "chrome-linux64" / "chrome"
    chrome.parent.mkdir(parents=True)
    chrome.write_text("#!/bin/sh\necho chrome-ok\n", encoding="utf-8")
    chrome.chmod(0o755)
    headless = (
        one_dir
        / "ms-playwright"
        / "chromium_headless_shell-1155"
        / "chrome-headless-shell-linux64"
        / "chrome-headless-shell"
    )
    headless.parent.mkdir(parents=True)
    headless.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    headless.chmod(0o755)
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


def test_chromium_env_sh_is_relocatable_and_posix_safe(tmp_path: Path) -> None:
    env_sh_body = _extract_chromium_env_sh(CONTAINERFILE.read_text(encoding="utf-8"))
    custom_mount = tmp_path / "custom-browser-mount"
    custom_mount.mkdir(parents=True)
    env_file = custom_mount / "env.sh"
    env_file.write_text(env_sh_body, encoding="utf-8")

    # Bash: derives mount root from BASH_SOURCE[0], ignores ambient addon_dir, deduplicates NODE_PATH
    clean_env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "addon_dir": "/untrusted/override"}
    out_bash = subprocess.run(
        [
            "bash",
            "-eu",
            "-c",
            '. "$1"; . "$1"; printf "%s\\n%s\\n%s\\n" "$PLAYWRIGHT_BROWSERS_PATH" "$NODE_PATH" "${_addon_dir-UNSET}"',
            "_",
            str(env_file),
        ],
        env=clean_env,
        text=True,
        capture_output=True,
        check=True,
    )
    assert out_bash.stdout.splitlines() == [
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
            '. "$1"; printf "%s\\n%s\\n" "$PLAYWRIGHT_BROWSERS_PATH" "$NODE_PATH"',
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

    # Fallback when BASH_VERSION is absent (POSIX dash/ash): falls back cleanly to /opt/addons/chromium (never trusts $addon_dir)
    out_no_bash_ver = subprocess.run(
        [
            "sh",
            "-eu",
            "-c",
            'unset BASH_VERSION; . "$1"; printf "%s\\n%s\\n" "$PLAYWRIGHT_BROWSERS_PATH" "$NODE_PATH"',
            "_",
            str(env_file),
        ],
        env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "addon_dir": "/untrusted/override"},
        text=True,
        capture_output=True,
        check=True,
    )
    assert out_no_bash_ver.stdout.splitlines() == [
        "/opt/addons/chromium/ms-playwright",
        "/opt/addons/chromium/lib/node_modules",
    ]
    if shutil.which("dash"):
        out_dash = subprocess.run(
            [
                "dash",
                "-eu",
                "-c",
                '. "$1"; printf "%s\\n%s\\n" "$PLAYWRIGHT_BROWSERS_PATH" "$NODE_PATH"',
                "_",
                str(env_file),
            ],
            env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "addon_dir": "/untrusted/override"},
            text=True,
            capture_output=True,
            check=True,
        )
        assert out_dash.stdout.splitlines() == [
            "/opt/addons/chromium/ms-playwright",
            "/opt/addons/chromium/lib/node_modules",
        ]


def test_service_wrapper_is_relocatable_across_symlinks_and_no_env_sh(tmp_path: Path) -> None:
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

    external_bin = tmp_path / "usr-local-bin"
    external_bin.mkdir(parents=True)
    external_symlink = external_bin / "podman"
    external_symlink.symlink_to(podman_link)

    real_bin = mount / "libexec" / "podman-remote"
    real_bin.write_text(
        '#!/bin/sh\nprintf "LD=%s\\nARGS=%s\\n" "$LD_LIBRARY_PATH" "$*"\n',
        encoding="utf-8",
    )
    real_bin.chmod(0o755)

    # Invoked via internal sibling symlink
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

    # Invoked via external symlink (/usr/local/bin/podman -> /opt/addons/service/bin/podman)
    res_external = subprocess.run(
        [str(external_symlink), "info"],
        env=base_env,
        text=True,
        capture_output=True,
        check=True,
    )
    assert res_external.stdout.splitlines() == [
        f"LD={mount}/lib",
        "ARGS=info",
    ]

    # Existing LD_LIBRARY_PATH preserved after addon path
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


def test_publish_workflow_and_matrix_script_structure() -> None:
    data = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    assert isinstance(data, dict)

    assert data["permissions"] == {"contents": "read"}
    assert "concurrency" in data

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

    # Main-only publish guard, writable smoke-test HOME, and pinned action SHAs
    login_steps = 0
    push_steps = 0
    smoke_steps = 0
    for step in build_job["steps"]:
        name_lower = step["name"].lower()
        if "log in" in name_lower:
            login_steps += 1
            assert "github.ref == 'refs/heads/main'" in step["if"]
            assert "github.event_name != 'pull_request'" in step["if"]
        if "push" in name_lower:
            push_steps += 1
            assert "github.ref == 'refs/heads/main'" in step["if"]
            assert "github.event_name != 'pull_request'" in step["if"]
        if name_lower.startswith("smoke-test "):
            smoke_steps += 1
            assert "--tmpfs /tmp/smoke-home:rw,uid=65534,gid=65534" in step["run"]
            assert "HOME=/tmp/smoke-home" in step["run"]
        if "uses" in step:
            ref = step["uses"].split("@", 1)[1].split()[0]
            assert re.fullmatch(r"[0-9a-f]{40}", ref), f"Action not SHA-pinned: {step['uses']}"
    assert login_steps == 1
    assert push_steps == 1
    assert smoke_steps == 1

    for job in (test_job, build_job):
        for step in job["steps"]:
            if "uses" in step:
                ref = step["uses"].split("@", 1)[1].split()[0]
                assert re.fullmatch(r"[0-9a-f]{40}", ref), f"Action not SHA-pinned: {step['uses']}"

    # select_matrix behavior across event types and Containerfile consistency
    containerfile_text = CONTAINERFILE.read_text(encoding="utf-8")
    for event_name, selected, expected in (
        ("push", "", list(EXPECTED_ADDONS)),
        ("pull_request", "", list(EXPECTED_ADDONS)),
        ("schedule", "", list(EXPECTED_ADDONS)),
        ("workflow_dispatch", "all", list(EXPECTED_ADDONS)),
        ("workflow_dispatch", "", list(EXPECTED_ADDONS)),
        ("workflow_dispatch", "node", ["node"]),
        ("workflow_dispatch", "claude", ["claude"]),
    ):
        entries = select_matrix.select_entries(event_name, selected)
        assert [e["addon"] for e in entries] == expected

    for entry in select_matrix.ADDON_MATRIX:
        addon = entry["addon"]
        builder = _extract_stage(containerfile_text, f"FROM oraclelinux:9-slim-fips AS {addon}-builder")
        assert f"ARG {entry['cache_bust_arg']}=0" in builder
        assert entry["needs_node"] is ("COPY --from=node-builder" in builder)
        # Smoke command must parse cleanly in sh and put /opt/smoke-addon/bin on PATH when invoking npm
        subprocess.run(["sh", "-n", "-c", entry["smoke_cmd"]], check=True)
        if addon == "node":
            assert "/opt/smoke-addon/bin" in entry["smoke_cmd"]
            assert "PATH=" in entry["smoke_cmd"]

    base_env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
    bad_res = subprocess.run(
        [sys.executable, str(SELECT_MATRIX)],
        env={**base_env, "EVENT_NAME": "workflow_dispatch", "SELECTED_ADDON": "bogus"},
        text=True,
        capture_output=True,
        check=False,
    )
    assert bad_res.returncode != 0


def test_check_addon_perms_detects_missing_world_read_or_exec() -> None:
    def make_tar(entries: list[tuple[str, int, bytes | None]]) -> io.BytesIO:
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tf:
            for name, mode, data in entries:
                info = tarfile.TarInfo(name)
                info.mode = mode
                if data is None:
                    info.type = tarfile.DIRTYPE
                    tf.addfile(info)
                else:
                    info.size = len(data)
                    tf.addfile(info, io.BytesIO(data))
        buf.seek(0)
        return buf

    # Valid archive (with synthetic docker export dirs ignored)
    ok_tar = make_tar(
        [
            (".dockerenv", 0o000, b""),
            ("./.dockerenv", 0o600, b""),
            ("dev/null", 0o600, b""),
            ("bin", 0o755, None),
            ("bin/tool", 0o755, b"#!/bin/sh\n"),
            ("env.sh", 0o644, b"export FOO=1\n"),
        ]
    )
    assert check_addon_perms.check_tar_stream(ok_tar) == []

    # Invalid permissions caught (including dotfiles under root)
    bad_tar = make_tar(
        [
            ("bin", 0o750, None),
            ("bin/secret", 0o640, b"data"),
            ("bin/tool", 0o754, b"#!/bin/sh\n"),
            (".hidden", 0o600, b"x"),
        ]
    )
    errs = check_addon_perms.check_tar_stream(bad_tar)
    assert len(errs) == 4
    assert any("bin:" in e and "a+rX" in e for e in errs)
    assert any("bin/secret:" in e and "a+r" in e for e in errs)
    assert any("bin/tool:" in e and "a+x" in e for e in errs)
    assert any(".hidden:" in e and "a+r" in e for e in errs)

    # Archive with only synthetic entries fails empty-payload check
    synthetic_only_tar = make_tar(
        [
            (".dockerenv", 0o000, b""),
            ("dev/null", 0o600, b""),
        ]
    )
    synth_errs = check_addon_perms.check_tar_stream(synthetic_only_tar)
    assert len(synth_errs) == 1
    assert "zero addon files" in synth_errs[0]
