"""Install the workbench, pinned llama.cpp and the chosen model on macOS/Linux."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys

from download_model import download

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'qwen_workbench'))
from runtime_config import load_environment
load_environment(ROOT / '.env')
REVISION = 'a0292428f74eb01d5b2c8a79ef032afdbd43a4e0'


def run(*command, **kwargs):
    subprocess.run([str(x) for x in command], check=True, **kwargs)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--model', choices=['q4', 'q8'], default='q4')
    parser.add_argument('--cuda', action='store_true', help='Build with installed NVIDIA CUDA toolkit')
    parser.add_argument('--skip-model', action='store_true')
    parser.add_argument('--skip-engine', action='store_true')
    parser.add_argument('--no-start', action='store_true')
    args = parser.parse_args()
    if sys.version_info < (3, 11):
        raise SystemExit('Python 3.11+ is required')
    venv = ROOT / 'qwen_workbench/.venv'
    python = venv / 'bin/python'
    if not python.exists():
        run(sys.executable, '-m', 'venv', venv)
    run(python, '-m', 'pip', 'install', '-r', ROOT / 'qwen_workbench/requirements.lock')
    if not Path('/Applications/Google Chrome.app/Contents/MacOS/Google Chrome').exists():
        command = [python, '-m', 'playwright', 'install']
        if sys.platform.startswith('linux') and os.geteuid() == 0:
            command.append('--with-deps')
        run(*command, 'chromium')
    source = ROOT / 'tools/llama.cpp'
    binary = Path(os.environ.get('LLAMA_SERVER_BIN', str(source / 'build/bin/llama-server')))
    legacy = ROOT / 'tools/llama-b13030/llama-b13030/llama-server'
    if not args.skip_engine and not binary.exists() and not legacy.exists():
        if not shutil.which('cmake') or not shutil.which('git'):
            raise SystemExit('Install git, cmake and a C++ compiler, then rerun. See README.md')
        if not source.exists():
            run('git', 'clone', '--depth=1', '--branch', 'b13030', 'https://github.com/ggml-org/llama.cpp.git', source)
        revision = subprocess.check_output(['git', '-C', str(source), 'rev-parse', 'HEAD'], text=True).strip()
        if revision != REVISION:
            raise SystemExit('Unexpected llama.cpp revision; existing source was not modified')
        command = ['cmake', '-S', source, '-B', source / 'build', '-DCMAKE_BUILD_TYPE=Release', '-DLLAMA_CURL=OFF']
        if args.cuda:
            command.append('-DGGML_CUDA=ON')
        run(*command)
        run('cmake', '--build', source / 'build', '--config', 'Release', '--target', 'llama-server', '-j', str(min(8, os.cpu_count() or 2)))
    if not args.skip_model:
        download(args.model)
    if not args.no_start:
        os.environ['QWEN_DEFAULT_MODEL'] = 'qwen4-' + args.model
        run(python, ROOT / 'qwen_workbench/launch.py', '--no-open')
        print('Ready: http://127.0.0.1:18100')


if __name__ == '__main__':
    main()
