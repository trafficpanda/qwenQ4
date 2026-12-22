import asyncio
import json
from pathlib import Path
import sys

import pytest
from bs4 import BeautifulSoup

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from document_layout import parse_plan, clean_fragment
from documents import write_document
from storage import Store
import tools as tool_module


PLAN = 'Example report\nObserved data\nImplementation roadmap'
FIRST = '<p>The supplied sample contains 1603 registered accounts and 738 recorded clicks.</p><table><tr><th>Metric</th><th>Value</th></tr><tr><td>Accounts</td><td>1603</td></tr></table>'
SECOND = '<h3>Delivery steps</h3><ol><li>Prepare an isolated implementation and review its permissions.</li><li>Run the agreed checks before publishing the final deliverable.</li></ol>'


class Engine:
    state = {'context': 16384}
    def __init__(self, outputs):
        self.outputs = iter(outputs)
        self.prompts = []
    async def count(self, *args):
        return 100, True
    async def generate(self, messages, tools, max_tokens, chunk, cancel, effort='off'):
        assert tools is None
        self.prompts.append(messages)
        value = next(self.outputs)
        if isinstance(value, BaseException):
            raise value
        body, reason = value if isinstance(value, tuple) else (value, 'stop')
        await chunk(body, {})
        return body, [], {'finish_reason': reason}


@pytest.fixture
def context(tmp_path, monkeypatch):
    monkeypatch.setattr(tool_module, 'ROOT', tmp_path)
    store = Store(tmp_path / 'state.db')
    yield store, tmp_path
    store.db.close()


def test_plan_rejects_repeated_or_unbounded_sections():
    with pytest.raises(ValueError):
        parse_plan('Report\nData\nData')
    with pytest.raises(ValueError):
        parse_plan('Report\n' + '\n'.join(f'Section {i}' for i in range(13)))


def test_fragments_reject_document_restarts_and_semantic_repeats():
    with pytest.raises(ValueError):
        clean_fragment('<html><body>' + FIRST + '</body></html>', [])
    with pytest.raises(ValueError):
        clean_fragment(FIRST.replace('<p>', '<p><strong>').replace('</p>', '</strong></p>'), [FIRST])
    safe = clean_fragment('<p id="same" style="width:9000px" onclick="evil()">A meaningful paragraph containing enough information for this report.</p><a href="javascript:evil()">link</a>', [])
    assert 'onclick' not in safe and 'javascript:' not in safe and '9000' not in safe and 'id=' not in safe


@pytest.mark.asyncio
async def test_report_is_bounded_and_only_download_link_is_published(context):
    store, root = context
    engine = Engine([PLAN, FIRST, SECOND])
    result = await write_document(engine, store, '', 'planned-report',
        {'path': 'report.html', 'instructions': 'Create a structured report'},
        [{'role': 'user', 'content': 'Sample facts: 1603 accounts, 738 clicks.'}], 1024, asyncio.Event())
    assert result['partial'] is False and result['sections'] == 2
    assert len(engine.prompts) == 3
    source = (root / 'report.html').read_text()
    soup = BeautifulSoup(source, 'html.parser')
    assert len(soup.find_all('html')) == 1 and len(soup.find_all('section')) == 2
    assert [a['href'] for a in soup.select('nav a')] == ['#section-1', '#section-2']
    assert len({tag['id'] for tag in soup.select('[id]')}) == 2
    assert not soup.find('script') and not soup.select('.draft, .pending')
    assert 'COMPLETED SECTIONS' in engine.prompts[2][-1]['content']
    assert all('<table>' not in m['content'] and m['extra']['file_result'] for m in store.messages(''))


@pytest.mark.asyncio
async def test_truncated_section_is_replaced_not_appended(context):
    store, root = context
    engine = Engine([PLAN, (FIRST + '<p>TRUNCATED_MARKER', 'length'), FIRST, SECOND])
    result = await write_document(engine, store, '', 'retry-section',
        {'path': 'report.html', 'instructions': 'Write report'}, [], 1024, asyncio.Event())
    assert not result['partial'] and len(engine.prompts) == 4
    assert 'TRUNCATED_MARKER' not in (root / 'report.html').read_text()


@pytest.mark.asyncio
async def test_cancelled_report_resumes_completed_sections_without_replanning(context):
    store, root = context
    args = {'path': 'report.html', 'instructions': 'Write report'}
    result = await write_document(Engine([PLAN, FIRST, asyncio.CancelledError()]), store, '', 'stop-report', args,
                                  [], 1024, asyncio.Event())
    assert result['cancelled'] and result['resume'] and not (root / 'report.html').exists()
    from storage import DATA
    draft = (DATA / 'artifacts' / result['artifact'].rsplit('/', 1)[1]).read_text()
    assert '1603' in draft and 'Черновик' in draft
    engine = Engine([SECOND])
    resumed = await write_document(engine, store, '', 'resume-report', {**args, 'resume': result['resume']},
                                   [], 1024, asyncio.Event())
    assert not resumed['partial'] and len(engine.prompts) == 1
    assert 'WRITE ONLY SECTION 2' in engine.prompts[0][-1]['content']
    assert (root / 'report.html').read_text().count('recorded clicks') == 1


@pytest.mark.asyncio
async def test_invalid_section_stops_with_checkpoint_and_preserves_original(context):
    store, root = context
    (root / 'report.html').write_text('ORIGINAL')
    result = await write_document(Engine([PLAN, FIRST, FIRST, FIRST]), store, '', 'bad-section',
        {'path': 'report.html', 'instructions': 'Write report'}, [], 1024, asyncio.Event())
    assert result['partial'] and result['error'] and result['resume']
    assert (root / 'report.html').read_text() == 'ORIGINAL'
    assert not store.messages('')
    (root / 'report.html').write_text('EXTERNAL EDIT')
    retry = await write_document(Engine([]), store, '', 'stale-resume',
        {'path': 'report.html', 'instructions': 'Write report', 'resume': result['resume']}, [], 1024, asyncio.Event())
    assert retry['partial'] and retry['error'] and (root / 'report.html').read_text() == 'EXTERNAL EDIT'


@pytest.mark.asyncio
async def test_pdf_renders_the_complete_validated_report(context, monkeypatch):
    import documents
    store, root = context
    async def renderer(source, destination):
        soup = BeautifulSoup(source.read_text(), 'html.parser')
        assert len(soup.find_all('section')) == 2 and not soup.select('.draft, .pending')
        destination.write_bytes(b'%PDF-1.7\nprinted report\n%%EOF')
    monkeypatch.setattr(documents, 'render_pdf', renderer)
    result = await write_document(Engine([PLAN, FIRST, SECOND]), store, '', 'planned-pdf',
        {'path': 'report.pdf', 'instructions': 'Write PDF report'}, [], 1024, asyncio.Event())
    assert not result['partial'] and (root / 'report.pdf').read_bytes().startswith(b'%PDF-')
