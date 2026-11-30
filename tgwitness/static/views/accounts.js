import {accountState} from "../components/account-state.js";

export function createAccounts(context) {
  const {root,tr,getState,getSession,json,loadProfiles,refreshStatus,toast,switchProfile,navigate,diagnose}=context;
  const find=id=>root.querySelector('#'+id), listeners=new AbortController(), selected=new Set();
  let session=getSession(), page=0, working=false, visible=[], operation=null, job=null, recovered=false, pollTimer=null, pollFailures=0, poll=0;
  const make=(tag,cls='',text='')=>{const n=root.ownerDocument.createElement(tag);n.className=cls;n.textContent=text;return n;};
  const on=(node,event,fn)=>node.addEventListener(event,fn,{signal:listeners.signal});
  const profiles=()=>getState().profiles||[];
  const allowed=()=>!!getState().me?.admin&&!getState().status?.demo;
  const empty=p=>accountState(p).kind==='empty';
  const issues=p=>['connection','intake','sources','media'].filter(key=>['failed','degraded','unknown'].includes(p.health?.[key]?.state));
  const warnings=p=>[p.collector?.journal_rollback?'rollback':'',p.collector?.takeover_risk?.risks?.length?'takeover':''].filter(Boolean);
  const problem=p=>!!p.error_type||accountState(p).needsSignIn||issues(p).length>0||warnings(p).length>0;
  const collecting=p=>accountState(p).kind==='collecting';
  const fold=value=>String(value??'').normalize('NFKC').toUpperCase().toLowerCase().normalize('NFKC');
  const searchText=p=>{const a=p.collector?.account;return [a?.name,a?.username,a?.username?'@'+a.username:'',a?.id,p.label,p.id].filter(v=>v!=null&&v!=='').map(fold).join('\n');};
  const eligible=(p,action)=>!p.error_type&&!!p.collector&&(action==='stop'?p.collector.running:
    accountState(p).canStart);
  on(find('account-add-open'),'click',()=>{
    find('account-create-details').open=true;
    find('account-add-label').focus();
    find('account-create-details').scrollIntoView({block:'nearest'});
  });
  for(const [value,label] of [['sign_in','Sign-in required'],['paused','Paused']]){
    if(![...find('accounts-filter').options].some(option=>option.value===value))find('accounts-filter').add(new Option(tr(label),value));
  }
  const panel=make('section','accounts-operation'),panelTitle=make('h2','accounts-operation-title'),panelCounts=make('p','accounts-operation-counts');
  const panelProgress=make('progress','accounts-operation-progress'),panelNotice=make('p','notice warning accounts-operation-notice'),panelCheck=make('button','secondary small',tr('Check again'));
  const panelActions=make('div','accounts-operation-actions'),panelRetry=make('button','primary small'),panelCancel=make('button','secondary small',tr('Cancel remaining')),panelClose=make('button','quiet small',tr('Close'));
  const panelDetails=make('details','accounts-operation-items'),panelSummary=make('summary','',tr('Result for each workspace')),panelList=make('ul');
  panel.hidden=true;panel.setAttribute('aria-labelledby','accounts-operation-title');panelTitle.id='accounts-operation-title';panelTitle.tabIndex=-1;
  panelNotice.hidden=true;panelNotice.setAttribute('role','status');panelProgress.setAttribute('aria-labelledby','accounts-operation-title');
  for(const button of [panelCheck,panelRetry,panelCancel,panelClose])button.type='button';
  panelNotice.append(make('span'),panelCheck);panelActions.append(panelRetry,panelCancel,panelClose);panelDetails.append(panelSummary,panelList);
  panel.append(panelTitle,panelCounts,panelProgress,panelNotice,panelActions,panelDetails);find('accounts-result').after(panel);
  const stateNames={pending:'Pending',working:'In progress',done:'Done',skipped:'Skipped',failed:'Failed'};
  const codeNames={started:'Collection resumed',paused:'Paused',already_running:'Already collecting',not_running:'Already paused',no_session:'No signed-in account',
    sign_in:'Sign-in required',cancelled:'Cancelled before it ran',interrupted:'Interrupted when the panel stopped',timeout:'No answer in time',unavailable:'Workspace unavailable'};
  function resetSession(){
    session=getSession();operation=null;selected.clear();working=false;page=0;
    job=null;recovered=false;poll++;clearTimeout(pollTimer);pollTimer=null;pollFailures=0;panel.hidden=true;panelList.replaceChildren();
    find('accounts-result').hidden=true;find('accounts-result').textContent='';find('accounts-result').classList.remove('sr-only');delete find('accounts-result').dataset.phase;
    find('accounts-search').value='';find('accounts-filter').value='all';find('accounts-sort').value='attention';
    find('accounts-overview').replaceChildren();find('accounts-selected').textContent=tr('{n} selected',{n:0});
  }
  function summary(){
    const list=profiles(), facts=[['workspaces',tr('Workspaces'),list.length,'all'],['collecting',tr('Collecting'),list.filter(collecting).length,'collecting'],
      ['sign_in',tr('Sign-in required'),list.filter(p=>accountState(p).needsSignIn).length,'sign_in'],
      ['empty',tr('Not connected'),list.filter(empty).length,'empty'],
      ['paused',tr('Paused'),list.filter(p=>accountState(p).kind==='paused').length,'paused'],
      ['problems',tr('Needs attention'),list.filter(problem).length,'attention']];
    const box=find('accounts-overview');
    for(const [id,label,value,filter] of facts){
      let item=box.querySelector('[data-count="'+id+'"]');
      if(!item){item=make('button','accounts-total');item.type='button';item.dataset.count=id;item.append(make('strong'),make('span','',label));box.append(item);
        on(item,'click',()=>{find('accounts-search').value='';find('accounts-filter').value=filter;page=0;updateStatus();});}
      item.firstElementChild.textContent=value.toLocaleString(document.documentElement.lang||undefined);
      item.hidden=value===0&&filter!=='all'&&find('accounts-filter').value!==filter;
      item.setAttribute('aria-pressed',String(find('accounts-filter').value===filter));
    }
  }
  async function openWorkspace(id,target){
    if(!getState().me?.admin)return;
    if(getState().profile!==id)await switchProfile(id);
    if(getState().profile!==id||!getState().token)return;
    if(target==='connection'||target==='start')await navigate(target);else diagnose(target);
  }
  function decorate(card){
    const id=card.dataset.profile;
    let label=card.querySelector('.account-select');
    if(!label){label=make('label','account-select');const check=make('input');check.type='checkbox';
      on(check,'change',()=>{check.checked?selected.add(id):selected.delete(id);controls();});label.append(check);card.prepend(label);}
    const p=card.profileData,account=accountState(p);card.dataset.accountState=account.kind;
    label.firstElementChild.checked=selected.has(id);label.firstElementChild.disabled=working||!allowed()||!!p.error_type;
    label.firstElementChild.setAttribute('aria-label',tr('Select {name}',{name:p.label}));
    let connection=card.querySelector('[data-action="connect"]');
    if(connection){connection.hidden=!empty(p)&&!account.needsSignIn;connection.disabled=working||!allowed();
      connection.textContent=tr(account.needsSignIn?'Sign in again':'Connect');}
    const toggle=card.querySelector('[data-action="toggle"]');
    if(toggle){toggle.disabled=working||!allowed()||!eligible(p,p.collector?.running?'stop':'start');
      toggle.hidden=account.needsSignIn||account.kind==='empty';}
    let attention=card.querySelector('.account-problems');
    if(!attention){attention=make('div','account-problems');card.append(attention);}
    const found=issues(p), prior=new Map([...attention.children].filter(n=>n.dataset.part).map(n=>[n.dataset.part,n]));
    if(account.needsSignIn&&!found.includes('connection'))found.unshift('connection');
    const names={connection:tr('Connection'),intake:tr('Event intake'),sources:tr('Sources'),media:tr('Media queue')};
    for(const part of found){let button=prior.get(part);if(!button){button=make('button','text-link',names[part]);button.type='button';button.dataset.part=part;
      on(button,'click',()=>openWorkspace(id,part).catch(error=>toast(error.message,true)));attention.append(button);}
      button.textContent=tr(part==='connection'&&account.needsSignIn?'Sign in again':names[part]);
      button.hidden=part==='connection'&&account.needsSignIn&&!!connection;
      button.title=tr(part==='connection'&&account.needsSignIn?'Sign in to this account again':'Open {part} diagnostics',{part:names[part]});}
    for(const [part,button] of prior)if(!found.includes(part))button.remove();
    const flagged=warnings(p),warningNames={rollback:tr('Journal restored from an older copy'),takeover:tr('Takeover risk')};
    for(const kind of ['rollback','takeover']){
      let button=attention.querySelector('[data-warning="'+kind+'"]');
      if(!flagged.includes(kind)){button?.remove();continue;}
      if(!button){button=make('button','text-link account-warning',warningNames[kind]);button.type='button';button.dataset.warning=kind;button.dataset.tone=kind==='rollback'?'danger':'warning';
        button.title=tr('Open this workspace to see the warning');
        on(button,'click',()=>openWorkspace(id,'start').catch(error=>toast(error.message,true)));attention.prepend(button);}
    }
    attention.hidden=!found.length&&!flagged.length;
  }
  function controls(){
    const chosen=profiles().filter(p=>selected.has(p.id)), count=selected.size;
    find('accounts-selected').textContent=tr('{n} selected',{n:count});
    for(const id of ['accounts-selected','accounts-pause','accounts-resume','accounts-clear'])find(id).hidden=false;
    find('accounts-bulk').classList.toggle('has-selection',!!count);
    find('accounts-pause').disabled=working||!allowed()||!chosen.some(p=>eligible(p,'stop'));
    find('accounts-resume').disabled=working||!allowed()||!chosen.some(p=>eligible(p,'start'));
    find('accounts-clear').disabled=working||!count;
    const pick=find('accounts-select-page'), selectable=visible.filter(p=>!p.error_type);
    pick.disabled=working||!allowed()||!selectable.length;pick.checked=!!selectable.length&&selectable.every(p=>selected.has(p.id));
    pick.indeterminate=!pick.checked&&selectable.some(p=>selected.has(p.id));
  }
  function updateStatus(){
    if(getState().view!=='accounts')return;
    if(session!==getSession())resetSession();
    if(!recovered&&allowed())void recover();
    const list=profiles(), known=new Set(list.map(p=>p.id));for(const id of selected)if(!known.has(id))selected.delete(id);
    summary();
    const terms=fold(find('accounts-search').value).split(/\s+/).filter(Boolean),filter=find('accounts-filter').value,sort=find('accounts-sort').value;
    const filtered=list.filter(p=>(!terms.length||(text=>terms.every(term=>text.includes(term)))(searchText(p)))&&
      (filter==='all'||filter==='attention'&&problem(p)||filter==='collecting'&&collecting(p)||filter==='offline'&&!collecting(p)||filter==='empty'&&empty(p)||
        filter==='sign_in'&&accountState(p).needsSignIn||filter==='paused'&&accountState(p).kind==='paused'));
    filtered.sort((a,b)=>(sort==='attention'?Number(problem(b))-Number(problem(a)):sort==='events'?(b.stats?.total||0)-(a.stats?.total||0):sort==='pending'?(b.collector?.media_pending||0)-(a.collector?.media_pending||0):0)||a.label.localeCompare(b.label));
    page=Math.min(page,Math.max(0,Math.ceil(filtered.length/10)-1));visible=filtered.slice(page*10,page*10+10);
    const shown=new Set(visible.map(p=>p.id)),cards=new Map([...root.querySelectorAll('.account-card')].map(n=>[n.dataset.profile,n])),box=find('accounts-list');
    for(const card of cards.values()){decorate(card);card.hidden=!shown.has(card.dataset.profile);}
    let cursor=box.firstElementChild;
    for(const p of [...filtered,...list.filter(p=>!filtered.includes(p))]){const card=cards.get(p.id);if(!card)continue;
      if(card!==cursor)box.insertBefore(card,cursor);cursor=card.nextElementSibling;}
    find('accounts-empty').hidden=!!filtered.length;
    find('accounts-page').textContent=filtered.length?tr('{first}–{last} of {total}',{first:page*10+1,last:Math.min((page+1)*10,filtered.length),total:filtered.length}):tr('0 workspaces');
    find('accounts-prev').disabled=page===0;find('accounts-next').disabled=(page+1)*10>=filtered.length;controls();
  }
  function itemReason(item){
    if(item.message)return tr(item.message);
    return item.code&&codeNames[item.code]?tr(codeNames[item.code]):'';
  }
  function showJob(){
    const result=find('accounts-result');
    if(!job){panel.hidden=true;result.hidden=true;result.textContent='';result.classList.remove('sr-only');delete result.dataset.phase;return;}
    const c=job.counts,total=job.items.length,left=c.pending+c.working,lang=document.documentElement.lang||undefined;
    panel.hidden=false;panel.dataset.state=job.running?'running':c.failed?'failed':'finished';
    panelTitle.textContent=job.running?tr(job.action==='stop'?'Pausing workspaces: {n}…':'Resuming workspaces: {n}…',{n:total}):
      job.interrupted&&left?tr('Interrupted before every workspace was handled'):job.cancelled?tr('Bulk operation cancelled'):
      tr(job.action==='stop'?'Pause finished':'Resume finished');
    const summary=tr('Done: {done} · skipped: {skipped} · pending: {pending} · failed: {failed}',
      {done:c.done.toLocaleString(lang),skipped:c.skipped.toLocaleString(lang),pending:left.toLocaleString(lang),failed:c.failed.toLocaleString(lang)});
    panelCounts.textContent=summary;panelProgress.max=Math.max(1,total);panelProgress.value=total-left;
    const phase=job.id+':'+job.attempt+':'+(job.running?'running':'finished');result.hidden=false;result.classList.add('sr-only');
    if(result.dataset.phase!==phase){result.dataset.phase=phase;result.textContent=panelTitle.textContent+' · '+summary;}
    const retryable=job.running?0:c.failed+left;
    panelRetry.hidden=!retryable;panelRetry.textContent=tr(left?'Retry unfinished ({n})':'Retry failed ({n})',{n:retryable.toLocaleString(lang)});panelRetry.disabled=!allowed();
    panelCancel.hidden=!job.running||job.cancelled||!c.pending;panelClose.hidden=job.running;
    const order={failed:0,working:1,pending:2,skipped:3,done:4},items=[...job.items].sort((a,b)=>order[a.state]-order[b.state]);
    panelList.replaceChildren(...items.map(item=>{const row=make('li','accounts-operation-item'),reason=itemReason(item);row.dataset.state=item.state;
      row.append(make('span','accounts-operation-name',item.label),make('span','accounts-operation-state',tr(stateNames[item.state]||item.state)));
      if(reason)row.append(make('span','accounts-operation-reason',reason));return row;}));
    if(c.failed&&!job.running)panelDetails.open=true;
    const focus=root.ownerDocument.activeElement;
    if(panel.contains(focus)&&focus.hidden&&focus!==panelTitle)(panelRetry.hidden?panelClose:panelRetry).focus();
  }
  function schedulePoll(delay){
    clearTimeout(pollTimer);const ticket=++poll;
    pollTimer=setTimeout(()=>{if(ticket===poll)void refreshJob();},delay);
  }
  async function refreshJob(){
    if(!job||listeners.signal.aborted)return;
    const ticket=poll,started=getSession(),id=job.id;
    try{
      const value=await json('accounts/bulk/'+encodeURIComponent(id),undefined,{root:true});
      if(ticket!==poll||started!==getSession()||job?.id!==id)return;
      pollFailures=0;panelNotice.hidden=true;await accept(value);
    }catch(error){
      if(ticket!==poll||started!==getSession()||error.name==='StaleView')return;
      if(error.status===404){job=null;working=false;showJob();updateStatus();return;}
      pollFailures++;panelNotice.hidden=false;
      panelNotice.firstElementChild.textContent=tr('Lost contact with the panel. The operation continues there; its state is checked again shortly.')+(error.status?' '+error.message:'');
      schedulePoll(Math.min(15000,1500*2**Math.min(pollFailures,4)));
    }
  }
  async function accept(value){
    const finishing=job?.running&&!value.running;job=value;working=!!value.running;
    if(!value.running)for(const item of value.items)if(item.state==='done')selected.delete(item.profile);
    showJob();updateStatus();
    if(value.running){schedulePoll(1500);return;}
    if(finishing){const started=getSession();await loadProfiles();if(started===getSession())await refreshStatus();}
  }
  async function recover(){
    recovered=true;const started=getSession();
    try{
      const value=await json('accounts/bulk',undefined,{root:true});
      if(started!==getSession()||job)return;
      const latest=(value.operations||[]).find(item=>!item.dismissed);if(latest)await accept(latest);
    }catch(error){if(started===getSession()&&error.name!=='StaleView')recovered=false;}
  }
  async function control(action){
    if(!job)return;
    const started=getSession(),id=job.id;
    try{
      const value=await json('accounts/bulk/'+encodeURIComponent(id)+'/'+action,{},{root:true});
      if(started!==getSession()||job?.id!==id)return;
      if(action==='dismiss'){job=null;working=false;poll++;clearTimeout(pollTimer);showJob();updateStatus();return;}
      pollFailures=0;panelNotice.hidden=true;await accept(value);
      if(action==='retry')panelTitle.focus();
    }catch(error){
      if(started!==getSession()||error.name==='StaleView')return;
      if(action==='dismiss'){job=null;working=false;showJob();updateStatus();return;}
      toast(error.message,true);
    }
  }
  async function run(action){
    if(working||!allowed()||listeners.signal.aborted)return;
    if(session!==getSession()){resetSession();updateStatus();return;}
    const chosen=profiles().filter(p=>selected.has(p.id)&&eligible(p,action));if(!chosen.length)return;
    const started=getSession(),ticket={};operation=ticket;working=true;
    const current=()=>operation===ticket&&started===getSession()&&!listeners.signal.aborted;
    updateStatus();
    const text=action==='stop'?tr('Pause {n} workspaces? New messages, edits and deletions will not be collected while paused. Missed activity can only be recovered partly.',{n:chosen.length}):
      tr('Resume {n} workspaces? They will connect to Telegram and collect their selected sources. Telegram request limits still apply.',{n:chosen.length});
    let launched=false;
    try{
      if(!(await window.TgWitnessDialogs.confirm(text+'\n\n'+chosen.map(p=>p.label).join('\n')))||!current()||!allowed())return;
      const value=await json('accounts/bulk',{action,profiles:chosen.map(p=>p.id)},{root:true});
      if(!current())return;
      launched=true;operation=null;pollFailures=0;panelNotice.hidden=true;await accept(value);
      if(started===getSession())panelTitle.focus();
    }catch(error){if(current()&&error.name!=='StaleView'){recovered=false;toast(error.message,true);}}
    finally{if(!launched&&operation===ticket){operation=null;working=false;updateStatus();}}
  }
  for(const id of ['accounts-search','accounts-filter','accounts-sort'])on(find(id),id==='accounts-search'?'input':'change',()=>{page=0;updateStatus();});
  on(find('accounts-prev'),'click',()=>{page--;updateStatus();});on(find('accounts-next'),'click',()=>{page++;updateStatus();});
  on(find('accounts-select-page'),'change',event=>{for(const p of visible)if(!p.error_type)event.target.checked?selected.add(p.id):selected.delete(p.id);updateStatus();});
  on(find('accounts-clear'),'click',()=>{selected.clear();updateStatus();});
  on(find('accounts-pause'),'click',()=>run('stop'));
  on(find('accounts-resume'),'click',()=>run('start'));
  on(panelRetry,'click',()=>control('retry'));on(panelCancel,'click',()=>control('cancel'));on(panelClose,'click',()=>control('dismiss'));
  on(panelCheck,'click',()=>{poll++;clearTimeout(pollTimer);void refreshJob();});
  on(find('fleet-group-new'),'click',()=>{find('accounts-groups').open=true;});
  return {ownsRows:true,updateStatus,enter:updateStatus,resetSession,leave(){},destroy(){listeners.abort();resetSession();}};
}
