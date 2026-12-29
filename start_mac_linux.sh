#!/bin/sh
# UK Flood Sandbox, with its log shown in this terminal. On a Mac you can also double-click "UK Flood Sandbox".
# The launcher finds a Python 3.10 to 3.13 for the app, sets it up on the first start and opens the loading page.
cd "$(dirname "$0")" || exit 1
PY=""
for v in 3.13 3.12 3.11 3.10 3; do
  if command -v "python$v" >/dev/null 2>&1; then PY="python$v"; break; fi
done
if [ -z "$PY" ]; then
  echo "No Python 3 found. UK Flood Sandbox needs Python 3.10 to 3.13."
  echo "Install Python 3.13 (python.org, or Homebrew: brew install python@3.13) and run this again."
  exit 1
fi
# A Mac marks downloaded files; clearing the mark lets the app above open from this folder without warnings.
if [ "$(uname)" = "Darwin" ] && [ -d "UK Flood Sandbox.app" ]; then
  xattr -dr com.apple.quarantine "UK Flood Sandbox.app" 2>/dev/null
fi
exec "$PY" launcher.py --console
