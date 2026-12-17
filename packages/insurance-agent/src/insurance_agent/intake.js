/* Local intake: explicit unknowns, repeatable people/vehicles, reviewed imports and versioned drafts. */
const emptyDraft=()=>({profile:{province:'ON',applicant:{},drivers:[{}],vehicles:[{}],home:{}},scenario:{auto:{},home:{}},synthetic:false});
let draft=emptyDraft(), draftRevision=0, activeStep=0, dirty=false, editVersion=0, timer=null, saveQueue=Promise.resolve();
const stepNames=[['Basics','基本信息'],['Drivers','驾驶员'],['Vehicles','车辆'],['Home','房屋'],['Coverage','保障选择'],['Review','确认资料']];
const yesNo=[['','Unknown / not selected','未知 / 未选择'],['true','Yes','是'],['false','No','否']];
const defs={
 basics:[['profile.postal_code','Postal code','邮编','postal'],['profile.effective_date','Desired start date','希望生效日期','date'],['profile.applicant.name','Applicant name','投保人姓名','text'],['profile.applicant.email','Email (optional for now)','邮箱（暂可不填）','email'],['profile.applicant.phone','Phone (optional for now)','电话（暂可不填）','tel'],['profile.applicant.memberships','Employer / alumni / memberships','雇主 / 校友 / 会员资格','text']],
 driver:[['name','Driver name','驾驶员姓名','text'],['age','Age','年龄','number'],['licence_class','Ontario licence','安省驾照类别',[['','Unknown','未知'],['G1','G1','G1'],['G2','G2','G2'],['G','G','G']]],['g1_date','G1 date','G1 取得日期','date'],['g2_date','G2 date','G2 取得日期','date'],['g_date','G date','G 取得日期','date'],['foreign_driving_years','Driving years abroad','境外驾龄（年）','number'],['continuous_insurance_years','Continuous insurance years','连续投保年数','number'],['history_notes','Accidents, claims, violations & dates','事故、索赔、违章及日期（没有请写“无”）','textarea']],
 vehicle:[['year','Vehicle year','车辆年份','year'],['make','Make','品牌','text'],['model','Model / trim','型号 / 配置','text'],['ownership','Ownership','车辆持有方式',[['','Unknown','未知'],['owned','Owned','自有'],['financed','Financed','贷款'],['leased','Leased','租赁']]],['annual_km','Annual kilometres','每年行驶公里数','number'],['commute_km','One-way commute (km)','单程通勤距离（公里）','number'],['commercial_use','Business / delivery use','商业 / 送餐用途',yesNo],['winter_tires','Winter tires','冬胎',yesNo],['anti_theft','Anti-theft equipment','防盗设备','text']],
 home:[['profile.home.type','Home insurance type','房险类型',[['','Select / unknown','请选择 / 未知'],['owner','Homeowner','自住房'],['condo','Condo','公寓'],['tenant','Tenant','租客险']]],['profile.home.address','Property address','房屋地址','text'],['profile.home.year_built','Year built','建造年份','year'],['profile.home.area_sq_ft','Area (square feet)','面积（平方英尺）','number'],['profile.home.storeys','Storeys','层数','number'],['profile.home.roof_year','Roof replacement year','屋顶更换年份','year'],['profile.home.heating','Heating','供暖方式','text'],['profile.home.basement','Basement details','地下室情况','text'],['profile.home.rental','Any rental use','是否有出租用途',yesNo],['profile.home.claims_notes','Claims & dates','房屋索赔及日期（没有请写“无”）','textarea']],
 coverage:[['scenario.auto.liability_cad','Auto liability (CAD)','车险责任险限额（加元）','number'],['scenario.auto.collision_deductible_cad','Collision deductible (CAD)','碰撞险免赔额（加元）','number'],['scenario.auto.comprehensive_deductible_cad','Comprehensive deductible (CAD)','综合险免赔额（加元）','number'],['scenario.auto.accident_benefits.medical_rehab_attendant_care_cad','Medical, rehabilitation & attendant care (CAD)','医疗、康复及护理限额（加元）','number'],['scenario.auto.accident_benefits.income_replacement_weekly_cad','Income replacement / week (CAD)','收入替代每周金额（加元）','number'],['scenario.auto.additional_coverage_notes','Other auto benefits / endorsements','其他车险福利与附加条款','textarea'],['scenario.home.liability_cad','Home liability (CAD)','房险责任险限额（加元）','number'],['scenario.home.deductible_cad','Home deductible (CAD)','房险免赔额（加元）','number'],['scenario.home.replacement_cost_cad','Replacement cost (CAD)','房屋重置价值（加元）','number'],['scenario.home.water_damage','Water damage coverage','水损保障',yesNo],['scenario.home.additional_coverage_notes','Other home coverage requirements','其他房险保障要求','textarea'],['profile.applicant.current_auto_insurer','Current auto insurer','现有车险公司','text'],['profile.applicant.current_auto_annual_cad','Current auto annual premium (CAD)','现有车险年保费（加元）','number'],['profile.home.current_insurer','Current home insurer','现有房险公司','text'],['profile.home.current_annual_cad','Current home annual premium (CAD)','现有房险年保费（加元）','number']]
};
const getValue=path=>path.split('.').reduce((v,k)=>v?.[k],draft);
function setValue(path,value){const keys=path.split('.');let obj=draft;for(const k of keys.slice(0,-1)){if(!obj[k] || typeof obj[k]!=='object')obj[k]={};obj=obj[k];}if(value===undefined)delete obj[keys.at(-1)];else obj[keys.at(-1)]=value;}
const payload=()=>({synthetic:draft.synthetic,profile:structuredClone(draft.profile),scenario:structuredClone(draft.scenario)});
function changed(){dirty=true;editVersion++;current=null;$('consent').checked=false;$('task').textContent='';$('results').hidden=true;$('case-status').textContent='';$('draft-status').textContent=tr('Unsaved changes','有未保存的更改');clearTimeout(timer);timer=setTimeout(()=>persist().catch(showDraftError),800);}
function showDraftError(e){$('draft-status').textContent=tr('Draft not saved','草稿未保存');$('error').textContent=e.message.includes('draft_conflict')?tr('This draft changed in another tab. Copy your edits before refreshing.','其他页面已更新此草稿，请先保留当前修改，再刷新页面。'):tr('Could not save. Keep this page open and retry. ','保存失败，请保留此页面并重试。 ')+e.message;}
function persist(){clearTimeout(timer);const snapshot=structuredClone(draft), version=editVersion;const op=saveQueue.catch(()=>{}).then(async()=>{const r=await api('draft','PUT',{draft:snapshot,revision:draftRevision});draftRevision=r.revision;if(version===editVersion){dirty=false;$('draft-status').textContent=tr('Saved on this device','已保存在本机');}});saveQueue=op;return op;}
window.addEventListener('beforeunload',e=>{if(dirty){e.preventDefault();e.returnValue='';}});
function makeField(parent,def,prefix=''){
 const [key,en,zh,type]=def,path=prefix+key,label=text('label','',parent,'field');
 text('span',tr(en,zh),label);const control=document.createElement(Array.isArray(type)?'select':type==='textarea'?'textarea':'input');
 control.name=path;control.id='field-'+path.replaceAll('.','-');
 if(Array.isArray(type)){for(const [v,e,z] of type){const o=text('option',tr(e,z),control);o.value=v;}}
 else if(type==='textarea'){control.rows=3;}
 else {control.type=['number','year'].includes(type)?'number':type==='postal'?'text':type;if(['number','year'].includes(type)){control.min=type==='year'?'1800':'0';control.step=type==='year'?'1':'any';}if(type==='postal'){control.pattern='[KLMNPklmnp][0-9][A-Za-z] ?[0-9][A-Za-z][0-9]';control.maxLength=7;control.autocomplete='postal-code';}if(key==='profile.effective_date')control.min=new Date().toLocaleDateString('en-CA');}
 const v=getValue(path);control.value=v===undefined||v===null?'':typeof v==='object'?JSON.stringify(v):String(v);
 control.oninput=()=>{let v=control.value.trim();if(!v)v=undefined;else if(type==='number'||type==='year')v=Number(v);else if(type===yesNo)v=v==='true';setValue(path,v);changed();};label.append(control);
}
function fields(parent,items,prefix=''){const grid=text('div','',parent,'fields');for(const d of items)makeField(grid,d,prefix);}
function repeated(parent,key,items){
 draft.profile[key] ||= [{}];
 draft.profile[key].forEach((_,i)=>{const box=text('div','',parent,'person');const head=text('div','',box,'row spread');text('h3',(key==='drivers'?tr('Driver ','驾驶员 '):tr('Vehicle ','车辆 '))+(i+1),head);const remove=text('button',tr('Remove','删除'),head);remove.type='button';remove.disabled=draft.profile[key].length<=1;remove.onclick=()=>{draft.profile[key].splice(i,1);changed();buildForm();};fields(box,items,'profile.'+key+'.'+i+'.');});
 const add=text('button',key==='drivers'?tr('+ Add driver','+ 添加驾驶员'):tr('+ Add vehicle','+ 添加车辆'),parent);add.id='add-'+key;add.type='button';add.onclick=()=>{draft.profile[key].push({});changed();buildForm();};
}
function showReview(parent){
 text('p',draft.synthetic?tr('This is demo information. Replace all test facts before a real quote.','当前是演示资料。真实询价前需替换所有测试信息。'):tr('Check your information. Unknown answers stay unknown; saving does not transmit it to insurers.','请核对资料。留空内容仍为未知，保存不会发送给保险公司。'),parent,draft.synthetic?'fake':'');
 const list=text('dl','',parent);list.id='review-list';
 const entries=[[tr('Postal code','邮编'),draft.profile.postal_code],[tr('Start date','生效日期'),draft.profile.effective_date],[tr('Drivers','驾驶员'),draft.profile.drivers?.map(x=>x.name||tr('Name unknown','姓名未知')).join('、')],[tr('Vehicles','车辆'),draft.profile.vehicles?.map(x=>[x.year,x.make,x.model].filter(Boolean).join(' ')||tr('Unknown','未知')).join('、')],[tr('Property','房屋'),draft.profile.home?.address],[tr('Auto liability','车险责任限额'),draft.scenario.auto?.liability_cad],[tr('Home liability','房险责任限额'),draft.scenario.home?.liability_cad]];
 for(const [label,v] of entries){text('dt',label,list);text('dd',v??tr('Unknown / not entered','未知 / 未填写'),list);}
 text('p',tr('Additional provider questions may still be needed. Drafts can be saved with missing information.','具体保险公司可能还会追加问题。资料不完整时也可以保存草稿。'),parent);
}
function buildForm(){
 $('intake-tabs').replaceChildren();$('intake-panels').replaceChildren();
 stepNames.forEach(([en,zh],i)=>{const b=text('button',(i+1)+'. '+tr(en,zh),$('intake-tabs'));b.type='button';b.setAttribute('role','tab');b.id='step-'+i;b.setAttribute('aria-controls','panel-'+i);b.setAttribute('aria-selected',String(i===activeStep));b.onclick=()=>{activeStep=i;buildForm();};const p=text('section','',$('intake-panels'));p.id='panel-'+i;p.setAttribute('role','tabpanel');p.setAttribute('aria-labelledby',b.id);p.hidden=i!==activeStep;text('h3',tr(en,zh),p);
 if(i===0)fields(p,defs.basics);if(i===1)repeated(p,'drivers',defs.driver);if(i===2)repeated(p,'vehicles',defs.vehicle);if(i===3)fields(p,defs.home);if(i===4){text('p',tr('Copy your existing coverages or leave unknown. No coverage or discount is assumed.','可照现有保单填写；不知道请留空，不会默认勾选保障或折扣。'),p);fields(p,defs.coverage);}if(i===5)showReview(p);});
 $('previous').disabled=activeStep===0;$('next').hidden=activeStep===5;$('review-actions').hidden=activeStep!==5;
}
$('previous').onclick=()=>{activeStep=Math.max(0,activeStep-1);buildForm();};$('next').onclick=()=>{const bad=$('panel-'+activeStep).querySelector(':invalid');if(bad){bad.reportValidity();return;}activeStep=Math.min(5,activeStep+1);buildForm();};
$('lang').onchange=()=>{lang=$('lang').value;translate();buildForm();};
function validateCase(){
 const required=['profile.postal_code','profile.effective_date','profile.vehicles.0.year','profile.vehicles.0.make','profile.vehicles.0.model','profile.home.type','scenario.auto.liability_cad','scenario.home.liability_cad'];
 const missing=required.filter(p=>getValue(p)===undefined||getValue(p)==='');
 if(missing.length){const control=document.getElementsByName(missing[0])[0];activeStep=Number(control?.closest('[role=tabpanel]')?.id.split('-')[1]||0);buildForm();const target=document.getElementsByName(missing[0])[0];target?.focus();throw Error(tr('Complete the highlighted field or save a draft.','请填写当前字段，或先保存草稿。'));}
 const bad=document.querySelector('#intake-panels :invalid');if(bad){activeStep=Number(bad.closest('[role=tabpanel]').id.split('-')[1]);buildForm();document.getElementsByName(bad.name)[0].reportValidity();throw Error(tr('Check the field format.','请检查字段格式。'));}
 return payload();
}
action('save-draft',()=>persist());
action('save',async()=>{const data=validateCase();await persist();const r=await api('cases','POST',data);$('case-id').value=r.id;current=r;$('case-status').textContent=tr('Saved locally. Case: ','资料已保存到本机。案例：')+r.id;});
action('simulate-profile',async()=>{const data=validateCase();await persist();const r=await api('simulate','POST',data);render(r.comparison,r.quotes,r.failures,true,r.events,r.scenario);$('results').scrollIntoView({behavior:'smooth'});});
action('load-demo',async()=>{if(!confirm(tr('Replace this draft with fictional demo information?','用虚构演示资料替换当前草稿？')))return;draft={...await api('template'),synthetic:true};activeStep=0;changed();buildForm();await persist();});
action('clear-draft',async()=>{if(!confirm(tr('Clear this draft? Saved cases are kept separately.','清空当前草稿？已保存案例会另行保留。')))return;draft=emptyDraft();activeStep=0;$('case-id').value='';changed();buildForm();await persist();});
action('load',async()=>{const key=$('case-id').value.trim();if(!key)throw Error(tr('Enter a saved case ID.','请输入已保存的案例编号。'));if(!confirm(tr('Replace the current draft with this saved case?','用已保存案例替换当前草稿？')))return;const r=await api('cases/'+encodeURIComponent(key));draft={...r.case,synthetic:r.case.synthetic||false};activeStep=5;changed();buildForm();await persist();current={id:key,plan:r.plan};render(await api('cases/'+key+'/comparison'),r.quotes,[],false,[],r.case.scenario);});
action('delete',async()=>{if(!confirm(tr('Delete this saved case and its quotes? The editable draft is separate.','删除已保存案例及其报价？可编辑草稿单独保留。')))return;await api('cases/'+encodeURIComponent($('case-id').value),'DELETE');current=null;$('case-id').value='';$('case-status').textContent=tr('Case deleted. Clear the draft separately if needed.','案例已删除，如需删除草稿请使用“清空草稿”。');$('task').textContent='';$('results').hidden=true;});
action('handoff',async()=>{if(!current)throw Error(tr('Save your latest information as a quote profile first.','请先把最新资料保存为询价案例。'));if(draft.synthetic)throw Error(tr('Demo information cannot be shared for real quotes.','演示资料不能用于真实询价交接。'));$('task').textContent=JSON.stringify(await api('cases/'+current.id+'/handoffs','POST',{provider:$('provider').value,profile_revision:current.plan.profile_revision,consent:$('consent').checked}),null,2);});
action('import',async()=>{if(!current)throw Error(tr('Save or load a case first.','请先保存或载入案例。'));await api('cases/'+current.id+'/quotes','POST',JSON.parse($('quote').value));const r=await api('cases/'+current.id);render(await api('cases/'+current.id+'/comparison'),r.quotes,[],false,[],r.case.scenario);});
(async()=>{try{const r=await api('draft');draftRevision=r.revision;draft=r.draft||emptyDraft();draft.profile.applicant||={};draft.profile.home||={};draft.scenario.auto||={};draft.scenario.home||={};buildForm();$('intake-fields').disabled=false;$('draft-status').textContent=r.draft?tr('Draft restored from this device','已恢复本机草稿'):tr('New profile · nothing sent','新资料 · 尚未发送');for(const p of await api('providers')){const o=text('option',p.name+' · '+tr('browser handoff','浏览器交接'),$('provider'));o.value=p.id;}}catch(e){showDraftError(e);}})();
let importVersion=0, proposals=[];
$('intake-text').oninput=()=>{importVersion++;$('apply-suggestions').hidden=true;};
$('intake-image').onchange=()=>{importVersion++;$('apply-suggestions').hidden=true;};
function showSuggestions(result){
 proposals=[];$('intake-suggestions').replaceChildren();
 for(const candidate of result.suggestions){
  const box=text('div','',$('intake-suggestions'),'person');
  const row=text('div','',box,'row');const label=text('label','',row);const select=document.createElement('input');select.type='checkbox';select.checked=getValue(candidate.path)===undefined;label.append(select);text('span',' '+(candidate.label[lang]||candidate.label.en),label);
  const value=document.createElement('input');value.type=typeof candidate.value==='number'?'number':candidate.path.endsWith('effective_date')?'date':'text';if(value.type==='number')value.min='0';value.value=String(candidate.value);value.setAttribute('aria-label',candidate.label[lang]||candidate.label.en);row.append(value);
  const existing=getValue(candidate.path);text('small',tr('Current value: ','当前值：')+(existing===undefined?tr('Not entered','未填写'):typeof existing==='object'?JSON.stringify(existing):String(existing)),box);
  text('pre',tr('Source: ','来源：')+candidate.source,box);
  proposals.push({candidate,select,value,original:JSON.stringify(existing)});
 }
 for(const conflict of result.conflicts){text('p',tr('Conflicting values — enter manually: ','发现多个不同值，请手动确认：')+(conflict.label[lang]||conflict.label.en),$('intake-suggestions'));text('pre',conflict.sources.map(x=>x.source).join('\n'),$('intake-suggestions'));}
 $('apply-suggestions').hidden=proposals.length===0;
 $('intake-message').textContent=proposals.length?tr('Review the destination and value. Existing values are unchecked by default.','请核对目标字段和数值。已有值的字段默认不勾选，避免误覆盖。'):tr('No unambiguous fields found. Try label: value lines, or fill the form below.','未找到可确定的字段。可改为“字段名：值”逐行输入，或直接填写下方表单。');
}
action('extract-text',async()=>{const attempt=++importVersion;const input=$('intake-text').value.trim();if(!input)throw Error(tr('Enter a description first.','请先输入文字描述。'));const result=await api('intake/text','POST',{text:input});if(attempt===importVersion)showSuggestions(result);});
action('extract-image',async()=>{
 const file=$('intake-image').files[0];if(!file)throw Error(tr('Choose an image first.','请先选择图片。'));if(file.size>10*1024*1024)throw Error(tr('Image must be under 10 MB.','图片不能超过 10 MB。'));
 const attempt=++importVersion;$('intake-message').textContent=tr('Recognizing locally… First use may take a minute.','正在本机识别……首次使用可能需要一分钟。');
 const mime=file.type||(/\.hei[cf]$/i.test(file.name)?'image/heic':'application/octet-stream');
 const response=await fetch('/api/intake/image',{method:'POST',headers:{'Content-Type':mime,'X-Insurance-Client':'local-ui'},body:file});const r=await response.json();
 if(!response.ok){$('intake-message').textContent='';throw Error(tr('Could not recognize this image locally. Try a clear PNG/JPG screenshot or paste the text.','本机未能识别这张图片，请换清晰的 PNG/JPG 截图，或直接粘贴文字。'));}
 if(attempt!==importVersion)return;$('intake-text').value=r.text;showSuggestions(r);
});
action('apply-suggestions',async()=>{
 const chosen=proposals.filter(x=>x.select.checked);if(!chosen.length)throw Error(tr('Select at least one field.','请先勾选需要应用的字段。'));
 for(const p of chosen){if(!p.value.reportValidity()||!p.value.value.trim())throw Error(tr('Check the extracted value.','请检查提取值。'));if(JSON.stringify(getValue(p.candidate.path))!==p.original)throw Error(tr('A target field changed. Extract again to review its latest value.','目标字段已有新修改，请重新提取并核对最新值。'));}
 for(const p of chosen){setValue(p.candidate.path,typeof p.candidate.value==='number'?Number(p.value.value):p.value.value.trim());}
 changed();buildForm();await persist();$('intake-message').textContent=tr('Confirmed fields applied and saved locally.','已将确认的字段填入表单并保存到本机。');$('intake-suggestions').replaceChildren();$('apply-suggestions').hidden=true;proposals=[];
});
action('clear-import',async()=>{importVersion++;$('intake-text').value='';$('intake-image').value='';$('intake-message').textContent='';$('intake-suggestions').replaceChildren();$('apply-suggestions').hidden=true;proposals=[];});
