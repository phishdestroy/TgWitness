const paths={"system-map":"system-map",board:"board",topology:"topology",swarm:"swarm",settings:"settings","first-run":"first-run",start:"start",chats:"chats","secret-chats":"secret-chats",observations:"journal",sources:"sources",parameters:"parameters",accounts:"accounts",group:"groups",
  access:"access","system-log":"system-log",integrations:"integrations",evidence:"exports",witness:"extras",connection:"account",analysis:"analysis",sealed:"sealed"};
const views=Object.fromEntries(Object.entries(paths).map(([view,path])=>[path,view]));
Object.assign(views,{home:'start','case-board':'board','pseudo-secret':'secret-chats','network-topology':'topology'});
const legacy={start:"start",account:"connection",connection:"connection",journal:"observations",observations:"observations",
  exports:"evidence",evidence:"evidence",extras:"witness",witness:"witness",sealed:"sealed",chats:"chats",
  sources:"sources",parameters:"parameters",accounts:"accounts",access:"access","system-log":"system-log",integrations:"integrations",analysis:"analysis"};
const aliases={"network-topology":"topology",fleet:"swarm","swarm-dashboard":"swarm","case-board":"board",home:"start",dashboard:"start",overview:"start",map:"system-map",logs:"system-log",log:"system-log"};
const cards=new Set(["alerts","evidence","cloud","bot","github","storage","links","domains","capture"]);
const hubSections=new Set(["appearance","level","goal","connection","telegram","chats","collection","protection","activity","notifications","group"]);
const firstRunStep=value=>/^[1-5]$/.test(value||"")?(value==="1"?1:Number(value)+2):null;
const workspacePattern=/^(?:default|[a-f0-9]{32})$/;
const groupPattern=/^[a-f0-9]{32}$/;
const integer=value=>/^-?\d+$/.test(value||"")&&Number.isSafeInteger(Number(value))&&Number(value)!==0?Number(value):null;
const cardPattern=/^[a-f0-9]{32}$/;

export function parseRoute(value,{workspace="default",staticDemo=false}={}){
  const url=value instanceof URL?value:new URL(value,location.href),query=url.searchParams;
  let path=query.get("route")||(staticDemo?"/":url.pathname),fragment=url.hash.slice(1);
  try{fragment=decodeURIComponent(fragment);}catch{fragment="";}
  if(fragment.startsWith("/"))path=fragment;
  const oldView=legacy[fragment];
  if(oldView)path="/"+paths[oldView];
  const parts=path.replace(/^\/+|\/+$/g,"").split("/").filter(Boolean);
  if(parts.length===1&&Object.hasOwn(aliases,parts[0]))parts[0]=aliases[parts[0]];
  const explicit=!!query.get("route")||!!oldView||parts.length>0&&parts[0]!=="index.html"||query.has("event");
  const unknown=parts.length>0&&parts[0]!=="index.html"&&!Object.hasOwn(views,parts[0])&&!query.has("event");
  const route={view:views[parts[0]]||null,workspace:query.get("ws")||query.get("workspace")||workspace,
    chatId:null,seq:null,kind:query.get("kind")||"",source:query.get("source")||"",q:query.get("q")||"",
    chatFilter:query.get('filter')||'',chatSort:query.get('sort')||'activity',chatKind:query.get('type')||'',chatQuery:query.get('q')||'',find:query.get('find')||'',
    show:['deleted','edited','media','missing'].includes(query.get('show'))?query.get('show'):'',author:integer(query.get('author')),
    since:query.get("since")||"",until:query.get("until")||"",system:query.get("system")==="1",slice:query.get('slice')||null,added:query.get('added')==='1',
    before:query.has("before")?integer(query.get("before")):null,extra:null,section:null,step:null,group:null,hub:null,tab:query.get('tab')||null,explicit,
    message:query.has('message')?integer(query.get('message')):null,revision:query.has('revision')?integer(query.get('revision')):null,
    card:query.has('card')?(cardPattern.test(query.get('card'))?query.get('card'):undefined):null};
  if(route.card===undefined||query.has('message')&&(route.message===null||route.message<=0)||query.has('revision')&&(route.revision===null||route.revision<=0))route.error="Record is unavailable to this access.";
  const tabs={sources:['scope','chats','recording'],evidence:['downloads','settings','account']};
  if(route.tab&&!tabs[route.view]?.includes(route.tab))route.error="Record is unavailable to this access.";
  if(!workspacePattern.test(route.workspace))route.error="Unknown workspace.";
  if(parts[0]==="chats"&&parts.length>1){route.chatId=integer(parts[1]);if(route.chatId===null||parts.length>2)route.error="Record is unavailable to this access.";}
  if(parts[0]==="journal"&&parts.length>1){
    route.seq=parts[1]==="event"&&parts.length===3?integer(parts[2]):null;
    if(route.seq===null||route.seq<=0)route.error="Record is unavailable to this access.";
  }
  // The earlier goal form is now the goal in Settings; old links lead there.
  if(parts[0]==="extras"&&parts[1]==="setup"){parts.splice(0,2,"settings","goal");route.view="settings";}
  if(parts[0]==="extras"&&parts.length>1){route.extra=parts[1];if(!cards.has(route.extra)||parts.length>2)route.error="Record is unavailable to this access.";}
  if(parts[0]==="first-run"&&parts.length>1){route.step=firstRunStep(parts[1]);if(route.step===null||parts.length>2)route.error="Record is unavailable to this access.";}
  if(parts[0]==="settings"&&parts.length>1){route.hub=hubSections.has(parts[1])&&parts.length===2?parts[1]:null;if(!route.hub)route.error="Record is unavailable to this access.";}
  if(parts[0]==="groups"){route.group=groupPattern.test(parts[1]||"")&&parts.length===2?parts[1]:null;if(!route.group)route.error="Record is unavailable to this access.";}
  if(parts.length>1&&!unknown&&!["chats","journal","extras","first-run","groups","settings"].includes(parts[0]))route.error="Record is unavailable to this access.";
  if(query.has("event")){
    route.seq=integer(query.get("event"));route.view="observations";
    if(route.seq===null||route.seq<=0)route.error="Record is unavailable to this access.";
  }
  if(route.view==="parameters"&&!oldView&&fragment&&!fragment.startsWith("/"))route.section=fragment.replace(/^parameters-group-/,"");
  if(explicit&&!route.view){
    if(unknown&&!route.error){route.view="start";route.missing="/"+parts.join("/");}
    else route.error="Record is unavailable to this access.";
  }
  if(route.source&&integer(route.source)===null)route.error="Record is unavailable to this access.";
  if(query.has("before")&&(route.before===null||route.before<=0))route.error="Record is unavailable to this access.";
  return route;
}

export function routeURL(route,{base=location.href,staticDemo=false}={}){
  const current=new URL(base),url=new URL(base),query=new URLSearchParams();
  let path="/"+(paths[route.view]||"chats");
  if(route.view==="chats"&&route.chatId!==null&&route.chatId!==undefined)path+="/"+route.chatId;
  if(route.view==="observations"&&route.seq)path+="/event/"+route.seq;
  if(route.view==="witness"&&route.extra)path+="/"+encodeURIComponent(route.extra);
  if(route.view==="first-run"&&route.step)path+="/"+(route.step<4?1:route.step-2);
  if(route.view==="group"&&route.group)path+="/"+route.group;
  if(route.view==="settings"&&route.hub&&hubSections.has(route.hub))path+="/"+route.hub;
  if(staticDemo)query.set("route",path);else url.pathname=path;
  query.set("ws",route.workspace||"default");
  if(['sources','evidence'].includes(route.view)&&route.tab)query.set('tab',route.tab);
  if(current.searchParams.has("lang"))query.set("lang",current.searchParams.get("lang"));
  if(route.view==='chats')for(const [key,value] of [['filter',route.chatFilter],['sort',route.chatSort==='activity'?'':route.chatSort],['type',route.chatKind],['q',route.chatQuery]])if(value)query.set(key,value);
  if(route.view==='chats'&&route.chatId!==null&&route.chatId!==undefined&&route.find)query.set('find',route.find);
  if(route.view==='chats'&&route.chatId!==null&&route.chatId!==undefined&&route.show)query.set('show',route.show);
  if(route.view==='chats'&&route.chatId!==null&&route.chatId!==undefined&&route.author!==null&&route.author!==undefined)query.set('author',String(route.author));
  if(route.view==='chats'&&route.chatId!==null&&route.chatId!==undefined&&route.message)query.set('message',String(route.message));
  if(route.view==='chats'&&route.chatId!==null&&route.chatId!==undefined&&route.message&&route.revision)query.set('revision',String(route.revision));
  if(route.view==='board'&&route.card)query.set('card',route.card);
  if(route.view==="observations")for(const key of ["kind","source","q","since","until"])if(route[key])query.set(key,route[key]);
  if(route.view==="observations"&&route.system)query.set("system","1");
  if(route.view==='observations'&&route.slice){query.set('slice',route.slice);if(route.added)query.set('added','1');}
  if(route.view==="observations"&&route.before)query.set("before",route.before);
  url.search=query.toString();url.hash=route.view==="parameters"&&route.section?encodeURIComponent(route.section):"";
  return url;
}

export function createRouter(context){
  const staticDemo=!!window.TGW_ONLINE_DEMO||/\/demo(?:\/index\.html|\/)?$/.test(location.pathname);
  let generation=0,lastReplay=null,started=false;
  const parse=()=>parseRoute(location.href,{workspace:'default',staticDemo});
  const href=patch=>routeURL({...context.snapshot(),...patch},{staticDemo}).href;
  const emit=(route,reason)=>window.dispatchEvent(new CustomEvent("tgwitness:route",{detail:{view:route.view,workspace:route.workspace,route,reason}}));
  function record(patch={},options={}){
    if(!context.ready())return;
    generation++;lastReplay=null;
    const route={...context.snapshot(),...patch},url=routeURL(route,{staticDemo});
    const method=options.replace||url.href===location.href||history.state?.investigation?"replaceState":"pushState";
    // The page being left keeps its reading position, so Back returns to the same place.
    if(method==="pushState"&&history.state?.tgwitness)history.replaceState({tgwitness:{...history.state.tgwitness,scroll:options.scroll||context.scroll?.()}},"",location.href);
    history[method]({tgwitness:{route}},"",url);
    lastReplay=location.href;
    emit(route,options.replace?"replace":"navigate");
  }
  async function replay(reason="history"){
    if(!context.ready())return;
    const expected=++generation,route=parse(),valid=()=>expected===generation&&context.ready();
    const scroll=history.state?.tgwitness?.scroll||null;
    lastReplay=location.href;
    if(route.error){context.error(route.error);if(reason==="initial")record({}, {replace:true});return;}
    if(!route.view){record({}, {replace:true});return;}
    try{
      await context.apply(route,valid);
      if(!valid())return;
      const final={...context.snapshot(),...route,view:context.snapshot().view};
      delete final.missing;
      history.replaceState({tgwitness:{route:final,scroll}},"",routeURL(final,{staticDemo}));
      lastReplay=location.href;
      if(scroll)context.restoreScroll?.(scroll);
      emit(final,reason);
      if(route.missing)context.notice?.(route.missing);
    }catch(error){if(valid()&&error.name!=="StaleView")context.error(error.message);}
  }
  const onHistory=()=>{if(lastReplay!==location.href)void replay();};
  window.addEventListener("popstate",onHistory);window.addEventListener("hashchange",onHistory);
  return {
    record,href,parse,
    async start(){started=true;if(parse().explicit)await replay("initial");else record({}, {replace:true});},
    get started(){return started;},
    invalidate(){generation++;lastReplay=null;},
    destroy(){generation++;window.removeEventListener("popstate",onHistory);window.removeEventListener("hashchange",onHistory);},
  };
}
