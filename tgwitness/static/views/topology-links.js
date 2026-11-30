// Investigation layer of the network topology page: entities of a case and how they relate. Analysts' links carry
// their grounds and cited records; observed relations come from the journal, extracted ones from message text.
const SVGNS='http://www.w3.org/2000/svg';
const KINDS=['account','chat','message','url','domain','media','annotation','finding'];

export function createTopologyLinks({root,json,tr,toast}){
  const t=value=>tr(value);
  const box=document.createElement('section');box.className='tp-links';
  box.innerHTML=`<header class="tp-links-head"><h2>${t('Investigation links')}</h2>
      <p class="hint">${t('Links analysts recorded, relations observed in the cited messages and links extracted from their text. Choose an edge to see its grounds.')}</p></header>
    <div class="tp-links-filters">
      <label>${t('Case')}<select data-links="case"><option value="">${t('All cases')}</option></select></label>
      <label>${t('Relation')}<select data-links="relation"><option value="">${t('All relations')}</option></select></label>
      <fieldset><legend>${t('Origin')}</legend>
        <label class="check-label"><input type="checkbox" data-origin="observed" checked> ${t('Observed')}</label>
        <label class="check-label"><input type="checkbox" data-origin="extracted" checked> ${t('Extracted automatically')}</label>
        <label class="check-label"><input type="checkbox" data-origin="hypothesis" checked> ${t('Analyst hypothesis')}</label></fieldset>
    </div>
    <div class="tp-links-body"><svg class="tp-links-graph" data-links="graph" role="img" aria-label="${t('Investigation links')}"></svg>
      <aside class="tp-links-detail" data-links="detail" aria-live="polite"><p class="hint">${t('Choose an edge.')}</p></aside></div>
    <details class="tp-links-add"><summary>${t('Add a link')}</summary><form data-links="form">
      <div class="two-columns"><label>${t('From')}<select name="source_kind">${KINDS.map(k=>`<option value="${k}">${t(k)}</option>`).join('')}</select><input name="source_value" required maxlength="2048"></label>
        <label>${t('To')}<select name="target_kind">${KINDS.map(k=>`<option value="${k}">${t(k)}</option>`).join('')}</select><input name="target_value" required maxlength="2048"></label></div>
      <div class="two-columns"><label>${t('Relation')}<input name="relation" required maxlength="60" placeholder="${t('for example, controls')}"></label>
        <label>${t('Journal records it rests on (record hashes, comma-separated)')}<input name="references" maxlength="4000"></label></div>
      <div class="two-columns"><label>${t('Origin')}<select name="origin"><option value="hypothesis">${t('Analyst hypothesis')}</option><option value="observed">${t('Observed')}</option><option value="extracted">${t('Extracted automatically')}</option></select></label>
        <label>${t('Confidence')}<select name="confidence"><option value="low">${t('Low')}</option><option value="medium">${t('Medium')}</option><option value="high">${t('High')}</option></select></label></div>
      <label>${t('Analyst note')}<textarea name="note" rows="2" maxlength="20000"></textarea></label>
      <button class="primary" type="submit">${t('Save link')}</button></form></details>`;
  root.append(box);
  const find=name=>box.querySelector('[data-links="'+name+'"]'),graphBox=find('graph'),detail=find('detail');
  let data=null,ticket=0;
  function query(){
    const params=new URLSearchParams(),origins=[...box.querySelectorAll('[data-origin]:checked')].map(el=>el.dataset.origin);
    if(find('case').value)params.set('case',find('case').value);if(find('relation').value)params.set('relation',find('relation').value);
    if(origins.length<3)params.set('origin',origins.join(',')||'none');return params;
  }
  function options(select,items,all){const old=select.value;select.replaceChildren(new Option(all,''),...items.map(([value,label])=>new Option(label,value)));if([...select.options].some(o=>o.value===old))select.value=old;}
  function svg(tag,attrs){const el=document.createElementNS(SVGNS,tag);for(const [k,v] of Object.entries(attrs))el.setAttribute(k,v);return el;}
  function draw(){
    graphBox.replaceChildren();const nodes=data.nodes,size=Math.max(320,Math.min(720,120+nodes.length*28)),r=size/2-60,place={};
    graphBox.setAttribute('viewBox','0 0 '+size+' '+size);
    nodes.forEach((node,i)=>{const a=2*Math.PI*i/Math.max(1,nodes.length);place[node.id]=[size/2+r*Math.cos(a),size/2+r*Math.sin(a)];});
    for(const edge of data.edges){
      const [x1,y1]=place[edge.source]||[0,0],[x2,y2]=place[edge.target]||[0,0];
      const line=svg('line',{x1,y1,x2,y2,class:'tp-link-edge tp-link-'+edge.origin,tabindex:'0','data-edge':edge.id});
      const title=svg('title',{});title.textContent=edge.relation+' · '+t(edge.origin==='hypothesis'?'Analyst hypothesis':edge.origin==='observed'?'Observed':'Extracted automatically');line.append(title);
      line.addEventListener('click',()=>show(edge));line.addEventListener('keydown',event=>{if(event.key==='Enter'||event.key===' '){event.preventDefault();show(edge);}});
      graphBox.append(line);
    }
    for(const node of nodes){
      const [x,y]=place[node.id],group=svg('g',{class:'tp-link-node tp-link-node-'+node.kind});
      group.append(svg('circle',{cx:x,cy:y,r:7}));const label=svg('text',{x:x+10,y:y+4});label.textContent=t(node.kind)+': '+String(node.label).slice(0,40);group.append(label);
      graphBox.append(group);
    }
    if(!data.edges.length){const empty=svg('text',{x:20,y:30});empty.textContent=t('No links match these filters.');graphBox.append(empty);}
  }
  function show(edge){
    detail.replaceChildren();const add=(tag,text,cls='')=>{const el=document.createElement(tag);if(cls)el.className=cls;el.textContent=text;detail.append(el);return el;};
    const origin=edge.origin==='hypothesis'?t('Analyst hypothesis'):edge.origin==='observed'?t('Observed'):t('Extracted automatically');
    add('h3',edge.relation);add('p',origin+(edge.confidence?' · '+t('Confidence')+': '+t(edge.confidence[0].toUpperCase()+edge.confidence.slice(1)):''),'hint');
    add('p',(data.nodes.find(n=>n.id===edge.source)?.label||edge.source)+' → '+(data.nodes.find(n=>n.id===edge.target)?.label||edge.target));
    if(edge.provenance==='journal')add('p',t('Read from the cited journal record.'),'hint');
    if(edge.provenance==='text')add('p',t('Extracted from the text of the cited message; not checked by an analyst.'),'hint');
    if(edge.author)add('p',t('Recorded by {author}, {time}',{}).replace('{author}',edge.author).replace('{time}',edge.created_at),'hint');
    if(edge.note)add('p',edge.note);
    add('h4',t('Journal records'));
    if(!edge.references.length)add('p',t('No record cited: an analyst hypothesis.'),'hint');
    for(const ref of edge.references){const line=add('p','','hint');const link=document.createElement('a');
      link.href='/journal/event/'+ref.seq+'?ws='+encodeURIComponent(new URLSearchParams(location.search).get('ws')||'default');
      link.textContent=ref.available?t('Record')+' #'+ref.seq+' · '+(ref.kind||''):t('Record not open to this access');if(!ref.available)link.removeAttribute('href');line.append(link,document.createTextNode(' · '+ref.hash.slice(0,12)));}
  }
  async function load(){
    const own=++ticket;let result;
    try{result=await json('board/graph?'+query());}catch(error){if(own===ticket)detail.replaceChildren(Object.assign(document.createElement('p'),{className:'hint',textContent:error.message}));return;}
    if(own!==ticket)return;data=result;
    options(find('case'),data.cases.map(c=>[c.id,c.title]),t('All cases'));options(find('relation'),data.relations.map(r=>[r,r]),t('All relations'));draw();
  }
  for(const el of box.querySelectorAll('select[data-links],[data-origin]'))el.addEventListener('change',()=>load());
  find('form').addEventListener('submit',async event=>{
    event.preventDefault();const form=new FormData(event.target),references=String(form.get('references')||'').split(/[\s,]+/).filter(Boolean);
    try{await json('board/link',{relation:form.get('relation'),from_entity:{kind:form.get('source_kind'),value:form.get('source_value')},
      to_entity:{kind:form.get('target_kind'),value:form.get('target_value')},references,origin:form.get('origin'),confidence:form.get('confidence'),
      note:form.get('note')||'',...(find('case').value?{case_id:find('case').value}:{})});
      event.target.reset();toast(t('Link saved and signed.'));await load();}
    catch(error){toast(error.message,true);}
  });
  return {load,element:box};
}
