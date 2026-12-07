# OCI Overlay Addons

Standalone, read-only `FROM scratch` OCI image overlays built on Oracle Linux 9 (`glibc 2.34`) and published daily to GitHub Container Registry under `ghcr.io/lmer2/addons/<name>:latest`.

Each image contains only the addon filesystem with world-readable/executable permissions (`a+rX`) and relocatable paths so rootless containers (including `--userns=keep-id`) can mount any image read-only at `/opt/addons/<name>` or any custom destination without UID chowning.

## Available Images

| Target / Image | Contents | Runtime Dependencies | Env Helper |
| --- | --- | --- | --- |
| `ghcr.io/lmer2/addons/node:latest` | Node.js LTS (v24) runtime (`node`, `npm`, `npx`) | `libatomic.so.1` (`libatomic`) | No |
| `ghcr.io/lmer2/addons/claude:latest` | Vanilla Claude Code native CLI (`bin/claude`, no bundled plugins) | Standard glibc | No |
| `ghcr.io/lmer2/addons/codex:latest` | OpenAI Codex CLI (`@openai/codex`, `bin/codex`) | `node` addon + `libatomic.so.1` | No |
| `ghcr.io/lmer2/addons/pi:latest` | `pi-coding-agent` CLI (`@earendil-works/pi-coding-agent`, `bin/pi`) | `node` addon + `libatomic.so.1` | No |
| `ghcr.io/lmer2/addons/agy:latest` | Google Antigravity CLI native ELF binary (`bin/agy`) | Standard glibc | No |
| `ghcr.io/lmer2/addons/chromium:latest` | Playwright package + Chromium browser (`bin/playwright`, `bin/chromium`, `ms-playwright/`) | `node` addon + `libatomic.so.1` + browser system libs (NSS, ATK, etc. in host) | Yes (`env.sh`) |
| `ghcr.io/lmer2/addons/service:latest` | `podman-remote` CLI (`bin/podman`, `bin/podman-remote`) with bundled non-glibc shared libraries | Standard glibc | No |

## Usage with Podman (`--mount=type=image`)

### Standard `/opt/addons/<name>` mount

Pull the images you need and attach them read-only to any compatible container:

```bash
podman pull ghcr.io/lmer2/addons/node:latest
podman pull ghcr.io/lmer2/addons/codex:latest

podman run --rm \
  --mount=type=image,src=ghcr.io/lmer2/addons/node:latest,dst=/opt/addons/node,rw=false \
  --mount=type=image,src=ghcr.io/lmer2/addons/codex:latest,dst=/opt/addons/codex,rw=false \
  -e PATH="/opt/addons/node/bin:/opt/addons/codex/bin:/usr/local/bin:/usr/bin:/bin" \
  oraclelinux:9-slim-fips \
  sh -eu -c 'microdnf -y install --setopt=install_weak_deps=0 --nodocs libatomic >/dev/null && codex --version'
```

Single self-contained overlays like `claude`, `agy`, and `service` require no extra runtime overlay:

```bash
podman run --rm \
  --mount=type=image,src=ghcr.io/lmer2/addons/claude:latest,dst=/opt/addons/claude,rw=false \
  /opt/addons/claude/bin/claude --version
```

### Relocatable custom mount destinations

All overlays avoid hardcoding `/opt/addons/<name>` at runtime:

- `chromium` ships relative symlinks (`bin/chromium -> ../ms-playwright/...`) and a relocatable `env.sh` helper that derives the mount root via `BASH_SOURCE[0]` when sourced in bash (falling back to `/opt/addons/chromium` in POSIX `sh`):

  ```bash
  podman run --rm \
    --mount=type=image,src=ghcr.io/lmer2/addons/node:latest,dst=/tools/node,rw=false \
    --mount=type=image,src=ghcr.io/lmer2/addons/chromium:latest,dst=/tools/browser,rw=false \
    -e PATH="/tools/node/bin:/tools/browser/bin:/usr/local/bin:/usr/bin:/bin" \
    my-base-image \
    bash -c 'source /tools/browser/env.sh && playwright --version && chromium --version'
  ```

- `service` uses a wrapper at `bin/podman-remote` (with `bin/podman` symlinked to it) that resolves its sibling `lib/` and `libexec/` directories relative to `$0`, so mounting at `/tools/service` or `/opt/addons/service` works without `env.sh`:

  ```bash
  podman run --rm \
    --mount=type=image,src=ghcr.io/lmer2/addons/service:latest,dst=/tools/service,rw=false \
    /tools/service/bin/podman --version
  ```

## Compatibility Notes

- **Base ABI:** All binaries and bundled libraries are built on `oraclelinux:9-slim-fips` (`glibc 2.34`). Target containers running Linux distributions with `glibc >= 2.34` (RHEL 9 / Rocky 9 / AlmaLinux 9 / Ubuntu 22.04+ / Debian 12+) are ABI-compatible.
- **`libatomic.so.1`:** Node.js (`node`) and Node-based addons (`codex`, `pi`, `chromium`) require `libatomic.so.1` (for example `microdnf install libatomic` or `apt-get install libatomic1`) in the host container image.

## Building Locally

Build any single target using Podman or Docker Buildx:

```bash
podman build -f Containerfile --target claude -t addons-claude:local .
```

```bash
docker buildx build -f Containerfile --target chromium --load -t addons-chromium:local .
```

Pass `<NAME>_CACHE_BUST=<value>` (for example `NODE_CACHE_BUST`, `CLAUDE_CACHE_BUST`, `CODEX_CACHE_BUST`, `PI_CACHE_BUST`, `AGY_CACHE_BUST`, `CHROMIUM_CACHE_BUST`, `SERVICE_CACHE_BUST`) to force a fresh upstream download when building locally.

## Automated Publishing Schedule

GitHub Actions (`.github/workflows/publish.yml`) runs unit tests and smoke-tests every target inside `oraclelinux:9-slim-fips` on:

- Pushes and pull requests to `main` (pull requests verify builds without pushing)
- Daily scheduled builds at `04:17 UTC` (with cache-busting enabled so upstream CLI releases are picked up daily)
- Manual `workflow_dispatch` runs for `all` or an individual addon

Published tags for each target: `:latest`, `:YYYYMMDD`, and `:<short-sha>`.

## License

Apache License 2.0 — see [LICENSE](LICENSE).
