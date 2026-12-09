#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
if [ ! -x .venv-s2and/bin/python ]; then
    uv venv --python 3.11 .venv-s2and
fi
uv pip install --python .venv-s2and/bin/python --index-url "${S2AND_INDEX_URL:-https://pypi.org/simple}" 's2and==0.51.2'
uv pip freeze --python .venv-s2and/bin/python > .venv-s2and/requirements.lock
.venv-s2and/bin/python -c 'from s2and.production_model import load_production_model; model=load_production_model(); print("Native model loaded; eps =", model.cluster_model.eps)'
.venv-s2and/bin/python scripts/setup_s2and_assets.py
