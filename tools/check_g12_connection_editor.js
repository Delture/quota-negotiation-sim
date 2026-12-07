/* Exercise exact connection editor/save functions with a minimal DOM surface.
 * No browser/desktop or network. Only the explicit workspace report is written.
 */
'use strict';
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const assert=require('node:assert/strict'),crypto=require('node:crypto');
const workspace=fs.realpathSync(process.env.NEGO_WORKSPACE||path.resolve(__dirname,'..'));
const sourcePath=path.resolve(__dirname,'../web/v2.js');
const args=process.argv.slice(2),index=args.indexOf('--output');
if(index<0||!args[index+1])throw Error('--output is required');
const output=path.resolve(args[index+1]);
let ancestor=output,tail=[];
while(!fs.existsSync(ancestor)){tail.unshift(path.basename(ancestor));ancestor=path.dirname(ancestor);}
const relative=path.relative(workspace,path.resolve(fs.realpathSync(ancestor),...tail));
assert(relative!=='..'&&!relative.startsWith('..'+path.sep)&&!path.isAbsolute(relative),'outside workspace');
assert(!fs.existsSync(output),'Use a new output path');
const source=fs.readFileSync(sourcePath,'utf8'),sha=value=>crypto.createHash('sha256').update(value).digest('hex');
const declarations=[...source.matchAll(/^  (?:async )?function (\w+)\(/gm)];
const extracted=['editConnection','saveConnectionCenter'].map(name=>{
  const i=declarations.findIndex(item=>item[1]===name);assert(i>=0,'Missing '+name);
  return {name,source:source.slice(declarations[i].index,declarations[i+1]?.index??source.length).trim()};
});
const report={method:'Node vm executes exact product editConnection/saveConnectionCenter with controlled DOM and API responses; not desktop acceptance',
  source:sourcePath,source_sha256:sha(source),functions:extracted.map(item=>({name:item.name,sha256:sha(item.source)})),checks:[]};
const connection=version=>({connection_id:'public-fixture',connection_version:version,name:'test',model:'fixture',base_url:'http://127.0.0.1:1/v1',live_enabled:true,status:'ready'});
function harness(head=connection(1)){
  const nodes=new Map(),node=id=>{if(!nodes.has(id))nodes.set(id,{id,value:'',checked:false,disabled:false,textContent:''});return nodes.get(id);};
  const inputIds=['connection-name','connection-key','connection-key-action','connection-headers','connection-headers-action','connection-live','connection-inherit','connection-model'];
  for(const id of inputIds)node(id);
  let refreshed=connection(2),failRefresh=false,requests=0;
  const context=vm.createContext({S:{connections:[head]},$:node,CONNECTION_LABEL:{ready:'ready'},
    document:{querySelectorAll:()=>inputIds.map(node)},connectionSettings:()=>({name:node('connection-name').value}),
    connectionCredentialActions:()=>({live_enabled:true,api_key:{action:'keep'},extra_headers:{action:'keep'}}),
    el:(tag,attrs)=>({tag,...attrs}),replace:(id,value)=>node(id).content=value,
    connectionEndpoint:()=>{},renderCredentialState:()=>{},renderConnectionList:()=>{},invalidateConfig:()=>{},
    validationIssues:error=>({error:error.message}),notice:()=>{},
    api:async()=>{requests++;return refreshed;},
    loadConnections:async()=>{if(failRefresh)throw Error('injected list failure');context.S.connections=[refreshed];}
  });
  vm.runInContext(extracted.map(item=>item.source).join('\n'),context,{filename:sourcePath,timeout:1000});
  return {context,node,set failRefresh(value){failRefresh=value;},get requests(){return requests;}};
}
async function check(name,fn){try{await fn();report.checks.push({name,passed:true});}catch(error){report.checks.push({name,passed:false,error:String(error.stack||error)});}}
(async()=>{
  await check('newer saved result stays editable before stale list refresh',()=>{
    const h=harness();h.context.editConnection(connection(2));
    assert.equal(h.node('connection-save').disabled,false);
    assert.equal(h.node('connection-copy').disabled,false);
    assert.equal(h.node('connection-model').disabled,false);
    assert(!h.node('connection-editor-title').textContent.includes('最新版本 1'));
  });
  await check('save response followed by successful list refresh leaves next save enabled',async()=>{
    const h=harness();h.context.editConnection(connection(1));h.node('connection-inherit').checked=true;
    await h.context.saveConnectionCenter();
    assert.equal(h.context.S.editingConnectionVersion,2);assert.equal(h.requests,1);
    assert.equal(h.node('connection-save').disabled,false);
    assert.equal(h.node('connection-inherit').disabled,false);
    assert.equal(h.node('connection-model').disabled,false);
  });
  await check('saved new version remains editable when subsequent list refresh fails',async()=>{
    const h=harness();h.context.editConnection(connection(1));h.node('connection-inherit').checked=true;h.failRefresh=true;
    await h.context.saveConnectionCenter();
    assert.equal(h.context.S.editingConnectionVersion,2);assert.equal(h.requests,1);
    assert.equal(h.node('connection-save').disabled,false);
    assert.equal(h.node('connection-copy').disabled,false);
    assert.equal(h.node('connection-model').disabled,false);
  });
  await check('genuinely older version remains read only with explicit credential test controls',()=>{
    const h=harness(connection(3));h.context.editConnection(connection(2));
    assert.equal(h.node('connection-save').disabled,true);
    assert.equal(h.node('connection-copy').disabled,true);
    assert.equal(h.node('connection-model').disabled,true);
    assert.equal(h.node('connection-key').disabled,false);
    assert.equal(h.node('connection-test').disabled,false);
    assert(h.node('connection-editor-title').textContent.includes('最新版本 3'));
  });
  await check('current version remains editable',()=>{
    const h=harness(connection(2));h.context.editConnection(connection(2));
    assert.equal(h.node('connection-save').disabled,false);
    assert.equal(h.node('connection-copy').disabled,false);
    assert.equal(h.node('connection-model').disabled,false);
  });
  report.passed=report.checks.filter(row=>row.passed).length;report.failed=report.checks.length-report.passed;
  report.source_stable=sha(fs.readFileSync(sourcePath,'utf8'))===report.source_sha256;
  fs.mkdirSync(path.dirname(output),{recursive:true});fs.writeFileSync(output,JSON.stringify(report,null,2)+'\n','utf8');
  console.log(JSON.stringify(report,null,2));process.exitCode=report.failed||!report.source_stable?1:0;
})().catch(error=>{console.error(error);process.exitCode=1;});
