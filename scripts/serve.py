"""Foreground entrypoint for containers and service managers."""
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'qwen_workbench'))
import uvicorn

if __name__ == '__main__':
    uvicorn.run('app:app', host=os.environ.get('QWEN_HOST', '127.0.0.1'), port=18100)
