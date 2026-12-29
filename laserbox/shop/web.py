"""All shop routes in one table. Each tool keeps its own ROUTES in laserbox/shop/web_NAME.py.

Adding a tool needs no change here. A tool that cannot be loaded is reported and left out,
so the others keep working.
"""
from __future__ import annotations

from importlib import import_module
from pathlib import Path
import re
import sys


def load(folder=Path(__file__).parent, package=__package__):
    routes, broken = {}, {}
    for path in sorted(folder.glob("web_*.py")):
        name = path.stem
        if not re.fullmatch(r"web_[a-z0-9_]{1,40}", name):
            continue
        try:
            found = import_module(f"{package}.{name}").ROUTES
            clash = sorted(set(found) & set(routes))
            if clash:
                raise ValueError("route already used by another tool: " + ", ".join(clash))
            routes.update(found)
        except Exception as exc:  # Any fault in one tool must stay in that tool.
            broken[name] = f"{type(exc).__name__}: {exc}"
            print(f"Shop tool {name} was left out. {broken[name]}", file=sys.stderr)
    return routes, broken


ROUTES, BROKEN = load()
