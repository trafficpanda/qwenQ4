"""Opt-in integration test using the real installed models. Switches GPU weights."""
import json
from pathlib import Path
import sys
import time

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from storage import DATA, Store

client = httpx.Client(base_url='http://127.0.0.1:18100', timeout=20, trust_env=False)
report = []
if '--resume' in sys.argv and (DATA / 'live-models-partial.json').exists():
    report = json.loads((DATA / 'live-models-partial.json').read_text())


def get(path):
    response = client.get(path); response.raise_for_status(); return response.json()


def post(path, body=None):
    response = client.post(path, json=body or {}); response.raise_for_status(); return response.json()


def wait_run(run_id, timeout=600):
    start = time.monotonic(); seq = 0
    while time.monotonic() - start < timeout:
        value = get(f'/api/runs/{run_id}/events?after={seq}')
        for event in value['events']:
            seq = event['seq']
            if event['type'] in ('status', 'compacted', 'error', 'tool_start', 'tool_result'):
                print(event['type'], json.dumps(event['data'], ensure_ascii=False)[:350], flush=True)
        if value['run']['status'] not in ('running', 'queued'):
            if value['run']['status'] != 'complete':
                raise RuntimeError(value['run'])
            return value['run'], round(time.monotonic() - start, 2)
        time.sleep(1)
    raise TimeoutError('Run test deadline exceeded')


def switch(identifier, context=32768):
    started = time.monotonic()
    post('/api/models/select', {'model': identifier, 'context': context})
    last = None
    for _ in range(450):
        state = get('/api/state')['engine']
        if state['phase'] != last:
            print('MODEL', identifier, state['phase'], flush=True); last = state['phase']
        if state['phase'] == 'error':
            raise RuntimeError(state)
        if state['phase'] == 'ready' and state['model'] == identifier and state['context'] == context:
            report.append({'test': 'model_switch', 'model': identifier, 'context': context, 'seconds': round(time.monotonic() - started, 2)})
            return
        time.sleep(1)
    raise TimeoutError('Model switching timed out')


def main():
    if not any(item['test'] == 'automatic_compaction' for item in report):
        check_compaction()

    switch('qwen4-q8')
    started = time.monotonic()
    response = httpx.post('http://127.0.0.1:18081/v1/chat/completions', timeout=240, json={
        'messages': [{'role': 'user', 'content': '2+2? Answer only the number.'}], 'max_tokens': 8,
        'temperature': 0, 'stream': False, 'chat_template_kwargs': {'enable_thinking': False, 'reasoning_effort': 'off'}})
    response.raise_for_status()
    answer = response.json()['choices'][0]['message']['content']
    assert '4' in answer
    report.append({'test': 'q8_real_response', 'seconds': round(time.monotonic() - started, 2), 'answer': answer})
    print('PASS Q8 real response', flush=True)
    switch('qwen4-q4')
    (DATA / 'live-models-check.json').write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print('PASS all models; Q4 restored as the active default', flush=True)


def check_compaction():
    # Force genuine context pressure without deleting any messages.
    store = Store()
    chat = store.create_chat('Проверка сжатия памяти', 'assistant')
    store.message(chat['id'], 'user', 'Проект ORION-42. Контрольный код 7319. Ниже повторяющиеся справочные данные без дополнительных фактов.\n' + ' test' * 4400)
    store.message(chat['id'], 'assistant', 'Запомнил проект ORION-42 и код 7319.')
    store.message(chat['id'], 'user', 'Ещё справочные данные, без новых фактов:\n' + ' record' * 2200)
    store.message(chat['id'], 'assistant', 'Принял справочные данные.')
    store.db.close()
    run = post(f'/api/chats/{chat["id"]}/runs', {'message': 'Как называются наш проект и контрольный код? Ответь кратко.',
        'model': 'qwen4-q4', 'profile': 'assistant', 'context': 8192, 'max_output': 2048, 'max_steps': 5})
    _, seconds = wait_run(run['id'])
    detail = get(f'/api/chats/{chat["id"]}')
    assert detail['summary_until'] > 0 and detail['summary']
    assert len(detail['messages']) >= 6
    answer = detail['messages'][-1]['content']
    assert 'ORION-42' in answer and '7319' in answer, answer
    report.append({'test': 'automatic_compaction', 'seconds': seconds, 'messages_preserved': len(detail['messages']), 'summary_until': detail['summary_until']})
    print('PASS automatic context compaction, facts retained, original history preserved', flush=True)

if __name__ == '__main__':
    try:
        main()
    finally:
        (DATA / 'live-models-partial.json').write_text(json.dumps(report, ensure_ascii=False, indent=2))
