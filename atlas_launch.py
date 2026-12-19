"""
Started by Atlas.app (see make_app.py). Adds your virtual environment's packages,
then runs the graphical interface exactly as `python jarvis.py --gui` would.
"""

import os
import runpy
import site
import sys

HERE = os.path.dirname(os.path.abspath(__file__))

for d in os.environ.get("ATLAS_SITE_PACKAGES", "").split(os.pathsep):
    if d and os.path.isdir(d):
        site.addsitedir(d)          # also processes .pth files, unlike PYTHONPATH
sys.path.insert(0, HERE)
os.chdir(HERE)
sys.argv = [os.path.join(HERE, "gui.py")]
runpy.run_path(sys.argv[0], run_name="__main__")
