/* Observed accessory connectivity. All policy writes affect the platform only. */
let AV={from:'',to:'',device:'',kind:'',state:'',page:1,devices:[],role:'viewer',dirty:{},timer:null,version:0,status:null,report:null,reportQuery:'',reportAt:0};
function avKind(k){return ({base:loraWord('Base 通道','Base connection'),node:'Node',relay:'Relay',level:loraWord('水位計','Level meter'),flow:loraWord('流量計','Flow meter'),button:'SOS',sensor:loraWord('感應器','Sensor')})[k]||k;}
function avDuration(seconds){
  let s=Math.max(0,Math.floor(seconds||0)),d=Math.floor(s/86400),h=Math.floor(s%86400/3600),m=Math.floor(s%3600/60);
  return [d?d+loraWord('日','d'):'',h?h+loraWord('時','h'):'',m?m+loraWord('分','m'):'',(s%60)+loraWord('秒','s')].filter(Boolean).join(' ');
}
function avState(d){
  if(d.state==='unknown')return `<span class="av-unknown"><i></i>${loraWord('未能確認','Unconfirmed')}</span>`;
  const label=d.state==='online'?loraWord('在線','Online'):['level','flow','sensor'].includes(d.kind)?loraWord('讀取中斷','Reading interrupted'):loraWord('離線','Offline');
  return loraBadge(label,d.state==='online'?'ok':'crit');
}
function avReadFilters(){
  for(const k of ['from','to','device','kind','state']){const el=$('#av-'+k);if(el)AV[k]=el.value;}
}
function avQS(){
  const q=new URLSearchParams({from:AV.from+'T00:00:00+08:00',to:AV.to+'T23:59:59.999+08:00',device:AV.device,kind:AV.kind,state:AV.state,page:AV.page,page_size:50});
  return q.toString();
}
async function renderAvailability(){
  clearTimeout(AV.timer);AV.version++;const version=AV.version;
  if(!AV.to){const d=new Date();AV.to=d.toLocaleDateString('en-CA',{timeZone:'Asia/Hong_Kong'});d.setUTCDate(d.getUTCDate()-6);AV.from=d.toLocaleDateString('en-CA',{timeZone:'Asia/Hong_Kong'});}
  $('#main').innerHTML=`<div class="av-page">
    <div class="page-head"><h1>${loraWord('配件連線及離線報表','Accessory connectivity')}</h1><button class="back-btn" onclick="go('devices')">${loraWord('設備狀態','Device Health')}</button></div>
    <section class="panel"><div class="lora-head"><h3>${loraWord('目前在線狀態','Current connectivity')}</h3><button class="back-btn" onclick="avRefresh()">${loraWord('重新整理','Refresh')}</button></div>
      <div id="av-meta" class="muted"></div><div id="av-summary" class="av-summary"></div><div id="av-status-error" class="av-error" role="status"></div>
      <div id="av-current" class="av-scroll"></div>
      <p class="lora-note">${loraWord('每 5 秒更新。Node／Relay 回報週期未確認時，舊訊號只顯示「未能確認」。感應器的「讀取中斷」不代表設備斷電；SOS 只確認節點通訊，不能自檢按鍵線路。','Updates every 5 seconds. Old Node / Relay contact remains unconfirmed until a monitoring threshold is set. Reading interruptions do not prove loss of power. SOS status confirms node communication, not button wiring.')}</p>
      <details id="av-policy-help"><summary class="muted">${loraWord('監測門檻說明','About monitoring thresholds')}</summary><p class="lora-note">${loraWord('Node／Relay 門檻只影響平臺離線判斷，不修改設備或回報週期。留空代表未設定；最近 15 分鐘有通訊可顯示在線，其餘保守顯示未能確認。確認現場回報週期後，管理員才設定門檻。水位及流量以最近 15 分鐘成功讀數及最近失敗判斷。','Node / Relay thresholds change platform judgments only; they do not change devices or reporting intervals. Blank means unset: communication in the last 15 minutes is recent; older contact remains unconfirmed. Administrators can set a threshold after confirming the reporting interval. Sensors use successful readings within 15 minutes and the latest failure.')}</p></details>
    </section>
    <section class="panel"><h3>${loraWord('離線／讀取中斷與恢復記錄','Outage and recovery records')}</h3>
      <p class="lora-note">${loraWord('由監測啟用後開始記錄，時間為香港時間。「觀測中斷時長」不包含未能確認時段；「總經過時間」為發現中斷至恢復／目前的跨度。這是平臺觀測時間，並非精確斷電時間。','Records start when monitoring is enabled. All times are HKT. Observed interruption duration excludes unconfirmed periods; elapsed time spans detection to recovery / now. These are platform observations, not exact power-off times.')}</p>
      <div class="av-filters">
        <label>${loraWord('開始日期','From')}<input id="av-from" type="date" value="${meshEscape(AV.from)}"></label><label>${loraWord('結束日期','To')}<input id="av-to" type="date" value="${meshEscape(AV.to)}"></label>
        <label>${loraWord('配件','Accessory')}<select id="av-device"><option value="">${loraWord('全部配件','All accessories')}</option></select></label>
        <label>${loraWord('類型','Type')}<select id="av-kind"><option value="">${loraWord('全部類型','All types')}</option>${['base','node','relay','level','flow','button','sensor'].map(k=>`<option value="${k}" ${AV.kind===k?'selected':''}>${avKind(k)}</option>`).join('')}</select></label>
        <label>${loraWord('記錄狀態','Record status')}<select id="av-state"><option value="">${loraWord('全部狀態','All statuses')}</option>${[['open','未恢復','Open'],['recovered','已恢復','Recovered'],['ended','已結束（非恢復）','Ended without recovery']].map(([k,zh,en])=>`<option value="${k}" ${AV.state===k?'selected':''}>${loraWord(zh,en)}</option>`).join('')}</select></label>
        <button class="back-btn" onclick="avRun(1)">${loraWord('查詢','Search')}</button><button class="back-btn" onclick="avExport('csv')">CSV ↓</button><button class="back-btn" onclick="avExport('xlsx')">XLSX ↓</button>
      </div>
      <div id="av-report-error" class="av-error" role="status"></div><div id="av-report-summary" class="muted"></div><div id="av-report" class="av-scroll" style="margin-top:10px"></div>
      <div class="av-pager"><button id="av-prev" class="back-btn" onclick="avRun(AV.page-1)">← ${loraWord('上一頁','Previous')}</button><span id="av-page"></span><button id="av-next" class="back-btn" onclick="avRun(AV.page+1)">${loraWord('下一頁','Next')} →</button></div>
    </section></div>`;
  for(const k of ['from','to','device','kind','state'])$('#av-'+k).addEventListener('change',avReadFilters);
  await avRefresh(version);if(currentPage==='availability'&&version===AV.version)await avRun(AV.page);
}
function avPaintStatus(d){
  AV.devices=d.devices;AV.role=d.role;AV.status=d;
  $('#av-meta').textContent=loraWord('監測開始：','Monitoring since: ')+avPlainTime(d.started_at)+' · '+loraWord('最後更新：','Updated: ')+avPlainTime(d.checked_at);
  $('#av-status-error').textContent=d.recorder_online?'':loraWord('狀態記錄服務未更新，所有配件暫列未能確認。','Recorder is stale; accessory status is unconfirmed.');
  $('#av-summary').innerHTML=[['online','在線','Online','var(--ok)'],['offline','離線／讀取中斷','Offline / interrupted','var(--crit)'],['unknown','未能確認','Unconfirmed','var(--warn)']].map(([k,zh,en,c])=>`<span><b style="color:${c}">${d.summary[k]}</b>${loraWord(zh,en)}</span>`).join('');
  // Refreshing status never discards an unsaved monitoring threshold.
  const focused=document.activeElement?.dataset.avPolicy,selection=focused?document.activeElement.selectionStart:null;
  $('#av-current').innerHTML=`<table class="dev"><thead><tr><th>${loraWord('配件','Accessory')}</th><th>${loraWord('類型','Type')}</th><th>${loraWord('狀態','Status')}</th><th>${loraWord('最後通訊／成功讀數（香港時間）','Last contact / successful reading (HKT)')}</th><th>${loraWord('判斷依據','Evidence')}</th><th>${loraWord('平臺監測門檻','Platform threshold')}</th></tr></thead><tbody>${d.devices.map(v=>{
    const editable=d.role==='admin'&&['node','relay'].includes(v.kind),value=AV.dirty[v.key]??(v.offline_after_seconds==null?'':String(v.offline_after_seconds/60));
    return `<tr data-av-key="${meshEscape(v.key)}"><td><b>${meshEscape(v.name)}</b>${v.battery?`<div><button class="battery-link" data-av-battery="${meshEscape(v.key)}">${batteryMarkup(v.battery,true)}</button></div>`:''}${!v.active?`<div class="muted">${loraWord('未在目前清單','Not currently listed')}</div>`:''}</td><td>${avKind(v.kind)}</td><td>${avState(v)}</td><td>${loraTime(v.last_contact)}</td><td class="muted">${meshEscape(LANG==='en'?v.reason_en:v.reason_zh)}</td><td>${editable?`<div class="av-policy"><input aria-label="${meshEscape(v.name)} ${loraWord('監測門檻（分鐘）','threshold (minutes)')}" data-av-policy="${meshEscape(v.key)}" class="av-threshold" type="number" min="1" max="10080" step="1" placeholder="—" value="${meshEscape(value)}"><span class="muted">${loraWord('分鐘','min')}</span><button class="back-btn" data-av-save="${meshEscape(v.key)}">${loraWord('儲存','Save')}</button></div>`:v.offline_after_seconds!=null?v.offline_after_seconds/60+loraWord(' 分鐘',' min'):['node','relay'].includes(v.kind)?loraWord('未設定','Unset'):v.kind==='button'?loraWord('跟隨節點','Follows node'):loraWord('持續 15 秒未能連接','15 s persistent failure')}</td></tr>`;
  }).join('')||`<tr><td colspan="6">${loraWord('尚未收到設備清單','No inventory received yet')}</td></tr>`}</tbody></table>`;
  document.querySelectorAll('[data-av-policy]').forEach(el=>{el.addEventListener('input',()=>{AV.dirty[el.dataset.avPolicy]=el.value;});if(el.dataset.avPolicy===focused){el.focus();if(selection!=null&&el.type!=='number')el.setSelectionRange(selection,selection);}});
  document.querySelectorAll('[data-av-save]').forEach(el=>el.onclick=()=>avSave(el.dataset.avSave));
  document.querySelectorAll('[data-av-battery]').forEach(el=>el.onclick=()=>openAccessoryBattery(el.dataset.avBattery));
  const select=$('#av-device'),old=select.value||AV.device;
  select.innerHTML=`<option value="">${loraWord('全部配件','All accessories')}</option>`+d.devices.map(v=>`<option value="${meshEscape(v.key)}">${meshEscape(v.name)} (${avKind(v.kind)})</option>`).join('');
  select.value=old;
}
function avPlainTime(t){return t?new Date(t).toLocaleString(LANG==='en'?'en-GB':'zh-HK',{timeZone:'Asia/Hong_Kong',hour12:false}):'—';}
async function avRefresh(version=AV.version){
  clearTimeout(AV.timer);if(currentPage!=='availability'||version!==AV.version)return;
  try{const d=await API._get('/api/v1/availability/status');if(currentPage==='availability'&&version===AV.version){avPaintStatus(d);if(AV.report&&AV.reportQuery===avQS()&&Date.now()-AV.reportAt>15000)await avRun(AV.page);}}
  catch(e){if(currentPage==='availability'&&version===AV.version){
    if(AV.status){const d=structuredClone(AV.status);d.recorder_online=false;d.devices.forEach(v=>{v.state='unknown';if(v.battery&&v.battery.battery_state==='reported')v.battery.battery_state='last_known';v.reason_zh='平臺未能取得最新狀態';v.reason_en='Platform cannot retrieve current status';});d.summary={online:0,offline:0,unknown:d.devices.filter(v=>v.active).length};avPaintStatus(d);}
    $('#av-status-error').textContent=loraWord('未能更新狀態，暫列未能確認；請稍後重試。','Cannot refresh status; connectivity is unconfirmed. Please retry.');}}
  finally{if(currentPage==='availability'&&version===AV.version)AV.timer=setTimeout(()=>avRefresh(version),5000);}
}
async function avSave(key){
  const input=[...document.querySelectorAll('[data-av-policy]')].find(el=>el.dataset.avPolicy===key);if(!input)return;
  const text=input.value.trim(),minutes=Number(text);
  if(text!==''&&(!Number.isInteger(minutes)||minutes<1||minutes>10080)){toast(loraWord('請輸入 1–10080 分鐘，或留空','Enter 1–10080 minutes, or leave blank'));return;}
  try{await postJSON('/api/v1/availability/devices/'+encodeURIComponent(key)+'/policy',{offline_after_seconds:text===''?null:minutes*60},'PUT');delete AV.dirty[key];toast(loraWord('平臺監測門檻已儲存','Platform monitoring threshold saved'));await avRefresh();}
  catch(e){toast(loraWord('未能儲存監測門檻','Could not save monitoring threshold'));}
}
async function avRun(page=1){
  avReadFilters();AV.page=Math.max(1,page);const version=AV.version;
  if(!AV.from||!AV.to||AV.from>AV.to){$('#av-report-error').textContent=loraWord('請選擇有效的日期範圍','Choose a valid date range');return;}
  const query=avQS();$('#av-report-error').textContent='';
  try{const d=await API._get('/api/v1/availability/report?'+query);if(currentPage!=='availability'||version!==AV.version||query!==avQS())return;AV.report=d;AV.reportQuery=query;AV.reportAt=Date.now();avPaintReport(d);}
  catch(e){if(currentPage==='availability'&&version===AV.version)$('#av-report-error').textContent=loraWord('未能載入報表；日期範圍最多 366 日，請稍後重試。','Cannot load report. Maximum range is 366 days. Please retry.');}
}
function avPaintReport(d){
  $('#av-report-summary').textContent=loraWord('記錄 ','Records ')+d.total+' · '+loraWord('已恢復 ','Recovered ')+d.summary.recovered+' · '+loraWord('未恢復 ','Open ')+d.summary.open+' · '+loraWord('範圍內觀測中斷合計：','Observed interruption in range: ')+avDuration(d.summary.confirmed_offline_seconds)+(d.recorder_online?'':' · '+loraWord('監測未更新','Recorder stale'));
  $('#av-report').innerHTML=`<table class="dev"><thead><tr>${[['配件','Accessory'],['離線／中斷時間','Detected at'],['恢復時間','Recovered at'],['觀測中斷時長','Observed interruption'],['總經過時間','Elapsed'],['記錄狀態','Record status']].map(([zh,en])=>`<th>${loraWord(zh,en)}</th>`).join('')}</tr></thead><tbody>${d.rows.map(r=>`<tr><td><b>${meshEscape(r.name)}</b><div class="muted">${avKind(r.kind)} · ${meshEscape(LANG==='en'?r.reason_en:r.reason_zh)}</div></td><td>${loraTime(r.offline_at)}</td><td>${loraTime(r.recovered_at)}${r.status==='ended'?`<div class="muted">${loraWord('結束：','Ended: ')}${loraTime(r.ended_at)}</div>`:''}</td><td>${avDuration(r.confirmed_offline_seconds)}${r.uncertain?`<div class="muted">${loraWord('包含未能確認時段（已扣除）','Unconfirmed periods excluded')}</div>`:''}</td><td>${avDuration(r.elapsed_seconds)}</td><td>${r.status==='recovered'?loraBadge(loraWord('已恢復','Recovered'),'ok'):r.status==='ended'?loraWord('已結束（非恢復）','Ended without recovery'):r.uncertain?`<span class="av-unknown"><i></i>${loraWord('未能確認恢復','Recovery unconfirmed')}</span>`:loraBadge(loraWord('未恢復','Open'),'crit')}${r.end_reason==='policy_changed'?`<div class="muted">${loraWord('監測門檻已更改','Threshold changed')}</div>`:''}</td></tr>`).join('')||`<tr><td colspan="6" class="muted" style="padding:24px">${loraWord('所選時段沒有已記錄的離線／讀取中斷。監測開始：','No recorded outages / reading interruptions in this range. Monitoring started: ')}${loraTime(d.started_at)}</td></tr>`}</tbody></table>`;
  const pages=Math.max(1,Math.ceil(d.total/d.page_size));$('#av-page').textContent=d.page+' / '+pages;$('#av-prev').disabled=d.page<=1;$('#av-next').disabled=d.page>=pages;
}
async function avExport(fmt){
  avReadFilters();const el=$('#av-report-error');el.textContent='';
  try{const r=await fetch('/api/v1/availability/export?'+avQS()+'&format='+fmt);if(!r.ok)throw new Error('export');const blob=await r.blob(),url=URL.createObjectURL(blob),a=document.createElement('a');a.href=url;a.download='kfbg-connectivity-'+AV.from+'-'+AV.to+'.'+fmt;a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);}
  catch(e){if(el.isConnected)el.textContent=loraWord('匯出失敗，請縮短日期範圍或重新登入後重試。','Export failed. Try a shorter range or sign in again.');}
}
