# Contributing to serve-local

Thanks for taking the time. serve-local is a small, focused tool — contributions that add scope without a clear benefit to most users will probably be declined, but bug fixes, platform compatibility improvements, and well-scoped features are very welcome.

## Ground rules

- **Open an issue first** for anything beyond a trivial fix. Alignment before code saves everyone time.
- **Keep it stdlib-first.** The core must run with zero pip installs. Optional dependencies (cryptography, watchdog) are allowed only for clearly optional features.
- **Tests required** for new logic. The test suite runs in ~0.5s; keep it that way.
- **No breaking changes to the config or manifest schema** without a migration path. Tools sitting on someone's disk shouldn't silently break.

## Getting started

```bash
git clone https://github.com/YOUR_USERNAME/serve-local.git
cd serve-local
pip install pytest
python -m pytest tests/ -v
```

All 47 tests should pass before you start making changes.

## Development workflow

1. Fork and create a branch: `git checkout -b my-feature`
2. Make your changes
3. Add or update tests — new logic without tests will not be merged
4. Run `python -m pytest tests/ -v` — must be green
5. Run a quick smoke test: `python server_launcher.py` and check the UI
6. Open a pull request against `main`

## Architecture notes

- **`server_launcher.py`** is intentionally thin — it only wires modules together. Don't add logic here.
- **`serve_local/registry.py`** has a 3-second cache. If you touch discovery logic, make sure `invalidate()` is called at the right times.
- **`serve_local/api_handler.py`** is routing only — it delegates all real work. HTTP-level concerns (headers, status codes) live here; business logic does not.
- **`serve_local/sse.py`** is the event bus. Anything that changes state should `broker.publish()` so the UI updates live.
- **`index.html`** is a single file with no build step. Keep it that way — no bundlers, no frameworks.

## What not to contribute

- Polling-based fallbacks for SSE (we push; the client reconnects on drop)
- Breaking the single-file launcher into a pip-installable package (that's a separate project)
- Framework dependencies in the frontend (vanilla JS only)
- Windows-only or Unix-only code without a cross-platform fallback

## Reporting bugs

Open a GitHub issue with:
- Python version and OS
- The contents of your `serve-local.config.json` (redact personal paths)
- The full traceback if there is one
- Steps to reproduce
