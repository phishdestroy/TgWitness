(() => {
  "use strict";
  let config=null, plan=null, report=null, workspace=null, generation=0;
  let loaded=false,loading=null,providerPending=null,capabilityKey="";
  let providerEpoch=0,editRevision=0,saving=null,reanalysis=null;
  const edits=new Map();
  const requestId=()=>[...crypto.getRandomValues(new Uint8Array(16))].map(b=>b.toString(16).padStart(2,"0")).join("");
  const numberFields={context:"context_chars",output:"output_tokens",timeout:"timeout_seconds",budget:"daily_requests","input-price":"input_per_million","output-price":"output_per_million"};
  const call=(path,body,options={})=>json("analysis/"+path,body,{root:true,...options});
  const scoped=path=>path+(path.includes("?")?"&":"?")+"workspace_id="+encodeURIComponent(workspace);
  function sourceActions(){
    const selected=!!plan&&!!$("ask-sources").querySelector("input:checked"),provider=plan?.provider;
    $("ask-context-export").disabled=!selected||!may("export")||$("ask-context-export").hasAttribute("aria-busy");
    $("ask-generate").disabled=!selected||!(provider?.enabled??config?.enabled)||!!provider?.route_error||$("ask-generate").hasAttribute("aria-busy");
  }
  function resetResults(){generation++;loaded=false;loading=null;plan=null;report=null;sourceActions();window.TgWitnessMedia?.clear();$("ask-consent").checked=false;["ask-preview","ask-answer","ask-report"].forEach(id=>show(id,false));["ask-sources","ask-claims","ask-report-content","ask-reports","ask-transmission"].forEach(id=>$(id).replaceChildren());}
  function clear(){
    resetResults();workspace=null;config=null;providerPending=null;capabilityKey="";providerEpoch++;edits.clear();saving=null;
    $("ai-settings").open=false;$("ai-settings-form").reset();$("ai-settings-form").inert=true;
    $("ai-settings-form").querySelector('button[type="submit"]').disabled=true;$("ai-test").disabled=true;
    for(const id of ["ai-status","ai-key-state","ai-test-result","ask-provider-status","ask-workspace","ask-usage"])$(id).textContent="";
    $("ask-form").reset();$("ask-report-form").reset();$("ask-chats").replaceChildren();$("ask-coverage").replaceChildren();
  }
  function capabilities(status=state.status){return {enabled:!!status?.analysis?.enabled&&!status?.demo,media:!!status?.analysis?.media_available&&!status?.demo};}
  function current(turn){return turn===generation&&workspace===state.profile&&!!state.me;}
  function syncStatus(status=state.status){
    if(workspace!==state.profile){clear();workspace=state.profile;}
    const flags=capabilities(status),key=workspace+":"+flags.enabled+":"+flags.media;
    if(key!==capabilityKey){resetResults();capabilityKey=key;}
    show("ai-settings",!!state.me?.admin&&!status?.demo);show("ask-form",flags.enabled);
    show("analysis-description",flags.enabled);$("analysis-help").closest("p").hidden=!flags.enabled;
    if($("ask-provider-status"))show("ask-provider-status",flags.enabled);
    $("ask-reports").closest("section").hidden=!flags.enabled;
    show("media-analysis-section",flags.media);
    return flags;
  }
  window.addEventListener("tgwitness:lock",clear);
  function providerMode(){if(!config)return;$("ai-endpoint").readOnly=$("ai-provider").value==="ollama";if($("ai-endpoint").readOnly)$("ai-endpoint").value=config.local_endpoint;}
  function providerCurrent(epoch){return epoch===providerEpoch&&workspace===state.profile&&!!state.me;}
  function providerStatus(data){
    const host=data.route_host?(data.route_host.includes(":")?"["+data.route_host+"]":data.route_host):"";
    return (data.enabled?tr("AI enabled"):tr("AI disabled"))+" · "+data.provider+" · "+data.model+" · "+data.endpoint+
      " · "+tr("Workspace route")+": "+data.route+(host?" ("+host+":"+data.route_port+")":"")+
      (data.route_error?" · "+tr(data.route_error):"");
  }
  function providerControls(){
    const editable=!!config&&workspace===state.profile&&!!state.me?.admin&&!state.status?.demo;
    $("ai-settings-form").inert=!editable;
    $("ai-settings-form").querySelector('button[type="submit"]').disabled=!editable||!!providerPending||!!saving;
    $("ai-test").disabled=!editable||!config.enabled||!!providerPending||!!saving;
  }
  function settings(data,submitted=null){
    config=data;
    const values={"ai-enabled":data.enabled,"ai-provider":data.provider,"ai-model":data.model,"ai-endpoint":data.endpoint,
      "ai-key":"","ai-clear-key":false,"ai-currency":data.currency};
    for(const [id,key] of Object.entries(numberFields))values["ai-"+id]=data[key]??"";
    for(const [id,value] of Object.entries(values)){
      const edited=edits.get(id);
      if(edited!==undefined&&(submitted===null||edited>submitted))continue;
      const field=$(id);if(field.type==="checkbox")field.checked=value;else field.value=value??"";
      edits.delete(id);
    }
    $("ai-key-state").textContent=data.has_key?tr("A key is stored. Leave blank to keep it."):tr("No API key stored.");
    $("ai-status").textContent=providerStatus(data);
    if($("ask-provider-status"))$("ask-provider-status").textContent=$("ai-status").textContent;
    providerMode();providerControls();
  }
  $("ai-provider").addEventListener("change",providerMode);
  for(const event of ["input","change"])$("ai-settings-form").addEventListener(event,event=>{
    if(!event.target.matches("input,select"))return;
    edits.set(event.target.id,++editRevision);
    if(event.target.id==="ai-provider")edits.set("ai-endpoint",editRevision);
  });
  $("ai-settings-form").addEventListener("submit",event=>{
    event.preventDefault();
    if(!config||workspace!==state.profile||!state.me?.admin||state.status?.demo||providerPending||saving)return;
    const marker={},epoch=providerEpoch,submitted=editRevision;
    saving=marker;providerControls();
    busy(null,async()=>{
      try{
        const body={enabled:$("ai-enabled").checked,provider:$("ai-provider").value,endpoint:$("ai-endpoint").value,model:$("ai-model").value,clear_key:$("ai-clear-key").checked};
        if($("ai-key").value)body.api_key=$("ai-key").value;
        for(const [id,key] of Object.entries(numberFields))body[key]=$("ai-"+id).value===""?null:Number($("ai-"+id).value);
        body.currency=$("ai-currency").value;
        const data=await call(scoped("provider"),body);if(!providerCurrent(epoch))return;
        settings(data,submitted);resetResults();await refreshStatus();
        if(providerCurrent(epoch))toast(tr("Provider settings saved."));
      }finally{if(saving===marker){saving=null;providerControls();}}
    });
  });
  async function loadProvider(force=false){
    if(config&&!force||saving)return config;
    if(providerPending)return providerPending;
    const epoch=providerEpoch;
    const pending=(async()=>{const data=await call(scoped("provider"));if(!providerCurrent(epoch))return null;settings(data);return data;})();
    providerPending=pending;providerControls();
    try{return await pending;}finally{if(providerPending===pending){providerPending=null;if(providerCurrent(epoch))providerControls();}}
  }
  async function loadSettings(){
    syncStatus();if(!state.me?.admin||state.status?.demo||saving)return;
    const epoch=providerEpoch;
    $("ai-status").textContent=tr("Loading…");
    try{await loadProvider(true);}catch(error){if(providerCurrent(epoch))$("ai-status").textContent=error.message;}
  }
  $("ai-settings").addEventListener("toggle",()=>{if($("ai-settings").open)loadSettings();});
  $("ai-test").addEventListener("click",event=>busy(event.currentTarget,async()=>{if(!config?.enabled)return;const turn=generation;await call(scoped("provider/test"),{});if(current(turn))$("ai-test-result").textContent=tr("Connection checked with synthetic text. No messages were read.");}));
  function citation(ref,label){const button=node("button","text-link",label||"#"+ref.event_seq);button.type="button";button.title=tr("Open journal record #{seq}",{seq:ref.event_seq});button.addEventListener("click",()=>busy(button,()=>openRecord(ref.event_seq)));return button;}
  function coverage(data,target){
    target.replaceChildren(node("p","hint",tr("Only saved observations are available. Periods of confirmed collection are listed under Coverage.")));
    if(!data.workspace_events_visible)target.append(node("p","hint",tr("This access cannot read workspace-wide coverage events.")));
    for(const event of data.events){const line=node("p","hint",event.kind+" · "+fmtFull(event.observed_at)+" ");line.append(citation(event.source));target.append(line);}
  }
  function privacyOptions(references){
    const turn=generation,owner=workspace,refs=references.filter(Boolean);
    const active=()=>current(turn)&&workspace===owner;
    const supported=refs.length&&refs.every(ref=>ref.workspace===owner&&Number.isSafeInteger(ref.chat_id));
    const targets=[...new Map(refs.map(ref=>[ref.chat_id+':'+ref.message_id,ref])).values()];
    return {tr,current:active,reveal:supported?async()=>{
      for(const ref of targets){
        if(!active())throw new Error(tr("The selected sources changed. Review them again."));
        await json("privacy/reveal",{chat_id:ref.chat_id,message_id:ref.message_id??null,
          reason:ref.message_id==null?"display_preference":"message"},{profile:owner});
      }
    }:undefined};
  }
  const privateText=(value,refs=[])=>window.TgWitnessPrivacy.render(value,privacyOptions(refs));
  function transmission(){
    sourceActions();
    if(!plan)return;
    const ids=new Set([...$("ask-sources").querySelectorAll("input:checked")].map(el=>el.value));
    const messages=structuredClone(plan.transmission),data=JSON.parse(messages[1].content);data.observations=data.observations.filter(s=>ids.has(s.id));messages[1].content=JSON.stringify(data,null,2);
    $("ask-transmission").replaceChildren(window.TgWitnessPrivacy.renderRecord(messages,
      privacyOptions(plan.sources.filter(source=>ids.has(source.id)).map(source=>source.source))));
    $("ask-consent").checked=false;
    $("ask-transmission-privacy")?.remove();
    const hint=node("p","hint",tr("Display masking does not change the original text sent to the model after approval."));
    hint.id="ask-transmission-privacy";$("ask-transmission").before(hint);
  }
  function sources(data){
    const provider=data.provider;
    if(provider&&$("ask-provider-status"))$("ask-provider-status").textContent=providerStatus(provider);
    const box=$("ask-sources");box.replaceChildren();
    if(data.not_found)box.append(viewState("empty",tr("Not found in the available archive"),tr("Try a different phrase, chat or observation period.")));
    if(data.retrieval)box.append(node("p","hint",tr(data.retrieval==="ranked"?"Sources: best matches from the full-text index, word forms included.":"Sources: newest matching records, exact text.")));
    for(const source of data.sources){
      const row=node("article","analysis-source"),label=node("label","check-label"),check=node("input");check.type="checkbox";check.value=source.id;check.checked=true;
      const quote=node("blockquote");quote.append(privateText(source.text||tr("Metadata-only observation"),[source.source]));
      label.append(check,node("span","",source.id+" · "+source.kind+" · "+fmtFull(source.observed_at)));row.append(label,quote);
      const links=node("div","route-actions");links.append(citation(source.source,tr("Compare with source")));
      const context=node("button","quiet",tr("Open chat context")),contextBox=node("div");context.type="button";context.addEventListener("click",()=>busy(context,async()=>{const turn=generation,result=await call("context",{tool:"get_message_context",workspace,chat_id:source.source.chat_id,message_id:source.source.message_id});if(!current(turn)||!contextBox.isConnected)return;contextBox.replaceChildren();for(const item of result.items){const p=node("div");p.append(privateText(item.kind+" · "+item.text,[item.source]),citation(item.source));contextBox.append(p);}if(result.next_before)contextBox.append(node("p","hint",tr("The context is bounded. Open the source for more detail.")));}));links.append(context);row.append(links,contextBox);
      if(source.text_truncated)row.append(node("small","hint",tr("Excerpt shortened. Open the source to read the saved text.")));
      check.addEventListener("change",transmission);box.append(row);
    }
    if(data.partial)box.append(node("p","notice",tr("The result is bounded. Narrow the search to inspect additional sources.")));
    coverage(data.coverage,$("ask-coverage"));show("ask-preview",true);transmission();
  }
  $("ask-form").addEventListener("submit",event=>{event.preventDefault();busy(event.submitter,async()=>{
    if(!capabilities().enabled)return;
    const turn=++generation;show("ask-answer",false);plan=null;sourceActions();$("ask-consent").checked=false;
    $("ask-coverage").replaceChildren();$("ask-transmission").replaceChildren();$("ask-transmission-privacy")?.remove();
    $("ask-sources").replaceChildren(viewState("loading",tr("Loading…")));show("ask-preview",true);
    const chats=[...$("ask-chats").querySelectorAll("input:checked")].map(el=>Number(el.value));
    const body={workspace,chats,since:new Date($("ask-since").value).toISOString(),until:new Date($("ask-until").value).toISOString(),question:$("ask-question").value,query:$("ask-query").value,message_id:$("ask-message").value?Number($("ask-message").value):null};
    try{const result=await call("preview",body);if(turn!==generation)return;plan=result;sources(result);}
    catch(error){if(turn===generation)$("ask-sources").replaceChildren(viewState("error",tr("Could not load data"),error.message));throw error;}
  });});
  $("ask-context-export").addEventListener("click",event=>busy(event.currentTarget,async()=>{
    if(!plan||!may("export"))return;
    const source_ids=[...$("ask-sources").querySelectorAll("input:checked")].map(el=>el.value);
    if(!source_ids.length)throw new Error(tr("Select at least one source."));
    await download("analysis/context-export","tgwitness-research-context.zip",false,true,{plan_id:plan.plan_id,source_ids},undefined,{confirmWorkspace:false});
  }).finally(sourceActions));
  function category(value){return {model_inference:tr("Model inference"),contradictory_evidence:tr("Contradictory evidence"),insufficient_evidence:tr("Insufficient evidence"),analyst_conclusion:tr("Analyst conclusion"),observed_fact:tr("Observed fact")}[value]||value;}
  const reviews={unreviewed:()=>tr("Not reviewed"),in_review:()=>tr("In review"),accepted:()=>tr("Accepted"),disputed:()=>tr("Disputed")};
  function claims(items,box){
    box.replaceChildren();
    if(!items.length)box.append(viewState("empty",tr("Not found in the available archive"),tr("The selected sources do not support an answer.")));
    for(const item of items){const row=node("article","analysis-source");row.append(node("small","hint",category(item.category)),privateText(item.text,item.citations.map(ref=>ref.source)));for(const ref of item.citations){const quote=node("blockquote");quote.append(privateText(ref.quote,[ref.source]));row.append(quote,citation(ref.source,ref.id+" · #"+ref.source.event_seq));}box.append(row);}
  }
  $("ask-generate").addEventListener("click",event=>busy(event.currentTarget,async()=>{
    if(!plan||!capabilities().enabled)return;if(!$("ask-consent").checked)throw new Error(tr("Review and approve the selected data first."));
    const turn=generation,result=await call("generate",{plan_id:plan.plan_id,source_ids:[...$("ask-sources").querySelectorAll("input:checked")].map(el=>el.value),consent:true});
    if(turn!==generation)return;claims(result.claims,$("ask-claims"));show("ask-answer",true);$("ask-generate").dataset.complete="true";
    const meta=result.generation,usage=[];if(meta.tokens.input_tokens!==undefined)usage.push(tr("Input tokens: {n}",{n:meta.tokens.input_tokens}));if(meta.tokens.output_tokens!==undefined)usage.push(tr("Output tokens: {n}",{n:meta.tokens.output_tokens}));if(meta.cost)usage.push(meta.cost.amount.toFixed(4)+" "+meta.cost.currency);
    $("ask-usage").textContent=meta.provider+" · "+meta.model+" · "+usage.join(" · ");
  }).finally(sourceActions));
  function integrityReason(detail){const text=String(detail||""),found=/^This report failed its integrity check: (.+?)\.?$/.exec(text);return found?tr(found[1]):tr(text);}
  function integrityFailed(error){return error?.status===403&&/integrity check/.test(error.detail||"");}
  function failedReport(detail){
    report=null;show("ask-report",true);$("ask-report-form").hidden=true;$("report-reanalyze").closest(".route-actions").hidden=true;$("report-comparison").replaceChildren();
    const failure=viewState("error",tr("This report failed its integrity check"),integrityReason(detail));failure.dataset.integrity="failed";$("ask-report-content").replaceChildren(failure);
  }
  async function verification(data,target,summary){
    const turn=generation;let result;
    try{result=await call(scoped("reports/"+data.id+"/verification"));}
    catch(error){if(!current(turn)||report!==data)return;if(integrityFailed(error)){failedReport(error.detail);return;}
      target.dataset.integrity="error";target.replaceChildren(node("h3","",tr("Integrity check")),viewState("error",tr("Could not load data"),error.message));return;}
    if(!current(turn)||report!==data)return;
    const revisions=result.revisions,lines=[
      result.context==="signed"?tr("Context manifest: signed, and the saved sources match it"):result.context==="absent"?tr("Context manifest: none, the report was saved before context manifests"):tr("Context manifest: not signed"),
      result.answer==="signed"?tr("Model answer: sealed with the workspace key"):tr("Model answer: not signed, the report was saved before analysis seals"),
      !revisions.entries?tr("Analyst revisions: none"):revisions.unsealed_before===null?tr("Analyst revisions: {n}, not signed",{n:revisions.entries}):tr("Analyst revisions: {sealed} sealed, {earlier} written before revision seals",{sealed:revisions.sealed,earlier:revisions.unsealed_before}),
      result.request==="recomputed from the saved context"?tr("Request sent to the model: recomputed from the saved context"):tr("Request sent to the model: not recomputed")];
    if(result.reanalysis?.deleted_at)lines.push(tr("Version {n}, a re-analysis of report {id}: that report was deleted on {date}",{n:data.version||1,id:result.reanalysis.previous.slice(0,12),date:fmtFull(result.reanalysis.deleted_at)})+" · "+(result.reanalysis.recorded_seal?tr("this version names the seal recorded for it"):tr("no recorded seal to compare")));
    else if(result.reanalysis)lines.push(result.reanalysis.checked?tr("Version {n}, a re-analysis of report {id}: repeats its saved context",{n:data.version||1,id:result.reanalysis.previous.slice(0,12)}):tr("Version {n}, a re-analysis of report {id}: the earlier report could not be checked",{n:data.version||1,id:result.reanalysis.previous.slice(0,12)}));
    const list=node("ul");for(const line of lines)list.append(node("li","",line));
    target.dataset.integrity=result.answer==="signed"?"sealed":"unsealed";target.replaceChildren(node("h3","",tr("Integrity check")),list,node("p","hint",tr(result.meaning)));
    const findings=summary.querySelectorAll("article");
    result.claims.forEach((claim,index)=>{if(!findings[index])return;const note=node("p","hint",tr("Quotations: each found in the saved record it cites")+" · "+tr("Conclusion: {kind}, not verified",{kind:category(claim.category)}));note.dataset.integrity="finding";findings[index].append(note);});
  }
  function reportAction(row,label,action,ask){
    const button=node("button","quiet",label);button.type="button";button.dataset.reportAction=action;
    button.addEventListener("click",()=>busy(button,async()=>{
      if(ask&&!(await askConfirm(ask,{confirmText:label,danger:action==="delete"})))return;
      const turn=generation;
      await call(scoped("reports/"+row.id+(action==="delete"?"":"/"+action)),action==="delete"?undefined:{},action==="delete"?{method:"DELETE"}:{});
      if(!current(turn))return;
      if(report?.id===row.id&&action!=="restore"){report=null;show("ask-report",false);}
      await reports();
    }));
    return button;
  }
  async function reports(){if(!capabilities().enabled)return;const turn=generation,data=await call(scoped("reports"));if(!current(turn))return;const box=$("ask-reports");box.replaceChildren();
    const limit=data.limit??100,used=data.active??data.reports.length,count=node("p",used>=limit?"notice":"hint",tr("Reports: {n} of {limit}",{n:used,limit})+(used>=limit?" · "+tr("Archive or delete reports you no longer need to save new ones."):""));count.dataset.reportCount=String(used);box.append(count);
    const removal=tr("Delete this AI report? Its saved file is removed. Later versions that repeat it stay and name it as deleted. Journal records are not changed.");
    for(const row of data.reports){const item=node("div","analysis-report-row"),button=node("button","text-link",row.title+" · "+fmtFull(row.created_at));button.type="button";button.addEventListener("click",()=>busy(button,async()=>{const turn=generation;let data;try{data=await call(scoped("reports/"+row.id));}catch(error){if(integrityFailed(error)&&current(turn)){failedReport(error.detail);return;}throw error;}if(current(turn))renderReport(data);}));item.append(button);if(row.integrity==="failed"){const mark=node("p","notice error",tr("Integrity check failed")+": "+integrityReason(row.error));mark.dataset.integrity="failed";item.append(mark);}
      const actions=node("div","route-actions");actions.append(reportAction(row,tr("Archive"),"archive"),reportAction(row,tr("Delete"),"delete",removal));item.append(actions);box.append(item);}
    if(data.archived?.length){const details=node("details","analysis-archived");details.append(node("summary","",tr("Archived reports: {n}",{n:data.archived.length})));
      for(const row of data.archived){const item=node("div","analysis-report-row"),actions=node("div","route-actions");item.append(node("p","",row.title+" · "+fmtFull(row.created_at)));actions.append(reportAction(row,tr("Restore"),"restore"),reportAction(row,tr("Delete"),"delete",removal));item.append(actions);details.append(item);}
      box.append(details);}
    if(!data.reports.length&&!data.archived?.length)box.append(viewState("empty",tr("No analytical reports"),tr("Save a reviewed answer to create a separate report.")));}
  function renderReport(data){
    report=data;show("ask-report",true);const box=$("ask-report-content");box.replaceChildren();$("ask-report-form").hidden=false;$("report-reanalyze").closest(".route-actions").hidden=false;
    const summary=node("div");claims(data.model_summary,summary);
    const integrity=node("section","analysis-integrity");integrity.dataset.integrity="loading";integrity.append(node("h3","",tr("Integrity check")),viewState("loading",tr("Loading…")));
    box.append(integrity,node("h3","",tr("Model inference")),summary);verification(data,integrity,summary);
    const history=node("details");history.append(node("summary","",tr("Observed facts · chronology")));for(const event of data.chronology){const row=node("div");row.append(privateText(fmtFull(event.observed_at)+" · "+event.kind+" · "+event.quote,[event.source]),citation(event.source));history.append(row);}box.append(history);
    const entities=node("details");entities.append(node("summary","",tr("Observed links and entities")));for(const entry of data.entities){const row=node("div");row.append(privateText(entry.value,[entry.source]),citation(entry.source));entities.append(row);}box.append(entities);
    const gaps=node("div");coverage(data.coverage,gaps);box.append(gaps);
    box.append(node("p","hint",data.template+" · "+data.generation.provider+" · "+data.generation.model+" · "+fmtFull(data.generation.at)));
    const manifest=data.manifest;box.append(node("p","hint",tr("Version {n}",{n:data.version||1})+" · "+(reviews[data.review?.state||"unreviewed"]||reviews.unreviewed)()+(manifest?" · "+tr("Context: {n} saved sources, prompt {digest}",{n:manifest.sources.length,digest:manifest.context.prompt_sha256.slice(0,12)}):"")));
    for(const revision of data.analyst_revisions){box.append(node("h3","",tr("Analyst note")+" · "+fmtFull(revision.at)),node("p","",revision.revised_summary),node("p","",revision.analyst_note));
      for(const item of revision.conclusions||[]){const row=node("article","analysis-source");row.append(node("small","hint",category(item.category)+(item.sources.length?" · "+item.sources.map(ref=>ref.id).join(", "):"")),node("p","",item.text));box.append(row);}}
    $("report-compare").hidden=!data.previous;$("report-comparison").replaceChildren();$("report-conclusion").value="";$("report-conclusion-sources").value="";$("report-review").value="";
    const latest=data.analyst_revisions.at(-1);$("report-title").value=data.title;$("report-summary").value=latest?.revised_summary||"";$("report-note").value=latest?.analyst_note||"";$("report-download").hidden=!may("export");
  }
  $("ask-save-report").addEventListener("click",event=>busy(event.currentTarget,async()=>{if(plan&&capabilities().enabled){const turn=generation,data=await call("reports",{plan_id:plan.plan_id,workspace});if(current(turn)){renderReport(data);await reports();}}}));
  $("ask-refresh-reports").addEventListener("click",event=>busy(event.currentTarget,reports));
  $("ask-report-form").addEventListener("submit",event=>{event.preventDefault();busy(event.submitter,async()=>{if(report&&capabilities().enabled){const turn=generation,data=await call(scoped("reports/"+report.id),{title:$("report-title").value,revised_summary:$("report-summary").value,analyst_note:$("report-note").value,expected_revision:report.analyst_revisions.length,review_state:$("report-review").value||null,conclusions:$("report-conclusion").value.trim()?[{category:$("report-conclusion-kind").value,text:$("report-conclusion").value.trim(),source_ids:$("report-conclusion-sources").value.split(/[\s,]+/).filter(Boolean)}]:[]},{method:"PATCH"});if(current(turn)){renderReport(data);await reports();}}});});
  $("report-reanalyze").addEventListener("click",event=>busy(event.currentTarget,async()=>{
    if(!report||!capabilities().enabled)return;
    const turn=generation,source=report,provider=await call(scoped("provider"));if(!current(turn)||report!==source)return;
    const target=tr("Model: {model} · {provider} · route: {route}",{model:provider.model,provider:provider.provider,route:provider.route});
    if(!(await askConfirm(tr("The saved sources of this report are sent to the configured model again. This report stays unchanged; the answer is saved as a new version.")+"\n\n"+target,{confirmText:tr("Analyze the saved context again")})))return;
    if(reanalysis?.report!==source.id||reanalysis.revision!==provider.settings_revision)reanalysis={report:source.id,revision:provider.settings_revision,id:requestId()};
    const data=await call(scoped("reports/"+source.id+"/reanalyze"),{consent:true,settings_revision:provider.settings_revision,request_id:reanalysis.id});
    reanalysis=null;if(current(turn)){renderReport(data);await reports();}
  }));
  $("report-compare").addEventListener("click",event=>busy(event.currentTarget,async()=>{
    if(!report?.previous)return;const turn=generation,data=await call(scoped("reports/"+report.id+"/compare/"+report.previous));if(!current(turn))return;
    const box=$("report-comparison");box.replaceChildren(node("p","hint",tr("Same findings: {a} · only in this version: {b} · only in the previous version: {c} · same sources, worded differently: {d}",{a:data.same_text.length,b:data.only_first.length,c:data.only_second.length,d:data.same_sources_reworded.length})),node("p","hint",(data.same_context?tr("Both versions used the same saved context."):tr("The versions used different saved context."))+" "+tr(data.note)));
    for(const [title,items] of [[tr("Only in this version"),data.only_first],[tr("Only in the previous version"),data.only_second]]){if(!items.length)continue;const details=node("details");details.append(node("summary","",title+" · "+items.length));const list=node("div");claims(items,list);details.append(list);box.append(details);}
  }));
  $("report-download").addEventListener("click",event=>busy(event.currentTarget,async()=>{
    if(report)await download("analysis/"+scoped("reports/"+report.id+"/download"),"tgwitness-analysis.json",false,true);
  }));
  async function load(){
    const flags=syncStatus();if(!flags.enabled&&!flags.media||loaded)return;if(loading)return loading;
    const turn=generation;
    const pending=(async()=>{
      if(flags.enabled){
        $("ask-workspace").textContent=tr("Workspace")+": "+(state.profiles.find(p=>p.id===workspace)?.label||workspace);
        $("ask-form").querySelector('button[type="submit"]').disabled=false;
        const date=value=>{const d=new Date(value);return new Date(d.getTime()-d.getTimezoneOffset()*60000).toISOString().slice(0,16);};$("ask-since").value=date(Date.now()-86400000);$("ask-until").value=date(Date.now()+60000);
        const [,data]=await Promise.all([loadProvider(),json("chats")]);if(!current(turn))return;
        const box=$("ask-chats");box.replaceChildren();for(const chat of data.chats){const label=node("label","check-label"),input=node("input");input.type="checkbox";input.value=chat.chat_id;input.checked=chat.chat_id===state.chat;label.append(input,node("span","",chat.title||String(chat.chat_id)));box.append(label);}await reports();
      }
      if(current(turn)&&flags.media)await window.TgWitnessMedia?.load();
      if(current(turn))loaded=true;
    })();
    loading=pending;
    try{await pending;}catch(error){if(current(turn)){$("ai-status").textContent=error.message;loaded=false;}}
    finally{if(loading===pending)loading=null;}
  }
  async function focusChat(id){
    if(!syncStatus().enabled||state.view!=='analysis')return false;
    const turn=generation;await load();
    if(!current(turn)||!loaded||state.view!=='analysis'||!capabilities().enabled)return false;
    const choices=[...$("ask-chats").querySelectorAll('input[type="checkbox"]')];
    if(!choices.some(input=>input.value===String(id)))return false;
    for(const input of choices)input.checked=input.value===String(id);
    $("ask-question").focus({preventScroll:true});return true;
  }
  window.TgWitnessAnalysis={clear,syncStatus,loadSettings,load,focusChat};
})();
