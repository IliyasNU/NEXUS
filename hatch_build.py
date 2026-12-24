"""Puts the built dashboard into the package, so that whoever installs it needs no Node.js."""

import os
from pathlib import Path

from hatchling.builders.hooks.plugin.interface import BuildHookInterface


class Dashboard(BuildHookInterface):
    def initialize(self, version, build_data):
        built = Path(self.root, "web", "out")
        if version == "editable":
            return  # there it is found next to the source code
        if (built / "index.html").exists():
            build_data["force_include"][str(built)] = "nexus/static"
        elif os.environ.get("NEXUS_RELEASE"):
            raise SystemExit("The dashboard is missing. Run: cd web && npm ci && npm run build")
