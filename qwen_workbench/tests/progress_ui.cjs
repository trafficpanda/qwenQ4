const {chromium} = require('./browser.cjs');
(async () => {
  const browser = await chromium.launch({executablePath:'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', headless:true});
  const page = await browser.newPage();
  const base = 'http://127.0.0.1:18100';
  const errors = [];
  page.on('pageerror', error => errors.push(String(error)));
  const chat = await (await page.request.post(base + '/api/chats', {data:{title:'Progress UI regression',profile:'developer'}})).json();
  try {
    await page.goto(base + '/#' + chat.id, {waitUntil:'networkidle'});
    const events = [
      {seq:1,type:'tool_start',data:{name:'shell',arguments:{command:'printf VISIBLE_RESULT'},call_id:'ui-progress-command'}},
      {seq:2,type:'tool_result',data:{name:'shell',result:{exit_code:0,output:'VISIBLE_TOOL_LOG_ONLY'},call_id:'ui-progress-command'}},
      {seq:3,type:'assistant_start',data:{message_id:999999991}},
      {seq:4,type:'delta',data:{message_id:999999991,text:'Промежуточный результат: шаг завершён. Работа продолжается.'}},
      {seq:5,type:'assistant_done',data:{message_id:999999991,extra:{status:'complete',progress_report:true}}},
    ];
    await page.route('**/api/runs/ui-progress/events?*', route => {
      const after = Number(new URL(route.request().url()).searchParams.get('after'));
      return route.fulfill({json:{run:{status:'running',created:Date.now()/1000},events:events.filter(e=>e.seq>after)}});
    });
    await page.evaluate(async () => {state.run='ui-progress';state.seq=0;busy(true);await pollRun();});
    await page.getByText('Промежуточный результат: шаг завершён. Работа продолжается.',{exact:true}).waitFor();
    if ((await page.locator('#messages').textContent()).includes('VISIBLE_TOOL_LOG_ONLY')) throw Error('Tool output leaked into conversation');
    if (await page.locator('#messages .work-progress').count()) throw Error('Tool card appeared in conversation');
    if (!(await page.locator('#activity').textContent()).includes('VISIBLE_TOOL_LOG_ONLY')) throw Error('Tool output missing from activity log');
    if (await page.evaluate(()=>state.run) !== 'ui-progress') throw Error('Progress report stopped the task');
    if (await page.locator('#run-error').isVisible()) throw Error('Unexpected error shown');
    const stored = await (await page.request.get(base + '/api/chats/' + chat.id + '?view=1')).json();
    stored.messages = [
      {id:999999992,role:'tool',content:JSON.stringify({exit_code:0,output:'VISIBLE_TOOL_LOG_ONLY'}),extra:{name:'shell',tool_call_id:'ui-progress-command'}},
      {id:999999991,role:'assistant',content:'Промежуточный результат: шаг завершён. Работа продолжается.',extra:{status:'complete',progress_report:true}},
    ];
    stored.runs = [];
    await page.route('**/api/chats/' + chat.id + '?view=1', route=>route.fulfill({json:stored}));
    await page.reload({waitUntil:'networkidle'});
    await page.getByText('Промежуточный результат: шаг завершён. Работа продолжается.',{exact:true}).waitFor();
    if ((await page.locator('#messages').textContent()).includes('VISIBLE_TOOL_LOG_ONLY')) throw Error('Stored tool output leaked after reload');
    await page.locator('#more-button').click();
    await page.locator('#activity-button').click();
    await page.locator('#activity-dialog').waitFor({state:'visible'});
    if (!(await page.locator('#activity').textContent()).includes('VISIBLE_TOOL_LOG_ONLY')) throw Error('Stored tool output missing from activity log');
    await page.locator('#activity-dialog button').click();
    await page.evaluate(()=>{state.run=null;showError({code:'checkpoint',message:'old stop'},'old-run');});
    await page.getByRole('button',{name:'Продолжить задачу',exact:true}).waitFor();
    if (errors.length) throw Error(errors.join('\n'));
    console.log('PASS streamed reports stay in chat; tool output stays in activity log during execution and after reload; task keeps running');
  } finally {
    await page.request.delete(base + '/api/chats/' + chat.id);
    await browser.close();
  }
})().catch(error=>{console.error(error);process.exitCode=1;});
