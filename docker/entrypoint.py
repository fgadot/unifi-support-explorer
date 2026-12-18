#!/usr/bin/env python3
"""Container entrypoint: run the newest copy of the app.

The image ships one version in /opt/usx/app. The built-in updater installs newer releases into the cache
volume (/cache/app/current), so they survive container restarts. Whichever is newer runs; pulling a newer image
therefore still wins over an older copy left in the volume.
"""
import os
import re
import sys

IMAGE_APP = os.environ.get('USX_IMAGE_APP', '/opt/usx/app')
ROOT = os.environ.setdefault('USX_INSTALL_ROOT', '/cache/app')


def version(app_dir):
    try:
        with open(os.path.join(app_dir, 'usx', '__init__.py')) as fh:
            m = re.search(r"__version__\s*=\s*'(\d+)\.(\d+)\.(\d+)", fh.read())
        return tuple(int(x) for x in m.groups()) if m else None
    except OSError:
        return None


installed = os.path.join(ROOT, 'current')
app = IMAGE_APP
if version(installed) and version(installed) > (version(IMAGE_APP) or (0, 0, 0)):
    app = os.path.realpath(installed)

os.environ['PYTHONPATH'] = app                                # also seen by the parser worker processes
os.environ['USX_LAUNCHER'] = os.path.abspath(__file__)      # the updater restarts through this script
boot = 'import sys; sys.path.insert(0, sys.argv.pop(1)); from usx.__main__ import main; sys.exit(main())'
os.execv(sys.executable, [sys.executable, '-c', boot, app] + (sys.argv[1:] or ['serve']))
