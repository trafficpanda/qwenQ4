"""Resumable download of the exact GGUF revisions tested by this workbench."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import time
import urllib.request

ROOT = Path(__file__).resolve().parents[1]


def digest(path):
    value = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(8 * 1024 * 1024), b''):
            value.update(chunk)
    return value.hexdigest()


def download(model='q4', verify=False):
    manifest = json.loads((ROOT / 'deploy/models.manifest.json').read_text())
    spec = manifest['models'][model]
    folder = ROOT / 'models' / spec['folder']
    folder.mkdir(parents=True, exist_ok=True)
    verified = folder / 'verified.json'
    if verified.exists() and not verify and all((folder / f['rfilename']).is_file() and (folder / f['rfilename']).stat().st_size == f['size'] for f in spec['files']):
        print(f'{model}: verified model already present', flush=True)
        return
    for file in spec['files']:
        destination = folder / file['rfilename']
        partial = destination.with_suffix('.gguf.part')
        if not destination.exists():
            offset = partial.stat().st_size if partial.exists() else 0
            if shutil.disk_usage(folder).free < file['size'] - offset:
                raise RuntimeError(f'Not enough free disk space for {file["rfilename"]}')
            url = f'https://huggingface.co/{manifest["repository"]}/resolve/{spec["revision"]}/{file["rfilename"]}'
            for attempt in range(6):
                try:
                    offset = partial.stat().st_size if partial.exists() else 0
                    request = urllib.request.Request(url, headers={'Range': f'bytes={offset}-'} if offset else {})
                    if offset < file['size']:
                        with urllib.request.urlopen(request, timeout=120) as response:
                            resume = offset > 0 and response.status == 206
                            if resume and not response.headers.get('Content-Range', '').startswith(f'bytes {offset}-'):
                                raise RuntimeError('Unexpected server range; partial file preserved')
                            if not resume:
                                offset = 0
                            last = 0
                            with partial.open('ab' if resume else 'wb') as output:
                                for chunk in iter(lambda: response.read(4 * 1024 * 1024), b''):
                                    output.write(chunk); offset += len(chunk)
                                    if time.monotonic() - last > 1:
                                        print(f'{model}: {file["rfilename"]}: {offset / file["size"]:.1%} ({offset:,}/{file["size"]:,} bytes)', flush=True)
                                        last = time.monotonic()
                    if partial.stat().st_size != file['size']:
                        raise RuntimeError('Download incomplete; resume available')
                    print('Verifying SHA256…', flush=True)
                    if digest(partial) != file['lfs']['sha256']:
                        raise RuntimeError('SHA256 mismatch; .part file retained for inspection')
                    partial.replace(destination)
                    break
                except (OSError, RuntimeError) as error:
                    if attempt == 5:
                        raise
                    print(f'Download interrupted: {error}; resuming in 3 seconds', flush=True)
                    time.sleep(3)
        if destination.stat().st_size != file['size'] or digest(destination) != file['lfs']['sha256']:
            raise RuntimeError(f'Checksum mismatch: {destination}. Existing file was not overwritten.')
    temporary = verified.with_suffix('.tmp')
    temporary.write_text(json.dumps({'revision': spec['revision'], 'files': spec['files']}, indent=2))
    temporary.replace(verified)
    print(f'{model}: ready in {folder}', flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--model', choices=['q4', 'q8'], default='q4')
    parser.add_argument('--verify', action='store_true')
    args = parser.parse_args()
    download(args.model, args.verify)
