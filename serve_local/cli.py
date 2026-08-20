"""
CLI entry-points for serve-local: add, remove, install.
"""
from __future__ import annotations

import json
import sys
import zipfile
import io
from pathlib import Path

from .constants import CONFIG_PATH, SERVE_LOCAL_HOME
from .config import load_config, save_config


def run_cli(args: list[str]) -> int:
    """
    Dispatch to a subcommand. Returns an exit code.

    Subcommands:
      add <path> [--label LABEL] [--max-depth N]  — add a root or explicit project
      remove <path>                                — remove from config
      install <url>                                — download + register a tool
    """
    if not args:
        _print_usage()
        return 0

    sub = args[0]
    rest = args[1:]

    if sub == "add":
        return _cmd_add(rest)
    if sub == "remove":
        return _cmd_remove(rest)
    if sub == "install":
        return _cmd_install(rest)

    print(f"Unknown subcommand: {sub}", file=sys.stderr)
    _print_usage()
    return 1


def _print_usage() -> None:
    print(
        "serve-local CLI\n"
        "\n"
        "Usage:\n"
        "  python server_launcher.py add <path> [--label LABEL] [--depth N] [--project]\n"
        "  python server_launcher.py remove <path>\n"
        "  python server_launcher.py install <url>\n",
        file=sys.stderr,
    )


# ------------------------------------------------------------------ add


def _cmd_add(args: list[str]) -> int:
    import argparse
    parser = argparse.ArgumentParser(prog="serve-local add")
    parser.add_argument("path", help="Directory path to add")
    parser.add_argument("--label", default="", help="Display label")
    parser.add_argument("--depth", type=int, default=2, help="Max scan depth (roots only)")
    parser.add_argument("--project", action="store_true", help="Add as explicit project (not a root)")
    parsed = parser.parse_args(args)

    path_str = str(Path(parsed.path).resolve())
    raw = _load_raw_config()

    if parsed.project:
        projects: list = raw.setdefault("projects", [])
        # Deduplicate.
        for entry in projects:
            if isinstance(entry, dict) and _norm(entry.get("path", "")) == _norm(path_str):
                print(f"Already registered as a project: {path_str}")
                return 0
            if isinstance(entry, str) and _norm(entry) == _norm(path_str):
                print(f"Already registered as a project: {path_str}")
                return 0
        entry_dict: dict = {"path": path_str}
        if parsed.label:
            entry_dict["label"] = parsed.label
        projects.append(entry_dict)
        print(f"Added project: {path_str}")
    else:
        roots: list = raw.setdefault("roots", [])
        for entry in roots:
            if isinstance(entry, dict) and _norm(entry.get("path", "")) == _norm(path_str):
                print(f"Already registered as a root: {path_str}")
                return 0
        entry_dict = {"path": path_str, "max_depth": parsed.depth}
        if parsed.label:
            entry_dict["label"] = parsed.label
        roots.append(entry_dict)
        print(f"Added root: {path_str} (depth={parsed.depth})")

    save_config(CONFIG_PATH, raw)
    return 0


# ------------------------------------------------------------------ remove


def _cmd_remove(args: list[str]) -> int:
    if not args:
        print("remove: path required", file=sys.stderr)
        return 1

    path_str = str(Path(args[0]).resolve())
    raw = _load_raw_config()
    removed = False

    for key in ("roots", "projects"):
        entries: list = raw.get(key, [])
        new_entries = []
        for entry in entries:
            if isinstance(entry, dict):
                if _norm(entry.get("path", "")) == _norm(path_str):
                    removed = True
                    continue
            elif isinstance(entry, str):
                if _norm(entry) == _norm(path_str):
                    removed = True
                    continue
            new_entries.append(entry)
        raw[key] = new_entries

    if not removed:
        print(f"Path not found in config: {path_str}", file=sys.stderr)
        return 1

    save_config(CONFIG_PATH, raw)
    print(f"Removed: {path_str}")
    return 0


# ------------------------------------------------------------------ install


def _cmd_install(args: list[str]) -> int:
    if not args:
        print("install: URL required", file=sys.stderr)
        return 1

    url = args[0]
    raw_cfg = _load_raw_config()
    install_dir_str = raw_cfg.get("install_dir", "")
    install_dir = Path(install_dir_str).expanduser() if install_dir_str else (SERVE_LOCAL_HOME / "tools")
    install_dir.mkdir(parents=True, exist_ok=True)

    print(f"Downloading {url} …")
    try:
        import urllib.request
        with urllib.request.urlopen(url, timeout=30) as resp:
            data = resp.read()
    except Exception as exc:
        print(f"Download failed: {exc}", file=sys.stderr)
        return 1

    # Expect a zip archive.
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        print("Expected a zip archive.", file=sys.stderr)
        return 1

    # Validate: must contain tool-manifest.json somewhere reasonable.
    names = zf.namelist()
    manifest_files = [n for n in names if n.endswith("tool-manifest.json")]
    if not manifest_files:
        print("Archive does not contain a tool-manifest.json — aborting.", file=sys.stderr)
        return 1

    # Use the shallowest manifest to determine the tool root.
    root_manifest = sorted(manifest_files, key=lambda n: n.count("/"))[0]
    tool_root_prefix = root_manifest[: -len("tool-manifest.json")]

    # Extract to install_dir / tool_name.
    try:
        manifest_data = json.loads(zf.read(root_manifest))
        tool_id = str(manifest_data.get("id") or "").strip() or "tool"
    except Exception:
        tool_id = "tool"

    dest = install_dir / tool_id
    if dest.exists():
        import shutil
        shutil.rmtree(dest)

    for member in zf.infolist():
        if not member.filename.startswith(tool_root_prefix):
            continue
        rel = member.filename[len(tool_root_prefix):]
        if not rel:
            continue
        target = dest / rel
        if member.is_dir():
            target.mkdir(parents=True, exist_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(zf.read(member))

    # Register in config.
    projects: list = raw_cfg.setdefault("projects", [])
    dest_str = str(dest.resolve())
    already = any(
        (isinstance(e, dict) and _norm(e.get("path", "")) == _norm(dest_str))
        or (isinstance(e, str) and _norm(e) == _norm(dest_str))
        for e in projects
    )
    if not already:
        projects.append({"path": dest_str, "label": str(manifest_data.get("display_name") or tool_id)})

    save_config(CONFIG_PATH, raw_cfg)
    print(f"Installed '{tool_id}' → {dest}")
    return 0


# ------------------------------------------------------------------ helpers


def _load_raw_config() -> dict:
    if not CONFIG_PATH.exists():
        return {"roots": [], "projects": [], "exclude": []}
    try:
        with CONFIG_PATH.open("r", encoding="utf-8") as fh:
            raw = json.load(fh)
        return raw if isinstance(raw, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _norm(path: str) -> str:
    import os
    return os.path.normcase(os.path.abspath(str(path)))
