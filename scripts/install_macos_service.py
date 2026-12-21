"""Install the lightweight UI at login; model starts only on a user request."""
from pathlib import Path
import os
import plistlib
import shutil
import signal
import time
import json
import urllib.request
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / 'qwen_workbench'


def stop_owned_listener(port, marker):
    lsof = shutil.which('lsof')
    if not lsof:
        raise SystemExit('lsof is required to safely replace a manually started application.')
    result = subprocess.run([lsof, '-t', f'-iTCP:{port}', '-sTCP:LISTEN'], capture_output=True, text=True)
    for raw in set(result.stdout.split()):
        pid = int(raw)
        command = subprocess.check_output(['/bin/ps', '-ww', '-p', str(pid), '-o', 'command='], text=True).strip()
        if marker not in command:
            raise SystemExit(f'Port {port} is occupied by another application; it was not stopped.')
        try:
            os.kill(pid, signal.SIGTERM)
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                try:
                    os.kill(pid, 0)
                except ProcessLookupError:
                    break
                time.sleep(.2)
            else:
                raise SystemExit('The previous process did not stop; check the application logs.')
        except ProcessLookupError:
            pass


def main():
    if sys.platform != 'darwin':
        raise SystemExit('This installer requires macOS.')
    try:
        with urllib.request.urlopen('http://127.0.0.1:18100/api/diagnostics', timeout=5) as response:
            if json.load(response).get('active_runs'):
                raise SystemExit('Finish or stop active Qwen tasks before installing the service.')
    except OSError:
        pass
    agents = Path.home() / 'Library/LaunchAgents'
    agents.mkdir(parents=True, exist_ok=True)
    logs = BASE / 'data/logs'
    logs.mkdir(parents=True, exist_ok=True)
    python = str(BASE / '.venv/bin/python')
    domain = f'gui/{os.getuid()}'
    services = {
        'local.qwen.workbench': [python, '-m', 'uvicorn', 'app:app', '--host', '127.0.0.1', '--port', '18100', '--no-access-log'],
        'local.qwen.redirect': [python, str(BASE / 'legacy_redirect.py')],
    }
    for label in services:
        subprocess.run(['launchctl', 'bootout', domain + '/' + label], capture_output=True)
    stop_owned_listener(18100, python + ' -m uvicorn app:app')
    stop_owned_listener(18080, str(BASE / 'legacy_redirect.py'))
    for label, command in services.items():
        path = agents / (label + '.plist')
        with path.open('wb') as output:
            plistlib.dump({'Label': label, 'ProgramArguments': command, 'WorkingDirectory': str(BASE),
                          'RunAtLoad': True, 'KeepAlive': True, 'ThrottleInterval': 10,
                          'StandardOutPath': str(logs / (label + '.log')),
                          'StandardErrorPath': str(logs / (label + '.log'))}, output)
        subprocess.run(['launchctl', 'bootstrap', domain, str(path)], check=True)
    print('Qwen: http://127.0.0.1:18100 — automatic UI at login, model on demand.')


if __name__ == '__main__':
    main()
