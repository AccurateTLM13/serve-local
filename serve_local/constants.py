"""Shared constants for serve-local."""
from pathlib import Path

# The root directory of the serve-local installation (contains server_launcher.py)
SERVE_LOCAL_DIR: Path = Path(__file__).parent.parent.resolve()

CONTROL_HOST = "127.0.0.1"
CONTROL_PORT = 9999
HTTPS_PORT = 9443
BASE_PROJECT_PORT = 8001

CONFIG_PATH: Path = SERVE_LOCAL_DIR / "serve-local.config.json"
STATE_PATH: Path = SERVE_LOCAL_DIR / "serve-local.state.json"

# Per-user data dir: ~/.serve-local/
SERVE_LOCAL_HOME: Path = Path.home() / ".serve-local"

HOP_BY_HOP_HEADERS = frozenset({
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
})
