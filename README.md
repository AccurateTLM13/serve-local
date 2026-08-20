# serve-local

**Stable localhost addresses for all your local HTML tools — no config required to get started.**

serve-local is a lightweight Python runtime that assigns a permanent URL to every project folder on your machine. Instead of hunting for which port your tool is on, you get:

```
http://my-tool.localhost:9999   ← always works, regardless of what port it actually runs on
```

No install. No daemon management. One Python file boots the whole thing.

[![Tests](https://github.com/YOUR_USERNAME/serve-local/actions/workflows/tests.yml/badge.svg)](https://github.com/YOUR_USERNAME/serve-local/actions/workflows/tests.yml)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)
![License MIT](https://img.shields.io/badge/license-MIT-green)
![Platform Windows · macOS · Linux](https://img.shields.io/badge/platform-Windows%20%C2%B7%20macOS%20%C2%B7%20Linux-lightgrey)

---

## What it does

| Without serve-local | With serve-local |
|---|---|
| `localhost:5173` one day, `:5174` the next | `http://my-app.localhost:9999` — always |
| Remember which port each tool uses | Zero memory overhead |
| Manually start each server | Wake-on-access: visiting the URL starts it |
| Dead tool = broken URL | Auto-restart on crash |

### Features

- **Stable subdomain routing** — `http://<tool-id>.localhost:9999` for every tool
- **Static and Node tools** — serve HTML files or proxy to any `node server.js`  
- **Wake on access** — visiting a tool URL starts it automatically
- **Auto-restart** — crashed servers come back up on their own
- **Live log capture** — per-tool stdout/stderr ring buffer, visible in the UI
- **WebSocket proxy** — Vite HMR and WS-based tools just work
- **Config hot-reload** — add a new root directory without restarting
- **Split-panel view** — preview tools inline without opening a new tab
- **Server-Sent Events** — the UI updates instantly, no polling
- **Env var injection** — tools declare what secrets they need; the UI collects them
- **HTTPS support** — self-signed cert for APIs that require a secure context
- **CLI** — `serve-local add`, `remove`, `install`
- **Zero required dependencies** — stdlib only for the core; optional extras unlock TLS and encryption

---

## Quick start

**Requirements:** Python 3.11+. No pip install needed for basic use.

```bash
# 1. Clone anywhere
git clone https://github.com/YOUR_USERNAME/serve-local.git
cd serve-local

# 2. Copy and edit the example config (optional — works without one)
cp serve-local.config.example.json serve-local.config.json
# edit serve-local.config.json to point at your project folders

# 3. Start
python server_launcher.py        # any platform
# — or on Windows —
start-serve-local.bat            # starts silently in the background
```

The launcher opens `http://localhost:9999` in your default browser.

---

## How it works

serve-local runs a single Python HTTP server on port 9999.

- **Subdomain routing**: `my-tool.localhost:9999` is recognized as tool `my-tool`
- **Path routing**: `localhost:9999/tool/my-tool/` also works as a stable URL
- **Internal ports**: each running tool gets a random internal port (`8001`, `8002`, …). That port is hidden from you — you always use the stable URL.
- **Proxy**: requests to the stable URL are transparently proxied to the internal port, including WebSocket upgrades.

```
Browser → http://my-tool.localhost:9999/
              ↓
         serve-local control server (port 9999)
              ↓  (subdomain detected, tool auto-started on first access)
         internal static server (port 8001, ephemeral)
              ↓
         your index.html
```

---

## Configuration

Copy `serve-local.config.example.json` to `serve-local.config.json` (this file is gitignored).

```json
{
  "roots": [
    {
      "label": "My Projects",
      "path": "~/projects",
      "max_depth": 2
    }
  ],
  "projects": [
    {
      "label": "Special App",
      "path": "~/Desktop/my-app"
    }
  ],
  "exclude": ["node_modules", "dist", ".git"],
  "tls": false,
  "install_dir": ""
}
```

| Field | Type | Description |
|-------|------|-------------|
| `roots` | array | Directories to scan for project folders |
| `roots[].path` | string | Path to scan (supports `~` and env vars) |
| `roots[].label` | string | Label shown in the UI |
| `roots[].max_depth` | int | How deep to scan for project folders (default: `1`) |
| `projects` | array | Explicitly registered projects (not scanned — always included) |
| `exclude` | array | Directory names to skip during scanning |
| `tls` | bool | Enable HTTPS on port 9443 (requires `pip install cryptography`) |
| `install_dir` | string | Where `serve-local install <url>` extracts tools (default: `~/.serve-local/tools`) |

**A project is any folder that contains at least one `.html` file, or a `tool-manifest.json`.**

The config file is watched for changes — add a new root and the registry updates within ~2 seconds, no restart needed.

---

## Tool manifests

Drop a `tool-manifest.json` in any project folder for richer metadata, stable identity, and advanced features. The file is optional — a folder with an HTML file works without one.

```json
{
  "manifest_version": 1,
  "id":           "my-tool",
  "display_name": "My Tool",
  "description":  "One-line description.",
  "version":      "1.0.0",
  "category":     "Utilities",
  "tags":         ["utility"],
  "pinned":       false,

  "entry_file":   "index.html",
  "default_route": "/index.html",
  "server_type":  "static",

  "auto_start_on_access": true,
  "auto_restart": true,
  "preferred_port": 3001,

  "launch_routes": [
    { "label": "Main",     "path": "/index.html" },
    { "label": "Settings", "path": "/settings.html" }
  ]
}
```

### Node tools

```json
{
  "server_type": "node",
  "command":     "node",
  "args":        ["server.js", "--port", "{{PORT}}"],
  "environment": {
    "PORT":         "{{PORT}}",
    "PROJECT_PATH": "{{PROJECT_PATH}}"
  }
}
```

`{{PORT}}` is replaced with the ephemeral port assigned by serve-local. `{{PROJECT_PATH}}` resolves to the tool folder.

### Environment variable prompts

Tools can declare required secrets. The UI collects them before the first start and stores them encrypted in `~/.serve-local/env-store.json`.

```json
{
  "env_prompt": [
    { "key": "OPENAI_API_KEY", "label": "OpenAI API Key", "secret": true },
    { "key": "BASE_URL",       "label": "API Base URL",   "secret": false }
  ]
}
```

Encryption requires `pip install cryptography`. Without it, values are stored plaintext.

### All manifest fields

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `manifest_version` | int | — | Format version. Use `1`. |
| `id` | string | folder name | Stable tool identity used in the subdomain URL |
| `display_name` | string | folder name | Human-readable name |
| `description` | string | `""` | One-line description |
| `version` | string | `""` | Shown in the registry |
| `category` | string | `"Uncategorized"` | Used for filtering |
| `tags` | array | `[]` | Searchable labels |
| `icon` | string | `""` | Short initials, reserved for future use |
| `pinned` | bool | `false` | Sorts ahead of unpinned tools |
| `entry_file` | string | auto-detected | Main HTML file for static tools |
| `default_route` | string | auto | Route opened on wake/access |
| `server_type` | string | `"static"` | `"static"` or `"node"` |
| `command` | string | `"node"` | Node: executable to run |
| `args` | array | `[]` | Node: command arguments (supports `{{PORT}}`, `{{PROJECT_PATH}}`) |
| `environment` | object | `{}` | Node: extra env vars (same token substitution) |
| `auto_start_on_access` | bool | `true` | Wake tool when its URL is visited |
| `auto_restart` | bool | `true` | Restart automatically after a crash |
| `preferred_port` | int | dynamic | Request a specific internal port (falls back if taken) |
| `launch_routes` | array | `[]` | Named alternate routes shown in the UI |
| `env_prompt` | array | `[]` | Secrets to collect before first start |
| `embedded` | bool | `false` | Hint: tool is designed for the split-panel iframe view |

---

## CLI

```bash
# Add a directory as a scanned root
python server_launcher.py add ~/my-projects --label "Work" --depth 2

# Add a single project explicitly
python server_launcher.py add ~/Desktop/my-app --project --label "My App"

# Remove a path from the config
python server_launcher.py remove ~/old-project

# Install a tool from a URL (expects a zip containing tool-manifest.json)
python server_launcher.py install https://example.com/my-tool.zip
```

---

## HTTPS (optional)

Enable HTTPS for tools that need `SharedArrayBuffer`, secure WebSockets, or other APIs that require a secure context:

```bash
pip install cryptography
```

Then set `"tls": true` in your config. On next start, serve-local generates a self-signed certificate at `~/.serve-local/localhost.pem` and starts an HTTPS server on port 9443.

You'll need to add the cert to your system/browser trust store once. Instructions are printed on first run.

---

## Optional dependencies

| Package | Needed for | Install |
|---------|-----------|---------|
| `cryptography` | HTTPS (TLS) + encrypted env var storage | `pip install cryptography` |
| `watchdog` | Filesystem watching (reserved for future use) | `pip install watchdog` |
| `pytest` | Running the test suite | `pip install pytest` |

All core functionality works with Python stdlib only.

---

## Running tests

```bash
pip install pytest
python -m pytest tests/ -v
```

The test suite covers config loading/hot-reload, project discovery, slug deconfliction, and process lifecycle — no mocking of the filesystem required.

---

## Project structure

```
serve-local/
├── server_launcher.py          # Entrypoint (thin — just wires modules together)
├── serve_local/
│   ├── config.py               # Config loading + mtime hot-reload watcher
│   ├── registry.py             # Project discovery, caching, slug/key helpers
│   ├── process_manager.py      # Start/stop/restart, log capture, auto-restart, state
│   ├── proxy.py                # HTTP proxy + WebSocket tunnel
│   ├── api_handler.py          # HTTP request handler (routing only)
│   ├── sse.py                  # Server-Sent Events broker
│   ├── tls.py                  # Self-signed cert generation + HTTPS server
│   ├── env_store.py            # Encrypted env var storage
│   ├── cli.py                  # CLI: add / remove / install
│   └── constants.py            # Shared constants
├── tests/
│   ├── test_config.py
│   ├── test_registry.py
│   └── test_process_manager.py
├── index.html                  # Launcher UI (single file, no build step)
├── serve-local.config.example.json
├── tool-manifest.example.json
├── start-serve-local.bat       # Windows: start silently in the background
├── MANIFEST.md                 # tool-manifest.json field reference
├── requirements.txt
└── LICENSE
```

---

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md).

---

## License

MIT — see [LICENSE](LICENSE).
