const fs=require('fs'),path=require('path');
const {chromium,launchOptions}=require('./browser.cjs');
fs.mkdirSync(path.resolve(__dirname,'../qa'),{recursive:true});
const root=path.resolve(__dirname,'..'),site='https://kfbg-availability.test';
const fixtures=JSON.parse(fs.readFileSync(path.join(root,'tests/fixtures/ui-fixtures.json'),'utf8'));
const now=new Date().toISOString(),before=new Date(Date.now()-3600000).toISOString();
const check=(ok,msg)=>{if(!ok)throw Error(msg);};
let status={role:'admin',started_at:before,checked_at:now,recorder_online:true,summary:{online:2,offline:1,unknown:1},devices:[
 {key:'base',name:'Base',kind:'base',state:'online',reason_zh:'通道正常',reason_en:'Connection ready',active:1,last_contact:now},
 {key:'node:1',name:'Node <script>window.bad=1</script>',kind:'node',state:'online',reason_zh:'近期有通訊',reason_en:'Recent communication',active:1,last_contact:now,offline_after_seconds:null},
 {key:'node:2',name:'Relay 2',kind:'relay',state:'unknown',reason_zh:'回報週期未確認',reason_en:'Reporting interval unconfirmed',active:1,last_contact:before,offline_after_seconds:null},
 {key:'sensor:level',name:'Level test',kind:'level',state:'offline',reason_zh:'最近讀取失敗',reason_en:'Latest reading failed',active:1,last_contact:before,offline_after_seconds:900}
]};
let report={started_at:before,recorder_online:true,total:2,page:1,page_size:50,summary:{recovered:1,open:1,confirmed_offline_seconds:180},rows:[
 {id:2,name:'Level test',kind:'level',status:'open',offline_at:before,recovered_at:null,ended_at:null,reason_zh:'最近讀取失敗',reason_en:'Latest reading failed',confirmed_offline_seconds:60,elapsed_seconds:3600,uncertain:true},
 {id:1,name:'Relay 2',kind:'relay',status:'recovered',offline_at:before,recovered_at:now,reason_zh:'超過平臺監測門檻未有通訊',reason_en:'No communication within monitoring threshold',confirmed_offline_seconds:120,elapsed_seconds:120,uncertain:false}
]};
let failStatus=false,writes=[],queries=[],exportRequests=[];
(async()=>{
 const browser=await chromium.launch(launchOptions);
 try{
  const page=await browser.newPage({viewport:{width:1440,height:1100}}),errors=[];
  page.on('pageerror',e=>errors.push(e.message));
  await page.addInitScript(()=>{window.EventSource=class{constructor(){this.readyState=1;}addEventListener(){}close(){}};});
  await page.clock.install();
  await page.route('**/*',async route=>{
   const url=new URL(route.request().url()),req=route.request();
   if(url.origin!==site)return route.abort();
   if(url.pathname==='/')return route.fulfill({contentType:'text/html',body:fs.readFileSync(path.join(root,'platform/static/app.html'),'utf8')});
   if(url.pathname.startsWith('/static/availability.')||url.pathname.startsWith('/static/accessories.'))return route.fulfill({contentType:url.pathname.endsWith('.js')?'text/javascript':'text/css',body:fs.readFileSync(path.join(root,'platform',url.pathname),'utf8')});
   if(url.pathname==='/api/v1/availability/status')return failStatus?route.abort():route.fulfill({json:status});
   if(url.pathname==='/api/v1/availability/report'){queries.push(url.search);return route.fulfill({json:report});}
   if(url.pathname.endsWith('/policy')){writes.push({url:url.pathname,data:req.postDataJSON()});return route.fulfill({json:{ok:true}});}
   if(url.pathname==='/api/v1/availability/export'){exportRequests.push(url.search);return route.fulfill({body:'test export',headers:{'content-disposition':'attachment; filename="report.csv"'}});}
   if(url.pathname==='/api/v1/lora/status')return route.fulfill({json:{enabled:true,monitor:{online:false},sensors:[],buttons:[]}});
   return fixtures[url.pathname]?route.fulfill({json:fixtures[url.pathname]}):route.fulfill({json:{}});
  });
  await page.goto(site,{waitUntil:'domcontentloaded'});
  await page.evaluate(()=>go('availability'));await page.locator('#av-current tbody tr').first().waitFor();
  check(await page.locator('#av-current tbody tr').count()===4,'Inventory rows missing');
  check(await page.locator('#av-current .av-unknown').count()===1,'Unknown Relay marked incorrectly');
  check((await page.locator('#av-report').innerText()).includes('包含未能確認時段'),'Uncertainty disclosure absent');
  check((await page.locator('#av-report').innerText()).includes('已恢復'),'Recovered event missing');
  check(!await page.evaluate(()=>window.bad),'Device label interpreted as HTML');
  const threshold=page.locator('[data-av-policy="node:1"]');await threshold.fill('45');
  await page.clock.runFor(5100);check(await threshold.inputValue()==='45','Refresh discarded unsaved threshold');
  await page.locator('[data-av-save="node:1"]').click();
  await page.waitForFunction(()=>!Object.hasOwn(AV.dirty,'node:1'));
  check(writes.length===1&&writes[0].data.offline_after_seconds===2700,'Wrong platform threshold write');
  await threshold.fill('0');await page.locator('[data-av-save="node:1"]').click();check(writes.length===1,'Invalid threshold submitted');
  await page.locator('#av-kind').selectOption('level');await page.getByRole('button',{name:'查詢',exact:true}).click();
  await page.waitForFunction(()=>AV.reportQuery.includes('kind=level'));check(queries.at(-1).includes('kind=level'),'Type filter ignored');
  check(decodeURIComponent(queries.at(-1)).includes('+08:00'),'Dates not expressed in HKT');
  await page.screenshot({path:path.join(root,'qa/availability-zh.png'),fullPage:true});
  await page.locator('#langBtn').click();await page.getByRole('heading',{name:'Accessory connectivity',exact:true}).waitFor();
  check(await page.locator('#av-kind').inputValue()==='level','Language toggle discarded report filter');
  check((await page.locator('#av-current').innerText()).includes('Unconfirmed'),'English unknown missing');
  await page.screenshot({path:path.join(root,'qa/availability-en.png'),fullPage:true});
  const download=page.waitForEvent('download');await page.getByRole('button',{name:'CSV ↓',exact:true}).click();await download;
  check(exportRequests[0].includes('format=csv')&&exportRequests[0].includes('kind=level'),'Export filters lost');
  status.role='viewer';await page.evaluate(()=>avRefresh());check(await page.locator('[data-av-policy]').count()===0,'Viewer can edit thresholds');
  failStatus=true;await page.evaluate(()=>avRefresh());
  check(await page.locator('#av-current .av-unknown').count()===4,'Failed refresh left devices green');
  await page.setViewportSize({width:390,height:844});
  await page.clock.runFor(350);
  await page.screenshot({path:path.join(root,'qa/availability-mobile.png'),fullPage:true});
  check(!await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),'Mobile page overflows');
  await page.evaluate(()=>go('overview'));await page.locator('.res-card').first().waitFor();
  check(await page.locator('#loraStatusPanel').count()===0,'LoRa status leaked into overview');
  check(errors.length===0,'Browser exceptions: '+errors.join(';'));
  fs.writeFileSync(path.join(root,'qa/ui-result.json'),JSON.stringify({ok:true,checks:['inventory','unknown','outage and recovery','uncertainty','HTML escaping','unsaved policy preservation','platform-only write','invalid policy','HKT filters','bilingual','CSV filters','viewer permissions','failed fetch unknown','mobile','overview preserved'],errors},null,2));
  console.log('UI checks passed');
 }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exit(1);});
