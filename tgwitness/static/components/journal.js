const TYPES=[["messages","Messages"],["edits","Edits"],["deletions","Deletions"],
  ["timer_deletions","Deleted by timer"],["reactions","Reactions"],["membership","Membership"],["media","Attachments"],["actions","Actions"],["coverage","Collection"],["secret_chat.","Pseudo-secret"]];

export function groupEvents(events){
  const groups=[];
  for(let i=0;i<events.length;){
    const event=events[i],ref=event.payload?.message_event;
    if(event.kind==="media.saved"&&Number.isSafeInteger(ref)&&event.chat_id!==null&&event.message_id!==null){
      let end=i;
      while(end<events.length&&events[end].kind==="media.saved"&&events[end].payload?.message_event===ref
        &&events[end].chat_id===event.chat_id&&events[end].message_id===event.message_id)end++;
      const original=events[end];
      if(original?.seq===ref&&original.chat_id===event.chat_id&&original.message_id===event.message_id
        &&["message.new","message.snapshot","message.recovered"].includes(original.kind)){
        groups.push({event:original,related:events.slice(i,end)});i=end+1;continue;
      }
    }
    groups.push({event,related:[]});i++;
  }
  return groups;
}

export function signedRecordPreview(value,{node,tr}){
  const details=node("details","detail-block journal-json");
  details.append(node("summary","",tr("Original signed record")));
  let rendered=false;
  details.addEventListener("toggle",()=>{
    if(!details.open||rendered)return;rendered=true;
    const raw=window.TgWitnessPrivacy?.recordPreview(value)??JSON.stringify(value,null,2),limit=120000;
    if(window.TgWitnessPrivacy?.enabled)details.append(node("p","hint",tr("Possible secrets are masked in this preview. Export preserves the original signed record.")));
    details.append(node("pre","",raw.slice(0,limit)));
    if(raw.length>limit)details.append(node("p","hint",tr("Preview limited to {n} characters. Export the signed ZIP for the complete record.",{n:limit.toLocaleString()})));
  });
  return details;
}

export function createJournal(context){
  const {get: $,state,node,icon,tr}=context,root=$("journal-filters"),search=$("event-search"),nativeSource=$("source-filter");
  let searchTimer=null,searchPending=false,listBusy=false,sourceQuery="",sourceFocus=0,selectedSeq=null,pageBusy=false,pageTicket=0,indexLoading=false;
  const expanded=new Set();
  const selected=()=>new Set((state.filter||"").split(",").filter(Boolean));
  const button=(label,cls="quiet")=>{const b=node("button",cls,tr(label));b.type="button";return b;};
  const inspector=$("detail-drawer"),wide=matchMedia("(min-width: 1280px)");let inspected=null;
  function positionInspector(){
    const active=inspected!==null&&!inspector.hidden&&state.drawerSeq===inspected.seq;
    const docked=active&&state.view==="observations"&&wide.matches;
    inspector.classList.toggle("journal-inspector",active);inspector.dataset.docked=String(docked);
    inspector.setAttribute("aria-modal",String(!docked));document.body.classList.toggle("journal-docked",docked);
    if(active)context.showBackdrop(!docked);
  }
  function closeInspector(){
    inspected=null;inspector.classList.remove("journal-inspector");delete inspector.dataset.docked;
    inspector.setAttribute("aria-modal","true");document.body.classList.remove("journal-docked");
  }
  function openInspector(event){
    inspected=event;
    const bar=node("nav","journal-record-nav");bar.setAttribute("aria-label",tr("Record navigation"));
    const index=state.events.findIndex(item=>item.seq===event.seq);
    for(const [label,offset,id] of [["Previous record",-1,"journal-previous-record"],["Next record",1,"journal-next-record"]]){
      const b=button(label,"quiet small"),next=index>=0?state.events[index+offset]:null;b.id=id;b.disabled=!next&&!(index>=0&&offset>0&&state.cursor!==null);
      b.addEventListener("click",()=>next?context.openDetail(next):context.step(offset));bar.append(b);
    }
    if(event.chat_id!==null&&event.chat_id!==undefined||event.kind.startsWith('secret_chat.')&&event.payload?.secret_chat_id!=null){
      const open=button("Open in chat","secondary small");open.id="journal-open-chat";
      open.addEventListener("click",async()=>{
        if(open.disabled)return;open.disabled=true;
        try{await context.openChat(event);}catch(error){if(error.name!=="AbortError"&&error.name!=="StaleView")context.error(error.message);}
        finally{if(open.isConnected)open.disabled=false;}
      });bar.append(open);
    }
    $("detail-content").prepend(bar);inspector.scrollTop=0;positionInspector();
    const row=$("events-body").querySelector('[data-seq="'+event.seq+'"]');
    if(row?.hidden){
      const toggle=[...$("events-body").querySelectorAll(".journal-related")].find(control=>control.getAttribute("aria-controls")?.split(" ").includes(row.id));
      if(toggle?.getAttribute("aria-expanded")==="false")toggle.click();
    }
    if(row&&!row.hidden){selectRow(row);row.scrollIntoView({block:"nearest"});}
  }
  wide.addEventListener("change",positionInspector);
  const types=node("div","journal-type-filters");types.role="group";types.setAttribute("aria-label",tr("Event types"));
  const marked=b=>{const check=icon("check");check.classList.add("filter-check");const count=node("span","filter-count");count.hidden=true;b.prepend(check);b.append(count);return b;};
  const all=marked(button("All events","filter"));all.dataset.filter="";types.append(all);
  all.addEventListener("click",()=>{state.filter="";change();});
  for(const [value,label] of TYPES){
    const b=marked(button(label,"filter"+(["messages","edits","deletions"].includes(value)?"":" filter-extra")));b.dataset.filter=value;
    b.addEventListener("click",()=>{const values=selected();values.has(value)?values.delete(value):values.add(value);state.filter=[...values].join(",");change();});
    types.append(b);
  }
  const moreTypes=button("Show more","filter journal-more-types");moreTypes.setAttribute("aria-expanded","false");
  moreTypes.addEventListener("click",()=>{types.classList.add("expanded");moreTypes.setAttribute("aria-expanded","true");types.querySelector(".filter-extra")?.focus();});
  types.append(moreTypes);
  const controls=node("div","journal-controls"),searchWrap=node("div","search-wrap");
  searchWrap.append(icon("search"),search);
  const source=button("All sources","secondary journal-source-toggle");source.id="journal-source-toggle";
  source.setAttribute("aria-haspopup","dialog");source.setAttribute("aria-expanded","false");
  nativeSource.hidden=true;nativeSource.tabIndex=-1;
  controls.append(searchWrap,source,nativeSource);
  const ranking=node("div","journal-search-mode"),order=node("select"),scope=node("select");
  ranking.role="group";ranking.setAttribute("aria-label",tr("Search results"));order.id="journal-search-order";scope.id="journal-search-source";
  order.setAttribute("aria-label",tr("Order search results"));scope.setAttribute("aria-label",tr("Search in"));
  for(const [value,label] of [["","Newest first · exact text"],["relevance","Best match · word forms"]]){const option=node("option","",tr(label));option.value=value;order.append(option);}
  for(const [value,label] of [["messages","Messages"],["ocr","Recognized images (OCR)"],["transcription","Transcripts"],["all","Messages and recognition"]]){const option=node("option","",tr(label));option.value=value;scope.append(option);}
  order.addEventListener("change",()=>{state.searchMode=order.value;change();});
  scope.addEventListener("change",()=>{state.searchSource=scope.value;change();});
  const indexNote=node("p","hint journal-index-note");indexNote.id="journal-index-note";indexNote.role="status";indexNote.hidden=true;
  const alike=node("label","check-label journal-search-similar"),alikeBox=node("input");alikeBox.type="checkbox";alikeBox.id="journal-search-similar";
  alike.append(alikeBox,node("span","",tr("Include similar spellings")));alike.title=tr("Also finds disguised spellings such as USДТ, юсдт or ю5dт for usdt. Such results are marked.");
  alikeBox.addEventListener("change",()=>{state.searchSimilar=alikeBox.checked;change();});
  ranking.append(order,scope,alike,indexNote);
  const indexBox=node("div","journal-index-settings"),indexMode=node("select"),rebuild=button("Rebuild index","quiet small"),indexState=node("small");
  indexBox.hidden=true;indexMode.id="journal-index-mode";rebuild.id="journal-index-rebuild";indexMode.setAttribute("aria-label",tr("Search index storage"));
  for(const [value,label] of [["disk","Search index on disk"],["memory","Search index in memory only"],["off","Search index off"]]){const option=node("option","",tr(label));option.value=value;indexMode.append(option);}
  indexBox.append(node("strong","",tr("Search index")),indexMode,rebuild,indexState);
  async function indexAction(path,body){
    try{state.searchIndex=await context.request(path,body);}catch(error){if(!["AbortError","StaleView"].includes(error.name))context.error(error.message);}
    syncIndex();
  }
  indexMode.addEventListener("change",()=>indexAction("search/settings",{mode:indexMode.value}));
  rebuild.addEventListener("click",()=>indexAction("search/rebuild",{}));
  function describeIndex(status){
    if(status.state==="building")return Number.isFinite(status.progress)?tr("Search index is being built: {percent}% of the journal. Best-match results cover indexed records only.",{percent:Math.floor(status.progress*100)}):
      tr("Search index is being built. Best-match results cover indexed records only.");
    if(status.state==="off")return tr("Full-text search is off for this workspace.");
    if(status.state==="unavailable")return tr("Full-text search is unavailable on this server.");
    return status.state==="ready"?tr("Search index is up to date."):"";
  }
  const searchState=node("div","journal-search-state"),fresh=button("New records available — refresh results","quiet small"),boundary=node("small","journal-search-boundary");
  searchState.id="journal-search-state";searchState.role="status";fresh.id="journal-search-fresh";boundary.id="journal-search-boundary";searchState.append(fresh,boundary);searchState.hidden=true;
  fresh.addEventListener("click",()=>{state.searchNewer=false;change();});
  function syncIndex(){
    const status=state.searchIndex,ranked=state.searchMode==="relevance";
    indexBox.hidden=!context.admin();
    if(status?.mode)indexMode.value=status.mode;
    indexState.textContent=status?describeIndex(status):"";
    indexNote.textContent=status&&ranked?describeIndex(status):"";
    indexNote.hidden=!ranked||!status||status.state==="ready";
    const used=ranked&&state.search&&!state.boardSlice?state.searchUsed:null,parts=[];
    if(Number.isFinite(used?.indexed_seq))parts.push(tr("Searched up to record #{seq}",{seq:used.indexed_seq.toLocaleString()}));
    const messages=used?.sources?.messages?.state;
    if(messages&&!["ready","building"].includes(messages))parts.push(tr("Messages")+": "+describeIndex({state:messages}));
    for(const [name,label] of [["ocr","Recognized images (OCR)"],["transcription","Transcripts"]]){
      const files=used?.sources?.[name]?.files;if(Number.isFinite(files))parts.push(tr("{source}: {n} files",{source:tr(label),n:files.toLocaleString()}));
    }
    boundary.textContent=parts.join(" · ");boundary.hidden=!parts.length;
    fresh.hidden=!used||!state.searchNewer;searchState.hidden=boundary.hidden&&fresh.hidden;
  }
  const dates=node("div","journal-date-filters");dates.role="group";dates.setAttribute("aria-label",tr("Observed period"));
  const ranges=[["","Any time",null],["1h","1 hour",3600000],["24h","24 hours",86400000],["7d","7 days",604800000],["custom","Custom",null]];
  const custom=node("form","journal-custom-dates");custom.hidden=true;
  const from=node("input"),until=node("input");from.type=until.type="datetime-local";
  from.id="journal-since";until.id="journal-until";
  for(const [input,label] of [[from,"From (UTC)"],[until,"Until (UTC)"]]){const l=node("label","",tr(label));l.append(input);custom.append(l);}
  const apply=button("Apply dates","secondary");apply.type="submit";custom.append(apply);
  const error=node("p","field-error");error.id="journal-filter-error";error.role="status";error.hidden=true;
  for(const [value,label,duration] of ranges){
    const b=button(label,"filter");b.dataset.range=value;
    b.addEventListener("click",()=>{
      if(value==="custom"){custom.hidden=!custom.hidden;if(!custom.hidden)from.focus();return;}
      state.eventSince=duration?new Date(Date.now()-duration).toISOString():"";state.eventUntil="";custom.hidden=true;change();
    });dates.append(b);
  }
  custom.addEventListener("submit",event=>{
    event.preventDefault();error.hidden=true;
    const a=from.value?new Date(from.value+"Z"):null,b=until.value?new Date(until.value+"Z"):null;
    if(a&&Number.isNaN(a.getTime())||b&&Number.isNaN(b.getTime())||a&&b&&a>b){
      error.textContent=tr("Choose a valid start before the end.");error.hidden=false;return;
    }
    state.eventSince=a?.toISOString()||"";state.eventUntil=b?.toISOString()||"";change();
  });
  const chips=node("div","journal-active-filters");chips.id="journal-active-filters";chips.setAttribute("aria-label",tr("Active filters"));
  const systemLine=node("div","journal-system-row"),systemLabel=node("label"),system=node("input");
  system.type="checkbox";system.id="journal-system";
  systemLabel.append(system,node("span","",tr("Show system records")));
  systemLine.append(systemLabel,node("small","",tr("Routine records stay in the signed journal.")));
  system.addEventListener("change",()=>{state.eventSystem=system.checked;change();});
  const more=node('details','journal-more-filters'),moreTitle=node('summary'),moreCount=node('b');
  moreTitle.append(icon("settings"),node('span','',tr('Filters')),moreCount);
  const searchOptions=node('details','journal-search-options');searchOptions.append(node('summary','',tr('Search options')),ranking,indexBox);
  more.append(moreTitle,dates,custom,systemLine,searchOptions);
  const filterRow=node('div','journal-filter-row'),several=node('small','journal-type-hint',tr("You can select several"));filterRow.append(types,more);
  root.replaceChildren(controls,several,filterRow,error,chips,searchState);
  const older=$("load-more"),footer=older.closest(".table-footer"),shown=$("shown-count"),range=node("span","journal-window-range");
  const pager=node("div","journal-pager"),newer=button("Newer records","quiet"),latest=button("Latest","quiet");
  newer.id="journal-newer";latest.id="journal-latest";older.textContent=tr("Older records");older.hidden=false;
  range.id="journal-window-range";pager.append(newer,older,latest);
  const windowStatus=node("span","journal-window-status");windowStatus.role="status";footer.replaceChildren(shown,range,pager,windowStatus);
  for(const [control,direction] of [[older,"older"],[newer,"newer"],[latest,"latest"]])control.addEventListener("click",async()=>{
    if(pageBusy)return;const ticket=++pageTicket,focused=document.activeElement===control;pageBusy=true;syncPage();windowStatus.textContent=tr("Loading records…");
    try{await context.page(direction);if(ticket===pageTicket)$("events-body").closest(".table-wrap").scrollTop=0;}
    catch(error){if(!["AbortError","StaleView"].includes(error.name))context.error(error.message);}
    finally{if(ticket===pageTicket){pageBusy=false;windowStatus.textContent="";syncPage();
      // The pressed button is disabled while the page loads, which drops keyboard focus to the page; give it back,
      // or to the next pager button when this one has no further page.
      if(focused&&(!document.activeElement||document.activeElement===document.body))
        [control,older,newer,latest].find(button=>!button.disabled&&!button.hidden)?.focus();}}
  });
  const visibleRows=()=>[...$("events-body").querySelectorAll(".event-row")].filter(row=>!row.hidden);
  function selectRow(row,focus=false){
    selectedSeq=row?Number(row.dataset.seq):null;
    for(const item of visibleRows()){const active=item===row;item.tabIndex=active?0:-1;item.classList.toggle("journal-selected",active);
      for(const control of item.querySelectorAll("button"))control.tabIndex=active?0:-1;}
    if(focus&&row){row.focus();row.scrollIntoView({block:"nearest"});}
  }
  function restoreSelection(){const rows=visibleRows();selectRow(rows.find(row=>Number(row.dataset.seq)===selectedSeq)||rows[0]||null);}
  $("events-body").addEventListener("focusin",event=>{const row=event.target.closest(".event-row");if(row)selectRow(row);});
  $("events-body").addEventListener("keydown",event=>{
    if(event.ctrlKey||event.metaKey||event.altKey||event.shiftKey||event.isComposing)return;
    const row=event.target.closest(".event-row");if(!row)return;
    if(["ArrowDown","ArrowUp"].includes(event.key)){
      event.preventDefault();const rows=visibleRows(),index=rows.indexOf(row),next=Math.max(0,Math.min(rows.length-1,index+(event.key==="ArrowDown"?1:-1)));
      selectRow(rows[next],true);
    }else if(event.key==="Escape"&&$("detail-drawer").hidden){event.preventDefault();$("refresh").focus();}
  });

  const picker=node("dialog","journal-source-picker");picker.setAttribute("aria-label",tr("Choose a source"));
  const heading=node("div","journal-picker-heading"),sourceSearch=node("input"),close=button("Close","quiet small");
  sourceSearch.type="search";sourceSearch.id="journal-source-search";sourceSearch.placeholder=tr("Find a source or chat ID…");
  sourceSearch.setAttribute("aria-label",tr("Find a source"));heading.append(sourceSearch,close);
  const options=node("div","journal-source-options");options.role="listbox";
  const sourceHint=node("p","hint");picker.append(heading,options,sourceHint);document.body.append(picker);
  function closeSource(focus=false){if(picker.open)picker.close();source.setAttribute("aria-expanded","false");if(focus&&source.isConnected)source.focus();}
  function positionSource(){
    const box=source.getBoundingClientRect();picker.style.width=Math.min(360,innerWidth-24)+"px";
    picker.style.maxHeight=Math.max(140,innerHeight-24)+"px";
    const height=picker.getBoundingClientRect().height;
    picker.style.left=Math.max(12,Math.min(box.left,innerWidth-picker.offsetWidth-12))+"px";
    picker.style.top=(box.bottom+height+8<=innerHeight?box.bottom+6:Math.max(12,box.top-height-6))+"px";
  }
  function sourceOptions(){
    const query=sourceQuery.trim().toLocaleLowerCase(),targets=(state.status?.targets||[]).filter(t=>
      (t.title+" "+t.chat_id).toLocaleLowerCase().includes(query));
    options.replaceChildren();
    const choices=[...(!query?[{chat_id:"",title:tr("All sources")}]:[]),...targets.slice(0,100)];
    for(const item of choices){
      const b=button("","journal-source-option");b.role="option";b.dataset.source=String(item.chat_id);
      b.setAttribute("aria-selected",String(String(item.chat_id)===String(state.source)));
      b.append(node("strong","",item.title),node("small","",String(item.chat_id)));
      b.addEventListener("click",()=>{state.source=String(item.chat_id);nativeSource.value=state.source;closeSource(true);change();});options.append(b);
    }
    sourceHint.textContent=targets.length>100?tr("Showing the first 100 sources. Narrow the search."):
      !choices.length?tr("No sources match this search."):"";
    sourceHint.hidden=!sourceHint.textContent;sourceFocus=0;if(picker.open)positionSource();
  }
  source.addEventListener("click",()=>{
    if(picker.open){closeSource();return;}
    sourceQuery="";sourceSearch.value="";sourceOptions();picker.show();source.setAttribute("aria-expanded","true");positionSource();sourceSearch.focus();
  });
  sourceSearch.addEventListener("input",()=>{sourceQuery=sourceSearch.value;sourceOptions();});
  close.addEventListener("click",()=>closeSource(true));
  picker.addEventListener("keydown",event=>{
    if(event.key==="Escape"){event.preventDefault();closeSource(true);}
    if(["ArrowUp","ArrowDown"].includes(event.key)){
      const items=[...options.querySelectorAll("button")];if(!items.length)return;event.preventDefault();
      const index=items.indexOf(document.activeElement);sourceFocus=index<0?0:(index+(event.key==="ArrowDown"?1:-1)+items.length)%items.length;
      items[sourceFocus].focus();
    }
  });
  document.addEventListener("pointerdown",event=>{if(picker.open&&!picker.contains(event.target)&&!source.contains(event.target))closeSource();});
  window.addEventListener("resize",()=>closeSource());
  search.addEventListener("input",()=>{
    state.search=search.value;searchPending=true;change(300);
  });
  search.addEventListener("keydown",event=>{if(event.key==="Enter"&&!event.isComposing&&searchPending){event.preventDefault();state.search=search.value;change();}});
  nativeSource.addEventListener("change",()=>{state.source=nativeSource.value;change();});
  function change(delay=0){
    clearTimeout(searchTimer);searchPending=!!delay;error.hidden=true;pageTicket++;pageBusy=false;windowStatus.textContent="";context.invalidate();context.prepare();sync();syncPage();
    const reload=()=>{searchPending=false;return context.changed().catch(error=>{if(error.name!=="AbortError"&&error.name!=="StaleView")context.error(error.message);});};
    if(delay)searchTimer=setTimeout(reload,delay);else void reload();
  }
  function chip(text,remove){const b=button("","journal-filter-chip");b.append(node("span","",text),icon("x"));b.title=tr("Remove filter");b.addEventListener("click",()=>{remove();change();});chips.append(b);}
  function sync(){
    system.checked=!!state.eventSystem;
    order.value=state.searchMode||"";scope.value=state.searchSource||"messages";scope.hidden=!state.searchMode;
    alikeBox.checked=!!state.searchSimilar;alike.hidden=!state.searchMode;
    if(!state.searchIndex&&(state.searchMode||context.admin())&&!indexLoading){
      indexLoading=true;
      context.request("search/status").then(status=>{state.searchIndex=status;syncIndex();})
        .catch(()=>{}).finally(()=>{indexLoading=false;});
    }
    syncIndex();
    const values=selected();
    for(const b of types.querySelectorAll("[data-filter]")){const on=b.dataset.filter?values.has(b.dataset.filter):!values.size;b.classList.toggle("active",on);b.setAttribute("aria-pressed",String(on));}
    syncCounts();
    const shown=[...types.children].find(b=>b.dataset.filter&&b.classList.contains("active"));
    if(shown&&types.scrollWidth>types.clientWidth){const r=shown.getBoundingClientRect(),box=types.getBoundingClientRect();if(r.left<box.left||r.right>box.right)types.scrollBy({left:r.left<box.left?r.left-box.left-8:r.right-box.right+8});}
    if(document.activeElement!==search)search.value=state.search;
    const title=state.source?(state.status?.targets||[]).find(t=>String(t.chat_id)===state.source)?.title||state.source:tr("All sources");
    source.replaceChildren(node("span","",title),icon("chevron"));source.title=title;
    const age=state.eventSince?Date.now()-Date.parse(state.eventSince):null;
    const range=!state.eventSince&&!state.eventUntil?"":!state.eventUntil&&ranges.find(([, ,duration])=>duration&&Math.abs(age-duration)<120000)?.[0]||"custom";
    for(const b of dates.children){b.classList.toggle("active",b.dataset.range===range);b.setAttribute("aria-pressed",String(b.dataset.range===range));}
    const advanced=(range?1:0)+(state.eventSystem?1:0)+(state.searchMode?1:0);moreCount.textContent=advanced?String(advanced):"";
    if(document.activeElement!==from)from.value=state.eventSince?.slice(0,16)||"";
    if(document.activeElement!==until)until.value=state.eventUntil?.slice(0,16)||"";
    chips.replaceChildren();
    for(const value of values)chip(TYPES.find(([key])=>key===value)?tr(TYPES.find(([key])=>key===value)[1]):value==="coverage.gap"?tr("Coverage gap"):value,()=>{values.delete(value);state.filter=[...values].join(",");});
    if(state.source)chip(title,()=>{state.source="";nativeSource.value="";});
    if(state.search)chip(tr("Search: {query}",{query:state.search}),()=>{state.search="";search.value="";});
    if(state.eventSince||state.eventUntil)chip(range==="custom"?tr("Custom period"):tr(ranges.find(([key])=>key===range)?.[1]||"Custom period"),()=>{state.eventSince=state.eventUntil="";custom.hidden=true;});
    if(chips.childElementCount){const clear=button("Clear filters","quiet small");clear.addEventListener("click",()=>{state.filter=state.source=state.search=state.eventSince=state.eventUntil="";search.value="";nativeSource.value="";change();});chips.append(clear);}
    chips.hidden=!chips.childElementCount;
  }
  function leave(){clearTimeout(searchTimer);closeSource();closeInspector();}
  const rowCache=new Map();
  function buildGroup(group,makeRow,key){
    const row=makeRow(group.event),children=[];
    if(!group.related.length)return {key,rows:[row],sync(){}};
    row.classList.add("journal-bundle");
    const toggle=button("","quiet small journal-related");
    toggle.append(icon("chevron"),node("span","",group.related.length===1?tr("Attachment record"):tr("{n} attachment records",{n:group.related.length})));
    row.querySelector(".event-summary > div").append(toggle);
    for(const event of group.related){
      const child=makeRow(event);child.classList.add("journal-related-row");child.id="journal-related-"+event.seq;children.push(child);
    }
    const sync=()=>{const open=expanded.has(group.event.seq);toggle.setAttribute("aria-expanded",String(open));children.forEach(child=>child.hidden=!open);};
    toggle.setAttribute("aria-controls",children.map(child=>child.id).join(" "));
    toggle.addEventListener("click",event=>{event.stopPropagation();expanded.has(group.event.seq)?expanded.delete(group.event.seq):expanded.add(group.event.seq);sync();restoreSelection();});
    return {key,rows:[row,...children],sync};
  }
  function skeleton(){
    const body=$("events-body");if(body.children.length)return;
    const columns=body.closest("table")?.querySelectorAll("thead th").length||5;
    for(let index=0;index<6;index++){
      const row=node("tr","journal-skeleton"),cell=node("td");cell.colSpan=columns;cell.append(node("span"));
      row.setAttribute("aria-hidden","true");row.append(cell);body.append(row);
    }
  }
  function renderRows(events,makeRow){
    // Rows of records already shown stay in place: a refresh adds new rows and removes those that left the window,
    // so focus, an open attachment group and the reading position survive an automatic update.
    const body=$("events-body"),groups=groupEvents(events),present=new Set(groups.map(group=>group.event.seq));
    for(const key of expanded)if(!present.has(key))expanded.delete(key);
    const focused=body.contains(document.activeElement)?document.activeElement:null,wanted=[],used=new Set();
    const shared="|"+(window.TgWitnessPrivacy?.enabled?1:0)+"|"+document.documentElement.lang+"|"+JSON.stringify(state.status?.targets?.map(t=>[t.chat_id,t.title])||[]);
    for(const group of groups){
      const key=JSON.stringify([group.event,group.related,state.eventMatches?.[group.event.seq]??null])+shared;
      let entry=rowCache.get(group.event.seq);
      if(!entry||entry.key!==key){entry=buildGroup(group,makeRow,key);rowCache.set(group.event.seq,entry);}
      used.add(group.event.seq);wanted.push(...entry.rows);entry.sync();
    }
    for(const seq of [...rowCache.keys()])if(!used.has(seq))rowCache.delete(seq);
    const keep=new Set(wanted);for(const child of [...body.children])if(!keep.has(child))child.remove();
    wanted.forEach((child,index)=>{if(body.children[index]!==child)body.insertBefore(child,body.children[index]||null);});
    if(focused&&body.contains(focused)&&document.activeElement!==focused)focused.focus({preventScroll:true});
    restoreSelection();
  }
  const RANKED_REACH=1000;
  function syncCounts(){
    for(const b of types.querySelectorAll("[data-filter]")){const count=state.kindCounts?.[b.dataset.filter||"*"],label=b.querySelector(".filter-count");
      label.textContent=Number.isFinite(count)?count.toLocaleString():"";label.hidden=!Number.isFinite(count);}
  }
  function syncPage(){
    syncCounts();syncIndex();
    shown.textContent=Number.isFinite(state.eventMatched)?tr("{shown} of {total} matching records",{shown:state.events.length,total:state.eventMatched.toLocaleString()}):
      tr("{shown} records in this window",{shown:state.events.length});
    const ranked=state.search&&state.searchMode==="relevance"&&!state.boardSlice&&state.events.length&&(state.eventBefore!==null||state.cursor!==null);
    const first=ranked?(state.eventBefore||0)+1:0;
    range.textContent=ranked?tr("Results {from}–{to}",{from:first.toLocaleString(),to:(first+state.events.length-1).toLocaleString()})
      +(state.eventMatched>RANKED_REACH?" · "+tr("Only the first 1,000 results can be browsed. Narrow the search by chat, type or dates."):""):"";range.hidden=!ranked;
    shown.hidden=!state.events.length&&!Number.isFinite(state.eventMatched);
    older.disabled=pageBusy||state.cursor===null;newer.disabled=pageBusy||state.eventAfter===null;
    latest.disabled=pageBusy;latest.hidden=state.eventBefore===null;
    $("events-body").closest(".table-wrap").setAttribute("aria-busy",String(pageBusy||listBusy));loading.hidden=!listBusy;
  }
  const loading=node("p","journal-loading",tr("Loading records…"));loading.id="journal-loading";loading.role="status";loading.hidden=true;
  const sentinel=node("div","journal-more-sentinel");$("events-body").closest(".table-wrap").before(loading);$("events-body").closest(".table-wrap").append(sentinel);
  const watcher=new IntersectionObserver(entries=>{
    if(!entries.some(entry=>entry.isIntersecting)||state.view!=="observations"||state.cursor===null||listBusy||pageBusy)return;
    context.more().then(added=>{if(added){watcher.unobserve(sentinel);watcher.observe(sentinel);}}).catch(error=>{if(!["AbortError","StaleView"].includes(error.name))context.error(error.message);});
  },{rootMargin:"400px"});watcher.observe(sentinel);
  function setBusy(on){listBusy=on;syncPage();}
  window.addEventListener("tgwitness:lock",leave);
  sync();syncPage();return {sync,syncIndex,leave,renderRows,skeleton,syncPage,setBusy,countKeys:()=>TYPES.map(([key])=>key).join(","),openDetail:openInspector,closeDetail:closeInspector,
    signedRecord:value=>signedRecordPreview(value,{node,tr}),
    canRefresh:()=>!root.contains(document.activeElement)&&!picker.contains(document.activeElement),
    reset(){leave();expanded.clear();rowCache.clear();selectedSeq=null;pageTicket++;pageBusy=false;state.searchIndex=state.searchSnapshot=state.searchUsed=null;state.searchNewer=false;}};
}
