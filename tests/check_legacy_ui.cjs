const fs=require('fs'),path=require('path');
const {chromium,launchOptions}=require('./browser.cjs');
const root=path.resolve(__dirname,'..');fs.mkdirSync(path.join(root,'qa'),{recursive:true});
const html=fs.readFileSync(path.join(root,'platform/static/app.html'),'utf8');
const fixtures=JSON.parse(fs.readFileSync(path.join(root,'tests/fixtures/ui-fixtures.json'),'utf8'));
fixtures['/api/v1/overview'].mesh={enabled:false,gateways:[],gateway_online:false};
fixtures['/api/v1/devices'].mesh={enabled:false,gateways:[],gateway_online:false};
const r3=fixtures['/api/v1/overview'].reservoirs.find(r=>r.id==='R3');
r3.water_level_mm=2460;r3.level_percent=null;
fixtures['/api/v1/trend']={labels:['11:00'],level:{R3:[null],R6:[null]},water_level_m:{R3:[2.46],R6:[null]},flow:{R3:[3.2],R6:[null]}};
const now=new Date().toISOString(),yesterday=new Date(Date.now()-86400000).toISOString();
let data={enabled:true,poll_seconds:5,server_time:now,monitor:{online:true,checked_at:now},
 api:{reachable:true,last_success_at:now,error:null},base:{connected:true,connection_state:'ready',mode:'base',last_connected_at:now},
 sensors_query:{ok:true,error:null},sensors:[
  {sensor_id:'sensor-flow',name:'node_1_Water meter',model:'water_meter',node_alias:'node_1',state:'stale',last_success_at:yesterday,last_failure_at:null},
  {sensor_id:'sensor-level',name:'node_2',model:'ultrasonic_level',node_alias:'node_2',state:'failed',last_success_at:yesterday,last_failure_at:now,failure_reason:'timeout'}],
 buttons_query:{ok:true,error:null},buttons:[{button_id:'button-node-1',name:'node_1',node_alias:'node_1',node_num:1,contact:'normally_open',mode:'momentary',
 sos_enabled:true,state:'released',last_reported_state:'released',available:true,contact_recent:true,press_count:447,last_press_at:now,last_changed_at:now,last_contact_at:now,
 events:Array.from({length:20},(_,i)=>({at:new Date(Date.now()-i*1000).toISOString(),presses:i===0?2:1}))}]};
let requests=0,failStatus=false;const methods=[];
function assert(value,message){if(!value)throw new Error(message);}
(async()=>{
 const browser=await chromium.launch(launchOptions);
 try{
  const page=await browser.newPage({viewport:{width:1440,height:1100}}),errors=[];
  page.on('pageerror',e=>errors.push(e.stack||e.message));
  await page.addInitScript(()=>{
   window.__sources=[];
   window.EventSource=class{
    constructor(url){this.url=url;this.readyState=1;this.listeners={};window.__sources.push(this);}
    addEventListener(name,fn){this.listeners[name]=fn;}
    emit(value){this.listeners['lora.status']?.({data:JSON.stringify(value)});}
    close(){this.readyState=2;}
   };
  });
  await page.clock.install();
  await page.route('**/*',async route=>{
   const url=new URL(route.request().url());methods.push(route.request().method());
   if(url.origin!=='https://kfbg-sos.test')return route.abort();
   if(url.pathname==='/')return route.fulfill({contentType:'text/html',body:html});
   if(url.pathname.startsWith('/static/availability.')||url.pathname.startsWith('/static/accessories.'))return route.fulfill({contentType:url.pathname.endsWith('.js')?'text/javascript':'text/css',body:fs.readFileSync(path.join(root,'platform',url.pathname),'utf8')});
   if(url.pathname==='/api/v1/sos/settings')return route.fulfill({json:{role:'viewer',button_ids:['button-node-1']}});
   if(url.pathname==='/api/v1/lora/status'){
    requests++;return failStatus?route.abort():route.fulfill({contentType:'application/json',body:JSON.stringify(data)});
   }
   const value=fixtures[url.pathname];
   return value?route.fulfill({contentType:'application/json',body:JSON.stringify(value)}):route.abort();
  });
  await page.goto('https://kfbg-sos.test/',{waitUntil:'domcontentloaded'});
  await page.evaluate(()=>go('sos'));await page.locator('[data-sos-state="released"]').waitFor();
  assert((await page.locator('[data-sos-count]').innerText())==='447','Wrong physical press count');
  assert(await page.locator('.sos-name').count()===0,'SOS node name is still rendered');
  assert(!(await page.locator('#sosStatusPanel').innerText()).includes('node_1'),'SOS node alias is visible');
  assert(await page.locator('.sos-history tbody tr').count()===20,'Missing recent events');
  assert(await page.locator('#loraStatusPanel').count()===0,'LoRa diagnostics still on overview');
  assert(!await page.locator('#gwPill').isVisible(),'Base connection still shown on overview');
  const desktopHeight=await page.locator('#sosStatusPanel').evaluate(el=>el.getBoundingClientRect().height);
  assert(desktopHeight<300,'SOS panel is not compact');
  assert(!(await page.locator('#main').innerText()).includes('API 通道'),'API details visible');
  await page.screenshot({path:path.join(root,'qa/overview-standby-zh.png'),fullPage:true,animations:'disabled'});
  await page.evaluate(()=>go('overview'));
  assert((await page.locator('.res-card').first().locator('.pct').innerText()).includes('2.460'),'Uncalibrated level does not display metres');
  assert((await page.locator('#trendChart').textContent()).includes('水位 m'),'Trend is not using metre values');
  await page.evaluate(()=>go('sos'));
  const before=requests;
  data.buttons[0]={...data.buttons[0],state:'pressed',last_reported_state:'pressed',press_count:448,last_press_at:new Date(Date.now()+100).toISOString()};
  await page.clock.runFor(5050);await page.waitForFunction(()=>!LORA_PENDING);
  assert(requests>before,'Five-second automatic refresh missing');
  assert(await page.locator('[data-sos-state="pressed"]').count()===1,'SOS did not activate');
  assert(await page.locator('.sos-device.pressed').count()===1,'Physical illustration did not change');
  await page.screenshot({path:path.join(root,'qa/sos-pressed-zh.png'),fullPage:true,animations:'disabled'});
  data.buttons[0]={...data.buttons[0],state:'released',last_reported_state:'released'};
  await page.evaluate(value=>window.__sources[0].emit(value),data);
  assert(await page.locator('[data-sos-state="released"]').count()===1,'Release did not restore standby');
  assert((await page.locator('[data-sos-count]').innerText())==='448','Release changed press count');
  await page.clock.runFor(1400);
  data.buttons[0]={...data.buttons[0],press_count:449,last_press_at:new Date(Date.now()+1100).toISOString()};
  await page.evaluate(value=>window.__sources[0].emit(value),data);
  assert((await page.locator('[data-sos-count]').innerText())==='449','Push did not update a short tap immediately');
  assert(await page.locator('.sos-received').count()===1,'Short tap was invisible after release');
  assert(await page.locator('[data-sos-state="released"]').count()===1,'Short tap falsely latched SOS');
  await page.screenshot({path:path.join(root,'qa/short-tap-highlight.png'),fullPage:true,animations:'disabled'});
  await page.clock.runFor(1400);
  assert(await page.locator('.sos-new-label').count()===0,'New press marker did not clear');
  await page.evaluate(()=>go('devices'));
  assert(await page.locator('#sosStatusPanel').count()===0,'SOS panel remains on device page');
  await page.locator('#loraStatusPanel').waitFor();
  assert(await page.locator('#loraStatusPanel .lora-card').count()===2,'Device diagnostics or hidden API card incorrect');
  assert(await page.locator('#gwPill').isVisible(),'Device page lost connection status');
  assert(await page.locator('#loraStatusPanel').evaluate(el=>el.getBoundingClientRect().height)<320,'LoRa panel is not compact');
  await page.screenshot({path:path.join(root,'qa/devices-zh.png'),fullPage:true,animations:'disabled'});
  await page.locator('#langBtn').click();
  await page.getByRole('heading',{name:'Accessory battery & power',exact:true}).waitFor();
  assert(!(await page.locator('#main').innerText()).includes('API connection'),'English API card visible');
  await page.screenshot({path:path.join(root,'qa/devices-en.png'),fullPage:true,animations:'disabled'});
  await page.setViewportSize({width:390,height:844});
  await page.screenshot({path:path.join(root,'qa/mobile-en.png'),fullPage:true,animations:'disabled'});
  assert(!await page.evaluate(()=>document.documentElement.scrollWidth>window.innerWidth),'Mobile page overflow');
  await page.evaluate(()=>go('sos'));
  data.buttons[0]={...data.buttons[0],state:'unknown',last_reported_state:'pressed'};data.buttons_query.ok=false;
  await page.evaluate(()=>refreshLoRa());
  assert(await page.locator('[data-sos-state="unknown"]').count()===1,'Lost button connection appears ready');
  assert((await page.locator('#sosStatusPanel').innerText()).includes('Previous report: SOS activated'),'Last emergency report lost');
  data.buttons_query.ok=true;data.buttons[0]={...data.buttons[0],state:'released',last_reported_state:'released'};
  await page.evaluate(()=>refreshLoRa());
  failStatus=true;await page.evaluate(()=>{LORA_EVENT_AT=0;return refreshLoRa();});
  assert(await page.locator('[data-sos-state="unknown"]').count()===1,'Browser disconnection left standby active');
  assert(!methods.some(m=>m!=='GET'),'Display sent a device-changing request');
  assert(!errors.length,errors.join('\n'));
  assert(await page.evaluate(()=>window.__sources.length)===1,'Page navigation opened duplicate streams');
  failStatus=false;
  await page.evaluate(()=>{LANG='zh';document.body.classList.remove('lang-en');});
  await page.setViewportSize({width:1440,height:1100});
  const missing={state:'missing',fresh:false,last_read_at:null,age_seconds:null};
  const recent={state:'recent',fresh:true,last_read_at:now,age_seconds:0};
  const stale={state:'stale',fresh:false,last_read_at:yesterday,age_seconds:86400};
  function readings(level,flow,status){
   for(const value of [r3,fixtures['/api/v1/reservoirs/R3']])Object.assign(value,{
    online:false,level_percent:null,water_level_mm:level.state==='missing'?null:2460,
    min_level_mm:null,max_level_mm:null,flow_rate_m3h:flow.state==='missing'?null:0,
    direction:'stopped',readings:{level,flow},data_status:status,data_updated_min_ago:0
   });
  }
  readings(missing,recent,'partial');
  await page.evaluate(()=>go('overview'));
  assert(await page.locator('[data-reservoir-reading-status]').count()===0,'Aggregate reading badge is still rendered');
  assert(await page.locator('.res-card').first().locator('[data-measurement-kind="flow"]').getAttribute('data-measurement-recent')==='true','Overview lost flow-only freshness');
  assert(await page.locator('#loraStatusPanel').count()===0,'Readings added LoRa diagnostics to overview');
  await page.evaluate(()=>go('R3'));
  const level=page.locator('.detail-top [data-measurement-kind="level"]');
  const flow=page.locator('.detail-top [data-measurement-kind="flow"]');
  assert(await page.locator('.page-head .pill').count()===0,'Reservoir heading still has a status pill');
  assert(await level.getAttribute('data-measurement-recent')==='false','Missing level has a green indicator');
  assert(await flow.getAttribute('data-measurement-recent')==='true','Zero flow is not marked as a recent reading');
  assert(await level.evaluate(el=>getComputedStyle(el.querySelector('i')).backgroundColor)==='rgb(233, 154, 34)','Missing level is not orange');
  assert(await flow.evaluate(el=>getComputedStyle(el.querySelector('i')).backgroundColor)==='rgb(31, 163, 109)','Recent flow is not green');
  assert((await level.innerText())===''&&(await flow.innerText())==='','Status dots contain unwanted visible labels');
  assert(!(await page.locator('#main').innerText()).match(/部分有讀數|未有讀數|近期有讀數|未有成功讀數|以最近 15/),'Removed status explanations are still visible');
  assert(await page.locator('table.dev [data-measurement-kind="level"]').getAttribute('data-measurement-recent')==='false','Diagnostics disagree with missing level');
  assert(await page.locator('table.dev [data-measurement-kind="flow"]').getAttribute('data-measurement-recent')==='true','Diagnostics disagree with zero flow');
  assert((await page.locator('.detail-top .sum-card').nth(1).innerText()).includes('0.0'),'Valid zero flow was hidden');
  assert((await page.locator('.detail-top .sum-card').nth(1).innerText()).includes('最後成功讀數：'),'Flow timestamp is missing');
  assert((await page.locator('#main').innerText()).includes('操作水位範圍尚未設定'),'Null operating bounds shown as zero');
  assert(!(await page.locator('.page-head').innerText()).includes('Offline'),'Old global offline label survived');
  await page.screenshot({path:path.join(root,'qa/flow-only-zh.png'),fullPage:true,animations:'disabled'});
  await page.locator('#rangeSeg [data-r="7d"]').click();
  readings(missing,stale,'stale');
  await page.clock.runFor(60050);
  await page.waitForFunction(()=>document.querySelector('.detail-top [data-measurement-kind="flow"]')?.dataset.measurementRecent==='false');
  assert(await page.locator('#rangeSeg .on').getAttribute('data-r')==='7d','Automatic refresh reset the chart range');
  assert(await flow.evaluate(el=>getComputedStyle(el.querySelector('i')).backgroundColor)==='rgb(233, 154, 34)','Stale flow remains green');
  readings(missing,missing,'missing');await page.evaluate(()=>go('R3'));
  assert(await page.locator('.detail-top .measurement-indicator.no-reading').count()===2,'No-data indicators are not both orange');
  readings(recent,recent,'complete');await page.evaluate(()=>go('R3'));
  assert(await page.locator('.detail-top .measurement-indicator.has-reading').count()===2,'Complete indicators are not both green');
  readings({...missing,state:'invalid'},recent,'partial');await page.evaluate(()=>go('R3'));
  assert(await level.evaluate(el=>getComputedStyle(el.querySelector('i')).backgroundColor)==='rgb(233, 154, 34)','Invalid data is not orange');
  readings(missing,recent,'partial');await page.evaluate(()=>go('R3'));
  await page.locator('#langBtn').click();
  await page.waitForFunction(()=>document.querySelector('.detail-top [data-measurement-kind="flow"]')?.getAttribute('aria-label').startsWith('Flow'));
  assert(!(await page.locator('#main').innerText()).match(/Partial readings|No reading|Recent reading|No successful reading/),'English status text was not removed');
  await page.screenshot({path:path.join(root,'qa/flow-only-en.png'),fullPage:true,animations:'disabled'});
  await page.setViewportSize({width:390,height:844});
  await page.screenshot({path:path.join(root,'qa/flow-only-mobile.png'),fullPage:true,animations:'disabled'});
  assert(!await page.evaluate(()=>document.documentElement.scrollWidth>window.innerWidth),'Reading labels overflow on mobile');
  assert(!errors.length,errors.join('\n'));
  fs.writeFileSync(path.join(root,'qa/legacy-ui-result.json'),JSON.stringify({passed:true,requests,sos_height:desktopHeight,page_errors:errors,
   checks:['water level without percent calibration','metre trend','overview without LoRa','compact SOS','device-only diagnostics','API card hidden','standby','press','push release without acknowledgement','short-tap animation','no fake latch','20 reports','press count preserved','5-second fallback','English','mobile','connection unknown','single stream','GET-only']},null,2));
  process.stdout.write('Compact SOS and simple colour status browser checks passed\n');
 }finally{await browser.close();}
})().catch(e=>{process.stderr.write(String(e)+'\n');process.exitCode=1;});
