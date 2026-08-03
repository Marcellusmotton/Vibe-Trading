#!/bin/bash
set -euo pipefail

if [ "${CLAUDE_CODE_REMOTE:-}" != "true" ]; then
  exit 0
fi

cd "$CLAUDE_PROJECT_DIR"

# Isolate from the system Python's apt-managed packages (broken RECORD files,
# ABI-mismatched cryptography/PyJWT) by installing into a dedicated venv.
if [ ! -d .venv ]; then
  python3 -m venv .venv
fi
source .venv/bin/activate

# Debian's distutils patch (adds install_layout) conflicts with setuptools'
# vendored distutils fork, breaking legacy setup.py builds (e.g. jsonpath).
export SETUPTOOLS_USE_DISTUTILS=stdlib

pip install -e ".[dev]"
echo "export PATH=\"$CLAUDE_PROJECT_DIR/.venv/bin:\$PATH\"" >> "$CLAUDE_ENV_FILE"

cd frontend
npm install
