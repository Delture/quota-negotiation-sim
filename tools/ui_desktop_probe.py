"""Probe this project's real desktop WebView through opt-in loopback CDP.

Never launches a browser. All output, child profiles and temp files are workspace-local.
The normal desktop keeps CDP disabled; this script enables it only for its own launch.
"""
from __future__ import annotations
import argparse
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
from urllib.parse import urlsplit, urlunsplit
from urllib.request import ProxyHandler, build_opener

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from runtime_paths import RuntimePaths


def safe_url(value):
    parsed = urlsplit(value)
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, '', ''))


def process_snapshot(env):
    script = '[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new(); Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,Name,CommandLine,@{Name="CreatedUtc";Expression={$_.CreationDate.ToUniversalTime().ToString("o")}} | ConvertTo-Json -Compress'
    result = subprocess.run(['powershell.exe','-NoLogo','-NoProfile','-NonInteractive','-Command',script],
                            env=env,capture_output=True,text=True,encoding='utf-8',errors='replace',timeout=20,
                            creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode:
        raise RuntimeError('Read-only process inventory failed: ' + result.stderr[:300])
    data = json.loads(result.stdout)
    return data if isinstance(data, list) else [data]


def descendants(rows, root_pid):
    by_pid={row['ProcessId']:row for row in rows}
    root=by_pid.get(root_pid)
    if root is None or not root.get('CreatedUtc'):
        raise RuntimeError('Cannot establish root process identity and creation time')
    found = {root_pid}
    while True:
        extra = {row['ProcessId'] for row in rows if row['ParentProcessId'] in found
                 and row.get('CreatedUtc') and row['CreatedUtc']>=root['CreatedUtc']
                 and row['CreatedUtc']>=by_pid[row['ParentProcessId']]['CreatedUtc']}
        if extra <= found:
            return [row for row in rows if row['ProcessId'] in found]
        found |= extra


def matching_processes(rows, tracked):
    """A recycled PID is not the process observed during this test."""
    identities={(row['ProcessId'],row.get('CreatedUtc')) for row in tracked if row.get('CreatedUtc')}
    return [row for row in rows if (row['ProcessId'],row.get('CreatedUtc')) in identities]


def windows_args(command):
    shell = ctypes.WinDLL('shell32',use_last_error=True)
    shell.CommandLineToArgvW.argtypes = [wintypes.LPCWSTR,ctypes.POINTER(ctypes.c_int)]
    shell.CommandLineToArgvW.restype = ctypes.POINTER(wintypes.LPWSTR)
    count=ctypes.c_int()
    argv=shell.CommandLineToArgvW(command,ctypes.byref(count))
    if not argv:
        raise ctypes.WinError(ctypes.get_last_error())
    try: return [argv[i] for i in range(count.value)]
    finally:
        kernel=ctypes.WinDLL('kernel32')
        kernel.LocalFree.argtypes=[ctypes.c_void_p]
        kernel.LocalFree(argv)


def verify_profile(rows, paths, expected):
    checked=[]
    for row in rows:
        if row['Name'].lower() != 'msedgewebview2.exe':
            continue
        args=windows_args(row.get('CommandLine') or '')
        profiles=[arg.split('=',1)[1] for arg in args if arg.startswith('--user-data-dir=')]
        for value in profiles:
            actual=paths.checked(value)
            if actual not in (expected.resolve(), (expected / 'EBWebView').resolve()):
                raise RuntimeError(f'Unexpected WebView profile: {actual}')
        for arg in args:
            if arg.startswith(('--disk-cache-dir=','--crash-dumps-dir=')):
                paths.checked(arg.split('=',1)[1])
        if profiles:
            # Keep diagnostic switches but strip any token-bearing URL.
            checked.append({'pid':row['ProcessId'],'parent_pid':row['ParentProcessId'],'name':row['Name'],
                            'profile':str(paths.checked(profiles[0])),
                            'arguments':[safe_url(a) if a.startswith(('http://','https://')) else a for a in args]})
    if not checked:
        raise RuntimeError('No WebView child with verifiable workspace --user-data-dir was observed')
    return checked


def verify_loopback_listener(port, env):
    script = '[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new(); Get-NetTCPConnection -State Listen -LocalPort '+str(port)+' | Select-Object LocalAddress,LocalPort,OwningProcess | ConvertTo-Json -Compress'
    result=subprocess.run(['powershell.exe','-NoLogo','-NoProfile','-NonInteractive','-Command',script],env=env,
                          capture_output=True,text=True,encoding='utf-8',errors='replace',timeout=20,
                          creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode: raise RuntimeError('Unable to inspect CDP listening address: '+result.stderr[:300])
    rows=json.loads(result.stdout)
    rows=rows if isinstance(rows,list) else [rows]
    if not rows or any(row['LocalAddress'] not in ('127.0.0.1','::1') for row in rows):
        raise RuntimeError('CDP must listen only on loopback: '+str(rows))
    return rows


def close_own_window(pid):
    user=ctypes.WinDLL('user32',use_last_error=True)
    callback_type=ctypes.WINFUNCTYPE(wintypes.BOOL,wintypes.HWND,wintypes.LPARAM)
    user.GetWindowThreadProcessId.argtypes=[wintypes.HWND,ctypes.POINTER(wintypes.DWORD)]
    user.IsWindowVisible.argtypes=[wintypes.HWND]
    user.PostMessageW.argtypes=[wintypes.HWND,wintypes.UINT,wintypes.WPARAM,wintypes.LPARAM]
    handles=[]
    @callback_type
    def visit(hwnd,lparam):
        process_id=wintypes.DWORD()
        user.GetWindowThreadProcessId(hwnd,ctypes.byref(process_id))
        if process_id.value==pid and user.IsWindowVisible(hwnd):
            handles.append(int(hwnd))
            user.PostMessageW(hwnd,0x0010,0,0) # WM_CLOSE only our own test process
        return True
    user.EnumWindows.argtypes=[callback_type,wintypes.LPARAM]
    user.EnumWindows(visit,0)
    return handles


def probe(executable, runtime_root, evidence_dir, inspect_port, timeout=45, interaction=None):
    paths=RuntimePaths.create(ROOT.parent,runtime_root).activate()
    exe=paths.checked(executable)
    if not exe.is_file(): raise FileNotFoundError(exe)
    evidence=paths.directory(evidence_dir)
    env=os.environ.copy()
    env.update(PYTHONUTF8='1',PYTHONIOENCODING='utf-8',PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD='1')
    # A free loopback bind is checked before spawning; no browser/profile is opened here.
    with socket.socket() as check:
        check.bind(('127.0.0.1',inspect_port))
    args=[str(exe),'--workspace',str(paths.workspace),'--runtime-root',str(paths.runtime),'--inspect-port',str(inspect_port)]
    record={'arguments':args,'started_at':time.time(),'runtime_root':str(paths.runtime),'inspect_port':inspect_port,
            'browser_launches':0,'screenshot':str(evidence/'desktop.png'),'status':'running'}
    output=(evidence/'desktop-stdout.txt').open('w',encoding='utf-8')
    errors=(evidence/'desktop-stderr.txt').open('w',encoding='utf-8')
    process=subprocess.Popen(args,cwd=exe.parent,env=env,stdout=output,stderr=errors,
                             creationflags=subprocess.CREATE_NO_WINDOW)
    record['desktop_pid']=process.pid
    owned_processes=[]
    opener=build_opener(ProxyHandler({}))
    endpoint=f'http://127.0.0.1:{inspect_port}'
    try:
        deadline=time.monotonic()+timeout
        last_error=None
        while time.monotonic()<deadline:
            if process.poll() is not None:
                raise RuntimeError(f'Desktop exited before CDP was ready: {process.returncode}')
            try:
                with opener.open(endpoint+'/json/list',timeout=1) as response:
                    targets=json.load(response)
                page_targets=[row for row in targets if row.get('type')=='page' and urlsplit(row.get('url','')).hostname in ('127.0.0.1','localhost')]
                if page_targets: break
            except Exception as exc: last_error=str(exc)
            time.sleep(.2)
        else:
            raise RuntimeError('WebView loopback CDP unavailable: '+str(last_error))
        rows=descendants(process_snapshot(env),process.pid)
        owned_processes=rows
        record['webview_processes']=verify_profile(rows,paths,paths.runtime/'webview')
        record['cdp_listeners']=verify_loopback_listener(inspect_port,env)
        record['targets']=[{k:(safe_url(v) if k in ('url','webSocketDebuggerUrl','devtoolsFrontendUrl') else v)
                            for k,v in row.items()} for row in page_targets]
        # Connect to the app's existing WebView; no chromium.launch/driver download.
        from playwright.sync_api import sync_playwright
        with sync_playwright() as playwright:
            browser=playwright.chromium.connect_over_cdp(endpoint,timeout=15000)
            pages=[page for context in browser.contexts for page in context.pages
                   if urlsplit(page.url).hostname in ('127.0.0.1','localhost')]
            if not pages: raise RuntimeError('CDP connected without the desktop page')
            page=pages[0]
            page.wait_for_load_state('domcontentloaded',timeout=15000)
            record['title']=page.title()
            record['page_url']=safe_url(page.url)
            record['viewport']=page.viewport_size
            page.screenshot(path=str(evidence/'desktop.png'),full_page=True)
            if interaction is not None:
                record['interaction']=interaction(page,record,evidence,paths)
            record['status']='captured'
            # Disconnect after capture. Closing a CDP connection must not launch anything.
        record['close_window_handles']=close_own_window(process.pid)
        process.wait(timeout=15)
        record['desktop_exit_code']=process.returncode
        deadline=time.monotonic()+8
        remaining=[]
        while time.monotonic()<deadline:
            live=process_snapshot(env)
            remaining=[row['ProcessId'] for row in matching_processes(live,owned_processes)]
            if not remaining: break
            time.sleep(.2)
        record['remaining_owned_pids']=remaining
        if remaining: raise RuntimeError('Owned processes remain after window close: '+str(remaining))
        record['status']='passed'
    except BaseException as exc:
        record['status']='failed'
        record['error']=str(exc)
        raise
    finally:
        if process.poll() is None:
            close_own_window(process.pid)
            try: process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.terminate()
                process.wait(timeout=10)
                record['forced_desktop_termination']=True
        output.close();errors.close()
        record['finished_at']=time.time()
        (evidence/'desktop-probe.json').write_text(json.dumps(record,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    return record


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--exe',required=True)
    parser.add_argument('--runtime-root',required=True)
    parser.add_argument('--evidence-dir',required=True)
    parser.add_argument('--inspect-port',type=int,required=True)
    args=parser.parse_args()
    if not 1<=args.inspect_port<=65535: parser.error('--inspect-port must be 1..65535')
    print(json.dumps(probe(args.exe,args.runtime_root,args.evidence_dir,args.inspect_port),ensure_ascii=False,indent=2))


if __name__=='__main__': main()
