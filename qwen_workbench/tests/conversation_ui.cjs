const {chromium}=require('./browser.cjs');
(async()=>{
 const browser=await chromium.launch({executablePath:'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',headless:true});
 const page=await browser.newPage();const base='http://127.0.0.1:18100';const errors=[];
 page.on('pageerror',e=>errors.push(String(e)));
 const chat=await(await page.request.post(base+'/api/chats',{data:{title:'Progress presentation regression',profile:'developer'}})).json();
 const narration='ROUTINE_PROGRESS_MARKER: now reading the next file';
 const finding='USEFUL_FINDING_MARKER: the result was verified';
 const final='FINAL_RESULT_MARKER: completed';
 const calls=[{id:'ui-call',type:'function',function:{name:'files',arguments:'{"action":"list"}'}}];
 try{
  await page.goto(base+'/#'+chat.id,{waitUntil:'networkidle'});
  const events=[
   {seq:1,type:'assistant_start',data:{message_id:999999910}},
   {seq:2,type:'delta',data:{message_id:999999910,text:narration}},
   {seq:3,type:'assistant_done',data:{message_id:999999910,extra:{status:'complete',process:true,tool_calls:calls}}},
   {seq:4,type:'tool_start',data:{name:'files',arguments:{action:'list'},call_id:'ui-call'}},
   {seq:5,type:'tool_result',data:{name:'files',result:{entries:['verified.txt']},call_id:'ui-call'}},
   {seq:6,type:'assistant_start',data:{message_id:999999911}},
   {seq:7,type:'delta',data:{message_id:999999911,text:finding}},
   {seq:8,type:'assistant_done',data:{message_id:999999911,extra:{status:'complete',progress_report:true}}},
   {seq:9,type:'assistant_start',data:{message_id:999999912}},
   {seq:10,type:'delta',data:{message_id:999999912,text:final}},
   {seq:11,type:'assistant_done',data:{message_id:999999912,extra:{status:'complete'}}},
  ];
  await page.route('**/api/runs/ui-progress/events?*',route=>route.fulfill({json:{run:{status:'running',created:Date.now()/1000},events:events.filter(e=>e.seq>Number(new URL(route.request().url()).searchParams.get('after')))}}));
  await page.evaluate(async()=>{state.run='ui-progress';state.seq=0;busy(true);await pollRun();});
  async function check(){
   const visible=await page.locator('#messages').innerText();
   if(visible.includes('ROUTINE_PROGRESS_MARKER')||!visible.includes('USEFUL_FINDING_MARKER')||!visible.includes('FINAL_RESULT_MARKER'))throw Error('Incorrect conversation projection');
   if(!(await page.locator('#activity').textContent()).includes('ROUTINE_PROGRESS_MARKER'))throw Error('Narration missing from activity log');
  }
  await check();
  const stored=await(await page.request.get(base+'/api/chats/'+chat.id+'?view=1')).json();
  stored.messages=[
   {id:999999910,role:'assistant',content:narration,extra:{status:'complete',tool_calls:calls}},
   {id:999999911,role:'assistant',content:finding,extra:{status:'complete',progress_report:true}},
   {id:999999912,role:'assistant',content:final,extra:{status:'complete'}},
  ];stored.runs=[];
  await page.route('**/api/chats/'+chat.id+'?view=1',route=>route.fulfill({json:stored}));
  await page.reload({waitUntil:'networkidle'});
  await page.locator('#messages').getByText(final,{exact:true}).waitFor();
  await check();
  if(errors.length)throw Error(errors.join('\n'));
  console.log('PASS routine narration stays in activity log; findings and final answer remain visible before and after reload');
 }finally{await page.request.delete(base+'/api/chats/'+chat.id);await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
