// Approval-gated autofill panel. Uses $, api, tr, text, action, current, draft, channels,
// amountChips and fillQuoteDefaults from the other page scripts.
let afRun=null, afView=null, afTimer=null, afShown='', afCaptured='';
const afStates={starting:['Opening the site…','正在打开网站…'],working:['Working on the site…','正在网站上操作…'],awaiting_approval:['Waiting for your approval','等待你批准'],blocked_offsite:['Stopped: another website','已暂停：要去其他网站'],stopped:['Stopped','已停止'],error:['Error','出错']};
const afSources={profile:['Your profile','你的资料'],remembered:['Your earlier answer','你之前的回答'],ask:['Needs your answer','需要你填写'],consent:['Consent · your decision','同意项 · 需你决定'],already_filled:['Already on the page','页面上已有'],choose:['Pick one','请选择一项']};
function afPoll(){clearTimeout(afTimer);if(!afRun)return;afTimer=setTimeout(async()=>{try{afView=await api('autofill/'+afRun);afRender();}catch(e){$('af-alert').textContent=e.message;}if(afView&&!['stopped','error'].includes(afView.state))afPoll();},1200);}
function afInput(p){
 let el;
 if(p.kind==='select'||p.kind==='radio'||p.kind==='listbox'){el=document.createElement('select');text('option','—',el).value='';for(const o of p.options){const opt=text('option',o.label,el);opt.value=o.label;}el.value=p.value??'';}
 else if(p.kind==='checkbox'||p.kind==='switch'){el=document.createElement('select');text('option','—',el).value='';text('option',tr('Tick','勾选'),el).value='true';text('option',tr('Untick','不勾选'),el).value='false';el.value=p.value===true?'true':p.value===false?'false':'';}
 else {el=document.createElement('input');el.value=p.value??'';}
 el.dataset.field=p.field;el.setAttribute('aria-label',p.label);return el;
}
function afRender(){
 const v=afView;if(!v)return;$('autofill').hidden=false;
 $('af-title').textContent=v.provider.name;$('af-state').textContent=tr(...(afStates[v.state]||[v.state,v.state]));
 $('af-url').textContent=v.url?(v.title||'')+' · '+v.url:'';
 const alerts=[];
 if(v.message)alerts.push(v.message);
 if(v.refused)alerts.push(tr('The site refused the automated browser. Continue by hand in the window, or use another channel.','网站拒绝了自动浏览器。请在窗口里手动继续，或换一个渠道。'));
 if(v.captcha)alerts.push(tr('The site shows a verification check. Complete it in the browser window, then re-read the page.','网站出现了人机验证。请在浏览器窗口里完成，然后点“重新读取页面”。'));
 if(v.login)alerts.push(tr('The site asks you to sign in. Do it yourself in the window, then re-read the page.','网站要求登录。请你自己在窗口里登录，然后点“重新读取页面”。'));
 if(v.looks_like_quote)alerts.push(tr('This page looks like a quote result. Use it as quote evidence, then import below.','此页像是报价结果。点“把此页作为报价证据”，再在下方导入。'));
 $('af-alert').replaceChildren();for(const a of alerts)text('p',a,$('af-alert'));
 if(v.state==='blocked_offsite'&&v.pending_host){const p=text('p',tr('The page wants to go to ','页面要跳转到 ')+v.pending_host+tr('. Your information could go to that site. Allow it?','。你的资料可能会发给这个网站。允许吗？'),$('af-alert'));const b=text('button',tr('Allow this site','允许此网站'),p);b.onclick=()=>api('autofill/'+afRun+'/allow-host','POST',{host:v.pending_host}).then(afPoll).catch(e=>$('af-alert').textContent=e.message);}
 if(v.capture&&v.capture.at!==afCaptured){afCaptured=v.capture.at;$('q-evidence').value=v.capture.text.slice(0,4000);$('q-url').value=v.capture.url;amountChips(v.capture.amounts);}
 if(v.screenshot)$('af-shot').src='data:image/jpeg;base64,'+v.screenshot;
 const ready=v.state==='awaiting_approval';
 for(const id of ['af-approve','af-refresh','af-capture'])$(id).disabled=!ready&&id!=='af-refresh';
 $('af-refresh').disabled=['stopped','error','working','starting'].includes(v.state);$('af-stop').disabled=['stopped','error'].includes(v.state);
 const key=v.step+':'+v.state+':'+lang;if(key===afShown)return;afShown=key; // keep user edits between polls
 $('af-fields').replaceChildren();
 for(const p of v.proposals){
  const row=text('tr','',$('af-fields'));const use=document.createElement('input');use.type='checkbox';use.dataset.use=p.field;
  use.checked=p.value!==null&&p.value!==undefined&&p.source!=='consent';row.append(Object.assign(document.createElement('td'),{}));row.lastChild.append(use);
  text('td',p.label+(p.unmatched?tr(' (your profile: ',' （资料：')+p.unmatched+')':''),row);
  const cell=text('td','',row);
  if(p.source==='already_filled'){use.checked=false;text('span',String(p.current),cell);}else{const input=afInput(p);input.oninput=input.onchange=()=>{use.checked=input.value!=='';afLabel();};cell.append(input);}
  text('span',tr(...(afSources[p.source]||[p.source,p.source])),text('td','',row),p.source==='ask'||p.source==='consent'?'badge':'');
 }
 $('af-button').replaceChildren();text('option',tr('Do not press a button (fill only)','不点按钮（只填写）'),$('af-button')).value='';
 for(const b of v.buttons){const o=text('option',b.text+(b.forbidden?tr(' · never pressed',' · 禁止点击'):'')+(b.kind==='link'?' ↗':''),$('af-button'));o.value=b.id;o.disabled=b.forbidden;}
 $('af-button').value=v.advance||'';$('af-button').onchange=afLabel;afLabel();
}
function afValues(){
 const values={};
 for(const use of document.querySelectorAll('#af-fields [data-use]')){if(!use.checked)continue;const input=document.querySelector(`#af-fields [data-field="${CSS.escape(use.dataset.use)}"]`);if(!input||input.value==='')continue;
  const p=afView.proposals.find(x=>x.field===use.dataset.use);values[use.dataset.use]=(p.kind==='checkbox'||p.kind==='switch')?input.value==='true':input.value;}
 return values;
}
function afLabel(){
 if(!afView)return;const n=Object.keys(afValues()).length, b=afView.buttons.find(x=>x.id===$('af-button').value);
 $('af-approve').textContent=tr(`Approve: fill ${n} field(s)`,`批准：填写 ${n} 项`)+(b?tr(` and press “${b.text}”`,`并点击“${b.text}”`):'');
}
action('autofill-start',async()=>{
 if(!current)throw Error(tr('Save your latest information as a quote profile first.','请先把最新资料保存为询价案例。'));
 if(draft.synthetic)throw Error(tr('Demo information cannot be used on real sites.','演示资料不能用于真实网站。'));
 if(!$('consent').checked)throw Error(tr('Tick the consent box for this channel first.','请先勾选同意此渠道接收资料。'));
 const p=channels.find(x=>x.id===$('provider').value);if(!p.quote_url)throw Error(tr('This channel has no online form; contact them directly.','此渠道没有在线表单，请直接联系。'));
 afView=await api('cases/'+current.id+'/autofill','POST',{provider:p.id,profile_revision:current.plan.profile_revision,consent:true});afRun=afView.id;afShown='';afRender();afPoll();
});
action('af-approve',async()=>{
 const values=afValues(), button=$('af-button').value||null, b=afView.buttons.find(x=>x.id===button);
 const summary=Object.keys(values).length+tr(' field(s)',' 项');
 if(!confirm(tr(`Send to ${afView.provider.name}: ${summary}`,`发送给 ${afView.provider.name}：${summary}`)+(b?tr(`, then press “${b.text}”?`,`，然后点击“${b.text}”？`):'?')))return;
 await api('autofill/'+afRun+'/approve','POST',{step:afView.step,values,button});afView.state='working';afRender();afPoll();
});
action('af-refresh',async()=>{await api('autofill/'+afRun+'/refresh','POST');afPoll();});
action('af-capture',async()=>{await api('autofill/'+afRun+'/capture','POST');const q=channels.find(x=>x.id===afView.provider.id);if(q){$('provider').value=q.id;fillQuoteDefaults();}afPoll();});
action('af-stop',async()=>{await api('autofill/'+afRun+'/stop','POST');afPoll();});
action('af-forget',async()=>{if(!current)return;if(!confirm(tr('Forget all remembered answers for this case?','清除本案例所有已记住的回答？')))return;await api('cases/'+current.id+'/answers','DELETE');});
$('lang').addEventListener('change',()=>{afShown='';afRender();});
