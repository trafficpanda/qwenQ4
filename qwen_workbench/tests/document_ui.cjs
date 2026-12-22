const {chromium}=require('./browser.cjs');
(async()=>{
 const browser=await chromium.launch({executablePath:'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',headless:true});
 const page=await browser.newPage();const base='http://127.0.0.1:18100';const errors=[];
 page.on('pageerror',e=>errors.push(String(e)));
 const chat=await(await page.request.post(base+'/api/chats',{data:{title:'Document delivery UI regression',profile:'developer'}})).json();
 try{
  await page.goto(base+'/#'+chat.id,{waitUntil:'networkidle'});
  const link='Файл готов: [Скачать результат](/api/artifacts/ui-presentation.html)';
  const events=[
   {seq:1,type:'tool_start',data:{name:'write_document',call_id:'doc-ui',arguments:{path:'presentation.html'}}},
   {seq:2,type:'assistant_start',data:{message_id:999999980}},
   {seq:3,type:'delta',data:{message_id:999999980,text:'<!DOCTYPE html><html>LEGACY_HTML_SOURCE_MARKER</html>'}},
   {seq:4,type:'assistant_done',data:{message_id:999999980,extra:{document:'presentation.html',status:'complete'}}},
   {seq:5,type:'document_progress',data:{name:'presentation.html',bytes:4096}},
   {seq:6,type:'artifact',data:{name:'presentation.html',url:'/api/artifacts/ui-presentation.html'}},
   {seq:7,type:'assistant_start',data:{message_id:999999981,file_result:true}},
   {seq:8,type:'delta',data:{message_id:999999981,text:link,file_result:true}},
   {seq:9,type:'assistant_done',data:{message_id:999999981,extra:{file_result:true,status:'complete'}}},
   {seq:10,type:'tool_result',data:{name:'write_document',call_id:'doc-ui',result:{artifact:'/api/artifacts/ui-presentation.html',saved:'presentation.html'}}},
  ];
  await page.route('**/api/runs/ui-document/events?*',route=>{
   const after=Number(new URL(route.request().url()).searchParams.get('after'));
   return route.fulfill({json:{run:{status:'running',created:Date.now()/1000},events:events.filter(e=>e.seq>after)}});
  });
  await page.evaluate(async()=>{state.run='ui-document';state.seq=0;busy(true);await pollRun();});
  await page.locator('#messages').getByRole('link',{name:'Скачать результат',exact:true}).waitFor();
  if((await page.locator('#messages').textContent()).includes('LEGACY_HTML_SOURCE_MARKER'))throw Error('Legacy HTML leaked while writing file');
  if(await page.locator('#messages .work-progress').count())throw Error('Tool card appeared in chat');
  const stored=await(await page.request.get(base+'/api/chats/'+chat.id+'?view=1')).json();
  stored.messages=[
   {id:999999980,role:'assistant',content:'<!DOCTYPE html>LEGACY_HTML_SOURCE_MARKER',extra:{document:'presentation.html',status:'complete'}},
   {id:999999981,role:'assistant',content:link,extra:{file_result:true,status:'complete'}},
  ];
  stored.runs=[{id:'ui-document',status:'running',created:Date.now()/1000}];
  await page.route('**/api/chats/'+chat.id+'?view=1',route=>route.fulfill({json:stored}));
  let version='old';
  await page.route('**/static/app.js',route=>route.request().method()==='HEAD'?route.fulfill({status:200,headers:{etag:version}}):route.continue());
  await page.evaluate(async()=>{state.uiVersion=null;await checkUIUpdate();});
  version='new';await page.evaluate(()=>checkUIUpdate());
  await page.locator('#prompt').fill('Сохранённый черновик');
  await Promise.all([page.waitForNavigation({waitUntil:'networkidle'}),page.locator('#update-ui').click()]);
  await page.locator('#messages').getByRole('link',{name:'Скачать результат',exact:true}).waitFor();
  if((await page.locator('#messages').textContent()).includes('LEGACY_HTML_SOURCE_MARKER'))throw Error('Stored HTML leaked after reload');
  if(await page.locator('#prompt').inputValue()!=='Сохранённый черновик')throw Error('UI update lost composer draft');
  if(await page.evaluate(()=>state.run)!=='ui-document')throw Error('UI update lost running task');
  if(errors.length)throw Error(errors.join('\n'));
  console.log('PASS documents appear as file links, old HTML stays hidden, UI update preserves draft and running task');
 }finally{await page.request.delete(base+'/api/chats/'+chat.id);await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
