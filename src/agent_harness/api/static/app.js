const $ = id => document.getElementById(id);
const esc = value => { const node = document.createElement('span'); node.textContent = String(value ?? ''); return node.innerHTML; };
const api = async (url, options = {}) => { const res = await fetch(url, options); const data = await res.json(); if (!res.ok) throw new Error(typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail || data)); return data; };
const preview = (value, limit) => { const text = Array.from(String(value ?? '')); return text.length > limit ? text.slice(0, limit).join('') + '…' : text.join(''); };
function expandable(container, value, limit) {
  const text = String(value ?? ''); const chars = Array.from(text); const content = document.createElement('div'); content.className = 'preview-text';
  container.replaceChildren(content);
  if (chars.length <= limit) { content.textContent = text; return; }
  let expanded = false; const button = document.createElement('button'); button.type = 'button'; button.className = 'text-btn expand-btn';
  const update = () => { content.textContent = expanded ? text : chars.slice(0, limit).join('') + '…'; button.textContent = expanded ? 'Show less' : 'Show more'; button.setAttribute('aria-expanded', String(expanded)); };
  button.addEventListener('click', () => { expanded = !expanded; update(); }); container.append(button); update();
}
const json = data => ({method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});
let agents = [], conversations = [], availableTools = [], selectedAgent = '', selectedConversation = '', editingAgent = '';
function renderTools(selected=[]) { const list=$('tool-list'); list.replaceChildren(); const all=[...availableTools, ...selected.filter(n=>!availableTools.some(t=>t.name===n)).map(name=>({name,description:'Unavailable — reconnect the server or remove this tool.',source:'unavailable'}))]; for(const tool of all) { const row=document.createElement('div'); row.className='tool-row'; const info=document.createElement('div'); const title=document.createElement('b'); title.textContent=tool.name; const desc=document.createElement('small'); desc.textContent=`${tool.source} · ${tool.effect === 'side_effecting' ? 'approval required · ' : 'read-only · '}${tool.description}`; info.append(title,desc); const label=document.createElement('label'); label.className='toggle'; const box=document.createElement('input'); box.type='checkbox'; box.name='tools'; box.value=tool.name; box.checked=selected.includes(tool.name); label.append(box); row.append(info,label); list.append(row); } if(!all.length) list.textContent='No tools available.'; }
function renderDelegates(selected=[]) { const list=$('delegate-list');list.replaceChildren();const options=[...agents.filter(a=>a.id!==editingAgent).map(a=>({id:a.id,name:a.definition.name})),...selected.filter(id=>!agents.some(a=>a.id===id)).map(id=>({id,name:`Unavailable agent ${id}`}))]; for(const item of options){const row=document.createElement('div');row.className='tool-row';const info=document.createElement('div');const title=document.createElement('b');title.textContent=item.name;const desc=document.createElement('small');desc.textContent='Delegate a task to this agent';info.append(title,desc);const label=document.createElement('label');label.className='toggle';const box=document.createElement('input');box.type='checkbox';box.name='delegates';box.value=item.id;box.checked=selected.includes(item.id);label.append(box);row.append(info,label);list.append(row);}if(!options.length)list.textContent='Create another agent to enable delegation.';}
async function loadTools() { const data=await api('/tools'); availableTools=data.tools; $('tool-warnings').textContent=(data.warnings||[]).join(' '); renderTools(editingAgent ? (agents.find(a=>a.id===editingAgent)?.definition.tools || []) : []); }
let toastTimer; let activeApproval = null; let viewedRun = ''; let watchGeneration = 0; let renderGeneration = 0; let stopStream = null; let liveRun = null;
const activeStatus = value => value === 'queued' || value === 'running' || value === 'awaiting_approval';
function updateLiveStep() { const el=$('live-step'); if(!liveRun || !activeStatus(liveRun.status)){el.hidden=true;return;} const events=liveRun.events||[]; const start=events.find(e=>e.kind==='run.started'); const last=[...events].reverse().find(e=>['model.started','model.completed','tool.started','tool.completed','tool.failed','approval.requested','approval.approved','approval.rejected','context.built'].includes(e.kind)); let label=liveRun.status==='queued'?'Waiting for an execution slot':'Preparing run'; if(liveRun.status==='awaiting_approval' || (liveRun.children||[]).some(c=>c.status==='awaiting_approval')) label='Waiting for approval'; else if(last?.kind==='model.started') label='Waiting for model'; else if(last?.kind==='tool.started') label=`Running ${last.detail.tool}`; else if(last?.kind==='context.built') label='Preparing model request'; else if(last) label='Processing next step'; const elapsed=start?` · ${Math.max(0,Math.floor((Date.now()-Date.parse(start.timestamp))/1000))}s elapsed`:''; el.textContent=label+elapsed;el.hidden=false; }
setInterval(updateLiveStep,1000);
async function watchRun(id) {
  if(stopStream) stopStream(); const generation=++watchGeneration; viewedRun=id; const initial=await showRun(id);
  if(generation!==watchGeneration) return initial;
  if(!activeStatus(initial.status)) { $('stream-state').hidden=true; return initial; }
  const cursor=Math.max(0,...(initial.events||[]).map(e=>e.id));
  return new Promise((resolve,reject)=>{
    const source=new EventSource(`/runs/${encodeURIComponent(id)}/events/stream?after=${cursor}`); let closed=false, refreshing=false, dirty=false;
    const finish=async()=>{if(closed)return;closed=true;source.close();stopStream=null;$('stream-state').hidden=true;try{const result=await showRun(id);resolve(result);}catch(err){reject(err);}};
    stopStream=()=>{if(closed)return;closed=true;source.close();stopStream=null;$('stream-state').hidden=true;resolve(null);};
    const refresh=async()=>{dirty=true;if(refreshing||closed)return;refreshing=true;try{while(dirty&&!closed){dirty=false;await showRun(id);}}catch(err){$('stream-state').textContent='Unable to refresh run; reconnecting…';$('stream-state').hidden=false;}finally{refreshing=false;}};
    source.onopen=()=>{if(closed)return;$('stream-state').textContent='Live updates connected';$('stream-state').hidden=false;refresh();};
    source.addEventListener('run.event',()=>refresh());
    source.addEventListener('stream.end',()=>finish());
    source.onerror=()=>{if(closed)return;if(source.readyState===EventSource.CLOSED){closed=true;source.close();stopStream=null;$('stream-state').hidden=true;reject(new Error('Live updates could not connect.'));return;}$('stream-state').textContent='Connection interrupted; reconnecting…';$('stream-state').hidden=false;};
  });
}
async function decideApproval(decision) { if (!activeApproval) return; const approval = activeApproval; $('approve-approval').disabled = $('reject-approval').disabled = true; try { await api(`/runs/${encodeURIComponent(approval.run)}/approvals/${encodeURIComponent(approval.id)}`, json({decision})); $('approval-message').textContent = `Action ${decision === 'approve' ? 'approved' : 'rejected'}.`; if (viewedRun === approval.viewer) await showRun(approval.viewer); } catch (err) { $('approval-message').textContent = err.message; } finally { $('approve-approval').disabled = $('reject-approval').disabled = false; } }
$('approve-approval').onclick = () => decideApproval('approve'); $('reject-approval').onclick = () => decideApproval('reject');
function toast(message) { $('toast').textContent = message; $('toast').hidden = false; clearTimeout(toastTimer); toastTimer = setTimeout(() => $('toast').hidden = true, 3500); }
const workbenchPaths = {playground: '/workbench', agents: '/workbench/agents',
  runs: '/workbench/runs', evaluations: '/workbench/evaluations'};

function showView(name) {
  const next = $('view-' + name);
  if (!next.hidden) return;
  for (const section of document.querySelectorAll('.view')) section.hidden = section !== next;
  const primary = name === 'companies' ? 'companies' : 'playground';
  for (const button of document.querySelectorAll('.primary-nav [data-view]')) {
    if (button.dataset.view === primary) button.setAttribute('aria-current', 'page');
    else button.removeAttribute('aria-current');
  }
  next.querySelector('h1:not([hidden] h1)')?.focus();
}
function view(name) {
  showView(name);
  const hash = '#' + workbenchPaths[name];
  if (location.hash !== hash) window.history.pushState(null, '', hash);
}

for (const button of document.querySelectorAll('[data-back-to]')) {
  button.addEventListener('click', () => view(button.dataset.backTo));
}
$('evaluation-back').onclick = () => view('playground');
$('go-agents').onclick = () => view('agents');
$('all-runs').onclick = () => { view('runs'); refreshRuns(); };
for (const [buttonId, parent] of [['open-evaluations', 'playground'], ['history-evaluations', 'runs']]) {
  $(buttonId).onclick = () => {
    const back = $('evaluation-back');
    back.textContent = parent === 'runs' ? '← Run history' : '← Workbench';
    back.onclick = () => view(parent);
    view('evaluations');
    refreshEvaluations().catch(err => toast(err.message));
  };
}
$('refresh-runs').onclick = refreshRuns;
function agentBody() { const f = new FormData($('agent-form')); return {name:String(f.get('name')).trim(),description:String(f.get('description')).trim(),model:String(f.get('model')).trim(),instructions:String(f.get('instructions')).trim(),tools:f.getAll('tools'),delegate_agent_ids:f.getAll('delegates'),max_delegations:Number(f.get('max_delegations')),context_window_tokens:Number(f.get('context_window')),max_output_tokens:Number(f.get('max_output')),context_compaction:String(f.get('context_compaction')),compaction_threshold:Number(f.get('compaction_threshold')),compaction_preview_chars:Number(f.get('compaction_preview_chars')),summary_context_window_tokens:Number(f.get('summary_context_window_tokens')),summary_max_output_tokens:Number(f.get('summary_max_output_tokens')),max_summary_calls:Number(f.get('max_summary_calls')),tool_support:String(f.get('tool_support')),max_model_calls:Number(f.get('max_calls')),run_timeout_seconds:Number(f.get('run_timeout')),model_timeout_seconds:Number(f.get('model_timeout')),tool_timeout_seconds:Number(f.get('tool_timeout'))}; }
function resetEditor() { editingAgent=''; $('agent-form').reset(); renderTools(); renderDelegates(); $('editor-caption').textContent='NEW RESOURCE'; $('editor-title').textContent='Create an agent'; $('save-agent').textContent='Save agent ↗'; $('agent-form-message').textContent=''; renderAgents(); }
function editAgent(id) { const resource = agents.find(a => a.id === id); if (!resource) return; editingAgent=id; const a=resource.definition; const form=$('agent-form'); for (const [key,val] of Object.entries({name:a.name,description:a.description ?? '',model:a.model,instructions:a.instructions,max_calls:a.max_model_calls,max_delegations:a.max_delegations ?? 2,context_window:a.context_window_tokens ?? 4096,max_output:a.max_output_tokens ?? 256,context_compaction:a.context_compaction ?? 'off',compaction_threshold:a.compaction_threshold ?? 0.8,compaction_preview_chars:a.compaction_preview_chars ?? 256,summary_context_window_tokens:a.summary_context_window_tokens ?? 8192,summary_max_output_tokens:a.summary_max_output_tokens ?? 256,max_summary_calls:a.max_summary_calls ?? 8,tool_support:a.tool_support ?? 'unknown',run_timeout:a.run_timeout_seconds,model_timeout:a.model_timeout_seconds,tool_timeout:a.tool_timeout_seconds})) form.elements[key].value=val; renderTools(a.tools); renderDelegates(a.delegate_agent_ids || []); $('editor-caption').textContent='EDIT RESOURCE'; $('editor-title').textContent='Edit agent'; $('save-agent').textContent='Save changes ↗'; $('agent-form-message').textContent='Changes apply to new runs and conversations.'; renderAgents(); }
$('new-agent').onclick = resetEditor;
$('agent-form').onsubmit = async event => { event.preventDefault(); const button=$('save-agent'); button.disabled=true; try { const body=agentBody(); if (!body.name || !body.model || !body.instructions) throw new Error('Name, model, and instructions are required.'); const saved=await api(editingAgent?`/agents/${encodeURIComponent(editingAgent)}`:'/agents',{...json(body),method:editingAgent?'PUT':'POST'}); selectedAgent=saved.id; editingAgent=saved.id; await loadAgents(); editAgent(saved.id); toast('Agent saved'); } catch(err) { $('agent-form-message').textContent=err.message; } finally { button.disabled=false; } };
function renderAgents() { $('agent-count').textContent=`${agents.length} AGENTS`; $('agent-list').innerHTML=agents.length?agents.map(a=>`<div class="agent-row ${a.id===editingAgent?'selected':''}" data-id="${esc(a.id)}"><div class="row-main"><strong>⬡ &nbsp; ${esc(a.definition.name)}</strong><small>${esc(a.definition.model)} · ${a.definition.tools.length} tools</small></div><span>›</span></div>`).join(''):'<div class="muted">No agents yet. Create your first agent to get started.</div>'; }
$('agent-list').onclick = e => { const row=e.target.closest('[data-id]'); if(row) editAgent(row.dataset.id); };
async function loadAgents() { agents=await api('/agents'); if (!agents.some(a=>a.id===selectedAgent)) selectedAgent=agents[0]?.id || ''; $('agent-select').innerHTML=agents.length?agents.map(a=>`<option value="${esc(a.id)}">${esc(a.definition.name)}</option>`).join(''):'<option value="">Create an agent first</option>'; $('agent-select').value=selectedAgent; renderAgents(); renderDelegates(editingAgent ? (agents.find(a=>a.id===editingAgent)?.definition.delegate_agent_ids || []) : []); showAgentSummary(); }
function showAgentSummary() { const a=agents.find(x=>x.id===selectedAgent); $('agent-summary').innerHTML=a?`<strong>${esc(a.definition.name)}</strong>${esc(a.definition.model)} &nbsp;·&nbsp; ${a.definition.tools.length ? esc(a.definition.tools.join(', ')) : 'No native tools'} &nbsp;·&nbsp; ${(a.definition.delegate_agent_ids || []).length} delegates &nbsp;·&nbsp; ${a.definition.context_window_tokens ?? 4096} context (configured) · ${a.definition.max_output_tokens ?? 256} output max · tools ${esc(a.definition.tool_support ?? 'unknown')}`:'Create an agent to get started.'; }
$('agent-select').onchange=e=>{selectedAgent=e.target.value;selectedConversation='';$('conversation-select').value='';showAgentSummary();};
async function loadConversations() { conversations=await api('/conversations'); $('conversation-select').innerHTML='<option value="">New conversation</option>'+conversations.map(c=>`<option value="${esc(c.id)}">${esc(c.agent.name)} · ${esc(c.id.slice(0,8))}</option>`).join(''); $('conversation-select').value=selectedConversation; }
$('conversation-select').onchange=e=>{ selectedConversation=e.target.value; const c=conversations.find(x=>x.id===selectedConversation); if(c) $('agent-summary').innerHTML=`<strong>Continuing ${esc(c.agent.name)}</strong>Uses the agent configuration saved when this conversation started (${esc(c.agent.model)}).`; else showAgentSummary(); };
function status(value) { $('run-status').textContent=value.toUpperCase(); $('run-status').className='status '+value; }
async function showRun(id) { const render=++renderGeneration; const run=await api('/runs/'+encodeURIComponent(id)); if(render!==renderGeneration || (viewedRun && viewedRun!==id)) return run; viewedRun=id; liveRun=run; $('cancel-run').hidden=!run.cancellable; updateLiveStep(); status(run.status); const pending=(run.approvals||[]).find(a=>a.status==='pending'); activeApproval=pending?{id:pending.id,run:pending.run_id || id,viewer:id}:null; $('approval-panel').hidden=!pending; if(pending){$('approval-detail').textContent=JSON.stringify({run_id:pending.run_id || id, tool:pending.tool, arguments:pending.arguments, idempotency_key:pending.idempotency_key},null,2); $('approval-message').textContent='';} $('empty-output').hidden=true; $('output').hidden=false; renderDelegationLinks(run); expandable($('run-prompt'), run.prompt, 300); const modelStarts=(run.events||[]).filter(e=>e.kind==='model.started'); const step=modelStarts.at(-1)?.detail.step; const partial=(run.events||[]).filter(e=>e.kind==='model.delta' && e.detail.step===step).map(e=>e.detail.text).join(''); const failure=run.failure?.code?`${run.failure.code}${run.failure.step?` · step ${run.failure.step}`:''}${run.failure.tool?` · ${run.failure.tool}`:''}\n${run.failure.message}${run.failure.phase ? `\nLast checkpoint: ${run.failure.phase}` : ''}${run.failure.outcome_unknown ? '\nA tool outcome may be unknown. Check side effects before retrying.' : ''}`:run.error; $('answer-label').textContent=run.status==='completed'?'FINAL RESPONSE':partial && activeStatus(run.status)?'MODEL OUTPUT · PROVISIONAL':'RUN RESULT'; const answer=run.answer || (failure ? failure + (partial ? `\n\nPartial model output (not final):\n${partial}` : '') : partial || 'Run in progress'); const output=$('answer'); output.classList.toggle('rich-content', run.status==='completed'); if(run.status==='completed') output.innerHTML=richText.render(answer); else expandable(output, answer, 1400); $('run-id').textContent='RUN ID  '+run.id + (run.checkpoint ? `  ·  LAST CHECKPOINT  ${run.checkpoint.phase} / step ${run.checkpoint.step}` : ''); const events=run.events||[]; const context=[...events].reverse().find(e=>e.kind==='context.built'||e.kind==='context.failed'); const measured=[...events].reverse().find(e=>e.kind==='model.completed' && e.detail.usage); $('budget-summary').hidden=!context; if(context){ const d=context.detail; $('budget-summary').textContent=`Context window: ${d.context_window ?? (d.input_budget + d.output_reserve)} tokens (agent configuration, unverified) · input estimate: ${d.estimated_input} / ${d.input_budget} · output reserve: ${d.output_reserve} · turns omitted: ${d.omitted_turns ?? '—'}${measured ? ` · server prompt tokens: ${measured.detail.usage.prompt_tokens} (may be from an earlier model call)` : ''}. Byte estimate is not exact tokenization.`; } renderTrace(run.id, events); return run; }

let traceRunId;
let traceEvents = [];
let traceSelection;
const traceFilter = $('trace-filter');
const traceList = $('events');
const eventLabel = kind => kind.replaceAll('.', ' / ').replaceAll('_', ' ');

function inspectEvent(event) {
  traceSelection = event?.id;
  $('trace-event-detail').hidden = !event;
  for (const button of traceList.querySelectorAll('button')) {
    button.setAttribute('aria-pressed', String(button.dataset.eventId === String(traceSelection)));
  }
  if (!event) return;
  $('trace-event-heading').textContent = eventLabel(event.kind);
  $('trace-event-time').textContent = new Date(event.timestamp).toLocaleString();
  $('trace-event-payload').textContent = Object.keys(event.detail).length
    ? JSON.stringify(event.detail, null, 2) : 'No payload recorded.';
}

function renderTrace(id, events, emptyMessage = 'No events recorded for this run.') {
  if (traceRunId !== id) {
    traceRunId = id;
    traceSelection = undefined;
    traceFilter.value = 'steps';
    traceList.replaceChildren();
  }
  traceEvents = events;
  $('event-count').textContent = events.length ? `${events.length} ${events.length === 1 ? 'event' : 'events'}` : '';
  $('trace-empty').textContent = emptyMessage;
  $('trace-empty').hidden = events.length > 0;
  $('trace-inspector').hidden = !events.length;
  if (!events.length) return;
  const visible = traceFilter.value === 'all' ? events : events.filter(event => event.kind !== 'model.delta');
  const visibleIds = new Set(visible.map(event => String(event.id)));
  const rows = new Map([...traceList.querySelectorAll('button')].map(button => [button.dataset.eventId, button]));
  for (const [id, button] of rows) {
    if (!visibleIds.has(id)) button.remove();
  }
  for (const event of visible) {
    const id = String(event.id);
    if (rows.has(id)) continue;
    const button = document.createElement('button');
    button.type = 'button';
    button.dataset.eventId = id;
    button.setAttribute('aria-controls', 'trace-event-detail');
    const title = document.createElement('strong');
    title.textContent = eventLabel(event.kind);
    const time = document.createElement('small');
    time.textContent = new Date(event.timestamp).toLocaleTimeString();
    button.append(title, time);
    traceList.append(button);
  }
  $('trace-empty').hidden = visible.length > 0;
  if (!visible.length) $('trace-empty').textContent = 'No execution steps to show. Select All events to view streaming updates.';
  inspectEvent(visible.find(event => event.id === traceSelection) ??
    visible.findLast(event => event.kind.endsWith('.failed')) ?? visible[0]);
}

traceFilter.onchange = () => {
  traceList.replaceChildren();
  renderTrace(traceRunId, traceEvents);
};
traceList.onclick = event => {
  const button = event.target.closest('[data-event-id]');
  if (button) inspectEvent(traceEvents.find(item => String(item.id) === button.dataset.eventId));
};

function renderDelegationLinks(run) { const box=$('delegation-links');box.replaceChildren();const children=run.children||[];if(!run.parent_run_id && !children.length){box.hidden=true;return;}box.hidden=false;const title=document.createElement('strong');title.textContent='Delegated runs';box.append(title);const links=[];if(run.parent_run_id)links.push({run_id:run.parent_run_id,agent:'Parent run',status:''});for(const child of children)links.push(child);for(const link of links){const button=document.createElement('button');button.type='button';button.className='text-btn';button.style.display='block';button.textContent=`${link.agent} · ${link.status || 'open'} · ${link.run_id.slice(0,8)} →`;button.onclick=()=>watchRun(link.run_id).catch(err=>toast(err.message));box.append(button);}}
function renderRuns(runs) {
  if (!runs.length) return '<p class="muted">No runs yet.</p>';
  const rows = runs.map(run => `<tr>
    <th scope="row"><button type="button" class="table-link" data-run="${esc(run.id)}">${esc(preview(run.prompt.replace(/\s+/g, ' ').trim(), 140)) || 'Open run'}</button></th>
    <td>${esc(run.agent.name)} <small>${esc(run.agent.model)}</small></td>
    <td><span class="status ${esc(run.status)}">${esc(run.status.toUpperCase())}</span></td>
  </tr>`).join('');
  return `<div class="company-table run-table"><table><thead><tr>
    <th scope="col">Task</th><th scope="col">Agent</th><th scope="col">Status</th>
  </tr></thead><tbody>${rows}</tbody></table></div>`;
}
async function refreshRuns(){ try { const runs=await api('/runs'); $('recent-runs').innerHTML=renderRuns(runs.slice(0,4)); $('run-list').innerHTML=renderRuns(runs); } catch(err){toast(err.message);} }
for(const id of ['recent-runs','run-list']) $(id).onclick=e=>{const row=e.target.closest('[data-run]'); if(row) { view('playground'); watchRun(row.dataset.run).then(refreshRuns).catch(err=>toast(err.message)); }};
$('cancel-run').onclick=async()=>{const button=$('cancel-run');button.disabled=true;try{await api(`/runs/${encodeURIComponent(viewedRun)}/cancel`,{method:'POST'});button.hidden=true;toast('Cancellation requested');}catch(err){toast(err.message);}finally{button.disabled=false;}};
$('run-form').onsubmit=async e=>{e.preventDefault();const button=$('submit-run');button.disabled=true;button.textContent='Running…';status('running');$('approval-panel').hidden=true;$('delegation-links').hidden=true;activeApproval=null;$('empty-output').hidden=true;$('output').hidden=false;$('answer-label').textContent='RUN RESULT';$('answer').classList.remove('rich-content'); $('answer').textContent='Waiting for the model…';$('run-prompt').replaceChildren();$('run-id').textContent='';$('budget-summary').hidden=true;renderTrace('', [], 'Waiting for execution events…');try{if(!selectedConversation){if(!selectedAgent)throw new Error('Create and select an agent first.');const c=await api(`/agents/${encodeURIComponent(selectedAgent)}/conversations`,{method:'POST'});selectedConversation=c.id;await loadConversations();$('conversation-select').dispatchEvent(new Event('change'));}const result=await api(`/conversations/${encodeURIComponent(selectedConversation)}/runs?background=true`,json({prompt:$('prompt').value})); await watchRun(result.id); await refreshRuns();}catch(err){status('failed');$('answer').textContent=err.message;}finally{button.disabled=false;button.innerHTML='Run agent <span>↗</span>';}};
Promise.all([loadAgents(),loadConversations(),loadTools(),refreshRuns()]).catch(err=>toast(err.message));

let evalDatasets = [], evalReports = [], editorDatasetId = '';
function datasetEditor(id) { const dataset=evalDatasets.find(d=>d.id===id); editorDatasetId=dataset?.id || ''; $('dataset-json').value=JSON.stringify(dataset?.definition || {name:'New dataset',scenarios:[{id:'case_1',prompt:'Say hello',answer_contains:'hello'}]},null,2); $('dataset-message').textContent=dataset?'Editing selected dataset':'Creating a new dataset'; }
async function refreshEvaluations() {
  const [datasets, reports, currentAgents] = await Promise.all([api('/evaluation-datasets'),api('/evaluations'),api('/agents')]);
  evalDatasets=datasets;evalReports=reports; const oldAgent=$('eval-agent').value; const oldDataset=$('eval-dataset').value;
  $('eval-agent').innerHTML=currentAgents.length?currentAgents.map(a=>`<option value="${esc(a.id)}">${esc(a.definition.name)} · ${esc(a.definition.model)}</option>`).join(''):'<option value="">Create an agent first</option>';
  if(currentAgents.some(a=>a.id===oldAgent))$('eval-agent').value=oldAgent;
  $('eval-dataset').innerHTML=datasets.map(d=>`<option value="${esc(d.id)}">${esc(d.definition.name)} · ${d.definition.scenarios.length} cases</option>`).join('');
  if(datasets.some(d=>d.id===oldDataset))$('eval-dataset').value=oldDataset;
  if(!editorDatasetId && !$('dataset-json').value) datasetEditor($('eval-dataset').value);
  $('eval-reports').innerHTML=reports.length?reports.map(r=>`<div class="run-row" data-evaluation="${esc(r.id)}"><div class="row-main"><strong>${esc(r.dataset.name)}</strong><small>${esc(r.agent.name)} · ${esc(r.agent.model)} · ${esc(new Date(r.created_at).toLocaleString())}</small></div><span class="status ${r.status==='completed'?'passed':esc(r.status)}">${esc(r.status==='completed'?`${r.passed}/${r.total} passed`:r.status.toUpperCase())}</span></div>`).join(''):'<div class="muted">No evaluations yet.</div>';
  for(const id of ['compare-a','compare-b']) {const old=$(id).value; $(id).innerHTML='<option value="">Select a report</option>'+reports.map(r=>`<option value="${esc(r.id)}">${esc(r.agent.name)} / ${esc(r.dataset.name)} / ${esc(r.id.slice(0,8))}</option>`).join(''); if(reports.some(r=>r.id===old))$(id).value=old;}
  renderComparison();
}
$('eval-dataset').onchange=e=>datasetEditor(e.target.value);
$('eval-new-dataset').onclick=()=>datasetEditor('');
$('dataset-save').onclick=async()=>{try{const definition=JSON.parse($('dataset-json').value); const saved=await api(editorDatasetId?`/evaluation-datasets/${encodeURIComponent(editorDatasetId)}`:'/evaluation-datasets',{...json(definition),method:editorDatasetId?'PUT':'POST'}); editorDatasetId=saved.id; await refreshEvaluations(); $('eval-dataset').value=saved.id; datasetEditor(saved.id); $('dataset-message').textContent='Dataset saved';}catch(err){$('dataset-message').textContent=err.message;}};
$('eval-refresh').onclick=()=>refreshEvaluations().catch(err=>toast(err.message));
$('eval-start').onclick=async()=>{const button=$('eval-start');button.disabled=true;$('eval-error').textContent='';try{if(!$('eval-agent').value || !$('eval-dataset').value)throw new Error('Select an agent and a dataset.'); const result=await api('/evaluations',json({agent_id:$('eval-agent').value,dataset_id:$('eval-dataset').value}));let report;do{report=await api('/evaluations/'+encodeURIComponent(result.id));renderEvaluation(report);await refreshEvaluations();if(report.status==='running')await new Promise(resolve=>setTimeout(resolve,1000));}while(report.status==='running');}catch(err){$('eval-error').textContent=err.message;}finally{button.disabled=false;}};
function renderEvaluation(report){$('eval-detail-title').textContent=`${report.dataset.name} · ${report.agent.name}`;$('eval-detail-status').textContent=`${report.passed}/${report.total} PASSED · ${report.status.toUpperCase()}`;$('eval-detail').className='';$('eval-detail').innerHTML=`<p class="muted">Model: ${esc(report.agent.model)} · ${esc(report.id)}${report.error?' · '+esc(report.error):''}</p>`+(report.results.length?report.results.map(r=>`<div class="eval-scenario"><header><h3>${esc(r.scenario_id)}</h3><span class="status ${r.passed?'passed':'failed'}">${r.passed?'PASS':'FAIL'}</span></header><p class="muted">${esc(r.status)} · ${esc(r.duration_ms)} ms elapsed${r.metrics?` · ${esc(r.metrics.total_model_calls)} model calls (${esc(r.metrics.parent_model_calls)} parent, ${esc(r.metrics.child_model_calls)} child) · ${esc(r.metrics.child_runs)} child runs · ${esc(r.metrics.compaction_events ?? 0)} compactions · ${esc(r.metrics.summary_model_calls ?? 0)} summary calls (${esc(r.metrics.summary_duration_ms ?? 0)} ms) · ${r.metrics.summary_reported_prompt_tokens == null ? 'summary prompt tokens unavailable' : esc(r.metrics.summary_reported_prompt_tokens) + ' summary prompt tokens (' + esc(r.metrics.summary_prompt_token_calls) + ' calls)'} · ${esc(r.metrics.estimated_input_total ?? '—')} estimated input total · ${r.metrics.reported_prompt_tokens == null ? 'prompt tokens unavailable' : esc(r.metrics.reported_prompt_tokens) + ' reported prompt tokens (' + esc(r.metrics.reported_prompt_token_calls) + ' calls)'}`:''}</p>${r.metrics&&r.metrics.child_runs?`<p class="muted">Parent run: ${esc(r.metrics.parent_run_ms)} ms · Sum of child durations: ${esc(r.metrics.child_run_ms_sum)} ms (included in parent time)</p>`:''}${r.error?`<p class="eval-error">${esc(r.error)}</p>`:''}${r.checks.map(c=>`<div class="assertion-row"><span class="${c.passed?'pass':'fail'}">${c.passed?'✓':'✕'}</span> <strong>${esc(c.assertion)}</strong> · ${esc(c.detail)}</div>`).join('')}<button class="text-btn" data-run="${esc(r.run_id)}">Inspect parent trace →</button>${(r.children||[]).map(c=>`<div><button class="text-btn" data-run="${esc(c.run_id)}">Inspect ${esc(c.agent)} child trace →</button> <span class="muted">${esc(c.status)} · ${esc(c.duration_ms)} ms</span></div>`).join('')}</div>`).join(''):'<div class="muted">No completed scenarios yet.</div>');}
$('eval-reports').onclick=e=>{const row=e.target.closest('[data-evaluation]');if(row){const report=evalReports.find(r=>r.id===row.dataset.evaluation);if(report)renderEvaluation(report);}};
$('eval-detail').onclick=e=>{const button=e.target.closest('[data-run]');if(button){view('playground');watchRun(button.dataset.run).catch(err=>toast(err.message));}};
function renderComparison(){const a=evalReports.find(r=>r.id===$('compare-a').value),b=evalReports.find(r=>r.id===$('compare-b').value);if(!a||!b){$('comparison').textContent='Select two reports to compare.';return;}const same=JSON.stringify(a.dataset.scenarios)===JSON.stringify(b.dataset.scenarios);const ids=[...new Set([...a.dataset.scenarios.map(c=>c.id),...b.dataset.scenarios.map(c=>c.id)])];const result=(r,id)=>{const c=r.results.find(x=>x.scenario_id===id);if(!c)return '—';return `${c.passed?'PASS':'FAIL'} · ${c.duration_ms} ms${c.metrics?` · ${c.metrics.total_model_calls} calls · ${c.metrics.child_runs} children · ${c.metrics.compaction_events ?? 0} compactions · ${c.metrics.summary_model_calls ?? 0} summary calls · ${c.metrics.estimated_input_total ?? '—'} est. input`:''}`;};$('comparison').innerHTML=`<p>${same?'Same dataset snapshot.':'Different dataset snapshots — results may not be directly comparable.'}</p><p>${esc(a.agent.name)} (${esc(a.agent.model)}) → ${esc(b.agent.name)} (${esc(b.agent.model)}) · ${a.passed}/${a.total} → ${b.passed}/${b.total}</p><details><summary>View agent and delegate configuration snapshots</summary><div class="fields-two"><pre class="compare-snapshot">${esc(JSON.stringify({agent:a.agent,delegates:a.delegates},null,2))}</pre><pre class="compare-snapshot">${esc(JSON.stringify({agent:b.agent,delegates:b.delegates},null,2))}</pre></div></details>`+ids.map(id=>`<div class="compare-row"><strong>${esc(id)}</strong><span>${esc(result(a,id))}</span><span>${esc(result(b,id))}</span></div>`).join('');}
$('compare-a').onchange=renderComparison;$('compare-b').onchange=renderComparison;
