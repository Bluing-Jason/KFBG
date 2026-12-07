/* Device-reported voltage and USB presence, never inferred SOC/charging. */
let SOS_SETTINGS=null,SOS_CONFIG_DIRTY=false;
function sosButtons(data){return (data?.buttons||[]).filter(b=>b.sos_enabled===true);}
function accessoryName(n){return n.alias||((n.role==='relay'?'Relay ':'Node ')+n.node_num);}
function batteryMarkup(n,compact=false){
  if(!n)return `<span class="battery-muted">${loraWord('未有電池回報','No battery report')}</span>`;
  const mv=Number.isInteger(n.battery_mv)&&n.battery_mv>=0&&n.battery_mv<=32767?n.battery_mv:null;
  const usb=typeof n.usb_power==='boolean'?n.usb_power:null;
  if(mv===null&&usb===null)return `<span class="battery-muted">${loraWord('未有電池回報','No battery report')}</span>`;
  const state=LORA_VIEW?.client_error?'last_known':n.battery_state;
  const voltage=mv===null?loraWord('電壓未回報','Voltage unavailable'):(mv/1000).toFixed(3)+' V';
  const power=usb===true?loraWord('USB 供電','USB power'):usb===false?loraWord('未接 USB','USB absent'):loraWord('USB 狀態未回報','USB status unavailable');
  const prefix=state==='last_known'?loraWord('上次回報','Last report'):state==='time_unknown'?loraWord('回報時間不詳','Report time unknown'):loraWord('回報時間','Reported');
  if(compact)return `<span class="battery-value ${state==='reported'?'':'battery-muted'}">${voltage}${usb===true?' · USB':''}${state==='last_known'?' · '+loraWord('上次回報','Last report'):state==='time_unknown'?' · '+loraWord('時間不詳','Undated'):''}</span>`;
  return `<div class="battery-reading ${state==='reported'?'':'battery-muted'}"><strong>${voltage}</strong><span>${power}</span><small>${prefix}${n.battery_received_at?' · '+loraTime(n.battery_received_at):''}</small></div>`;
}
function batteryPanel(data){
  const nodes=[...(data?.nodes||[])].sort((a,b)=>(a.role==='relay')-(b.role==='relay')||a.node_num-b.node_num);
  return `<div class="lora-head"><h3>${loraWord('配件電池及供電','Accessory battery & power')}</h3><button class="back-btn" onclick="refreshLoRa()">${loraWord('重新整理','Refresh')}</button></div>
    <div class="lora-scroll"><table class="dev battery-table"><thead><tr><th>${loraWord('配件','Accessory')}</th><th>${loraWord('類型／用途','Type / use')}</th><th>${loraWord('在線狀態','Connection')}</th><th>${loraWord('電池／供電','Battery / power')}</th><th>${loraWord('最後通訊（香港時間）','Last contact (HKT)')}</th></tr></thead><tbody>${nodes.map(n=>{
      const recent=!data.client_error&&n.connection_state==='online';
      const uses=[...new Set((data.sensors||[]).filter(s=>s.node_num===n.node_num).map(s=>s.model==='water_meter'?loraWord('流量計','Flow meter'):s.model==='ultrasonic_level'?loraWord('水位計','Level meter'):loraWord('感應器','Sensor')))];
      if(sosButtons(data).some(b=>b.node_num===n.node_num))uses.push('SOS');
      return `<tr data-battery-node="${meshEscape(n.node_num)}"><td><strong>${meshEscape(accessoryName(n))}</strong></td><td>${n.role==='relay'?'Relay':n.role==='node'?'Node':loraWord('類型未回報','Type unavailable')}${uses.length?'<div class="sig">'+uses.join(' · ')+'</div>':''}</td><td>${loraBadge(recent?loraWord('在線','Online'):loraWord('未能確認','Unconfirmed'),recent?'ok':'warn')}</td><td>${batteryMarkup(n)}</td><td>${loraTime(n.last_heard_at)}</td></tr>`;
    }).join('')||`<tr><td colspan="5">${loraWord('尚未取得配件回報。','Accessory reports have not been received.')}</td></tr>`}</tbody></table></div>
    <p class="lora-note">${loraWord('顯示設備回報的電池電壓及當時 USB 狀態；未提供電量百分比或充電狀態。電池按設備回報更新，並非每次刷新重新量度。','Shows reported battery voltage and USB presence at that time; charge percentage and charging status are not supplied. Page refreshes do not take a new battery measurement.')}</p>`;
}
function batteryPanelShell(){return `<section class="panel accessory-panel" id="accessoryBatteryPanel">${batteryPanel(LORA_VIEW)}</section>`;}
function openAccessoryBattery(key){
  const n=AV.status?.devices.find(d=>d.key===key)?.battery;
  const dialog=$('#accessoryBatteryDialog');if(!n||!dialog)return;
  dialog.innerHTML=`<div class="lora-head"><h3>${meshEscape(accessoryName(n))}</h3><button class="back-btn" onclick="document.getElementById('accessoryBatteryDialog').close()">${loraWord('關閉','Close')}</button></div>${batteryMarkup(n)}<p class="lora-note">${loraWord('最後通訊：','Last contact: ')}${loraTime(n.last_heard_at)}</p>`;
  dialog.showModal();
}
async function renderSOS(){
  $('#main').innerHTML=`<div class="page-head"><h1>${loraWord('SOS 緊急求助','SOS emergency assistance')}</h1><button class="back-btn" onclick="go('overview')">${loraWord('返回總覽','Back to overview')}</button></div>${sosPanelShell()}<div id="sosConfigPanel"></div>`;
  refreshLoRa();
  try{
    const settings=await API._get('/api/v1/sos/settings');
    if(currentPage!=='sos')return;
    SOS_SETTINGS=settings;SOS_CONFIG_DIRTY=false;paintSOSConfig();
  }catch(e){if(currentPage==='sos')$('#sosConfigPanel').textContent=loraWord('未能載入 SOS 顯示設定。','SOS display settings could not be loaded.');}
}
function paintSOSConfig(){
  const panel=$('#sosConfigPanel');if(!panel||SOS_SETTINGS?.role!=='admin'||SOS_CONFIG_DIRTY)return;
  const choices=new Map((LORA_VIEW?.buttons||[]).map(b=>[b.button_id,b]));
  for(const id of SOS_SETTINGS.button_ids||[])if(!choices.has(id))choices.set(id,{button_id:id,name:loraWord('目前清單未列出的輸入','Input not currently listed')});
  panel.innerHTML=`<section class="panel accessory-panel"><h3>${loraWord('SOS 顯示設定','SOS display settings')}</h3><p class="lora-note">${loraWord('只選擇實際用作 SOS 的按鍵輸入。這只更改平臺顯示，不修改 Node、接線或設備參數。','Select only the button inputs used for SOS. This changes the platform display only, not Nodes, wiring or device parameters.')}</p><div class="sos-choices">${[...choices.values()].map(b=>`<label><input type="checkbox" data-sos-choice="${meshEscape(b.button_id)}" ${(SOS_SETTINGS.button_ids||[]).includes(b.button_id)?'checked':''} onchange="SOS_CONFIG_DIRTY=true"> <span>${meshEscape(b.name||b.button_id)}${b.node_alias?' · '+meshEscape(b.node_alias):''}</span></label>`).join('')||loraWord('目前未有按鍵輸入。','No button inputs currently available.')}</div><button class="back-btn" id="saveSosSelection" onclick="saveSOSSelection()">${loraWord('儲存顯示設定','Save display settings')}</button><span id="sosConfigMessage" role="status"></span></section>`;
}
async function saveSOSSelection(){
  const ids=[...document.querySelectorAll('[data-sos-choice]:checked')].map(el=>el.dataset.sosChoice);
  const button=$('#saveSosSelection');button.disabled=true;
  try{
    await postJSON('/api/v1/sos/settings',{button_ids:ids},'PUT');
    SOS_SETTINGS.button_ids=ids;SOS_CONFIG_DIRTY=false;
    await refreshLoRa();paintSOSConfig();
    $('#sosConfigMessage').textContent=loraWord('已儲存','Saved');
  }catch(e){$('#sosConfigMessage').textContent=loraWord('儲存失敗，請重試。','Save failed. Please retry.');}
  finally{if(button.isConnected)button.disabled=false;}
}
function paintSOSNotice(data){
  const buttons=sosButtons(data),available=!data?.client_error&&data?.monitor?.online&&data?.base?.connected&&data?.buttons_query?.ok;
  const active=buttons.filter(b=>available&&(b.state==='pressed'||(SOS_NEW.get(b.button_id)||0)>performance.now()));
  const uncertain=buttons.filter(b=>!available&&b.last_reported_state==='pressed');
  const notice=$('#sosAlert'),badge=$('#sosNavCount');
  if(notice){notice.hidden=!active.length&&!uncertain.length;notice.textContent=active.length?loraWord('SOS 緊急求助已觸發 · 查看詳情 →','SOS activated · View details →'):loraWord('SOS 狀態待確認 · 上次回報已觸發 →','SOS unconfirmed · Last report was activated →');}
  if(badge){badge.hidden=!active.length&&!uncertain.length;badge.textContent=String(active.length||uncertain.length);}
}
