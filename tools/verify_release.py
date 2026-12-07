"""Audit exact desktop artifacts and their evidence bindings without running binaries.

This checks integrity and traceability, not the semantic truth of all G1 gates.
Missing delivery files or evidence are failures; --inventory-only still reports
them but is useful while preparing a release. No existing report is overwritten.
"""
from __future__ import annotations
import argparse
import hashlib
import json
import mmap
from pathlib import Path, PurePosixPath
import re
import sys
import zipfile
from datetime import datetime, timezone

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from runtime_paths import RuntimePaths

OLD_EXE_SHA256 = '817c50fd96f16592c01d719a8612170eeb4a41ee8b1f40d6bf4c883a6796c19e'
REQUIRED_GATES = [f'V{i:02}' for i in range(1, 10)] + [f'V{i:02}' for i in range(14, 24)]
REQUIRED_DOCS = ('docs/G1-使用说明.md', 'docs/runtime-paths.md', 'docs/G1-交付清单.md')
REQUIRED_TOOLS = ('tools/recompute_export.py', 'tools/restore_backup.py', 'tools/rebuild_series.py', 'tools/verify_release.py')
REQUIRED_SCENARIOS = ('scenarios/two_firm.json', 'scenarios/five_firm_cut85.json', 'scenarios/eight_firm.json',
                      'scenarios/acceptance-guide-cut85.json', 'scenarios/acceptance-budget-block.json',
                      'scenarios/acceptance-paid-received.json', 'scenarios/acceptance-late-chain.json')


def sha(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def hashed_mapping(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def safe_relative(root, relative):
    if not isinstance(relative, str) or not relative or '\\' in relative or ':' in relative:
        raise ValueError('invalid manifest member')
    pure = PurePosixPath(relative)
    if pure.is_absolute() or '..' in pure.parts:
        raise ValueError('unsafe manifest member')
    target = (root / relative).resolve()
    if not target.is_relative_to(root.resolve()):
        raise ValueError('manifest path escapes root')
    return target


class Audit:
    def __init__(self):
        self.checks = []

    def check(self, name, condition, **details):
        self.checks.append({'check': name, 'passed': bool(condition), **details})
        return bool(condition)

    def file(self, name, path, expected=None):
        exists = path.is_file()
        actual = sha(path) if exists else None
        self.check(name, exists and (expected is None or actual == expected), path=str(path), expected_sha256=expected, actual_sha256=actual)
        return actual


def verify(dist, paths, evidence_manifest=None, compare_worktree=False):
    audit = Audit()
    dist = paths.checked(dist)
    manifest_path = dist / 'build-manifest.json'
    manifest_hash = audit.file('build_manifest_exists', manifest_path)
    if manifest_hash is None:
        return {'status': 'incomplete', 'checks': audit.checks, 'failed_checks':['build_manifest_exists'], 'g1_completion': 'not_assessed'}
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    is_g11 = manifest.get('app_version') == '2.0.0-g1.1'
    required_gates = REQUIRED_GATES + ([f'T{i:02}' for i in range(1, 31)] if is_g11 else [])
    required_docs = REQUIRED_DOCS + (('docs/G1.1-使用说明.md', 'docs/G1.1-升级恢复.md',
        'docs/G1.1-策略规格.md', 'docs/G1.1-研究说明.md', 'docs/G1.1-连接契约.md',
        'docs/G1.1-交付清单.md') if is_g11 else ())
    audit.check('authorized_workspace', Path(manifest.get('workspace', '')).resolve() == paths.workspace)
    snapshot = paths.checked(manifest['source_snapshot'])
    source_manifest_path = snapshot / 'source-manifest.json'
    audit.check('source_manifest_hash_recorded', bool(re.fullmatch(r'[0-9a-f]{64}', manifest.get('source_manifest_sha256',''))))
    audit.file('source_snapshot_manifest', source_manifest_path, manifest.get('source_manifest_sha256'))
    source_manifest = json.loads(source_manifest_path.read_text(encoding='utf-8'))
    source_files = manifest.get('source_files', {})
    audit.check('source_manifests_agree', source_files == source_manifest.get('files') and bool(source_files))
    actual_source_files = {p.relative_to(snapshot).as_posix() for p in snapshot.rglob('*') if p.is_file() and p != source_manifest_path}
    audit.check('source_snapshot_exact_inventory', actual_source_files == set(source_files),
                missing=sorted(set(source_files) - actual_source_files), unexpected=sorted(actual_source_files - set(source_files)))
    for relative, expected in source_files.items():
        audit.check('source_hash_valid:' + relative, isinstance(expected,str) and bool(re.fullmatch(r'[0-9a-f]{64}',expected)))
        audit.file('source:' + relative, safe_relative(snapshot, relative), expected)
        if compare_worktree:
            audit.file('worktree_matches_release:' + relative, safe_relative(ROOT, relative), expected)
    artifacts = manifest.get('artifacts', {})
    audit.check('named_desktop_artifacts', set(artifacts) >= {'NegoAgent-v2.0.exe', 'NegoAgent-v2.0-check.exe'})
    artifact_hashes = {}
    for relative, expected in artifacts.items():
        artifact_hashes[relative] = audit.file('artifact:' + relative, safe_relative(dist, relative), expected)
    work = snapshot.parent
    archive_field = manifest.get('runtime_archive')
    archive = paths.checked((archive_field.get('path') if isinstance(archive_field, dict) else archive_field) or work / 'shell/runtime.zip')
    if isinstance(archive_field, dict):
        audit.check('runtime_archive_hash_fields_agree', archive_field.get('sha256') == manifest.get('runtime_sha256'))
    runtime_hash = audit.file('runtime_archive', archive, manifest.get('runtime_sha256'))
    if runtime_hash:
        payload = archive.read_bytes()
        with zipfile.ZipFile(archive) as bundle:
            names = bundle.namelist()
            audit.check('runtime_unique_members', len(names) == len(set(names)))
            for name in names:
                safe_relative(work / 'archive-projection', name)
            runtime_manifest = json.loads(bundle.read('runtime-manifest.json'))
            members = runtime_manifest.get('files', {})
            audit.check('runtime_version_matches_build', runtime_manifest.get('version') == manifest.get('app_version'))
            audit.check('runtime_manifest_exact_inventory', set(names) == set(members) | {'runtime-manifest.json'})
            for name, expected in members.items():
                raw = bundle.read(name)
                actual = hashlib.sha256(raw).hexdigest()
                audit.check('runtime_member:' + name, actual == expected, expected_sha256=expected, actual_sha256=actual)
                staged = safe_relative(work / 'backend/NegoBackend-v2', name)
                audit.file('runtime_staged:' + name, staged, expected)
                if name in source_files:
                    audit.check('runtime_asset_matches_frozen_source:' + name, actual == source_files[name])
            audit.check('runtime_backend_and_web_present', {'NegoBackend-v2.exe', 'web/v2.html', 'web/v2.js', 'web/v2.css'} <= set(members))
        for name in ('NegoAgent-v2.0.exe', 'NegoAgent-v2.0-check.exe'):
            executable = dist / name
            embedded = False
            if executable.is_file():
                with executable.open('rb') as file, mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as binary:
                    embedded = binary.find(payload) >= 0
            audit.check('exact_runtime_zip_embedded:' + name, embedded)
        del payload
    old_exe = paths.workspace / 'QuotaNegotiation.exe'
    audit.file('original_executable_preserved', old_exe, OLD_EXE_SHA256)
    delivered = manifest.get('delivery_files', {})
    audit.check('delivery_manifest_present', bool(delivered))
    actual_delivery={path.relative_to(dist).as_posix() for path in dist.rglob('*') if path.is_file() and path!=manifest_path}
    audit.check('delivery_exact_inventory',actual_delivery==set(delivered),
                missing=sorted(set(delivered)-actual_delivery),unexpected=sorted(actual_delivery-set(delivered)))
    for relative, expected in delivered.items():
        audit.file('delivery:' + relative, safe_relative(dist, relative), expected)
    # Self-contained source is used by recovery/recomputation tools and includes imports.
    bundle_source = dist / 'source'
    for relative, expected in source_files.items():
        audit.file('delivered_source:' + relative, safe_relative(bundle_source, relative), expected)
    for relative in (*required_docs, *REQUIRED_TOOLS, *REQUIRED_SCENARIOS):
        target = safe_relative(bundle_source, relative)
        audit.check('required_delivery:' + relative, target.is_file() and relative in source_files,
                    path=str(target), frozen_in_source_manifest=relative in source_files)
    audit.check('delivered_readme_entry', (dist / '使用说明.md').is_file() or (dist / 'docs/G1-使用说明.md').is_file())
    evidence_results = []
    if evidence_manifest is None:
        audit.check('evidence_manifest_provided', False, reason='No evidence can be attributed to this exact release yet')
    else:
        evidence_path = paths.checked(evidence_manifest)
        evidence_hash = audit.file('evidence_manifest', evidence_path)
        evidence = json.loads(evidence_path.read_text(encoding='utf-8'))
        expected_bindings = {'build_manifest_sha256': manifest_hash, 'artifact_sha256': artifacts.get('NegoAgent-v2.0.exe'),
                             'runtime_sha256': manifest.get('runtime_sha256'), 'source_files_sha256': hashed_mapping(source_files)}
        for key, expected in expected_bindings.items():
            audit.check('evidence_release_binding:' + key, evidence.get(key) == expected, expected=expected, actual=evidence.get(key))
        ids = set()
        for item in evidence.get('items', []):
            identity = item.get('id')
            audit.check('evidence_unique_id:' + str(identity), isinstance(identity, str) and bool(identity) and identity not in ids)
            ids.add(identity)
            path = paths.checked(item['path'])
            audit.check('evidence_hash_recorded:' + str(identity), isinstance(item.get('sha256'),str) and bool(re.fullmatch(r'[0-9a-f]{64}',item['sha256'])))
            audit.file('evidence_file:' + str(identity), path, item.get('sha256'))
            item_result = {'id': identity, 'kind': item.get('kind'), 'path': str(path), 'bound': False}
            if item.get('kind') in ('desktop', 'ui', 'offline_ui'):
                if path.suffix != '.json':
                    audit.check('desktop_report_is_json:' + str(identity), False)
                else:
                    observed = json.loads(path.read_text(encoding='utf-8'))
                    binding = observed.get('release_binding', observed)
                    command=observed.get('command',observed.get('arguments',[]))
                    observed_name=item.get('artifact_name') or observed.get('artifact_name') or (Path(command[0]).name if command else 'NegoAgent-v2.0.exe')
                    expected_artifact=artifacts.get(observed_name)
                    good = bool(expected_artifact) and binding.get('artifact_sha256', binding.get('exe_sha256')) == expected_artifact and binding.get('build_manifest_sha256') == manifest_hash and binding.get('runtime_sha256') == manifest.get('runtime_sha256')
                    audit.check('desktop_observed_artifact_binding:' + str(identity), good)
                    audit.check('desktop_observed_success:' + str(identity), observed.get('status') in ('passed', 'captured', 'completed', 'verified'))
                    audit.check('desktop_observed_artifact_unchanged:' + str(identity), observed.get('artifact_unchanged') is True)
                    item_result['bound'] = good
                    item_result['artifact_name']=observed_name
                    item_result['acceptance_variant']=observed_name.endswith('-acceptance.exe')
            elif item.get('source_files'):
                same = all(source_files.get(name) == value for name, value in item['source_files'].items())
                audit.check('automated_evidence_source_binding:' + str(identity), same)
                item_result['bound'] = same
            else:
                audit.check('automated_evidence_source_binding:' + str(identity), False, reason='Record actual tested source hashes; a filename is insufficient')
            evidence_results.append(item_result)
        audit.check('observed_desktop_evidence_present', any(item['kind'] == 'desktop' and item['bound'] for item in evidence_results))
        gates = evidence.get('gates', {})
        for gate in required_gates:
            row = gates.get(gate, {})
            refs = row.get('evidence_ids', [])
            audit.check('gate_evidence_references:' + gate, row.get('status') == 'passed' and bool(refs) and all(ref in ids for ref in refs),
                        status=row.get('status', 'missing'), evidence_ids=refs,
                        semantic_review='Required separately; matching hashes cannot prove behavioral coverage')
    failed = [row['check'] for row in audit.checks if not row['passed']]
    return {'format': 'nego_release_integrity_v1', 'status': 'verified_integrity_and_bindings' if not failed else 'incomplete',
            'timestamp': datetime.now(timezone.utc).isoformat(), 'dist': str(dist), 'build_manifest_sha256': manifest_hash,
            'app_version': manifest.get('app_version'), 'git_base': manifest.get('git_base'), 'artifacts': artifact_hashes,
            'runtime_sha256': runtime_hash, 'source_files_sha256': hashed_mapping(source_files),
            'checks': audit.checks, 'failed_checks': failed, 'evidence': evidence_results,
            'g1_completion': 'not_assessed; requires independent requirement-by-requirement review of the evidence contents'}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dist', type=Path, required=True)
    parser.add_argument('--evidence-manifest', type=Path)
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument('--compare-worktree', action='store_true')
    parser.add_argument('--inventory-only', action='store_true', help='Return inventory even while incomplete; report status remains incomplete')
    args = parser.parse_args(argv)
    paths = RuntimePaths.create().activate()
    report = paths.checked(args.report)
    if report.exists():
        raise FileExistsError(report)
    result = verify(args.dist, paths, args.evidence_manifest, args.compare_worktree)
    paths.directory(report.parent)
    report.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    print(json.dumps({'status': result['status'], 'report': str(report), 'failed_checks': result.get('failed_checks', []),
                      'g1_completion': result['g1_completion']}, ensure_ascii=False))
    return 0 if not result.get('failed_checks') or args.inventory_only else 1


if __name__ == '__main__':
    raise SystemExit(main())
