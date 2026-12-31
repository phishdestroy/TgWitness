(() => {
  'use strict';
  const iconURL=new URL('./services-icons.svg',document.currentScript.src).href;
  const marks=new Set('telegram discord ntfy gmail matrix signal whatsapp mattermost rocketdotchat zulip pushbullet pagerduty ifttt homeassistant nextcloud synology mastodon googlechat streamlabs googledrive dropbox mega cloudflare backblaze rclone hetzner digitalocean vultr github protondrive box minio wasabi'.split(' '));
  const aliases={tgram:'telegram',email:'gmail','google mail':'gmail','google drive':'googledrive','microsoft teams':'teams'};
  const owner=()=>state.workspaceRevision+':'+state.profile;
  let bound=null, catalog=null, selected=null, storageDirty=false, linksDirty=false, domainsDirty=false, domainsWait=null, botDirty=false, mode='backup', loading=null;
  function brand(name){
    const key=aliases[name.toLowerCase()]||name.toLowerCase().replace(/[^a-z0-9]/g,''),el=node('span','service-brand');
    el.dataset.service=key;el.title=name;el.setAttribute('aria-hidden','true');
    if(marks.has(key)){const svg=document.createElementNS('http://www.w3.org/2000/svg','svg'),use=document.createElementNS(svg.namespaceURI,'use');use.setAttribute('href',iconURL+'#'+key);svg.append(use);el.append(svg);}
    else el.textContent=name.slice(0,1).toUpperCase();return el;
  }
  panelQueries('[data-service-icons]').forEach(row=>row.dataset.serviceIcons.split(',').forEach(name=>row.append(brand(name))));
  function clear(){bound=null;storageDirty=linksDirty=domainsDirty=botDirty=modeChosen=false;storageChannel=null;storageMode('backup');linksWait=clearTimeout(linksWait);$('links-form').reset();$('links-list').replaceChildren();domainsWait=clearTimeout(domainsWait);$('domains-form').reset();$('domains-list').replaceChildren();selected=null;loading=null;show('service-setup',false);$('service-setup').replaceChildren();show('storage-conflicts',false);$('storage-conflicts').replaceChildren();$('storage-form').reset();$('operator-bot-form').reset();$('services-search').value='';}
  function list(){
    if(!catalog)return;
    const query=$('services-search').value.toLowerCase().trim(),box=$('services-catalog');box.replaceChildren();
    const popular=['Telegram','Discord','Slack','NTFY','Email','Matrix','Gotify','Pushover'];
    const rows=catalog.services.filter(s=>(s.name+' '+s.protocols.join(' ')).toLowerCase().includes(query)).sort((a,b)=>{
      const rank=x=>popular.indexOf(x)<0?100:popular.indexOf(x);return rank(a.name)-rank(b.name)||a.name.localeCompare(b.name);});
    $('services-count').textContent=tr('{shown} of {total} services',{shown:rows.length,total:catalog.count});
    for(const item of rows){const button=node('button','service-choice');button.type='button';button.setAttribute('aria-pressed',String(selected===item.name));button.append(brand(item.name),node('strong','',item.name));button.addEventListener('click',()=>choose(item));box.append(button);}
    if(!rows.length)box.append(node('p','hint',tr('No matching service. Try another name.')));
  }
  function choose(item){
    selected=item.name;list();const box=$('service-setup');box.replaceChildren();show('service-setup',true);
    const heading=node('h3');heading.append(brand(item.name),node('span','',item.name));box.append(heading);
    const select=node('select');select.setAttribute('aria-label',tr('Connection format'));
    item.templates.forEach(t=>select.append(new Option(t,t)));box.append(select);
    const fields=node('div','service-fields');box.append(fields);
    function inputs(){fields.replaceChildren();for(const key of new Set((select.value.match(/\{[^}]+\}/g)||[]).map(t=>t.slice(1,-1)))){
      const spec=item.tokens[key]||{},label=node('label','',String(spec.name||key));let input;
      if(key==='schema'){input=node('select');for(const p of item.protocols)input.append(new Option(p,p));input.value=item.secure_protocols[0]||item.protocols[0];}
      else {input=node('input');input.type=spec.private?'password':'text';input.autocomplete=spec.private?'new-password':'off';input.spellcheck=false;if(spec.default!=null)input.value=String(spec.default);}
      input.dataset.token=key;label.append(input);fields.append(label);
    }}select.addEventListener('change',inputs);inputs();
    const actions=node('div','service-actions'),add=node('button','secondary',tr('Add destination'));add.type='button';actions.append(add);
    if(item.documentation?.startsWith('https://')){const link=node('a','text-link',tr('Setup instructions'));link.href=item.documentation;link.target='_blank';link.rel='noopener noreferrer';actions.append(link);}box.append(actions);
    add.addEventListener('click',e=>busy(e.currentTarget,async()=>{
      const revision=owner(),values={};for(const input of fields.querySelectorAll('[data-token]')){let value=input.value.trim(),key=input.dataset.token;
        if(!value){input.focus();throw new Error(tr('Fill in: {field}',{field:input.parentElement.firstChild.textContent}));}
        if(key==='schema'&&!item.protocols.includes(value))throw new Error(tr('Choose a connection format.'));
        if(key==='host'&&!/^[a-zA-Z0-9.\-\[\]:]+$/.test(value))throw new Error(tr('Enter a hostname without a path.'));
        values[key]=['schema','host','port'].includes(key)?value:key==='targets'?value.split(/[,\s]+/).map(encodeURIComponent).join('/'):encodeURIComponent(value);
      }
      const url=select.value.replace(/\{([^}]+)\}/g,(_,key)=>values[key]);
      $('alerts-enabled').checked=true;await saveAlerts(null,[url]);if(revision!==owner())return;
      show('service-setup',false);box.replaceChildren();selected=null;list();toast(tr('Destination saved. Use Send test to check delivery.'));
    }));
  }
  $('services-search').addEventListener('input',list);
  function storageMode(value){mode=value;panelQueries('[data-storage-mode]').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.storageMode===value)));
    show('storage-form',value==='offload');show('storage-lock-help',value==='evidence');
    if(state.extra==='storage')$('storage-s3-slot').append($('replica-form'));else $('storage-s3-home').after($('replica-form'));
    $('replica-form').hidden=state.extra==='storage'&&value==='offload';
    if(value==='evidence')$('replica-form').querySelector('details').open=true;
  }
  let modeChosen=false;
  panelQueries('[data-storage-mode]').forEach(button=>button.addEventListener('click',()=>{modeChosen=true;storageMode(button.dataset.storageMode);}));
  const presets={wasabi:['https://s3.us-east-1.wasabisys.com','us-east-1','Enable Object Lock when creating a bucket. Choose its real endpoint and retention period.'],aws:['https://s3.us-east-1.amazonaws.com','us-east-1','Choose your bucket region. Object Lock requires a versioned bucket.'],b2:['','us-west-004','Copy the S3 endpoint and region from your Backblaze bucket.'],r2:['','auto','Use https://ACCOUNT_ID.r2.cloudflarestorage.com. Retention support differs from S3 Object Lock; check the result.'],minio:['','us-east-1','Enter your own HTTPS S3 endpoint. Enable versioning and Object Lock on the bucket if needed.']};
  $('replica-provider').addEventListener('change',()=>{const p=presets[$('replica-provider').value];if(!p)return;$('replica-endpoint').value=p[0];$('replica-region').value=p[1];$('replica-provider-hint').textContent=tr(p[2]);state.replicaDirty=true;});
  let storageChannel=null,storageSaved=false,linksWait=null;
  function storageBackend(){
    const value=$('storage-backend').value;
    show('storage-rclone',value==='rclone');show('storage-telegram',value==='telegram');show('storage-folder-label',value!=='telegram');
    $('storage-telegram-state').textContent=storageChannel?storageChannel.saved?tr('Files are kept in Saved Messages of this account.'):tr('Channel {name}',{name:storageChannel.title}):'';
  }
  function renderStorage(data){
    storageChannel=data.telegram;storageSaved=data.configured;
    // Saved settings of this form are shown at once, not behind another card.
    if(data.configured&&!modeChosen&&mode==='backup')storageMode('offload');
    // A first visit starts from the task of this form: free the disk, by itself, without another service.
    if(!data.configured&&!storageDirty)Object.assign(data.settings,{backend:'telegram',purpose:'offload',enabled:true});
    if(!storageDirty){const s=data.settings;$('storage-backend').value=s.backend;$('storage-purpose').value=s.purpose;$('storage-age').value=s.older_than_days;$('storage-folder').value=s.remote_path;$('storage-compress').checked=s.compress;$('storage-enabled').checked=s.enabled;$('storage-interval').value=s.interval_minutes;$('storage-batch').value=s.batch_files;$('storage-pressure').checked=s.pressure_enabled;$('storage-pressure-low').value=s.pressure_low_mb;$('storage-pressure-high').value=s.pressure_high_mb;}
    storageBackend();$('storage-config').placeholder=data.has_config?tr('Saved securely. Leave empty to keep.'):'[mycloud]\ntype = mega\nuser = …\npass = …';
    $('storage-install').textContent=tr(data.rclone_installed?'Reinstall verified rclone':'Install verified rclone in this workspace');
    const stats=$('storage-stats');stats.replaceChildren();for(const [value,label] of [[data.copied_files,'Verified copies'],[data.remote_files,'Files stored remotely'],[humanSize(data.last?.freed_bytes||0),'Space freed in last pass'],[humanSize(data.disk?.free_bytes||0),'Disk space available'],[humanSize(data.disk?.reserve_bytes||0),'Space reserved during packing']]){const item=node('div');item.append(node('strong','',String(value)),node('small','',tr(label)));stats.append(item);}
    const disk=data.disk;
    $('storage-disk-status').textContent=tr(disk?.pressure_active?'Low-space offload is active. Eligible files are processed in batches; errors or no eligible files delay the next attempt by five minutes.':disk?.pressure_configured?'Low-space offload is armed. The signed journal stays local.':'Low-space offload is inactive. Enable automatic offloading and the low-space rule to use it.');
    $('storage-status').textContent=data.busy?tr('Storage operation in progress…'):data.last?.error?tr(data.last.error):data.last?.at?tr('Last pass: {time}',{time:fmtFull(data.last.at)}):tr('Ready to configure.');
    if(data.last?.skipped_space)$('storage-status').textContent+=' '+tr('{count} file(s) kept because packing needs more space. Smallest required free space, including reserve: {size}.',{count:data.last.skipped_space,size:humanSize(data.last.required_free_bytes)});
    if(data.last?.skipped_large)$('storage-status').textContent+=' '+tr('{count} file(s) kept because Telegram does not accept files this large.',{count:data.last.skipped_large});
    if(data.last?.skipped_new)$('storage-status').textContent+=' '+tr('{count} file(s) wait: only files older than {days} days are copied.',{count:data.last.skipped_new,days:data.settings.older_than_days});
    const kept=data.local_conflicts,conflicts=$('storage-conflicts');conflicts.replaceChildren();show('storage-conflicts',!!kept?.count);
    if(kept?.count)conflicts.append(node('p','',tr('{count} local file(s) differed from the signed journal hash. Their bytes are kept unchanged in this workspace’s storage-conflicts folder as EXPECTED_SHA256.LOCAL_SHA256; each is recorded in the journal as storage.local_conflict.',{count:kept.count})),
      node('pre','',kept.files.map(file=>file.kept_as+' · '+humanSize(file.bytes)).join('\n')+(kept.count>kept.files.length?'\n…':'')));
    for(const id of ['storage-copy','storage-test','storage-restore','storage-install'])$(id).disabled=data.busy||!!state.status?.demo;
  }
  function renderSharing(data){
    const usage=data.usage||{},choice=data.choice||{};
    $('media-sharing-mode').value=choice.mode||'shared';$('media-sharing-domain').value=choice.domain||'';
    show('media-sharing-domain-label',$('media-sharing-mode').value==='domain');
    const stats=$('media-sharing-stats');stats.replaceChildren();
    for(const [value,label] of [[usage.files||0,'Saved files'],[humanSize(usage.logical_bytes||0),'Size of saved files'],[humanSize(usage.physical_bytes||0),'Disk copies'],[humanSize(usage.shared_bytes||0),'Shared with other files']])
      {const item=node('div');item.append(node('strong','',String(value)),node('small','',tr(label)));stats.append(item);}
    $('media-sharing-summary').textContent=tr(choice.chosen?'Chosen for this workspace.':data.strict_default?'Default for a workspace set up for case evidence: no other workspace.':'Default: all workspaces of this server.');
    for(const id of ['media-sharing-save','media-scrub'])$(id).disabled=!!state.status?.demo;
  }
  $('media-sharing-mode').addEventListener('change',()=>show('media-sharing-domain-label',$('media-sharing-mode').value==='domain'));
  $('media-sharing-save').addEventListener('click',event=>busy(event.currentTarget,async()=>{
    const expected=owner(),mode=$('media-sharing-mode').value,isolate=$('media-sharing-isolate').checked;
    if(isolate&&!(await askConfirm(tr('Copy every file that shares bytes with another workspace? This needs free disk space for those files.'))))return;
    if(expected!==owner())return;
    const data=await json('storage/media-sharing',{mode,domain:mode==='domain'?$('media-sharing-domain').value.trim():null,isolate,join:mode!=='workspace'});
    if(expected!==owner())return;
    $('media-sharing-isolate').checked=false;renderSharing(data);toast(tr('Disk sharing saved.'));
  }));
  $('media-scrub').addEventListener('click',event=>busy(event.currentTarget,async()=>{
    const expected=owner(),data=await json('storage/media-scrub',{});if(expected!==owner())return;
    const bad=(data.corrupt||[]).length;
    toast(tr('{n} shared copies checked; {bad} no longer match their SHA-256.',{n:data.objects||0,bad}),bad>0);
  }));
  // The bot: paste the token, press Start, done. The page asks about the second step by itself.
  let botWait=null,loadingExtra=null;
  function renderBot(data){
    const bot=data.connection,link='https://t.me/'+bot.name;clearTimeout(botWait);
    show('bot-connect-form',bot.state==='off');show('bot-pairing',bot.state==='pairing');show('bot-on',bot.state==='on');show('operator-bot-lead',bot.state!=='on');
    if(bot.state==='pairing'){$('bot-pairing-link').href=bot.link;$('bot-pairing-link').textContent=tr('Open')+' @'+bot.name+' ↗';}
    if(bot.state==='on'){
      $('bot-on-title').textContent=bot.name?tr('Connected')+' · @'+bot.name:tr('Connected');show('bot-on-link',!!bot.name);if(bot.name){$('bot-on-link').href=link;$('bot-on-link').textContent=tr('Open')+' @'+bot.name+' ↗';}
      for(const input of document.querySelectorAll('[data-bot-tells]')){input.checked=bot[input.dataset.botTells];input.disabled=input.dataset.botTells!=='alerts'&&!bot.alerts;}
      show('bot-on-problem',!!bot.problem);$('bot-on-problem').textContent=bot.problem?tr('Bot connection unavailable: {error}',{error:bot.problem}):'';
    }
    $('operator-bot-status').textContent='';
    if(!botDirty){const s=data.settings;$('operator-bot-enabled').checked=s.enabled;$('operator-bot-chat').value=s.chat_id;$('operator-bot-users').value=s.user_ids.join(', ');$('operator-bot-commands').value=s.commands;}
    if(bot.state==='pairing')botWait=setTimeout(async()=>{
      const expected=owner();if(state.view!=='witness'||state.extra!=='alerts'||!state.token)return;
      try{const next=await json('operator-bot');if(owner()!==expected)return;renderBot(next);if(next.connection.state==='on')toast(tr('Connected'));}catch(e){$('operator-bot-status').textContent=e.message;}
    },2500);
  }
  // A chat title in another writing direction must not reorder the date after it.
  const isolated=text=>text?'\u2068'+text+'\u2069':'';
  function renderLinks(data){
    const s=data.settings;clearTimeout(linksWait);
    extraBadge('links',s.enabled,'On','Off');
    if(!linksDirty){$('links-chats').value=s.chats;$('links-visibility').value=s.visibility;$('links-limit').value=s.daily_limit;$('links-skip').value=s.skip.join('\n');$('links-enabled').checked=s.enabled||!data.services.length;
      for(const name of ['urlscan','wayback'])$('links-'+name).placeholder=data.services.includes(name)?tr('Saved securely. Leave empty to keep.'):name==='wayback'?'access:secret':'';}
    show('links-forget',data.services.length>0);show('links-no-star',$('links-chats').value==='starred'&&!data.starred);$('links-no-star').dataset.starred=data.starred;
    $('links-status').textContent=data.problem&&s.enabled?tr(data.problem):data.links.length?tr('{saved} saved · {waiting} waiting · {failed} not made',data.counts):s.enabled?tr('No new link has arrived yet.'):'';
    $('links-list').replaceChildren(...data.links.map(item=>{
      const row=node('div','links-row'),text=node('div','links-text');row.dataset.state=item.status;
      text.append(node('strong','',item.url),node('small','',[isolated(item.chat),item.service,fmtFull(new Date(item.at*1000).toISOString())].filter(Boolean).join(' · ')));
      if(item.error)text.append(node('small','links-error',tr(item.error)));
      row.append(text);
      if(item.copy_url){const open=node('a','text-link',tr('Open')+' ↗');open.href=item.copy_url;open.target='_blank';open.rel='noopener noreferrer';row.append(open);}
      else row.append(node('span','links-state',tr(item.status==='failed'?'Failed':'Waiting')));
      return row;
    }));
    if(data.counts.waiting)linksWait=setTimeout(()=>{if(state.view==='witness'&&state.extra==='links'&&state.token)load();},10000);
  }
  $('links-form').addEventListener('input',()=>{linksDirty=true;show('links-no-star',$('links-chats').value==='starred'&&$('links-no-star').dataset.starred==='0');});
  $('links-form').addEventListener('submit',event=>{event.preventDefault();busy(event.submitter,async()=>{
    const expected=owner(),enabled=$('links-enabled').checked;
    const data=await json('link-copies',{enabled,chats:$('links-chats').value,visibility:$('links-visibility').value,daily_limit:Number($('links-limit').value),skip:$('links-skip').value.split(/\s+/).filter(Boolean),urlscan_key:$('links-urlscan').value.trim(),wayback_key:$('links-wayback').value.trim()});
    if(expected!==owner())return;
    $('links-urlscan').value=$('links-wayback').value='';linksDirty=false;renderLinks(data);
    toast(tr('Saved.'));
  });});
  $('links-forget').addEventListener('click',event=>busy(event.currentTarget,async()=>{
    const expected=owner(),data=await json('link-copies',{enabled:false,chats:$('links-chats').value,visibility:$('links-visibility').value,forget:['urlscan','wayback']});
    if(expected!==owner())return;linksDirty=false;renderLinks(data);$('links-enabled').checked=false;
  }));
  function renderDomains(data){
    const s=data.settings,noStar=()=>show('domains-no-star',$('domains-chats').value==='starred'&&!data.starred);clearTimeout(domainsWait);
    extraBadge('domains',s.enabled,'On','Off');
    if(!domainsDirty){$('domains-chats').value=s.chats;$('domains-limit').value=s.daily_limit;$('domains-skip').value=s.skip.join('\n');$('domains-enabled').checked=s.enabled;}
    noStar();$('domains-chats').onchange=noStar;
    $('domains-status').textContent=data.problem&&s.enabled?tr(data.problem):data.domains.length?tr('{saved} saved · {waiting} waiting · {failed} not made',data.counts):s.enabled?tr('No new domain has arrived yet.'):'';
    $('domains-list').replaceChildren(...data.domains.map(item=>{
      const row=node('div','links-row'),text=node('div','links-text'),at=new Date(item.at*1000).toISOString();row.dataset.state=item.status;
      text.append(node('strong','',item.domain),node('small','',[isolated(item.chat),fmtFull(at)].filter(Boolean).join(' · ')));
      if(item.facts)text.append(node('small','',domainSummary(item.facts)));
      if(item.error)text.append(node('small','links-error',tr(item.error)));
      row.append(text);
      const mark=item.facts?newDomainBadge(item.facts,at):node('span','links-state',tr(item.status==='failed'?'Failed':'Waiting'));if(mark)row.append(mark);
      return row;
    }));
    if(data.counts.waiting)domainsWait=setTimeout(()=>{if(state.view==='witness'&&state.extra==='domains'&&state.token)load();},10000);
  }
  $('domains-form').addEventListener('input',()=>{domainsDirty=true;});
  $('domains-form').addEventListener('submit',event=>{event.preventDefault();busy(event.submitter,async()=>{
    const expected=owner(),data=await json('domain-facts',{enabled:$('domains-enabled').checked,chats:$('domains-chats').value,daily_limit:Number($('domains-limit').value),skip:$('domains-skip').value.split(/\s+/).filter(Boolean)});
    if(expected!==owner())return;
    domainsDirty=false;renderDomains(data);toast(tr('Saved.'));
  });});
  async function load(){
    if(state.view!=='witness'||!state.token)return;
    if(bound!==owner()){clear();bound=owner();}
    const extra=state.extra;if(loading)return loadingExtra===extra?loading:loading.then(load);
    loadingExtra=extra;
    const expected=owner();loading=(async()=>{
      if(state.extra==='alerts'&&state.me?.admin&&!state.status?.demo){if($('bot-connect-form').hidden&&$('bot-pairing').hidden&&$('bot-on').hidden)$('operator-bot-status').textContent=tr('Loading…');
        try{const data=await json('operator-bot');if(owner()!==expected)return;renderBot(data);}catch(e){if(owner()===expected)$('operator-bot-status').textContent=e.message;}}
      if(state.extra==='alerts'&&!catalog){try{catalog=await json('services/notifications');if(owner()!==expected)return;list();}catch(e){$('services-count').textContent=e.message;}}
      if(!state.me?.admin||state.status?.demo)return;
      if(!state.extra||state.extra==='links'){try{const data=await json('link-copies');if(owner()===expected)renderLinks(data);}catch(e){if(owner()===expected)$('links-status').textContent=e.message;}}
      if(!state.extra||state.extra==='domains'){try{const data=await json('domain-facts');if(owner()===expected)renderDomains(data);}catch(e){if(owner()===expected)$('domains-status').textContent=e.message;}}
      if(state.extra==='storage'){try{const data=await json('storage');if(owner()===expected)renderStorage(data);}catch(e){if(owner()===expected)$('storage-status').textContent=e.message;}
        try{const sharing=await json('storage/media-sharing');if(owner()===expected)renderSharing(sharing);}catch(e){if(owner()===expected)$('media-sharing-summary').textContent=e.message;}}
    })().finally(()=>{loading=null;});return loading;
  }
  // Telegram may refuse a new channel; the account's own Saved Messages always exist.
  async function telegramPlace(expected){
    try{return (await json('storage/telegram',{})).telegram;}
    catch(error){
      if(error.parameter!=='saved_messages'||expected!==owner()||!(await askConfirm(tr('Telegram does not let this account create a channel. Keep the encrypted files in Saved Messages of this account instead? Do not delete them there.')))||expected!==owner())throw error;
      return (await json('storage/telegram',{saved_messages:true})).telegram;
    }
  }
  $('storage-form').addEventListener('input',()=>{storageDirty=true;});$('storage-backend').addEventListener('change',storageBackend);
  $('storage-form').addEventListener('submit',event=>{event.preventDefault();busy(event.submitter,async()=>{
    const expected=owner();
    const offload=$('storage-purpose').value==='offload',channel=$('storage-backend').value==='telegram'&&!storageChannel;
    if(channel){if(!(await askConfirm(tr('TgWitness creates the private channel “TgWitness storage” in this Telegram account and sends encrypted files there.'))))return;if(expected!==owner())return;}
    if(offload&&!(await askConfirm(tr('Remove local files only after a complete remote download matches the uploaded bytes? Keep the recovery file. Restore files before a full evidence export.'),{danger:true})))return;
    if(expected!==owner())return;
    if(channel){storageChannel=await telegramPlace(expected);if(expected!==owner())return;storageBackend();}
    const data=await json('storage',{enabled:$('storage-enabled').checked,backend:$('storage-backend').value,purpose:$('storage-purpose').value,compress:$('storage-compress').checked,older_than_days:Number($('storage-age').value),interval_minutes:Number($('storage-interval').value),batch_files:Number($('storage-batch').value),pressure_enabled:$('storage-pressure').checked,pressure_low_mb:Number($('storage-pressure-low').value),pressure_high_mb:Number($('storage-pressure-high').value),remote_path:$('storage-folder').value.trim(),rclone_config:$('storage-config').value,confirm_offload:offload});
    if(expected!==owner())return;
    $('storage-config').value='';storageDirty=false;renderStorage(data);toast(tr('Storage settings saved.'));
  });});
  for(const [id,endpoint,message] of [['storage-install','install','Verified helper installed.'],['storage-test','test','Upload and full download verified.'],['storage-copy','copy','Storage copy started.'],['storage-restore','restore','Restoring files. Keep this workspace running.']])$(id).addEventListener('click',event=>busy(event.currentTarget,async()=>{
    if((endpoint==='test'||endpoint==='copy')&&(storageDirty||!storageSaved))throw new Error(tr('Save the storage settings first.'));
    await json('storage/'+endpoint,{});toast(tr(message));await load();}));
  $('storage-recovery').addEventListener('click',event=>busy(event.currentTarget,async()=>{await download('storage/recovery','tgwitness-storage-recovery.json');}));
  $('storage-recovery-import').addEventListener('change',event=>busy(null,async()=>{
    const input=event.currentTarget,file=input.files[0],expected=owner();if(!file)return;
    try{
      if(file.size>7*1024*1024)throw new Error(tr('This recovery file is too large for the panel. Use the recovery command.'));
      let recovery;try{recovery=JSON.parse(await file.text());}catch{throw new Error(tr('Choose a valid TgWitness storage recovery JSON file.'));}
      if(expected!==owner())return;
      if(!(await askConfirm(tr('Import storage recovery information into this workspace? Its signature must match this workspace. Cloud credentials are kept separately.'))))return;
      if(expected!==owner())return;
      await json('storage/recovery',{recovery});toast(tr('Recovery information verified. Configure the same cloud destination, then choose Restore all files.'));await load();
    }finally{input.value='';}
  }));
  const botLanguage=()=>/^(ru|uk)/.test(document.documentElement.lang)?'ru':'en';
  $('bot-connect-form').addEventListener('submit',event=>{event.preventDefault();busy(event.submitter,async()=>{const data=await json('operator-bot/connect',{token:$('bot-connect-token').value.trim(),language:botLanguage()});$('bot-connect-token').value='';renderBot(data);$('bot-pairing-link').focus();});});
  $('bot-pairing-cancel').addEventListener('click',event=>busy(event.currentTarget,async()=>{renderBot(await json('operator-bot/disconnect',{forget:false}));}));
  $('bot-off').addEventListener('click',event=>busy(event.currentTarget,async()=>{if(!(await askConfirm(tr('Turn the bot off? It stops answering and writing, and its token is removed from this machine.'))))return;renderBot(await json('operator-bot/disconnect',{forget:true}));}));
  for(const input of document.querySelectorAll('[data-bot-tells]'))input.addEventListener('change',()=>busy(input,async()=>{try{renderBot(await json('operator-bot/tell',{about:input.dataset.botTells,on:input.checked}));}catch(e){input.checked=!input.checked;throw e;}}));
  $('operator-bot-form').addEventListener('input',()=>{botDirty=true;});
  $('operator-bot-form').addEventListener('submit',event=>{event.preventDefault();busy(event.submitter,async()=>{await json('operator-bot',{enabled:$('operator-bot-enabled').checked,token:$('operator-bot-token').value.trim(),chat_id:$('operator-bot-chat').value.trim(),user_ids:$('operator-bot-users').value.split(/[,\s]+/).filter(Boolean).map(Number),commands:$('operator-bot-commands').value});$('operator-bot-token').value='';botDirty=false;await load();toast(tr('Operator bot saved.'));});});
  $('operator-bot-test').addEventListener('click',event=>busy(event.currentTarget,async()=>{await json('operator-bot/test',{});toast(tr('Status sent to your bot.'));}));
  $('cloud-choose-phala').addEventListener('click',()=>{showCloudHost('phala');$('cloud-phala-token').focus();$('cloud-setup').scrollIntoView({block:'start'});});
  window.addEventListener('tgwitness:lock',clear);
  window.TgWitnessServices={load,clear,select(){storageMode(mode);load();},brand};
})();
