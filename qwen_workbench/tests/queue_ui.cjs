const {chromium}=require('./browser.cjs');
const fs=require('fs');
(async()=>{
 const browser=await chromium.launch({executablePath:fs.existsSync('/Applications/Google Chrome.app/Contents/MacOS/Google Chrome')?'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome':undefined,headless:true});
 const errors=[];
 try {
  const page=await browser.newPage({viewport:{width:1500,height:1000}});page.on('pageerror',e=>errors.push(String(e)));
  const base='http://127.0.0.1:18100';
  const created=await (await page.request.post(base+'/api/chats',{data:{profile:'assistant',title:'Live queue UI check'}})).json();
  await page.goto(base+'/#'+created.id,{waitUntil:'networkidle'});
  await page.waitForFunction(()=>document.querySelector('#profile').value==='assistant');
  await page.evaluate(()=>{document.querySelector('#max-output').value='512';document.querySelector('#max-steps').value='0';});
  const send=async text=>{await page.locator('#prompt').fill(text);await page.locator('#send').click();await page.waitForFunction(()=>!document.querySelector('#send').disabled);};
  await send('Напиши 20 нумерованных коротких советов по Python, по 5 слов в каждом.');
  await page.waitForFunction(()=>!document.querySelector('#stop').hidden);
  if(!await page.locator('#send').isVisible())throw Error('Composer blocked during a run');
  await send('Ответь только: QUEUE_SECOND_OK');
  await send('Ответь только: STEERING_OK');
  await page.waitForFunction(()=>document.querySelectorAll('#queue .queue-item').length===2,null,{timeout:15000});
  const steering=page.locator('#queue .queue-item').filter({hasText:'STEERING_OK'});
  await steering.getByRole('button',{name:'В текущую задачу',exact:true}).click();
  await page.reload({waitUntil:'networkidle'});
  await page.waitForFunction(()=>document.querySelector('#stop').hidden && document.querySelectorAll('#queue .queue-item').length===0 && document.querySelector('#messages').innerText.includes('QUEUE_SECOND_OK'),null,{timeout:180000});
  const chat=await (await page.request.get(base+'/api/chats/'+created.id)).json();
  const states=chat.runs.map(r=>r.status);
  if(states.filter(x=>x==='complete').length!==2||!states.includes('steered'))throw Error('Bad queue states '+JSON.stringify(states));
  const user=chat.messages.filter(m=>m.role==='user');if(user.length!==3)throw Error('Duplicate/lost user messages');
  const answer=chat.messages.filter(m=>m.role==='assistant').map(m=>m.content).join('\n');
  if(!answer.includes('STEERING_OK')||!answer.includes('QUEUE_SECOND_OK'))throw Error('Missing model answer');
  if(chat.downloads.length<2)throw Error('No full result downloads');
  const downloaded=await page.request.get(base+chat.downloads.find(x=>x.name==='Полный ответ.md').url);
  if(!downloaded.ok()||!(await downloaded.text()).trim())throw Error('Download failed');
  if(errors.length)throw Error(errors.join('\n'));
  const report={chat:created.id,states,user_messages:user.length,queue_survives_reload:true,steering_applied:true,downloads:chat.downloads.length,errors};
  fs.writeFileSync('qwen_workbench/data/live-queue-ui-check.json',JSON.stringify(report,null,2));
  await page.screenshot({path:'qwen_workbench/data/queue-ui-tested.png',fullPage:true});
  console.log(JSON.stringify(report));
 } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
