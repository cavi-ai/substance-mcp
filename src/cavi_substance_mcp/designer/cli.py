"""Install or remove the Designer live plugin."""

import argparse
import json
from pathlib import Path

from .plugin import default_plugin_dir, plugin_source

PLUGIN_NAME = "cavi_designer_bridge.py"


def install(directory=None) -> dict:
    folder = Path(directory).expanduser() if directory else default_plugin_dir()
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / PLUGIN_NAME
    package_root = Path(__file__).resolve().parents[2]
    path.write_text(plugin_source(package_root), encoding="utf-8")
    return {"installed": True, "path": str(path)}


def uninstall(directory=None) -> dict:
    folder = Path(directory).expanduser() if directory else default_plugin_dir()
    path = folder / PLUGIN_NAME
    if path.is_file():
        path.unlink()
    return {"installed": False, "path": str(path)}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="cavi-substance-designer-mcp")
    commands = parser.add_subparsers(dest="command", required=True)
    plugin = commands.add_parser("plugin", help="Install or remove the live Designer plugin")
    plugin.add_argument("action", choices=("install", "uninstall", "status"))
    plugin.add_argument("--dir")
    args = parser.parse_args(argv)
    folder = Path(args.dir).expanduser() if args.dir else default_plugin_dir()
    path = folder / PLUGIN_NAME
    if args.action == "install":
        result = install(args.dir)
    elif args.action == "uninstall":
        result = uninstall(args.dir)
    else:
        result = {"installed": path.is_file(), "path": str(path)}
    print(json.dumps(result))
    return 0
