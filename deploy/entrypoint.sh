#!/bin/sh
set -eu
if [ "${QWEN_AUTO_DOWNLOAD:-1}" = "1" ]; then
  /opt/venv/bin/python scripts/download_model.py --model "${QWEN_DOWNLOAD_MODEL:-q4}"
fi
exec /opt/venv/bin/python scripts/serve.py
