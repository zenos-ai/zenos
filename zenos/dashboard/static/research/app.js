"use strict";
const $ = id => document.getElementById(id);
const modal = document.querySelector('dialog');
const nav = document.querySelector('nav');
const snapshot = window.researchSnapshot;
let data, assignments, proposals, pending, runs, tab = 'Overview', requestId = 0;
const fmt = n => n.toLocaleString(undefined,{maximumFractionDigits:4});
const labels = {claimed:'In progress', review:'In review', done:'Done', blocked:'Blocked', open:'Open',
  pending:'Pending', accepted:'Accepted', rejected:'Rejected', pass:'Target met', constraint:'Constraint failed', fail:'Missed target'};
function el(tag, cls, ...children) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  node.append(...children.filter(x => x !== null && x !== undefined));
  return node;
}
const div = (...args) => el('div', ...args);
const span = (...args) => el('span', ...args);
const small = text => el('small','',text);
const title = text => el('h2','',text);
const empty = text => div('empty',text);
const badge = state => span('badge '+state, labels[state] || state);
const row = (left,right) => div('bar',left,div('spacer'),right);
const card = (heading,...children) => el('section','card',heading,...children);
const field = (label,value) => div('field',small(label),div('',String(value ?? '—')));
const task = id => data.tasks.find(t => t.id === id);
const assignment = id => assignments.find(a => a.id === id);
const date = t => new Date(t).toLocaleString(undefined,{dateStyle:'medium',timeStyle:'short'});
function button(text,fn,cls='') {
  const b=el('button',cls,text);
  b.type='button'; b.onclick=fn; return b;
}
function agent(a) {
  if (!a) return span('muted','Unassigned');
  const name=a.agent, hue=assignments.findIndex(x=>x.agent===name)%4;
  return div('agent',span('avatar hue'+hue,name.replace(/^agent:/,'').slice(0,2).toUpperCase()),
    div('',el('b','',name),small([a.client,a.model].filter(Boolean).join(' · ') || 'Model unavailable')));
}
async function api(action,body) {
  const headers={'Content-Type':'application/json'};
  const key=sessionStorage.getItem('zenosPerson');
  if (key) headers['X-Zenos-Person']=key;
  const res=await fetch('/api/research/'+action,{method:'POST',headers,body:JSON.stringify(body),
    cache:'no-store',redirect:'error'});
  if (!res.ok) throw Error(res.status===403 ? 'Owner access required. Open the main dashboard from your terminal, then select R&D sketchpads in the same tab.' :
    'Request declined. Refresh to check access and the latest task state.');
  return res.json();
}
async function load(id,manual=false) {
  const seq=++requestId;
  if (manual) $('sync').textContent='Updating…';
  try {
    const next=snapshot || await api('dashboard',id?{key:id}:{});
    if (seq!==requestId) return;
    $('alert').hidden=true;
    $('sync').textContent=snapshot?'Saved run':'Updated '+new Date().toLocaleTimeString([], {hour:'2-digit',minute:'2-digit'});
    $('sync').className=snapshot?'':'live';
    if (!manual && JSON.stringify(data)===JSON.stringify(next)) return;
    data=next;
    assignments=data.assignments || [];
    proposals=data.proposals || [];
    pending=proposals.filter(q=>q.state==='pending');
    runs=assignments.flatMap(a=>a.plans.flatMap(p=>p.runs.map(r=>({a,p,r}))));
    $('chooser').hidden=false;
    $('create').hidden=!!snapshot || data.read_only;
    $('refresh').hidden=!!snapshot;
    if (snapshot || data.read_only) $('home').removeAttribute('href');
    $('pick').replaceChildren(...data.pads.map(p=>new Option(p.title+(p.status==='archived'?' (archived)':''),p.id)));
    $('pick').value=data.id||'';
    $('pick').disabled=data.pads.length<2;
    if (data.id && !snapshot) history.replaceState(null,'','?pad='+encodeURIComponent(data.id));
    render();
  } catch(e) {
    if (seq!==requestId) return;
    $('sync').className=''; $('sync').textContent='Offline';
    $('alert').textContent=e.message; $('alert').hidden=false;
    $('chooser').hidden=true;
    data=null; nav.replaceChildren(); $('content').replaceChildren(); $('heading').replaceChildren();
    modal.close();
  }
}
function render() {
  if (!data?.brief) {
    $('content').replaceChildren(empty('No sketchpads yet.')); return;
  }
  const b=data.brief;
  document.title=b.title+' · Zenos Research';
  const complete=data.tasks.filter(t=>t.state==='done').length;
  const progress=div('progress',...data.tasks.map(t=>span(t.state)));
  progress.setAttribute('aria-label',complete+' of '+data.tasks.length+' tasks complete');
  $('heading').replaceChildren(div('hero',
    div('',div('scope',b.public?'Public sketchpad':'Private sketchpad','  /  ',b.status,'  /  ',b.mode||'supervised'),
    el('h1','',b.title),el('p','goal',b.goal),div('criteria',span('target','◎'),b.criteria)),
    div('summary',row(el('b','',complete+' / '+data.tasks.length+' complete'),span('muted',data.tasks.filter(t=>t.state==='review').length+' in review')),progress)));
  const tabs=data.read_only?['Overview','Tasks','Findings']:['Overview','Tasks','Experiments','Agents','Decisions','Findings'];
  if(data.conclusion) tabs.push('Report');
  const notices=[];
  if(data.merge?.status==='ready'&&!snapshot) notices.push('Verified goal · Review company graph merge in Report');
  if(data.merge?.status==='merged') notices.push('Merged into the company graph');
  if(data.conclusion && b.status==='active'){
    const waiting=pending.filter(q=>q.waiting).length;
    if(b.mode==='semi-autonomous'&&!data.conclusion.objective) notices.push('Set a numeric objective in Report to enable automatic review');
    if(waiting) notices.push(waiting+' awaiting independent verification');
    if(pending.length>waiting) notices.push((pending.length-waiting)+' reports awaiting review');
    if(data.conclusion.budget.blocked) notices.push('Budget reached');
    if(!data.conclusion.unresolved&&!data.merge) notices.push('All tasks reviewed · Check the conclusion');
    if(data.tasks.some(t=>t.state==='open')) notices.push('Work available');
  }
  const notice=notices.join('  ·  ');
  if($('notices').textContent!==notice) $('notices').textContent=notice;
  $('notices').hidden=!notice;
  if (!tabs.includes(tab)) tab='Overview';
  nav.replaceChildren(...tabs.map(name=>{
    const btn=button(name,()=>{tab=name;render();},tab===name?'selected':'');
    if (name==='Decisions' && pending.length) btn.append(span('count',pending.length));
    btn.setAttribute('aria-pressed',String(tab===name));return btn;
  }));
  const views={Report:reportView,Overview:overview,Tasks:tasks,Experiments:experiments,Agents:agents,Decisions:decisions,Findings:findings};
  $('content').replaceChildren(views[tab]());
}
function overview() {
  if(data.read_only) return div('stack',tasks(),findings());
  return div('stack',div('columns',runs.length?chart():tasks(),decisions(true)),
    runs.length?tasks():agents(),runs.length && data.handoffs?.length?notes():null);
}
function tasks() {
  return card(row(title('Work plan'),span('muted',data.tasks.length+' tasks')),
    ...data.tasks.map(t=>{
      const a=assignment(t.assignment);
      const line=button(div('task',div('',el('b','',t.title),small(t.stage || (t.repeats?'Independent check':'Research task'))),
        data.read_only?null:agent(a),badge(t.state),span('chev','›')),()=>taskDetail(t,a),'line');
      return line;
    }));
}
function chart() {
  const first=runs[runs.length-1].p;
  const comparable=runs.filter(({p})=>p.metric===first.metric && p.baseline===first.baseline && p.target===first.target);
  const group=card(row(title('Experiment results'),button('All runs ↗',()=>{tab='Experiments';render();},'link')));
  group.append(div('metric',el('b','',first.metric),span('muted','Baseline '+fmt(first.baseline)),
    span('muted','Target '+(first.target<first.baseline?'≤ ':'≥ ')+fmt(first.target))));
  const diff=first.target-first.baseline;
  const change=v=>100*(v-first.baseline)*Math.sign(diff)/Math.abs(first.baseline || diff);
  const target=change(first.target);
  const max=Math.max(100,target,...comparable.map(x=>change(x.r.value)));
  const pct=n=>Math.max(0,100*n/max)+'%';
  const entries=comparable.slice(-5);
  for (const {a,p,r} of entries) {
    const amount=change(r.value);
    const delta=p.baseline && amount?'  ·  '+fmt(Math.round(Math.abs(amount)*100)/100)+'% '+(r.value<p.baseline?'lower':'higher'):'';
    const track=div('track'), fill=div('fill'),marker=div('marker');
    fill.style.width=pct(amount); marker.style.left=pct(target); track.append(fill,marker);
    const line=button(div('measure',row(span('who',a.agent),span('figure',el('b','',fmt(r.value)),delta)),
      track,row(small(r.constraint_met?'Constraint met':r.met_target?'Metric target met':'Constraint failed'),badge(r.passed?'pass':r.met_target?'constraint':'fail'))),
      ()=>runDetail(a,p,r),'line');
    group.append(line);
  }
  group.append(div('legend',span('dash'), 'Target change from baseline · '+entries.length+' of '+runs.length+' runs shown'));
  return group;
}
function decisions(short=false) {
  const items=short?pending:pending.concat(proposals.filter(q=>q.state!=='pending'));
  const panel=card(row(title(short?'Awaiting review':'Decisions'),span('number',items.length)));
  if (!items.length) panel.append(empty(short?'No decisions waiting.':'No submitted reports yet.'));
  for(const q of items.slice(0,short?3:undefined)){
    const a=assignment(q.assignment);
    panel.append(div('decision',row(agent(a),badge(q.state)),el('b','',task(q.task)?.title || q.report.kind),
      row(span('muted',q.report.kind),button(q.state==='pending'&&!snapshot&&data.brief.status==='active'?'Review →':'View evidence →',()=>review(q),'link'))));
  }
  if (short && pending.length>3) panel.append(button('All decisions',()=>{tab='Decisions';render();},'link'));
  return panel;
}
function experiments() {
  const items=assignments.flatMap(a=>a.plans.map(p=>({a,p})));
  return div('stack',card(row(title('Experiment log'),span('muted',runs.length+' measurements')),
    ...items.map(({a,p})=>div('block',row(agent(a),span('muted',p.metric)),el('p','',p.hypothesis),
      div('muted','Baseline '+fmt(p.baseline)+'  →  Target '+fmt(p.target)+'  ·  '+p.constraint),
      ...p.runs.map(r=>button(row(el('b','',fmt(r.value)+' · '+r.evidence),badge(r.passed?'pass':r.met_target?'constraint':'fail')),()=>runDetail(a,p,r),'line')),
      p.runs.length?null:small('No measurements yet'))),
    items.length?null:empty('No plans recorded yet. Submitted reports are in Decisions.')));
}
function notes() {
  return card(title('Handoff notes'),...(data.handoffs||[]).map(n=>div('block',el('b','',n.author),el('p','',n.text),small('Unverified agent note'))));
}
function agents(){
  return div('stack',card(title('Agent assignments'),...assignments.map(a=>{
    const t=task(a.task), usage=a.usage;
    return div('block',row(agent(a),badge(t?.assignment===a.id?t.state:'Previous')),
      el('p','',t?.title),small([a.role,date(a.started),usage?.input_tokens!=null?fmt(usage.input_tokens)+' input tokens':null,
        usage?.output_tokens!=null?fmt(usage.output_tokens)+' output tokens':null,
        usage?.provider_cost_usd!=null?'$'+usage.provider_cost_usd+' provider cost':null].filter(Boolean).join(' · ')));
  }),assignments.length?null:empty('No agent has claimed a task.')),data.handoffs?.length?notes():null);
}
function findings(){
  return card(row(title('Reviewed findings'),span('number',data.findings.length)),
    ...data.findings.map(f=>div('block',badge(f.kind),el('h3','',f.lesson),evidence(f),data.read_only?null:promotion(f))),
    data.findings.length?null:empty('Accepted findings, failures and candidate skills will appear here.'));
}
function openDialog(name,...children){
  $('dialog-title').textContent=name;
  $('detail').replaceChildren(...children.filter(Boolean));
  modal.showModal();
}
function evidence(f) {
  return div('details',field('Approach',f.approach),field('Baseline',f.baseline),field('Result',f.result),
    field('Evidence',f.evidence),field('Limitations',f.limitations),field('Lesson',f.lesson));
}
function runDetail(a,p,r){
  openDialog(p.metric,agent(a),field('Hypothesis',p.hypothesis),field('Baseline',fmt(p.baseline)),
    field('Target',fmt(p.target)),field('Observed',fmt(r.value)),field('Evidence',r.evidence),
    field('Constraint',p.constraint),field('Constraint met',r.constraint_met?'Yes':'No'),badge(r.passed?'pass':r.met_target?'constraint':'fail'));
}
function taskDetail(t,a){
  const design=t.design;
  const deps=(t.depends_on||[]).map(id=>task(id)?.title).filter(Boolean);
  const q=proposals.find(item=>item.task===t.id && item.assignment===t.assignment);
  openDialog(t.title,badge(t.state),a?agent(a):null,t.instructions?field('Instructions',t.instructions):null,
    t.until?field('Claim expires',date(t.until*1000)):null,
    deps.length?field('Depends on',deps.join(', ')):null,
    design?div('',field('Hypothesis',design.hypothesis),field(design.variable,design.setting),
      field('Target',design.metric+' '+design.direction.replace('_',' ')+' '+design.target),field('Constraint',design.constraint)):null,
    q?button('View report',()=>review(q)):null);
}
function input(label,name,optional=false){
  const control=el(name==='reason'?'textarea':'input','');
  control.name=name; control.required=!optional; control.maxLength=2000;
  return el('label','field',small(label),control);
}
function formFor(action,build,buttons,...fields){
  const form=el('form','',...fields);
  const error=div('error');
  error.setAttribute('role','alert');
  const actions=div('actions');
  for (const [label,value,cls] of buttons) {
    const b=el('button',cls,label); b.value=value; b.type='submit'; actions.append(b);
  }
  form.append(actions,error);
  const key=data.id;
  form.onsubmit=async ev=>{
    ev.preventDefault();
    if (!ev.submitter || form.dataset.busy) return;
    const fields=Object.fromEntries(new FormData(form));
    const payload=build(fields,ev.submitter.value);
    form.dataset.busy='1';
    const buttons=[...actions.children];
    buttons.forEach(b=>b.disabled=true);
    try {
      const result=await api(action,payload);
      modal.close();
      if(action==='create'||payload.operation==='fork') tab='Overview';
      await load(action==='create'||payload.operation==='fork'?result:key,true);
    } catch(e) {
      error.textContent=e.message+' Check the fields for sensitive text.';
      delete form.dataset.busy;buttons.forEach(b=>b.disabled=false);
    }
  };
  return form;
}
function measurements(q) {
  const records=runs.filter(x=>x.a.id===q.assignment);
  if (!records.length) return null;
  return div('block',title('Recorded measurements'),...records.map(({p,r})=>
    div('field',row(el('b','',p.metric+' · '+fmt(p.baseline)+' → '+fmt(r.value)),
      badge(r.passed?'pass':r.met_target?'constraint':'fail')),
      small('Target '+fmt(p.target)+' · '+p.constraint),el('p','',r.evidence))));
}
function review(q) {
  const key=data.id;
  const form=q.state==='pending'&&!snapshot&&data.brief.status==='active'?formFor('review',(fields,value)=>({
    key,proposal:q.id,reason:fields.reason.trim(),accept:value==='accept'
  }),[['Reopen task','reject','danger'],['Accept report','accept','primary']],
    input('Decision reason','reason'),small('Accept to record this report, including a failure. Reopen to request another attempt.')):null;
  openDialog(task(q.task)?.title||'Report',row(agent(assignment(q.assignment)),badge(q.state)),
    field(q.report.kind,date(q.submitted)),measurements(q),evidence(q.report),
    q.feedback?field('Recommendation feedback',q.feedback.map(f=>f.outcome).join(', ')):null,
    q.escalation?field('Owner review',q.escalation):null,
    q.waiting&&q.state==='pending'?small('Waiting for another contributor. A manual decision overrides automatic review.'):null,
    q.automatic?small('Automatically reviewed by Zenos using agent-reported measurements.'):null,
    q.decision?field('Decision reason',q.decision):null,form);
}
$('create').onclick=()=>openDialog('New private sketchpad',formFor('create',f=>({
  title:f.title.trim(), goal:f.goal.trim(), criteria:f.criteria.trim(), tasks:[], public:false,
  mode:f.supervised?'supervised':'semi-autonomous',
  members:f.members.split(',').map(x=>x.trim()).filter(Boolean)
}),[['Create sketchpad','create','primary']],input('Sketchpad name','title'),input('Research goal','goal'),
input('Measurable success criteria','criteria'),input('Contributor IDs, separated by commas','members'),
el('label','field',Object.assign(el('input',''),{type:'checkbox',name:'supervised'}),small('Require manual review of every report')),
small('Semi-autonomous by default. Set the objective before agents start. Matching independent measurements can unlock one extra round within your budget.'),
small('For example, agent:codex, agent:claude. Zenos prepares a baseline, a trial and verification.')));
$('pick').onchange=()=>{tab='Overview';load($('pick').value,true);};
$('close').onclick=()=>modal.close();
$('refresh').onclick=()=>load(data?.id,true);
load(new URLSearchParams(location.search).get('pad'),true);
if(!snapshot) setInterval(()=>{
  if(!document.hidden && !modal.open && data && document.activeElement!==$('pick')) load(data.id);
},15000);

function editField(name,label,value='',numeric=false){
  const line=input(label,name), control=line.querySelector('input,textarea');
  if(numeric){control.type='number';control.step='any';}
  control.value=value;
  return line;
}
function manage(operation,name,caption,fields=[],extra={},numbers=[]){
  const key=data.id;
  openDialog(name,formFor('manage',values=>{
    for(const k of numbers) values[k]=Number(values[k]);
    return {...values,...extra,key,operation};
  },[[caption,operation,'primary']],...fields));
}
function objectiveDialog(){
  const p=data.conclusion.objective || runs[0]?.p || {};
  manage('objective','Measure success','Save objective',[
    small('Only accepted measurements with this metric, baseline, target and constraint count. Check them against your original criteria.'),
    editField('metric','Metric including units',p.metric),
    editField('baseline','Measured baseline',p.baseline,true),
    editField('target','Target',p.target,true),
    editField('constraint','Required constraint',p.constraint)
  ],{},['baseline','target']);
}
function budgetDialog(){
  const b=data.conclusion.budget;
  manage('budget','Assignment budget','Set limits',[
    small('Each new assignment reserves this amount. Renewals are free. Zenos can stop new assignments, but cannot stop an external client from spending.'),
    editField('assignments','Maximum total assignments',b.assignments,true),
    editField('limit','Total authorization in US cents',b.limit,true),
    editField('reserve','Reserve per new assignment in US cents',b.reserve,true)
  ],{},['assignments','limit','reserve']);
}
function shareDraft(f){
  const fields=['approach','baseline','result','evidence','limitations','lesson'];
  openDialog('Prepare a public summary',formFor('manage',values=>({
    key:data.id,operation:'promote',result:f.id,destination:'public',summary:{kind:f.kind,...values}
  }),[['Check privacy and save draft','save','primary']],
    small('Write a standalone summary. Omit names, identifiers and private data. This saves a private draft only. Review it before sending for public moderation.'),
    ...fields.map(k=>editField(k,k[0].toUpperCase()+k.slice(1),data.promotions[f.id]?.summary?.[k]))));
}
function promotion(f){
  const saved=data.promotions?.[f.id];
  const labels={team:'Shared with team',local:'Sketchpad only',discard:'Excluded from suggestions',public:'Public draft'};
  const box=div('promotion',small(labels[saved?.destination] || 'Available to authorized members'));
  if(saved?.summary){
    box.append(evidence(saved.summary),field('Preview in your terminal','zenos sketchpad share '+data.id+' '+f.id),
      small('After checking the preview and destination, repeat with --confirm for moderator review.'));
  }
  if(snapshot || saved?.destination==='team') return box;
  const controls=div('actions');
  const merged=data.merge?.status==='merged'&&data.merge.result===f.id;
  if(merged) box.append(small('Already in the company graph'));
  if(!merged) for(const [dest,label] of [['team','Share with team'],['local','Keep here'],['discard','Exclude']]){
    controls.append(button(label,()=>manage('promote',label,label,
      [field('Finding',f.lesson),small(dest==='team'?'All private team members can reuse this. A candidate skill will be adopted.':'This changes future suggestions and keeps the report in the graph.')],
      {destination:dest,result:f.id})));
  }
  controls.append(button('Public draft',()=>shareDraft(f)));
  box.append(controls);
  return box;
}
function reportView(){
  const c=data.conclusion, b=c.budget, o=c.objective;
  const active=data.brief.status==='active';
  const summary=card(title('Research conclusion'),el('h3','verdict',c.verdict),el('p','',c.explanation),
    field('Goal',c.goal),field('Criteria',c.criteria));
  if(o) summary.append(field(o.metric,fmt(o.baseline)+' → '+fmt(o.target)+' · '+o.constraint));
  if(c.best) summary.append(field('Best reviewed result',c.best.approach+' · '+fmt(c.best.value)+' '+o.metric));
  if(c.agents.length) summary.append(field('Contributors',Array.from(new Set(c.agents.map(a=>[a.agent,a.client,a.model].filter(Boolean).join(' · ')))).join('\n')));
  if(c.reason) summary.append(field('Archive reason',c.reason));
  for(const check of c.checks) summary.append(field('Repeat by '+check.author,
    fmt(check.value)+' · '+(check.passed?'Passed':'Missed target or constraint')));
  const controls=div('actions');
  if(!snapshot && active){
    controls.append(button('Set objective',objectiveDialog));
    if(!c.unresolved) controls.append(button('New iteration',()=>manage('iterate','Continue research','Add trial and verification',
      [input('Alternative hypothesis or direction','direction')])));
    if(c.best) controls.append(button('Independent repeat',()=>manage('replicate','Request verification','Add independent check',
      [field('Repeat this approach',c.best.approach)],{result:c.best.id})));
  }
  const release=data.merge;
  if(release?.status==='merged') summary.append(field('Company graph knowledge',release.knowledge));
  if(release?.status==='blocked') summary.append(field('Merge unavailable',release.reason));
  if(!snapshot && release?.status==='ready'){
    controls.append(button('Review merge',()=>manage('merge','Merge into the company graph','Confirm merge',[
      small('Everyone with company graph access can find this result. Nothing will be sent to the public server.'),
      field('Record type',release.summary.kind),evidence(release.summary),
      field('Independent checks',release.checks.length),
      small('The graph links back to the evidence. Notes, raw runs and other reports stay in this sketchpad.')
    ],{confirm:release.confirm}),'primary'));
  }
  summary.append(controls);
  const budget=card(title('Resources'),field('Assignments',b.count+(b.assignments?' of '+b.assignments:'')),
    field('Reported provider spend','$'+b.reported_usd.toFixed(4)),
    small(b.unknown_cost?b.unknown_cost+' assignments have unknown costs.':'All assignment costs reported.'),
    field('Reported inference time',c.inference_ms?fmt(c.inference_ms/1000)+' seconds':'No timing data'));
  if(b.limit) budget.append(field('Reserved','$'+(b.reserved/100).toFixed(2)+' of $'+(b.limit/100).toFixed(2)));
  if(b.blocked) budget.append(el('p','error','New assignments paused by budget limits.'));
  if(!snapshot&&active) budget.append(button('Edit budget',budgetDialog));
  const history=card(title('Sketchpad history'));
  if(data.parent) history.append(button('Open original sketchpad',()=>load(data.parent,true),'link'));
  for(const item of data.archives || []) {
    const archive=el('details','block',el('summary','',date(item.recorded)+' · '+item.verdict+' · '+item.reason),
      field('Conclusion',item.explanation),field('Success criteria',item.criteria));
    if(item.best) archive.append(field('Best observed',fmt(item.best.value)+' '+item.objective.metric));
    for(const f of item.evidence) archive.append(el('h3','',f.task+' · '+f.author),evidence(f));
    history.append(archive);
  }
  if(!data.archives?.length) history.append(small('No archived reports yet.'));
  const lifecycle=div('actions');
  if(!snapshot){
    lifecycle.append(button('Fork sketchpad',()=>manage('fork','Start a linked sketchpad','Create fork',
      [small('Inherits invitations. Results stay in the original sketchpad.'),input('New title','title'),
      editField('goal','Goal',c.goal),editField('criteria','Criteria',c.criteria)])));
    if(active) lifecycle.append(button('Archive',()=>manage('archive','Archive this sketchpad','Archive now',
      [small(c.unresolved+' unresolved tasks. Active claims will end. Pending reports stay on hold until reopening.'),
       input('Archive reason','reason',!c.unresolved)]),'danger'));
    else lifecycle.append(button('Reopen sketchpad',()=>manage('reopen','Resume research','Reopen',
      [small('The previous conclusion stays in the history.')]),'primary'));
  }
  history.append(lifecycle);
  const reviewed=card(title('Evidence and limitations'),...c.evidence.map(item=>
    div('block',row(el('b','',item.task),badge(item.kind)),small(item.author),evidence(item))),
    c.evidence.length?null:empty('No accepted evidence yet.'));
  return div('stack',div('columns',summary,budget),reviewed,history);
}
