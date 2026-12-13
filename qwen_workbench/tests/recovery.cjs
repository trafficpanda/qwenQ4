const {chromium} = require('./browser.cjs');
const {execFileSync} = require('child_process');
const fs = require('fs');

(async () => {
  const browser = await chromium.launch({executablePath: require('fs').existsSync('/Applications/Google Chrome.app/Contents/MacOS/Google Chrome') ? '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome' : undefined, headless: true});
  try {
    const page = await browser.newPage({viewport: {width: 1500, height: 1000}});
    const errors = [];
    page.on('pageerror', e => errors.push(String(e)));
    await page.goto('http://127.0.0.1:18100/', {waitUntil: 'networkidle'});
    await page.locator('#new-chat').click(); await page.waitForTimeout(300);
    await page.locator('#profile').selectOption('assistant');
    await page.locator('#settings-button').click();
    await page.locator('#max-output').fill('256');
    await page.locator('#settings .dialog-head button').click();
    await page.locator('#prompt').fill('Напиши список из 100 коротких советов по Python, по одному совету на строку.');
    await page.locator('#send').click();
    await page.waitForFunction(() => [...document.querySelectorAll('.message.assistant .message-body')].some(n => n.innerText.length > 10), null, {timeout: 120000});
    const pid = execFileSync('/usr/sbin/lsof', ['-t', '-iTCP:18081', '-sTCP:LISTEN']).toString().trim();
    process.kill(Number(pid), 'SIGTERM');
    await page.locator('#run-error').waitFor({state: 'visible', timeout: 60000});
    if (!await page.locator('#model').isVisible()) throw Error('UI disappeared on model failure');
    const partial = await page.locator('.message.assistant .message-body').last().innerText();
    if (!partial.length) throw Error('Partial answer was lost');
    console.log('PASS model was stopped mid-response; UI, partial answer and error details survive');
    await page.getByRole('button', {name: 'Повторить запрос', exact: true}).click();
    await page.waitForFunction(() => document.querySelector('#stop').hidden && document.querySelector('#run-error').hidden, null, {timeout: 180000});
    const chat = page.url().split('#')[1];
    const data = await (await fetch(`http://127.0.0.1:18100/api/chats/${chat}`)).json();
    if (data.runs[0].status !== 'complete') throw Error(JSON.stringify(data.runs[0]));
    if (data.messages.filter(m => m.role === 'user').length !== 1) throw Error('Retry duplicated user message');
    if (errors.length) throw Error(errors.join('\n'));
    fs.writeFileSync('qwen_workbench/data/recovery-check.json', JSON.stringify({chat, errors, partial_preserved: true, retry_complete: true}, null, 2));
    await page.screenshot({path: 'qwen_workbench/data/workbench-recovery-tested.png', fullPage: true});
    console.log('PASS retry reloads the model, completes the answer and preserves a single user message');
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
