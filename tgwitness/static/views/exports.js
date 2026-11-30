export function createExports({root, tr, trn, json, getSession, fmtTime, toast,downloadAgain,onTab,canAccount=()=>false,fingerprint=()=>''}) {
  const find = id => root.querySelector('#'+id), tabs = [...root.querySelectorAll('[data-export-tab]')];
  let session = getSession(), request = 0, transfer = 0, selected = 'downloads', entries = [];
  const bytes = size => size < 1024 ? tr('{n} B',{n:size}) : size < 1048576
    ? tr('{n} KiB',{n:(size/1024).toFixed(1)}) : tr('{n} MiB',{n:(size/1048576).toFixed(1)});
  const make = (tag, text='', cls='') => {
    const el = document.createElement(tag);el.textContent=text;if(cls)el.className=cls;return el;
  };
  const encryptionLabel=make('label',tr('Password encryption')),encryption=make('select'),encryptionHint=make('p','','hint');
  encryption.id='export-encryption';encryptionLabel.htmlFor=encryption.id;
  encryption.append(new Option(tr('ZIP (7-Zip / WinRAR)'),'zip'),
    new Option(tr('Stronger encryption (scrypt + AES-GCM, requires verify.py to open)'),'tgwpw'));
  encryptionHint.id='export-encryption-hint';encryption.setAttribute('aria-describedby',encryptionHint.id);
  const encryptionText=()=>{encryptionHint.textContent=tr(encryption.value==='tgwpw'
    ? 'Open with an independently obtained verify.py: python verify.py unseal-password export.tgwpw --out output-file. Then verify the decrypted evidence.'
    : 'ZIP password protection uses WinZip AES (weak key stretching). Use a long random passphrase of 20+ characters, or choose the stronger encryption for sensitive exports.');};
  encryption.addEventListener('change',encryptionText);encryptionText();
  find('export-password-field').append(encryptionLabel,encryption,encryptionHint);
  const heroButton=root.querySelector('.evidence-hero .evidence-body [data-export="zip"]'),encryptOn=root.querySelector('#export-encrypt-on');
  if(heroButton){
    const containerLabel=make('label',tr('Container')),container=make('select'),containerHint=make('p','','hint');
    container.id='export-container';containerLabel.htmlFor=container.id;containerHint.id='export-container-hint';
    container.setAttribute('aria-describedby',containerHint.id);
    container.append(new Option('ZIP','zip'),new Option(tr('ASiC-E (adds a CAdES signature for ETSI validators)'),'asice'));
    const heroText=[...heroButton.childNodes].find(node=>node.nodeType===3&&node.nodeValue.trim());
    const containerText=()=>{
      const locked=!!encryptOn?.checked;container.options[1].disabled=locked;if(locked)container.value='zip';
      heroButton.dataset.export=container.value;
      if(heroText)heroText.nodeValue=' '+tr(container.value==='asice'?'Download signed ASiC-E container':'Download signed ZIP');
      containerHint.textContent=tr(locked?'Password-protected exports cannot be ASiC-E containers. Turn off the password to choose ASiC-E.'
        : container.value==='asice'?'The same signed archive plus a mimetype entry and META-INF/ASiCManifest.xml with a CAdES signature made with this workspace’s own certificate. CAdES validators such as EU DSS can check its format and integrity; the certificate is self-issued, not qualified and not on any trusted list.'
        : 'Plain ZIP sealed with the Ed25519 journal key.');
    };
    container.addEventListener('change',containerText);encryptOn?.addEventListener('change',containerText);
    heroButton.before(containerLabel,container,containerHint);containerText();
  }
  const STATES={requested:'Waiting for a signature',attached_not_checked:'Attached, not checked',
    verified:'Verified: the signature covers this export and its certificate chains to a root certificate you supplied',
    algorithm_not_supported:'Algorithm not supported',
    signature_invalid:'Signature invalid',bytes_mismatch:'Signed bytes do not match this export',
    trust_not_established:'The signature covers this export; its certificate does not chain to a root certificate you supplied'};
  const told=reason=>typeof reason==='string'?tr(reason):tr(reason.text,Object.fromEntries(Object.entries(reason.values||{})
    .map(([key,value])=>[key,key==='reason'&&typeof value==='string'?tr(value):value])));
  const includable=item=>item.attached_at&&!['signature_invalid','bytes_mismatch','requested'].includes(item.state);
  const toBase64=async file=>{
    const data=new Uint8Array(await file.arrayBuffer());let text='';
    for(let i=0;i<data.length;i+=32768)text+=String.fromCharCode(...data.subarray(i,i+32768));
    return btoa(text);
  };
  const saveBytes=(encoded,filename)=>{
    const url=URL.createObjectURL(new Blob([Uint8Array.from(atob(encoded),c=>c.charCodeAt(0))],{type:'application/octet-stream'}));
    const link=make('a');link.href=url;link.download=filename;document.body.append(link);link.click();link.remove();
    setTimeout(()=>URL.revokeObjectURL(url),30000);
  };
  const fileField=(text,accept)=>{
    const label=make('label',text),input=make('input');input.type='file';input.accept=accept;label.append(input);return [label,input];
  };
  function signatureFacts(item){
    const facts=make('dl'),add=(label,text)=>{if(text)facts.append(make('dt',label),make('dd',String(text)));};
    if(item.signed_name)add(tr('Signed bytes'),item.signed_name+' · '+bytes(item.content_bytes||0));
    add(tr('SHA-256 of the signed bytes'),item.content_sha256);
    if(item.embedded!==undefined)add(tr('Content'),tr(item.embedded?'Embedded in the signature':'Detached'));
    for(const signer of item.signers||[]){
      add(tr('Signer'),signer.certificate?.subject);add(tr('Issuer'),signer.certificate?.issuer);
      add(tr('Serial number'),signer.certificate?.serial);
      add(tr('Signing time claimed by the signer'),signer.claimed_signing_time||tr('Not stated'));
      add(tr('Timestamped time'),signer.timestamp?(signer.timestamp.verified?signer.timestamp.time
        :tr('{time}, timestamp not verified',{time:signer.timestamp.time||'?'})):tr('No timestamp'));
      add(tr('Digest algorithm'),signer.digest_algorithm);add(tr('Signature algorithm'),signer.signature_algorithm);
      add(tr('Content binding'),tr(signer.binding?'Verified':'Not verified'));
      add(tr('Signature value'),tr(signer.signature?'Verified':'Not verified'));
      add(tr('Certificate chain'),signer.chain?.join(' → '));
    }
    if(item.signers)add(tr('Revocation and trusted lists'),tr('Not checked'));
    return facts;
  }
  function signatureView(title,item,note=''){
    const box=make('div','','external-signature-item');
    box.append(make('strong',title),make('p',tr(STATES[item.state]||item.state)));
    if(note)box.append(make('p',note,'hint'));
    box.append(signatureFacts(item));
    for(const reason of [...(item.reasons||[]),...(item.signers||[]).flatMap(signer=>signer.reasons||[])])box.append(make('p',told(reason),'hint'));
    return box;
  }
  async function signatures(entry,body){
    const owner=getSession(),base='exports/'+entry.id+'/external-signatures';
    body.replaceChildren(make('p',tr('Checking…'),'hint'));
    let found;
    try{found=await json(base);}catch(error){if(owner===getSession())body.replaceChildren(make('p',error.message,'hint'));return;}
    if(owner!==getSession())return;
    const parts=[],refresh=()=>signatures(entry,body);
    const run=async(button,work)=>{button.disabled=true;try{await work();await refresh();}catch(error){toast(error.message,true);}finally{button.disabled=false;}};
    if(found.program_signature)parts.push(signatureView(tr('Program CAdES signature (this workspace’s certificate)'),found.program_signature,tr(found.program_signature.note||'')));
    for(const item of found.signatures){
      const box=signatureView(tr('External signature {n}',{n:item.number}),item);
      if(item.state==='requested'){
        box.insertBefore(make('p',tr(item.instruction)),box.children[2]);
        const again=make('button',tr('Save bytes to sign'),'quiet');again.type='button';
        again.addEventListener('click',()=>saveBytes(item.content_base64,item.filename));
        const [fileLabel,file]=fileField(tr('Signature file (.p7s)'),'.p7s,.p7m,.p7,.pem,.sig,application/pkcs7-signature');
        const [rootLabel,roots]=fileField(tr('Trusted root certificates (PEM, optional)'),'.pem,.crt,.cer');
        const [extraLabel,extra]=fileField(tr('Other certificates of the chain (PEM, optional)'),'.pem,.crt,.cer');
        const attach=make('button',tr('Attach signature'),'secondary');attach.type='button';
        attach.addEventListener('click',()=>run(attach,async()=>{
          if(!file.files[0])throw new Error(tr('Choose the signature file.'));
          await json(base+'/'+item.number,{signature:await toBase64(file.files[0]),
            roots:roots.files[0]?await toBase64(roots.files[0]):'',certificates:extra.files[0]?await toBase64(extra.files[0]):''});
        }));
        if(item.content_base64)box.append(again);
        box.append(fileLabel,rootLabel,extraLabel,attach);
      }else if(item.attached_at){
        const [rootLabel,roots]=fileField(tr('Trusted root certificates (PEM)'),'.pem,.crt,.cer');
        const [extraLabel,extra]=fileField(tr('Other certificates of the chain (PEM, optional)'),'.pem,.crt,.cer');
        const check=make('button',tr('Check again'),'quiet');check.type='button';
        check.addEventListener('click',()=>run(check,async()=>{
          const payload={};
          if(roots.files[0])payload.roots=await toBase64(roots.files[0]);
          if(extra.files[0])payload.certificates=await toBase64(extra.files[0]);
          await json(base+'/'+item.number+'/check',payload);
        }));
        box.append(rootLabel,extraLabel,check);
      }
      parts.push(box);
    }
    if(found.eligible){
      const ask=make('button',tr('Prepare bytes to sign'),'secondary');ask.type='button';
      ask.addEventListener('click',()=>run(ask,async()=>{const prepared=await json(base+'/request',{});saveBytes(prepared.content_base64,prepared.filename);}));
      parts.push(ask);
    }else if(found.reason)parts.push(make('p',told(found.reason),'hint'));
    if(found.signatures.some(includable)){
      const signed=make('button',tr('Download with signatures'),'secondary');signed.type='button';
      signed.addEventListener('click',async()=>{signed.disabled=true;try{
        const ticket=await json(base+'/ticket',{}),target=new URL(ticket.url,location.origin);
        if(target.origin!==location.origin)throw new Error(tr('The download address is invalid. Prepare the export again.'));
        const link=make('a');link.href=target.href;link.download='';document.body.append(link);link.click();link.remove();
      }catch(error){toast(error.message,true);}finally{signed.disabled=false;}});
      parts.push(signed);
    }
    body.replaceChildren(...parts);
  }
  const retryButton=make('button',tr('Retry export'),'secondary');retryButton.type='button';retryButton.hidden=true;
  retryButton.id='exports-retry';find('exports-progress').append(retryButton);
  function renderTimes() {
    for(const time of root.querySelectorAll('.export-receipt time')){
      time.textContent=fmtTime(time.dateTime);time.title=time.textContent;
    }
    find('exports-last').textContent=entries.length?tr('Latest: {size} · {time}',{
      size:bytes(entries[0].bytes),time:fmtTime(entries[0].created_at)}):'';
  }
  window.addEventListener('tgwitness:time-zone',renderTimes);
  const SCENARIO_KINDS={downloads:['archive','journal','handover'],settings:['report'],account:[]};
  function select(name, focus=false, {history=true}={}) {
    selected = name === 'settings' || name === 'account' && canAccount() ? name : 'downloads';
    for (const button of tabs) {
      const active = button.dataset.exportTab === selected;
      button.setAttribute('aria-selected',String(active));button.tabIndex=active?0:-1;
      if(active&&focus)button.focus();
    }
    find('exports-downloads').hidden=selected!=='downloads';find('report-form').hidden=selected!=='settings';find('export-account-panel').hidden=selected!=='account';
    for(const block of root.querySelectorAll('[data-export-for]'))block.hidden=!block.dataset.exportFor.split(' ').includes(selected);
    root.dataset.exportScenario=selected;filterRows();
    onTab?.(selected,{history});
  }
  for(const button of tabs) {
    button.addEventListener('click',()=>select(button.dataset.exportTab));
    button.addEventListener('keydown',event=>{
      if(!['ArrowLeft','ArrowRight','Home','End'].includes(event.key))return;
      event.preventDefault();
      const shown=tabs.filter(tab=>!tab.hidden),at=shown.findIndex(tab=>tab.dataset.exportTab===selected);
      const next=event.key==='Home'?0:event.key==='End'?shown.length-1:(at+(event.key==='ArrowRight'?1:-1)+shown.length)%shown.length;
      select(shown[next].dataset.exportTab,true);
    });
  }
  // A prepared export's card names what the file holds: complete journal, report, journal records or handover extract,
  // the case, the record count and the report selection it was built with. Older entries fall back to their format.
  const KINDS=['archive','report','journal','handover'],
    KIND_NAMES={archive:'Signed archive',report:'Report',journal:'Journal records',handover:'Handover extract'};
  const kindOf=entry=>KINDS.includes(entry.about?.kind)?entry.about.kind:entry.format==='handover'?'handover'
    :['html','pdf','json'].includes(entry.format)?'report':['jsonl','csv'].includes(entry.format)?'journal':'archive';
  function describe(entry) {
    const about=entry.about||{},kind=kindOf(entry),box=make('p','','export-about'),parts=[],chosen=about.selection;
    const records=Number.isInteger(about.records)?about.records:kind==='archive'&&Number.isInteger(entry.covers?.seq)?entry.covers.seq:null;
    if(kind==='archive'||(kind==='report'&&!chosen))parts.push(tr('Complete journal'));
    if(records!==null)parts.push(tr('Records: {n}',{n:records}));
    if(kind==='handover'&&!chosen&&Array.isArray(entry.chat_ids))parts.push(trn('{n} chat','{n} chats',entry.chat_ids.length));
    if(chosen){
      const scope=[];
      if(chosen.chats)scope.push(trn('{n} chat','{n} chats',chosen.chats));
      if(chosen.messages)scope.push(trn('{n} message','{n} messages',chosen.messages));
      if(!chosen.chats&&!chosen.messages)scope.push(tr('All chats'));
      scope.push(chosen.from||chosen.to?(chosen.from||'…')+' – '+(chosen.to||'…'):tr('All dates'));
      parts.push(kind==='archive'?tr('Report: {scope}',{scope:scope.join(' · ')}):scope.join(' · '));
    }
    box.append(make('b',tr(KIND_NAMES[kind])));
    if(parts.length)box.append(' · '+parts.join(' · '));
    const title=typeof about.case?.title==='string'?about.case.title:'',id=typeof about.case?.id==='string'?about.case.id:'';
    if(title||id)box.append(make('span',tr('Case: {name}',{name:[title,id&&(title?'('+id+')':id)].filter(Boolean).join(' ')}),'export-case'));
    return box;
  }
  const absenceName=status=>status==='excluded'?tr('excluded on purpose'):status==='dependency_unavailable'?tr('dependency unavailable')
    :status==='generation_error'?tr('generation failed'):String(status);
  const ABSENCE_REASONS={not_requested:'not chosen in Report Studio',compact_packaging:'compact packaging',
    pdf_renderer_unavailable:'the PDF renderer is not installed on the server',font_unavailable:'a font the PDF needs is missing on the server',
    render_failed:'the renderer stopped with an error'};
  function absentFiles(entry,{actions=false}={}){
    const absent=entry.about?.absent;if(!absent)return [];
    const files=Array.isArray(absent.files)?absent.files:[];
    const items=files.map(item=>String(item.file)+' ('+absenceName(item.status)+(ABSENCE_REASONS[item.reason]?': '+tr(ABSENCE_REASONS[item.reason]):'')+')');
    for(const [status,count] of Object.entries(absent.attachments||{}))items.push(tr('{n} attachment(s)',{n:count})+' ('+absenceName(status)+')');
    if(!items.length)return [];
    const shown=[make('p',tr('Not in this package, as the signed manifest states: {items}',{items:items.join('; ')}),'hint')];
    if(!actions)return shown;
    const tools=make('div','','route-actions exports-absent-actions'),add=(text,work)=>{const button=make('button',tr(text),'secondary small');
      button.type='button';button.addEventListener('click',work);tools.append(button);};
    if(files.some(item=>/\.pdf$/.test(String(item.file))&&item.status!=='excluded'))
      add('Build the PDF report on its own',()=>{const button=find('report-form')?.querySelector('[data-report-download][data-export="pdf"]');if(!button)return;select('settings');button.click();});
    if(files.some(item=>item.reason==='not_requested'&&String(item.file).startsWith('viewer')))
      add('Include journal records in the next file',()=>{select('settings');find('report-form')?.dispatchEvent(new CustomEvent('report:reveal',{detail:{id:'report-timeline'}}));});
    if(Object.keys(absent.attachments||{}).length)shown.push(make('p',tr('Attachments that were not saved stay listed in the signed manifest with their reason. A later package includes files saved after this one.'),'hint'));
    if(tools.children.length)shown.push(tools);
    return shown;
  }
  const kindField=make('div','','exports-kind'),kindLabel=make('label',tr('Show')),kindFilter=make('select');
  kindFilter.id='exports-history-kind';kindLabel.htmlFor=kindFilter.id;kindField.hidden=true;kindField.append(kindLabel,kindFilter);
  find('exports-history-list').before(kindField);
  function filterRows(){
    const kinds=SCENARIO_KINDS[selected]||[],shown=kinds.filter(kind=>entries.some(entry=>kindOf(entry)===kind)),list=find('exports-history-list'),status=find('exports-history-status');
    if(kindFilter.dataset.kinds!==shown.join()){
      const wanted=shown.includes(kindFilter.value)?kindFilter.value:'';kindFilter.dataset.kinds=shown.join();
      kindFilter.replaceChildren(new Option(tr('All'),''),...shown.map(kind=>new Option(tr(KIND_NAMES[kind]),kind)));kindFilter.value=wanted;
    }
    kindField.hidden=shown.length<2;
    const rows=[...list.children];
    for(const row of rows)row.hidden=!kinds.includes(row.dataset.kind)||!!kindFilter.value&&row.dataset.kind!==kindFilter.value;
    if(status.dataset.error!=='true'&&list.dataset.stamp!==undefined)status.textContent=rows.some(row=>!row.hidden)?'':tr('No exports prepared yet. Choose a format above.');
  }
  kindFilter.addEventListener('change',filterRows);
  const VERIFIED={verified:'Verified with this workspace key',other_key:'Verified, signed by another key',failed:'Check failed',
    unavailable:'Saved copy not available',digest_only:'Saved file unchanged (SHA-256)'};
  const MANIFESTS={same:'Same manifest SHA-256: both rows describe the same signed package',
    different:'Different manifest SHA-256: these are different signed packages',
    missing:'No manifest SHA-256 is recorded for one or both packages, so whether they are the same signed package is not known'};
  const stale=error=>['AbortError','StaleView'].includes(error?.name);
  const formatName=format=>format==='asice'?'ASiC-E':String(format).toUpperCase();
  let catalog=[],catalogRequest=0,compareRequest=0,timelineRequest=0,timelineFor=null,chosen=null,pages=[],cursor=null,following=null,applied={},offset=0;
  const catalogTools=make('form','','exports-catalog-tools'),field=(text,control)=>{const box=make('div'),label=make('label',text);
    label.htmlFor=control.id;box.append(label,control);return box;};
  const search=make('input'),formatFilter=make('select'),since=make('input'),until=make('input');
  search.id='exports-catalog-sha256';search.type='search';search.maxLength=64;search.spellcheck=false;search.autocomplete='off';
  formatFilter.id='exports-catalog-format';since.id='exports-catalog-since';since.type='date';until.id='exports-catalog-until';until.type='date';
  const searchButton=make('button',tr('Search'),'secondary small'),clearButton=make('button',tr('Clear filters'),'quiet small');
  searchButton.type='submit';clearButton.type='button';
  catalogTools.append(field(tr('SHA-256 of the package or manifest'),search),field(tr('Format'),formatFilter),
    field(tr('From'),since),field(tr('To'),until),searchButton,clearButton);
  const chosenLine=make('div','','exports-catalog-chosen'),pager=make('div','','exports-catalog-pager');
  const newer=make('button',tr('Newer packages'),'quiet small'),older=make('button',tr('Older packages'),'quiet small'),pageText=make('span','','hint');
  newer.type=older.type='button';chosenLine.hidden=pager.hidden=true;pager.append(newer,pageText,older);
  const formatChoices=(formats=[])=>{const wanted=formatFilter.value;
    formatFilter.replaceChildren(new Option(tr('All formats'),''),...[...new Set([...formats,...(wanted?[wanted]:[])])].map(format=>new Option(formatName(format),format)));
    formatFilter.value=wanted;};
  formatChoices();
  if(find('exports-catalog-list')){find('exports-catalog-list').before(catalogTools,chosenLine);find('exports-catalog-list').after(pager);}
  const restart=()=>{pages=[];cursor=null;offset=0;void loadCatalog();};
  catalogTools.addEventListener('submit',event=>{event.preventDefault();
    applied={sha256:search.value.trim(),format:formatFilter.value,since:since.value,until:until.value};restart();});
  formatFilter.addEventListener('change',()=>catalogTools.requestSubmit());
  clearButton.addEventListener('click',()=>{search.value=since.value=until.value='';formatFilter.value='';applied={};restart();});
  older.addEventListener('click',()=>{if(!following)return;pages.push([cursor,offset]);offset+=catalog.length;cursor=following;void loadCatalog();});
  newer.addEventListener('click',()=>{if(!pages.length)return;[cursor,offset]=pages.pop();void loadCatalog();});
  const catalogPath=()=>{const query=new URLSearchParams();if(cursor)query.set('before',cursor);
    for(const [key,value] of Object.entries(applied))if(value)query.set(key,value);
    const text=query.toString();return 'exports/catalog'+(text?'?'+text:'');};
  function renderChosen(){
    chosenLine.hidden=!chosen;if(!chosen)return chosenLine.replaceChildren();
    const cancel=make('button',tr('Cancel comparison'),'quiet small');cancel.type='button';
    cancel.addEventListener('click',()=>{chosen=null;renderCatalog();});
    chosenLine.replaceChildren(make('p',tr('Chosen for comparison: {format} · {time} · {n} records',{format:formatName(chosen.format),
      time:fmtTime(chosen.created_at),n:(chosen.records??0).toLocaleString()}),'hint'),
      make('p',tr('Find the other package on any page or by its SHA-256, then choose Compare with the chosen package.'),'hint'),cancel);
  }
  function catalogRow(item){
    const row=make('div','','export-receipt'),time=make('time');time.dateTime=item.created_at;
    row.append(make('strong',formatName(item.format)),time,
      make('span',item.records!==null&&item.records!==undefined?tr('{n} records',{n:item.records.toLocaleString()}):tr('Record list not kept'),'hint'),
      make('span',tr(item.storage),'hint'));
    if(item.about?.case?.title)row.append(make('span',item.about.case.title,'hint'));
    const digests=make('details');digests.append(make('summary',tr('Digests')),make('code',tr('Package')+' '+item.artifact_sha256),
      make('code',item.manifest_sha256?tr('Manifest')+' '+item.manifest_sha256:tr('Manifest SHA-256 not recorded')));row.append(digests);
    if(item.matched?.length)row.append(make('p',item.matched.map(name=>tr(name==='manifest'?'The manifest SHA-256 matches the search':'The package SHA-256 matches the search')).join(' · '),'hint'));
    if(item.previous)row.append(make('p',tr('Repeats an earlier package of the same scope'),'hint'));
    const check=item.verification;row.append(make('p',check?tr(VERIFIED[check.status]||check.status)+' · '+check.checked_at+(check.detail?' · '+tr(check.detail):''):tr('Not checked again yet'),'hint'));
    row.append(make('div',tr('Object of the check: the saved copy of this archive file, not the journal.'),'hint export-check-object'));
    const tools=make('div','','route-actions');
    const again=make('button',tr('Check again'),'secondary small');again.type='button';
    again.addEventListener('click',()=>run(again,async()=>{const owner=getSession();await json('exports/catalog/'+item.id+'/verify',{});if(owner===getSession())await loadCatalog();}));tools.append(again);
    if(item.composition){
      const pick=make('button','','secondary small');pick.type='button';
      if(chosen?.id===item.id){pick.textContent=tr('Cancel comparison');pick.addEventListener('click',()=>{chosen=null;renderCatalog();});}
      else if(chosen){pick.textContent=tr('Compare with the chosen package');pick.addEventListener('click',()=>void compare(chosen,item));}
      else{pick.textContent=tr('Choose for comparison');pick.addEventListener('click',()=>{chosen={id:item.id,created_at:item.created_at,format:item.format,records:item.records};renderCatalog();});}
      tools.append(pick);
    }
    if(item.repeatable){const repeat=make('button',tr('Make a new package of the same scope'),'secondary small');repeat.type='button';
      repeat.addEventListener('click',()=>run(repeat,async()=>{const owner=getSession();await json('exports/catalog/'+item.id+'/repeat',{});
        if(owner!==getSession())return;toast(tr('New package made. It is listed above and in the catalog.'));await load();}));tools.append(repeat);}
    row.append(tools);return row;
  }
  function renderCatalog(){
    const list=find('exports-catalog-list');if(!list)return;
    renderChosen();list.replaceChildren(...catalog.map(catalogRow));renderTimes();
  }
  async function loadCatalog(options={}){
    const list=find('exports-catalog-list'),status=find('exports-catalog-status');if(!list)return;
    const mine=++catalogRequest,owner=getSession(),current=()=>mine===catalogRequest&&owner===getSession();
    let result;
    try{result=await json(catalogPath(),undefined,options);}
    catch(error){if(current()&&!stale(error))status.textContent=error.message;return;}
    if(!current())return;
    catalog=result.exports||[];following=result.next||null;formatChoices(result.formats||[]);
    const filtered=Object.values(applied).some(Boolean);
    status.textContent=catalog.length?tr(result.note):tr(filtered?'No evidence packages match these filters.':'No evidence packages yet.');
    pager.hidden=!catalog.length||(!pages.length&&!following);newer.disabled=!pages.length;older.disabled=!following;
    pageText.textContent=catalog.length?tr('{first}–{last} of {total}',{first:offset+1,last:offset+catalog.length,total:result.total??catalog.length}):'';
    renderCatalog();
  }
  async function run(button,action){button.disabled=true;try{await action();}catch(error){if(!stale(error))toast(error.message,true);}finally{button.disabled=false;}}
  async function compare(first,second){
    const box=find('exports-catalog-compare');if(!box)return;
    const mine=++compareRequest,owner=getSession(),current=()=>mine===compareRequest&&owner===getSession();
    box.replaceChildren(make('p',tr('Loading…'),'hint'));
    const [earlier,later]=String(first.created_at)<=String(second.created_at)?[first,second]:[second,first];
    let result;
    try{result=await json('exports/catalog/'+earlier.id+'/compare/'+later.id);}
    catch(error){if(current()&&!stale(error))box.replaceChildren(make('p',error.message,'hint'));return;}
    if(!current())return;
    box.replaceChildren(make('h3',tr('Comparison of two packages')),
      make('p',tr('Same records: {same} · only in the earlier package: {missing} · only in the later package: {added} · same number, different record: {different}',result.counts),'hint'),
      make('p',tr(MANIFESTS[result.manifest_match]||MANIFESTS.missing),'hint'),
      make('p',tr(result.note),'hint'));
    for(const [key,title] of [['added','Only in the later package'],['missing','Only in the earlier package'],['different','Same number, different record']]){
      if(!result.samples[key].length)continue;const details=make('details');details.append(make('summary',tr(title)+' · '+result.counts[key]));
      for(const item of result.samples[key])details.append(make('p','#'+item.seq+' · '+item.kind+(item.chat_id!==null?' · '+item.chat_id:'')+(item.message_id!==null?' / '+item.message_id:''),'hint'));
      box.append(details);}
  }
  async function loadTimeline(options={}){
    const chats=find('timeline-chats'),cases=find('timeline-case'),owner=getSession();if(!chats||!cases||timelineFor===owner)return;
    const mine=++timelineRequest,current=()=>mine===timelineRequest&&owner===getSession();
    const read=async path=>{try{return await json(path,undefined,options);}catch(error){if(stale(error))throw error;return null;}};
    let found,board;
    try{[found,board]=await Promise.all([read('chats'),read('board?limit=1')]);}catch{return;}
    if(!current())return;
    if(found){chats.replaceChildren(...(found.chats||[]).map(chat=>new Option(chat.title||String(chat.chat_id),chat.chat_id)));timelineFor=owner;}
    if(board)cases.replaceChildren(new Option(tr('No case'),''),...(board.collections||[]).map(item=>new Option(item.title,item.id)));
    caseScope();
  }
  function caseScope(){
    const scope=find('timeline-case-scope');if(!scope)return;
    scope.disabled=!find('timeline-case')?.value;if(scope.disabled)scope.value='linked_chats';
  }
  find('timeline-case')?.addEventListener('change',caseScope);
  function resetCatalog(){
    catalogRequest++;compareRequest++;timelineRequest++;timelineFor=null;catalog=[];chosen=null;pages=[];cursor=null;following=null;applied={};offset=0;
    search.value=since.value=until.value='';formatFilter.value='';formatChoices();renderChosen();pager.hidden=true;pageText.textContent='';
    find('exports-catalog-list')?.replaceChildren();find('exports-catalog-compare')?.replaceChildren();
    if(find('exports-catalog-status'))find('exports-catalog-status').textContent='';
    find('timeline-chats')?.replaceChildren();find('timeline-case')?.replaceChildren(new Option(tr('No case'),''));caseScope();
  }
  find('timeline-form')?.addEventListener('submit',event=>{event.preventDefault();const button=event.submitter;void run(button,async()=>{
    const local=value=>value?new Date(value).toISOString():null;
    const body={chats:[...find('timeline-chats').selectedOptions].map(option=>Number(option.value)),case_id:find('timeline-case').value||null,
      case_scope:find('timeline-case').value&&find('timeline-case-scope')?.value||'linked_chats',
      since:local(find('timeline-since').value),until:local(find('timeline-until').value),
      times:[...root.querySelectorAll('[name="timeline-time"]:checked')].map(input=>input.value),
      all_records:find('timeline-all').checked,include_text:find('timeline-text').checked};
    await download('timeline-export','tgwitness-timeline.zip',false,false,body);});});
  function receipt(entry,{actions=false,again:again_label=''}={}){
    const row=make('div','','export-receipt'),label=make('strong',entry.format==='asice'?'ASiC-E':entry.format.toUpperCase());
    const time=make('time');time.dateTime=entry.created_at;
    row.dataset.kind=kindOf(entry);
    row.append(label,make('span',entry.encrypted?tr('Encrypted'):tr('Plain file'),'hint'),
      time,make('span',bytes(entry.bytes)));
    const hash=make('code',entry.sha256),copy=make('button',tr('Copy SHA-256'),'quiet');
    copy.type='button';copy.addEventListener('click',()=>window.TgWitnessDialogs.copyText(entry.sha256,tr('SHA-256'),{done:tr('Hash copied.')}));
    const detail=make('details'),summary=make('summary',tr('SHA-256'));detail.append(summary,hash,copy);row.append(detail,describe(entry),...absentFiles(entry,{actions}));
    if(entry.cache_warning)row.append(make('p',tr(entry.cache_warning),'hint'));
    if(entry.format==='asice'&&entry.members>1000)row.append(make('p',tr('This container holds {n} files. EU DSS with default settings refuses containers of more than 1000 files.',{n:entry.members}),'hint'));
    if(entry.available&&entry.id){const again=make('button',tr(again_label||'Download again'),again_label?'primary':'secondary');again.type='button';
      again.addEventListener('click',async()=>{again.disabled=true;try{await downloadAgain(entry);}catch(error){toast(error.message,true);}finally{again.disabled=false;}});row.append(again);}
    if(entry.available&&entry.id&&!entry.encrypted&&['zip','asice'].includes(entry.format)){
      const sign=make('details','','external-signature'),body=make('div');sign.append(make('summary',tr('External signature')),body);
      sign.addEventListener('toggle',()=>{if(sign.open)void signatures(entry,body);});row.append(sign);
    }
    return row;
  }
  async function load(options={}) {
    void loadCatalog(options);void loadTimeline(options);
    const mine=++request, owner=getSession();
    find('exports-history-refresh').disabled=true;
    try {
      const result=await json('exports/history',undefined,options);
      if(owner!==getSession()||mine!==request)return;
      const list=find('exports-history-list');entries=result.exports||[];
      const stamp=JSON.stringify(entries);
      if(list.dataset.stamp!==stamp) {
        const rows=entries.map(entry=>receipt(entry));
        list.replaceChildren(...rows);list.dataset.stamp=stamp;
      }
      renderTimes();
      delete find('exports-history-status').dataset.error;filterRows();
    }catch(error){
      if(owner===getSession()&&mine===request&&!['AbortError','StaleView'].includes(error.name)){find('exports-history-status').dataset.error='true';find('exports-history-status').textContent=error.message;}
    }finally{if(owner===getSession()&&mine===request)find('exports-history-refresh').disabled=false;}
  }
  find('exports-history-refresh').addEventListener('click',()=>load());
  const BUILD_KEY='tgwitness-export-build',denied=status=>status===401||status===403;
  const profileOf=value=>String(value).slice(String(value).indexOf(':')+1);
  const progressCard=find('exports-progress'),outcome=make('div','','card padded exports-outcome'),stageList=make('ol','','exports-stages');
  const outcomeActions=make('div','','route-actions exports-outcome-actions'),resultBox=make('section','','exports-result'),verifyBox=make('section','','exports-verify');
  outcome.id='exports-outcome';stageList.id='exports-stages';resultBox.id='exports-result';verifyBox.id='exports-verify';
  stageList.setAttribute('aria-label',tr('Stages of this export'));outcome.hidden=resultBox.hidden=verifyBox.hidden=true;
  progressCard.classList.remove('card','padded');progressCard.before(outcome);outcome.append(progressCard,stageList,outcomeActions,resultBox,verifyBox);
  const home=outcome.parentElement,homeNext=outcome.nextSibling;
  const STAGE_NAMES={confirm:'Confirm the workspace',server:'Preparing the file on the server',
    sealing:'Requesting independent timestamps for the journal checkpoint',queued:'Waiting for another export of this workspace to finish',
    media:'Checking that the attachments are stored on this server',building:'Verifying the journal and writing the file',
    access:'Checking access to the finished file',transfer:'Transferring the file',delivered:'File delivered'};
  let job=null,watch=null;
  function place(studio){
    const target=studio?find('report-outcome-body'):null;
    if(target){if(outcome.parentElement!==target)target.append(outcome);}
    else if(outcome.parentElement!==home)home.insertBefore(outcome,homeNext);
  }
  function announce(current,stage,focus=true){
    if(current?.studio)find('report-form')?.dispatchEvent(new CustomEvent('report:outcome',{detail:{stage,focus}}));
  }
  function persist(current){
    if(!current.build)return;
    try{sessionStorage.setItem(BUILD_KEY,JSON.stringify({build:current.build,workspace:profileOf(current.owner),format:current.format,
      filename:current.filename,studio:current.studio,encrypted:current.encrypted,encryption:current.encryption}));}catch{}
  }
  function forget(current){
    try{if(JSON.parse(sessionStorage.getItem(BUILD_KEY)||'null')?.build===current.build)sessionStorage.removeItem(BUILD_KEY);}catch{}
  }
  function sealNote(seal){
    if(seal?.through)return tr('Timestamped through record #{n}: {proofs}',{n:Number(seal.through).toLocaleString(),proofs:(seal.proofs||[]).join(', ')});
    return seal?.skipped?tr('Skipped: {reason}',{reason:tr(seal.skipped)}):'';
  }
  function renderStages(){
    const current=job;if(!current)return stageList.replaceChildren();
    const rows=[],server=current.server,ended=['failed','cancelled'].includes(current.phase)?current.phase:'';
    const at=ended?current.ended:current.phase==='resumed'?'server':current.phase;
    const add=(key,state,note='')=>{const item=make('li');item.dataset.stage=key;item.dataset.state=state;item.append(make('span',tr(STAGE_NAMES[key])));
      if(note)item.append(make('small',note));if(state==='current')item.setAttribute('aria-current','step');rows.push(item);};
    add('confirm',at==='confirm'?ended||'current':'done');
    if(at!=='confirm'){
      const names=(server?.stages||[]).map(item=>item.stage).filter(name=>['sealing','queued','media','building','access'].includes(name));
      const through=['transfer','delivered'].includes(at)||server?.stage==='ready';
      names.forEach((name,index)=>{
        const state=through||index<names.length-1?'done':server.stage==='failed'?'failed':'current';
        const note=name==='sealing'?sealNote(server.seal):state==='failed'?[server.error?tr(server.error):'',server.error_id?tr('Error ID for the panel log: {id}',{id:server.error_id}):''].filter(Boolean).join(' '):'';
        add(name,state,note);
      });
      if(!names.length)add('server',through?'done':ended&&at==='server'?ended:'current');
    }
    add('transfer',at==='delivered'?'done':at==='transfer'?ended||'current':'todo');
    add('delivered',at==='delivered'?'done':'todo');
    stageList.replaceChildren(...rows);
  }
  function renderActions(){
    const current=job;outcomeActions.replaceChildren();if(!current)return;
    const add=(text,cls,work)=>{const button=make('button',tr(text),cls);button.type='button';button.addEventListener('click',work);outcomeActions.append(button);};
    if(current.phase==='server'&&current.abort)add('Stop waiting','quiet',()=>current.abort());
    if(['failed','cancelled'].includes(current.phase)&&!denied(current.status)&&current.studio&&!current.recovered){
      if(current.format==='pdf')add('Build HTML instead','secondary',()=>find('report-form')?.querySelector('[data-report-download][data-export="html"]')?.click());
      add('Back to preview','quiet',()=>find('report-form')?.querySelector('[data-report-step="report-preview"]')?.click());
    }
  }
  async function historyEntry(id){
    if(!id)return null;
    const listed=await json('exports/history');
    return (listed.exports||[]).find(item=>item.id===id)||null;
  }
  function showVerify(current,entry){
    const title=make('h3',tr('Independent verification'));title.tabIndex=-1;verifyBox.replaceChildren(title);verifyBox.hidden=false;
    const key=fingerprint(),name=current.filename||'tgwitness-'+entry.id.slice(0,8)+'.'+(entry.encrypted?entry.encryption||'zip':entry.format);
    if(entry.encrypted)verifyBox.append(make('p',tr(entry.encryption==='tgwpw'
      ? 'Open with an independently obtained verify.py: python verify.py unseal-password export.tgwpw --out output-file. Then verify the decrypted evidence.'
      : 'Open the encrypted ZIP with 7-Zip or WinRAR and the password. Keep the password separate from the file.')));
    else if(['jsonl','csv'].includes(entry.format))verifyBox.append(make('p',tr('Review this data file in a compatible tool. Download the signed ZIP when your recipient also needs the readable report and verification tools.'),'hint'));
    else{
      const command='python verify.py '+name+' --fingerprint '+(key||'TRUSTED_SHA256'),code=make('code',command,'exports-command');
      code.id='exports-verify-command';code.dataset.noTranslate='';
      const copy=make('button',tr('Copy command'),'quiet small');copy.type='button';
      copy.addEventListener('click',async()=>{try{await navigator.clipboard.writeText(command);toast(tr('Copied.'));}catch{toast(command);}});
      verifyBox.append(make('p',tr('Run a verify.py obtained independently of this panel, with the signing-key fingerprint received through a separate channel:')),code,copy);
    }
    const facts=make('dl','','exports-verify-facts');facts.dataset.noTranslate='';
    if(key)facts.append(make('dt',tr('Signing-key fingerprint of this workspace')),make('dd',key));
    facts.append(make('dt',tr('SHA-256 of the delivered file')),make('dd',entry.sha256));
    verifyBox.append(facts,make('p',tr('Send this fingerprint through a separate channel (phone, letter, another messenger), never inside the archive.'),'hint'));
    if(!entry.available)return;
    const status=make('p','','hint'),check=make('button',tr('Check the copy saved on this server'),'secondary small');
    status.setAttribute('role','status');check.type='button';
    check.addEventListener('click',()=>run(check,async()=>{
      const owner=getSession(),result=await json('exports/catalog/'+entry.id+'/verify',{});
      if(owner!==getSession()||job!==current)return;
      status.textContent=tr(VERIFIED[result.status]||result.status)+(result.detail?' · '+tr(result.detail):'');announce(current,'verify',false);
    }));
    verifyBox.append(check,status);
  }
  function showResult(current,entry,late=false){
    const title=make('h3',tr('Result'));title.tabIndex=-1;resultBox.replaceChildren(title);resultBox.hidden=false;
    if(late)resultBox.append(make('p',tr('The server finished this file after this page stopped waiting for it.'),'hint'));
    if(!entry){resultBox.append(make('p',tr('This file is not listed in Prepared exports for this access.'),'hint'));verifyBox.hidden=true;return;}
    resultBox.append(receipt(entry,{actions:true,again:late?'Download the prepared copy':''}));
    showVerify(current,entry);
  }
  async function finish(current){
    let entry=null;
    try{
      if(current.build){const found=await json('export-builds/'+current.build).catch(error=>{if(stale(error))throw error;return null;});
        if(found&&job===current){current.server=found;renderStages();}}
      entry=await historyEntry(current.id||current.server?.export?.id);
    }catch(error){if(stale(error))return;}
    if(job!==current||current.owner!==getSession())return;
    void load();showResult(current,entry);announce(current,'result',false);
  }
  async function recovered(current){
    let entry=null;
    try{entry=await historyEntry(current.server?.export?.id);}catch(error){if(stale(error))return;}
    if(job!==current||current.owner!==getSession())return;
    forget(current);current.recovered=true;
    find('exports-progress-label').textContent=tr(entry?.available?'The server finished this file. Download the copy it kept.'
      :'The server finished this file but kept no copy for another download. Prepare it again.');
    retryButton.hidden=true;void load();showResult(current,entry,true);renderActions();announce(current,'result',false);
  }
  function poll(current,delay){
    clearTimeout(watch);if(!current.build)return;
    watch=setTimeout(async()=>{
      if(job!==current||current.owner!==getSession())return;
      const waiting=['server','resumed'].includes(current.phase);
      let found;
      try{found=await json('export-builds/'+current.build);}
      catch(error){
        if(job!==current||current.owner!==getSession()||stale(error))return;
        if(current.phase==='server'&&error.status===404)return poll(current,700);
        if(error.status===404||denied(error.status)||(!waiting&&++current.polls>150)){
          forget(current);
          if(current.phase==='resumed'){current.phase='failed';current.ended='server';current.status=error.status??null;
            find('exports-progress-label').textContent=error.message;find('exports-progress-bar').hidden=true;renderActions();announce(current,'failed',false);}
          renderStages();return;
        }
        return poll(current,2000);
      }
      if(job!==current||current.owner!==getSession())return;
      current.server=found;renderStages();
      if(found.stage==='ready'){if(['failed','cancelled','resumed'].includes(current.phase))void recovered(current);return;}
      if(found.stage==='failed'){
        forget(current);
        if(current.phase==='resumed'){current.phase='failed';current.ended='server';current.status=found.status??null;
          find('exports-progress-label').textContent=tr('The server could not finish the file.');find('exports-progress-bar').hidden=true;
          renderStages();renderActions();announce(current,'failed',false);}
        return;
      }
      if(['transfer','delivered'].includes(current.phase))return;
      if(!waiting)current.polls++;
      poll(current,waiting?700:2000);
    },delay);
  }
  function open(current){
    const previous=job;clearTimeout(watch);job=current;
    if(previous?.studio&&!current.studio)find('report-form')?.dispatchEvent(new CustomEvent('report:outcome',{detail:{stage:''}}));
    retryButton.hidden=true;retryButton.onclick=()=>{if(job===current&&current.owner===getSession())current.retry?.();};
    place(current.studio);
    outcome.hidden=progressCard.hidden=false;resultBox.hidden=verifyBox.hidden=true;resultBox.replaceChildren();verifyBox.replaceChildren();
    find('exports-next').hidden=true;
    find('exports-progress-bar').hidden=false;find('exports-progress-bar').removeAttribute('value');
    find('exports-progress-label').textContent=tr(current.phase==='resumed'?'Checking the export started before this page was reloaded…':'Confirm');
    find('exports-progress-bytes').textContent='';
    renderStages();renderActions();announce(current,'build');
  }
  function resume(){
    let saved=null;try{saved=JSON.parse(sessionStorage.getItem(BUILD_KEY)||'null');}catch{}
    if(job||!saved||!/^[0-9a-f]{32}$/.test(String(saved.build||''))||saved.workspace!==profileOf(getSession()))return;
    const current={owner:getSession(),format:String(saved.format||''),encrypted:!!saved.encrypted,encryption:saved.encryption||'zip',retry:null,
      studio:!!saved.studio&&!!find('report-outcome-body'),filename:String(saved.filename||''),build:saved.build,abort:null,
      phase:'resumed',server:null,id:null,error:'',status:null,polls:0,shown:true};
    transfer++;open(current);poll(current,0);
  }
  function begin({format='zip',encrypted=false,encryption='zip',retry=null,studio=false,filename='',track=false}={}) {
    transfer++;
    const controller=track?new AbortController():null,values=new Uint8Array(16);if(track)crypto.getRandomValues(values);
    const current={owner:getSession(),format,encrypted,encryption,retry,studio:studio&&!!find('report-outcome-body'),filename,
      build:track?[...values].map(value=>value.toString(16).padStart(2,'0')).join(''):null,abort:controller&&(()=>controller.abort()),
      phase:'confirm',server:null,id:null,error:'',status:null,polls:0,shown:false,transfer};
    const update=value=>progress(current,value);
    update.build=current.build;update.signal=controller?.signal;
    return update;
  }
  function progress(current,update){
    const {encrypted,encryption,format,retry}=current;
    if(!current.shown){if(current.transfer!==transfer||update.phase==='cancelled'||current.owner!==getSession())return;current.shown=true;open(current);}
    if(current.owner!==getSession()||job!==current)return;
    const at=current.phase,lost=update.phase==='failed'&&at==='server'&&!update.status;
    const labels={preparing:tr('Checking journal integrity and preparing the export…'),saving:tr('Saving export…'),done:tr('Export saved.'),browser:tr('Download started. Check your browser’s downloads.'),
      cancelled:tr(at==='server'?'Stopped waiting for this file.':'Download cancelled.'),
      failed:tr(denied(update.status)?'The export was refused.':lost?'The connection was interrupted while the server prepared the file.'
        :at==='server'?'The server could not finish the file.':'Download failed. Retry the export.')};
    if(labels[update.phase])find('exports-progress-label').textContent=labels[update.phase];
    if(update.phase==='preparing'){current.phase='server';persist(current);poll(current,300);}
    else if(update.phase==='answered')current.id=update.id||null;
    else if(update.phase==='saving'&&at==='server')current.phase='transfer';
    else if(['done','browser'].includes(update.phase)){current.phase='delivered';clearTimeout(watch);forget(current);}
    else if(['failed','cancelled'].includes(update.phase)){
      current.ended=at==='resumed'?'server':at;current.phase=update.phase;current.status=update.status??null;
      if(current.build&&current.ended==='server'&&!denied(current.status))poll(current,1500);else{clearTimeout(watch);forget(current);}
    }
    if(update.total!==undefined)find('exports-progress-bytes').textContent=update.expected
      ? tr('{saved} of {total}',{saved:bytes(update.total),total:bytes(update.expected)}):bytes(update.total);
    const bar=find('exports-progress-bar');
    if(update.expected){bar.max=update.expected;bar.value=update.total||0;}
    if(['done','browser'].includes(update.phase)){
      bar.max=1;bar.value=1;void finish(current);
      find('exports-next-copy').textContent=tr(format==='asice'
        ? 'The .asice file is a ZIP archive: extract it and open report.html. Review coverage gaps and personal information. README.txt explains how to check integrity with an independently obtained signing-key fingerprint.'
        : format==='zip'
        ? 'Extract the ZIP and open report.html. Review coverage gaps and personal information. README.txt explains how to check integrity with an independently obtained signing-key fingerprint.'
        : format==='html'
        ? 'Open the HTML report in your browser. Review coverage gaps and personal information before sending the unchanged file.'
        : 'Review this data file in a compatible tool. Download the signed ZIP when your recipient also needs the readable report and verification tools.');
      find('exports-next-encrypted').textContent=tr(encryption==='tgwpw'
        ? 'Open with an independently obtained verify.py: python verify.py unseal-password export.tgwpw --out output-file. Then verify the decrypted evidence.'
        : 'Open the encrypted ZIP with 7-Zip or WinRAR and the password. Keep the password separate from the file.');
      find('exports-next-encrypted').hidden=!encrypted;find('exports-next').hidden=false;
    }
    if(['failed','cancelled'].includes(update.phase)){bar.hidden=true;if(update.error)find('exports-progress-bytes').textContent=update.error;void load();
      announce(current,update.phase,false);}
    else bar.hidden=false;
    retryButton.hidden=update.phase!=='failed'||!retry||denied(current.status);
    renderStages();renderActions();
  }
  return {load,select,begin,get tab(){return selected;},leave(){request++;catalogRequest++;timelineRequest++;find('exports-history-refresh').disabled=false;},resetSession(){
    session=getSession();request++;transfer++;entries=[];select('downloads',false,{history:false});find('exports-progress').hidden=true;find('exports-next').hidden=true;
    retryButton.hidden=true;retryButton.onclick=null;resetCatalog();
    clearTimeout(watch);job=null;place(false);outcome.hidden=resultBox.hidden=verifyBox.hidden=true;
    stageList.replaceChildren();outcomeActions.replaceChildren();resultBox.replaceChildren();verifyBox.replaceChildren();
    find('report-form')?.dispatchEvent(new CustomEvent('report:outcome',{detail:{stage:''}}));
    find('exports-history-list').replaceChildren();delete find('exports-history-list').dataset.stamp;
    find('exports-last').textContent=find('exports-history-status').textContent='';delete find('exports-history-status').dataset.error;
  },destroy(){window.removeEventListener('tgwitness:time-zone',renderTimes);clearTimeout(watch);},
    enter(options){if(session!==getSession())this.resetSession();resume();return load(options);}};
}
