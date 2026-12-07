/* NegoAgent v2: a view of committed, authorized server data. No financial formulas here. */
(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const REPLAY = window.__NEGO_REPLAY__ || null;
  const OFFLINE_TEMPLATE = REPLAY ? document.documentElement.cloneNode(true) : null;
  const params = new URLSearchParams(location.search);
  let bearer = params.get('token') || '';
  if (bearer && history.replaceState) history.replaceState(null, '', location.pathname + location.hash);
  // A migrated profile is local to this application; never retain old model credentials.
  try {
    for (const key of Object.keys(localStorage)) {
      if (/nego|quota|orca|model.*profile|connection.*profile/i.test(key)) {
        const raw = localStorage.getItem(key);
        if (raw && /api.?key|authorization|extra_headers|password/i.test(raw)) localStorage.removeItem(key);
      }
    }
  } catch (_) { /* Private/offline storage may be unavailable. */ }
  const S = {session:null,latest:null,sessions:[],selected:[],focus:null,cursor:null,event:null,
    events:[],series:{},chain:[],chainCursor:0,chainHasMore:false,cycleCauses:[],granularity:'cycle',search:'',agentLimit:30,live:!REPLAY,
    connected:false,polling:false,loading:false,refreshId:0,eventLive:true,seriesLive:true,
    connections:[],editingConnection:null,editingConnectionVersion:null,editingConnectionConfig:null,connectionReturn:null,intakeBindings:{},chainId:null,chainUntil:null,relationPage:null,graphPair:null,graphPositions:{},graphZoom:1,graphOffset:[0,0],replayTimer:null,replayAdvancing:false,
    config:null,validated:null,connectionId:null,draft:null,drafts:[],calls:[],callsSummary:null,eventPage:null,
    callsOwnerKind:'negotiation',callsCursor:0,callsOwner:'all',callsRequest:0,source:null,reference:null,scannedSeq:0,relations:[],pending:[],legacy:null};
  const COLORS = ['#087f80','#c47628','#526fb4','#9c568b'];
  const LABEL = {created:'待开始',running:'协商中',pause_requested:'本周期结束后暂停',paused:'已暂停',
    stopping:'结束中',cancelled:'已结束',completed:'已完成',failed:'失败，可检查恢复',interrupted:'中断，可恢复',
    offer:'提出报价',counter:'提出反报价',accepted:'对方接受 · 等待裁决',trade:'成交完成',rejected:'主动拒绝',
    blocked:'未成交：系统检查未通过',expired:'报价已过期',superseded:'报价已被替代',passed:'本周期等待',action:'提交动作',cycle_end:'周期已结算',
    request_started:'请求中',request_finished:'已回复 · 等待裁决',reply_received:'已回复 · 等待裁决',cycle_started:'周期请求开始',progress:'请求进度',cycle_aborted:'本周期未提交',initial:'初始账本',
    command:'运行命令',session_created:'场次已创建',request_timeout:'请求超时',invalid_format:'动作格式错误',
    counterparty_declined:'对方主动拒绝',budget_exceeded:'超出模型预算',utility_decrease:'模型收益会下降',
    insufficient_quota:'可出售配额不足',offer_expired:'报价已过期',stale_generation:'已取消的旧回复',
    confirmed:'已确认',estimated:'估算',unknown:'未知',success:'成功',timeout:'超时',parse_error:'解析失败',cancelled_call:'已取消'};
  const ERROR_HELP={connection_missing:'连接未配置或恢复待绑定。打开模型连接中心补填凭据，再在周期边界绑定企业；不会自动继续。',credentials_required:'凭据待提供。请在连接中心补填本次凭据。',live_disabled:'真实调用尚未就绪。请检查显式启用、凭据或本机无鉴权模式，以及请求额度。',rate_limited:'服务限流。检查连接并发和重试设置，稍后主动重试；这不是对方拒绝。',request_timeout:'模型请求超时，未形成有效动作。检查服务连接；本次尝试仍保留在费用账本。',transport_error:'模型服务连接中断。已提交账本保留，可检查连接后继续。',parse_error:'模型回复格式不符合协议。本次没有用规则替代模型；请查看尝试记录后再决定是否继续。',unknown_candidate_id:'模型选择了不存在的候选。本次未执行替代决策，账本未因该回复变化。',http_rejected:'模型服务拒绝了请求。请查看 HTTP 状态：401 通常需补填凭据，模型 ID 和额度也需向服务端核对。',connection_call_limit:'已达本地连接请求上限，下一次请求被阻止。请查看费用后明确调整额度；这不表示服务商余额为零。',call_budget_exceeded:'已达本地调用额度，下一次请求被阻止。检查次数和已知费用；未知费用不能当作零。',connection_cost_unknown:'存在未知费用，严格额度策略已暂停后续请求。核对服务商用量后再决定下一步。',connection_disabled:'连接已停用。请在连接中心明确启用或更换连接。'};
  const text = value => value === null || value === undefined ? '未知' : String(value);
  const num = value => value === null || value === undefined || value === '' ? null : Number.isFinite(Number(value)) ? Number(value) : null;
  const id = () => window.crypto?.randomUUID?.() || `ui-${Date.now()}-${Math.random().toString(16).slice(2)}`;
  const el = (tag, attrs={}, children=[]) => {
    const node = document.createElement(tag);
    for (const [key,value] of Object.entries(attrs)) {
      if (key === 'class') node.className = value;
      else if (key === 'text') node.textContent = text(value);
      else if (key.startsWith('on')) node.addEventListener(key.slice(2),value);
      else if (value !== null && value !== undefined) node.setAttribute(key,String(value));
    }
    for (const child of [children].flat()) if (child !== null && child !== undefined) node.append(child.nodeType ? child : document.createTextNode(String(child)));
    return node;
  };
  const svg = (tag, attrs={}, content=null) => {
    const node = document.createElementNS('http://www.w3.org/2000/svg',tag);
    for (const [key,value] of Object.entries(attrs)) node.setAttribute(key,String(value));
    if (content !== null) node.textContent = content;
    return node;
  };
  const replace = (target, children) => $(target).replaceChildren(...[children].flat().filter(Boolean));
  function notice(message,kind='info') { const node=$('notice'); node.textContent=message;node.className=`notice ${kind}`;node.hidden=!message; }
  function report(error) {const message=error?.message||String(error),advice=ERROR_HELP[error?.code];notice(`${message}${advice?'\n'+advice:''}`,'error');console.error(error);}
  async function api(path, body, options={}) {
    if (REPLAY) throw new Error('离线回放不执行运行或修改请求。');
    const headers = {...(bearer?{Authorization:`Bearer ${bearer}`} : {}),...(body!==undefined?{'Content-Type':'application/json'}:{})};
    const response = await fetch(`/api/v2${path}`,{method:body===undefined?'GET':'POST',headers,credentials:'same-origin',body:body===undefined?undefined:JSON.stringify(body),cache:'no-store',...options});
    if (!response.ok) {
      let value;try{value=await response.json();}catch(_){value={message:response.statusText};}
      const error = new Error(value.message || value.error?.message || value.error || `请求失败 (${response.status})`);
      error.code=value.code;error.details=value.errors||value.issues||value.details;error.status=response.status;throw error;
    }
    return response.json();
  }
  async function action(fn) { try { await fn(); } catch(error) { report(error); } }
  function connected(ok) { S.connected=ok;const node=$('connection-status');node.textContent=REPLAY?'离线回放 · 已保存数据':ok?'已连接本机服务':'连接中断 · 保留已提交数据';node.className=`status ${ok?'online':'offline'}`; }
  function sessionPath(suffix='') { return `/sessions/${encodeURIComponent(S.latest?.id || S.session?.id)}${suffix}`; }
  function agents(config=S.session?.config) { return config?.agents || []; }
  function metricsRows(session=S.session) { return session?.metrics?.agents || {}; }
  function isEnergy(config=S.session?.config) {return config?.model_version==='electricity_single_slot_v1';}
  function quantity(value,config=S.session?.config) {
    if(value===null||value===undefined)return '未知';if(!isEnergy(config))return String(value);
    const quantum=String(config.resource.quantity_quantum),parts=quantum.split('.'),digits=(parts[1]||'').length;
    try{const scaled=BigInt(value)*BigInt(parts.join('')),negative=scaled<0n,raw=(negative?-scaled:scaled).toString().padStart(digits+1,'0');return (negative?'-':'')+(digits?raw.slice(0,-digits)+'.'+raw.slice(-digits):raw);}catch(_){return '数量不可换算';}
  }
  function quantityLabel(value) {return `${quantity(value)} ${S.session?.config?.resource?.unit||'配额单位'}`;}
  function colorFor(aid) {let hash=0;for(const c of String(aid))hash=(hash*31+c.charCodeAt(0))>>>0;return ['#087f80','#ae5e18','#4569ac','#975084','#447b34','#8b6242','#725aaf','#1b718e'][hash%8];}
  function seqOf(point) { return Number(point.event_seq ?? point.seq ?? point.cursor ?? 0); }
  function cycleOf(point) { return Number(point.cycle ?? 0); }
  function snapVersion(snapshot) { return snapshot?.committed_state_version ?? snapshot?.state?.state_version ?? 0; }
  function latestSeq() { return Number(S.latest?.last_seq ?? S.latest?.latest_seq ?? 0); }
  function viewSeq() { return S.cursor ?? latestSeq(); }
  function initialSeq() { return Number(S.session?.initial_seq ?? S.latest?.initial_seq ?? REPLAY?.initial_seq ?? (REPLAY?.events||[]).find(e=>e.type==='initial')?.seq ?? 1); }
  function policyName(kind) { return ({rule:'旧规则',rule_concession:'规则',hybrid:'混合（候选＋模型）',model:'纯模型',pi:'纯模型',mock:'Mock 离线',scripted:'固定夹具',manual:'人工'})[kind]||kind||'未记录'; }
  function eventType(event) { return event?.type || 'unknown'; }
  function eventPayload(event) { return event?.payload || {}; }
  function requestLabel(event) {const ended=event&&(Number(event.cycle)<Number(S.session?.state?.cycle??-1)||ownEvents().some(e=>e.type==='cycle_end'&&Number(e.cycle)===Number(event.cycle)));return ended?'本周期已结算':LABEL[event?.type]||event?.payload?.status||event?.type||'状态未知';}
  function eventActors(event) {
    const p=eventPayload(event),a=p.submitted||{};
    return [...new Set([event.actor_id,p.from_id,p.to_id,p.buyer_id,p.seller_id,a.from_id,a.to_id,...Object.keys(p.before||{}),...Object.keys(p.after||{})].filter(Boolean))];
  }
  function ownEvents() { const rows=S.event&&!S.events.some(e=>e.seq===S.event.seq)?[...S.events,S.event]:S.events;return rows.filter(e=>(S.cursor===null||Number(e.seq)<=S.cursor)).sort((a,b)=>a.seq-b.seq); }
  function statusPill(value) { const node=$('run-status');node.textContent=LABEL[value]||value||'尚未建场';node.className=`pill ${value||''}`; }
  function updateControls() {
    const status=S.latest?.status,restricted=S.session?.authorization?.role==='agent';
    $('run-start').disabled=!!REPLAY||restricted||!['created'].includes(status);
    $('run-pause').disabled=!!REPLAY||restricted||status!=='running';
    $('run-step').disabled=!!REPLAY||restricted||!['created','paused','interrupted','failed'].includes(status);
    $('run-resume').disabled=!!REPLAY||restricted||!['paused','interrupted','failed'].includes(status);
    $('run-stop').disabled=!!REPLAY||restricted||!status||['cancelled','completed'].includes(status);
    for(const key of ['export-json','export-csv','export-html','calls-open','preview-open']) $(key).disabled=!S.session||(!!REPLAY&&key==='preview-open');
    $('new-scenario').disabled=!!REPLAY||restricted;
    $('nav-experiments').disabled=!!REPLAY||restricted;
    $('model-rebind-open').disabled=!!REPLAY||restricted||!agents(S.latest?.config).some(a=>['model','pi','hybrid'].includes(a.policy?.kind));
    $('connections-open').disabled=!!REPLAY||restricted;
    $('research-open').disabled=!S.session||restricted;
    for(const key of ['replay-first','replay-prev','replay-next','replay-play'])$(key).disabled=!S.session;
    $('replay-prev').disabled=!S.session||viewSeq()<=initialSeq();
    $('replay-next').disabled=!S.session||viewSeq()>=latestSeq();
    $('return-live').disabled=S.cursor===null&&S.seriesLive&&S.eventLive;
    $('return-live').textContent=REPLAY?'返回最终状态':'返回实时';
    statusPill(status);
  }
  function option(value,label,selected=false) { const node=el('option',{value,text:label});node.selected=selected;return node; }
  function renderSessionOptions() {
    const chosen=S.latest?.id;
    replace('session-select',[option('','选择或新建场次'),...S.sessions.map(row=>option(row.id,`${row.config?.name||row.name||row.scenario_name||'场次'} · ${String(row.id).slice(0,8)} · ${LABEL[row.status]||row.status}`,row.id===chosen))]);
    const left=$('compare-left').value,right=$('compare-right').value;
    for(const [target,value] of [['compare-left',left],['compare-right',right]]) replace(target,S.sessions.map((row,i)=>option(row.id,`${row.config?.name||row.name||'场次'} · ${String(row.id).slice(0,8)}`,row.id===value||!value&&i===(target==='compare-left'?0:1))));
    for(const select of document.querySelectorAll('.comparison-session')){const current=select.value;select.replaceChildren(option('','未创建或选择场次'),...S.sessions.map(row=>option(row.id,`${row.config?.name||row.name||'场次'} · ${row.id.slice(0,8)} · ${LABEL[row.status]||row.status}`,row.id===current)));}
  }
  async function loadSessions() {
    if(REPLAY){S.sessions=[REPLAY.session];renderSessionOptions();return;}
    const result=await api('/sessions');S.sessions=result.sessions||result;renderSessionOptions();
  }
  function offlinePoints(agentId) {
    const raw=REPLAY.series;
    let points=Array.isArray(raw)?raw:Array.isArray(raw?.[agentId])?raw[agentId]:raw?.[agentId]?.points||[];
    return points.filter(p=>(p.agent_id||agentId)===agentId).sort((a,b)=>seqOf(a)-seqOf(b));
  }
  function offlineSnapshot(atSeq=null) {
    let base=structuredClone(REPLAY.session);const rows={};let boundarySeq=0;
    // The export's final committed projection is authoritative at its own
    // boundary. Rebuilding it from series would add sample-only metadata and
    // could replace its full business-unit summary with a reduced event one.
    if(atSeq===null||Number(atSeq)===Number(REPLAY.session.last_seq))return base;
    if(atSeq!==null&&Array.isArray(REPLAY.snapshots)){
      const boundary=REPLAY.snapshots.filter(s=>Number(s.event_seq??s.seq??s.at_seq??0)<=atSeq).sort((a,b)=>Number(a.event_seq??a.seq??a.at_seq??0)-Number(b.event_seq??b.seq??b.at_seq??0)).at(-1);
      if(boundary){const snapshot=boundary.snapshot||boundary;boundarySeq=Number(boundary.event_seq??boundary.seq??boundary.at_seq??0);base={...base,...structuredClone(snapshot),config:base.config};}
      if(boundary&&boundarySeq===Number(atSeq)){base.selected_seq=Number(atSeq);return base;}
    }
    for(const a of agents(base.config)) {
      const points=offlinePoints(a.id).filter(p=>atSeq===null||seqOf(p)<=atSeq);
      const point=points.at(-1);if(point)rows[a.id]=point;
    }
    // Historical values are saved projections, never recomputed using client financial formulas.
    const visible=(REPLAY.events||[]).filter(e=>Number(e.seq)<=atSeq).sort((a,b)=>a.seq-b.seq);
    const bindings=Object.fromEntries(agents(base.config).map(a=>[a.id,{...a.policy}]));let mixed=false;
    for(const e of visible)if(e.type==='connection_rebound'&&bindings[e.actor_id]){const p=e.payload||{};for(const key of ['model','connection_id','connection_version','config_hash'])bindings[e.actor_id][key]=p[key];mixed=mixed||!!p.mixed_configuration;}
    base.model_bindings=bindings;base.mixed_configuration=mixed;
    const formal=visible.filter(e=>['initial','action','offer','counter','accepted','rejected','blocked','expired','superseded','trade','cycle_end','passed'].includes(e.type));
    const event=formal.filter(e=>Number(e.seq)>=boundarySeq).at(-1),summaryEvent=visible.filter(e=>Number(e.seq)>=boundarySeq&&(e.payload?.metrics?.summary||e.payload?.summary)).at(-1);
    const offers={};for(const e of visible){const p=e.payload||{};if(['offer','counter'].includes(e.type)){offers[e.offer_id]=p;if(p.parent_offer_id)delete offers[p.parent_offer_id];}else if(['trade','rejected','expired','superseded'].includes(e.type))delete offers[e.offer_id];}
    const accounts={};for(const [aid,p] of Object.entries(rows))accounts[aid]={quota:p.quota,...(p.comp_paid!==undefined?{comp_paid:p.comp_paid,comp_received:p.comp_received}:{})};
    // Restricted exports omit other firms' private samples; retain only their public
    // quota from the saved boundary, never copy a future private balance backwards.
    for(const [aid,p] of Object.entries(base.state?.accounts||{}))if(!accounts[aid])accounts[aid]={quota:p.quota};
    const summary=summaryEvent?.payload?.metrics?.summary||summaryEvent?.payload?.summary||base.metrics?.summary||null;
    const cycle=event?.cycle??base.state?.cycle??0,version=event?.state_version??base.state?.state_version??0;
    base.metrics={...base.metrics,agents:{...base.metrics?.agents,...rows},summary,cycle,state_version:version};
    base.state={...base.state,accounts,offers,cycle,state_version:version,trade_count:summary?.trade_count??null};base.selected_seq=atSeq;
    return base;
  }
  function eventTypeFilter() {return $('event-kind').value==='trade'?'trade':null;}
  function applyEventPage(page) {
    S.events=page.events||[];
    S.eventPage={from:Number(page.scanned_from??0),to:Number(page.scanned_to??page.next_cursor??viewSeq())};
  }
  async function getEvents({after=0,until=viewSeq(),tail=false,negotiation=null,limit=200,eventType=null}={}) {
    if(REPLAY) {
      let rows=(REPLAY.events||[]).filter(e=>Number(e.seq)>after&&(until===null||Number(e.seq)<=until));
      if(negotiation)rows=rows.filter(e=>e.payload?.negotiation_id===negotiation);
      if(eventType)rows=rows.filter(e=>e.type===eventType);
      const count=rows.length;rows=tail?rows.slice(-limit):rows.slice(0,limit);
      const more=count>rows.length,end=until??latestSeq(),cursor=!tail&&more?rows.at(-1).seq:end;
      return {events:rows,next_cursor:cursor,has_more:more,scanned_from:tail&&more?Number(rows[0].seq)-1:after,scanned_to:cursor};
    }
    const query=new URLSearchParams({after_seq:String(after),limit:String(limit)});
    if(until!==null)query.set('until_seq',String(until));if(tail)query.set('tail',String(limit));if(negotiation)query.set('negotiation_id',negotiation);
    if(eventType)query.set('event_type',eventType);
    return api(sessionPath(`/events?${query}`));
  }
  async function getSeries(agentId,{after=0,until=viewSeq(),tail=true}={}) {
    if(S.session?.authorization?.role==='agent'&&S.session.authorization.agent_id!==agentId)return {points:[],next_cursor:0,has_more:false,unavailable_reason:'not_authorized'};
    if(REPLAY){
      let points=offlinePoints(agentId).filter(p=>seqOf(p)>after||after===0&&seqOf(p)===0);
      points=points.filter(p=>(until===null||seqOf(p)<=until)&&(S.granularity==='cycle'?p.sample_kind!=='event_after':true));
      const all=points;points=tail?points.slice(-200):points.slice(0,200);
      return{points,next_cursor:seqOf(points.at(-1)||{}),has_more:!tail&&all.length>points.length};
    }
    const query=new URLSearchParams({agent_id:agentId,granularity:S.granularity,after_cursor:String(after),limit:'200'});
    if(until!==null)query.set('until_seq',String(until));if(tail)query.set('tail','200');
    return api(sessionPath(`/series?${query}`));
  }
  async function getRelations(until=S.cursor??latestSeq(),before=null) {
    if(!S.focus)return {events:[],pending:[]};
    if(REPLAY){const history=(REPLAY.events||[]).filter(e=>Number(e.seq)<=until);const matched=history.filter(e=>(before===null||Number(e.seq)<=before)&&['offer','counter','trade'].includes(e.type)&&eventActors(e).some(a=>S.selected.includes(a))),events=matched.slice(-50);const pending=Object.values(S.session?.state?.offers||{}).filter(o=>[o.from_id,o.to_id].some(a=>S.selected.includes(a))).map(o=>({...o,event_seq:o.event_seq??history.find(e=>e.offer_id===o.offer_id&&['offer','counter'].includes(e.type))?.seq}));return {events,pending:pending.slice(0,100),has_more:matched.length>events.length,next_cursor:events[0]?.seq-1,until_seq:until};}
    const allowed=S.session?.authorization?.role==='agent'?S.selected.filter(a=>a===S.session.authorization.agent_id):S.selected;
    const values=await Promise.all(allowed.map(a=>api(sessionPath(`/relations?agent_id=${encodeURIComponent(a)}&until_seq=${until}&limit=50${before===null?'':'&before_seq='+before}`))));
    const events=new Map(),pending=new Map();for(const value of values){for(const e of value.events||[])events.set(e.seq,e);for(const o of value.pending||[])pending.set(o.offer_id,o);}
    const rows=[...events.values()].sort((a,b)=>a.seq-b.seq).slice(-100);return {events:rows,pending:[...pending.values()].slice(-100),has_more:values.some(v=>v.has_more)||events.size>100,next_cursor:rows[0]?.seq-1,until_seq:until};
  }
  async function refreshRelations(until=S.cursor??latestSeq(),request=S.refreshId) {const result=await getRelations(until);if(request!==S.refreshId)return false;S.relations=result.events;S.pending=result.pending;S.relationPage=result;return true;}
  async function refreshSeries(options={}) {
    const request=S.refreshId,selection=S.selected.join('\u0000');
    const result=await Promise.all(S.selected.map(async aid=>[aid,await getSeries(aid,options)]));
    if(request!==S.refreshId||selection!==S.selected.join('\u0000'))return false;
    S.series=Object.fromEntries(result);return true;
  }
  async function catchUpEvents(after,until,request) {
    let cursor=after,kept=[...S.events],from=S.eventPage?.from??0;
    if(until-after>200){$('connection-status').textContent=`正在补齐已提交事件 ${after} → ${until}`;}
    while(cursor<until){
      const page=await getEvents({after:cursor,until,limit:200,eventType:eventTypeFilter()});
      if(request!==S.refreshId)return null;
      const unique=new Map(kept.map(e=>[Number(e.seq),e]));
      for(const event of page.events||[])if(Number(event.seq)<=until)unique.set(Number(event.seq),event);
      const ordered=[...unique.values()].sort((a,b)=>a.seq-b.seq);
      if(ordered.length>200)from=Math.max(from,Number(ordered[ordered.length-201].seq));
      kept=ordered.slice(-200);
      const next=Math.min(until,Number(page.next_cursor));
      if(!Number.isFinite(next)||next<=cursor)throw new Error('增量事件游标未前进；保留上次完整提交画面。');
      cursor=next;
    }
    return {events:kept,next_cursor:cursor,scanned_from:from,scanned_to:cursor};
  }
  async function chooseSession(sessionId) {
    if(!sessionId)return;
    stopReplay();const request=++S.refreshId;S.loading=true;S.cursor=null;S.event=null;S.decisionEvidence=null;S.chain=[];S.chainId=null;S.graphPair=null;S.graphPositions={};S.events=[];S.eventPage=null;S.series={};S.relations=[];S.pending=[];S.eventLive=true;S.seriesLive=true;
    let snapshot;
    try{snapshot=REPLAY?offlineSnapshot():await api(`/sessions/${encodeURIComponent(sessionId)}`);}catch(error){if(request===S.refreshId)S.loading=false;throw error;}
    if(request!==S.refreshId)return;
    S.session=snapshot;S.latest=snapshot;S.focus=snapshot.authorization?.agent_id||agents()[0]?.id||null;S.selected=S.focus?[S.focus]:[];
    const [eventResult,seriesResult]=await Promise.all([getEvents({tail:true,until:latestSeq(),eventType:eventTypeFilter()}),Promise.all(S.selected.map(async aid=>[aid,await getSeries(aid,{until:latestSeq()})]))]);
    if(request!==S.refreshId)return;
    applyEventPage(eventResult);S.scannedSeq=eventResult.next_cursor??latestSeq();S.series=Object.fromEntries(seriesResult);S.loading=false;await refreshRelations(undefined,request);if(request!==S.refreshId)return;renderAll();renderSessionOptions();connected(true);notice('');await refreshReference();
  }
  async function poll() {
    if(REPLAY||S.polling||!S.latest||S.loading)return;
    S.polling=true;const pollingRequest=S.refreshId;
    try {
      const snapshot=await api(sessionPath());if(pollingRequest!==S.refreshId)return;connected(true);
      const previous=latestSeq(),until=Number(snapshot.last_seq??snapshot.latest_seq??0);
      if(S.cursor!==null){S.latest=snapshot;renderSummary();updateControls();return;}
      if(previous!==until||S.eventLive&&S.scannedSeq<until){
        const request=S.refreshId;
        const [eventResult,seriesResult,relationsResult]=await Promise.all([
          S.eventLive?catchUpEvents(S.scannedSeq,until,request):Promise.resolve(null),
          S.seriesLive?Promise.all(S.selected.map(async aid=>[aid,await getSeries(aid,{until})])):Promise.resolve(null),getRelations(until)]);
        if(request!==S.refreshId||S.cursor!==null)return;
        S.latest=snapshot;S.session=snapshot;if(eventResult){applyEventPage(eventResult);S.scannedSeq=eventResult.next_cursor;}if(seriesResult)S.series=Object.fromEntries(seriesResult);S.relations=relationsResult.events;S.pending=relationsResult.pending;S.relationPage=relationsResult;
        connected(true);renderAll();
      } else {S.latest=snapshot;S.session=snapshot;renderSummary();updateControls();}
      if(S.reference?.status==='waiting')await refreshReference();
    }catch(error){connected(false);if(error.status===401)notice('访问凭据已失效，请从桌面入口重新打开。已显示数据保持在上次提交边界。','warn');}
    finally{S.polling=false;}
  }
  function renderSummary() {
    const session=S.session;if(!session)return;
    const summary=session.metrics?.summary||{};
    $('session-meta').textContent=`${session.config?.resource?.delivery_slot||'交付时段未知'} · ${session.config?.protocol_version||'协议未知'} · ID ${session.id} · ${S.cursor===null?session.reason||'':'历史指标已固定，最新引擎状态单独显示'}`;
    $('kpi-shortage').textContent=quantity(summary.shortage);
    $('kpi-gain').textContent=text(summary.utility_gain);
    $('kpi-trades').textContent=text(summary.trade_count);
    $('kpi-resource-unit').textContent=session.config?.resource?.unit||'单位未知';
    $('kpi-utility-unit').textContent=session.config?.utility_unit||'单位未知';
    $('cursor-label').textContent=S.cursor===null?(REPLAY?'保存的最终状态':'正在查看实时已提交状态'):`历史 · ${S.cursor===initialSeq()?'初始账本 · ':''}事件 #${S.cursor} · 距最新 ${latestSeq()-S.cursor} 条`;
    const kinds=[...new Set(agents().map(a=>policyName(a.policy?.kind)))];
    $('strategy-summary').textContent=`本场方式：${kinds.join(' / ')}。${agents().every(a=>!['hybrid','model','pi'].includes(a.policy?.kind))?'当前为离线规则或测试方式，不调用真实模型。':'模型连接与逐次 API 费用可在连接中心和费用账本核对。'}${session.mixed_configuration?' 此时间前已显式更换连接或模型配置；本场属于混合配置条件。':''}`;
    const recent=ownEvents().at(-1);
    $('activity-summary').textContent=recent?`截至此处：${eventTitle(recent)}。${eventDescription(recent)}`:'尚未建场。使用离线规则示例，或配置企业后检查并预览。';
    $('cycle-label').textContent=`周期 ${session.state?.cycle??session.metrics?.cycle??'—'}`;
    $('latest-label').textContent=`最新已结算周期 ${S.latest?.state?.cycle??'—'} · 状态版本 ${snapVersion(S.latest)}${S.latest?.updated_at?' · '+new Date(S.latest.updated_at).toLocaleTimeString():''}`;
    updateControls();
  }
  function renderAgents() {
    const rows=metricsRows(),query=$('agent-search').value.trim().toLocaleLowerCase();
    let list=agents().filter(a=>`${a.id} ${a.name}`.toLocaleLowerCase().includes(query));
    if($('only-shortage').checked)list=list.filter(a=>num(rows[a.id]?.shortage)>0);
    list.sort((a,b)=>$('agent-sort').value==='id'?a.id.localeCompare(b.id):(num(rows[b.id]?.shortage)||0)-(num(rows[a.id]?.shortage)||0)||a.id.localeCompare(b.id));
    $('agent-count').textContent=`${list.length} / ${agents().length} 家`;
    const recent=ownEvents().filter(e=>/request|progress|reply_received/.test(e.type));
    replace('agent-list',list.slice(0,S.agentLimit).map(a=>{
      const row=rows[a.id]||{},check=el('input',{type:'checkbox','aria-label':`比较 ${a.id} ${a.name}`});check.checked=S.selected.includes(a.id);
      check.addEventListener('change',()=>action(async()=>{
        if(check.checked){if(S.selected.length>=4){check.checked=false;notice('最多比较 4 家企业。请先取消一个选择。','warn');return;}S.selected.push(a.id);}
        else{if(S.selected.length===1){check.checked=true;return;}S.selected=S.selected.filter(v=>v!==a.id);if(S.focus===a.id)S.focus=S.selected[0];}
        const request=++S.refreshId;await Promise.all([refreshSeries({until:viewSeq()}),refreshRelations(viewSeq(),request)]);if(request!==S.refreshId)return;renderAll();
      }));
      const button=el('button',{type:'button',onclick:()=>action(()=>selectAgent(a.id))},[
        el('span',{class:'agent-head'},[el('span',{class:'agent-id',text:a.id}),el('span',{class:'agent-name',text:a.name,title:a.name})]),
        el('span',{class:'agent-numbers'},[el('span',{text:`持有 ${quantityLabel(row.quota)}`}),el('span',{class:'agent-shortage',text:`缺口 ${quantity(row.shortage)}`})])]);
      const request=recent.filter(e=>e.actor_id===a.id).at(-1);
      const binding=S.session?.model_bindings?.[a.id]||a.policy||{};
      button.append(el('span',{class:'agent-policy',text:`${policyName(binding.kind||a.policy?.kind)}${binding.model?' · '+binding.model:''}${binding.connection_version?' · 连接v'+binding.connection_version:''}`,title:`策略 ${binding.strategy_version||a.policy?.strategy_version||'未记录'}；连接 ${binding.connection_id||'不适用'}`}));
      if(request)button.append(el('span',{class:'agent-request',text:requestLabel(request)}));
      return el('div',{class:`agent-row ${S.focus===a.id?'focus':''}`},[check,button]);
    }));
    $('agent-empty').hidden=list.length>0;$('agent-empty').textContent=agents().length?'没有匹配的企业。':'新建场景后在此选择企业。';
    $('agent-more').hidden=list.length<=S.agentLimit;
  }
  async function selectAgent(agentId) {
    const request=++S.refreshId;
    S.focus=agentId;if(!S.selected.includes(agentId))S.selected=[agentId];
    await Promise.all([refreshSeries({until:viewSeq()}),refreshRelations(viewSeq(),request)]);if(request!==S.refreshId)return;renderAll();
  }
  function renderGraph() {
    const graph=$('relationship-graph');graph.replaceChildren();
    const defs=svg('defs');for(const [name,color] of [['message','#427bc4'],['resource','#087f80'],['compensation','#ae5e18']]){const marker=svg('marker',{id:`arrow-${name}`,viewBox:'0 0 10 10',refX:10,refY:5,markerWidth:7,markerHeight:7,orient:'auto-start-reverse'});marker.append(svg('path',{d:'M 0 0 L 10 5 L 0 10 z',fill:color}));defs.append(marker);}graph.append(defs);
    const all=new Map([...ownEvents(),...S.relations].filter(e=>['offer','counter','trade'].includes(e.type)&&Number(e.seq)<=viewSeq()).map(e=>[String(e.seq),e]));
    for(const o of S.pending){if(Number(o.event_seq)>viewSeq())continue;if(![...all.values()].some(e=>e.offer_id===o.offer_id&&['offer','counter'].includes(e.type)))all.set(`pending:${o.offer_id}`,{type:o.parent_offer_id?'counter':'offer',seq:o.event_seq,cycle:o.created_cycle,actor_id:o.from_id,offer_id:o.offer_id,payload:o,pending:true});}
    const rel=[...all.values()].sort((a,b)=>Number(a.seq)-Number(b.seq)),groups=new Map();
    for(const e of rel){const p=e.payload||{},members=[p.from_id||p.seller_id,p.to_id||p.buyer_id].filter(Boolean).sort();if(members.length!==2)continue;const key=members.join('\u0000');if(!groups.has(key))groups.set(key,{key,members,events:[],chains:new Set(),messages:0,trades:0,pending:0});const group=groups.get(key);group.events.push(e);if(p.negotiation_id)group.chains.add(p.negotiation_id);if(e.type==='trade')group.trades++;else group.messages++;}
    for(const o of S.pending){const group=groups.get([o.from_id,o.to_id].sort().join('\u0000'));if(group)group.pending++;}
    const firms=agents(),large=firms.length>10;let ids=firms.map(a=>a.id);
    if(large){const neighbors=new Set(S.selected);for(const group of groups.values())if(group.members.some(a=>S.selected.includes(a)))group.members.forEach(a=>neighbors.add(a));ids=[...S.selected,...firms.map(a=>a.id).filter(a=>neighbors.has(a)&&!S.selected.includes(a))].slice(0,12);}
    const shown=[...groups.values()].filter(g=>g.members.every(a=>ids.includes(a))).slice(-18),omitted=groups.size-shown.length;
    $('graph-context').textContent=`全部 ${firms.length} 家 · 展示 ${ids.length} 家 / ${shown.length} 对关系 · 本窗口省略 ${omitted} 对${S.relationPage?.has_more?' · 还有较早关系可加载':''}`;
    const root=svg('g',{transform:`translate(${S.graphOffset[0]} ${S.graphOffset[1]}) scale(${S.graphZoom})`});graph.append(root);
    ids.forEach((aid,i)=>{if(!S.graphPositions[aid]){const angle=2*Math.PI*i/Math.max(ids.length,1)-Math.PI/2;S.graphPositions[aid]=ids.length===2?[i?570:190,140]:[380+Math.cos(angle)*265,140+Math.sin(angle)*92];}});
    const coords=S.graphPositions;
    shown.forEach(group=>{
      const layers=[];
      for(const type of ['message','resource','compensation']){const event=group.events.filter(e=>(e.type==='trade')===(type!=='message')).at(-1);if(event)layers.push({event,type});}
      for(const {event,type} of layers){const p=event.payload,from=type==='resource'?p.seller_id:type==='compensation'?p.buyer_id:p.from_id,to=type==='resource'?p.buyer_id:type==='compensation'?p.seller_id:p.to_id;
      const [x1,y1]=coords[from],[x2,y2]=coords[to],dx=x2-x1,dy=y2-y1,len=Math.hypot(dx,dy)||1,bend=type==='message'?-23:type==='resource'?10:30,cx=(x1+x2)/2-dy/len*bend,cy=(y1+y2)/2+dx/len*bend;
      // Intersect each curve tangent with the actual rectangular node boundary.
      const clip=(x,y,tx,ty)=>{const vx=tx-x,vy=ty-y,scale=Math.min(56/Math.max(Math.abs(vx),.001),(vy>=0?29:22)/Math.max(Math.abs(vy),.001)),length=Math.hypot(vx,vy)||1;return [x+vx*scale+vx/length*7,y+vy*scale+vy/length*7];};
      const start=clip(x1,y1,cx,cy),end=clip(x2,y2,cx,cy),stroke={resource:'#087f80',message:'#427bc4',compensation:'#ae5e18'}[type];
      const path=svg('path',{d:`M${start[0]},${start[1]} Q${cx},${cy} ${end[0]},${end[1]}`,fill:'none',stroke,'stroke-width':S.graphPair===group.key?3.5:1.8,'stroke-dasharray':type==='message'?'5 4':type==='compensation'?'2 5':'','marker-end':`url(#arrow-${type})`,tabindex:0,role:'button','aria-label':`${group.members.join('与')}：${type==='resource'?'已成交资源':type==='compensation'?'补偿':'报价消息'}，最新此类事件${event.seq}`});
      const activate=()=>{S.graphPair=group.key;renderGraph();};path.addEventListener('click',activate);path.addEventListener('keydown',e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();activate();}});root.append(path);
      if(ids.length<=2||S.graphPair===group.key)root.append(svg('text',{x:cx,y:cy-7,'text-anchor':'middle','font-size':12,class:'edge-label'},type==='resource'?`成交 ${quantityLabel(p.qty)}`:type==='compensation'?`补偿 ${p.comp}`:`消息 ${LABEL[event.type]||event.type}`));}
    });
    const rows=metricsRows();ids.forEach(aid=>{
      const a=firms.find(a=>a.id===aid),[x,y]=coords[aid],row=rows[aid]||{},g=svg('g',{tabindex:0,role:'button','aria-label':`${aid} ${a?.name||''}，持有${quantityLabel(row.quota)}，距生产目标还差${quantityLabel(row.shortage)}`,'data-agent-id':aid});
      g.append(svg('rect',{x:x-56,y:y-22,width:112,height:51,rx:10,fill:S.focus===aid?'#e4f5f1':'#f4f7fa',stroke:colorFor(aid),'stroke-width':S.selected.includes(aid)?2.5:1}));
      const name=a?.name||aid;g.append(svg('text',{x,y:y-5,'text-anchor':'middle','font-size':11,'font-weight':650,fill:'#254552'},name.length>10?name.slice(0,9)+'…':name));
      g.append(svg('text',{x,y:y+13,'text-anchor':'middle','font-size':11,fill:'#526978'},`${aid} · ${quantity(row.quota)}`));g.append(svg('title',{},`${name}（${aid}）· ${policyName(a?.policy?.kind)} · ${quantityLabel(row.quota)}`));
      let drag=null,moved=false;g.addEventListener('pointerdown',e=>{drag=[e.clientX,e.clientY,...coords[aid]];moved=false;g.setPointerCapture(e.pointerId);});g.addEventListener('pointermove',e=>{if(!drag)return;const scale=760/graph.getBoundingClientRect().width/S.graphZoom,dx=(e.clientX-drag[0])*scale,dy=(e.clientY-drag[1])*scale;moved=moved||Math.abs(dx)+Math.abs(dy)>4;coords[aid]=[drag[2]+dx,drag[3]+dy];g.setAttribute('transform',`translate(${dx} ${dy})`);});g.addEventListener('pointerup',()=>{drag=null;if(moved)renderGraph();});
      g.addEventListener('click',()=>{if(!moved)action(()=>selectAgent(aid));});g.addEventListener('keydown',e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();action(()=>selectAgent(aid));}else if(e.key.startsWith('Arrow')){e.preventDefault();const p=coords[aid];p[e.key==='ArrowLeft'||e.key==='ArrowRight'?0:1]+=e.key==='ArrowLeft'||e.key==='ArrowUp'?-10:10;renderGraph();graph.querySelector(`[data-agent-id="${CSS.escape(aid)}"]`)?.focus();}});root.append(g);
    });
    if(!ids.length)root.append(svg('text',{x:380,y:140,'text-anchor':'middle',fill:'#647586'},'使用离线示例或创建场次后，查看企业协商关系'));
    const selected=groups.get(S.graphPair),list=selected?[selected]:shown;
    replace('graph-text',list.length?list.map(group=>el('div',{class:'relation-group'},[
      el('button',{text:`${group.members.join(' ↔ ')} · ${group.messages} 条消息 / ${group.pending} 待回应 / ${group.trades} 成交`,onclick:()=>{S.graphPair=S.graphPair===group.key?null:group.key;renderGraph();}}),
      ...(selected?[...group.chains].map(chain=>el('button',{class:'quiet',text:`打开议价链 ${chain}`,onclick:()=>action(()=>openChain(chain))})):[]),
      ...(selected?group.events.slice(-8).map(e=>{const p=e.payload;return el('button',{class:'quiet',onclick:()=>action(()=>selectGraphEvent(e)),text:e.type==='trade'?`#${e.seq} 资源 ${p.seller_id} → ${p.buyer_id} ${quantityLabel(p.qty)}；补偿 ${p.buyer_id} → ${p.seller_id} ${p.comp}`:`#${e.seq} 消息 ${p.from_id} → ${p.to_id} · ${LABEL[e.type]}`});}):[])
    ])):el('span',{class:'small muted',text:'当前所选企业在此时间位置没有可见报价或成交。可选择其他企业或推进协商。'}));
    $('relations-earlier').hidden=!S.relationPage?.has_more;
  }
  async function selectGraphEvent(event) {if(!Number.isFinite(Number(event.seq)))throw new Error('该历史报价未记录事件关联，不能猜测其时间位置。');const request=++S.refreshId;if(event.pending&&!REPLAY){const original=await api(sessionPath(`/events/${event.seq}`));if(request!==S.refreshId)return;await selectEvent(original);}else await selectEvent(event);}
  function stopReplay() {if(S.replayTimer)clearInterval(S.replayTimer);S.replayTimer=null;$('replay-play').textContent='播放回放';}
  async function moveReplay(direction) {
    if(S.replayAdvancing||!S.session)return;S.replayAdvancing=true;
    const request=S.refreshId,seq=viewSeq();
    try{const page=await getEvents(direction<0?{until:seq-1,tail:true,limit:200}:{after:seq,until:latestSeq(),limit:200});if(request!==S.refreshId)return;
      const event=direction<0?page.events.at(-1):page.events[0];if(event)await selectEvent(event,{preserveSelection:true,keepPlayback:true});else stopReplay();
    }finally{S.replayAdvancing=false;}
  }
  async function firstReplay() {const request=++S.refreshId,event=REPLAY?(REPLAY.events||[]).find(e=>e.seq===initialSeq()):await api(sessionPath(`/events/${initialSeq()}`));if(request!==S.refreshId)return;if(event)await selectEvent(event,{preserveSelection:true});}
  async function toggleReplay() {if(S.replayTimer){stopReplay();return;}if(viewSeq()>=latestSeq())await firstReplay();S.replayTimer=setInterval(()=>action(()=>moveReplay(1)),900);$('replay-play').textContent='暂停回放';}
  async function openChain(negotiation) {
    stopReplay();const request=++S.refreshId,until=viewSeq();S.cursor=until;S.eventLive=false;S.seriesLive=false;S.chainId=negotiation;S.chainUntil=until;
    const result=await getEvents({negotiation,until,limit:100});if(request!==S.refreshId)return;
    S.chain=result.events;S.chainCursor=result.next_cursor;S.chainHasMore=result.has_more;renderTimeline();renderSummary();workspaceView('negotiation');
  }
  function renderTimeline() {
    const chain=$('negotiation-chain');chain.hidden=false;
    const rows=(S.chainId?S.chain:ownEvents().filter(e=>['offer','counter','accepted','trade','blocked','rejected','expired'].includes(e.type)).slice(-30)).filter(e=>Number(e.seq)<=viewSeq()),participants=[...new Set(rows.flatMap(e=>[e.payload?.from_id,e.payload?.to_id]).filter(Boolean))].sort();
    chain.replaceChildren(el('h3',{text:S.chainId?`议价时间线 · ${S.chainId}`:'近期协商 · 选择事件可聚焦一条议价链'}),el('p',{class:'small muted',text:`仅显示截至事件 #${viewSeq()} 的真实记录${S.chainId?'':'，当前事件窗口最近30条业务事件'}。接受是意向，系统检查通过后才成交。`}));
    if(!rows.length){chain.append(el('p',{class:'empty small',text:S.chainId?'当前授权范围和时间位置没有可见链记录。':'选择一条关系、报价或成交，查看双方如何提出条件、还价和回应。'}));return;}
    const offers=new Map(rows.filter(e=>['offer','counter'].includes(e.type)).map(e=>[e.offer_id,e]));
    for(const e of rows){
      const p=e.payload||{},system=!['offer','counter','action','accepted','rejected'].includes(e.type),actor=e.type==='accepted'||e.type==='rejected'?e.actor_id:p.from_id||e.actor_id;
      const card=el('article',{class:`timeline-card ${system?'system':actor===participants[0]?'left':'right'} ${e.type}`, 'data-event-seq':e.seq});
      card.append(el('button',{class:'timeline-title',text:`#${e.seq} · 周期 ${e.cycle} · ${LABEL[e.type]||e.type}`,onclick:()=>action(()=>selectEvent(e,{preserveSelection:true}))}));
      if(p.from_id&&p.to_id)card.append(el('p',{class:'small',text:`消息：${['accepted','rejected'].includes(e.type)?`${e.actor_id} → ${p.from_id}`:`${p.from_id} → ${p.to_id}`}`}));
      if(p.qty!==undefined)card.append(el('p',{text:`数量 ${quantityLabel(p.qty)} · 总补偿 ${text(p.comp)} ${S.session.config.money.unit} · 单价 ${p.unit_price_per_kwh??'见条款'} ${isEnergy()?'元/kWh':''} · 有效至周期 ${text(p.valid_until_cycle)}`}));
      if(p.buyer_id&&p.seller_id)card.append(el('p',{class:'small',text:`配额 ${p.seller_id} → ${p.buyer_id}；补偿 ${p.buyer_id} → ${p.seller_id}`}));
      if(e.type==='counter'){
        const parent=offers.get(p.parent_offer_id)?.payload;
        card.append(el('p',{class:'term-change',text:parent?`相对父报价 ${p.parent_offer_id}：数量 ${quantity(parent.qty)} → ${quantityLabel(p.qty)}；总补偿 ${parent.comp} → ${p.comp}；有效至 ${parent.valid_until_cycle} → ${p.valid_until_cycle}`:`父报价 ${p.parent_offer_id||'未记录'} 未在本页授权记录中；不推断条款变化。`}));
      }
      const reason=p.response_reason||p.reason||p.submitted?.reason;
      if(reason)card.append(el('section',{class:'evidence-block'},[el('strong',{text:'企业助手的公开解释'}),el('p',{text:reason})]));
      if(e.type==='trade')card.append(el('section',{class:'evidence-block ledger'},[el('strong',{text:'按账本计算的影响'}),el('p',{text:`单笔 ΔU ${Object.entries(p.delta_utility||{}).map(([a,v])=>a+' '+v).join('；')||'未记录'}；总效用变化 ${text(p.delta_welfare)}。点击此卡查看交易前后精确值。`})]));
      if(['accepted','trade','blocked','rejected','expired','superseded','passed'].includes(e.type))card.append(el('section',{class:'evidence-block ruling'},[el('strong',{text:'系统裁决 / 记录状态'}),el('p',{text:e.type==='accepted'?'已接受，等待系统检查；账本尚未变化。':e.type==='trade'?'本笔成交已记录；配额与补偿按交易前后值变化。':`${p.message||LABEL[p.code]||LABEL[e.type]||'原因未记录'}。本条记录未改变账本。`})]));
      if(/request|reply|progress|aborted/.test(e.type))card.append(el('p',{class:'small',text:'这是技术过程，不表示对方拒绝，也不产生交易。'}));
      chain.append(card);
    }
    if(S.chainHasMore)chain.append(el('button',{class:'quiet',text:'下一页议价链（最多 100 条）',onclick:()=>action(async()=>{const request=++S.refreshId,negotiation=S.chainId,until=S.chainUntil;const result=await getEvents({negotiation,after:S.chainCursor,until,limit:100});if(request!==S.refreshId||negotiation!==S.chainId)return;S.chain=result.events;S.chainCursor=result.next_cursor;S.chainHasMore=result.has_more;renderTimeline();})}));
  }
  function chartDescriptors() { const config=S.session?.config||{};return[
    {target:'chart-resource',title:isEnergy()?'电量 · 当前持有':'资源 · 当前配额',unit:config.resource?.unit||'单位未知',main:isEnergy()?'energy_kwh':'quota',refs:isEnergy()?[['max_energy','需求上限'],['target_energy','软目标'],['hard_min_energy','硬保底']]:[['d','需求上限'],['m','生产目标配额']],note:'配额是同一交付时段的资源权利；缺口以软目标计算，硬保底单独检查。'},
    {target:'chart-bill',title:'配额费用（模型账单）',unit:config.money?.unit||'单位未知',main:'bill',refs:[['B','预算上限']],note:'基础费＋已付补偿−已收补偿；支出和收入分别累计，账单不按周期累加。'},
    {target:'chart-utility',title:'方案价值（模型效用 U）',unit:config.utility_unit||'单位未知',main:'utility',refs:[['utility_gain','相比起点改善']],note:'当前偏好模型的估值，不是实际利润；固定场景逐笔弱 IR 下持平或上升。'}];}
  function tickLabel(value) { return Math.abs(value)>=1000000?`${(value/1000000).toFixed(1)}M`:Math.abs(value)>=10000?`${(value/1000).toFixed(1)}k`:Number(value.toFixed(2)).toString(); }
  function renderCharts() {
    $('chart-subtitle').textContent=S.selected.length?`${S.selected.join(' / ')} · ${S.granularity==='cycle'?'初始点与每个已结算周期末':'已提交的逐笔变化与周期边界'} · 点击点可追溯`:'选中任意企业，同时查看三组历史趋势。';
    replace('chart-legend',S.selected.map((aid,i)=>el('span',{class:'legend-item'},[el('i',{class:'legend-dot',style:`background:${colorFor(aid)}`}),el('span',{text:`${aid} ${agents().find(a=>a.id===aid)?.name||''}`}),...(S.selected.length>1?[el('button',{'aria-label':`移除比较 ${aid}`,text:'×',onclick:()=>action(async()=>{const request=++S.refreshId;S.selected=S.selected.filter(v=>v!==aid);if(S.focus===aid)S.focus=S.selected[0];await refreshSeries({until:S.cursor??latestSeq()});if(request!==S.refreshId)return;await refreshRelations(undefined,request);if(request!==S.refreshId)return;renderAll();})})]:[])])));
    const all=S.selected.flatMap(a=>S.series[a]?.points||[]),minimum=all.length?Math.min(...all.map(seqOf)):0,maximum=all.length?Math.max(...all.map(seqOf)):0;
    $('series-window-label').textContent=all.length?`事件 ${minimum}—${maximum} · 每家最多 200 点${S.seriesLive?' · 最新窗口':''}`:'暂无已提交历史点';
    $('series-earlier').disabled=!all.length||minimum<=1;
    $('series-later').disabled=!all.length||maximum>=viewSeq();
    for(const descriptor of chartDescriptors())drawChart(descriptor);
    renderMetricTable();
  }
  function drawChart(descriptor) {
    const {target,title,unit,main,refs,note}=descriptor,container=$(target);container.replaceChildren(el('div',{class:'chart-title'},[title,el('span',{text:unit})]));
    const datasets=S.selected.map((aid,i)=>({aid,color:colorFor(aid),points:S.series[aid]?.points||[]}));
    const points=datasets.flatMap(d=>d.points);
    if(!points.length){container.append(el('p',{class:'empty small',text:'暂无可见的已提交指标；缺失数据不替代为零。'}));return;}
    const width=740,height=175,pad={left:58,right:16,top:14,bottom:28};
    const xValue=p=>S.granularity==='cycle'?cycleOf(p):seqOf(p);
    let xmin=Math.min(...points.map(xValue)),xmax=Math.max(...points.map(xValue));if(S.granularity==='event'&&S.cursor!==null)xmax=Math.max(xmax,S.cursor);if(xmin===xmax)xmax=xmin+1;
    const values=datasets.flatMap(d=>d.points.flatMap(p=>[main,...refs.map(r=>r[0])].map(k=>num(p[k])).filter(v=>v!==null)));
    if(!values.length){container.append(el('p',{class:'empty small',text:'当前授权范围没有可绘制数值。'}));return;}
    let ymin=Math.min(0,...values),ymax=Math.max(...values);if(ymax===ymin)ymax=ymin+1;const margin=(ymax-ymin)*.08;ymax+=margin;if(ymin<0)ymin-=margin;
    const x=v=>pad.left+(v-xmin)/(xmax-xmin)*(width-pad.left-pad.right),y=v=>height-pad.bottom-(v-ymin)/(ymax-ymin)*(height-pad.top-pad.bottom);
    const root=svg('svg',{viewBox:`0 0 ${width} ${height}`,role:'group','aria-label':`${title}，单位${unit}，${S.granularity==='cycle'?'周期':'事件'}${xmin}至${xmax}`});
    for(let i=0;i<4;i++){const v=ymin+(ymax-ymin)*i/3;root.append(svg('line',{x1:pad.left,y1:y(v),x2:width-pad.right,y2:y(v),stroke:'#e6edf1','stroke-width':1}));root.append(svg('text',{x:pad.left-9,y:y(v)+3,'text-anchor':'end','font-size':9,fill:'#7b8b98'},tickLabel(v)));}
    const xticks=[xmin,Math.round((xmin+xmax)/2),xmax];for(const v of [...new Set(xticks)])root.append(svg('text',{x:x(v),y:height-9,'text-anchor':'middle','font-size':9,fill:'#7b8b98'},String(v)));
    function pathFor(rows,key){let path='',last=null;for(const p of rows){const value=num(p[key]);if(value===null){last=null;continue;}const px=x(xValue(p)),py=y(value);path+=last?` H${px} V${py}`:` M${px},${py}`;last=p;}if(last&&S.granularity==='event'&&S.cursor!==null&&xValue(last)<S.cursor)path+=` H${x(S.cursor)}`;return path;}
    for(const dataset of datasets){
      for(let r=0;r<refs.length;r++){const [key,label]=refs[r],path=pathFor(dataset.points,key);if(path){const line=svg('path',{d:path,fill:'none',stroke:dataset.color,'stroke-opacity':.46,'stroke-width':1.2,'stroke-dasharray':r===0?'5 4':'2 4'});line.append(svg('title',{},`${dataset.aid} ${label}`));root.append(line);}}
      root.append(svg('path',{d:pathFor(dataset.points,main),fill:'none',stroke:dataset.color,'stroke-width':2}));
      dataset.points.forEach((p,i)=>{
        const value=num(p[main]);if(value===null)return;
        const selected=S.cursor!==null&&seqOf(p)===S.cursor;
        const point=svg('circle',{cx:x(xValue(p)),cy:y(value),r:selected?4.5:2.5,fill:selected?'#fff':dataset.color,stroke:dataset.color,'stroke-width':selected?2:0,class:'chart-point',tabindex:i===0?'0':'-1',role:'button','aria-label':`${dataset.aid} 周期${cycleOf(p)} 事件${seqOf(p)} ${title} ${text(p[main])} ${unit}；${refs.map(([key,label])=>`${label} ${text(p[key])}`).join('；')}；${p.sample_kind==='event_after'?'本笔成交后':'周期采样'}`});
        point.append(svg('title',{},`${dataset.aid} · 周期 ${cycleOf(p)} · 事件 #${seqOf(p)}\n${title}: ${text(p[main])} ${unit}\n${refs.map(([key,label])=>`${label}: ${text(p[key])}`).join('\n')}\n采样 ${p.sample_kind||'未知'}`));
        const activate=()=>action(()=>selectPoint(dataset.aid,p));point.addEventListener('click',activate);point.addEventListener('keydown',e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();activate();}else if(e.key==='ArrowRight'||e.key==='ArrowLeft'){e.preventDefault();const next=root.querySelectorAll(`circle[data-chart-agent="${CSS.escape(dataset.aid)}"]`)[i+(e.key==='ArrowRight'?1:-1)];if(next){point.setAttribute('tabindex','-1');next.setAttribute('tabindex','0');next.focus();}}});point.setAttribute('data-chart-agent',dataset.aid);root.append(point);
      });
    }
    if(S.cursor!==null){const selectedPoint=points.filter(p=>seqOf(p)<=S.cursor).sort((a,b)=>seqOf(a)-seqOf(b)).at(-1);if(selectedPoint){const px=x(xValue(selectedPoint));root.append(svg('line',{x1:px,y1:pad.top,x2:px,y2:height-pad.bottom,stroke:'#d39730','stroke-dasharray':'3 4','stroke-width':1.4,'pointer-events':'none'}));}}
    container.append(root,el('p',{class:'chart-note',text:`${refs.map((r,i)=>`${i?'点线':'虚线'}：${r[1]}`).join(' · ')}。${note}`}));
  }
  function makeTable(headers,rows) {return el('table',{},[el('thead',{},el('tr',{},headers.map(h=>el('th',{text:h})))),el('tbody',{},rows.map(row=>el('tr',{},row.map(v=>el('td',{text:text(v),title:text(v)})))))]);}
  function renderMetricTable() {
    const names=[...(isEnergy()?[['energy_kwh','当前电量 kWh'],['initial_energy','初始产权 kWh'],['hard_min_energy','硬保底 kWh'],['target_energy','软目标 kWh'],['max_energy','上限 kWh'],['shortage_kwh','缺口 kWh']]:[['quota','当前配额'],['d','需求'],['m','软保产线'],['shortage','缺口']]),['base_charge','基础电费'],['comp_paid','已付补偿'],['comp_received','已收补偿'],['net_transfer','净补偿支出'],['bill',isEnergy()?'预计净账单（负值为净收入）':'模型账单'],['B','预算上限'],['budget_headroom','预算余量'],['utility','方案经济评价 U'],['utility_gain','相对起点 ΔU'],['baseline_utility','起点 U'],['baseline_id','基线 ID'],['metrics_version','指标版本']];
    replace('metric-table',makeTable(['指标',...S.selected],names.map(([key,label])=>[label,...S.selected.map(a=>metricsRows()[a]?.[key])])));
  }
  function eventTitle(event) {
    const p=eventPayload(event),kind=eventType(event);
    if(kind==='passed'&&ERROR_HELP[p.code])return `${event.actor_id||'企业助手'} · 技术或额度问题，未形成有效决策`;
    if(kind==='trade')return `${p.seller_id} → ${p.buyer_id} · ${quantityLabel(p.qty)}`;
    if(['offer','counter'].includes(kind))return `${p.from_id} → ${p.to_id} · ${LABEL[kind]}`;
    if(kind==='action')return `${event.actor_id} · ${LABEL[p.submitted?.action]||p.submitted?.action||'提交动作'}`;
    return `${event.actor_id?event.actor_id+' · ':''}${LABEL[kind]||kind}`;
  }
  function eventDescription(event) {
    const p=eventPayload(event);
    if(event.type==='trade')return `总补偿 ${text(p.comp)}；资源卖方→买方，补偿买方→卖方。`;
    if(['offer','counter'].includes(event.type))return `数量 ${quantityLabel(p.qty)} · 总补偿 ${text(p.comp)} · 有效至周期 ${text(p.valid_until_cycle)}`;
    const message=p.message||p.reason||LABEL[p.code]||p.code||p.submitted?.reason||`状态版本 ${text(event.state_version)}`;return ERROR_HELP[p.code]?`${message}。${ERROR_HELP[p.code]}`:message;
  }
  function renderEvents() {
    let rows=ownEvents();
    if($('event-selected-only').checked&&S.selected.length)rows=rows.filter(e=>eventActors(e).some(a=>S.selected.includes(a))||e.type==='cycle_end');
    const filter=$('event-kind').value;
    if(filter==='offer')rows=rows.filter(e=>['offer','counter'].includes(e.type));
    else if(filter==='blocked')rows=rows.filter(e=>['blocked','rejected','expired'].includes(e.type));
    else if(filter==='progress')rows=rows.filter(e=>/request|progress|aborted|reply_received/.test(e.type));
    else if(filter==='business')rows=rows.filter(e=>['offer','counter','accepted','trade','rejected','blocked','expired','superseded','passed'].includes(e.type));
    else if(filter!=='all')rows=rows.filter(e=>e.type===filter);
    $('event-count').textContent=`窗口 ${S.events.length} 条`;
    replace('event-list',rows.length?rows.slice(-200).reverse().map(event=>el('button',{class:`event-row ${S.event?.seq===event.seq?'selected':''}`,onclick:()=>action(()=>selectEvent(event))},[
      el('span',{},[el('span',{class:`event-tag ${event.type}`,text:event.type==='passed'&&ERROR_HELP[event.payload?.code]?'技术 / 额度问题':LABEL[event.type]||event.type}),el('span',{class:'event-seq',text:`C${event.cycle} · #${event.seq}`})]),
      el('span',{},el('strong',{text:eventTitle(event)})),el('small',{text:eventDescription(event)})
    ])):el('div',{class:'empty small',text:'当前窗口没有匹配事件。可切换筛选或查看较早事件。'}));
    // Scan bounds survive authorization filtering, including an entirely hidden
    // page. Visible event IDs are not reliable pagination boundaries.
    $('events-earlier').disabled=!S.eventPage||S.eventPage.from<initialSeq();
    $('events-later').disabled=!S.eventPage||S.eventPage.to>=viewSeq();
  }
  async function selectPoint(agentId,point) {
    S.focus=agentId;
    const request=++S.refreshId,seq=point.sample_kind==='initial'?initialSeq():seqOf(point);
    if(seq<initialSeq())throw new Error('该历史点缺少合法的初始事件锚点；请重新导出数据。');
    let event=S.events.find(e=>Number(e.seq)===seq);
    if(!event)event=REPLAY?(REPLAY.events||[]).find(e=>Number(e.seq)===seq):await api(sessionPath(`/events/${seq}`));
    if(request!==S.refreshId)return;
    if(event?.event)event=event.event;
    if(event){const selectedRequest=await selectEvent(event,{preserveSelection:true});if(selectedRequest!==S.refreshId)return;if(point.sample_kind==='cycle_end'){
      let previous=(S.series[agentId]?.points||[]).filter(p=>p.sample_kind==='cycle_end'&&cycleOf(p)<cycleOf(point)).at(-1);
      if(!previous){const page=REPLAY?{points:offlinePoints(agentId).filter(p=>p.sample_kind!=='event_after'&&seqOf(p)<seq).slice(-1)}:await api(sessionPath(`/series?agent_id=${encodeURIComponent(agentId)}&granularity=cycle&until_seq=${seq-1}&tail=1&limit=1`));if(selectedRequest!==S.refreshId)return;previous=page.points?.at(-1);}
      let after=previous?seqOf(previous):0,done=false;const causes=[];
      // Scan only this selected cycle in bounded HTTP pages. Keep only causal
      // ledger events for the selected agent; no whole-history client cache.
      while(!done){const page=await getEvents({after,until:seq,limit:200});if(selectedRequest!==S.refreshId)return;for(const candidate of page.events)if(candidate.type==='trade'&&candidate.cycle===point.cycle&&eventActors(candidate).includes(agentId))causes.push(candidate);done=!page.has_more||page.next_cursor<=after;after=page.next_cursor;}
      S.cycleCauses=causes;renderDetail();
    }}
    else{const snapshot=REPLAY?offlineSnapshot(seq):await api(sessionPath(`?at_seq=${seq}`));if(request!==S.refreshId)return;S.cursor=seq;S.event=null;S.session=snapshot;await Promise.all([refreshSeries({until:seq}),refreshRelations(seq,request)]);if(request!==S.refreshId)return;renderAll();notice('该指标点的因果事件未包含在当前授权导出范围内，未推断交易。','warn');}
  }
  async function selectEvent(event,{preserveSelection=false,keepPlayback=false}={}) {
    if(!keepPlayback)stopReplay();
    const seq=Number(event.seq),request=++S.refreshId;S.cursor=seq;S.event=event;S.chain=[];S.cycleCauses=[];S.eventLive=false;S.seriesLive=false;
    const snapshot=REPLAY?offlineSnapshot(seq):await api(sessionPath(`?at_seq=${seq}`));if(request!==S.refreshId)return null;S.session=snapshot;
    if(event.type==='trade'){S.granularity='event';$('granularity').value='event';}
    if(!preserveSelection){const involved=eventActors(event).filter(a=>agents().some(row=>row.id===a));if(involved.length){S.focus=involved[0];S.selected=involved.slice(0,4);}}
    const [eventPage]=await Promise.all([getEvents({until:seq,tail:true,eventType:eventTypeFilter()}),refreshSeries({until:seq})]);if(request!==S.refreshId)return null;applyEventPage(eventPage);
    const negotiation=event.payload?.negotiation_id;
    S.chainId=negotiation||null;S.chainUntil=seq;S.chainCursor=0;S.chainHasMore=false;
    if(negotiation){const result=await getEvents({negotiation,until:seq,limit:100});if(request!==S.refreshId)return null;S.chain=result.events;S.chainCursor=result.next_cursor;S.chainHasMore=result.has_more;}
    await refreshRelations(seq,request);if(request!==S.refreshId)return null;renderAll();if(negotiation)workspaceView('negotiation');return request;
  }
  function renderDetail() {
    const event=S.event;$('detail-clear').hidden=!event;
    if(!event){replace('event-detail',el('p',{class:'muted',text:S.cursor===initialSeq()?'当前查看初始账本；没有成交或补偿变化。':'点击事件、关系箭头或图中变化点，定位具体成交和交易前后值。'}));renderTimeline();return;}
    const p=event.payload||{},parts=[el('h3',{text:eventTitle(event)}),el('dl',{},[
      el('dt',{text:'时间位置'}),el('dd',{text:`周期 ${event.cycle} · 事件 #${event.seq}`}),
      el('dt',{text:'采样含义'}),el('dd',{text:event.type==='trade'?'本笔成交后的状态（可能早于周期末）':event.type==='cycle_end'?'该周期最终已提交状态':'过程事件；仅成交或明确变更影响账本'}),
      el('dt',{text:'账本版本'}),el('dd',{text:event.state_version}),
      el('dt',{text:'报价关联'}),el('dd',{text:event.offer_id||p.offer_id||'未知 / 不适用'}),
      el('dt',{text:'议价链'}),el('dd',{text:p.negotiation_id||'未知 / 未记录'}),
    ])];
    if(p.from_id&&p.to_id)parts.push(el('p',{class:'gap-top',text:`消息方向：${p.from_id} → ${p.to_id}`}));
    if(p.buyer_id&&p.seller_id)parts.push(el('p',{text:`资源方向：${p.seller_id} → ${p.buyer_id}；补偿方向：${p.buyer_id} → ${p.seller_id}`}));
    if(p.qty!==undefined)parts.push(el('p',{class:'trade-terms',text:`数量 ${quantityLabel(p.qty)} · 总补偿 ${text(p.comp)} ${S.session.config.money.unit}${p.unit_price_per_kwh!==undefined?' · 补偿单价 '+p.unit_price_per_kwh+' 元/kWh':''}`}));
    const reason=p.reason||p.submitted?.reason;if(reason)parts.push(el('blockquote',{},[el('strong',{text:'发送方公开声明'}),el('div',{text:reason})]));
    if(p.response_reason)parts.push(el('blockquote',{},[el('strong',{text:'回应方公开声明'}),el('div',{text:p.response_reason})]));
    if(p.code)parts.push(el('p',{class:'explanation',text:`${LABEL[p.code]||p.code} · ${p.message||''}`}));
    if(p.before||p.after){
      const ids=[...new Set([...Object.keys(p.before||{}),...Object.keys(p.after||{})])];
      const rows=[];for(const aid of ids)for(const [key,label] of [[isEnergy()?'energy_kwh':'quota',isEnergy()?'电量 kWh':'配额'],...(isEnergy()?[['hard_min_energy','硬保底 kWh'],['shortage_kwh','目标缺口 kWh']]:[]),['base_charge','基础电费'],['comp_paid','已付补偿'],['comp_received','已收补偿'],['net_transfer','净补偿支出'],['bill',isEnergy()?'预计净账单 CNY':'模型账单'],['utility','方案经济评价 U']])rows.push([`${aid} · ${label}`,p.before?.[aid]?.[key],p.after?.[aid]?.[key]]);
      parts.push(el('div',{class:'table-scroll'},makeTable(['指标','交易前','交易后'],rows)));
      parts.push(el('p',{class:'explanation',text:`本笔 ΔU：${Object.entries(p.delta_utility||{}).map(([a,v])=>`${a} ${v}`).join('；')||'未知'}。本笔缺口 ${quantity(p.shortage_before)} → ${quantityLabel(p.shortage_after)}；本笔 ΔW ${text(p.delta_welfare)}。`}));
    }
    const diagnostic=p.diagnostic||p.evaluation||p.prediction;
    if(diagnostic){parts.push(el('p',{class:'small',text:'依据当时候选账本计算的预测（未入账）'}));parts.push(renderEvaluation(diagnostic));}
    if(event.type==='accepted')parts.push(el('p',{class:'explanation',text:'这是接受意向。查看随后关联的成交或拦截事件才能确定是否改变账本。'}));
    parts.push(renderDecisionEvidence(event));
    if(['blocked','rejected','expired','passed'].includes(event.type))parts.push(el('p',{class:'small muted',text:'该事件不生成资源、补偿或效用变化。'}));
    if(event.type==='cycle_end')parts.push(el('div',{class:'explanation'},[el('strong',{text:'本周期所选企业的账本变化来源'}),...(S.cycleCauses.length?S.cycleCauses.map(e=>el('button',{class:'full quiet',text:`#${e.seq} ${eventTitle(e)} · 查看本笔前后值`,onclick:()=>action(()=>selectEvent(e,{preserveSelection:true}))})): [el('p',{class:'small',text:'没有已加载的参与成交。可切换逐笔采样或在事件窗口查阅；周期末估值不重复累计。'})])]));
    const raw=el('details',{},[el('summary',{text:'查看授权原始事件'}),el('pre',{class:'api-error',text:JSON.stringify(event,null,2)})]);parts.push(raw);replace('event-detail',parts);
    renderTimeline();
  }
  function renderDecisionEvidence(event) {
    const box=el('section',{class:'decision-evidence'},el('h3',{text:'实际决策依据'}));
    const evidence=S.decisionEvidence?.session_id===S.session?.id&&S.decisionEvidence?.event_seq===event.seq?S.decisionEvidence:null;
    if(!evidence){box.append(el('button',{text:'核验原始候选与让步依据',onclick:()=>action(async()=>{
      const request=S.refreshId,seq=event.seq,sessionId=S.session.id;
      let result;
      if(REPLAY){
        const ids=new Set([event.action_id]),offer=REPLAY.events.find(e=>e.seq<=seq&&e.offer_id===event.offer_id&&['offer','counter'].includes(e.type));if(offer)ids.add(offer.action_id);ids.delete(undefined);
        const decisions=REPLAY.events.filter(e=>e.seq<=seq&&e.type==='reply_received'&&(e.seq===seq||ids.has(e.payload?.action?.action_id))).map(e=>({event_seq:e.seq,actor_id:e.actor_id,observed_state_version:e.payload.action?.observed_state_version,audit:e.payload.candidate_audit,status:'unavailable',reason:'离线仅展示原始审计摘要；重建需匹配源码的可信后端核验'}));
        result={event_seq:seq,decisions};
      }else result=await api(sessionPath(`/evidence?event_seq=${seq}&cursor_seq=${viewSeq()}`));
      if(request!==S.refreshId||S.event?.seq!==seq||S.session?.id!==sessionId)return;
      S.decisionEvidence={...(result||{event_seq:seq,decisions:[],status:'unavailable'}),session_id:sessionId};renderDetail();
    })}));return box;}
    if(!evidence.decisions?.length){box.append(el('p',{class:'muted',text:'此事件没有当前权限可见的原始决策记录，不能重建候选。'}));return box;}
    for(const d of evidence.decisions){
      const reasons={missing_original_inputs:'缺少原始view、决策前记忆或候选哈希',source_version_mismatch:'当前源码与原决策源码不一致',input_hash_mismatch:'原始输入哈希不一致',candidate_hash_mismatch:'重建候选哈希不一致'};
      box.append(el('h3',{text:`${d.actor_id} · 决策事件 #${d.event_seq} · 所见状态 ${text(d.observed_state_version)}`}),el('p',{text:d.status==='verified'?'原始输入、源码与候选哈希核验一致。':`不可重建：${reasons[d.reason]||d.reason}`}));
      if(d.selection_rule)box.append(el('p',{text:d.selection_rule}));
      const audit=d.audit||{},chosen=d.selected_candidate,clock=chosen?.concession||audit.concession,prediction=chosen?.own_prediction||audit.own_prediction;
      if(audit.public_reason)box.append(el('blockquote',{},[el('strong',{text:'公开声明'}),audit.public_reason]));
      if(chosen)box.append(el('p',{text:`实际选择 ${chosen.candidate_id} · ${chosen.action.action} · 数量 ${quantityLabel(chosen.action.qty)} · 总补偿 ${text(chosen.action.comp)}`}));
      if(clock)box.append(el('div',{class:'evidence-block'},[el('strong',{text:'已记录的让步进度'}),makeTable(['字段','实际值'],Object.entries(clock).filter(([,v])=>typeof v!=='object').map(([k,v])=>[k,v])),el('p',{class:'small',text:'z=max(z_previous,min(k/K,1)^(1/β))；具体重置由本次冻结源码和决策前记忆决定。'})]));
      if(prediction)box.append(el('p',{class:'explanation',text:`本人计算预测（尚未提交）：持有 ${quantityLabel(prediction.quota)}；预计净账单 ${text(prediction.bill)}；方案评价 ${text(prediction.utility)}；本笔 ΔU ${text(prediction.delta_utility)}。`}));
      if(d.coverage)box.append(el('p',{class:'small',text:`实际候选 ${d.coverage.generated??'未知'} 个；伙伴 ${d.coverage.partners_considered?.join('、')||'无'}；数量扫描 ${d.coverage.quantity_complete?'完整':'部分'}；候选 ${d.coverage.candidate_truncated?'已截断':'未截断'}。未选中不能解释为不存在改善。`}));
      if(d.candidates)box.append(el('details',{},[el('summary',{text:`实际候选表（${d.candidates.length}）`}),el('div',{class:'table-scroll'},makeTable(['候选','动作','数量','补偿','本人ΔU'],d.candidates.map(c=>[c.candidate_id,c.action.action,quantity(c.action.qty),c.action.comp,c.own_prediction?.delta_utility])))]));
    }
    return box;
  }
  function renderResourceWorkspace() {
    if(!S.session)return;
    const c=S.session.config,summary=S.session.metrics.summary,resource=c.resource,privateAllowed=S.session.authorization?.role!=='agent';
    replace('resource-overview',[el('strong',{text:isEnergy()?'单时段电能配额':'旧版抽象配额'}),el('span',{text:isEnergy()?`${resource.delivery_start} → ${resource.delivery_end} · ${resource.timezone}`:resource.delivery_slot}),
      ...[['供给',summary.total_supply],['企业持有',summary.allocated_quota],['保留量',summary.public_pool],['目标缺口',summary.shortage]].map(([label,value])=>el('span',{},[label+' ',el('b',{text:quantityLabel(value)})])),
      el('span',{text:isEnergy()?`硬保底 ${summary.hard_minimum_met_count===undefined?'仅本人可见':summary.hard_minimum_met_count+' / '+summary.agent_count+' 满足'} · ${c.provenance?.source_kind||'来源按权限隐藏'}`:'原整数配额与模型积分口径'})]);
    const rows=metricsRows(),query=$('agent-search').value.trim().toLocaleLowerCase(),visible=agents().filter(a=>`${a.id} ${a.name}`.toLocaleLowerCase().includes(query));
    const shown=visible.slice(0,S.agentLimit);
    replace('allocation-results',[el('p',{class:'small muted',text:`游标 #${viewSeq()} · 全场 ${agents().length} 家，筛选 ${visible.length} 家，显示 ${shown.length} 家。${privateAllowed?'观察者可见全部私有值。':'仅本人私有值；其他企业仅公开持有量。'} 净账单为负表示预计净收入，未发生银行结算。`}),
      el('div',{class:'table-scroll'},makeTable(['企业','初始','当前','硬保底','软目标','上限','目标缺口','基础电费','付补偿','收补偿','预计净账单','方案评价'],shown.map(a=>{const m=rows[a.id]||{};return [a.name,isEnergy()?m.initial_energy:a.initial_quota,quantity(m.quota),isEnergy()?m.hard_min_energy:'不适用',quantity(m.m),quantity(m.d),quantity(m.shortage),m.base_charge,m.comp_paid,m.comp_received,m.bill,m.utility];}))),
      el('p',{class:'small',text:`电量列单位 ${resource.unit}；金额 ${c.money.unit}。基础电费按当前配额估值，初始配额不再另计沉没采购成本；总补偿是基础电费之外的转移。`})]);
    const overview=S.resourceOverview?.cursor_seq===viewSeq()&&S.resourceOverview.session_id===S.session.id?S.resourceOverview:null;
    replace('transfer-matrix',overview?[el('p',{text:`${overview.scope==='all_agents'?'全场':'本人获准参与'}累计成交 ${overview.visible_trade_count} 笔 · 累计转手 ${overview.gross_traded_quantity} ${resource.unit}（可重复转手，不是新增供给）`}),
      el('p',{class:'small muted',text:'稀疏交易矩阵：每一行为卖方→买方的非零单元。可按任意企业名称或ID筛选并钻取最新成交；不绘制全部连线。'}),
      ...overview.transfers.filter(t=>!query||[t.seller_id,t.buyer_id].some(aid=>`${aid} ${agents().find(a=>a.id===aid)?.name||''}`.toLocaleLowerCase().includes(query))).slice(0,100).map(t=>el('button',{class:'matrix-cell',text:`${t.seller_id} → ${t.buyer_id} · ${t.quantity} ${resource.unit} · ${t.trades} 笔 · 补偿 ${t.compensation}`,onclick:()=>action(async()=>{const request=S.refreshId,e=REPLAY?REPLAY.events.find(e=>e.seq===t.last_event_seq):await api(sessionPath(`/events/${t.last_event_seq}`));if(request===S.refreshId)await selectEvent(e);})}))]:[el('p',{class:'small muted',text:'按同一游标读取完整已提交账本，权限内汇总不依赖当前事件页。'}),el('button',{text:'加载全场分布与交易矩阵',onclick:()=>action(loadResourceOverview)})]);
    $('view-matrix').hidden=agents().length<=10;
  }
  async function loadResourceOverview() {
    const request=S.refreshId,seq=viewSeq(),sid=S.session.id;
    const result=REPLAY?(REPLAY.overviews||[]).find(x=>x.cursor_seq===seq):await api(sessionPath(`/overview?at_seq=${seq}`));
    if(request!==S.refreshId||sid!==S.session.id||seq!==viewSeq())return;
    if(!result){notice('此离线游标未附带全场矩阵快照；不使用未来矩阵。','warn');return;}
    S.resourceOverview=result;renderResourceWorkspace();
  }
  function workspaceView(name) {
    S.workspaceView=name;
    for(const [key,selector] of [['relations','.graph-panel'],['negotiation','.timeline-panel'],['allocation','#allocation-panel'],['matrix','#matrix-panel']])document.querySelector(selector).hidden=key!==name;
    for(const key of ['relations','negotiation','allocation','matrix'])$(`view-${key}`).setAttribute('aria-pressed',String(key===name));
    if(name==='matrix')action(loadResourceOverview);
  }
  function renderAll() { renderSummary();renderAgents();renderGraph();renderCharts();renderEvents();renderDetail();renderResourceWorkspace(); }
  async function returnLive() {
    stopReplay();const request=++S.refreshId;S.cursor=null;S.event=null;S.chain=[];S.chainId=null;S.eventLive=true;S.seriesLive=true;
    const snapshot=REPLAY?offlineSnapshot():await api(sessionPath());if(request!==S.refreshId)return;S.session=snapshot;S.latest=snapshot;
    const [eventResult]=await Promise.all([getEvents({tail:true,until:latestSeq(),eventType:eventTypeFilter()}),refreshSeries({until:latestSeq()}),refreshRelations(latestSeq(),request)]);if(request!==S.refreshId)return;applyEventPage(eventResult);S.scannedSeq=eventResult.next_cursor??latestSeq();renderAll();
  }
  async function command(type) {
    if(!S.latest)return;
    const request=S.refreshId,sid=S.latest.id,commandId=id();
    let snapshot=S.latest,result=null;
    // Running cycles may commit between a render and this click. Refresh only
    // on the explicit optimistic-version conflict; never turn another failure
    // into success or retry a command against a different selected session.
    for(let attempt=0;attempt<10;attempt++){
      if(request!==S.refreshId||S.latest?.id!==sid)return;
      try{result=await api(`/sessions/${encodeURIComponent(sid)}/commands`,{command_id:commandId,type,expected_version:snapVersion(snapshot)});break;}
      catch(error){
        if(error.status!==409||error.code!=='state_version_mismatch'||attempt===9)throw error;
        snapshot=await api(`/sessions/${encodeURIComponent(sid)}`);
        if(request!==S.refreshId||S.latest?.id!==sid)return;
      }
    }
    if(request!==S.refreshId||!result)return;
    if(result.session)S.latest=result.session;else if(result.id&&result.state)S.latest=result;
    notice(type==='pause'?'暂停请求已提交；当前周期将在完整结算后暂停。':type==='step'?'单步请求已提交；只运行一个完整周期。':type==='stop'?'结束请求已提交；尚未提交的候选周期将按协议取消。':'运行命令已提交。');await poll();await loadSessions();
  }
  async function pageEvents(direction) {
    if(!S.eventPage)return;
    const request=++S.refreshId;S.eventLive=false;const page=S.eventPage;
    const until=viewSeq();const result=await getEvents({...direction<0?{tail:true,until:Math.min(until,page.from)}:{after:page.to,until,limit:200},eventType:eventTypeFilter()});if(request!==S.refreshId)return;applyEventPage(result);renderEvents();renderGraph();updateControls();
  }
  async function changeEventFilter() {
    if(!S.session){renderEvents();return;}
    const request=++S.refreshId,result=await getEvents({tail:true,until:viewSeq(),eventType:eventTypeFilter()});
    if(request!==S.refreshId)return;applyEventPage(result);S.scannedSeq=result.next_cursor;renderEvents();renderGraph();updateControls();
  }
  async function pageSeries(direction) {
    const request=++S.refreshId;S.seriesLive=false;const values=Object.values(S.series).flatMap(r=>r.points||[]),first=values.length?Math.min(...values.map(seqOf)):0,last=values.length?Math.max(...values.map(seqOf)):0;
    await refreshSeries(direction<0?{tail:true,until:Math.min(viewSeq(),Math.max(0,first-1))}:{tail:false,after:last,until:viewSeq()});if(request!==S.refreshId)return;renderCharts();updateControls();
  }
  const configFields={name:'config-name',resource_unit:'config-resource-unit',delivery_slot:'config-delivery-slot',supply:'config-supply',pool:'config-pool',base_fee:'config-base-fee',money_unit:'config-money-unit',utility_unit:'config-utility-unit',concurrency:'config-concurrency',cycle_limit:'config-cycle-limit',interval:'config-interval',max_calls:'config-max-calls',cost_amount:'config-cost-amount',cost_currency:'config-cost-currency'};
  function setConfig(config) {
    S.config=structuredClone(config);S.validated=null;
    const cap=config.run?.model_cost_limit||config.run?.cost_limit||{};
    const values={name:config.name,resource_unit:config.resource?.unit,delivery_slot:config.resource?.delivery_slot,supply:config.resource?.total_supply,pool:config.resource?.public_pool,base_fee:isEnergy(config)?config.money?.base_price_per_kwh:config.money?.base_fee,money_unit:isEnergy(config)?config.money?.currency:config.money?.unit,utility_unit:config.utility_unit,concurrency:config.run?.concurrency,cycle_limit:config.run?.cycle_limit,interval:config.run?.interval_ms,max_calls:config.run?.max_calls,cost_amount:cap.amount,cost_currency:cap.currency};
    for(const [key,target] of Object.entries(configFields))$(target).value=values[key]??'';
    $('energy-fields').hidden=!isEnergy(config);for(const key of ['delivery_start','delivery_end','timezone','quantity_quantum'])$(`energy-${key}`).value=config.resource?.[key]||'';
    $('energy-max-comp').value=config.money?.max_compensation_per_kwh||'';
    $('config-supply').step=$('config-pool').step=isEnergy(config)?config.resource.quantity_quantum:'1';
    $('config-resource-unit').readOnly=$('config-money-unit').readOnly=$('config-utility-unit').readOnly=isEnergy(config);
    $('config-agents').closest('fieldset').classList.toggle('energy-parameters',isEnergy(config));
    const kinds=[...new Set((config.agents||[]).map(a=>a.policy?.kind||'rule'))];$('config-policy').value=kinds.length===1&&['rule','rule_concession','hybrid','mock','model'].includes(kinds[0])?kinds[0]:'mixed';
    $('connection-form').hidden=!['model','hybrid'].includes($('config-policy').value);renderConfigAgents();$('config-json').value=JSON.stringify(S.config,null,2);$('config-create').disabled=true;replace('validation-result',[]);updateReadiness();
  }
  function renderConfigAgents() {
    const columns=isEnergy(S.config)?[['id','ID'],['name','企业名称'],['initial_energy','初始电量 kWh'],['hard_min_energy','硬保底 kWh'],['target_energy','软目标 kWh'],['max_energy','上限 kWh'],['budget_cny','净账单预算 元'],['value_before_target_per_kwh','目标内价值 元/kWh'],['value_after_target_per_kwh','超目标价值 元/kWh'],['shortfall_penalty_per_kwh','短缺损失 元/kWh']]:[['id','ID'],['name','企业名称'],['d','需求上限 d'],['m','生产目标 m'],['initial_quota','初始配额'],['a','目标内价值 a'],['b','超目标价值 b'],['h','短缺惩罚 h'],['B','账单预算 B']];
    const rows=(S.config?.agents||[]).map((a,index)=>el('tr',{'data-index':index},[
      ...columns.map(([field,label])=>{const input=el('input',{'data-field':field,value:a[field]??'',type:['d','m','initial_quota'].includes(field)?'number':'text',...( ['d','m','initial_quota'].includes(field)?{min:0,step:1}:{}),'aria-label':`企业${index+1} ${label}`});input.addEventListener('input',invalidateConfig);return el('td',{},input);}),
      el('td',{},el('select',{'data-field':'policy','aria-label':`企业${index+1}策略`,onchange:invalidateConfig},['rule_concession','hybrid','model','rule','mock','scripted','manual'].map(kind=>option(kind,policyName(kind),kind===(a.policy?.kind||'rule'))))),
      el('td',{},el('select',{'data-field':'connection','aria-label':`企业${index+1}模型连接`,onchange:invalidateConfig},[option('','继承统一连接',!a.policy?.connection_id),...S.connections.filter(c=>!c.disabled&&c.status!=='disabled').map(c=>option(c.connection_id,connectionLabel(c),c.connection_id===a.policy?.connection_id)),...(a.policy?.connection_id&&!S.connections.some(c=>c.connection_id===a.policy.connection_id)?[option(a.policy.connection_id,`${a.policy.connection_id} · 恢复待绑定`,true)]:[])])),
      el('td',{},el('button',{type:'button',class:'delete-row','aria-label':`删除企业${a.id}`,text:'×',onclick:()=>{readConfig();S.config.agents.splice(index,1);renderConfigAgents();invalidateConfig();}}))
    ]));
    replace('config-agents',el('table',{},[el('thead',{},el('tr',{},[...columns.map(([,label])=>el('th',{text:label})),el('th',{text:'实际协商方式'}),el('th',{text:'模型连接'}),el('th',{text:'操作'})])),el('tbody',{},rows)]));
  }
  function invalidateConfig() {S.validated=null;$('config-create').disabled=true;}
  function integerValue(target) {const value=$(target).value.trim();return value===''?null:Number(value);}
  function readConfig() {
    if(!S.config)throw new Error('请先载入示例或导入一个场景。');
    const config=structuredClone(S.config);
    config.name=$('config-name').value;config.resource={...config.resource,unit:$('config-resource-unit').value,delivery_slot:$('config-delivery-slot').value,total_supply:isEnergy(config)?$('config-supply').value:integerValue('config-supply'),public_pool:isEnergy(config)?$('config-pool').value:integerValue('config-pool')};
    config.money={...config.money,unit:$('config-money-unit').value,base_fee:$('config-base-fee').value};config.utility_unit=$('config-utility-unit').value;
    if(isEnergy(config)){
      config.money.base_price_per_kwh=$('config-base-fee').value;config.money.max_compensation_per_kwh=$('energy-max-comp').value;
      for(const key of ['delivery_start','delivery_end','timezone','quantity_quantum'])config.resource[key]=$(`energy-${key}`).value;
    }
    config.run={...config.run,concurrency:integerValue('config-concurrency'),cycle_limit:integerValue('config-cycle-limit'),interval_ms:integerValue('config-interval')};
    const maxCalls=integerValue('config-max-calls');if(maxCalls===null)delete config.run.max_calls;else config.run.max_calls=maxCalls;
    const amount=$('config-cost-amount').value.trim(),currency=$('config-cost-currency').value.trim();delete config.run.cost_limit;delete config.run.model_cost_limit;if(amount||currency)config.run.model_cost_limit={amount,currency};
    config.agents=[...$('config-agents').querySelectorAll('tbody tr')].map((row,index)=>{
      const result={...(config.agents[index]||{})};
      for(const input of row.querySelectorAll('input[data-field]'))result[input.dataset.field]=['d','m','initial_quota'].includes(input.dataset.field)?(input.value===''?null:Number(input.value)):input.value;
      const chosen=$('config-policy').value==='mixed'?row.querySelector('select[data-field="policy"]').value:$('config-policy').value;
      result.policy={...(result.policy||{}),kind:chosen};if(['model','hybrid'].includes(chosen)){const connection=row.querySelector('select[data-field="connection"]').value||$('config-connection').value||S.connectionId;if(connection){if(result.policy.connection_id!==connection)delete result.policy.connection_version;result.policy.connection_id=connection;}}
      return result;
    });
    S.config=config;return config;
  }
  async function loadPreset() {const result=await api(`/presets?count=${encodeURIComponent($('preset-count').value)}&name=${encodeURIComponent($('preset-name').value)}`),config=structuredClone(result.config||result);config.protocol_version='continuous_v2.1';for(const a of config.agents)a.policy={kind:'rule_concession'};setConfig(config);S.source=null;}
  async function openScenario() {if(!S.config)await loadPreset();$('scenario-dialog').showModal();}
  function validationIssues(error) {
    const rows=error.details||error.errors||error.issues;
    if(Array.isArray(rows)&&rows.length)return rows.map(row=>el('div',{class:'issue'},[el('strong',{text:row.path||row.field||row.code||'输入错误'}),el('div',{text:row.message||row.description||JSON.stringify(row)}),...((row.path||row.field)?[el('button',{class:'quiet',text:'定位输入字段',onclick:()=>focusConfigIssue(row.path||row.field)})]:[]),...((row.line??row.row)?[el('small',{text:`原文件第 ${row.line??row.row} 行`})]:[]),...(row.value!==undefined?[el('small',{text:`原值：${typeof row.value==='object'?JSON.stringify(row.value):text(row.value)}`})]:[]),...(row.suggestion?[el('div',{class:'small',text:`建议：${row.suggestion}`})]:[])]));
    return [el('div',{class:'issue',text:`${error.message||String(error)}${ERROR_HELP[error.code]?'。'+ERROR_HELP[error.code]:''}`})];
  }
  function focusConfigIssue(path) {
    const normalized=String(path).replace(/\[(\d+)\]/g,'.$1').replace(/\//g,'.').replace(/^\./,''),match=/agents\.(\d+)\.([^\.]+)/.exec(normalized);
    let target;
    if(match){if(['a','b','h'].includes(match[2])){$('config-show-preferences').checked=true;$('config-show-preferences').dispatchEvent(new Event('change'));}target=$('config-agents').querySelector(`tr[data-index="${match[1]}"] [data-field="${CSS.escape(match[2])}"]`);}
    else{const fields={'name':'config-name','resource.total_supply':'config-supply','resource.public_pool':'config-pool','money.base_fee':'config-base-fee','run.concurrency':'config-concurrency','run.cycle_limit':'config-cycle-limit','run.max_calls':'config-max-calls','run.model_cost_limit':'config-cost-amount'};target=$(fields[normalized]||'config-json');}
    if(target){let parent=target.parentElement;while(parent){if(parent.tagName==='DETAILS')parent.open=true;parent=parent.parentElement;}target.scrollIntoView({block:'center'});target.focus();}
  }
  function renderValidation(preview,config) {
    const p=preview?.preview||preview;
    return el('div',{class:'success'},[
      el('strong',{text:'字段校验通过 · 场景预览'}),
      el('p',{text:isEnergy(config)?`企业 ${config.agents.length} 家；供给 ${config.resource.total_supply} kWh，保留量 ${config.resource.public_pool} kWh，格点 ${config.resource.quantity_quantum} kWh。硬保底、初始产权、资源守恒与初始净账单预算均通过。`:`企业 ${p.agent_count??config.agents?.length??'未知'} 家；初始配额合计 ${text(p.allocated_quota)}，公共池 ${text(p.public_pool??config.resource?.public_pool)}，供给 ${text(p.total_supply??config.resource?.total_supply)}。`}),
      el('p',{text:`软保产目标合计 ${text(p.soft_target_total)}${isEnergy(config)?' kWh':''}；物量缺口下界 ${text(p.physical_shortage_lower_bound)}${isEnergy(config)?' kWh':''}。软目标不足可以运行，不能解释为已满足硬条件。`}),
      el('p',{class:'small',text:p.validation_scope||'已完成字段、预算和资源守恒校验；不代表全局最优。'}),
      el('small',{class:'precise',text:`配置哈希 ${config.config_hash||'创建时保存'}`})]);
  }
  async function validateConfig() {
    try {
      const result=await api('/scenarios/validate',{scenario:readConfig(),source:S.source});
      if(result.errors?.length){replace('validation-result',validationIssues(result));return;}
      const config=result.config||result.scenario||result.preview?.config||S.config;S.config=config;S.validated=config;
      $('config-json').value=JSON.stringify(config,null,2);replace('validation-result',renderValidation(result.preview||result,config));$('config-create').disabled=false;
    }catch(error){replace('validation-result',validationIssues(error));$('config-create').disabled=true;}
  }
  async function createSession() {
    if(!S.validated)throw new Error('请先校验当前配置。');
    const result=await api('/sessions',{scenario:S.validated,source:S.source,request_id:id()});
    $('scenario-dialog').close();notice('场次已创建，点击“开始协商”运行。');await loadSessions();await chooseSession(result.id||result.session?.id||result.session_id);
  }
  async function importFile(file) {
    if(!file)return;if(file.size>8*1024*1024)throw new Error('导入文件上限为 8 MB。');
    const content=await file.text();S.source={kind:'uploaded_file',filename:file.name,format:file.name.toLowerCase().endsWith('.csv')?'csv':'json',raw_text:content};
    if(S.source.format==='csv'){
      const result=await api('/scenarios/validate',{csv:content,text:content,base:readConfig(),source:S.source});
      if(result.errors?.length){replace('validation-result',validationIssues(result));return;}
      setConfig(result.config||result.preview?.config);replace('validation-result',renderValidation(result.preview||result,S.config));
    }else setConfig(JSON.parse(content));
    notice(`已读取 ${file.name}。请检查参数并校验预览。`);
  }
  function saveBlob(blob,filename) {const url=URL.createObjectURL(blob),link=el('a',{href:url,download:filename});document.body.append(link);link.click();link.remove();setTimeout(()=>URL.revokeObjectURL(url),10000);}
  function saveJSON(value,filename) {saveBlob(new Blob([JSON.stringify(value,null,2)],{type:'application/json;charset=utf-8'}),filename);}
  function connectionAdvancedFields(prefix) {
    const pricing=el('textarea',{id:`${prefix}-pricing`,rows:4,spellcheck:'false','aria-label':'模型计价 JSON',placeholder:'{"input_per_million":"2.00","output_per_million":"4.00","cached_input_per_million":"1.00"}'});
    const headers=el('textarea',{id:`${prefix}-extra-headers`,rows:3,spellcheck:'false',autocomplete:'off','aria-label':'额外模型请求头 JSON',placeholder:'{}'});
    return el('details',{class:'gap-top'},[el('summary',{text:'高级连接 · 计价依据与额外请求头'}),
      el('p',{class:'small muted',text:'计价用于按实际 token 估算 API 费用；未填写或信息不足时仍标未知，不假定免费。输入/输出单价按每百万 token，金额须为十进制字符串。'}),
      el('div',{class:'form-grid'},[el('label',{},['计价币种',el('input',{id:`${prefix}-price-currency`,placeholder:'USD / CNY / 自定义单位',autocomplete:'off'})]),el('label',{},['计价版本 / 来源',el('input',{id:`${prefix}-price-version`,placeholder:'例如 provider-2026-12-04',autocomplete:'off'})])]),
      el('label',{class:'gap-top'},['计价 JSON',pricing]),el('label',{class:'gap-top'},['额外请求头 JSON',headers]),
      el('p',{class:'small muted',text:'请求头可能包含凭据，仅发送到本次连接并保留于服务内存，保存成功即清空此输入；不会写入场景配置、浏览器存储或导出。连接保存不会启动模型请求。'})]);
  }
  function readConnectionAdvanced(prefix) {
    function object(target,label) {const raw=$(target).value.trim();if(!raw)return {};let value;try{value=JSON.parse(raw);}catch(_){throw new Error(`${label}不是有效 JSON。`);}if(!value||typeof value!=='object'||Array.isArray(value))throw new Error(`${label}须为 JSON 对象。`);return value;}
    const pricing=object(`${prefix}-pricing`,'计价设置'),extra_headers=object(`${prefix}-extra-headers`,'额外请求头');
    const currency=$(`${prefix}-price-currency`).value.trim(),version=$(`${prefix}-price-version`).value.trim();
    if(currency)pricing.currency=currency;if(version)pricing.version=version;
    return {pricing,extra_headers};
  }
  async function saveConnection() {
    const live=$('model-live-enabled').checked,fake=$('model-fake-gateway').checked;
    if(!live&&!fake)throw new Error('请明确选择真实调用或本机假网关，并设置调用预算。');
    if(live&&fake)throw new Error('真实调用和本机假网关不能同时启用。');
    const result=await api('/connections',{base_url:$('model-base-url').value,model:$('model-id').value,api_key:$('model-key').value,max_calls:integerValue('model-max-calls'),live_enabled:live,fake_gateway:fake,...readConnectionAdvanced('model')});
    S.connectionId=result.connection_id||result.id;$('model-key').value='';$('model-extra-headers').value='';$('model-connection-status').textContent='配置格式已检查并保存；尚未发送测试请求。可在模型连接中心显式测试。';await loadConnections();invalidateConfig();
  }
  const CONNECTION_LABEL={unconfigured:'未配置',configured:'配置格式已检查',configuration_checked:'配置格式已检查',format_checked:'配置格式已检查',credentials_required:'凭据待提供',credentials_pending:'凭据待提供',ready:'配置已就绪（不等于测试通过）',tested:'测试通过',test_passed:'测试通过',test_failed:'测试失败',exhausted:'额度已用尽',quota_exhausted:'额度已用尽',cost_unknown:'费用未知，已暂停',cost_exhausted:'金额阈值已到',disabled:'已停用'};
  function connectionLabel(c) {return `${c.name||c.model||c.connection_id} · ${c.model||'模型未填'} · ${CONNECTION_LABEL[c.status]||c.status||'状态未记录'} · 余 ${c.remaining_calls??'未知'} 次`;}
  function renderConnectionChoices() {
    for(const target of ['config-connection','intake-connection','rebind-existing-connection','comparison-connection']){const current=$(target).value||S.connectionId;replace(target,[option('','请选择已保存连接'),...S.connections.filter(c=>!c.disabled&&c.status!=='disabled').map(c=>option(c.connection_id,connectionLabel(c),c.connection_id===current))]);}
    for(const select of document.querySelectorAll('#config-agents select[data-field="connection"]')){const current=select.value;select.replaceChildren(option('','继承统一连接'),...S.connections.filter(c=>!c.disabled&&c.status!=='disabled').map(c=>option(c.connection_id,connectionLabel(c),c.connection_id===current)));}
    updateReadiness();
  }
  async function loadConnections() {if(REPLAY)return;const request=S.connectionsRequest=(S.connectionsRequest||0)+1,result=await api('/connections');if(request!==S.connectionsRequest)return;S.connections=result.connections||[];renderConnectionChoices();renderConnectionList();}
  function renderConnectionList() {
    replace('connection-list',S.connections.length?S.connections.map(c=>el('button',{class:`connection-card ${c.connection_id===S.editingConnection?'selected':''}`,onclick:()=>editConnection(c)},[
      el('strong',{text:c.name||c.model}),el('span',{text:connectionLabel(c)}),el('small',{text:`版本 ${c.connection_version??'未知'} · ${c.last_test?'上次测试 '+(c.last_test.tested_at||c.last_test.finished_at||c.last_test.timestamp||'有记录'):'尚无测试记录'}`})
    ])):el('p',{class:'empty small',text:'还没有模型连接。可继续使用离线规则示例，或新增连接后显式测试。'}));
  }
  function editConnection(c=null) {
    S.connectionEditorGeneration=(S.connectionEditorGeneration||0)+1;
    S.editingConnection=c?.connection_id||null;S.editingConnectionVersion=c?.connection_version||null;S.editingConnectionConfig=c;const p=c?.pricing||{};
    // A save response can be newer than the still-unrefreshed list. Only a
    // version below the known head is historical; a newer one stays editable.
    const head=S.connections.find(item=>item.connection_id===c?.connection_id),historical=!!c&&!!head&&c.connection_version<head.connection_version;
    const fields={name:c?.name||'',protocol:c?.protocol||'openai_chat_completions','base-url':c?.base_url||'',model:c?.model||'',auth:c?.auth_mode||'api_key','max-calls':c?.max_calls??20,'owner-max-calls':c?.owner_max_calls??'',timeout:c?.timeout_s??10,retries:c?.retries??0,'max-output':c?.max_tokens??1024,concurrency:c?.concurrency??4,'max-cost':c?.max_cost??'','price-input':p.input_per_million??'','price-output':p.output_per_million??'','price-cache':p.cached_input_per_million??'','price-currency':p.currency||'','price-source':p.source||'','price-version':p.version||''};
    for(const [key,value] of Object.entries(fields))$(`connection-${key}`).value=value;
    $('connection-key').value='';$('connection-headers').value='';$('connection-live').checked=!!c?.live_enabled;$('connection-fake').checked=!!c?.fake_gateway;$('connection-strict-cost').checked=!!c?.strict_unknown;
    $('connection-key-action').value='keep';$('connection-headers-action').value='keep';$('connection-inherit').checked=false;
    $('connection-editor-title').textContent=c?`${c.name||c.model} · 所选版本 ${c.connection_version}${historical?`（最新版本 ${head.connection_version}）`:''}`:'新增连接';
    for(const target of ['copy','disable','delete','test','credentials','ledger'])$(`connection-${target}`).disabled=!c;
    $('connection-save').disabled=historical;$('connection-copy').disabled=!c||historical;
    for(const input of document.querySelectorAll('#connections-dialog input,#connections-dialog select'))input.disabled=historical&&!['connection-key','connection-key-action','connection-headers-action','connection-live'].includes(input.id);
    $('connection-credentials').textContent=c?`仅补填版本 ${c.connection_version} 的本次凭据`:'仅补填本次凭据';
    $('connection-disable').textContent=c?.disabled||c?.status==='disabled'?'启用连接':'停用连接';
    S.connectionFormBaseline=JSON.stringify(connectionSettings());
    replace('connection-result',c?el('p',{class:'small',text:`${CONNECTION_LABEL[c.status]||c.status}。${historical?'当前查看历史版本：只可补填该版本凭据和显式测试，不修改配置。编辑设置请在左侧选择最新版本。':'修改公开设置会创建新版本；如需沿用同一目标的内存凭据，请明确勾选。'}补填凭据不改变绑定或历史，也不发送请求。停用／启用作用于此连接全部版本。`}):[]);replace('connection-test-result',[]);connectionEndpoint();renderCredentialState(c);renderConnectionList();
  }
  function renderCredentialState(c) {$('connection-memory-state').textContent=c?`版本 ${c.connection_version} · 本进程 Key ${c.api_key_present?'已有':'未提供'} / 额外请求头 ${c.extra_headers_present?'已有':'未提供'} · ${c.live_enabled?'已显式启用':'未启用'} · 凭据代次 ${c.credential_epoch||'未建立'}。空白框默认保留，只有“清除”会移除。`:'新增连接：秘密只留在当前服务进程，不会保存到磁盘。';}
  function connectionEndpoint() {let value=$('connection-base-url').value.trim().replace(/\/+$/,'');$('connection-endpoint').textContent=`最终请求地址：${value?(value.endsWith('/chat/completions')?value:value+'/chat/completions'):'请填写 Base URL'}`;const saved=S.editingConnectionConfig;$('connection-test-notice').textContent=saved?`应用当前凭据与启用勾选，测试已保存版本 ${S.editingConnectionVersion}：${saved.model}，${saved.endpoint||saved.base_url}。公开设置有未保存修改时阻止请求。一次操作最多一次生成请求；结果未知时只查询原操作，不自动重发。`:'先保存公开配置，再应用本次凭据并发送最小测试请求。测试不包含企业私有数据，也不启动协商。';}
  function connectionSecrets() {
    let headers={};const raw=$('connection-headers').value.trim();if(raw){try{headers=JSON.parse(raw);}catch(_){throw new Error('额外请求头须为有效 JSON 对象。');}if(!headers||typeof headers!=='object'||Array.isArray(headers))throw new Error('额外请求头须为 JSON 对象。');}
    return {api_key:$('connection-key').value,extra_headers:headers,live_enabled:$('connection-live').checked};
  }
  function connectionSettings() {
    const pricing={};for(const [field,key] of [['input','input_per_million'],['output','output_per_million'],['cache','cached_input_per_million'],['currency','currency'],['source','source'],['version','version']]){const value=$(`connection-price-${field}`).value.trim();if(value)pricing[key]=value;}
    const settings={name:$('connection-name').value.trim(),protocol:$('connection-protocol').value,base_url:$('connection-base-url').value.trim(),model:$('connection-model').value.trim(),auth_mode:$('connection-auth').value,max_calls:integerValue('connection-max-calls'),timeout_s:Number($('connection-timeout').value),retries:integerValue('connection-retries'),max_tokens:integerValue('connection-max-output'),concurrency:integerValue('connection-concurrency'),strict_unknown:$('connection-strict-cost').checked,pricing,fake_gateway:$('connection-fake').checked};
    settings.max_cost=$('connection-max-cost').value.trim()||null;settings.owner_max_calls=$('connection-owner-max-calls').value.trim()?integerValue('connection-owner-max-calls'):null;return settings;
  }
  function connectionCredentialActions() {
    const actions={live_enabled:$('connection-live').checked};
    for(const [key,field] of [['api_key','key'],['extra_headers','headers']]){
      const mode=$(`connection-${field}-action`).value,raw=$(`connection-${field}`).value;
      actions[key]={action:mode};
      if(mode==='update'){
        if(!raw.trim())throw new Error(`${field==='key'?'API Key':'额外请求头'}选择了更新，但没有输入内容；需要移除时选择清除。`);
        if(key==='api_key')actions[key].value=raw;
        else{try{actions[key].value=JSON.parse(raw);}catch(_){throw new Error('额外请求头不是有效 JSON 对象，请检查格式。');}}
        if(key==='extra_headers'&&(!actions[key].value||typeof actions[key].value!=='object'||Array.isArray(actions[key].value)))throw new Error('额外请求头须为 JSON 对象。');
      }
    }
    return actions;
  }
  async function testCurrentConnection() {
    const cid=S.editingConnection,version=S.editingConnectionVersion,saved=S.editingConnectionConfig,key=`${cid}:${version}`,generation=S.connectionEditorGeneration;
    S.connectionTests ||= new Map();
    const previous=S.connectionTests.get(key);if(previous?.busy)return;
    let publicSettings;
    try{
      publicSettings=connectionSettings();
      if(!previous&&JSON.stringify(publicSettings)!==S.connectionFormBaseline){
        const before=JSON.parse(S.connectionFormBaseline),changed=Object.keys(publicSettings).filter(k=>JSON.stringify(publicSettings[k])!==JSON.stringify(before[k]));
        replace('connection-test-result',el('p',{class:'warning',text:`本地预检未通过：${changed.join('、')} 有未保存修改。请保存配置后再测试；本次 0 次远端请求。`}));
        $('connection-save').focus();return;
      }
      const pending=previous||{operation_id:id(),config_hash:saved.config_hash,public_settings:publicSettings};
      const body={operation:'apply_and_test',connection_version:version,operation_id:pending.operation_id,config_hash:pending.config_hash,
        public_settings:pending.public_settings,credential_actions:previous?{api_key:{action:'keep'},extra_headers:{action:'keep'},live_enabled:!!saved.live_enabled}:connectionCredentialActions()};
      pending.busy=true;S.connectionTests.set(key,pending);$('connection-test').disabled=true;
      replace('connection-test-result',el('p',{text:`操作 ${pending.operation_id} · 版本 ${version}：${previous?'查询原操作结果':'应用本次凭据并测试'}…`}));
      try{
        const result=await api(`/connections/${encodeURIComponent(cid)}`,body);
        const waiting=result.status==='in_progress'||result.status==='unknown';
        if(!waiting)S.connectionTests.delete(key);
        if(S.editingConnection!==cid||S.editingConnectionVersion!==version||generation!==S.connectionEditorGeneration)return;
        $('connection-key').value='';$('connection-headers').value='';$('connection-key-action').value='keep';$('connection-headers-action').value='keep';
        if(result.connection){S.editingConnectionConfig=result.connection;renderCredentialState(result.connection);}
        const details=el('details',{},[el('summary',{text:'预检与尝试明细'}),el('pre',{class:'api-error',text:JSON.stringify(result,null,2)})]);
        replace('connection-test-result',[el('p',{class:result.passed?'success':'warning',text:result.passed?'本次连接测试通过。':waiting?'原测试结果尚未确定；再次点击仅查询同一操作。':`测试未通过：${result.error||result.code||'见预检项'}`}),
          el('p',{class:'precise',text:`版本 ${result.connection_version??version} · 凭据代次 ${result.credential_epoch||'未建立'} · 远端请求 ${result.remote_request_count??'未知'} 次 · HTTP ${result.http_status??(result.http_sent===null?'发送状态未知':result.http_sent?'已发出':'未发出')} · 阶段 ${result.failure_stage||'完成'}`}),details]);
        $('connection-test').textContent=waiting?'查询原测试结果':'应用本次凭据并测试';
        try{await loadConnections();}catch(_){notice('测试结果已确定，但连接列表刷新失败。可手动刷新列表；刷新不会发送模型请求。','warn');}
      }catch(error){
        if(S.editingConnection===cid&&S.editingConnectionVersion===version&&generation===S.connectionEditorGeneration){replace('connection-test-result',el('p',{class:'warning',text:`结果未知：${error.message}。保留操作 ${pending.operation_id}，再次点击只查询原操作，不重复生成请求。`}));$('connection-test').textContent='查询原测试结果';}
      }finally{pending.busy=false;if(S.editingConnection===cid&&S.editingConnectionVersion===version&&generation===S.connectionEditorGeneration)$('connection-test').disabled=false;}
    }catch(error){replace('connection-test-result',validationIssues(error));}
  }
  async function openConnections() {S.connectionReturn=null;$('connection-return').hidden=true;await loadConnections();if(!S.editingConnection)editConnection();$('connections-dialog').showModal();}
  async function openConnectionVersion(cid,version,returnDialog) {
    await loadConnections();const selected=await api(`/connections/${encodeURIComponent(cid)}?version=${encodeURIComponent(version)}`);
    S.connectionReturn=returnDialog;$(returnDialog).close();editConnection(selected);
    $('connection-return').hidden=false;$('connection-return').textContent=returnDialog==='rebind-dialog'?'返回模型恢复':'返回需求访谈';
    $('connections-dialog').showModal();
  }
  async function returnFromConnection() {
    const target=S.connectionReturn;$('connections-dialog').close();S.connectionReturn=null;$('connection-return').hidden=true;
    if(target==='rebind-dialog')await openRebind();else if(target==='intake-dialog'){$('intake-dialog').showModal();renderDraft();}
  }
  async function saveConnectionCenter() {
    const generation=S.connectionEditorGeneration,cid=S.editingConnection,version=S.editingConnectionVersion;
    try{const settings=connectionSettings(),actions=connectionCredentialActions(),inherit=$('connection-inherit').checked;
      if(inherit&&['api_key','extra_headers'].some(key=>actions[key].action!=='keep'))throw new Error('请明确选择沿用当前凭据，或重新输入／清除凭据；不能同时采用两种方式。');
      if(inherit&&actions.live_enabled!==!!S.editingConnectionConfig?.live_enabled)throw new Error('沿用包含原版本的启用状态。若需改变启用状态，请保存后在新版本明确补填，或取消沿用并重新提供凭据。');
      if(!inherit){settings.live_enabled=actions.live_enabled;for(const key of ['api_key','extra_headers'])if(actions[key].action!=='keep')settings[key]=actions[key].action==='clear'?(key==='api_key'?'':{}):actions[key].value;}
      const result=await api(cid?`/connections/${encodeURIComponent(cid)}`:'/connections',cid?{operation:'save',settings,inherit_credentials:inherit,source_version:version}:settings);
      if(generation!==S.connectionEditorGeneration){await loadConnections();return;}
      S.connectionId=result.connection_id;editConnection(result);replace('connection-result',el('div',{class:'success',text:`已保存版本 ${result.connection_version??'见列表'}，0 次远端请求。凭据状态见上方；准备好后点击“应用本次凭据并测试”。`}));invalidateConfig();
      try{await loadConnections();}catch(_){notice('配置已保存，连接列表刷新失败；可手动刷新。','warn');}
    }catch(error){if(generation===S.connectionEditorGeneration)replace('connection-result',validationIssues(error));}
  }
  async function connectionOperation(operation) {
    if(!S.editingConnection)throw new Error('请先保存或选择一个连接。');
    if(operation==='test')return testCurrentConnection();
    const generation=S.connectionEditorGeneration,cid=S.editingConnection,version=S.editingConnectionVersion;
    const selected=S.connections.find(c=>c.connection_id===S.editingConnection),body={operation};
    if(operation==='disable')body.disabled=!(selected?.disabled||selected?.status==='disabled');
    if(operation==='test'||operation==='credentials')body.connection_version=S.editingConnectionVersion;
    if(operation==='credentials'){body.operation='credentials_actions';body.credential_actions=connectionCredentialActions();}
    const target=operation==='test'?'connection-test-result':'connection-result';$(`connection-${operation}`).disabled=true;
    try{const result=await api(`/connections/${encodeURIComponent(cid)}`,body);if(generation!==S.connectionEditorGeneration){await loadConnections();return;}$('connection-key').value='';$('connection-headers').value='';
      if(operation==='delete'){S.editingConnection=null;await loadConnections();editConnection();replace(target,el('p',{text:'未使用连接已删除；历史请求与费用记录保留。'}));return;}
      if(operation==='copy')S.editingConnection=result.connection_id;
      try{await loadConnections();}catch(_){notice('操作已提交，连接列表暂时无法刷新。','warn');}
      if(generation!==S.connectionEditorGeneration)return;
      if(operation==='copy'){editConnection(S.connections.find(c=>c.connection_id===S.editingConnection)||result);replace(target,el('p',{text:'已复制非秘密设置。凭据没有复制，请补填并显式测试。'}));}
      else if(operation==='test'){replace(target,[el('p',{text:result.passed===true?'本次测试通过；只证明本次任务覆盖的能力，不会启动协商。':'测试未通过；见以下结果，失败尝试仍计入次数和费用。'}),el('pre',{class:'api-error',text:JSON.stringify(result,null,2)})]);}
      else{if(operation==='disable')editConnection(await api(`/connections/${encodeURIComponent(S.editingConnection)}?version=${S.editingConnectionVersion}`));if(operation==='credentials'){S.editingConnectionConfig=result;renderCredentialState(result);$('connection-key-action').value='keep';$('connection-headers-action').value='keep';}replace(target,el('p',{text:operation==='credentials'?`版本 ${S.editingConnectionVersion} 的本次凭据已补填，配置、绑定与已有历史保持不变。尚未发起请求；可返回原场次后主动继续。`:'连接状态已更新；已有场次仍按绑定版本处理，请在安全边界重新绑定。'}));}
    }catch(error){if(generation===S.connectionEditorGeneration)replace(target,validationIssues(error));}finally{if(generation===S.connectionEditorGeneration)$(`connection-${operation}`).disabled=!S.editingConnection;}
  }
  function updateReadiness() {
    if(!$('config-readiness'))return;const kind=$('config-policy').value,cid=$('config-connection').value,c=S.connections.find(c=>c.connection_id===cid);
    $('config-readiness').textContent=['hybrid','model'].includes(kind)?`${policyName(kind)}：${c?connectionLabel(c)+(c.ready?'。已就绪，测试状态见连接中心。':'。尚未就绪；请在连接中心提供凭据或调整额度。'):'尚未选择连接，不能用规则代替模型运行。'}`:kind==='mixed'?'逐企业设置：每家实际策略和连接在下表指定，继承项使用统一连接。':'当前为离线规则或测试方式，不需要模型连接，不冒充混合。';
  }
  async function refreshReference() {
    if(!S.latest)return;
    const request=S.refreshId;
    if(REPLAY){S.reference=REPLAY.reference||null;}
    else if(S.session?.authorization?.role==='agent'){S.reference=null;$('reference-status').textContent='全信息参考界仅对授权观察者可见。';return;}
    else{const result=await api(sessionPath('/reference'));if(request!==S.refreshId)return;S.reference=result;}
    const r=S.reference;
    $('reference-status').textContent=!r?'全信息参考界：本回放未保存，保留未知。':`全信息参考界：${({waiting:'等待独立求解',upper_bound:'已求放松上界',optimal:'已求最优',feasible:'已得可行解',failed:'求解失败'})[r.status]||r.status}${r.welfare!==undefined?' · 福利 '+r.welfare+' '+(S.session.config.utility_unit||''):''}。${r.scope||r.error||'忽略部分约束的参考值不作为企业策略输入。'}`;
  }
  async function openResearch() {
    if(!S.session)throw new Error('请先选择场次。');
    if(S.session.authorization?.role==='agent')throw new Error('全信息参考仅对获授权观察者开放，不进入企业助手上下文。');
    for(const [target,index] of [['research-first',0],['research-second',1]])replace(target,agents().map((a,i)=>option(a.id,`${a.name}（${a.id}）`,a.id===S.selected[index]||!S.selected[index]&&i===index)));
    $('research-dialog').showModal();await loadResearch();
  }
  async function loadResearch() {
    const request=S.refreshId,until=viewSeq(),first=$('research-first').value,second=$('research-second').value;
    const query=new URLSearchParams({at_seq:String(until)});if(first&&second&&first!==second){query.set('first',first);query.set('second',second);}
    let result;
    if(REPLAY){result=(REPLAY.diagnostics||[]).find(d=>d.cursor_seq===until&&(!d.bilateral||d.bilateral.participants?.includes(first)&&d.bilateral.participants?.includes(second)));if(!result){replace('research-result',el('p',{class:'empty',text:'此离线文件未导出该历史状态的诊断。账本与曲线仍可核验；没有用最终诊断替代历史结果。可使用交付的 Python 复算工具在该事件重建状态后重新计算。'}));$('research-export').disabled=true;return;}}
    else result=await api(sessionPath(`/diagnostics?${query}`));
    if(request!==S.refreshId)return;S.diagnostics=result;$('research-export').disabled=false;
    const opportunity=result.opportunities||{},bilateral=result.bilateral||{},best=bilateral.best||bilateral.solution||{};
    replace('research-result',[el('p',{text:`参考截至事件 #${result.cursor_seq}，账本版本 ${result.state_version}。全部采用观察者全信息，只作离线诊断，不影响任何企业候选或成交。`}),
      el('h3',{text:'双边离散 Nash 乘积参考'}),el('p',{class:'small',text:'当前不交易账户是分歧点；枚举整数数量和金额网格。零乘积仍可能存在单方或总体改善，不等于没有机会。'}),
      el('pre',{class:'api-error',text:result.bilateral?JSON.stringify(bilateral,null,2):'该导出没有保存所选企业对的 Nash 乘积结果；未推断或补造。'}),el('h3',{text:'剩余双边改善机会'}),el('p',{class:'small',text:opportunity.complete?'本次声明范围已完成扫描；仍不构成一般网络博弈均衡证明。':'本次为有界部分扫描，不能标为全局稳定或无改善机会。'}),el('pre',{class:'api-error',text:JSON.stringify(opportunity,null,2)}),
      el('h3',{text:'现有福利参考界'}),el('p',{class:'small',text:'全信息松弛上界可能忽略预算、初始产权、逐笔个体理性及交易可达性，允许重新分配公共池或闲置供给；不是保证可达的成交方案。'}),el('pre',{class:'api-error',text:JSON.stringify(result.reference||{},null,2)})]);
  }
  async function openRebind() {
    await loadConnections();
    const modelAgents=agents(S.latest?.config).filter(a=>['model','pi','hybrid'].includes(a.policy?.kind));
    replace('rebind-agents',modelAgents.map(a=>{const checkbox=el('input',{type:'checkbox',value:a.id,'aria-label':`重连 ${a.id}`});checkbox.checked=true;return el('label',{},[checkbox,`${a.id} ${a.name}`]);}));
    const groups=new Map();for(const a of modelAgents){const binding=S.latest?.model_bindings?.[a.id]||a.policy,cid=binding.connection_id,version=binding.connection_version;if(!cid||!version)continue;const key=`${cid}:${version}`;if(!groups.has(key))groups.set(key,{cid,version,agents:[],model:binding.model});groups.get(key).agents.push(a.id);}
    replace('rebind-original-versions',[el('h3',{text:'按原绑定版本恢复'}),el('p',{class:'small muted',text:'补填每个原版本的本次凭据后，可直接返回场次点击继续；无需改绑。此处没有发送模型请求，也不改变历史配置。'}),...Array.from(groups.values()).map(g=>el('div',{class:'button-row gap-top'},[el('span',{text:`企业 ${g.agents.join('、')} · ${g.model||g.cid} · 原绑定版本 ${g.version}`}),el('button',{'data-restore-connection':g.cid,'data-restore-version':g.version,text:`补填原版本 ${g.version} 凭据`,onclick:()=>action(()=>openConnectionVersion(g.cid,g.version,'rebind-dialog'))})]))]);
    replace('rebind-result',[]);$('rebind-dialog').showModal();
  }
  async function rebindModels() {
    const selected=[...$('rebind-agents').querySelectorAll('input:checked')].map(n=>n.value);
    if(!selected.length)throw new Error('请选择需要重连的模型企业。');
    const live=$('rebind-live-enabled').checked,fake=$('rebind-fake-gateway').checked;
    if(live===fake)throw new Error('请明确选择真实服务或本机假网关中的一项。');
    const connection=await api('/connections',{base_url:$('rebind-base-url').value,model:$('rebind-model').value,api_key:$('rebind-key').value,max_calls:integerValue('rebind-max-calls'),live_enabled:live,fake_gateway:fake,...readConnectionAdvanced('rebind')});
    $('rebind-key').value='';$('rebind-extra-headers').value='';S.connectionId=connection.connection_id;
    for(const aid of selected)await api(sessionPath('/connections'),{agent_id:aid,connection_id:S.connectionId});
    replace('rebind-result',el('div',{class:'success',text:`已为 ${selected.join('、')} 绑定本次连接。尚未恢复运行；关闭窗口后点击“继续”。`}));
  }
  async function bindExistingModels() {
    const selected=[...$('rebind-agents').querySelectorAll('input:checked')].map(n=>n.value),cid=$('rebind-existing-connection').value;
    if(!selected.length||!cid)throw new Error('请选择待绑定的企业和已保存模型连接。');
    for(const aid of selected)await api(sessionPath('/connections'),{agent_id:aid,connection_id:cid});
    replace('rebind-result',el('div',{class:'success',text:`已为 ${selected.join('、')} 显式绑定该连接的新版本。此操作没有发起模型请求；关闭后由你点击继续。历史绑定和账本保留。`}));
  }
  async function connectionLedger(after=0) {
    if(!S.editingConnection)return;const selected=S.editingConnection,result=await api(`/connections/${encodeURIComponent(selected)}/calls?after_cursor=${after}&limit=200`);if(selected!==S.editingConnection)return;
    replace('connection-test-result',[el('h3',{text:'该连接的完整归属账本'}),el('p',{class:'small',text:'连接测试、访谈、企业 Agent 的每次实际 HTTP 尝试分别归属；失败、取消和重试仍保留。此处是连接全生命周期，与当前场次历史游标分开。'}),el('pre',{class:'api-error',text:JSON.stringify(result.summary||{},null,2)}),el('div',{class:'table-scroll'},makeTable(['尝试 ID','归属','主体','模型 / 连接版本','结果','费用状态','金额','币种'],(result.attempts||[]).map(a=>[a.call_attempt_id,a.owner_kind,a.owner_id,`${a.model} / ${a.connection_version}`,a.code||a.result,LABEL[a.cost_status]||a.cost_status,a.amount,a.currency]))),...(result.has_more?[el('button',{text:'下一页尝试（200 条）',onclick:()=>action(()=>connectionLedger(result.next_cursor))})]:[])]);
  }
  async function openPreview() {
    replace('preview-buyer',agents().map(a=>option(a.id,`${a.id} ${a.name}`,a.id===S.focus)));
    replace('preview-seller',agents().map(a=>option(a.id,`${a.id} ${a.name}`,a.id!==S.focus)));
    if(agents().length>1)$('preview-seller').value=agents().find(a=>a.id!==$('preview-buyer').value)?.id||'';
    $('preview-qty').step=isEnergy()?S.session.config.resource.quantity_quantum:'1';$('preview-qty').min=$('preview-qty').step;$('preview-qty').value=isEnergy()?'0.1':'1';replace('preview-result',[]);$('preview-dialog').showModal();
  }
  function renderEvaluation(result) {
    const ownOnly=result.preview_scope==='own_and_public_constraints';
    const box=el('div',{});box.append(el('div',{class:result.ok?'success':'issue',text:`${result.ok?(ownOnly?'本人及公开约束通过':'可行'):'未通过'}：${result.message||LABEL[result.code]||result.code||'未知'}；预测依据状态版本 ${text(result.observed_state_version??result.state_version)}`}));
    if(ownOnly)box.append(el('p',{class:'small',text:'对方私有约束未知。本次仅为本人预测，尚未提交报价；成交须由系统在实际提交后检查双方最新账本。'}));
    const interval=result.compensation_interval;if(interval)box.append(el('p',{text:`依据授权参数得到的总补偿区间：${text(interval.minimum)} ～ ${text(interval.maximum)}；${interval.exists?'存在可行区间':'不存在可行区间'}。`}));
    for(const violation of result.violations||[])box.append(el('p',{class:'small',text:`${violation.field||violation.code}：${violation.message||''}${violation.actual!==undefined?'；预测 '+violation.actual:''}${violation.limit!==undefined?'；上限 '+violation.limit:''}${violation.excess!==undefined?'；超出 '+violation.excess:''}`}));
    const aids=[...new Set([...Object.keys(result.before||{}),...Object.keys(result.after||{})])];
    if(aids.length){const rows=[];for(const aid of aids)for(const [key,label] of [[isEnergy()?'energy_kwh':'quota',isEnergy()?'电量 kWh':'配额'],['bill','预计净账单'],['utility','方案经济评价 U']])rows.push([`${aid} ${label}`,result.before?.[aid]?.[key],result.after?.[aid]?.[key]]);box.append(el('div',{class:'table-scroll'},makeTable(['指标','当前','预测交易后'],rows)));box.append(el('p',{text:`本笔预测 ΔU：${Object.entries(result.delta_utility||{}).map(([a,v])=>`${a} ${v}`).join('；')||'未知'}`}));}
    return box;
  }
  async function evaluatePreview() {const result=await api(sessionPath('/preview'),{buyer_id:$('preview-buyer').value,seller_id:$('preview-seller').value,...(isEnergy()?{quantity_kwh:$('preview-qty').value}:{qty:integerValue('preview-qty')}),comp:$('preview-comp').value,cursor_seq:viewSeq()});replace('preview-result',renderEvaluation(result));}
  async function downloadEnergyTemplate(format) {
    if(REPLAY)throw new Error('离线回放请使用发行目录内的场景模板。');
    const response=await fetch(`/api/v2/scenarios/template?format=${format}&count=${$('preset-count').value}`,{headers:bearer?{Authorization:`Bearer ${bearer}`}:{},credentials:'same-origin',cache:'no-store'});
    if(!response.ok)throw new Error('电量模板读取失败。');saveBlob(await response.blob(),`electricity-${$('preset-count').value}.${format}`);
  }
  function timestampMicros(value) {
    if(typeof value!=='string')return null;
    const match=/^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d{1,6}))?(Z|[+-]\d\d:\d\d)$/.exec(value);
    if(!match)return null;
    const seconds=Date.parse(match[1]+match[3]);
    return Number.isFinite(seconds)?BigInt(seconds)*1000n+BigInt((match[2]||'').padEnd(6,'0')):null;
  }
  function offlineCallsAt(values,timestamp) {
    // Mirror projections.calls_at: completion and invoice knowledge are two
    // different clocks. Never infer an unversioned invoice from ended_at.
    const instant=timestampMicros;
    const cursor=instant(timestamp),fields=['cost_status','amount','currency','cost_source','pricing_version','cost_reason'];
    if(cursor===null)return [];
    return values.filter(raw=>instant(raw.started_at)===null||instant(raw.started_at)<=cursor).map(raw=>{
      const item=structuredClone(raw),history=(raw.cost_history||[]).filter(v=>v&&typeof v==='object'&&instant(v.known_at)!==null&&instant(v.known_at)<=cursor).map(v=>structuredClone(v));
      const current={known_at:raw.cost_updated_at,cost_version:raw.cost_version};for(const field of fields)current[field]=raw[field];
      const eligible=[...history,...(instant(current.known_at)!==null&&instant(current.known_at)<=cursor?[current]:[])];
      for(const key of ['cost_history','cost_updated_at','cost_version','known_at'])delete item[key];
      if(instant(raw.ended_at)===null||instant(raw.ended_at)>cursor){
        Object.assign(item,{ended_at:null,result:'requesting',status:'started',actual_output:null,amount:null,currency:null,pricing_version:null,cost_status:'unknown',cost_reason:'pending_at_cursor',code:null});
        for(const key of ['input_tokens','output_tokens','total_tokens','cache_read_tokens','cache_write_tokens','cost_source','elapsed_ms','http_status'])item[key]=null;
      }else if(eligible.length){
        eligible.sort((a,b)=>{const left=instant(a.known_at),right=instant(b.known_at);return left<right?-1:left>right?1:(a.cost_version||0)-(b.cost_version||0);});const selected=eligible.at(-1);
        for(const field of fields)item[field]=selected[field]??null;
        item.cost_updated_at=selected.known_at;item.cost_version=selected.cost_version??null;
        const past=history.filter(v=>v.known_at!==selected.known_at||v.cost_version!==selected.cost_version);if(past.length)item.cost_history=past;
      }else Object.assign(item,{amount:null,currency:null,cost_source:null,pricing_version:null,cost_status:'unknown',cost_reason:'cost_not_known_at_cursor'});
      return item;
    });
  }
  function replayAtCursor() {
    const seq=viewSeq(),data=structuredClone(REPLAY);
    data.session=offlineSnapshot(seq);data.session.last_seq=data.session.latest_seq=seq;data.session.latest_cycle=data.session.state.cycle;data.session.committed_state_version=data.session.state.state_version;
    data.read_range={from_seq:initialSeq(),to_seq:seq};data.next_cursor=seq;data.committed_state_version=data.session.state.state_version;
    data.events=data.events.filter(e=>e.seq<=seq);data.series=(Array.isArray(data.series)?data.series:[]).filter(p=>p.event_seq<=seq);data.snapshots=(data.snapshots||[]).filter(p=>p.seq<=seq);
    data.overviews=(data.overviews||[]).filter(p=>p.cursor_seq<=seq);
    if(data.session.authorization?.role==='agent'){delete data.reference;delete data.reference_cursor_seq;delete data.diagnostics;}
    else if(Array.isArray(data.diagnostics))data.diagnostics=data.diagnostics.filter(p=>p.cursor_seq<=seq);
    data.cost_timeline=(data.cost_timeline||[]).filter(p=>p.event_seq<=seq);
    const stamp=data.events.at(-1)?.timestamp;
    data.attempts=offlineCallsAt(data.attempts||[],stamp);
    const costs=data.cost_timeline_version==='cost_known_at_v1'?data.cost_timeline.at(-1):null;
    if(!costs)data.cost_timeline=[];
    data.cost_summary=data.call_summary=costs?.summary||{coverage:'unknown',reason:'cost_knowledge_timeline_unavailable'};data.cost_summaries_by_owner=costs?.by_owner||{};
    if(data.reference_cursor_seq>seq){delete data.reference;delete data.reference_cursor_seq;}
    return data;
  }
  async function downloadExport(format) {
    if(REPLAY){
      const data=replayAtCursor();
      if(format==='json'){saveJSON(data,`NegoAgent-${REPLAY.session.id}.json`);return;}
      if(format==='html'){const html=OFFLINE_TEMPLATE.cloneNode(true),script=[...html.querySelectorAll('script')].find(s=>s.textContent.trim().startsWith('window.__NEGO_REPLAY__='));if(!script)throw new Error('离线原始模板缺少数据入口，无法安全生成HTML。');script.textContent='window.__NEGO_REPLAY__='+JSON.stringify(data).replaceAll('<','\\u003c').replaceAll('>','\\u003e').replaceAll('&','\\u0026')+';';saveBlob(new Blob(['<!doctype html>\n'+html.outerHTML],{type:'text/html;charset=utf-8'}),`NegoAgent-${data.session.id}-${seqOf({seq:viewSeq()})}.html`);return;}
      const points=data.series,columns=['session_id','agent_id','resource_id','delivery_slot','cycle','sample_kind','event_seq','state_version','quota','d','m','shortage','base_charge','comp_paid','comp_received','net_transfer','bill','B','budget_headroom','utility','utility_gain','baseline_id','baseline_utility','resource_unit','money_unit','utility_unit','metrics_version','model_version','quantity_quantum','energy_kwh','initial_energy','hard_min_energy','target_energy','max_energy','shortage_kwh','delivery_start','delivery_end','timezone','budget_basis'];
      const quote=v=>`"${String(v??'').replaceAll('"','""')}"`;
      saveBlob(new Blob(['\uFEFF'+[columns.map(quote).join(','),...points.map(p=>columns.map(k=>quote(p[k])).join(','))].join('\r\n')],{type:'text/csv;charset=utf-8'}),`NegoAgent-${REPLAY.session.id}.csv`);return;
    }
    const response=await fetch(`/api/v2${sessionPath(`/export?format=${format}&until_seq=${viewSeq()}`)}`,{headers:bearer?{Authorization:`Bearer ${bearer}`}:{},credentials:'same-origin',cache:'no-store'});
    if(!response.ok)throw new Error(`导出失败 (${response.status})`);
    if(response.headers.get('Content-Disposition')?.toLowerCase().includes('attachment')){saveBlob(await response.blob(),`NegoAgent-${S.latest.id}.${format}`);notice(`已导出 ${format.toUpperCase()}；完整精度和单位来自同一已提交账本。`);return;}
    if(response.headers.get('Content-Type')?.includes('application/json')&&format!=='json'){
      const data=await response.json();if(data.content!==undefined){saveBlob(new Blob([data.content],{type:format==='html'?'text/html':'text/csv'}),data.filename||`NegoAgent-${S.latest.id}.${format}`);return;}
      if(data.download_url){const url=new URL(data.download_url,location.href);if(url.origin!==location.origin)throw new Error('拒绝将本机凭据发送到外部下载地址。');const download=await fetch(url,{headers:bearer?{Authorization:`Bearer ${bearer}`}:{},credentials:'same-origin'});if(!download.ok)throw new Error('导出文件读取失败');saveBlob(await download.blob(),data.filename||`NegoAgent-${S.latest.id}.${format}`);return;}throw new Error('服务没有返回可下载的导出文件。');
    }
    saveBlob(await response.blob(),`NegoAgent-${S.latest.id}.${format}`);notice(`已导出 ${format.toUpperCase()}；完整精度和单位来自同一已提交账本。`);
  }
  async function loadCalls(ownerKind='negotiation',more=false,owner='all') {
    const request=++S.callsRequest,viewRequest=S.refreshId,after=more?S.callsCursor:0;
    S.callsOwnerKind=ownerKind;S.callsOwner=owner;
    const path=ownerKind==='intake'?`/intakes/${encodeURIComponent(S.draft.intake_id)}/calls`:sessionPath('/calls');
    const query=new URLSearchParams({after_cursor:String(after),limit:'200'});if(owner!=='all')query.set('owner_id',owner);if(ownerKind==='negotiation')query.set('until_seq',String(viewSeq()));
    let result;
    if(REPLAY){const timestamp=(REPLAY.events||[]).find(e=>Number(e.seq)===viewSeq())?.timestamp;
      const rows=offlineCallsAt(REPLAY.attempts||[],timestamp).filter(a=>owner==='all'||a.owner_id===owner);
      const timeline=(REPLAY.cost_timeline||[]).filter(p=>p.event_seq<=viewSeq()).at(-1);
      const summary=REPLAY.cost_timeline_version==='cost_known_at_v1'?(owner==='all'?timeline?.summary:timeline?.by_owner?.[`${ownerKind}:${owner}`]):null;result={attempts:rows.slice(after,after+200),summary:summary||{coverage:'unknown',reason:'historical_cost_summary_not_exported'},next_cursor:Math.min(rows.length,after+200),has_more:after+200<rows.length};}
    else result=await api(`${path}?${query}`);
    if(request!==S.callsRequest||ownerKind==='negotiation'&&viewRequest!==S.refreshId)return;
    S.calls=more?[...S.calls,...(result.attempts||[])].slice(-400):result.attempts||[];S.callsSummary=result.summary||{};S.callsCursor=result.next_cursor??S.calls.length;
    replace('calls-owner',[option('all',ownerKind==='intake'?'全部访谈尝试':'全部协商主体',owner==='all'),...(ownerKind==='intake'?[]:agents().map(a=>option(a.id,`${a.id} ${a.name}`,owner===a.id)))]);
    $('calls-more').hidden=!result.has_more;renderCalls();if(!$('calls-dialog').open)$('calls-dialog').showModal();
  }
  function renderCalls() {
    const owner=S.callsOwner,rows=S.calls;
    const summary=S.callsSummary||{},blocks=[];
    blocks.push(el('div',{},[el('small',{text:'当前汇总范围'}),el('strong',{text:owner==='all'?(S.callsOwnerKind==='intake'?'本次访谈':'整场协商'):owner}),el('small',{text:owner==='all'?'服务保存的完整尝试；下表有界分页':'该主体的完整尝试；不受下表分页影响'})]));
    if(summary.coverage==='no_calls'||summary.attempts===0)blocks.push(el('div',{},[el('small',{text:S.callsOwnerKind==='intake'?'访谈调用':'协商调用'}),el('strong',{text:'0 次'}),el('small',{text:'记录确认没有调用；规则 / 表单路径 API 费用为 0。'})]));
    else{
      for(const [currency,amounts] of Object.entries(summary.currencies||{}))blocks.push(el('div',{},[el('small',{text:`${currency} · 已知部分`}),el('strong',{text:`确认 ${text(amounts.confirmed)}`}),el('small',{text:`估算 ${text(amounts.estimated)}；两种状态分列`})]));
      for(const [key,label] of [['confirmed','已确认费用'],['estimated','估算费用'],['unknown','未知费用尝试']]){
        if(key!=='unknown'&&Object.keys(summary.currencies||{}).length)continue;
        const value=summary[key]??summary[`${key}_amount`]??summary[`${key}_total`]??summary[`${key}_count`]??summary[`${key}_attempts`];
        blocks.push(el('div',{},[el('small',{text:label}),el('strong',{text:value===undefined?'见分项记录':typeof value==='object'?JSON.stringify(value):value}),el('small',{text:key==='unknown'?'未知金额不可当作零':'仅本状态的已知部分，按币种分别核算'})]));
      }
      blocks.push(el('div',{},[el('small',{text:'费用覆盖情况'}),el('strong',{text:summary.attempts!==undefined?`${text(summary.known_attempts)} / ${summary.attempts}`:'未知'}),el('small',{text:summary.attempts!==undefined?'当前汇总范围的完整尝试；金额不跨币种相加':'导出未保存该主体汇总；不从局部分页伪造完整费用'})]));
    }
    replace('calls-summary',blocks);
    replace('calls-table',makeTable(['尝试 ID','归属','模型','结果','输入 token','输出 token','费用状态','金额','币种','依据 / 未知原因'],rows.map(a=>[a.call_attempt_id,a.owner_kind==='intake'?`访谈 ${a.intake_id||a.owner_id||''}`:a.agent_id||a.owner_id||'归属未知',a.model,LABEL[a.status||a.result]||a.status||a.result,a.input_tokens??a.tokens?.input??a.usage?.prompt_tokens,a.output_tokens??a.tokens?.output??a.usage?.completion_tokens,LABEL[a.cost_status]||a.cost_status,a.amount,a.currency,a.cost_reason||a.reason||a.pricing_version||'未知'])));
  }
  function comparisonCompatible(left,right) {
    const lc=left.config,rc=right.config;
    const same=(a,b,keys)=>keys.every(key=>a?.[key]===b?.[key]);
    return same(lc,rc,['model_version','utility_unit'])&&same(left.metrics,right.metrics,['metrics_version'])&&
      same(lc.resource,rc.resource,['id','unit','delivery_slot','quantity_quantum','delivery_start','delivery_end','timezone'])&&
      same(lc.money,rc.money,['unit','currency','budget_basis']);
  }
  function comparisonShortage(session) {
    const summary=session.metrics?.summary||{};
    return isEnergy(session.config)?summary.shortage_kwh:summary.shortage;
  }
  async function compareSessions() {
    const a=$('compare-left').value,b=$('compare-right').value;if(!a||!b)throw new Error('请选择两个已有场次。');
    const [left,right]=await Promise.all([api(`/sessions/${encodeURIComponent(a)}`),api(`/sessions/${encodeURIComponent(b)}`)]);
    const lc=left.config,rc=right.config,compatible=comparisonCompatible(left,right);
    const box=el('div',{class:'comparison-summary'},[el('p',{class:compatible?'':'warning',text:compatible?'模型、指标、资源单位、粒度与交付时段兼容，可以并列核对。':'口径不兼容：模型、指标版本、资源单位、粒度、交付时段或资金口径不同。下表仅展示原值，不计算改善或优劣。'})]);
    const fields=[['场景',lc.name,rc.name],['配置哈希',lc.config_hash,rc.config_hash],['协议',lc.protocol_version,rc.protocol_version],['模型 / 指标版本',`${lc.model_version} / ${left.metrics.metrics_version}`,`${rc.model_version} / ${right.metrics.metrics_version}`],['资源单位 / 粒度',`${lc.resource.unit} / ${lc.resource.quantity_quantum||'1'}`,`${rc.resource.unit} / ${rc.resource.quantity_quantum||'1'}`],['交付窗口',isEnergy(lc)?`${lc.resource.delivery_start} → ${lc.resource.delivery_end} · ${lc.resource.timezone}`:lc.resource.delivery_slot,isEnergy(rc)?`${rc.resource.delivery_start} → ${rc.resource.delivery_end} · ${rc.resource.timezone}`:rc.resource.delivery_slot],['状态',LABEL[left.status]||left.status,LABEL[right.status]||right.status],['结束原因',left.reason||'未结束 / 未记录',right.reason||'未结束 / 未记录'],['已结算周期',left.state.cycle,right.state.cycle],['企业数量',lc.agents.length,rc.agents.length],['供给',`${lc.resource.total_supply} ${lc.resource.unit}`,`${rc.resource.total_supply} ${rc.resource.unit}`],['软目标缺口',`${text(comparisonShortage(left))} ${lc.resource.unit}`,`${text(comparisonShortage(right))} ${rc.resource.unit}`],['方案经济评价总和',left.metrics.summary.welfare,right.metrics.summary.welfare],['相对起点评价增量',left.metrics.summary.utility_gain,right.metrics.summary.utility_gain],['成交数',left.metrics.summary.trade_count,right.metrics.summary.trade_count]];
    box.append(el('div',{class:'table-scroll'},makeTable(['字段',String(a).slice(0,12),String(b).slice(0,12)],fields)));
    const differences=configDifferences(lc,rc);
    box.append(el('h3',{class:'gap-top',text:'配置差异 · 相同字段省略'}));
    if(differences.total){box.append(el('p',{class:'small muted',text:`共 ${differences.total} 项差异，显示 ${differences.rows.length} 项${differences.total>differences.rows.length?'；已截断至 200 项，完整配置可在下方展开核对':''}。企业按稳定 ID 对齐，策略和运行限额按保存版本比较。`}),el('div',{class:'table-scroll'},makeTable(['配置字段',String(a).slice(0,12),String(b).slice(0,12)],differences.rows)));}
    else box.append(el('p',{class:'small muted',text:'所比较的场景、企业参数、策略、运行设置、资源和金额口径无差异。'}));
    const ids=[...new Set([...Object.keys(left.metrics.agents),...Object.keys(right.metrics.agents)])];
    box.append(el('h3',{class:'gap-top',text:'各企业模型收益 U（缺失主体保留未知）'}),el('div',{class:'table-scroll'},makeTable(['企业',`${String(a).slice(0,8)} U`,`${String(a).slice(0,8)} ΔU`,`${String(b).slice(0,8)} U`,`${String(b).slice(0,8)} ΔU`],ids.map(aid=>[aid,left.metrics.agents[aid]?.utility,left.metrics.agents[aid]?.utility_gain,right.metrics.agents[aid]?.utility,right.metrics.agents[aid]?.utility_gain]))));
    const [callsA,callsB]=await Promise.all([api(`/sessions/${encodeURIComponent(a)}/calls?limit=1`),api(`/sessions/${encodeURIComponent(b)}/calls?limit=1`)]);
    box.append(el('h3',{class:'gap-top',text:'调用费用与覆盖'}),el('div',{class:'table-scroll'},makeTable(['场次','服务汇总（已确认 / 估算 / 未知分列）'],[[a,JSON.stringify(callsA.summary||{})],[b,JSON.stringify(callsB.summary||{})]])));
    const details=el('details',{},[el('summary',{text:'完整配置差异依据'}),el('div',{class:'intake-columns'},[el('pre',{class:'api-error',text:JSON.stringify(lc,null,2)}),el('pre',{class:'api-error',text:JSON.stringify(rc,null,2)})])]);box.append(details);replace('comparison-result',box);$('comparison-result').className='';
  }
  async function prepareComparison() {
    const config=$('comparison-source').value==='draft'?readConfig():S.latest?.config||S.config;
    if(!config)throw new Error('请先使用规则示例、导入场景或选择已有场次。');
    const connection=$('comparison-connection').value;
    const result=await api('/comparisons/prepare',{config,connection_id:connection||null,observation_cycles:integerValue('comparison-cycles'),order_offset:integerValue('comparison-order')});
    S.comparison=result;S.comparisonSessions={};S.comparisonReport=null;$('comparison-export-report').disabled=true;$('comparison-export-plan').disabled=false;
    const controls=result.controls||{};
    replace('comparison-controls',[
      el('p',{text:`共同条件：${controls.observation_cycles} 个观察周期；轮转偏移 ${controls.order_offset}；协议 ${controls.protocol_version}；每家每周期 ${controls.opportunities_per_actor_per_cycle} 个正式行动机会。`}),
      el('p',{class:'small',text:`统一请求并发 ${controls.concurrency}，超时 ${controls.timeout_s} 秒，重试 ${controls.retries} 次，本场请求上限 ${text(controls.max_calls)}。原始信息权限相同，内部候选限制和计算过程不同。`}),
      el('details',{},[el('summary',{text:'精确比较条件与实例标识'}),el('pre',{class:'api-error',text:JSON.stringify(controls,null,2)})])]);
    replace('comparison-conditions',(result.conditions||[]).map(condition=>{
      const cid=condition.condition_id,selectedConnection=S.connections.find(c=>c.connection_id===connection),ready=condition.ready&&(!condition.requires_connection||selectedConnection?.ready);
      const selector=el('select',{id:`comparison-session-${condition.kind}`,class:'comparison-session','data-condition':cid,'aria-label':`${condition.label}实际场次`},[option('','未创建或选择场次'),...S.sessions.map(row=>option(row.id,`${row.config?.name||row.name||'场次'} · ${row.id.slice(0,8)}`))]);
      selector.addEventListener('change',()=>{S.comparisonSessions[cid]=selector.value;});
      return el('article',{class:'comparison-condition'},[
        el('h3',{text:condition.label}),el('p',{class:'small',text:`策略 ${condition.strategy_version}；${condition.kind==='rule_concession'?'规则零模型调用。':ready?'所选连接已就绪，真实调用仍由显式开始触发。':'连接或凭据待配置，不会替换成规则。'}`}),
        el('p',{class:'small muted',text:`候选限制：${condition.differences?.candidate_restriction?'本人可行候选集':'纯模型直接提出协议内条款'}。模型请求：${condition.differences?.model_requests?'需要':'不需要'}。`}),
        el('button',{class:'primary',text:'创建此条件场次',...(ready?{}:{disabled:''}),onclick:()=>action(async()=>{const button=document.querySelector(`[data-create-condition="${cid}"]`);if(button)button.disabled=true;try{const saved=await api('/sessions',{scenario:condition.scenario,request_id:`comparison-${result.comparison_id}-${cid}`});const sid=saved.id||saved.session?.id||saved.session_id;S.comparisonSessions[cid]=sid;await loadSessions();selector.value=sid;notice(`${condition.label}场次已创建。点击“打开场次”，再由你按开始；创建没有发出模型请求。`);}finally{if(button)button.disabled=false;}}),'data-create-condition':cid}),
        el('label',{class:'gap-top'},['实际场次',selector]),el('button',{class:'quiet',text:'打开场次 / 手动运行',onclick:()=>action(async()=>{const sid=selector.value;if(!sid)throw new Error('请先创建或选择该条件的场次。');await chooseSession(sid);$('nav-negotiate').click();})}),
        el('details',{},[el('summary',{text:'精确条件配置'}),el('pre',{class:'api-error',text:JSON.stringify(condition.scenario,null,2)})])
      ]);
    }));
    $('comparison-report').disabled=false;replace('comparison-study-result',el('p',{class:'small muted',text:'三种条件已预览，未自动创建或开始。无成交、失败或混合不优的结果都要保留；不把消息当成独立样本。'}));
  }
  async function reportComparison() {
    const selectors=[...document.querySelectorAll('.comparison-session')],ids=selectors.map(s=>s.value).filter(Boolean);
    if(!S.comparison)throw new Error('请先预览并保存三种对照条件。');
    if(new Set(ids).size!==ids.length)throw new Error('同一场次不能重复充当不同条件。');
    const assignments=selectors.map(s=>({condition_id:s.dataset.condition,session_id:s.value||null}));
    const result=await api('/comparisons/report',{comparison_id:S.comparison.comparison_id,assignments});S.comparisonReport=result;$('comparison-export-report').disabled=false;
    replace('comparison-study-result',[
      el('p',{text:`预计 ${result.expected_runs} 场；已有 ${result.recorded_runs} 场；匹配条件且完整观察 ${text(result.complete_observation_runs)} 场；未完整或失败 ${text(result.incomplete_or_failed_runs)} 场；条件不匹配 ${text(result.mismatched_runs)} 场；缺失 ${text(result.missing_runs)} 场。`}),
      el('p',{class:result.valid_three_strategy_comparison?'success':'warning',text:result.valid_three_strategy_comparison?'三种实际场次均与已保存条件匹配，并完成共同观察窗口。':'尚未形成完整可比的三策略结果。缺失、失败与条件不匹配均保留，不据此判断策略优劣。'}),
      el('div',{class:'table-scroll'},makeTable(['预定条件','实际场次','核对状态','原因'],(result.condition_checks||[]).map(c=>[policyName(c.expected_kind),c.session_id||'未选择',({missing:'缺失',mismatched:'条件不匹配',incomplete:'观察未完成',complete:'匹配且完整'})[c.status]||c.status,(c.reasons||[]).map(r=>({no_session_assigned:'尚未指定场次',instance_or_run_controls_mismatch:'经济实例、顺序、协议或运行窗口与预定条件不同',strategy_or_connection_version_mismatch:'策略参数或连接版本与预定条件不同',connection_changed_during_run:'运行中更换过连接配置'})[r]||r).join('；')]))),
      el('p',{class:'small',text:'这是最小工程对照；允许混合不优于规则。整场实例是样本单位，不把企业、消息或周期当作相互独立样本。'}),
      el('div',{class:'table-scroll'},makeTable(['实际场次','策略','状态 / 原因','观察周期','成交','总效用改善','期末缺口（资源单位）','无效动作 / 分母','请求尝试','费用覆盖'],(result.conditions||[]).map(r=>[r.session_id,(r.policy_kinds||[]).map(policyName).join('/'),`${LABEL[r.status]||r.status} / ${r.reason||'未记录'}`,`${r.observed_cycles}/${r.requested_cycles}`,r.trade_count,r.welfare_gain,`${text(r.final_shortage)} ${r.resource_unit||'单位未记录'}`,`${r.invalid_action_count}/${r.decision_opportunities}`,r.attempt_count,JSON.stringify(r.costs||{})]))),
      el('details',{},[el('summary',{text:'完整研究报告：各企业 ΔU、条款消息、token、费用与剩余机会'}),el('pre',{class:'api-error',text:JSON.stringify(result,null,2)})])
    ]);
  }
  function configDifferences(left,right) {
    const rows=[];let total=0;
    const canonical=value=>value&&typeof value==='object'?(Array.isArray(value)?value.map(canonical):Object.fromEntries(Object.keys(value).sort().map(k=>[k,canonical(value[k])]))):value;
    const display=value=>value===undefined?'缺失 / 不适用':typeof value==='object'?JSON.stringify(canonical(value)):text(value);
    function add(path,a,b){if(JSON.stringify(canonical(a))===JSON.stringify(canonical(b)))return;total++;if(rows.length<200)rows.push([path,display(a),display(b)]);}
    for(const key of ['id','name','schema_version','protocol_version','model_version','utility_unit'])add(key,left[key],right[key]);
    for(const group of ['resource','money','run'])for(const key of [...new Set([...Object.keys(left[group]||{}),...Object.keys(right[group]||{})])].sort())add(`${group}.${key}`,left[group]?.[key],right[group]?.[key]);
    const la=Object.fromEntries((left.agents||[]).map(a=>[a.id,a])),ra=Object.fromEntries((right.agents||[]).map(a=>[a.id,a]));
    for(const aid of [...new Set([...Object.keys(la),...Object.keys(ra)])].sort()){
      if(!la[aid]||!ra[aid]){add(`agents.${aid}（主体存在）`,la[aid],ra[aid]);continue;}
      for(const key of ['name','d','m','a','b','h','B','initial_quota','policy','style','sources'])add(`agents.${aid}.${key}`,la[aid][key],ra[aid][key]);
    }
    for(const key of ['sources','intake'])add(key,left[key],right[key]);
    return {rows,total};
  }
  async function listLegacy() {
    const path=$('legacy-path').value.trim();if(!path)throw new Error('请输入工作区内旧数据库的路径。');
    try{
      S.legacy=await api('/legacy/list',{path});
      replace('legacy-run',(S.legacy.runs||[]).map(r=>option(r.run_id??r.id,`#${r.run_id??r.id} · ${r.metadata?.scenario||'场景未知'} · ${r.metadata?.method||r.metadata?.mode||'策略未知'} · ${r.trade_count}笔`)));
      $('legacy-export').disabled=!(S.legacy.runs||[]).length;
      replace('legacy-result',el('div',{class:'success'},[el('strong',{text:`已只读发现 ${S.legacy.total} 条旧运行`}),el('p',{text:`源库：${S.legacy.path}。浮点值按原历史保留，逐 agent 模型费用未知。${S.legacy.truncated?'当前入口显示最近200条，可按原版本工具读取更早记录。':''}`})]));
    }catch(error){S.legacy=null;$('legacy-export').disabled=true;replace('legacy-result',validationIssues(error));}
  }
  async function exportLegacy() {
    if(!S.legacy||!$('legacy-run').value)throw new Error('请先读取并选择旧运行。');
    const response=await fetch('/api/v2/legacy/export',{method:'POST',headers:{...(bearer?{Authorization:`Bearer ${bearer}`} : {}),'Content-Type':'application/json'},credentials:'same-origin',body:JSON.stringify({path:S.legacy.path,run_ids:[Number($('legacy-run').value)]})});
    if(!response.ok){let detail;try{detail=await response.json();}catch(_){detail={error:response.statusText};}throw new Error(detail.error||'旧回放导出失败');}
    saveBlob(await response.blob(),`NegoAgent-legacy-v1-run-${$('legacy-run').value}.html`);notice('旧版只读回放已导出。源库未修改；可离线打开核对原交易和历史数值。');
  }
  async function loadDrafts() {const result=await api('/intakes');S.drafts=result.drafts||result;replace('intake-history',[option('','选择已有草稿'),...S.drafts.map(d=>option(d.intake_id,`${d.summary?.slice(0,28)||'需求草稿'} · 修订 ${d.revision} · ${d.intake_id.slice(0,8)}`,d.intake_id===S.draft?.intake_id))]);}
  async function openIntake() {await Promise.all([loadDrafts(),loadConnections()]);$('intake-dialog').showModal();if(!S.draft)await createDraft();else renderDraft();}
  async function createDraft() {S.draft=await api('/intakes',{candidate:readConfig()});await loadDrafts();renderDraft();}
  function intakePath(suffix='') {if(!S.draft)throw new Error('请先新建或选择需求草稿。');return `/intakes/${encodeURIComponent(S.draft.intake_id)}${suffix}`;}
  function renderDraft() {
    const d=S.draft;if(!d)return;
    const savedBinding=d.model_binding||d.connection_binding;
    if(savedBinding)S.intakeBindings[d.intake_id]={connection_id:savedBinding.connection_id,connection_version:savedBinding.connection_version};
    const bound=S.intakeBindings[d.intake_id];if(bound)$('intake-connection').value=bound.connection_id;
    $('intake-original-credentials').disabled=!bound;
    $('intake-binding-status').textContent=bound?`本访谈固定绑定 ${bound.connection_id} · 版本 ${bound.connection_version}。共享连接编辑不会自动换版本。`:'尚未绑定模型；可使用固定表单引导。';
    $('intake-meta').textContent=`档案 ${d.intake_id} · 修订 ${d.revision} · 来源与确认独立保存 · ${d.mapper_version||''}`;
    $('intake-summary').value=d.summary||'';$('intake-budget-meaning').value=d.budget_meaning||'unknown';$('intake-requirements').value=JSON.stringify(d.requirements||[],null,2);$('intake-candidate').value=JSON.stringify(d.candidate,null,2);$('intake-open-issues').value=JSON.stringify(d.open_issues||[],null,2);$('intake-simplifications').value=JSON.stringify(d.simplifications||[],null,2);
    replace('intake-messages',(d.messages||[]).map(m=>el('div',{class:`intake-message ${m.role==='assistant'?'model':''}`},[el('span',{class:'author',text:`${m.role==='assistant'?'访谈建议':'客户说明'} · ${m.message_id||'来源未知'}`}),el('span',{text:m.text||m.content||''})])));
    $('intake-messages').scrollTop=$('intake-messages').scrollHeight;
    replace('intake-questions',(d.questions||[]).slice(0,3).map(q=>el('li',{text:typeof q==='string'?q:q.question||q.text||JSON.stringify(q)})));
    replace('intake-sources',(d.sources||[]).map(s=>el('p',{text:`${s.source_ref} · ${s.label||s.kind||s.source_kind||'来源'}${s.filename?' · '+s.filename:''}`})));
    const issues=Array.isArray(d.diagnostics)?d.diagnostics:d.diagnostics?.issues||[];
    replace('intake-diagnostics',[...issues.map(i=>el('div',{class:'issue'},[el('strong',{text:i.code||'待处理'}),el('div',{text:i.message||JSON.stringify(i)}),el('small',{text:i.blocking?'影响本次场景生成':'可后续补充'})])),...(d.last_error?[el('div',{class:'issue',text:`模型提取未完成：${d.last_error.message||d.last_error}。已保存草稿可继续表单编辑。`})]:[])]);
    $('intake-confirmation').textContent=d.confirmation?`已确认修订 ${d.confirmation.revision??d.revision} · ${d.confirmation.confirmed_by||d.confirmation.actor||d.owner}。后续修改将使确认失效。`:'当前版本尚未确认。示例参数和模型建议仍保留假设来源。';
    for(const name of ['intake-send','intake-save','intake-confirm','intake-export','intake-calls'])$(name).disabled=false;
    $('intake-generate').disabled=!d.confirmation;
  }
  async function saveDraft() {
    const patch={summary:$('intake-summary').value,budget_meaning:$('intake-budget-meaning').value,requirements:JSON.parse($('intake-requirements').value),candidate:JSON.parse($('intake-candidate').value),open_issues:JSON.parse($('intake-open-issues').value),simplifications:JSON.parse($('intake-simplifications').value)};
    S.draft=await api(intakePath('/revise'),{patch});renderDraft();await loadDrafts();notice('需求修订已保存；请核对并确认当前版本。');
  }
  async function extractDraft() {
    const value=$('intake-input').value.trim();if(!value)throw new Error('请先填写补充说明。');
    const useModel=$('intake-use-model').checked,connection=$('intake-connection').value||S.connectionId;if(useModel&&!connection)throw new Error('请先在模型连接中心保存连接并选择访谈连接，或取消模型选项使用固定引导。');
    if(useModel&&S.intakeBindings[S.draft.intake_id]?.connection_id!==connection){const c=S.connections.find(c=>c.connection_id===connection);if(!c)throw new Error('所选连接不在当前连接中心，请刷新并重新选择。');S.intakeBindings[S.draft.intake_id]={connection_id:connection,connection_version:c.connection_version};}
    const binding=S.intakeBindings[S.draft.intake_id];
    $('intake-send').disabled=true;
    try{S.draft=await api(intakePath('/extract'),{text:value,...(useModel?binding:{})});$('intake-input').value='';renderDraft();await loadDrafts();}finally{$('intake-send').disabled=false;}
  }
  function selectIntakeConnection() {
    if(!S.draft)return;const cid=$('intake-connection').value,c=S.connections.find(c=>c.connection_id===cid);
    if(!c){delete S.intakeBindings[S.draft.intake_id];$('intake-binding-status').textContent='未选择模型连接。';return;}
    S.intakeBindings[S.draft.intake_id]={connection_id:cid,connection_version:c.connection_version};
    $('intake-binding-status').textContent=`已显式选择 ${c.name||cid} · 版本 ${c.connection_version}。仅下一次主动访谈调用使用此绑定，没有发送请求。`;
  }
  async function confirmDraft() {S.draft=await api(intakePath('/confirm'),{revision:S.draft.revision,content_hash:S.draft.content_hash});renderDraft();}
  async function generateDraft() {
    const result=await api(intakePath('/generate'),{revision:S.draft.revision,content_hash:S.draft.content_hash,request_id:id()});
    setConfig(result.config||result.scenario);S.validated=result.config||result.scenario;replace('validation-result',renderValidation(result.preview||result,S.config));$('config-create').disabled=false;$('intake-dialog').close();if(!$('scenario-dialog').open)$('scenario-dialog').showModal();notice('已从确认版本生成场景预览。核对后创建场次，再通过正常运行控制开始协商。');
  }
  function groupScenarioForm() {
    const body=$('scenario-dialog').querySelector('.dialog-body'),grid=body.querySelector('.form-grid');
    const base=el('fieldset',{class:'scenario-section'},el('legend',{text:'1 · 基础条件'})),firms=el('fieldset',{class:'scenario-section'},el('legend',{text:'2 · 企业需求与初始配额'})),strategy=el('fieldset',{class:'scenario-section'},el('legend',{text:'3 · 协商方式与模型连接'})),advanced=el('details',{class:'scenario-section'},el('summary',{text:'4 · 高级运行设置与场次调用额度'}));
    for(const section of [base,firms,strategy,advanced])body.insertBefore(section,grid);
    const basics=el('div',{class:'form-grid'}),limits=el('div',{class:'form-grid'});base.append(basics);advanced.append(limits);
    for(const field of ['config-name','config-resource-unit','config-delivery-slot','config-supply','config-pool','config-base-fee','config-money-unit','config-utility-unit'])basics.append($(field).closest('label'));
    for(const field of ['config-concurrency','config-cycle-limit','config-interval'])limits.append($(field).closest('label'));
    for(const [field,label,type] of [['max-calls','本场请求尝试上限（可空）','number'],['cost-amount','本场已知金额阈值（可空）','text'],['cost-currency','阈值币种','text']])limits.append(el('label',{},[label,el('input',{id:`config-${field}`,type,...(type==='number'?{min:0,step:1}:{})})]));
    advanced.append(el('p',{class:'small muted',text:'连接总额度与本场额度同时适用，失败尝试仍占次数。金额阈值阻止后续请求，无法保证服务商费用绝对封顶；未知、并发与在途费用须单独核对。'}));
    firms.append(body.querySelector('.section-heading'),$('config-agents'));
    const check=el('input',{id:'config-show-preferences',type:'checkbox'});check.addEventListener('change',()=>firms.classList.toggle('hide-preferences',!check.checked));firms.classList.add('hide-preferences');firms.querySelector('legend').after(el('label',{class:'small'},[check,'显示研究偏好参数 a、b、h（模型效用，非实际利润）']));
    strategy.append($('config-policy').closest('label'),body.querySelector('.connection-assignment'),$('connection-form'));
    grid.remove();
    $('connection-max-calls').closest('label').after(el('label',{},['每个主体请求上限（可空）',el('input',{id:'connection-owner-max-calls',type:'number',min:1})]));
  }
  function bind() {
    groupScenarioForm();
    $('preset-name').prepend(option('electricity','单时段电能配额 · 合成假设'));
    $('preset-name').value='electricity';$('preset-count').value='2';
    $('scenario-dialog').querySelector('fieldset').append(el('div',{id:'energy-fields',class:'form-grid'},[
      ...[['delivery_start','交付起点（带时区 ISO 时间）'],['delivery_end','交付终点（带时区 ISO 时间）'],['timezone','时区'],['quantity_quantum','数量粒度 kWh']].map(([key,label])=>el('label',{},[label,el('input',{id:`energy-${key}`})])),
      el('label',{},['补偿上限 元/kWh',el('input',{id:'energy-max-comp',inputmode:'decimal'})])
    ]));
    $('scenario-dialog').querySelector('.section-heading .small').textContent='电量模型分别填写初始产权、硬保底、软目标和上限；电量与金额均为十进制字符串，不能静默舍入。';
    const business=option('business','业务事件（默认）');$('event-kind').prepend(business);$('event-kind').value='business';
    document.querySelector('.event-filters').after(el('form',{class:'event-jump',onsubmit:event=>{event.preventDefault();action(async()=>{const seq=Number($('event-jump-seq').value),request=S.refreshId;if(!Number.isInteger(seq)||seq<initialSeq()||seq>viewSeq())throw new Error('只能定位当前游标范围内的合法事件号。');const item=REPLAY?REPLAY.events.find(e=>e.seq===seq):await api(sessionPath(`/events/${seq}`));if(!item)throw new Error('该事件不在授权记录中。');if(request===S.refreshId)await selectEvent(item);});}},[el('label',{},['事件号',el('input',{id:'event-jump-seq',type:'number',min:1,'aria-label':'按事件号定位成交或协商',placeholder:'#'})]),el('button',{type:'submit',text:'定位依据'})]));
    $('config-save').after(el('button',{id:'energy-template-json',type:'button',text:'下载电量 JSON 模板',onclick:()=>action(()=>downloadEnergyTemplate('json'))}),el('button',{id:'energy-template-csv',type:'button',text:'下载电量 CSV 模板',onclick:()=>action(()=>downloadEnergyTemplate('csv'))}));
    document.querySelector('.kpi-row').before(el('section',{id:'resource-overview',class:'resource-overview','aria-label':'资源供需概览'}));
    const center=document.querySelector('.center-column');
    center.prepend(el('div',{class:'workspace-tabs','aria-label':'资源工作台视图'},[['negotiation','当前议价'],['relations','关系概览'],['allocation','分配与结算'],['matrix','全场交易矩阵']].map(([key,label])=>el('button',{id:`view-${key}`,text:label,'aria-pressed':String(key==='negotiation'),onclick:()=>workspaceView(key)}))));
    center.append(el('section',{id:'allocation-panel',class:'panel',hidden:''},[el('div',{class:'panel-heading'},el('h2',{text:'分配与预计结算'})),el('div',{id:'allocation-results',class:'detail-body'})]),el('section',{id:'matrix-panel',class:'panel',hidden:''},[el('div',{class:'panel-heading'},el('h2',{text:'全局转手矩阵 · 按企业钻取'})),el('div',{id:'transfer-matrix',class:'detail-body'})]));
    workspaceView('negotiation');
    document.querySelector('.graph-key').append(el('span',{},[el('i',{class:'line-key compensation'}),'补偿：买方 → 卖方']));
    for(const name of ['agent-search','agent-sort','only-shortage'])$(name).addEventListener(name==='agent-search'?'input':'change',renderResourceWorkspace);
    for(const input of document.querySelectorAll('#energy-fields input'))input.addEventListener('input',invalidateConfig);
    for(const field of ['key','headers']){
      const control=el('select',{id:`connection-${field}-action`,'aria-label':field==='key'?'API Key 操作':'额外请求头操作'},[option('keep','保留当前内存值'),option('update','更新为本次输入'),option('clear','明确清除')]);
      $(`connection-${field}`).before(control);$(`connection-${field}`).addEventListener('input',()=>{control.value=$(`connection-${field}`).value.trim()?'update':'keep';});
    }
    $('connection-live').closest('p').after(el('p',{id:'connection-memory-state',class:'small precise'}),el('p',{},el('label',{},[el('input',{id:'connection-inherit',type:'checkbox'}),'保存新版本时，明确沿用同一测试目标的本进程凭据（地址、模型或鉴权变化时不可沿用）'])));
    $('connection-test').textContent='应用本次凭据并测试';
    $('connections-dialog').addEventListener('close',()=>{for(const field of ['key','headers']){$(`connection-${field}`).value='';$(`connection-${field}-action`).value='keep';}S.connectionEditorGeneration=(S.connectionEditorGeneration||0)+1;});
    $('intake-connection').closest('label').after(el('p',{id:'intake-binding-status',class:'small muted',text:'尚未绑定模型；可使用固定表单引导。'}),el('button',{id:'intake-bind-current',class:'quiet',text:'明确使用所选连接的当前版本'}));
    $('experiments-page').prepend(el('section',{class:'panel experiment-panel three-strategy'},[
      el('div',{class:'panel-heading'},el('div',{},[el('h1',{text:'最小三策略对照'}),el('p',{class:'small muted',text:'同一实例、顺序与观察窗口，比较纯规则、混合、纯模型。预览和创建不启动模型请求。完整 A6 批量研究属于后续目标。'})])),
      el('div',{class:'dialog-body',style:'max-height:none'},[
        el('div',{class:'form-grid'},[
          el('label',{},['场景来源',el('select',{id:'comparison-source'},[option('session','当前选中场次'),option('draft','当前场景编辑草稿')])]),
          el('label',{},['两种模型条件的连接',el('select',{id:'comparison-connection'},option('','未配置模型；可先跑规则'))]),
          el('label',{},['共同观察周期',el('input',{id:'comparison-cycles',type:'number',min:1,max:10000,value:10})]),
          el('label',{},['共同轮转偏移',el('input',{id:'comparison-order',type:'number',min:0,value:0})])
        ]),el('div',{class:'button-row gap-top'},[el('button',{id:'comparison-prepare',class:'primary',text:'检查并预览三种条件'}),el('button',{id:'comparison-export-plan',disabled:'',text:'导出条件清单'})]),
        el('div',{id:'comparison-controls',class:'validation-result'}),el('div',{id:'comparison-conditions',class:'comparison-conditions'}),
        el('div',{class:'button-row gap-top'},[el('button',{id:'comparison-report',disabled:'',text:'核对实际结果并生成报告'}),el('button',{id:'comparison-export-report',disabled:'',text:'导出研究报告 JSON'})]),el('div',{id:'comparison-study-result',class:'validation-result'})
      ])
    ]));
    $('reference-status').after(el('button',{id:'research-open',class:'quiet',text:'研究详情：双边参考与剩余机会'}));
    document.body.append(el('dialog',{id:'research-dialog',class:'wide-dialog'},[
      el('form',{method:'dialog',class:'dialog-header'},[el('h2',{text:'研究详情 · 全信息离线参考'}),el('button',{'aria-label':'关闭研究详情',text:'✕'})]),
      el('div',{class:'dialog-body'},[el('p',{text:'无成交、效用不降和有限偏离探针都不是纳什均衡证明。Nash 乘积是当前双边合作分配参考，不是一般网络均衡。'}),el('div',{class:'button-row'},[el('label',{},['企业一',el('select',{id:'research-first'})]),el('label',{},['企业二',el('select',{id:'research-second'})]),el('button',{id:'research-refresh',text:'计算当前游标参考'}),el('button',{id:'research-export',disabled:'',text:'导出本次参考 JSON'})]),el('div',{id:'research-result',class:'validation-result'})])
    ]));
    $('connection-copy').before(el('button',{id:'connection-credentials',disabled:'',text:'仅补填本次凭据'}));
    $('connection-save').before(el('button',{id:'connection-return',hidden:'',class:'quiet',text:'返回模型恢复'}));
    $('intake-binding-status').after(el('button',{id:'intake-original-credentials',disabled:'',class:'quiet',text:'补填本访谈原版本凭据'}));
    $('connection-test').after(el('button',{id:'connection-ledger',disabled:'',class:'quiet',text:'连接逐次费用账本'}));
    $('rebind-agents').before(el('section',{id:'rebind-original-versions'}));
    $('rebind-agents').before(el('div',{class:'connection-assignment'},[el('label',{},['已有连接',el('select',{id:'rebind-existing-connection'},option('','请选择已保存连接'))]),el('button',{id:'rebind-existing',text:'绑定所选企业，不运行'})]));
    if(!$('model-pricing'))$('model-connect').before(connectionAdvancedFields('model'));
    if(!$('rebind-pricing'))$('rebind-agents').before(connectionAdvancedFields('rebind'));
    const on=(target,fn,type='click')=>$(target).addEventListener(type,()=>action(fn));
    on('nav-negotiate',()=>{ $('negotiation-page').hidden=false;$('experiments-page').hidden=true;$('nav-negotiate').classList.add('active');$('nav-experiments').classList.remove('active');$('nav-negotiate').setAttribute('aria-current','page');$('nav-experiments').removeAttribute('aria-current');});
    on('nav-experiments',async()=>{$('negotiation-page').hidden=true;$('experiments-page').hidden=false;$('nav-experiments').classList.add('active');$('nav-negotiate').classList.remove('active');$('nav-experiments').setAttribute('aria-current','page');$('nav-negotiate').removeAttribute('aria-current');if(!REPLAY)await loadSessions();});
    on('help-button',()=>$('help-dialog').showModal());on('new-scenario',openScenario);on('session-select',()=>chooseSession($('session-select').value),'change');
    on('research-open',openResearch);on('research-refresh',loadResearch);on('research-export',()=>saveJSON(S.diagnostics,`NegoAgent-research-${S.latest.id}-${S.diagnostics.cursor_seq}.json`));
    on('comparison-prepare',prepareComparison);on('comparison-report',reportComparison);on('comparison-export-plan',()=>saveJSON(S.comparison,`NegoAgent-comparison-${S.comparison.comparison_id}.json`));on('comparison-export-report',()=>saveJSON(S.comparisonReport,'NegoAgent-three-strategy-report.json'));
    on('connections-open',openConnections);on('config-connections-open',openConnections);on('connections-refresh',loadConnections);on('connection-new',()=>editConnection());on('connection-save',saveConnectionCenter);
    for(const operation of ['copy','disable','delete','test','credentials'])on(`connection-${operation}`,()=>connectionOperation(operation));on('connection-ledger',()=>connectionLedger());
    on('connection-return',returnFromConnection);on('intake-original-credentials',()=>{const binding=S.intakeBindings[S.draft?.intake_id];if(!binding)throw new Error('本访谈尚无模型绑定。');return openConnectionVersion(binding.connection_id,binding.connection_version,'intake-dialog');});
    for(const target of ['connection-base-url','connection-model'])on(target,connectionEndpoint,'input');
    on('config-connection',()=>{invalidateConfig();updateReadiness();},'change');on('intake-connection',selectIntakeConnection,'change');on('intake-bind-current',selectIntakeConnection);
    on('replay-first',async()=>{stopReplay();await firstReplay();});on('replay-prev',async()=>{stopReplay();await moveReplay(-1);});on('replay-next',async()=>{stopReplay();await moveReplay(1);});on('replay-play',toggleReplay);
    on('graph-zoom-in',()=>{S.graphZoom=Math.min(2.4,S.graphZoom*1.2);renderGraph();});on('graph-zoom-out',()=>{S.graphZoom=Math.max(.5,S.graphZoom/1.2);renderGraph();});on('graph-reset',()=>{S.graphPositions={};S.graphZoom=1;S.graphOffset=[0,0];renderGraph();});
    on('relations-earlier',async()=>{const request=++S.refreshId,until=viewSeq(),before=S.relationPage?.next_cursor;if(before===undefined)return;const result=await getRelations(until,before);if(request!==S.refreshId)return;S.relations=result.events;S.pending=result.pending;S.relationPage=result;renderGraph();});
    for(const name of ['start','pause','step','resume','stop'])on(`run-${name}`,()=>command(name));
    on('return-live',returnLive);on('detail-clear',()=>{S.event=null;S.chain=[];S.chainId=null;renderDetail();});
    for(const name of ['agent-search','only-shortage','agent-sort'])on(name,()=>{S.agentLimit=30;renderAgents();},name==='agent-search'?'input':'change');
    on('agent-more',()=>{S.agentLimit+=30;renderAgents();});on('event-selected-only',renderEvents,'change');on('event-kind',changeEventFilter,'change');
    on('events-earlier',()=>pageEvents(-1));on('events-later',()=>pageEvents(1));on('series-earlier',()=>pageSeries(-1));on('series-later',()=>pageSeries(1));
    on('granularity',async()=>{const request=++S.refreshId;S.granularity=$('granularity').value;S.seriesLive=S.cursor===null;await refreshSeries({until:viewSeq()});if(request!==S.refreshId)return;renderCharts();},'change');
    on('preset-load',loadPreset);on('config-validate',validateConfig);on('config-create',createSession);
    for(const target of Object.values(configFields))$(target).addEventListener('input',invalidateConfig);
    on('config-policy',()=>{invalidateConfig();$('connection-form').hidden=!['model','hybrid'].includes($('config-policy').value);updateReadiness();},'change');
    on('agent-add',()=>{readConfig();let n=S.config.agents.length+1;while(S.config.agents.some(a=>a.id===`F${n}`))n++;S.config.agents.push({id:`F${n}`,name:`企业 ${n}`,...(isEnergy(S.config)?{initial_energy:'0.0',hard_min_energy:'0.0',target_energy:'10.0',max_energy:'20.0',budget_cny:'100.00',value_before_target_per_kwh:'8.00',value_after_target_per_kwh:'3.00',shortfall_penalty_per_kwh:'2.00'}:{d:20,m:10,initial_quota:0,a:'8.00',b:'3.00',h:'2.00',B:'100.00'}),policy:{kind:'rule_concession'}});renderConfigAgents();invalidateConfig();});
    on('config-to-json',()=>{$('config-json').value=JSON.stringify(readConfig(),null,2);});on('config-from-json',()=>{setConfig(JSON.parse($('config-json').value));S.source=null;});on('config-save',()=>saveJSON(readConfig(),'NegoAgent-scenario.json'));
    $('scenario-file').addEventListener('change',event=>action(()=>importFile(event.target.files[0])));on('model-connect',saveConnection);
    on('preview-open',openPreview);on('preview-evaluate',evaluatePreview);
    for(const format of ['json','csv','html'])on(`export-${format}`,()=>downloadExport(format));
    on('calls-open',()=>loadCalls('negotiation'));on('calls-owner',()=>loadCalls(S.callsOwnerKind,false,$('calls-owner').value),'change');on('calls-more',()=>loadCalls(S.callsOwnerKind,true,S.callsOwner));on('compare-run',compareSessions);
    on('legacy-list',listLegacy);on('legacy-export',exportLegacy);
    on('model-rebind-open',openRebind);on('rebind-save',rebindModels);on('rebind-existing',bindExistingModels);
    on('intake-open',openIntake);on('intake-new',createDraft);on('intake-history',async()=>{const chosen=$('intake-history').value;if(chosen){S.draft=await api(`/intakes/${encodeURIComponent(chosen)}`);renderDraft();}},'change');
    on('intake-save',saveDraft);on('intake-send',extractDraft);on('intake-confirm',confirmDraft);on('intake-generate',generateDraft);on('intake-export',()=>saveJSON(S.draft,`NegoAgent-intake-${S.draft.intake_id}.json`));on('intake-calls',()=>loadCalls('intake'));
    $('intake-dialog').addEventListener('input',event=>{if(['intake-summary','intake-budget-meaning','intake-requirements','intake-candidate','intake-open-issues','intake-simplifications'].includes(event.target.id)){ $('intake-generate').disabled=true;$('intake-confirm').disabled=true;$('intake-confirmation').textContent='存在未保存修改。请先保存修订，再确认当前版本。';}});
    window.addEventListener('online',()=>{if(!REPLAY)action(poll);});
  }
  async function init() {
    bind();
    if(REPLAY){connected(true);await loadSessions();await chooseSession(REPLAY.session.id);$('nav-experiments').disabled=true;notice('离线回放：读取导出时已授权、已提交的记录；不会请求模型或修改账本。');return;}
    try{await loadSessions();connected(true);if(S.sessions.length)await chooseSession(S.sessions[0].id);else{await loadPreset();$('scenario-dialog').showModal();}if(S.session?.authorization?.role!=='agent')await loadConnections();}catch(error){connected(false);report(error);}
    setInterval(poll,350);
  }
  window.NegoWorkbench={refresh:poll,getState:()=>({view_version:'cursor_view_v1.1',session_id:S.latest?.id,selected:[...S.selected],cursor:S.cursor,event_seq:S.event?.seq,initial_seq:initialSeq(),latest_cycle:S.latest?.state?.cycle,committed_state_version:snapVersion(S.latest),scanned_seq:S.scannedSeq,loaded_events:S.events.length,loaded_chain:S.chain.length,chain_until:S.chainUntil,loaded_relations:S.relations.length,loaded_points:Object.fromEntries(Object.entries(S.series).map(([a,v])=>[a,v.points?.length||0]))})};
  init();
})();
