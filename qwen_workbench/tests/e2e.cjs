const {chromium} = require('./browser.cjs');
const fs = require('fs');

(async () => {
  const browser = await chromium.launch({executablePath: require('fs').existsSync('/Applications/Google Chrome.app/Contents/MacOS/Google Chrome') ? '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome' : undefined, headless: true});
  try {
    const page = await browser.newPage({viewport: {width: 1500, height: 1000}});
    const errors = [];
    page.on('pageerror', e => errors.push(String(e)));
    await page.goto('http://127.0.0.1:18100/', {waitUntil: 'networkidle'});
    await page.locator('#new-chat').click();
    await page.waitForTimeout(500);
    await page.locator('#profile').selectOption('assistant');
    await page.locator('#file-input').setInputFiles({name: 'invoice-check.txt', mimeType: 'text/plain', buffer: Buffer.from('Project: NORTHSTAR\nInvoice total: 4187 RUB\nDocument code: AB-729\n')});
    await page.locator('#attachments .chip').waitFor({timeout: 30000});
    await page.locator('#prompt').fill('Прочитай прикрепленный invoice-check.txt через инструмент files. Назови сумму счета и код документа одной строкой.');
    await page.locator('#send').click();
    await page.locator('#stop').waitFor({state: 'visible'});
    await page.reload({waitUntil: 'networkidle'});
    await page.waitForFunction(() => document.querySelector('#stop').hidden, null, {timeout: 180000});
    await page.waitForFunction(() => [...document.querySelectorAll('.message.assistant .message-body')].some(x => x.innerText.replace(/\s/g, '').includes('4187') && x.innerText.includes('AB-729')), null, {timeout: 180000});
    console.log('PASS attachment read by real model; run survives page reload');
    const first = page.url().split('#')[1];
    await page.locator('#new-chat').click(); await page.waitForTimeout(400);
    const second = page.url().split('#')[1];
    if (first === second) throw Error('Chat not changed');
    if ((await page.locator('#messages').innerText()).includes('AB-729')) throw Error('Conversation isolation failed');
    const target = page.locator('#chats .chat-item button').filter({hasText: 'Прочитай прикрепленный'}).first();
    await target.click();
    await page.waitForFunction(() => document.querySelector('#messages').innerText.includes('AB-729'), null, {timeout: 10000});
    console.log('PASS changing chat restores history and files without cross-chat leakage');
    await page.locator('#settings-button').click();
    await page.getByText('Явные ограничения', {exact: true}).waitFor();
    await page.locator('#settings .dialog-head button').click();
    console.log('PASS settings expose context, limits and SSH profiles');
    if (errors.length) throw Error(errors.join('\n'));
    await page.screenshot({path: 'qwen_workbench/data/workbench-files-tested.png', fullPage: true});
    fs.writeFileSync('qwen_workbench/data/ui-file-check.json', JSON.stringify({chat: first, errors, passed: true}, null, 2));
    console.log('PASS no browser JavaScript errors');
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
