(() => {
  "use strict";
  // One list of the long-running work of every workspace this access opens. Each control calls the route of the
  // subsystem that runs the work; only the controls that subsystem supports are offered.
  let loading=false;
  const actions={pause:()=>tr("Pause"),resume:()=>tr("Resume"),cancel:()=>tr("Cancel"),finish:()=>tr("Finish with what is saved"),remove:()=>tr("Remove")};
  const statuses={running:()=>tr("Running"),waiting:()=>tr("Waiting"),preparing:()=>tr("Preparing"),packaging:()=>tr("Packaging"),paused:()=>tr("Paused"),pausing:()=>tr("Pausing"),cancelling:()=>tr("Cancelling"),queued:()=>tr("Queued"),failed:()=>tr("Failed"),unknown:()=>tr("State unavailable")};
  const titles={"Account export":()=>tr("Account export"),"Chat export":()=>tr("Chat export"),"Export with several accounts":()=>tr("Export with several accounts"),"History acquisition":()=>tr("History acquisition"),"History forwarding":()=>tr("History forwarding"),"Media downloads":()=>tr("Media downloads"),"AI analysis":()=>tr("AI analysis"),"Journal verification":()=>tr("Journal verification")};
  const shown=item=>item.active||["paused","waiting","failed","unknown"].includes(item.status);
  function workspaceLabel(id){return state.profiles?.find(profile=>profile.id===id)?.label||id;}
  function progress(item){
    const {done,total,fraction}=item.progress,parts=[];
    if(Number.isInteger(done)&&Number.isInteger(total))parts.push(tr("{done} of {total}",{done:done.toLocaleString(),total:total.toLocaleString()})+(fraction!==null?" · "+Math.floor(fraction*100)+"%":""));
    else if(Number.isInteger(total))parts.push(tr("{n} waiting",{n:total.toLocaleString()}));
    else if(Number.isInteger(done))parts.push(tr("{n} done",{n:done.toLocaleString()}));
    if(Number.isInteger(item.processed_bytes)&&item.processed_bytes>0)parts.push((item.processed_bytes/1048576).toFixed(1)+" MB");
    if(item.retry?.until)parts.push(tr("Next attempt {time}",{time:fmtFull(item.retry.until)}));
    if(item.active&&!item.recoverable)parts.push(tr("Ends if the panel restarts"));
    return parts.join(" · ");
  }
  async function act(item,action,button){
    const final=action.name==="remove"||action.name==="cancel"&&!item.recoverable||item.type==="media_downloads";
    if(final&&!(await askConfirm(action.name==="remove"?tr("Remove this saved export and its files?"):tr("Stop this work? It cannot be continued later."),{confirmText:actions[action.name]?.()||action.name})))return;
    await api(action.path,action.method==="DELETE"?undefined:action.body||{},{profile:item.workspace,method:action.method,allowStale:true});
    toast(tr("Done."));await refresh();
  }
  function render(data){
    const items=data.operations.filter(shown),menu=$("operations-menu"),list=$("operations-list");
    menu.hidden=!items.length;$("operations-count").textContent=String(data.active);
    if(menu.open&&menu.contains(document.activeElement))return;
    list.replaceChildren();
    for(const item of items){
      const row=node("div","target-row"),info=node("div"),controls=node("div","route-actions");
      info.append(node("h3","",(titles[item.title]?.()||item.title)+" · "+workspaceLabel(item.workspace)),
        node("p","hint",(statuses[item.status]?.()||item.status)+(progress(item)?" · "+progress(item):"")));
      if(item.error)info.append(node("p","hint",tr(item.error)));
      for(const action of item.actions){if(action.name==="remove")continue;const button=node("button","secondary small",actions[action.name]?.()||action.name);button.type="button";
        button.addEventListener("click",()=>busy(button,()=>act(item,action,button)));controls.append(button);}
      row.append(info,controls);list.append(row);
    }
  }
  async function refresh(){
    if(!state.token||loading||$("workspace").hidden)return;loading=true;
    try{render(await json("operations",undefined,{root:true,allowStale:true}));}catch{}finally{loading=false;}
  }
  setInterval(()=>{if(!document.hidden)refresh();},5000);
  window.addEventListener("tgwitness:lock",()=>{$("operations-menu").hidden=true;$("operations-list").replaceChildren();});
  window.TgWitnessOperations={refresh};
})();
