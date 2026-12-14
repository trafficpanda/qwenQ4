"""Install the lightweight UI at login; model starts only on a user request."""
from pathlib import Path
import os
import plistlib
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / 'qwen_workbench'


def main():
    if sys.platform != 'darwin':
        raise SystemExit('This installer requires macOS.')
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
    for label, command in services.items():
        path = agents / (label + '.plist')
        subprocess.run(['launchctl', 'bootout', domain + '/' + label], capture_output=True)
        with path.open('wb') as output:
            plistlib.dump({'Label': label, 'ProgramArguments': command, 'WorkingDirectory': str(BASE),
                          'RunAtLoad': True, 'KeepAlive': True, 'ThrottleInterval': 10,
                          'StandardOutPath': str(logs / (label + '.log')),
                          'StandardErrorPath': str(logs / (label + '.log'))}, output)
        subprocess.run(['launchctl', 'bootstrap', domain, str(path)], check=True)
    print('Qwen: http://127.0.0.1:18100 — automatic UI at login, model on demand.')


if __name__ == '__main__':
    main()
