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
      {seq:2,type:'tool_result',data:{name:'shell',result:{exit_code:0,output:'VISIBLE_RESULT'},call_id:'ui-progress-command'}},
      {seq:3,type:'assistant_start',data:{message_id:999999991}},
      {seq:4,type:'delta',data:{message_id:999999991,text:'Промежуточный результат: VISIBLE_RESULT. Работа продолжается.'}},
      {seq:5,type:'assistant_done',data:{message_id:999999991,extra:{status:'complete',progress_report:true}}},
    ];
    await page.route('**/api/runs/ui-progress/events?*', route => {
      const after = Number(new URL(route.request().url()).searchParams.get('after'));
      return route.fulfill({json:{run:{status:'running',created:Date.now()/1000},events:events.filter(e=>e.seq>after)}});
    });
    await page.evaluate(async () => {state.run='ui-progress';state.seq=0;busy(true);await pollRun();});
    await page.getByText('Промежуточный результат: VISIBLE_RESULT. Работа продолжается.',{exact:true}).waitFor();
    const work = page.locator('#work-ui-progress-command');
    await work.locator('summary').waitFor({state:'visible'});
    await work.locator('summary').click();
    if (!(await work.locator('pre').textContent()).includes('VISIBLE_RESULT')) throw Error('Tool output missing from conversation');
    if (await page.evaluate(()=>state.run) !== 'ui-progress') throw Error('Progress report stopped the task');
    if (await page.locator('#run-error').isVisible()) throw Error('Unexpected error shown');
    await page.evaluate(()=>{state.run=null;showError({code:'checkpoint',message:'old stop'},'old-run');});
    await page.getByRole('button',{name:'Продолжить задачу',exact:true}).waitFor();
    if (errors.length) throw Error(errors.join('\n'));
    console.log('PASS tool results and streamed report visible in conversation; task keeps running; old checkpoint can continue');
  } finally {
    await page.request.delete(base + '/api/chats/' + chat.id);
    await browser.close();
  }
})().catch(error=>{console.error(error);process.exitCode=1;});
