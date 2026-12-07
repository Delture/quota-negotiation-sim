/* Execute real frontend pagination functions with bounded, explicit fixtures.
 * No browser, network, dependency package or product-code copy is used.
 */
'use strict';
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const assert=require('node:assert/strict'),crypto=require('node:crypto');
const workspace=fs.realpathSync(process.env.NEGO_WORKSPACE||path.resolve(__dirname,'..'));
const args=process.argv.slice(2),arg=k=>{const i=args.indexOf(k);return i<0?null:args[i+1];};
const sourcePath=path.resolve(arg('--source')||path.join(__dirname,'../web/v2.js'));
if(!arg('--output'))throw Error('--output required');
const output=path.resolve(arg('--output'));
let ancestor=output;
while(!fs.existsSync(ancestor))ancestor=path.dirname(ancestor);
const actual=path.resolve(fs.realpathSync(ancestor),path.relative(ancestor,output));
const relative=path.relative(workspace,actual);
assert(relative!=='..'&&!relative.startsWith('..'+path.sep)&&!path.isAbsolute(relative));
assert(!fs.existsSync(output),'use a new output path');
const source=fs.readFileSync(sourcePath,'utf8'),sha=s=>crypto.createHash('sha256').update(s).digest('hex');
const names=['eventTypeFilter','applyEventPage','getEvents','catchUpEvents','pageEvents','changeEventFilter','renderEvents'];
const declarations=[...source.matchAll(/^  (?:async )?function (\w+)\(/gm)];
const functions=names.map(name=>{const i=declarations.findIndex(m=>m[1]===name);assert(i>=0,name);return{name,source:source.slice(declarations[i].index,declarations[i+1]?.index??source.length).trim()};});
const nodes={};
const getNode=id=>nodes[id]??=(id==='event-kind'?{value:'trade'}:{checked:false});
const context=vm.createContext({URLSearchParams,REPLAY:null,S:{},$:getNode,
  viewSeq:()=>5000,latestSeq:()=>5000,initialSeq:()=>1,sessionPath:s=>'/sessions/fixture'+s,
  ownEvents:()=>[],el:()=>({}),replace:()=>{},renderGraph:()=>{},updateControls:()=>{}});
vm.runInContext(functions.map(f=>f.source).join('\n'),context,{filename:sourcePath,timeout:1000});
const report={source:sourcePath,source_sha256:sha(source),method:'exact frontend functions in Node vm; API metadata fixtures and offline history, no desktop claims',checks:[]};
async function check(name,fn){try{await fn();report.checks.push({name,passed:true});}catch(e){report.checks.push({name,passed:false,error:String(e.stack||e)});}}
function reset(){context.S={selected:[],events:[],eventPage:null,refreshId:1,eventLive:true};context.REPLAY=null;nodes['event-kind']={value:'trade'};}
(async()=>{
  await check('offline sparse tail covers scan end and disables later without hiding earlier',async()=>{
    reset();context.REPLAY={events:Array.from({length:400},(_,i)=>({seq:(i+1)*10,type:'trade'}))};
    context.applyEventPage(await context.getEvents({tail:true,until:5000,eventType:'trade'}));context.renderEvents();
    assert.equal(context.S.events.length,200);assert.equal(context.S.eventPage.from,2009);assert.equal(context.S.eventPage.to,5000);
    assert.equal(nodes['events-earlier'].disabled,false);assert.equal(nodes['events-later'].disabled,true);
    await context.pageEvents(-1);assert.equal(context.S.events[0].seq,10);assert.equal(context.S.events.at(-1).seq,2000);
    assert.equal(context.S.eventPage.from,0);assert.equal(nodes['events-earlier'].disabled,true);assert.equal(nodes['events-later'].disabled,false);
    await context.pageEvents(1);assert.equal(context.S.events[0].seq,2010);assert.equal(context.S.events.at(-1).seq,4000);assert.equal(nodes['events-later'].disabled,true);
  });
  await check('zero-match offline filter retains full scan boundaries',async()=>{
    reset();context.REPLAY={events:[{seq:1,type:'initial'},{seq:5000,type:'cycle_end'}]};
    context.applyEventPage(await context.getEvents({tail:true,eventType:'trade'}));context.renderEvents();
    assert.equal(context.S.events.length,0);assert.equal(context.S.eventPage.from,0);assert.equal(context.S.eventPage.to,5000);
    assert.equal(nodes['events-earlier'].disabled,true);assert.equal(nodes['events-later'].disabled,true);
  });
  await check('authorization-hidden page retains older and newer navigation using raw scan bounds',async()=>{
    reset();context.applyEventPage({events:[],scanned_from:2000,scanned_to:4000,next_cursor:4000});context.renderEvents();
    assert.equal(nodes['events-earlier'].disabled,false);assert.equal(nodes['events-later'].disabled,false);
    let requested;context.api=async url=>{requested=new URL('http://fixture'+url);return{events:[],scanned_from:0,scanned_to:2000,next_cursor:2000};};
    await context.pageEvents(-1);assert.equal(requested.searchParams.get('until_seq'),'2000');assert.equal(requested.searchParams.get('event_type'),'trade');
    assert.equal(nodes['events-earlier'].disabled,true);assert.equal(nodes['events-later'].disabled,false);
    context.api=async url=>{requested=new URL('http://fixture'+url);return{events:[],scanned_from:2000,scanned_to:5000,next_cursor:5000};};
    await context.pageEvents(1);assert.equal(requested.searchParams.get('after_seq'),'2000');assert.equal(nodes['events-later'].disabled,true);
  });
  await check('late page response after another selection does not overwrite events or bounds',async()=>{
    reset();context.applyEventPage({events:[],scanned_from:2000,scanned_to:4000});
    let resolve;context.api=()=>new Promise(yes=>resolve=yes);const pending=context.pageEvents(-1);context.S.refreshId++;
    context.applyEventPage({events:[{seq:99}],scanned_from:80,scanned_to:100});
    resolve({events:[{seq:1}],scanned_from:0,scanned_to:2000});await pending;
    assert.equal(context.S.events[0].seq,99);assert.equal(context.S.eventPage.from,80);
  });
  await check('filter change records scan end even if newest matching event is old',async()=>{
    reset();context.S.session={id:'fixture'};let requested;
    context.api=async url=>{requested=new URL('http://fixture'+url);return{events:[{seq:100,type:'trade'}],scanned_from:0,scanned_to:5000,next_cursor:5000};};
    await context.changeEventFilter();assert.equal(requested.searchParams.get('tail'),'200');assert.equal(context.S.scannedSeq,5000);
    assert.equal(nodes['events-later'].disabled,true);assert.equal(nodes['events-earlier'].disabled,true);
  });
  await check('live trade catch-up advances across zero new matches without re-request loop',async()=>{
    reset();context.applyEventPage({events:[{seq:100,type:'trade'}],scanned_from:0,scanned_to:4000});let calls=0;
    context.api=async()=>{calls++;return{events:[],scanned_from:4000,scanned_to:5000,next_cursor:5000};};
    const page=await context.catchUpEvents(4000,5000,context.S.refreshId);context.applyEventPage(page);context.renderEvents();
    assert.equal(calls,1);assert.equal(context.S.events[0].seq,100);assert.equal(context.S.eventPage.to,5000);assert.equal(nodes['events-later'].disabled,true);
  });
  await check('catch-up trimming keeps an older navigation boundary and at most 200 events',async()=>{
    reset();context.applyEventPage({events:Array.from({length:200},(_,i)=>({seq:i+1})),scanned_from:0,scanned_to:200});
    context.api=async()=>({events:[{seq:201}],scanned_from:200,scanned_to:5000,next_cursor:5000});
    context.applyEventPage(await context.catchUpEvents(200,5000,context.S.refreshId));context.renderEvents();
    assert.equal(context.S.events.length,200);assert.equal(context.S.events[0].seq,2);assert.equal(context.S.eventPage.from,1);assert.equal(nodes['events-earlier'].disabled,false);
  });
  await check('pagination API requests retain event type and do not filter negotiation evidence accidentally',async()=>{
    reset();let requested;context.api=async url=>{requested=new URL('http://fixture'+url);return{events:[]};};
    await context.getEvents({negotiation:'N123',until:99,limit:100});
    assert.equal(requested.searchParams.get('negotiation_id'),'N123');assert.equal(requested.searchParams.has('event_type'),false);
    assert.equal(requested.searchParams.get('until_seq'),'99');
  });
  report.passed=report.checks.every(c=>c.passed);report.functions=functions.map(f=>({name:f.name,sha256:sha(f.source)}));
  fs.mkdirSync(path.dirname(output),{recursive:true});fs.writeFileSync(output,JSON.stringify(report,null,2)+'\n',{flag:'wx'});
  console.log(JSON.stringify({passed:report.passed,checks:report.checks.length,failed:report.checks.filter(c=>!c.passed).map(c=>c.name),output}));process.exitCode=report.passed?0:1;
})().catch(error=>{console.error(error);process.exitCode=1;});
