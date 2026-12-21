"""Read optional local .env settings without executing shell code."""
import os
from pathlib import Path


ALLOWED = {'LLAMA_SERVER_BIN', 'QWEN_MODEL_Q4_PATH', 'QWEN_MODEL_Q8_PATH',
           'QWEN_DEFAULT_MODEL', 'QWEN_GPU_LAYERS_Q4', 'QWEN_GPU_LAYERS_Q8',
           'QWEN_THREADS', 'QWEN_LAZY_MODE', 'QWEN_DATA_DIR', 'QWEN_MEMORY_REMOTE'}


def load_environment(path):
    path = Path(path)
    if not path.is_file():
        return
    for line in path.read_text(encoding='utf-8').splitlines():
        line = line.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        key, value = line.split('=', 1)
        key, value = key.strip(), value.strip()
        if key not in ALLOWED:
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
            value = value[1:-1]
        os.environ.setdefault(key, value)
