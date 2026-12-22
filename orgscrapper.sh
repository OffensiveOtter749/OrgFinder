#!/bin/sh
# OrgScrapper - macOS / Linux launcher for the source version.
# Run it with:  sh orgscrapper.sh
# The first start creates a private Python environment (.venv) and installs the dependencies;
# later starts open the app straight away.
set -e
cd "$(dirname "$0")"

PY=""
for candidate in python3 python; do
  if command -v "$candidate" >/dev/null 2>&1 &&
     "$candidate" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then
    PY="$candidate"
    break
  fi
done
if [ -z "$PY" ]; then
  echo "Python 3.10 or newer was not found."
  echo "Install it from https://www.python.org/downloads/ (macOS) or with your package manager (Linux),"
  echo "or download the ready-made OrgScrapper zip for your system, which needs no Python."
  exit 1
fi

if [ ! -x .venv/bin/python ]; then
  echo "First start: creating a private Python environment in .venv ..."
  if ! "$PY" -m venv .venv; then
    echo "Could not create the environment. On Debian/Ubuntu, install it first: sudo apt install python3-venv"
    rm -rf .venv
    exit 1
  fi
fi

# Install dependencies on the first start, and again only when requirements.txt changes.
if ! cmp -s requirements.txt .venv/requirements.installed; then
  echo "Installing dependencies. This takes a minute or two the first time ..."
  .venv/bin/python -m pip install --disable-pip-version-check --quiet -r requirements.txt
  cp requirements.txt .venv/requirements.installed
fi

exec .venv/bin/python app.py "$@"
