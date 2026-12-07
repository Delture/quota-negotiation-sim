"""Audit G1.2 artifacts and declared evidence without starting the application.

Missing gate evidence remains pending. Old-build evidence can be reused only
with an explicit source scope; it is never labelled an exact artifact match.
See --schema for the JSON evidence specification. Reports are never overwritten.
"""
from __future__ import annotations
import argparse
from datetime import datetime, timezone
import hashlib
import json
import mmap
from pathlib import Path, PurePosixPath
import re
import sys
import zipfile

sys.dont_write_bytecode=True
SOURCE=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(SOURCE))
from runtime_paths import RuntimePaths

BASELINE='02fab4b76d6e6b3e6fbfbc128935a7a8d5941b3ed35aa11b13ab447545a9a7ce'
LOCAL_GATES=['M0']+[f'{prefix}{i:02}' for prefix,count in [('A',8),('E',7),('C',3),('U',6),('P',2),('R',1),('D',1)] for i in range(1,count+1)]
MISSING=object()
SCHEMA={
 'format':'nego_g12_evidence_v1',
 'items':[{'id':'connections','path':'workspace-relative/report.json','sha256':'64 lowercase hex characters',
           'assertions':[{'pointer':'/passed','equals':True},{'pointer':'/secret_scan/unreadable','equals':[]}],
           'binding':{'kind':'artifact','nodes':['/first','/restart'],'artifact_name':'NegoAgent-v2.0-acceptance.exe',
                      'mode':'exact'}},
          {'id':'backend','path':'workspace-relative/report.json','sha256':'64 lowercase hex characters',
           'assertions':[{'pointer':'/exit_code','equals':0},{'pointer':'/source_stable','equals':True}],
           'binding':{'kind':'source','hashes_pointer':'/source_after','source_scope':['storage_v2.py','v2_app.py'],
                      'changes':{}}}],
 'gates':{'A01':{'evidence_ids':['connections'],'coverage_note':'Explain the precise observed behavior.'}},
 'remote':{'status':'blocked','reason':'Current authorized credential unavailable'},
 'notes':[
   'Assertions use JSON pointers and exactly one of equals, in, gte, lte; missing values fail.',
   'Artifact scope reuse requires mode=scope_reuse, observed_dist, source_scope, justification; its own artifact/manifest/runtime hashes are verified first.',
   'A changed scoped source requires changes[file]={observed_sha256,candidate_sha256,reason,review_path,review_sha256}; reported as reviewed_scope_mapping, never identical.',
   'D01 requires a passed exact artifact item naming NegoAgent-v2.0.exe; acceptance variant cannot satisfy this alone.',
   'Gates without evidence remain pending; skipped tests must be disclosed in coverage_note and are not converted to pass.',
   'REMOTE passes only from evidence_ids with successful assertions and bindings; a status string alone cannot pass it.'
 ]}

def sha(path):
    with Path(path).open('rb') as stream:return hashlib.file_digest(stream,'sha256').hexdigest()

def digest_ok(value):return isinstance(value,str) and re.fullmatch('[0-9a-f]{64}',value) is not None

def member(root,name):
    if not isinstance(name,str) or not name or '\\' in name or ':' in name:
        raise ValueError('invalid relative manifest member')
    pure=PurePosixPath(name)
    if pure.is_absolute() or '..' in pure.parts:raise ValueError('unsafe manifest member')
    path=(root/name).resolve()
    if not path.is_relative_to(root.resolve()):raise ValueError('manifest member escapes root')
    return path

def pointer(document,value):
    if value=='':return document
    if not isinstance(value,str) or not value.startswith('/'):return MISSING
    current=document
    try:
        for part in value[1:].split('/'):
            key=part.replace('~1','/').replace('~0','~')
            current=current[int(key)] if isinstance(current,list) else current[key]
        return current
    except (KeyError,IndexError,TypeError,ValueError):return MISSING

def assert_value(document,rule):
    actual=pointer(document,rule.get('pointer'))
    operators=[name for name in ('equals','in','gte','lte') if name in rule]
    passed=False
    if actual is not MISSING and len(operators)==1:
        op=operators[0];expected=rule[op]
        try:
            if op=='equals':passed=type(actual) is type(expected) and actual==expected
            elif op=='in':passed=isinstance(expected,list) and any(type(actual) is type(v) and actual==v for v in expected)
            elif op=='gte':passed=type(actual) in (int,float) and actual>=expected
            elif op=='lte':passed=type(actual) in (int,float) and actual<=expected
        except (TypeError,ValueError):pass
    return {'pointer':rule.get('pointer'),'passed':bool(passed),'actual':'<missing>' if actual is MISSING else actual,
            'expectation':{key:rule[key] for key in operators}}

class Audit:
    def __init__(self,paths):self.paths=paths;self.checks=[]
    def check(self,name,passed,**details):
        row={'check':name,'passed':bool(passed),**details};self.checks.append(row);return row['passed']
    def file(self,name,path,expected):
        actual=sha(path) if path.is_file() else None
        return self.check(name,digest_ok(expected) and actual==expected,path=str(path),expected_sha256=expected,actual_sha256=actual)

def source_binding(audit,observed,candidate,binding,label):
    scope=binding.get('source_scope',[]);changes=binding.get('changes',{})
    rows=[];mapped=False
    if not scope or not isinstance(observed,dict):return {'passed':False,'kind':'source_scope_missing','files':rows}
    for name in scope:
        old=observed.get(name);new=candidate.get(name);same=digest_ok(old) and old==new
        change=changes.get(name,{})
        allowed=False
        if not same and change:
            review=audit.paths.checked(change.get('review_path','missing'))
            allowed=(digest_ok(old) and digest_ok(new) and change.get('observed_sha256')==old
                     and change.get('candidate_sha256')==new and bool(change.get('reason'))
                     and audit.file(label+':scope_review:'+name,review,change.get('review_sha256')))
            mapped=mapped or allowed
        rows.append({'file':name,'passed':bool(same or allowed),'identical':same,
                     'observed_sha256':old,'candidate_sha256':new,'reviewed_change':change if allowed else None})
    return {'passed':all(row['passed'] for row in rows),'kind':'reviewed_scope_mapping' if mapped else 'identical_source_scope',
            'files':rows,'artifact_equivalence_claimed':False}

def artifact_binding(audit,report,binding,candidate,manifest_hash,label):
    mode=binding.get('mode','exact');observed=candidate;observed_hash=manifest_hash
    if mode=='scope_reuse':
        folder=audit.paths.checked(binding.get('observed_dist','missing'))
        manifest_path=folder/'build-manifest.json'
        if not manifest_path.is_file():return {'passed':False,'kind':'observed_manifest_missing'}
        observed=json.loads(manifest_path.read_text(encoding='utf-8'));observed_hash=sha(manifest_path)
    else:
        folder=audit.paths.checked(candidate['_dist'])
        if mode!='exact':return {'passed':False,'kind':'unsupported_binding_mode'}
    nodes=binding.get('nodes',['']);name=binding.get('artifact_name')
    identity=[]
    for path in nodes:
        node=pointer(report,path)
        if not isinstance(node,dict):identity.append({'node':path,'passed':False});continue
        command=node.get('command',node.get('arguments',[]))
        observed_name=name or (Path(command[0]).name if command else None)
        expected=observed.get('artifacts',{}).get(observed_name)
        expected_runtime=observed.get('runtime_sha256')
        actual=node.get('release_binding',node)
        matched=(digest_ok(expected) and actual.get('artifact_sha256',actual.get('exe_sha256'))==expected
                 and actual.get('build_manifest_sha256')==observed_hash and actual.get('runtime_sha256')==expected_runtime)
        binary=member(folder,observed_name) if observed_name else folder/'missing'
        artifact_valid=audit.file(label+':observed_artifact:'+str(observed_name),binary,expected)
        archive=observed.get('runtime_archive',{})
        archive_path=audit.paths.checked(archive.get('path','missing') if isinstance(archive,dict) else archive)
        runtime_valid=audit.file(label+':observed_runtime',archive_path,expected_runtime)
        identity.append({'node':path,'passed':bool(matched and artifact_valid and runtime_valid),
                         'artifact_name':observed_name,'observed_artifact_sha256':expected,
                         'observed_build_manifest_sha256':observed_hash,'observed_runtime_sha256':expected_runtime})
    result={'passed':bool(identity) and all(row['passed'] for row in identity),'kind':'exact_artifact' if mode=='exact' else 'historical_artifact_scope_reuse',
            'artifact_equivalence_claimed':mode=='exact','nodes':identity}
    if mode=='scope_reuse':
        scope=source_binding(audit,observed.get('source_files',{}),candidate.get('source_files',{}),binding,label)
        result.update(scope=scope,justification=binding.get('justification'))
        result['passed']=result['passed'] and scope['passed'] and bool(binding.get('justification'))
    return result

def verify(dist,evidence,paths):
    audit=Audit(paths);dist=paths.checked(dist);manifest_path=dist/'build-manifest.json'
    if not manifest_path.is_file():return {'status':'pending_candidate','dist':str(dist),'local_required_gates':'pending','remote':'not_assessed','checks':[]}
    manifest=json.loads(manifest_path.read_text(encoding='utf-8'));manifest_hash=sha(manifest_path)
    manifest['_dist']=str(dist)
    audit.check('g12_application_version',manifest.get('app_version')=='2.0.0-g1.2')
    audit.check('authorized_workspace',Path(manifest.get('workspace','')).resolve()==paths.workspace)
    source_files=manifest.get('source_files',{});delivery=manifest.get('delivery_files',{})
    audit.check('nonempty_hash_manifests',bool(source_files) and bool(delivery))
    actual={path.relative_to(dist).as_posix() for path in dist.rglob('*') if path.is_file() and path!=manifest_path}
    audit.check('delivery_exact_inventory',actual==set(delivery),missing=sorted(set(delivery)-actual),unexpected=sorted(actual-set(delivery)))
    for name,expected in delivery.items():audit.file('delivery:'+name,member(dist,name),expected)
    for location,root in [('snapshot',paths.checked(manifest.get('source_snapshot','missing'))),('delivered_source',dist/'source')]:
        source_manifest=root/'source-manifest.json'
        audit.file(location+':manifest',source_manifest,manifest.get('source_manifest_sha256'))
        if source_manifest.is_file():
            recorded=json.loads(source_manifest.read_text(encoding='utf-8'))
            audit.check(location+':manifests_agree',recorded.get('files')==source_files)
        members={path.relative_to(root).as_posix() for path in root.rglob('*') if path.is_file() and path!=source_manifest}
        audit.check(location+':exact_inventory',members==set(source_files))
        for name,expected in source_files.items():audit.file(location+':'+name,member(root,name),expected)
    for name,expected in manifest.get('artifacts',{}).items():audit.file('artifact:'+name,member(dist,name),expected)
    audit.check('required_artifacts',{'NegoAgent-v2.0.exe','NegoAgent-v2.0-check.exe'}<=set(manifest.get('artifacts',{})))
    runtime=manifest.get('runtime_archive',{})
    archive=paths.checked(runtime.get('path','missing') if isinstance(runtime,dict) else runtime)
    valid=audit.file('runtime_archive',archive,manifest.get('runtime_sha256'))
    if isinstance(runtime,dict):audit.check('runtime_hash_fields_agree',runtime.get('sha256')==manifest.get('runtime_sha256'))
    if valid:
        with zipfile.ZipFile(archive) as bundle:
            names=bundle.namelist();runtime_manifest=json.loads(bundle.read('runtime-manifest.json'));files=runtime_manifest.get('files',{})
            audit.check('runtime_exact_inventory',len(names)==len(set(names)) and set(names)==set(files)|{'runtime-manifest.json'})
            audit.check('runtime_version',runtime_manifest.get('version')==manifest.get('app_version'))
            for name,expected in files.items():
                member(dist/'runtime-projection',name)
                actual=hashlib.sha256(bundle.read(name)).hexdigest()
                audit.check('runtime_member:'+name,digest_ok(expected) and actual==expected)
                if name in source_files:audit.check('runtime_source_asset:'+name,actual==source_files[name])
        payload=archive.read_bytes()
        for name in manifest.get('artifacts',{}):
            executable=member(dist,name);embedded=False
            if executable.is_file() and executable.stat().st_size:
                with executable.open('rb') as stream,mmap.mmap(stream.fileno(),0,access=mmap.ACCESS_READ) as binary:embedded=binary.find(payload)>=0
            audit.check('runtime_embedded:'+name,embedded)
    baseline=paths.workspace/'source-review/dist/NegoAgent-v2.0-g1.1-rc2/NegoAgent-v2.0.exe'
    audit.file('g11_rc2_baseline_preserved',baseline,BASELINE)
    integrity_checks=len(audit.checks)
    items={};spec={}
    if evidence:
        evidence=paths.checked(evidence);spec=json.loads(evidence.read_text(encoding='utf-8'))
        audit.check('evidence_schema',spec.get('format')=='nego_g12_evidence_v1')
    for item in spec.get('items',[]):
        identity=item.get('id');result={'id':identity,'status':'pending'}
        if not isinstance(identity,str) or not identity or identity in items:
            audit.check('unique_evidence_id:'+str(identity),False);continue
        items[identity]=result
        try:
            path=paths.checked(item.get('path','missing'));result['path']=str(path)
            if not path.is_file():result['reason']='missing_report';continue
            hash_valid=audit.file('evidence:'+identity,path,item.get('sha256'))
            data=json.loads(path.read_text(encoding='utf-8'))
            assertions=[assert_value(data,rule) for rule in item.get('assertions',[])]
            result['assertions']=assertions
            binding=item.get('binding',{})
            if binding.get('kind')=='artifact':bound=artifact_binding(audit,data,binding,manifest,manifest_hash,identity)
            elif binding.get('kind')=='source':bound=source_binding(audit,pointer(data,binding.get('hashes_pointer','')),source_files,binding,identity)
            else:bound={'passed':False,'kind':'binding_missing'}
            result['binding']=bound
            result['status']='passed' if hash_valid and assertions and all(row['passed'] for row in assertions) and bound['passed'] else 'failed'
        except (OSError,ValueError,TypeError,KeyError,zipfile.BadZipFile) as error:
            result.update(status='failed',reason=type(error).__name__+': '+str(error))
    gates={}
    for gate in LOCAL_GATES+['REMOTE']:
        definition=spec.get('gates',{}).get(gate,{})
        refs=definition.get('evidence_ids',[])
        statuses=[items.get(ref,{}).get('status','pending') for ref in refs]
        status='failed' if 'failed' in statuses else 'passed' if refs and all(value=='passed' for value in statuses) and definition.get('coverage_note') else 'pending'
        if gate=='D01' and status=='passed':
            production=any(items[ref].get('binding',{}).get('kind')=='exact_artifact'
                           and any(node.get('artifact_name')=='NegoAgent-v2.0.exe' for node in items[ref]['binding'].get('nodes',[])) for ref in refs)
            if not production:status='pending'
        gates[gate]={'status':status,'evidence_ids':refs,'coverage_note':definition.get('coverage_note'),
                     'semantic_coverage':'declared mapping; independently review contents, not inferred from report filename'}
    remote=spec.get('remote',{})
    if gates['REMOTE']['status']=='pending' and remote.get('status')=='blocked' and remote.get('reason'):
        gates['REMOTE'].update(status='blocked',reason=remote['reason'])
    integrity_passed=all(row['passed'] for row in audit.checks[:integrity_checks])
    local_passed=integrity_passed and all(gates[gate]['status']=='passed' for gate in LOCAL_GATES)
    any_failed=not integrity_passed or any(row['status']=='failed' for row in gates.values()) or any(not c['passed'] for c in audit.checks[integrity_checks:])
    complete=local_passed and gates['REMOTE']['status']=='passed' and not any_failed
    status='failed' if any_failed else 'complete_evidence' if complete else 'local_complete_remote_blocked' if local_passed and gates['REMOTE']['status']=='blocked' else 'pending_gates'
    return {'format':'nego_g12_release_audit_v1','status':status,'timestamp':datetime.now(timezone.utc).isoformat(),
            'dist':str(dist),'build_manifest_sha256':manifest_hash,'runtime_sha256':manifest.get('runtime_sha256'),
            'artifacts':manifest.get('artifacts',{}),'integrity_passed':integrity_passed,
            'local_required_passed':local_passed,'remote':gates['REMOTE'],'goal_complete':complete,
            'gates':gates,'evidence':list(items.values()),'checks':audit.checks,
            'evidence_spec_sha256':sha(evidence) if evidence else None,
            'limitations':'Hashes establish integrity and scoped identity, not semantic coverage. Gate mappings require independent human/agent review.'}

def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dist',type=Path);parser.add_argument('--evidence-spec',type=Path)
    parser.add_argument('--report',type=Path);parser.add_argument('--schema',action='store_true')
    parser.add_argument('--require-local',action='store_true',help='Return failure if local required gates are still pending')
    args=parser.parse_args(argv)
    if args.schema:print(json.dumps(SCHEMA,ensure_ascii=False,indent=2));return 0
    if not args.dist or not args.report:parser.error('--dist and --report are required unless --schema')
    paths=RuntimePaths.create();output=paths.checked(args.report)
    if output.exists():raise FileExistsError('Preserve earlier audit: '+str(output))
    result=verify(args.dist,args.evidence_spec,paths)
    paths.directory(output.parent);output.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(json.dumps({'status':result['status'],'report':str(output),'local_required_passed':result.get('local_required_passed',False),
                      'remote':result['remote'],'goal_complete':result.get('goal_complete',False)},ensure_ascii=False))
    return int(result['status']=='failed' or args.require_local and not result.get('local_required_passed'))

if __name__=='__main__':raise SystemExit(main())
