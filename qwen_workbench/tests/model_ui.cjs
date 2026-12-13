const {chromium} = require('./browser.cjs');
const fs = require('fs');

(async () => {
  const browser = await chromium.launch({executablePath: require('fs').existsSync('/Applications/Google Chrome.app/Contents/MacOS/Google Chrome') ? '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome' : undefined, headless: true});
  try {
    const page = await browser.newPage({viewport: {width: 1500, height: 1000}});
    const errors = [];
    page.on('pageerror', e => errors.push(String(e)));
    await page.goto('http://127.0.0.1:18100/', {waitUntil: 'networkidle'});
    const models = await page.locator('#model option').evaluateAll(xs => xs.map(x => x.value));
    if (JSON.stringify(models) !== JSON.stringify(['qwen4-q4', 'qwen4-q8'])) throw Error('Only Q4 and Q8 should be present: ' + models);
    await page.locator('#model').selectOption('qwen4-q8');
    await page.waitForFunction(() => document.querySelector('#load-model').disabled, null, {timeout: 10000});
    if (!await page.locator('#new-chat').isEnabled()) throw Error('Chat navigation blocked while loading');
    await page.reload({waitUntil: 'networkidle'});
    await page.waitForFunction(() => document.querySelector('#engine-status').innerText.includes('Готова') && document.querySelector('#engine-status').innerText.includes('Q8'), null, {timeout: 420000});
    console.log('PASS Q8 selected and loaded through the web UI; reload/navigation stayed available');
    await page.locator('#model').selectOption('qwen4-q4');
    await page.waitForFunction(() => document.querySelector('#engine-status').innerText.includes('Готова') && document.querySelector('#engine-status').innerText.includes('Q4'), null, {timeout: 180000});
    await page.locator('#new-chat').click(); await page.waitForTimeout(300);
    await page.locator('#profile').selectOption('assistant');
    await page.locator('#prompt').fill('Ответь только словом: готово.');
    await page.locator('#send').click();
    await page.waitForFunction(() => document.querySelector('#stop').hidden && [...document.querySelectorAll('.message.assistant .message-body')].some(x => x.innerText.toLowerCase().includes('готово')), null, {timeout: 120000});
    if (!await page.locator('#run-error').isHidden()) throw Error('Run error after model switch');
    if (errors.length) throw Error(errors.join('\n'));
    fs.writeFileSync('qwen_workbench/data/model-ui-check.json', JSON.stringify({models, q8_loaded: true, q4_restored: true, real_answer_after_switch: true, errors}, null, 2));
    await page.screenshot({path: 'qwen_workbench/data/workbench-models-tested.png', fullPage: true});
    console.log('PASS Q4 restored through the UI and real answer received; only Q4/Q8 in selector');
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
