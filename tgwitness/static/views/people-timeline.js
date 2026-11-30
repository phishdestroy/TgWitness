import {createProfileCollection} from './profile-collection.js?v=3';

export function createPeopleTimeline({root, json, tr, owner, active, record, formatTime,canCollect,attachment,single=false,onClose=null,actions=null}) {
  const node=(tag,text='',cls='')=>{const el=document.createElement(tag);el.textContent=text;el.className=cls;return el;};
  let bound=null, request=0, offset=0, person=null, days=7, mode='all', pending=false, lastLoad=0;
  const rhythms=new Map(),memory={person:null,opened:[],scroll:0,numbers:false};
  const collection=createProfileCollection({json,tr,owner,active,record,formatTime,canCollect,attachment,onComplete:()=>load(true)});
  const current=(key,ticket)=>active()&&owner()===key&&bound===key&&ticket===request;
  const labels={online:'Online observed',offline:'Offline observed',unknown:'Unknown',recently:'Recently',last_week:'Within a week',last_month:'Within a month',
    joined:'Joined',left:'Left',removed:'Removed',banned:'Banned',restricted:'Restricted',admin:'Administrator',member:'Member',absent:'No longer present',
    quiet:'No recent messages observed',recent:'Recent messages observed',never_posted:'No saved messages',
    no_recorded_gap:'No recorded collection gap in this period; visibility may still be incomplete.',interrupted:'Collection was interrupted or settings changed in this period.',unknown_coverage:'Coverage is unconfirmed for this period.'};
  const label=value=>tr(labels[value]||value||'Unknown');
  function button(text,work,cls='secondary'){const b=node('button',tr(text),cls);b.type='button';b.addEventListener('click',work);return b;}
  function guard(work){return async()=>{const key=owner();try{await work();}catch(error){const status=root.querySelector('.people-timeline-status');if(active()&&key===owner()&&status)status.textContent=error.message;}};}
  function mount(){
    root.replaceChildren();const box=node('section','','people-timeline padded'+(single?' person-card-body':'')),heading=node('div','','people-timeline-toolbar');
    if(single){const head=node('div','','person-card-head'),close=button('Close',()=>onClose?.(),'quiet');head.append(node('h3',tr('Profile')),close);box.append(head);
      collection.mount(box);box.append(node('p','','hint people-timeline-status'),node('div','','people-timeline-content'));root.append(box);return;}
    box.append(node('h3',tr('People')));
    const gather=node('details','','people-collect');gather.append(node('summary',tr('People profiles')));collection.mount(gather);box.append(gather);
    const filter=node('select');filter.setAttribute('aria-label',tr('Filter participants'));filter.id='people-timeline-filter';
    for(const [key,text] of [['all','All observed users'],['quiet','No recent messages observed'],['departed','Left, removed or banned'],['deleted','Account marked deleted'],['never_posted','No saved messages']])filter.append(new Option(tr(text),key));
    filter.value=mode;filter.addEventListener('change',()=>{mode=filter.value;offset=0;person=null;load(true);});
    const field=node('label',tr('Silence threshold, days')),input=node('input');input.type='number';input.min='1';input.max='365';input.value=String(days);input.id='people-timeline-days';field.append(input);
    input.addEventListener('change',()=>{if(!input.reportValidity())return;days=input.valueAsNumber;offset=0;load(true);});
    heading.append(filter,field,button('Refresh',guard(()=>load(true))));box.append(heading,node('p','','hint people-timeline-status'),node('div','','people-timeline-content'));root.append(box);
  }
  function blocks(){const seen=new Map();return [...root.querySelectorAll('.people-timeline details')].map(item=>{const n=seen.get(item.className)||0;seen.set(item.className,n+1);return [item,item.className+'#'+n];});}
  const shownPerson=()=>root.querySelector('.people-timeline.person-open>.people-timeline-content')?.dataset.person??null;
  root.addEventListener('toggle',()=>{if(root.querySelector('.people-timeline'))memory.opened=blocks().filter(([item])=>item.open).map(([,name])=>name);},true);
  root.addEventListener('scroll',()=>{if(memory.person!==null&&shownPerson()===memory.person)memory.scroll=root.scrollTop;},{passive:true});
  function restore(same){
    for(const [item,name] of blocks())if((same||!item.closest('.people-timeline-content'))&&memory.opened.includes(name)&&!item.open)item.open=true;
    if(same)root.scrollTop=memory.scroll;
  }
  function summary(data){
    const status=root.querySelector('.people-timeline-status');status.textContent=label(data.coverage==='unknown'?'unknown_coverage':data.coverage);
  }
  async function load(force=false){
    if(!active())return;
    const key=owner();let remounted=false;
    if(bound!==key||!root.querySelector('.people-timeline')){
      if(bound!==key){offset=0;person=null;rhythms.clear();Object.assign(memory,{person:null,opened:[],scroll:0});}
      bound=key;request++;pending=false;lastLoad=0;mount();remounted=true;
    }
    if(force)void collection.refresh();
    if(!force&&!remounted&&(pending||person!==null||Date.now()-lastLoad<15000))return;
    const ticket=++request,chat=key.split(':').at(-1);pending=true;
    lastLoad=Date.now();
    try{
      const query=person?`people/${person}?quiet_days=${days}`:`people?offset=${offset}&limit=100&quiet_days=${days}&mode=${mode}`;
      const data=await json(`chats/${encodeURIComponent(chat)}/${query}`);if(!current(key,ticket))return;
      summary(data);const box=root.querySelector('.people-timeline'),content=root.querySelector('.people-timeline-content');
      const same=person!==null&&memory.person===String(person);
      box.classList.toggle('person-open',person!==null);content.replaceChildren();content.dataset.person=person===null?'':String(person);
      if(person)detail(content,data,key,ticket);else list(content,data);
      restore(same);memory.person=person===null?null:String(person);if(!same)memory.scroll=root.scrollTop;
    }catch(error){if(current(key,ticket))root.querySelector('.people-timeline-status').textContent=error.message;}
    finally{if(current(key,ticket))pending=false;}
  }
  function list(content,data){
    content.append(node('p',tr('Observed users: {count}').replace('{count}',data.total),'hint'));
    const table=node('table','','people-table'),head=node('tr');
    const seen=key=>data.people.some(item=>(item[key]?.state||'unknown')!=='unknown'),status=seen('status'),membership=seen('membership');
    for(const title of ['Person','Messages','Last message',...(status?['Observed status']:[]),...(membership?['Membership']:[])])head.append(node('th',tr(title)));
    const thead=node('thead');thead.append(head);table.append(thead);const body=node('tbody');
    for(const item of data.people){const row=node('tr'),who=node('td'),name=item.profile.display_name||`ID ${item.user_id}`;
      const open=button(name,()=>{person=item.user_id;load(true);},'text-link');open.dataset.personId=String(item.user_id);who.append(open,node('small',` ID ${item.user_id}`));
      if(item.profile.flags?.deleted)who.append(node('p',tr('Account marked deleted'),'bad'));
      row.append(who,node('td',String(item.messages)),node('td',item.last_message_at?formatTime(item.last_message_at):'—'));
      if(status)row.append(node('td',label(item.status.state)));if(membership)row.append(node('td',label(item.membership.state)));
      if(item.activity==='quiet')row.children[2].append(node('p',label('quiet'),'hint'));body.append(row);
    }
    table.append(body);const scroll=node('div','','people-timeline-table');scroll.append(table);content.append(scroll);
    if(!data.people.length)content.append(node('p',tr('No matching observed users.'),'hint'));
    const pages=node('div','','people-timeline-toolbar');
    if(offset)pages.append(button('Previous',()=>{offset=Math.max(0,offset-100);load(true);}));
    if(offset+data.people.length<data.total)pages.append(button('Next',()=>{offset+=100;load(true);}));content.append(pages);
  }
  function detail(content,data,key,ticket){
    const p=data.person;if(!single)content.append(button('Back to participants',()=>{person=null;load(true);}));
    if(single&&actions){const bar=node('div','','person-card-actions');bar.append(...actions(p.user_id));content.append(bar);}
    collection.profile(content,p,()=>current(key,ticket));
    if(p.profile.flags?.deleted)content.append(node('p',tr('Telegram marked this account deleted. The cause and exact deletion time are unknown.'),'hint'));
    content.append(node('p',`${label(p.activity)} · ${tr('Last message')}: ${p.last_message_at?formatTime(p.last_message_at):'—'}`,'hint'));
    if(data.last_message_gap_days!=null&&data.last_message_gap_days>=1)content.append(node('p',tr('Gap between the two latest saved message times: {days} days. Historical imports do not mean a return today.').replace('{days}',data.last_message_gap_days.toFixed(1)),'hint'));
    const rhythm=node('details','','person-rhythm'),rhythmKey=key+'|'+p.user_id;rhythm.dataset.rhythm=rhythmKey;rhythm.append(node('summary',tr('Rhythm')),node('div','','person-rhythm-body'));content.append(rhythm);
    paintRhythm(rhythm);
    rhythm.addEventListener('toggle',()=>{if(rhythm.open&&['idle','error'].includes((rhythms.get(rhythmKey)||{state:'idle'}).state))loadRhythm(rhythmKey);});
    const history=node('details','','profile-history');history.append(node('summary',tr('Activity timeline')));content.append(history);
    const events=node('ol','','people-timeline-events');history.append(events);
    function append(items){for(const item of items){const li=node('li'),title={message:item.data.edited?'Message edited':'Message observed',profile:'Profile observed',status:'Status observed',membership:'Membership observed',refresh_requested:'Profile refresh requested',profile_unavailable:'Profile unavailable'}[item.category]||item.category;
      li.append(node('strong',tr(title)),node('small',`${tr('Observed')}: ${formatTime(item.observed_at)}`));
      if(item.source_at)li.append(node('small',`${tr('Source time')}: ${formatTime(item.source_at)}`));
      if(item.category==='status'||item.category==='membership')li.append(node('p',label(item.data.state)));
      if(item.category==='message')li.append(node('p',`#${item.data.message_id} · ${item.data.sent_at?formatTime(item.data.sent_at):tr('Unknown')}`));
      for(const [field,change] of Object.entries(item.data.profile_changes||{}))li.append(node('p',`${field}: ${JSON.stringify(change.before)} → ${JSON.stringify(change.after)}`));
      if(item.data.actor_id)li.append(node('p',`${tr('Actor ID')}: ${item.data.actor_id}`));
      li.append(button(`#${item.event_seq}`,guard(()=>record(item.event_seq)),'text-link'));events.append(li);
    }}append(data.events);
    let before=data.next_before;
    if(before){const more=button('Load earlier observations',guard(async()=>{
      more.disabled=true;try{const chat=key.split(':').at(-1),value=await json(`chats/${encodeURIComponent(chat)}/people/${p.user_id}?before=${before}&quiet_days=${days}`);
        if(!current(key,ticket))return;append(value.events);before=value.next_before;if(!before)more.remove();
      }finally{if(more.isConnected)more.disabled=false;}
    }));history.append(more);}
  }
  function paintRhythm(element){
    const entry=rhythms.get(element.dataset.rhythm)||{state:'idle'},body=element.querySelector('.person-rhythm-body');
    element.dataset.state=entry.state;element.setAttribute('aria-busy',String(['loading','retry'].includes(entry.state)));
    if(entry.state==='ready'){if(body.dataset.state!=='ready'){body.replaceChildren();showRhythm(body,entry.data);}}
    else if(entry.state==='error'){const box=node('div','','person-rhythm-error'),text=node('p',entry.error,'bad');box.setAttribute('role','alert');
      box.append(text,button('Try again',()=>loadRhythm(element.dataset.rhythm)));body.replaceChildren(box);}
    else if(entry.state==='idle')body.replaceChildren();
    else{const text=node('p',tr(entry.state==='retry'?'Trying again…':'Loading…'),'hint');text.setAttribute('role','status');body.replaceChildren(text);}
    body.dataset.state=entry.state;
  }
  async function loadRhythm(rhythmKey){
    const previous=rhythms.get(rhythmKey);if(previous&&['loading','retry','ready'].includes(previous.state))return;
    const [key,userId]=rhythmKey.split('|'),attempt={state:previous?.state==='error'?'retry':'loading'};rhythms.set(rhythmKey,attempt);repaint(rhythmKey);
    let next=null;
    try{next={state:'ready',data:await json(`chats/${encodeURIComponent(key.split(':').at(-1))}/people/${userId}/rhythm`)};}
    catch(error){if(error?.name!=='StaleView')next={state:'error',error:error?.message||tr('Request failed')};}
    if(rhythms.get(rhythmKey)!==attempt)return;
    if(next)rhythms.set(rhythmKey,next);else rhythms.delete(rhythmKey);
    repaint(rhythmKey);
  }
  function repaint(rhythmKey){for(const element of root.querySelectorAll('.person-rhythm'))if(element.dataset.rhythm===rhythmKey)paintRhythm(element);}
  function showRhythm(box,r){
    const lang=document.documentElement.lang||undefined,count=new Intl.NumberFormat(lang),percent=new Intl.NumberFormat(lang,{style:'percent',maximumFractionDigits:0});
    const duration=seconds=>{if(seconds==null)return '—';const [value,unit]=seconds<3600?[Math.max(1,Math.round(seconds/60)),'minute']:[Math.round(seconds/360)/10,'hour'];
      return new Intl.NumberFormat(lang,{style:'unit',unit,unitDisplay:'short',maximumFractionDigits:1}).format(value);};
    const days=new Intl.DateTimeFormat(lang,{weekday:'short',timeZone:'UTC'}),longDays=new Intl.DateTimeFormat(lang,{weekday:'long',timeZone:'UTC'});
    const dayName=index=>days.format(new Date(Date.UTC(2024,0,1+index))),longDay=index=>longDays.format(new Date(Date.UTC(2024,0,1+index)));
    const hourText=hour=>String(hour).padStart(2,'0')+':00–'+String((hour+1)%24).padStart(2,'0')+':00';
    const cellText=(day,hour,value)=>`${longDay(day)}, ${hourText(hour)} UTC · ${tr('Messages')}: ${count.format(value)}`;
    let busiest=null;r.heatmap.forEach((hours,day)=>hours.forEach((value,hour)=>{if(value>0&&(!busiest||value>busiest[2]))busiest=[day,hour,value];}));
    const facts=node('dl','','person-rhythm-facts');
    for(const [title,value] of [[tr('Messages'),count.format(r.messages)],[tr('Active days'),count.format(r.active_days)],
      [tr('Starts after {hours} h of silence').replace('{hours}',r.pause_hours),count.format(r.started_after_pause)],
      [tr('Median reply time'),duration(r.median_reply_seconds)],[tr('Longest run in a row'),count.format(r.longest_run)],
      [tr('Night share, 00–06 UTC'),r.night_share==null?'—':percent.format(r.night_share)],
      [tr('Busiest hour, UTC'),busiest?`${dayName(busiest[0])} ${hourText(busiest[1])} · ${count.format(busiest[2])}`:'—']]){const row=node('div');row.append(node('dt',title),node('dd',value));facts.append(row);}
    const table=node('table','','person-rhythm-heat'),caption=node('caption',tr('Weekday × hour, UTC. Counted from the saved messages of this chat.')),head=node('tr');
    table.setAttribute('role','grid');table.setAttribute('aria-readonly','true');
    const corner=node('th');corner.setAttribute('aria-label',tr('Weekday'));head.append(corner);
    for(let hour=0;hour<24;hour++){const th=node('th',hour%6?'':String(hour));th.scope='col';th.setAttribute('aria-label',hourText(hour));head.append(th);}
    const body=node('tbody'),peak=Math.max(1,...r.heatmap.flat()),cells=[];
    r.heatmap.forEach((hours,index)=>{const row=node('tr'),label=node('th',dayName(index));label.scope='row';label.setAttribute('aria-label',longDay(index));row.append(label);cells.push([]);
      hours.forEach((value,hour)=>{const cell=node('td'),text=node('span',count.format(value),'person-rhythm-value');
        cell.style.setProperty('--level',String(Math.round(value/peak*100)));cell.title=`${dayName(index)} ${String(hour).padStart(2,'0')}:00 · ${count.format(value)}`;
        cell.setAttribute('aria-label',cellText(index,hour,value));cell.tabIndex=-1;cell.dataset.day=String(index);cell.dataset.hour=String(hour);text.setAttribute('aria-hidden','true');cell.append(text);
        if(!value)cell.className='empty';cells.at(-1).push(cell);row.append(cell);});body.append(row);});
    const thead=node('thead');thead.append(head);table.append(caption,thead,body);
    const readout=node('p','','hint person-rhythm-readout');readout.setAttribute('aria-live','polite');
    const mode=on=>{memory.numbers=on;table.classList.toggle('numbers',on);toggle.setAttribute('aria-pressed',String(on));toggle.textContent=tr(on?'Show shading':'Show numbers');};
    const toggle=button('Show numbers',()=>mode(!memory.numbers),'quiet small person-rhythm-mode');mode(memory.numbers);
    const tools=node('div','','person-rhythm-tools'),scroll=node('div','','person-rhythm-scroll');
    tools.append(toggle,node('span',tr('Use the arrow keys to move between hours.'),'hint'));scroll.append(table);
    const start=busiest?cells[busiest[0]][busiest[1]]:cells[0]?.[0];if(start)start.tabIndex=0;
    const focusCell=cell=>{if(!cell)return;for(const row of cells)for(const item of row)item.tabIndex=item===cell?0:-1;cell.focus();};
    table.addEventListener('focusin',event=>{const cell=event.target.closest('td');if(cell)readout.textContent=cellText(+cell.dataset.day,+cell.dataset.hour,r.heatmap[+cell.dataset.day][+cell.dataset.hour]);});
    table.addEventListener('keydown',event=>{
      const cell=event.target.closest('td');if(!cell||event.altKey||event.metaKey)return;
      const day=+cell.dataset.day,hour=+cell.dataset.hour,last=cells.length-1;
      const moves={ArrowRight:[day,Math.min(23,hour+1)],ArrowLeft:[day,Math.max(0,hour-1)],ArrowDown:[Math.min(last,day+1),hour],ArrowUp:[Math.max(0,day-1),hour],
        Home:event.ctrlKey?[0,0]:[day,0],End:event.ctrlKey?[last,23]:[day,23],PageUp:[0,hour],PageDown:[last,hour]};
      if(document.documentElement.dir==='rtl')[moves.ArrowRight,moves.ArrowLeft]=[moves.ArrowLeft,moves.ArrowRight];
      const target=moves[event.key];if(!target)return;event.preventDefault();focusCell(cells[target[0]][target[1]]);
    });
    box.append(facts,tools,scroll,readout);if(r.limited)box.append(node('p',tr('Only the latest {n} saved messages are included.').replace('{n}',count.format(r.limit)),'hint'));
  }
  function openPerson(userId){
    const key=owner();if(bound!==key||!root.querySelector('.people-timeline')){bound=key;request++;offset=0;pending=false;lastLoad=0;rhythms.clear();mount();}
    person=userId;pending=false;return load(true);
  }
  return {load,openPerson,reset(){collection.reset();bound=null;request++;pending=false;lastLoad=0;person=null;rhythms.clear();Object.assign(memory,{person:null,opened:[],scroll:0});}};
}
