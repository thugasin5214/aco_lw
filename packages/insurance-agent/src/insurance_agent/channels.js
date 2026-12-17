// Quote channels, insurer coverage, assisted handoff and quote import.
// Uses $, api, tr, text, action, current, draft and render from the page scripts.
let channels=[], channelPick=null, coverageData=null, handoffTask=null;
const kindName={direct_online:['Insurer online','保险公司官网'],comparison:['Comparison site','比价网站'],broker:['Broker','经纪人']};
const basisName={official_site:['Confirmed on official site','官网已核实'],named_partner:['Named partner (partial list)','网站点名的合作公司（不完整）'],inferred:['Inferred mapping · estimate','推断的承保公司 · 估算'],upper_bound:['Upper bound · depends on broker','上限 · 取决于经纪人']};
const pct=v=>Number(v).toFixed(2)+'%';
function link(url,label,parent){const a=text('a',label,parent);a.href=url;a.target='_blank';a.rel='noopener noreferrer';return a;}
async function loadCoverage(){
 const ids=[...channelPick];coverageData=await api('coverage?channels='+encodeURIComponent(ids.join(',')));renderCoverage();
}
function renderCoverage(){
 const c=coverageData;if(!c)return;
 $('coverage-summary').replaceChildren();
 const a=text('div','',$('coverage-summary'),'card');text('small',tr('Confirmed coverage · measured shares','已确认覆盖 · 份额为实测'),a);text('div',pct(c.confirmed_pct),a,'money');text('small',tr('Of Ontario private auto premium, ','安省私家车险保费的占比，')+c.year,a);
 const b=text('div','',$('coverage-summary'),'card');text('small',tr('Including inferred and broker upper bound · estimate','含推断和经纪人上限 · 估算'),b);text('div',pct(c.possible_pct),b,'money');text('small',tr('A single broker reaches only part of this.','单个经纪人只能覆盖其中一部分。'),b);
 $('coverage-groups').replaceChildren();
 for(const g of c.groups.filter(g=>g.share_pct>=0.01)){const row=text('tr','',$('coverage-groups'));text('td',g.group,row);text('td',pct(g.share_pct),row);text('td',pct(g.reached_pct),row);
  const via=[...new Set(g.companies.flatMap(x=>x.channels))];text('td',via.length?via.map(id=>channels.find(p=>p.id===id)?.name||id).join(', '):tr('Not reached','未覆盖'),row);}
 $('coverage-source').textContent=tr('Source: FSRA auto rate approvals database, ','来源：FSRA 车险费率审批数据库，')+c.year+tr(' shares, fetched ',' 年份额，获取于 ')+c.fetched_on+'. '+tr('Home insurance: no public per-insurer share; channels list home where offered.','房险：没有公开的按公司份额数据，只标出各渠道是否提供房险。');
}
function renderChannels(){
 $('channel-list').replaceChildren();$('provider').replaceChildren();
 for(const p of channels){
  const row=text('div','',$('channel-list'),'row');row.style.margin='6px 0';
  const box=document.createElement('input');box.type='checkbox';box.checked=channelPick.has(p.id);box.id='ch-'+p.id;
  box.onchange=()=>{box.checked?channelPick.add(p.id):channelPick.delete(p.id);try{localStorage.setItem('insurance-channels',JSON.stringify([...channelPick]));}catch{}loadCoverage().catch(e=>$('error').textContent=e.message);};
  const label=document.createElement('label');label.htmlFor=box.id;label.textContent=p.name;row.append(box,label);
  text('span',tr(...kindName[p.kind]),row,'badge');text('small',tr(...basisName[p.basis]),row);
  if(p.lines.includes('home'))text('small',tr('auto + home','车险 + 房险'),row);
  link(p.url,tr('Open official site','打开官网'),row);
  if(p.note)text('small',tr(p.note,p.note_zh),row);
  const o=text('option',p.name,$('provider'));o.value=p.id;
 }
 $('provider').onchange=fillQuoteDefaults;fillQuoteDefaults();
}
function fillQuoteDefaults(){const p=channels.find(x=>x.id===$('provider').value);if(!p)return;$('q-insurer').value=p.kind==='direct_online'?p.name:'';$('q-url').value=p.url;}
function flatten(value,prefix='',out=[]){
 if(Array.isArray(value)){value.forEach((v,i)=>flatten(v,`${prefix}[${i+1}]`,out));}
 else if(value&&typeof value==='object'){for(const [k,v] of Object.entries(value))flatten(v,prefix?prefix+'.'+k:k,out);}
 else if(value!==''&&value!==null&&value!==undefined)out.push([prefix,String(value)]);
 return out;
}
function renderHandoff(){
 const view=$('handoff-view');view.replaceChildren();if(!handoffTask)return;
 const p=handoffTask.provider, c=handoffTask.case;
 const head=text('p','',view);text('strong',p.name+' · ',head);link(p.url,tr('Open the official quote page','打开官方询价页面'),head);
 text('p',tr('Answer only what the site asks; if it asks something not listed here, answer it yourself and do not guess. Stop before payment, binding or cancelling anything.','只回答网站提出的问题；这里没有的问题请自己如实回答，不要猜。不要付款、投保或取消任何保单。'),view);
 const table=text('table','',view), body=text('tbody','',table);
 for(const [k,v] of [...flatten(c.profile),...flatten({coverage:c.scenario})]){const row=text('tr','',body);text('td',k,row);text('td',v,row);}
}
function amountChips(list){
 $('quote-amounts').replaceChildren();
 for(const a of list){const b=text('button','$'+a.amount_cad+(a.period_hint?' · '+(a.period_hint==='annual'?tr('per year','每年'):tr('per month','每月')):''),$('quote-amounts'));b.type='button';b.title=a.source;
  b.onclick=()=>{$('q-total').value=a.amount_cad;if(a.period_hint)$('q-plan').value=a.period_hint;};}
 if(!list.length)text('small',tr('No dollar amounts found; enter the total yourself.','未找到金额，请自己填写总额。'),$('quote-amounts'));
}
async function refreshResults(){const r=await api('cases/'+current.id);render(await api('cases/'+current.id+'/comparison'),r.quotes,[],false,[],r.case.scenario);}
function requireCase(){if(!current)throw Error(tr('Save your latest information as a quote profile first.','请先把最新资料保存为询价案例。'));}
action('handoff',async()=>{requireCase();if(draft.synthetic)throw Error(tr('Demo information cannot be shared for real quotes.','演示资料不能用于真实询价交接。'));
 handoffTask=await api('cases/'+current.id+'/handoffs','POST',{provider:$('provider').value,profile_revision:current.plan.profile_revision,consent:$('consent').checked});
 $('task').textContent=JSON.stringify(handoffTask,null,2);renderHandoff();});
action('read-quote',async()=>{
 const file=$('quote-image').files[0];if(!file)throw Error(tr('Choose a screenshot first.','请先选择截图。'));if(file.size>10*1024*1024)throw Error(tr('Image must be under 10 MB.','图片不能超过 10 MB。'));
 const mime=file.type||(/\.hei[cf]$/i.test(file.name)?'image/heic':'application/octet-stream');
 const response=await fetch('/api/quote-evidence/image',{method:'POST',headers:{'Content-Type':mime,'X-Insurance-Client':'local-ui'},body:file});const r=await response.json();
 if(!response.ok)throw Error(tr('Could not recognize this screenshot locally. Enter the numbers yourself.','本机未能识别这张截图，请手动填写。'));
 $('q-evidence').value=r.text;amountChips(r.amounts);});
action('import',async()=>{requireCase();
 const total=$('q-total').value.trim().replace(/[$,\s]/g,'');if(!/^\d+(\.\d{1,2})?$/.test(total))throw Error(tr('Enter the first-year total in CAD.','请填写首年总额（加元）。'));
 if(!$('q-evidence').value.trim())throw Error(tr('Add evidence: recognized text or your notes.','请填写证据：识别文字或你的记录。'));
 const kind=$('q-kind').value, days=Math.min(120,Math.max(1,Number($('q-days').value)||30)), now=new Date();
 const r=await api('cases/'+current.id), scenario=r.case.scenario, same=$('q-same').checked;
 const quote={id:`${$('provider').value}-${kind}-${now.getTime()}`,provider:$('provider').value,insurer:$('q-insurer').value.trim()||channels.find(x=>x.id===$('provider').value).name,
  profile_revision:current.plan.profile_revision,kind,status:'quoted',effective_date:r.case.profile.effective_date,total_payable:total,
  all_costs_confirmed:$('q-costs').checked,payment_plan:$('q-plan').value,standalone:kind!=='bundle'&&$('q-standalone').checked,conditions_confirmed:$('q-conditions').checked,
  auto:same&&kind!=='home'?scenario.auto:{},home:same&&kind!=='auto'?scenario.home:{},observed_at:now.toISOString(),expires_at:new Date(now.getTime()+days*864e5).toISOString(),
  source_url:$('q-url').value.trim(),evidence:$('q-evidence').value.trim().slice(0,4000)};
 await api('cases/'+current.id+'/quotes','POST',quote);await refreshResults();});
action('import-json',async()=>{requireCase();await api('cases/'+current.id+'/quotes','POST',JSON.parse($('quote').value));await refreshResults();});
$('lang').addEventListener('change',()=>{if(channels.length){const v=$('provider').value;renderChannels();$('provider').value=v;renderCoverage();renderHandoff();}});
(async()=>{try{channels=await api('providers');
 let saved=null;try{saved=JSON.parse(localStorage.getItem('insurance-channels')||'null');}catch{}
 channelPick=new Set(Array.isArray(saved)?saved.filter(id=>channels.some(p=>p.id===id)):channels.filter(p=>p.kind==='direct_online').map(p=>p.id));
 renderChannels();await loadCoverage();}catch(e){$('error').textContent=e.message;}})();
