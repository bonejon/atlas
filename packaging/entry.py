"""Entry point for the standalone Atlas.app (built by packaging/build_app.sh).

Opened from Finder there's no terminal, so output goes to ~/.atlas/atlas.log, as with
the app make_app.py builds. Then it runs the graphical interface, as `python atlas.py --gui`.
"""
import os
import sys
from pathlib import Path

if getattr(sys, "frozen", False) and (sys.stdout is None or not sys.stdout.isatty()):
    log_dir = Path(os.getenv("ATLAS_HOME", Path.home() / ".atlas"))
    log_dir.mkdir(parents=True, exist_ok=True)
    log = open(log_dir / "atlas.log", "a", buffering=1, encoding="utf-8")  # noqa: SIM115
    sys.stdout = sys.stderr = log

import gui  # noqa: E402

gui.main()
