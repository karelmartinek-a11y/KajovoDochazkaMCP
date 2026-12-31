import {t,locale,restoreLocale,languageSelector} from './i18n.js';
import {clockEditor} from './clock-editor.js';
import {el,field,select,button,table,panel,notice,modal,formData,showError} from './ui.js';
import {api,view} from './api.js';
import {printing} from './printing.js';
import {adminInfo} from './admin-info.js';
const now=new Date(new Date().toLocaleString('en-US',{timeZone:'Europe/Prague'}));
const state={year:now.getFullYear(),month:now.getMonth()+1,employment:null,identity:null,view:new URLSearchParams(location.search).get('view')??'attendance',generation:0,pending:new Set(),uncertain:new Set()};
const metricNames={total:t('Odpracováno'),afternoon:t('Odpoledne'),night:t('Noc'),weekend:t('Víkend'),public_holiday:t('Svátek'),holiday:t('Dovolená'),sickness:t('Nemoc'),paragraph:t('Paragraf')};
const employmentNames={WORK_CONTRACT:t('Pracovní smlouva'),DPP_DPC:t('DPP / DPČ'),TASK_SHIFT_BASED:t('Úkolová / směnová odměna'),EXTERNAL_HOURLY:t('Externí hodinová fakturace')};
const statuses={HOLIDAY:t('Dovolená'),SICKNESS:t('Nemoc'),PARAGRAPH:t('Paragraf'),OFF:t('Volno')};
const monthQuery=()=>new URLSearchParams({year:state.year,month:state.month});
const adminBase=()=>state.identity.admin?'api/v1/admin/':'api/v1/';
const hours=v=>v===null||v===undefined?'—':Number(v).toLocaleString(locale,{minimumFractionDigits:1,maximumFractionDigits:1})+' h';
function dayName(date){return new Date(date+'T12:00:00').toLocaleDateString(locale,{weekday:'long'});}
function monthBar(extra=[]){
 const label=el('strong',{},new Date(state.year,state.month-1,15).toLocaleDateString(locale,{month:'long',year:'numeric'}));
 const previous=el('button',{type:'button',name:'previous-month','aria-label':t('Předchozí měsíc'),onclick:()=>changeMonth(-1)},'‹');
 const next=el('button',{type:'button',name:'next-month','aria-label':t('Další měsíc'),onclick:()=>changeMonth(1)},'›');
 const refresh=el('button',{type:'button',name:'refresh-month',onclick:refreshView},t('Obnovit'));
 return el('div',{class:'toolbar'},previous,label,next,...extra,refresh);
}
async function refreshView(){const uncertain=new Set(state.uncertain);state.uncertain.clear();try{await render({propagate:true});}catch(e){for(const key of uncertain)state.uncertain.add(key);error(e);}}
function changeMonth(delta){const next=new Date(state.year,state.month-1+delta,15);state.year=next.getFullYear();state.month=next.getMonth()+1;workspace.detail=null;workspace.attendanceIds=null;workspace.search="";state.employment=null;state.uncertain.clear();render();}
function heading(id,title,desc){const main=view(id,title,desc);main.append(el('div',{id:'operation-status','aria-live':'polite'}),languageSelector(state.identity.languages??['cs']));return main;}
function error(e){showError(document.querySelector('#operation-status')??document.querySelector('#content'),e);}
function metricBadges(sheet,kind){return el('div',{class:'metrics'},[...sheet.display_metrics,'holiday','sickness','paragraph'].map(key=>el('span',{class:'badge'},metricNames[key]+' '+hours((sheet[kind]?.[key]??sheet.status_metrics?.[key])?.hours))));}
async function refreshClocks(){
 // Keep the live sheet and its scroll containers mounted throughout the read.
 const generation=++state.generation,root=document.querySelector('#content');
 const staged=document.createDocumentFragment();
 await (state.view==='attendance'?attendance:plan)(staged);
 if(generation!==state.generation)return;
 const tables=[...root.querySelectorAll('.table-scroll')].map(n=>[n.scrollLeft,n.scrollTop]);
 const x=window.scrollX,y=window.scrollY;
 const header=root.querySelector('.native-language');
 root.querySelector('#operation-status').replaceChildren();
 while(header.nextSibling)header.nextSibling.remove();
 root.append(staged);
 root.dataset.generation=String(generation);
 root.querySelectorAll('.table-scroll').forEach((n,i)=>{
  if(tables[i])n.scrollTo({left:tables[i][0],top:tables[i][1],behavior:'instant'});
 });
 window.scrollTo({left:x,top:y,behavior:'instant'});
}
function clock(value,options){return clockEditor(value,{...options,state,render:refreshClocks,error,el});}

async function attendance(staged){
 const generation=state.generation,period=monthQuery(),isAdmin=state.identity.admin,id=isAdmin?'dochazka.admin.attendance':'dochazka.employee.attendance',main=staged??heading(id,isAdmin?t('Docházkové listy'):t('Moje docházka'),t('Zkontrolujte skutečné průchody, hodinové metriky a zámek vybraného měsíce.'));
 let sheets,employments;
 if(isAdmin){sheets=(await api('api/v1/admin/attendance/month?'+monthQuery())).data;employments=sheets.map(s=>({id:s.employment_id,label:s.employment_label}));}
 else{employments=await api('api/v1/attendance/employments?'+period);if(generation!==state.generation)return;if(employments.length){if(!employments.some(e=>e.id===state.employment))state.employment=employments[0].id;sheets=[await api('api/v1/attendance?'+period+'&employment_id='+state.employment)];}else sheets=[];}
 if(state.generation!==generation)return;
 if(isAdmin){
  const ids=workspace.attendanceIds??employments.map(e=>e.id);
  sheets=teamWorkbench(main,sheets.filter(row=>ids.includes(row.employment_id)),employments,ids,'attendance',async next=>{
   workspace.attendanceIds=next;workspace.detail=null;await refreshClocks();
  });
 }else{
 const selector=select(t('Úvazek'),'employment',employments.map(e=>[String(e.id),e.label]),String(state.employment??''));selector.querySelector('select').addEventListener('change',e=>{state.employment=+e.target.value;render();});
 main.append(panel(t('Skutečná docházka'),[monthBar([selector]),!sheets.length?notice(t('V tomto měsíci není dostupný žádný úvazek.')):null],'attendance'));
 }
 for(const sheet of sheets){const count=Math.max(4,...sheet.days.map(d=>d.events.length)),cols=[...sheet.display_metrics];const tableRows=sheet.days.map(day=>{
  const key=sheet.employment_id+':'+day.date,locked=sheet.attendance_locked||!day.is_within_employment_period;
  const cells=Array.from({length:count},(_,index)=>{const event=day.events[index],v=event?new Date(event.occurred_at).toLocaleTimeString(locale,{timeZone:'Europe/Prague',hour:'2-digit',minute:'2-digit',hourCycle:'h23'}):'';
   if(day.effective_status)return statuses[day.effective_status]??day.effective_status;
   return el('div',{},index===0&&day.planned_arrival_time?el('small',{},t('plán ')+day.planned_arrival_time):index===count-1&&day.planned_departure_time?el('small',{},t('plán ')+day.planned_departure_time):null,clock(v,{key,disabled:locked,label:day.date+t(' průchod ')+(index+1)+t(' úvazek ')+sheet.employment_id,save:async value=>{
    if(!value&&event){const suffix=event.deletion_partner_id?'?paired_event_id='+event.deletion_partner_id:'';await api(adminBase()+'attendance/events/'+event.id+suffix,{method:'DELETE'});}
    else if(value)await api(adminBase()+'attendance/events'+(event?'/'+event.id:''),{method:event?'PUT':'POST',body:{employment_id:sheet.employment_id,occurred_at:day.date+'T'+value+':00'}});
   }}));});
  const dateCell=button(new Date(day.date+'T12:00:00').toLocaleDateString(locale,{day:'numeric',month:'numeric'}),()=>dayMenu(sheet,day,'attendance'));dateCell.disabled=locked;
  return [dateCell,dayName(day.date),...cells,...cols.map(m=>hours(day.worked?.[m]?.hours))];
 });
 const body=el('div',{},el('div',{class:'sheet-heading'},el('strong',{},sheet.employment_label),el('span',{class:'badge'},sheet.attendance_locked?t('Uzamčeno'):t('Otevřeno'))),metricBadges(sheet,'worked'),table([t('Datum'),t('Den'),...Array.from({length:count},(_,i)=>t('Průchod ')+(i+1)),...cols.map(k=>metricNames[k]+' (h)')],tableRows),el('div',{class:'monthly-total'},t('Součet za měsíc: '),cols.map(k=>el('span',{},metricNames[k]+' '+hours(sheet.worked?.[k]?.hours)))),el('p',{},t('Plánované časy slouží jako nápověda. Hodiny a jejich součty dodává backend.')));
 if(isAdmin)body.append(el('div',{class:'actions'},button(sheet.attendance_locked?t('Odemknout měsíc'):t('Uzamknout měsíc'),e=>lock(sheet,'ATTENDANCE',e.currentTarget)),button(t('Přidej pauzy'),()=>confirm(t('Doplnit zákonné přestávky'),t('Změní historické časy ve vybraném měsíci. Zápis se nevrací hromadným undo.'),async()=>{await api('api/v1/admin/attendance/breaks',{method:'POST',body:{employment_id:sheet.employment_id,year:state.year,month:state.month,confirmed:true}});await render();}))));
 main.append(panel(sheet.employment_label,body,'attendance'));
 }
}
function confirm(title,text,task){modal(title,close=>el('div',{},notice(text,'warning'),button(t('Potvrdit'),async e=>{e.currentTarget.disabled=true;try{await task();close();}catch(err){showError(document.querySelector('#dialog'),err);}},'danger')));}
function planContext(target,row,day){
 if(!day||row.shift_plan_locked||day.is_within_employment_period===false||(day.effective_status&&!day.status))return;
 target.addEventListener('contextmenu',event=>{
  event.preventDefault();
  const key=row.employment_id+':'+day.date;
  if(!state.pending.has(key)&&!state.uncertain.has(key))dayMenu(row,day,'plan');
 });
}
function bindPlanMatrix(matrix,rows,dates){
 matrix.querySelectorAll('tbody tr').forEach((tr,index)=>{
  const row=rows[index];
  const byDate=new Map(row.days.map(day=>[day.date,day]));
  (dates??[...byDate.keys()]).forEach((date,i)=>planContext(tr.cells[i+1],row,byDate.get(date)));
 });
}
function dayMenu(sheet,day,kind){modal(t('Nabídka dne ')+day.date,close=>{
 const choices=kind==='plan'?{HOLIDAY:t('Dovolená'),OFF:t('Volno')}:statuses;
 return el('div',{},el('div',{class:'actions'},Object.entries({...choices,'':t('Zrušit celodenní stav')}).map(([status,label])=>{
  const action=button(label,async e=>{
   const control=e.currentTarget;
   if(kind==='plan'&&status&&!window.confirm(t('Nastavit ')+label+t(' pro den ')+day.date+'?'))return;
   control.disabled=true;
   try{
    const path=kind==='plan'?adminBase()+'shift-plan':(state.identity.admin?'api/v1/admin/day-status':'api/v1/attendance/day-status');
    const body={employment_id:sheet.employment_id,date:day.date,...(kind==='plan'?{arrival_time:null,departure_time:null}:{}),status:status||null};
    await api(path,{method:'PUT',body});close();
    if(kind==='plan')await refreshClocks().catch(error);
    else await render();
   }catch(err){showError(document.querySelector('#dialog'),err);control.disabled=false;}
  });
  action.disabled=kind==='plan'&&!status&&!day.status;return action;
 })));
 });}
async function lock(sheet,type,control){
 if(control?.disabled)return;if(control)control.disabled=true;let accepted=false;
 try{await api('api/v1/admin/locks',{method:'PUT',body:{lock_type:type.toLowerCase(),year:state.year,month:state.month,locked:!(type==='ATTENDANCE'?sheet.attendance_locked:sheet.shift_plan_locked),employment_ids:[sheet.employment_id]}});accepted=true;await render({propagate:true});}
 catch(e){if(accepted){document.querySelectorAll('input.clock').forEach(n=>n.readOnly=true);error(Error(t('Změna zámku byla přijata, ale stav se nepodařilo načíst. Obnovte přehled před další úpravou.')));}else error(e);}finally{if(control&&!accepted)control.disabled=false;}
}

function groupMatrix(rows, dayCell){
 const days=rows[0].days;
 return table([t('Úvazek'),...days.map(d=>new Date(d.date+'T12:00:00').getDate()+'. '+dayName(d.date)),t('Měsíční součet')],rows.map(row=>[
  el('div',{class:'employment-identity'},el('strong',{},row.user_name??row.display_label),row.title?el('span',{},row.title):null,row.employment_type?el('small',{},employmentNames[row.employment_type]??row.employment_type):null),
  ...row.days.map(day=>dayCell(row,day)),
  hours(row.summary?.planned_hours??row.planned_hours),
 ]));
}

async function memberGroups(){
 const generation=state.generation,period=monthQuery();
 const focused=document.activeElement;
 const restoreGroupFocus=focused?.name==='group';
 const main=heading('dochazka.employee.groups',t('Skupiny úvazků'),t('Vyberte skupinu a měsíc pro zobrazení členů a jejich plánu služeb.'));
 const toolbar=monthBar();
 main.append(toolbar);
 if(focused?.matches('.toolbar button')){
  [...toolbar.querySelectorAll('button')].find(control=>control.name===focused.name)?.focus();
 }
 const {groups}=await api('api/v1/shift-plan/groups?'+period);
 if(generation!==state.generation)return;
 const selected=groups.find(group=>group.id===state.group)??groups[0];
 state.group=selected?.id;
 if(!selected){
  main.append(notice(t('V tomto měsíci nejste členem žádné skupiny.')));
  return;
 }
 const picker=select(t('Skupina'),'group',groups.map(group=>[String(group.id),group.name]),String(selected.id));
 const selectGroup=picker.querySelector('select');
 selectGroup.addEventListener('change',event=>{state.group=Number(event.target.value);render();});
 toolbar.lastElementChild.before(picker);
 if(restoreGroupFocus&&document.activeElement===document.body)selectGroup.focus();
 const {rows}=await api('api/v1/shift-plan/groups/'+selected.id+'?'+period);
 if(generation!==state.generation)return;
 if(!rows.length){main.append(notice(t('Ve výběru není žádný úvazek.')));return;}
 const matrix=groupMatrix(rows,(_row,day)=>{
  const times=[day.arrival_time,day.departure_time].filter(Boolean);
  const value=day.status?(statuses[day.status]??day.status):times.join(' – ')||'—';
  return el('span',{},value);
 });
 matrix.classList.add('member-group-plan');
 const title=t('Plán služeb')+' · '+selected.name;
 matrix.setAttribute('role','region');
 matrix.setAttribute('aria-label',title);
 main.append(panel(title,matrix,'group-plan'));
}

async function plan(staged){
 const generation=state.generation,period=monthQuery(),isAdmin=state.identity.admin,groupView=state.view==='group-plan',main=staged??heading(isAdmin?'dochazka.admin.plan':'dochazka.employee.plan',groupView?t('Skupinový plán služeb'):t('Plán služeb'),t('Upravujte plán přímo v časových buňkách. Uložení je potvrzeno až po načtení skutečného stavu.'));
 let rows=[];
 if(isAdmin){
  const data=await api('api/v1/admin/shift-plan?'+period);if(generation!==state.generation)return;
  const choices=data.available_employments.map(e=>({id:e.id,label:e.display_label,active:e.is_active_in_month!==false}));
  rows=teamWorkbench(main,data.rows,choices,data.selected_employment_ids,'plan',async ids=>{
   await api('api/v1/admin/shift-plan/selection',{method:'PUT',body:{year:Number(period.get('year')),month:Number(period.get('month')),employment_ids:ids}});
   if(state.generation===generation){workspace.detail=null;await refreshClocks();}
  });
  if(data.rows.length&&!rows.length)return;
 }
 else{
  const emps=await api('api/v1/attendance/employments?'+period);if(generation!==state.generation)return;
  if(!emps.some(e=>e.id===state.employment))state.employment=emps[0]?.id;
  const selector=select(t('Úvazek'),'employment',emps.map(e=>[String(e.id),e.label]),String(state.employment??''));
  selector.querySelector('select').addEventListener('change',e=>{state.employment=+e.target.value;render();});main.append(monthBar([selector]));
  if(state.employment){const s=await api('api/v1/attendance?'+period+'&employment_id='+state.employment);rows=[{...s,display_label:s.employment_label,summary:{planned_hours:s.planned_hours},days:s.days.map(d=>({...d,arrival_time:d.planned_arrival_time,departure_time:d.planned_departure_time,status:d.planned_status}))}];}
 }
 if(generation!==state.generation)return;
 if(!rows.length){main.append(notice(t('Ve výběru není žádný úvazek.')));return;}
 if(groupView){
  const matrix=groupMatrix(rows,(row,day)=>{
    const key=row.employment_id+':'+day.date,locked=row.shift_plan_locked||day.is_within_employment_period===false;
    const controls=['arrival_time','departure_time'].map(side=>clock(day[side],{key,disabled:locked||!!day.status,label:day.date+' '+(side==='arrival_time'?t('Průchod 1'):t('Průchod 2'))+t(' úvazek ')+row.employment_id,save:async value=>{await api(adminBase()+'shift-plan',{method:'PUT',body:{employment_id:row.employment_id,date:day.date,arrival_time:side==='arrival_time'?value:day.arrival_time??null,departure_time:side==='departure_time'?value:day.departure_time??null,status:null}});}}));
    return el('div',{class:'plan-cell'},day.status?el('span',{},statuses[day.status]??day.status):controls,!locked?button('⋯',()=>dayMenu(row,day,'plan')):null);
  });
  bindPlanMatrix(matrix,rows);
  main.append(panel(t('Plán služeb'),matrix,'group-plan'));return;
 }
 for(const row of rows){
  const cols=row.display_metrics??[],summary=row.summary??row,plannedTotals=summary.planned??row.planned,absences=summary.status_metrics??row.status_metrics;
  const grid=table([t('Datum'),t('Den'),t('Průchod 1'),t('Průchod 2'),...cols.map(k=>k==='total'?t('Plán (h)'):(metricNames[k]??k)+' (h)')],row.days.map(day=>{
   const key=row.employment_id+':'+day.date,locked=row.shift_plan_locked||day.is_within_employment_period===false;
   const dayStatus=day.effective_status??day.status;
   const cell=side=>dayStatus?(statuses[dayStatus]??dayStatus):clock(day[side],{key,disabled:locked,label:day.date+' '+(side==='arrival_time'?t('Průchod 1'):t('Průchod 2'))+t(' úvazek ')+row.employment_id,save:async value=>{await api(adminBase()+'shift-plan',{method:'PUT',body:{employment_id:row.employment_id,date:day.date,arrival_time:side==='arrival_time'?value:day.arrival_time??null,departure_time:side==='departure_time'?value:day.departure_time??null,status:null}});}});
   const date=new Date(day.date+'T12:00:00').toLocaleDateString(locale,{day:'numeric',month:'numeric'});
   return [locked||!!(dayStatus&&!day.status)?date:button(date,()=>dayMenu(row,day,'plan')),dayName(day.date),cell('arrival_time'),cell('departure_time'),...cols.map(k=>hours(k==='total'?day.planned_hours??day.planned?.total?.hours:day.planned?.[k]?.hours))];
  }));
  grid.querySelectorAll('tbody tr').forEach((tr,i)=>planContext(tr,row,row.days[i]));
  main.append(panel(row.display_label??row.employment_label,[
   el('div',{class:'sheet-heading'},el('strong',{},t('Měsíční součet: ')+hours(summary.planned_hours)),el('span',{class:'badge'},row.shift_plan_locked?t('Uzamčeno'):t('Otevřeno')),isAdmin?button(row.shift_plan_locked?t('Odemknout plán'):t('Zamknout plán'),e=>lock(row,'SHIFT_PLAN',e.currentTarget)):null),
   el('div',{class:'metrics'},cols.filter(k=>k!=='total').map(k=>el('span',{class:'badge'},(metricNames[k]??k)+' '+hours(plannedTotals?.[k]?.hours)))),
   grid,absences?el('p',{},t('Celodenní stavy: ')+['holiday','sickness','paragraph'].map(k=>metricNames[k]+' '+hours(absences[k]?.hours)).join(' · ')):null
  ],'group-plan'));
 }
}
const workspace={attendanceIds:null,detail:null,search:''};
const fold=value=>value.normalize('NFD').replace(/\p{M}/gu,'').toLocaleLowerCase(locale);
function chooser(choices,ids,save){
 const search=el('input',{type:'search',value:workspace.search,placeholder:t('Hledat osobu nebo úvazek'),'aria-label':t('Hledat osobu nebo úvazek')});
 const list=el('div',{class:'people-list'});
 const matches=()=>choices.filter(item=>fold(item.label).includes(fold(search.value.trim())));
 async function change(items,checked,focus){
  const next=new Set(ids);
  for(const item of items)if(item.active!==false){if(checked)next.add(item.id);else next.delete(item.id);}
  if(next.size===ids.length&&ids.every(id=>next.has(id)))return;
  fieldset.disabled=true;
  try{
   await save(choices.filter(item=>next.has(item.id)).map(item=>item.id));
   document.querySelector('.people-picker [data-focus="'+focus+'"]')?.focus({preventScroll:true});
  }catch(err){fieldset.disabled=false;draw();showError(fieldset,err);}
 }
 function draw(){
  const found=matches();
  list.replaceChildren(...found.map(item=>{
   const check=el('input',{type:'checkbox',checked:ids.includes(item.id),disabled:item.active===false,'data-focus':item.id});
   check.onchange=()=>change([item],check.checked,item.id);
   return el('label',{class:'people-option'},check,el('span',{},item.label));
  }));
  if(!found.length)list.append(notice(t('Žádné záznamy.')));
 }
 search.oninput=()=>{workspace.search=search.value;draw();};
 const all=button(t('Vybrat zobrazené'),()=>change(matches(),true,'all'));
 const clear=button(t('Zrušit výběr'),()=>change(matches(),false,'clear'));
 all.dataset.focus='all';clear.dataset.focus='clear';
 const fieldset=el('fieldset',{class:'people-picker'},el('legend',{},t('Výběr úvazků pro zobrazení')),search,
  el('div',{class:'actions'},all,clear),list);
 draw();return fieldset;
}
function batchEntry(rows,kind){
 const plan=kind==='plan',year=state.year,month=state.month;
 const dates=[...new Set(rows.flatMap(row=>row.days.map(day=>day.date)))].sort();
 if(!dates.length)return;
 const first=dates[0],last=dates.at(-1),start=dates.find(d=>Number(d.slice(-2))===now.getDate())??first;
 modal(t('Hromadné zadání'),close=>{
  const form=el('form',{class:'batch-form'});
  const dateField=(label,name)=>field(label,name,'date',start,{min:first,max:last,required:true});
  const summary=el('p',{'aria-live':'polite'}),result=el('div',{'aria-live':'polite'});
  const submit=el('button',{type:'submit',class:'primary'},t('Vyplnit prázdné dny'));
  const box=el('fieldset',{},el('div',{class:'batch-fields'},dateField(t('Od'),'start'),dateField(t('Do'),'end'),
   field(t('Průchod 1'),'first','time','',{required:true}),field(t('Průchod 2'),'last','time','',{required:true})),summary,submit);
  form.append(box,result);
  const targets=()=>{
   const value=formData(form);
   return rows.flatMap(row=>row.days.filter(day=>day.date>=value.start&&day.date<=value.end&&day.is_within_employment_period!==false&&
    !(plan?row.shift_plan_locked:row.attendance_locked)&&!day.effective_status&&
    (plan?!day.status&&!day.arrival_time&&!day.departure_time:!day.events.length)).map(day=>({id:row.employment_id,date:day.date})));
  };
  const sync=()=>{const items=targets();submit.disabled=!items.length;summary.textContent=t('Prázdné dny: ')+items.length+' · '+t('Vybráno úvazků: ')+new Set(items.map(item=>item.id)).size;};
  form.oninput=sync;sync();
  form.onsubmit=async event=>{
   event.preventDefault();
   const values=formData(form),items=targets();
   if(box.disabled||!items.length)return;
   if(values.last<=values.first){showError(form,Error(t('Druhý průchod musí být později ve stejném dni.')));return;}
   const dialog=form.closest('dialog'),cancel=e=>e.preventDefault();
   box.disabled=true;dialog.addEventListener('cancel',cancel);const dismiss=dialog.querySelector(':scope > .actions button');dismiss.disabled=true;
   const failures=[],verify=[];
   try{
    for(const item of items){
     const body={employment_id:item.id,only_if_empty:true};
     try{
      if(plan)await api(adminBase()+'shift-plan',{method:'PUT',body:{...body,date:item.date,arrival_time:values.first,departure_time:values.last,status:null}});
      else await api(adminBase()+'attendance/events',{method:'POST',body:{...body,occurred_at:item.date+'T'+values.first+':00',paired_occurred_at:item.date+'T'+values.last+':00'}});
      verify.push(item);
     }catch(err){
      if(err.uncertain)verify.push(item);
      else failures.push(personName(rows.find(row=>row.employment_id===item.id))+' · '+item.date+' · '+err.message);
     }
    }
    const query=new URLSearchParams({year,month});
    const snapshot=await api(adminBase()+(plan?'shift-plan?':'attendance/month?')+query);
    const fresh=new Map((plan?snapshot.rows:snapshot.data).map(row=>[row.employment_id,row]));
    let verified=0;
    const time=value=>new Date(value).toLocaleTimeString('en-GB',{timeZone:'Europe/Prague',hour:'2-digit',minute:'2-digit',hourCycle:'h23'});
    for(const item of verify){
     const day=fresh.get(item.id)?.days.find(day=>day.date===item.date);
     if(day&&(plan?day.arrival_time?.slice(0,5)===values.first&&day.departure_time?.slice(0,5)===values.last:
      day.events.some(e=>time(e.occurred_at)===values.first)&&day.events.some(e=>time(e.occurred_at)===values.last)))verified++;
     else failures.push(item.date+' · '+personName(rows.find(row=>row.employment_id===item.id))+' · '+t('Výsledek nebyl ověřen.'));
    }
    result.replaceChildren(notice(t('Ověřené zápisy: ')+verified+' / '+items.length),...failures.map(message=>notice(message,'warning')));
    await render();
   }catch(err){showError(result,err);}
   finally{dialog.removeEventListener('cancel',cancel);dismiss.disabled=false;}
  };
  return form;
 });
}

function personName(row){return row.user_name??row.employment_label??row.display_label;}
function teamWorkbench(main,rows,choices,ids,kind,saveSelection){
 const controls=el('div',{class:'team-controls'},monthBar(),el('div',{class:'actions'},el('span',{class:'badge'},t('Vybráno úvazků: ')+rows.length),rows.length?button(t('Hromadné zadání'),()=>batchEntry(rows,kind),'primary'):null));
 main.append(panel(t('Zobrazené úvazky'),[controls,chooser(choices,ids,saveSelection)],kind==='plan'?'group-plan':'attendance'));
 if(!rows.length&&kind==='attendance')main.append(notice(t('Ve výběru není žádný úvazek.')));
 const detail=rows.find(row=>row.employment_id===workspace.detail);
 if(rows.length<=1||detail){
  if(detail&&rows.length>1)main.append(button(t('Zpět na přehled'),()=>{workspace.detail=null;render();}));
  return detail?[detail]:rows;
 }
 const dates=[...new Set(rows.flatMap(row=>row.days.map(day=>day.date)))].sort();
 const dayHeader=date=>{const local=new Date(date+'T12:00:00');return el('div',{class:'team-date'},el('small',{},local.toLocaleDateString(locale,{weekday:'short'})),local.toLocaleDateString(locale,{day:'numeric',month:'numeric'}));};
 const matrix=table([t('Úvazek'),...dates.map(dayHeader)],rows.map(row=>{
  const byDate=new Map(row.days.map(day=>[day.date,day]));
  const total=kind==='plan'?row.summary?.planned_hours:row.worked?.total?.hours;
  const openDetail=async date=>{
   workspace.detail=row.employment_id;await render();
   if(typeof date==='string'){
    const target=document.querySelector('[data-day-key="'+row.employment_id+':'+date+'"]');
    target?.focus({preventScroll:true});target?.scrollIntoView({block:'center'});
   }
  };
  const identity=el('div',{class:'team-person'},button(personName(row),openDetail),
   el('small',{},row.employment_title??row.title??employmentNames[row.employment_type]),el('strong',{},hours(total)));
  return [identity,...dates.map(date=>byDate.has(date)?teamDay(row,byDate.get(date),kind,openDetail):'—')];
 }));
 if(kind==='plan')bindPlanMatrix(matrix,rows,dates);
 matrix.classList.add('team-matrix');
 main.append(panel(kind==='plan'?t('Plán služeb'):t('Skutečná docházka'),matrix,kind==='plan'?'group-plan':'attendance'));
 return [];
}
function teamDay(row,day,kind,openDetail){
 const plan=kind==='plan',events=day.events??[],id=row.employment_id;
 const locked=(plan?row.shift_plan_locked:row.attendance_locked)||day.is_within_employment_period===false;
 const status=day.effective_status??day.status;
 if(status)return el('span',{class:'badge'},statuses[status]??status);
 const fields=[0,1].map(index=>{
  const event=index===0?events[0]:events.length>1?events.at(-1):null;
  const value=plan?(index===0?day.arrival_time:day.departure_time):event?new Date(event.occurred_at).toLocaleTimeString(locale,{timeZone:'Europe/Prague',hour:'2-digit',minute:'2-digit',hourCycle:'h23'}):'';
  return clock(value,{key:id+':'+day.date,disabled:locked,label:day.date+' '+t('Průchod ')+(index+1)+t(' úvazek ')+id,save:async next=>{
   if(plan){await api(adminBase()+'shift-plan',{method:'PUT',body:{employment_id:id,date:day.date,arrival_time:index===0?next:day.arrival_time,departure_time:index===1?next:day.departure_time,status:null}});return;}
   const path=adminBase()+'attendance/events'+(event?'/'+event.id:'');
   if(next)await api(path,{method:event?'PUT':'POST',body:{employment_id:id,occurred_at:day.date+'T'+next+':00'}});
   else if(event)await api(path,{method:'DELETE'});
  }});
 });
 return el('div',{class:'team-day'},fields,events.length>2?button('+'+(events.length-2),()=>openDetail(day.date)):null);
}

async function groups(){
 const main=heading('dochazka.admin.groups',t('Skupiny úvazků'),t('Skupiny sdílejí plán služeb. Docházka a přístupy k dalším úvazkům zůstávají oddělené.'));const {groups}=await api('api/v1/admin/employment-groups');
 const generation=state.generation;
 const editor=async group=>{
  try{
   const {available_employments:choices}=await api('api/v1/admin/shift-plan?'+monthQuery());
   if(generation!==state.generation)return;
   const members=new Set(group?.members.map(m=>m.employment_id));
   const visible=new Set(choices.map(e=>e.id));
   const outside=[...members].filter(id=>!visible.has(id));
   modal(group?t('Upravit skupinu'):t('Nová skupina'),close=>{
    const submit=el('button',{type:'submit',class:'primary'},t('Uložit'));
    const form=el('form',{},field(t('Název'),'name','text',group?.name??'',{required:true}),
     choices.map(e=>el('label',{class:'check-field'},el('input',{name:'employment',type:'checkbox',value:e.id,checked:members.has(e.id)}),e.display_label)),submit);
    form.addEventListener('submit',async e=>{
     e.preventDefault();
     if(submit.disabled)return;
     submit.disabled=true;
     try{
      const data=new FormData(form);
      const body={name:data.get('name'),employment_ids:[...outside,...data.getAll('employment').map(Number)]};
      if(group){
       await api('api/v1/admin/employment-groups/'+group.id,{method:'PUT',body:{...body,expected_name:group.name,expected_membership_version:group.membership_version}});
      }else await api('api/v1/admin/employment-groups',{method:'POST',body});
      if(form.isConnected)close();
      if(generation===state.generation)await render();
     }catch(err){submit.disabled=false;showError(form,err);}
    });
    return form;
   });
  }catch(err){if(generation===state.generation)error(err);}
 };
 main.append(button(t('Nová skupina'),()=>editor()),panel(t('Skupiny'),table([t('Název'),t('Členové'),t('Akce')],groups.map(g=>[g.name,g.members.map(m=>el('p',{},m.display_label)),el('div',{class:'actions'},button(t('Upravit'),()=>editor(g)),button(t('Odstranit'),()=>confirm(t('Odstranit skupinu'),t('Úvazky ani jejich data nebudou odstraněny.'),async()=>{await api('api/v1/admin/employment-groups/'+g.id,{method:'DELETE'});await render();})))]))));
}
async function render({propagate=false}={}){const root=document.querySelector('#content'),previous=propagate?[...root.childNodes]:null;const generation=++state.generation;try{let task;if(state.view==='attendance')task=attendance;else if(!state.identity.admin&&['groups','group-plan'].includes(state.view))task=memberGroups;else if(['plan','group-plan'].includes(state.view))task=plan;else if(state.view==='groups')task=groups;else if(['overview','integrations','public-docs'].includes(state.view))task=()=>adminInfo({state,heading,render});else if(['prints','export','print-plan','print-summary'].includes(state.view))task=()=>printing({state,heading,error,render});else throw Error(t('Požadovaný pohled neexistuje.'));const pending=task();document.querySelector('#content').dataset.generation=String(generation);await pending;}catch(e){if(propagate){if(generation===state.generation)root.replaceChildren(...previous);throw e;}if(generation===state.generation)error(e);}}
const loading = document.querySelector('#content h1[aria-busy]');
if (loading) loading.textContent = t('Načítání');
try{state.identity=await api('identity');if(!await restoreLocale(state.identity.languages??['cs']))await render();}catch(e){document.querySelector('#content').replaceChildren(notice(e.message,'error'));}
