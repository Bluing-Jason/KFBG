const fs=require('fs'),path=require('path');
const {chromium,launchOptions}=require('./browser.cjs');
const root=path.resolve(__dirname,'..'),site='https://kfbg-accessories.test';
const fixtures=JSON.parse(fs.readFileSync(path.join(root,'tests/fixtures/ui-fixtures.json'),'utf8'));
const now=new Date().toISOString(),old=new Date(Date.now()-7200000).toISOString();
const check=(ok,msg)=>{if(!ok)throw new Error(msg);};
let selected=['button-1'];
const nodes=[
 {node_num:1,alias:'R3 Node <img src=x onerror="window.bad=1">',role:'node',connection_state:'online',last_heard_at:now,battery_mv:3679,usb_power:false,battery_received_at:now,battery_state:'reported'},
 {node_num:2,alias:'Relay 2',role:'relay',connection_state:'unknown',last_heard_at:old,battery_mv:4142,usb_power:true,battery_received_at:old,battery_state:'last_known'},
 {node_num:3,alias:'Node 3',role:'node',connection_state:'unknown',last_heard_at:null,battery_mv:null,usb_power:null,battery_received_at:null,battery_state:'missing'}];
let data={enabled:true,server_time:now,monitor:{online:true,checked_at:now},api:{reachable:true},base:{connected:true},nodes_query:{ok:true},
 sensors_query:{ok:true},sensors:[{sensor_id:'level',node_num:1,model:'ultrasonic_level',state:'good'},{sensor_id:'flow',node_num:1,model:'water_meter',state:'good'}],nodes,
 buttons_query:{ok:true},buttons:[{button_id:'button-1',name:'SOS test',node_num:1,state:'released',last_reported_state:'released',press_count:10,available:true,contact_recent:true,events:[]},
 {button_id:'button-2',name:'Other input',node_num:2,state:'pressed',last_reported_state:'pressed',press_count:20,available:true,events:[]}]};
const requests=[],errors=[];
(async()=>{
 const browser=await chromium.launch(launchOptions);
 try{
  const page=await browser.newPage({viewport:{width:1440,height:1000}});
  page.on('pageerror',e=>errors.push(e.message));
  await page.addInitScript(()=>{window.EventSource=class{constructor(){}addEventListener(){}close(){}};});
  await page.clock.install();
  await page.route('**/*',async route=>{
   const u=new URL(route.request().url()),req=route.request();requests.push({method:req.method(),path:u.pathname});
   if(u.origin!==site)return route.abort();
   if(u.pathname==='/')return route.fulfill({body:fs.readFileSync(path.join(root,'platform/static/app.html'),'utf8'),contentType:'text/html'});
   if(u.pathname.startsWith('/static/'))return route.fulfill({body:fs.readFileSync(path.join(root,'platform',u.pathname)),contentType:u.pathname.endsWith('.js')?'text/javascript':'text/css'});
   if(u.pathname==='/api/v1/lora/status'){data.buttons.forEach(b=>b.sos_enabled=selected.includes(b.button_id));return route.fulfill({json:data});}
   if(u.pathname==='/api/v1/sos/settings'){
    if(req.method()==='PUT')selected=req.postDataJSON().button_ids;
    return route.fulfill({json:{ok:true,role:'admin',button_ids:selected}});
   }
   if(u.pathname==='/api/v1/availability/status')return route.fulfill({json:{role:'viewer',started_at:old,checked_at:now,recorder_online:true,summary:{online:1,offline:0,unknown:0},devices:[{key:'node:1',kind:'node',name:'R3 Node',state:'online',active:1,last_contact:now,battery:nodes[0]}]}});
   if(u.pathname==='/api/v1/availability/report')return route.fulfill({json:{rows:[],total:0,page:1,page_size:50,summary:{confirmed_offline_seconds:0}}});
   return route.fulfill({json:fixtures[u.pathname]||{}});
  });
  await page.goto(site);await page.locator('.res-card').first().waitFor();
  await page.evaluate(()=>refreshLoRa());
  check(await page.locator('#sosStatusPanel').count()===0,'SOS remains on overview');
  check(!await page.locator('#sosAlert').isVisible(),'Unselected input raised SOS');
  data.buttons[0].state='pressed';data.buttons[0].last_reported_state='pressed';
  await page.evaluate(()=>refreshLoRa());check(await page.locator('#sosAlert').isVisible(),'No cross-page SOS notice');
  await page.locator('#sosAlert').click();await page.locator('[data-sos-choice]').first().waitFor();
  check(await page.locator('[data-sos-state="pressed"]').count()===1,'Wrong SOS selection');
  await page.screenshot({path:path.join(root,'qa/v104-sos-zh.png'),fullPage:true});
  data.buttons[0].state='released';data.buttons[0].last_reported_state='released';
  await page.evaluate(()=>refreshLoRa());check(!await page.locator('#sosAlert').isVisible(),'Release did not restore standby');
  await page.locator('[data-sos-choice="button-2"]').check();await page.evaluate(()=>refreshLoRa());
  check(await page.locator('[data-sos-choice="button-2"]').isChecked(),'Polling discarded unsaved selection');
  await page.locator('[data-sos-choice="button-2"]').uncheck();
  await page.locator('[data-sos-choice="button-1"]').uncheck();await page.locator('#saveSosSelection').click();
  await page.waitForFunction(()=>document.getElementById('sosConfigMessage')?.textContent==='已儲存');
  check(await page.locator('[data-sos-state]').count()===0,'Empty selection not applied');
  await page.evaluate(()=>go('devices'));await page.locator('[data-battery-node]').first().waitFor();
  check(await page.locator('[data-battery-node]').count()===3,'Missing unbound node or relay');
  check((await page.locator('[data-battery-node="1"]').innerText()).includes('3.679 V'),'Voltage missing');
  check((await page.locator('[data-battery-node="1"]').innerText()).includes('水位計 · 流量計'),'Multifunction node not grouped');
  check((await page.locator('[data-battery-node="2"]').innerText()).includes('上次回報'),'Old report shown as current');
  check((await page.locator('[data-battery-node="3"]').innerText()).includes('未有電池回報'),'Missing battery shown as zero');
  check(!await page.evaluate(()=>window.bad),'Unescaped node name');
  check(await page.locator('#sosStatusPanel').count()===0,'SOS remains on device page');
  await page.screenshot({path:path.join(root,'qa/v104-battery-zh.png'),fullPage:true});
  await page.locator('#langBtn').click();await page.getByRole('heading',{name:'Accessory battery & power',exact:true}).waitFor();
  check((await page.locator('#accessoryBatteryPanel').innerText()).includes('USB power'),'English power state missing');
  await page.setViewportSize({width:390,height:844});await page.clock.runFor(350);await page.screenshot({path:path.join(root,'qa/v104-battery-mobile.png'),fullPage:true,animations:'disabled'});
  check(!await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),'Mobile overflow');
  nodes[0].battery_mv=0;nodes[0].usb_power=true;await page.evaluate(()=>refreshLoRa());
  check((await page.locator('[data-battery-node="1"]').innerText()).includes('0.000 V'),'Measured zero hidden');
  await page.evaluate(()=>go('availability'));await page.locator('[data-av-battery]').waitFor();
  await page.locator('[data-av-battery]').click();check(await page.locator('#accessoryBatteryDialog').isVisible(),'Battery details did not open');
  check((await page.locator('#accessoryBatteryDialog').innerText()).includes('0.000 V'),'Wrong detail voltage');
  await page.keyboard.press('Escape');
  check(requests.filter(r=>r.method!=='GET').every(r=>r.method==='PUT'&&r.path==='/api/v1/sos/settings'),'Unexpected write');
  check(!errors.length,errors.join(';'));
  fs.writeFileSync(path.join(root,'qa/v104-ui-result.json'),JSON.stringify({ok:true,checks:18,errors},null,2));
  console.log('Accessory UI: 18 checks passed');
 }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exit(1);});
