import hashlib
import importlib.util
import io
import json
from pathlib import Path


def test_model_downloader_resumes_and_checks_hash(tmp_path, monkeypatch):
    path = Path(__file__).resolve().parents[2] / 'scripts/download_model.py'
    spec = importlib.util.spec_from_file_location('setup_download_test', path)
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    monkeypatch.setattr(module, 'ROOT', tmp_path)
    body = b'GGUF resumable fixture bytes'
    model = {'folder':'Qwen4-Q4_K_M', 'revision':'abc', 'files':[{'rfilename':'model.gguf','size':len(body),'lfs':{'sha256':hashlib.sha256(body).hexdigest()}}]}
    (tmp_path/'deploy').mkdir(); (tmp_path/'models/Qwen4-Q4_K_M').mkdir(parents=True)
    (tmp_path/'deploy/models.manifest.json').write_text(json.dumps({'repository':'fixture/test','models':{'q4':model}}))
    (tmp_path/'models/Qwen4-Q4_K_M/model.gguf.part').write_bytes(body[:7])
    class Response(io.BytesIO):
        status = 206
        headers = {'Content-Range':f'bytes 7-{len(body)-1}/{len(body)}'}
    def fetch(request, timeout):
        assert request.get_header('Range') == 'bytes=7-'
        return Response(body[7:])
    monkeypatch.setattr(module.urllib.request, 'urlopen', fetch)
    module.download('q4')
    assert (tmp_path/'models/Qwen4-Q4_K_M/model.gguf').read_bytes() == body
    assert (tmp_path/'models/Qwen4-Q4_K_M/verified.json').is_file()
    module.download('q4')  # Trusted completed manifest; no second network request.


def test_service_installer_stops_only_its_own_listener(monkeypatch):
    from types import SimpleNamespace
    path = Path(__file__).resolve().parents[2] / 'scripts/install_macos_service.py'
    spec = importlib.util.spec_from_file_location('setup_service_test', path)
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    marker = '/project/.venv/bin/python -m uvicorn app:app'
    monkeypatch.setattr(module.shutil,'which',lambda name:'/usr/sbin/lsof')
    monkeypatch.setattr(module.subprocess,'run',lambda *args,**kwargs:SimpleNamespace(stdout='42\n'))
    monkeypatch.setattr(module.subprocess,'check_output',lambda *args,**kwargs:marker+' --port 18100')
    calls = []
    def kill(pid,signal):
        if signal == 0:
            raise ProcessLookupError()
        calls.append((pid,signal))
    monkeypatch.setattr(module.os,'kill',kill)
    module.stop_owned_listener(18100,marker)
    assert calls == [(42,module.signal.SIGTERM)]
    monkeypatch.setattr(module.subprocess,'check_output',lambda *args,**kwargs:'/some/other/server')
    import pytest
    with pytest.raises(SystemExit,match='another application'):
        module.stop_owned_listener(18100,marker)
    assert len(calls) == 1
