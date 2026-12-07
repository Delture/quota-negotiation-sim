'use strict';
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm'),crypto=require('node:crypto'),assert=require('node:assert/strict');
const root=fs.realpathSync(path.resolve(__dirname,'../..')),args=process.argv.slice(2);
const arg=k=>{const i=args.indexOf(k);return i<0?null:args[i+1];};
if(!arg('--fixture')||!arg('--output'))throw Error('--fixture and --output required');
const sourcePath=path.resolve(arg('--source')||path.join(__dirname,'../web/v2.js')),fixturePath=path.resolve(arg('--fixture')),output=path.resolve(arg('--output'));
let parent=output;while(!fs.existsSync(parent))parent=path.dirname(parent);
const actual=path.resolve(fs.realpathSync(parent),path.relative(parent,output)),relative=path.relative(root,actual);
assert(relative!=='..'&&!relative.startsWith('..'+path.sep)&&!path.isAbsolute(relative));assert(!fs.existsSync(output));
const source=fs.readFileSync(sourcePath,'utf8'),raw=fs.readFileSync(fixturePath,'utf8'),fixture=JSON.parse(raw),sha=s=>crypto.createHash('sha256').update(s).digest('hex');
const names=['agents','offlinePoints','seqOf','offlineSnapshot','timestampMicros','offlineCallsAt','replayAtCursor'];
const decl=[...source.matchAll(/^  (?:async )?function (\w+)\(/gm)];
const pieces=names.map(name=>{const i=decl.findIndex(m=>m[1]===name);assert(i>=0,name);return source.slice(decl[i].index,decl[i+1]?.index??source.length).trim();});
let cursor=fixture.read_range.to_seq;
const ctx=vm.createContext({structuredClone,REPLAY:structuredClone(fixture),S:{},viewSeq:()=>cursor,initialSeq:()=>fixture.initial_seq});
vm.runInContext(pieces.join('\n'),ctx,{filename:sourcePath,timeout:1000});
const plain=v=>JSON.parse(JSON.stringify(v));
const report={method:'Exact offline product functions with real authorized desktop export; no new desktop or network',source:sourcePath,source_sha256:sha(source),fixture:fixturePath,fixture_sha256:sha(raw),checks:[]};
function check(name,fn){try{fn();report.checks.push({name,passed:true});}catch(error){report.checks.push({name,passed:false,error:String(error.stack||error)});}}
check('enterprise same cursor preserves state metrics events and absent observer fields',()=>{
  const result=plain(ctx.replayAtCursor());assert.equal(result.session.authorization.role,'agent');
  assert(!('reference'in result));assert(!('diagnostics'in result));assert(!('reference_cursor_seq'in result));
  assert.deepEqual(result.session.state,fixture.session.state);assert.deepEqual(result.session.metrics,fixture.session.metrics);assert.deepEqual(result.events,fixture.events);
  assert(result.series.every(p=>p.agent_id==='A'));assert.equal(result.read_range.to_seq,cursor);
});
check('enterprise projection drops accidentally embedded observer-only optional fields',()=>{
  ctx.REPLAY={...structuredClone(fixture),reference:{private:'CANARY'},reference_cursor_seq:cursor,diagnostics:[{cursor_seq:1,private:'CANARY'}]};
  const result=plain(ctx.replayAtCursor());assert(!('reference'in result));assert(!('diagnostics'in result));assert(!('reference_cursor_seq'in result));
  assert.deepEqual(result.session.state,fixture.session.state);ctx.REPLAY=structuredClone(fixture);
});
check('earlier enterprise cursor never reintroduces future trades or observer fields',()=>{
  cursor=fixture.initial_seq;const result=plain(ctx.replayAtCursor());assert.equal(result.session.state.trade_count,0);
  assert(result.events.every(e=>e.seq<=cursor&&e.type!=='trade'));assert(!('reference'in result));assert(!('diagnostics'in result));
  assert.equal(result.session.metrics.agents.A.energy_kwh,'10.0');assert(result.snapshots.every(p=>p.seq<=cursor));cursor=fixture.read_range.to_seq;
});
check('exact saved initial boundary retains authoritative business metrics and projected state',()=>{
  ctx.REPLAY=structuredClone(fixture);cursor=fixture.initial_seq;const result=plain(ctx.replayAtCursor());
  const original=fixture.snapshots.find(p=>Number(p.event_seq??p.seq)===cursor);
  assert(original);assert.deepEqual(result.session.metrics,original.metrics);assert.deepEqual(result.session.state,original.state);
  assert.deepEqual(Object.keys(result.session.state.accounts.B),['quota']);cursor=fixture.read_range.to_seq;
});
check('observer optional diagnostics remain filtered without manufacturing absent field',()=>{
  const observer=structuredClone(fixture);observer.session.authorization={role:'observer'};observer.diagnostics=[{cursor_seq:cursor,check:'current'},{cursor_seq:cursor+1,check:'future'}];
  observer.reference={welfare:'known'};observer.reference_cursor_seq=cursor;
  ctx.REPLAY=observer;let result=plain(ctx.replayAtCursor());assert.deepEqual(result.diagnostics,[{cursor_seq:cursor,check:'current'}]);assert.deepEqual(result.reference,{welfare:'known'});
  delete observer.diagnostics;ctx.REPLAY=observer;result=plain(ctx.replayAtCursor());assert(!('diagnostics'in result));
});
report.passed=report.checks.every(c=>c.passed);fs.mkdirSync(path.dirname(output),{recursive:true});fs.writeFileSync(output,JSON.stringify(report,null,2)+'\n',{flag:'wx'});
console.log(JSON.stringify({passed:report.passed,checks:report.checks.length,failed:report.checks.filter(c=>!c.passed).map(c=>c.name),output}));process.exitCode=report.passed?0:1;
