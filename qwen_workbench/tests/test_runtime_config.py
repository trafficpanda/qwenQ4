import os
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from runtime_config import load_environment


def test_local_configuration_is_data_and_existing_environment_has_priority(tmp_path,monkeypatch):
    monkeypatch.setenv('QWEN_THREADS','4')
    monkeypatch.delenv('QWEN_MODEL_Q4_PATH',raising=False)
    monkeypatch.delenv('UNRELATED_ENV_KEY',raising=False)
    path = tmp_path/'.env'
    path.write_text('# settings\nQWEN_THREADS=8\nQWEN_MODEL_Q4_PATH="/path with spaces/model.gguf"\nUNRELATED_ENV_KEY=not allowed\n')
    load_environment(path)
    assert os.environ['QWEN_THREADS']=='4'
    assert os.environ['QWEN_MODEL_Q4_PATH']=='/path with spaces/model.gguf'
    assert 'UNRELATED_ENV_KEY' not in os.environ
    load_environment(tmp_path/'missing.env')
