"""
serve-local v2 — thin entrypoint.

Wires together all modules and starts the HTTP (and optional HTTPS) server.
Also dispatches to the CLI if a subcommand is given as the first argument.
"""
from __future__ import annotations

import sys
import threading
import webbrowser
from http.server import ThreadingHTTPServer

from serve_local.config import ConfigWatcher
from serve_local.registry import Registry
from serve_local.process_manager import ProcessManager
from serve_local.api_handler import make_handler
from serve_local.constants import CONTROL_HOST, CONTROL_PORT, HTTPS_PORT
from serve_local.sse import broker


# ------------------------------------------------------------------ CLI gate


_CLI_SUBCOMMANDS = {"add", "remove", "install"}


def main() -> None:
    args = sys.argv[1:]
    if args and args[0] in _CLI_SUBCOMMANDS:
        from serve_local.cli import run_cli
        sys.exit(run_cli(args))
    run()


# ------------------------------------------------------------------ server


def run() -> None:
    # 1. Boot infrastructure.
    config_watcher = ConfigWatcher()
    config_watcher.start()

    registry = Registry(config_watcher)
    process_manager = ProcessManager(registry)

    # 2. Notify clients when config changes (registry cache is already
    #    invalidated by the Registry's own on_change hook).
    config_watcher.on_change(lambda _cfg: broker.publish("registry_changed"))

    # 3. Restore previously running servers.
    process_manager.restore_state()
    process_manager.start_watchdog()

    # 4. Build the request handler class.
    HandlerClass = make_handler(registry, process_manager)

    # 5. Start HTTP server.
    httpd = ThreadingHTTPServer((CONTROL_HOST, CONTROL_PORT), HandlerClass)
    httpd.daemon_threads = True

    http_url = f"http://localhost:{CONTROL_PORT}"
    print("\n====================================================")
    print("  SERVE-LOCAL v2")
    print(f"  Control Panel : {http_url}")
    print(f"  Stable tools  : http://<tool-id>.localhost:{CONTROL_PORT}")
    print("  Live updates  : SSE (no polling)")

    # 6. Optional HTTPS server.
    https_thread = None
    try:
        from serve_local.tls import ensure_cert, make_ssl_context
        config = config_watcher.config
        if config.tls:
            paths = ensure_cert()
            if paths:
                ctx = make_ssl_context(*paths)
                httpsd = ThreadingHTTPServer((CONTROL_HOST, HTTPS_PORT), HandlerClass)
                httpsd.daemon_threads = True
                httpsd.socket = ctx.wrap_socket(httpsd.socket, server_side=True)
                https_thread = threading.Thread(
                    target=httpsd.serve_forever,
                    name="serve-local-https",
                    daemon=True,
                )
                https_thread.start()
                print(f"  HTTPS         : https://localhost:{HTTPS_PORT}")
    except Exception as exc:
        print(f"  [TLS] Skipped: {exc}")

    print("====================================================\n")
    webbrowser.open(http_url)

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down …")
    finally:
        process_manager.save_state()
        process_manager.shutdown_all()
        config_watcher.stop()
        httpd.server_close()
        print("Done.")


if __name__ == "__main__":
    main()