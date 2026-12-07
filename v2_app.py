"""NegoAgent v2 local HTTP entry. Run controls and CLI share SessionService."""
import argparse
from copy import deepcopy
import hmac
import hashlib
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import sys
import threading
from urllib.parse import urlsplit,parse_qs
from uuid import uuid4

from nego_v2.runtime_paths import RuntimePaths
from nego_v2.storage_v2 import Store,Conflict,dumps,digest
from nego_v2.session import SessionService
from nego_v2 import scenario
from nego_v2 import intake
from nego_v2 import projections
from nego_v2 import replay_v2
from nego_v2 import legacy_v2
from nego_v2.evaluation import evaluate_trade
from nego_v2.model_gateway import GatewayError,summarize_costs


class App:
    def __init__(self,paths,db_path=None,replay_path=None):
        self.paths=paths
        self.replay_path=paths.checked(replay_path) if replay_path else None
        if self.replay_path and not self.replay_path.is_file():raise FileNotFoundError(self.replay_path)
        self.store=Store(db_path or paths.runtime/'negotiation-v2.db',paths)
        self.service=SessionService(self.store)
        self.token=secrets.token_urlsafe(32)
        self.principals={self.token:{'role':'observer'}}
        self.intake_lock=threading.RLock()
        self.generated={}

    def close(self):
        self.service.close()
        self.store.close()


class Server(ThreadingHTTPServer):
    daemon_threads=True
    def server_close(self):
        super().server_close()
        self.app.close()


class Handler(BaseHTTPRequestHandler):
    server_version='NegoAgent/2.0'
    def log_message(self,*args):
        pass # URLs can contain the one-time desktop authentication token.

    @property
    def app(self): return self.server.app

    def respond(self,status,value,content_type='application/json',filename=None,cookie=None):
        data=value if isinstance(value,bytes) else dumps(value).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type',content_type+'; charset=utf-8')
        self.send_header('Content-Length',str(len(data)))
        self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Referrer-Policy','no-referrer')
        self.send_header('X-Frame-Options','DENY')
        if filename: self.send_header('Content-Disposition','attachment; filename="'+filename+'"')
        if cookie: self.send_header('Set-Cookie','nego_session='+cookie+'; HttpOnly; SameSite=Strict; Path=/')
        if content_type=='text/html' and not filename:
            scripts="'self' 'unsafe-inline'" if self.app.replay_path else "'self'"
            self.send_header('Content-Security-Policy',f"default-src 'self'; script-src {scripts}; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'")
        self.end_headers()
        try: self.wfile.write(data)
        except (BrokenPipeError,ConnectionResetError): pass

    def authorized(self,write=False):
        self.local_request()
        auth=self.headers.get('Authorization','')
        if auth.startswith('Bearer '): token=auth[7:]
        else:
            cookie=SimpleCookie()
            try: cookie.load(self.headers.get('Cookie',''))
            except Exception: raise PermissionError('invalid_cookie') from None
            token=cookie.get('nego_session').value if cookie.get('nego_session') else ''
            if write and self.headers.get('Origin') is None: raise PermissionError('origin_required_for_cookie_write')
        principal=self.app.principals.get(token)
        if principal is None: raise PermissionError('authentication_required')
        return principal

    def local_request(self):
        host=self.headers.get('Host','')
        allowed={f'127.0.0.1:{self.server.server_port}',f'localhost:{self.server.server_port}'}
        if host not in allowed: raise PermissionError('invalid_host')
        origin=self.headers.get('Origin')
        if origin is not None and origin not in {'http://'+x for x in allowed}: raise PermissionError('cross_origin_forbidden')

    def do_GET(self): self.dispatch(False)
    def do_POST(self): self.dispatch(True)

    def dispatch(self,write):
        request_id=uuid4().hex
        try:
            parsed=urlsplit(self.path)
            query=parse_qs(parsed.query)
            path=parsed.path
            if not write and path=='/':
                self.local_request()
                token=query.get('token',[''])[0]
                page=(self.app.replay_path or replay_v2.assets()/'v2.html').read_bytes()
                if token and token in self.app.principals:
                    self.respond(200,page,'text/html',cookie=token)
                else:
                    self.authorized()
                    self.respond(200,page,'text/html')
                return
            if not write and path in ('/static/v2.js','/static/v2.css'):
                self.authorized()
                self.respond(200,(replay_v2.assets()/path.rsplit('/',1)[1]).read_bytes(),
                             'text/javascript' if path.endswith('.js') else 'text/css')
                return
            principal=self.authorized(write)
            body={}
            if write:
                size=int(self.headers.get('Content-Length','0'))
                if not 0<size<=8*1024*1024: raise ValueError('request_size_limit')
                body=json.loads(self.rfile.read(size))
                if not isinstance(body,dict): raise ValueError('object_required')
            result=self.route(path,query,body,principal,write)
            if isinstance(result,tuple):
                data,content_type,filename=result
                self.respond(200,data,content_type,filename)
            else:
                if isinstance(result,dict): result={**result,'request_id':request_id}
                self.respond(200,result)
        except PermissionError as exc:
            self.respond(403,{'code':str(exc),'error':'当前身份无权访问此内容','request_id':request_id})
        except KeyError:
            self.respond(404,{'code':'not_found','error':'记录不存在','request_id':request_id})
        except Conflict as exc:
            self.respond(409,{'code':str(exc),'error':str(exc),'request_id':request_id})
        except scenario.ValidationError as exc:
            self.respond(400,{'code':'validation_failed','errors':exc.errors,'error':str(exc),'request_id':request_id})
        except (ValueError,GatewayError,intake.IntakeError) as exc:
            self.respond(400,{'code':getattr(exc,'code','invalid_request'),'error':str(exc),'issues':getattr(exc,'issues',[]),'request_id':request_id})
        except Exception as exc:
            self.respond(500,{'code':'storage_or_service_failure','error':type(exc).__name__,'request_id':request_id})

    def route(self,path,q,body,p,write):
        app,store,service=self.app,self.app.store,self.app.service
        if app.replay_path and write:raise PermissionError('offline_read_only')
        def owner():
            if p['role']!='observer': raise PermissionError('observer_required')
        def integer(key,default=None):
            return int(q[key][0]) if key in q else default
        if path=='/api/v2/runtime' and not write:
            return {'workspace':str(app.paths.workspace),'runtime_root':str(app.paths.runtime),'db_path':str(store.path),
                    'protocol_version':'continuous_v2.1','app_version':'2.0.0-g1.2','schema_version':app.store.conn.execute('PRAGMA user_version').fetchone()[0],'supported_schema_version':4,'view_version':'cursor_view_v1.1','pi_ready':False,'model_transport':'openai_compatible_http',
                    'authorization':p,'live_model_verified':False}
        if path=='/api/v2/connections' and write:
            owner();return service.connect(body)
        if path=='/api/v2/connections' and not write:
            owner();return {'connections':service.registry.list()}
        if path.startswith('/api/v2/connections/'):
            owner()
            parts=path.split('/')[4:]
            cid=parts[0]
            operation=parts[1] if len(parts)>1 else body.get('operation') if write else ''
            if not write:
                if operation=='calls':return service.registry.page(cid,integer('after_cursor',0),integer('limit',200))
                return service.registry.get(cid,integer('version'))
            settings=body.get('settings',{})
            if operation=='save':return service.registry.save(settings,id=cid,
                inherit_credentials=body.get('inherit_credentials',False),source_version=body.get('source_version'))
            if operation=='credentials':return service.registry.credentials(cid,settings,body.get('connection_version'))
            if operation=='credentials_actions':return service.registry.credentials_actions(cid,body.get('credential_actions',{}),body.get('connection_version'))
            if operation=='apply_and_test':return service.registry.apply_and_test(cid,body.get('connection_version'),
                operation_id=body.get('operation_id'),config_hash=body.get('config_hash'),
                credential_actions=body.get('credential_actions',{}),public_settings=body.get('public_settings'))
            if operation=='copy':return service.registry.copy(cid)
            if operation=='disable':return service.registry.disable(cid,body.get('disabled',True))
            if operation=='delete':return service.registry.delete(cid)
            if operation=='test':return service.registry.test(cid,body.get('connection_version'))
            raise ValueError('unknown_connection_operation')
        if path=='/api/v2/legacy/list' and write:
            owner();return legacy_v2.inspect(body['path'],app.paths)
        if path=='/api/v2/legacy/export' and write:
            owner()
            html=legacy_v2.html(body['path'],body['run_ids'],app.paths)
            target=app.paths.directory(app.paths.runtime/'exports')/('legacy-'+uuid4().hex+'.html')
            target.write_bytes(html)
            return html,'text/html',target.name
        if path=='/api/v2/presets' and not write:
            owner();return scenario.preset(q.get('name',['cut_85'])[0],integer('count'))
        if path=='/api/v2/scenarios/template' and not write:
            owner()
            config=scenario.preset('electricity',integer('count',2))
            if q.get('format',['json'])[0]=='csv':
                from nego_v2.electricity import export_csv
                return ('\ufeff'+export_csv(config)).encode('utf-8'),'text/csv','electricity-agents.csv'
            from nego_v2.electricity import external
            return dumps(external(config)).encode('utf-8'),'application/json','electricity-scenario.json'
        if path=='/api/v2/comparisons/prepare' and write:
            owner()
            from nego_v2.comparison import prepare
            connection_id=body.get('connection_id')
            version=None
            if connection_id:version=service.registry.get(connection_id)['connection_version']
            plan=prepare(body['config'],connection_id,version,body.get('observation_cycles',10),body.get('order_offset'))
            # A durable server-side plan fixes the expected three conditions even
            # when only one run is selected, and survives a desktop restart.
            with store.transaction() as c:
                c.execute('CREATE TABLE IF NOT EXISTS g11_comparison_plans(id TEXT PRIMARY KEY,data TEXT NOT NULL)')
                c.execute('INSERT OR IGNORE INTO g11_comparison_plans VALUES(?,?)',(plan['comparison_id'],dumps(plan)))
                return json.loads(c.execute('SELECT data FROM g11_comparison_plans WHERE id=?',(plan['comparison_id'],)).fetchone()[0])
        if path=='/api/v2/comparisons/report' and write:
            owner()
            from nego_v2.comparison import assigned_sessions,report_plan
            comparison_id=body.get('comparison_id')
            if not isinstance(comparison_id,str):raise ValueError('comparison_requires_saved_plan')
            with store.lock:
                if not store.conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='g11_comparison_plans'").fetchone():
                    raise ValueError('comparison_plan_missing')
                saved=store.conn.execute('SELECT data FROM g11_comparison_plans WHERE id=?',(comparison_id,)).fetchone()
            if saved is None:raise ValueError('comparison_plan_missing')
            plan=json.loads(saved[0]);assignments=body.get('assignments')
            mapping=assigned_sessions(plan,assignments)
            exports={sid:replay_v2.collect(store,sid,p) for sid in mapping.values() if sid is not None}
            return report_plan(plan,assignments,exports)
        if path=='/api/v2/scenarios/validate' and write:
            owner()
            if body.get('csv') or body.get('format')=='csv':
                text=body.get('text',body.get('csv'))
                config=scenario.import_csv(text,body.get('base',scenario.preset()))
                raw=text;fmt='csv'
            else:
                config=scenario.normalize(body.get('scenario',body.get('config',body)),draft=body.get('draft',False))
                raw=dumps(body.get('scenario',body.get('config',body)));fmt='json'
            source=body.get('source')
            if isinstance(source,dict) and isinstance(source.get('raw_text'),str):
                raw=source['raw_text']
                fmt=source.get('format',fmt)
                if fmt not in ('json','csv'):raise ValueError('unknown_import_format')
                if fmt=='json' and scenario.credential_fields(json.loads(raw)):
                    raise ValueError('credential_in_import: 原始文件含凭据字段，请移除后重新导入')
                if fmt=='csv':
                    import csv,io
                    header=next(csv.reader(io.StringIO(raw)),[])
                    if scenario.credential_fields({key:None for key in header}):
                        raise ValueError('credential_in_import: CSV不能含凭据列')
                file_hash=hashlib.sha256(raw.encode('utf-8')).hexdigest()
                provenance={'kind':'uploaded_file','filename':str(source.get('filename','uploaded'))[:500],
                            'sha256':file_hash,'format':fmt,'description':'保存原始输入；后续表单修改由本场景规范配置明确记录'}
                if provenance not in config['sources']:config['sources'].append(provenance)
                config=scenario.normalize(config,draft=body.get('draft',False))
            import_id=uuid4().hex
            with store.transaction() as c:
                c.execute('INSERT INTO v2_imports VALUES(?,?,?,?,?)',(import_id,fmt,hashlib.sha256(raw.encode('utf-8')).hexdigest(),raw,config['config_hash']))
            return {'config':config,'preview':scenario.preview(config),'errors':[],'import_id':import_id}
        if path=='/api/v2/sessions':
            if write:
                owner();return service.create(body.get('scenario',body.get('config')),request_id=body.get('request_id'))
            values=store.list()
            if p['role']=='agent': values=[v for v in values if v['id']==p['session_id']]
            return {'sessions':[projections.snapshot(v,p) for v in values]}
        if path=='/api/v2/intakes':
            owner()
            if write: return store.save_intake(intake.new_draft(body.get('candidate')))
            return {'drafts':store.list_intakes()}
        if path.startswith('/api/v2/intakes/'):
            owner()
            parts=path.split('/')[4:]
            iid=parts[0]
            sub=parts[1] if len(parts)>1 else ''
            with app.intake_lock:
                draft=store.get_intake(iid)
                if sub=='calls' and not write: return self.call_page(store.calls(owner_id=iid),q)
                if not write:
                    if sub=='export': return dumps(draft).encode(),'application/json','intake-'+iid+'.json'
                    if sub: raise KeyError(path)
                    return draft
                if sub=='revise': draft=intake.revise(draft,body['patch'])
                elif sub=='confirm': draft=intake.confirm(draft,body['revision'],body['content_hash'])
                elif sub=='extract':
                    gateway=None
                    if body.get('connection_id'):
                        old=draft.get('connection_binding') or {}
                        version=body.get('connection_version') or (old.get('connection_version') if old.get('connection_id')==body['connection_id'] else None)
                        connection=service.registry.get(body['connection_id'],version)
                        gateway=service.registry.gateway(body['connection_id'],connection['connection_version'])
                        binding={k:connection[k] for k in ('connection_id','connection_version','config_hash','model')}
                        if binding!=old:
                            from nego_v2.storage_v2 import now
                            draft.setdefault('connection_binding_history',[]).append({'previous':old or None,'binding':binding,'timestamp':now()})
                            draft['connection_binding']=binding
                    draft=intake.extract(draft,body['text'],gateway=gateway,on_attempt=lambda a:store.record_call(None,a))
                elif sub=='generate':
                    key=(iid,body.get('request_id'))
                    config=intake.generate(draft,body['revision'],body['content_hash'])
                    if key[1] and key in app.generated and app.generated[key]['hash']!=digest(body): raise Conflict('request_id_reused')
                    result={'config':config,'preview':scenario.preview(config)}
                    if key[1]: app.generated[key]={'hash':digest(body),'result':result}
                    return result
                else: raise KeyError(path)
                return store.save_intake(draft)
        if not path.startswith('/api/v2/sessions/'): raise KeyError(path)
        parts=path.split('/')[4:]
        sid=parts[0]
        projections.check_session(p,sid)
        sub=parts[1] if len(parts)>1 else ''
        if sub=='' and not write: return projections.snapshot(store.get(sid,integer('at_seq')),p)
        if sub=='commands' and write:
            owner();return service.command(sid,body)
        if sub=='connections' and write:
            owner();return service.bind(sid,body['agent_id'],body['connection_id'])
        if sub=='actions' and write:
            if p['role']=='agent' and body.get('actor_id')!=p['agent_id']: raise PermissionError('actor_mismatch')
            return service.submit_action(sid,body)
        if sub=='tokens' and write:
            owner()
            aid=body['agent_id']
            if aid not in store.get(sid)['state']['accounts']: raise KeyError(aid)
            token=secrets.token_urlsafe(32)
            app.principals[token]={'role':'agent','agent_id':aid,'session_id':sid}
            return {'token':token,'role':'agent','agent_id':aid,'session_id':sid}
        if sub=='events' and not write:
            if len(parts)>2:
                result=projections.event(store.event(sid,int(parts[2])),p)
                if result is None: raise PermissionError('event_not_authorized')
                return result
            result=store.events(sid,integer('after_seq',0),integer('limit',200),integer('tail'),
                                q.get('negotiation_id',[None])[0],q.get('offer_id',[None])[0],integer('until_seq'),q.get('event_type',[None])[0])
            result['events']=[v for e in result['events'] if (v:=projections.event(e,p)) is not None]
            return result
        if sub=='relations' and not write:
            aid=q.get('agent_id',[''])[0]
            if p['role']=='agent' and aid!=p['agent_id']:raise PermissionError('relations_not_authorized')
            result=store.relations(sid,aid,integer('until_seq'),integer('limit',50),integer('before_seq'))
            result['events']=[v for e in result['events'] if (v:=projections.event(e,p)) is not None]
            return result
        if sub=='evidence' and not write:
            from nego_v2.decision_evidence import for_event
            seq=integer('event_seq')
            if seq is None:raise ValueError('event_seq_required')
            return for_event(store,sid,seq,p,integer('cursor_seq',seq))
        if sub=='overview' and not write:
            from nego_v2.workbench import overview
            return overview(store,sid,p,integer('at_seq'))
        if sub=='series' and not write:
            aid=q.get('agent_id',[''])[0]
            if p['role']=='agent' and aid!=p['agent_id']: raise PermissionError('series_not_authorized')
            return store.series(sid,aid,integer('after_cursor',0),integer('limit',200),q.get('granularity',['cycle'])[0],
                                integer('tail'),integer('until_seq'),integer('from_cycle'))
        if sub=='preview' and write:
            snap=store.get(sid,body.get('cursor_seq'))
            terms=dict(body)
            if 'quantity_kwh' in terms:
                from nego_v2.electricity import quantity_ticks, active
                if not active(snap['config']):raise ValueError('kwh_requires_electricity_model')
                terms['qty']=quantity_ticks(snap['config'],terms['quantity_kwh'])
            return projections.evaluation(evaluate_trade(snap['config'],snap['state'],terms),p,preview=True)
        if sub=='calls' and not write:
            values=projections.calls(store.calls(sid),p)
            if integer('until_seq') is not None:
                values=projections.calls_at(values,store.event(sid,integer('until_seq'))['timestamp'])
            return self.call_page(values,q)
        if sub=='reference' and not write:
            owner();return service.reference(store.get(sid)['config'])
        if sub=='diagnostics' and not write:
            owner()
            from nego_v2.references import bilateral_nash,remaining_opportunities
            snap=store.get(sid,integer('at_seq'))
            result={'cursor_seq':integer('at_seq',snap['last_seq']),'state_version':snap['state']['state_version'],
                    'reference':service.reference(snap['config']),
                    'opportunities':remaining_opportunities(snap['config'],snap['state'],max_pairs=200)}
            if q.get('first') and q.get('second'):
                result['bilateral']=bilateral_nash(snap['config'],snap['state'],q['first'][0],q['second'][0])
            return result
        if sub=='export' and not write:
            format=q.get('format',['json'])[0]
            data=replay_v2.collect(store,sid,p,integer('until_seq'))
            result,content_type=replay_v2.render(data,format)
            destination=app.paths.directory(app.paths.runtime/'exports')/(sid+'-'+p['role']+'.'+format)
            app.paths.checked(destination).write_bytes(result)
            return result,content_type,destination.name
        if sub=='backup' and write:
            owner();return {'path':store.backup(app.paths.runtime/'backups'/('backup-'+uuid4().hex+'.db'))}
        raise KeyError(path)

    def call_page(self,values,q):
        owner=q.get('owner_id',[None])[0]
        if owner is not None:values=[v for v in values if v.get('owner_id')==owner]
        after=max(0,int(q.get('after_cursor',['0'])[0]))
        limit=max(1,min(500,int(q.get('limit',['200'])[0])))
        return {'attempts':values[after:after+limit],'summary':summarize_costs(values),'next_cursor':min(len(values),after+limit),
                'has_more':after+limit<len(values),'owner_id':owner}


def create_server(paths,port=0,db_path=None,replay_path=None):
    app=App(paths,db_path,replay_path)
    try: server=Server(('127.0.0.1',port),Handler)
    except BaseException:
        app.close();raise
    server.app=app
    return server


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workspace')
    parser.add_argument('--runtime-root')
    parser.add_argument('--port',type=int,default=0)
    parser.add_argument('--port-file')
    parser.add_argument('--token-file')
    parser.add_argument('--no-browser',action='store_true')
    parser.add_argument('--replay',help='只读离线HTML，使用隔离桌面WebView打开')
    args=parser.parse_args(argv)
    paths=RuntimePaths.create(args.workspace,args.runtime_root).activate()
    # Check every target before creating server/database.
    port_file=paths.checked(args.port_file) if args.port_file else None
    token_file=paths.checked(args.token_file) if args.token_file else None
    replay_path=paths.checked(args.replay) if args.replay else None
    server=create_server(paths,args.port,replay_path=replay_path)
    if token_file:
        paths.directory(token_file.parent)
        token_file.write_text(server.app.token,encoding='utf-8')
    if port_file:
        paths.directory(port_file.parent)
        port_file.write_text(str(server.server_port),encoding='ascii')
        def watch():
            while port_file.exists():
                if stop.wait(.2): return
            server.shutdown()
        stop=threading.Event()
        threading.Thread(target=watch,daemon=True,name='desktop-lifetime').start()
    print(dumps({'port':server.server_port,'workspace':str(paths.workspace),'runtime_root':str(paths.runtime),'browser':'desktop_shell_required'}),flush=True)
    try: server.serve_forever(poll_interval=.1)
    except KeyboardInterrupt: pass
    finally:
        if port_file: stop.set()
        server.server_close()
        if port_file and port_file.exists(): port_file.unlink()
        if token_file and token_file.exists(): token_file.unlink()
    return 0


if __name__=='__main__': raise SystemExit(main())
