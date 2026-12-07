/* Execute exact frontend functions without a browser or product-code copies.
 * Standard-library only. Writes one explicitly chosen, workspace-confined report.
 * This is a contract probe; it does not claim desktop/UI acceptance.
 */
'use strict';
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const crypto = require('node:crypto');
const assert = require('node:assert/strict');
const workspace = fs.realpathSync(process.env.NEGO_WORKSPACE || path.resolve(__dirname, '..'));
const args = process.argv.slice(2);
const cacheOnly=args.includes('--evidence-cache-only');
const option = key => {const i=args.indexOf(key);return i<0?null:args[i+1];};
const sourcePath = path.resolve(option('--source') || path.join(__dirname, '../web/v2.js'));
const outputArg = option('--output');
if (!outputArg) throw Error('--output <workspace report.json> is required');
const output = path.resolve(outputArg);
function contained(target) {
  let ancestor=target,tail=[];
  while(!fs.existsSync(ancestor)){tail.unshift(path.basename(ancestor));ancestor=path.dirname(ancestor);}
  const actual=path.resolve(fs.realpathSync(ancestor),...tail),relative=path.relative(workspace,actual);
  assert(relative!== '..'&&!relative.startsWith('..'+path.sep)&&!path.isAbsolute(relative),'outside workspace');
  return actual;
}
contained(output);
if(fs.existsSync(output))throw Error('Use a new report path');
const source=fs.readFileSync(sourcePath,'utf8');
const sha=value=>crypto.createHash('sha256').update(value).digest('hex');
const names=cacheOnly?['renderDecisionEvidence','chooseSession']:['timestampMicros','offlineCallsAt','offlinePoints','offlineSnapshot','agents','isEnergy','seqOf','comparisonCompatible','comparisonShortage','quantity','renderDecisionEvidence','chooseSession'];
const declarations=[...source.matchAll(/^  (?:async )?function (\w+)\(/gm)];
const extracted=names.map(name=>{
  const index=declarations.findIndex(item=>item[1]===name);
  assert(index>=0,'Missing product function '+name);
  return {name,source:source.slice(declarations[index].index,declarations[index+1]?.index??source.length).trim()};
});
const context=vm.createContext({structuredClone,S:{},REPLAY:null});
vm.runInContext(extracted.map(item=>item.source).join('\n'),context,{filename:sourcePath,timeout:1000});
const report={method:'Node vm executes exact extracted product functions; no DOM or desktop claims',
  source:sourcePath,source_sha256:sha(source),functions:extracted.map(item=>({name:item.name,sha256:sha(item.source)})),checks:[]};
function check(name,fn){try{fn();report.checks.push({name,passed:true});}catch(error){report.checks.push({name,passed:false,error:String(error.stack||error)});}}
const stamp=n=>'2026-12-06T04:00:00.'+String(n).padStart(6,'0')+'Z';
const raw={call_attempt_id:'fixture',started_at:stamp(1),ended_at:stamp(10),result:'success',status:'finished',
  actual_output:'response received',input_tokens:8,output_tokens:6,total_tokens:14,http_status:200,
  cost_status:'confirmed',amount:'3.00',currency:'CNY',cost_source:'FUTURE_INVOICE_SOURCE',pricing_version:'invoice-v3',
  cost_reason:null,cost_updated_at:stamp(30),cost_version:3,
  cost_history:[{known_at:stamp(11),cost_version:1,cost_status:'unknown',amount:null,currency:null,cost_source:null,pricing_version:null,cost_reason:'missing_price'},
    {known_at:stamp(20),cost_version:2,cost_status:'estimated',amount:'1.00',currency:'CNY',cost_source:'estimate-v2',pricing_version:'p2',cost_reason:null}]};
const at=t=>context.offlineCallsAt([raw],t)[0];
if(!cacheOnly){
check('microseconds and explicit offsets preserve total order',()=>{
  assert(context.timestampMicros(stamp(30))>context.timestampMicros(stamp(29)));
  assert.equal(context.timestampMicros(stamp(20)),context.timestampMicros('2026-12-06T12:00:00.000020+08:00'));
  assert.equal(context.timestampMicros(stamp(20)),context.timestampMicros('2026-12-05T23:00:00.000020-05:00'));
  for(const input of [null,42,'2026-12-06T04:00:00','invalid'])assert.equal(context.timestampMicros(input),null);
});
check('pending response hides output tokens and invoice',()=>{
  const item=at(stamp(9));assert.equal(item.result,'requesting');assert.equal(item.actual_output,null);
  assert.equal(item.total_tokens,null);assert.equal(item.amount,null);assert.equal(item.cost_source,null);
  assert(!JSON.stringify(item).includes('FUTURE_INVOICE_SOURCE'));assert.equal(item.cost_history,undefined);
});
check('completed but cost not yet known remains unknown',()=>{
  const item=at(stamp(10));assert.equal(item.result,'success');assert.equal(item.cost_status,'unknown');
  assert.equal(item.cost_reason,'cost_not_known_at_cursor');assert.equal(item.amount,null);
});
check('unknown to estimated to confirmed honors exact knowledge time',()=>{
  assert.equal(at(stamp(11)).cost_status,'unknown');assert.equal(at(stamp(19)).cost_status,'unknown');
  assert.equal(at(stamp(20)).amount,'1.00');assert.equal(at(stamp(20)).cost_status,'estimated');
  assert.equal(at(stamp(29)).amount,'1.00');assert.equal(at(stamp(30)).amount,'3.00');
  assert.equal(at(stamp(30)).cost_status,'confirmed');
});
check('same-millisecond earlier cursor never contains future invoice source',()=>{
  const item=at(stamp(29));assert(!JSON.stringify(item).includes('FUTURE_INVOICE_SOURCE'));
  assert.equal(item.pricing_version,'p2');assert.equal(item.cost_updated_at,stamp(20));
  assert((item.cost_history||[]).every(v=>context.timestampMicros(v.known_at)<=context.timestampMicros(stamp(29))));
});
check('offset cursor selects same knowledge version',()=>{
  assert.equal(at('2026-12-06T12:00:00.000020+08:00').cost_status,'estimated');
  assert.equal(at('2026-12-05T23:00:00.000030-05:00').cost_status,'confirmed');
});
check('unversioned legacy fees are unknown and future calls absent',()=>{
  const legacy={...raw};delete legacy.cost_updated_at;delete legacy.cost_history;delete legacy.cost_version;
  const item=context.offlineCallsAt([legacy],stamp(99))[0];assert.equal(item.cost_status,'unknown');
  assert.equal(item.amount,null);assert.equal(item.cost_source,null);assert.equal(context.offlineCallsAt([raw],stamp(0)).length,0);
  assert.equal(context.offlineCallsAt([raw],'invalid').length,0);
});
const config={model_version:'electricity_single_slot_v1',utility_unit:'CNY',
  resource:{id:'electricity',unit:'kWh',quantity_quantum:'0.1',delivery_slot:'same-label',delivery_start:'2026-12-06T12:00:00+08:00',delivery_end:'2026-12-06T13:00:00+08:00',timezone:'Asia/Shanghai'},
  money:{unit:'CNY',currency:'CNY',budget_basis:'net_bill'},agents:[{id:'A',policy:{kind:'rule_concession'}}]};
const session={config,metrics:{metrics_version:'electricity_metrics_v1',summary:{shortage:20,shortage_kwh:'2.0'},agents:{}},state:{cycle:0,state_version:0,accounts:{A:{quota:100}},offers:{}}};
check('superseded offline quote is removed at its own event boundary',()=>{
  context.REPLAY={session,series:[],events:[{seq:1,type:'initial',cycle:0,state_version:0,payload:{}},
    {seq:2,type:'offer',offer_id:'O1',cycle:1,state_version:1,payload:{from_id:'A',to_id:'B'}},
    {seq:3,type:'superseded',offer_id:'O1',cycle:2,state_version:2,payload:{}},
    {seq:4,type:'offer',offer_id:'O2',cycle:2,state_version:2,payload:{from_id:'A',to_id:'B'}}]};
  assert(context.offlineSnapshot(2).state.offers.O1);assert.equal(context.offlineSnapshot(3).state.offers.O1,undefined);
  assert.equal(context.offlineSnapshot(3).state.offers.O2,undefined);assert(context.offlineSnapshot(4).state.offers.O2);
});
check('counter and future bindings respect offline boundary',()=>{
  context.REPLAY={session,series:[],events:[{seq:1,type:'offer',offer_id:'O1',cycle:1,payload:{}},
    {seq:2,type:'counter',offer_id:'O2',cycle:2,payload:{parent_offer_id:'O1'}},
    {seq:3,type:'connection_rebound',actor_id:'A',payload:{model:'future-model',connection_version:9,mixed_configuration:true}}]};
  const item=context.offlineSnapshot(2);assert.equal(item.state.offers.O1,undefined);assert(item.state.offers.O2);
  assert.equal(item.model_bindings.A.model,undefined);assert.equal(item.mixed_configuration,false);
});
check('comparison checks actual resource window and metric contract',()=>{
  assert(context.comparisonCompatible(session,structuredClone(session)));
  for(const key of ['delivery_start','delivery_end','timezone','quantity_quantum','unit']){
    const other=structuredClone(session);other.config.resource[key]+='different';assert.equal(context.comparisonCompatible(session,other),false,key);
  }
  for(const [section,key] of [['metrics','metrics_version'],['config','model_version']]){
    const other=structuredClone(session);other[section][key]+='different';assert.equal(context.comparisonCompatible(session,other),false,key);
  }
  const other=structuredClone(session);other.config.money.budget_basis='cash';assert.equal(context.comparisonCompatible(session,other),false);
});
check('energy shortage and quantities use kWh; legacy keeps old amount',()=>{
  assert.equal(context.comparisonShortage(session),'2.0');assert.equal(context.quantity(125,config),'12.5');
  const legacy=structuredClone(session);legacy.config.model_version='quota_v2';assert.equal(context.comparisonShortage(legacy),20);
  assert.equal(context.quantity(125,legacy.config),'125');const missing=structuredClone(session);delete missing.metrics.summary.shortage_kwh;
  assert.equal(context.comparisonShortage(missing),undefined);
});
}
// Minimal host DOM records actual product-rendered text and handlers. It does
// not duplicate the product cache logic or perform browser rendering.
context.el=(tag,attrs={},children=[])=>({tag,attrs,children:[children].flat(),append(...items){this.children.push(...items);}});
context.text=value=>String(value??'unknown');context.action=fn=>fn();
context.sessionPath=suffix=>'/sessions/'+context.S.session.id+suffix;
context.viewSeq=()=>context.S.event.seq;context.REPLAY=null;
context.stopReplay=()=>{};
let renderCount=0;context.renderDetail=()=>renderCount++;
const flatten=node=>[node.attrs?.text||'',...(node.children||[]).map(item=>typeof item==='object'?flatten(item):String(item))].join(' ');
const button=node=>node.children.find(item=>item?.tag==='button');
const cached={session_id:'scene-A',event_seq:19,decisions:[{actor_id:'ORIGINAL_SCENE_A_ACTOR',event_seq:18,status:'verified',observed_state_version:4}]};
const state=()=>({session:{id:'scene-A'},event:{seq:19},refreshId:7,decisionEvidence:structuredClone(cached)});
check('same event cache is reusable only within its own session',()=>{
  context.S=state();let node=context.renderDecisionEvidence({seq:19});assert(!button(node));assert(flatten(node).includes('ORIGINAL_SCENE_A_ACTOR'));
  context.S.session={id:'scene-B'};node=context.renderDecisionEvidence({seq:19});assert(button(node));assert(!flatten(node).includes('ORIGINAL_SCENE_A_ACTOR'));
  context.S.session={id:'scene-A'};node=context.renderDecisionEvidence({seq:20});assert(button(node));
});
async function asyncCheck(name,fn){try{await fn();report.checks.push({name,passed:true});}catch(error){report.checks.push({name,passed:false,error:String(error.stack||error)});}}
(async()=>{
  await asyncCheck('chooseSession clears evidence immediately before awaiting new snapshot',async()=>{
    context.S=state();let reject;context.api=()=>new Promise((_,no)=>{reject=no;});
    const pending=context.chooseSession('scene-B');assert.equal(context.S.decisionEvidence,null);
    reject(new Error('fixture abort before remaining session load'));await assert.rejects(pending,/fixture abort/);
  });
  for(const guard of ['session','generation','event'])await asyncCheck('late evidence response rejected after '+guard+' changes',async()=>{
    context.S=state();context.S.decisionEvidence=null;let resolve;context.api=()=>new Promise(yes=>{resolve=yes;});renderCount=0;
    const pending=button(context.renderDecisionEvidence({seq:19})).attrs.onclick();
    if(guard==='session')context.S.session={id:'scene-B'};
    if(guard==='generation')context.S.refreshId++;
    if(guard==='event')context.S.event={seq:20};
    resolve(structuredClone(cached));await pending;
    assert.equal(context.S.decisionEvidence,null);assert.equal(renderCount,0);
  });
  await asyncCheck('current evidence response binds to captured session identity',async()=>{
    context.S=state();context.S.decisionEvidence=null;context.api=async()=>({...cached,session_id:'untrusted-other-scene'});renderCount=0;
    await button(context.renderDecisionEvidence({seq:19})).attrs.onclick();
    assert.equal(context.S.decisionEvidence.session_id,'scene-A');assert.equal(renderCount,1);
    assert(flatten(context.renderDecisionEvidence({seq:19})).includes('ORIGINAL_SCENE_A_ACTOR'));
  });
  report.passed=report.checks.every(item=>item.passed);
  fs.mkdirSync(path.dirname(contained(output)),{recursive:true});
  fs.writeFileSync(output,JSON.stringify(report,null,2)+'\n',{encoding:'utf8',flag:'wx'});
  console.log(JSON.stringify({passed:report.passed,checks:report.checks.length,failed:report.checks.filter(item=>!item.passed).map(item=>item.name),report:output}));
  process.exitCode=report.passed?0:1;
})().catch(error=>{console.error(error);process.exitCode=1;});
