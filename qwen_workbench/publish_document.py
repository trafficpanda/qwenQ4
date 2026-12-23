"""Transfer an already prepared file without embedding its body in shell JSON."""
import ast
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import uuid


def publish(source, destination):
    source, destination = Path(source).resolve(), Path(destination).expanduser().resolve()
    if not source.is_file() or not destination.parent.is_dir():
        raise ValueError('Prepared file and existing destination directory are required.')
    if source == destination or (destination.exists() and not destination.is_file()):
        raise ValueError('Destination must be a different file.')
    original = (destination.stat().st_mtime_ns, destination.stat().st_size) if destination.exists() else None
    content = source.read_bytes()
    if destination.suffix.lower() == '.py':
        ast.parse(content, filename=destination.name)
    backup = None
    if destination.exists():
        backup = source.with_name(destination.name + '.qwen-backup-' + uuid.uuid4().hex)
        shutil.copy2(destination, backup)
    descriptor, name = tempfile.mkstemp(prefix='.qwen-', dir=destination.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, 'wb') as output:
            output.write(content)
            output.flush()
            os.fsync(output.fileno())
        if destination.exists():
            shutil.copymode(destination, temporary)
        current = (destination.stat().st_mtime_ns, destination.stat().st_size) if destination.exists() else None
        if current != original:
            raise ValueError('Destination changed during transfer; not overwritten.')
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)
    return {'saved': str(destination), 'bytes': len(content), 'backup': str(backup) if backup else None}


if __name__ == '__main__':
    try:
        if len(sys.argv) != 3:
            raise ValueError('Usage: publish_document.py PREPARED_FILE DESTINATION')
        print(json.dumps(publish(*sys.argv[1:]), ensure_ascii=False))
    except Exception as error:
        print(json.dumps({'error': str(error)}, ensure_ascii=False))
        sys.exit(1)
