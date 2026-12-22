@echo off
rem UniFi Support Explorer launcher for Windows (from a clone of the repository)
rem   usx-run.cmd C:\Users\me\Downloads\support-XXXX-1234567890123.tgz
rem Needs Python 3.10+ (python.org) and, once:  python -m pip install tzdata
set "USX_DIR=%~dp0"
set "USX_LAUNCHER="
python -c "import sys; sys.path.insert(0, sys.argv.pop(1)); from usx.__main__ import main; sys.exit(main())" "%USX_DIR%." %*
