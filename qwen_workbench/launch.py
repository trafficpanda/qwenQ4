"""Start the local application independently of the chat/Terminal session."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import time
import urllib.request

BASE = Path(__file__).resolve().parent
from runtime_config import load_environment
load_environment(BASE.parent / '.env')
URL = 'http://127.0.0.1:18100'


def request(path, body=None):
    req = urllib.request.Request(URL + path, data=json.dumps(body).encode() if body is not None else None,
                                 headers={'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=5) as response:
        return json.load(response)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--no-open', action='store_true')
    parser.add_argument('--no-model', action='store_true', help='Compatibility: model loading is lazy by default')
    parser.add_argument('--load-model', action='store_true', help='Preload the selected model')
    args = parser.parse_args()
    python = BASE / '.venv/bin/python'
    if not python.exists():
        import shutil
        seed = BASE.parent / '.venv/bin/python'
        candidate = str(seed) if seed.exists() else (sys.executable if sys.version_info >= (3, 11) else next((shutil.which(name) for name in ('python3.14', 'python3.13', 'python3.12', 'python3.11') if shutil.which(name)), None))
        if not candidate:
            raise RuntimeError('Install Python 3.11+ and run scripts/bootstrap.py. See README.md')
        subprocess.run([candidate, '-m', 'venv', str(BASE / '.venv')], check=True)
        subprocess.run([str(python), '-m', 'pip', 'install', '-r', str(BASE / 'requirements.lock')], check=True)
    try:
        state = request('/api/state')
    except Exception:
        logs = BASE / 'data/logs'
        logs.mkdir(parents=True, exist_ok=True)
        with (logs / 'web.log').open('a') as log:
            process = subprocess.Popen([str(python), '-m', 'uvicorn', 'app:app', '--host', '127.0.0.1', '--port', '18100'],
                cwd=BASE, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        (BASE / 'data/web.pid').write_text(str(process.pid))
        for _ in range(60):
            try:
                state = request('/api/state')
                break
            except Exception:
                if process.poll() is not None:
                    raise RuntimeError('Оболочка не запустилась. Откройте data/logs/web.log')
                time.sleep(.5)
        else:
            raise RuntimeError('Приложение не ответило за 30 секунд. Проверьте data/logs/web.log')
    if args.load_model and not args.no_model and state['engine']['phase'] in ('offline', 'error'):
        request('/api/models/select', {'model': state['settings']['model'], 'context': state['settings']['context']})
    try:
        with urllib.request.urlopen('http://127.0.0.1:18080/redirect-status', timeout=2) as response:
            redirect_running = json.load(response).get('application') == 'qwen-workbench-redirect'
    except Exception:
        redirect_running = False
    if not redirect_running:
        with (BASE / 'data/logs/legacy-redirect.log').open('a') as log:
            redirect = subprocess.Popen([str(python), str(BASE / 'legacy_redirect.py')], cwd=BASE,
                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        (BASE / 'data/legacy-redirect.pid').write_text(str(redirect.pid))
    print('Qwen Workbench: ' + URL)
    print('Процессы работают независимо от этого окна. Журналы: ' + str(BASE / 'data/logs'))
    if not args.no_open:
        import webbrowser
        webbrowser.open(URL)


if __name__ == '__main__':
    main()
