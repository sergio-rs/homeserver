#!/usr/bin/env python3
"""Run Backrest's emulation plans and inspect/restore their snapshots on this host."""
import argparse
import base64
import json
from pathlib import Path
import runpy
import subprocess
import urllib.request

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['backup', 'status', 'snapshots', 'files', 'restore', 'enable'])
    parser.add_argument('plan', choices=['emulation-recovery', 'emulation-games'])
    parser.add_argument('--snapshot')
    parser.add_argument('--path')
    parser.add_argument('--target')
    args = parser.parse_args()
    env = runpy.run_path(str(ROOT / 'scripts/arr-init.py'))['load_env']()
    info = json.loads(subprocess.check_output(['docker', 'inspect', 'backrest']))[0]
    ip = next(n['IPAddress'] for n in info['NetworkSettings']['Networks'].values() if n.get('IPAddress'))
    auth = base64.b64encode((env['BACKREST_USER'] + ':' + env['BACKREST_PASSWORD']).encode()).decode()
    headers = {'Content-Type': 'application/json', 'Authorization': 'Basic ' + auth}
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    if args.action == 'enable':
        req = urllib.request.Request('http://' + ip + ':9898/v1.Backrest/GetConfig', data=b'{}', headers=headers)
        with opener.open(req, timeout=20) as response:
            config = json.load(response)
        plan = next(p for p in config['plans'] if p['id'] == args.plan)
        plan['schedule'] = {'maxFrequencyHours': 24, 'clock': 'CLOCK_LAST_RUN_TIME'}
        req = urllib.request.Request('http://' + ip + ':9898/v1.Backrest/SetConfig',
                                    data=json.dumps(config).encode(), headers=headers)
        with opener.open(req, timeout=20) as response:
            json.load(response)
        print('Enabled daily schedule:', args.plan)
        return
    if args.action == 'backup':
        method, payload = 'Backup', {'value': args.plan}
    elif args.action == 'status':
        method, payload = 'GetOperations', {'selector': {'planId': args.plan}, 'lastN': 20}
    elif args.action == 'snapshots':
        method, payload = 'ListSnapshots', {'repoId': 'media-drive', 'planId': args.plan}
    elif args.action == 'files':
        if not args.snapshot or not args.path or not args.path.startswith('/sources/emulation/'):
            parser.error('files requires --snapshot and --path beneath /sources/emulation/')
        method, payload = 'ListSnapshotFiles', {'repoId': 'media-drive',
                                               'snapshotId': args.snapshot, 'path': args.path}
    else:
        if not args.snapshot or not args.path or not args.target:
            parser.error('restore requires --snapshot, --path and --target')
        if not args.path.startswith('/sources/emulation/') or '..' in Path(args.path).parts:
            parser.error('restore source must be beneath /sources/emulation/')
        if not args.target.startswith('/restores/emulation-drill-') or '..' in Path(args.target).parts:
            parser.error('restore target must be a fresh /restores/emulation-drill-* path')
        local = Path(env['BACKUP_DIR']) / 'restores' / args.target.removeprefix('/restores/')
        if local.exists():
            parser.error('restore target already exists')
        method, payload = 'Restore', {'planId': args.plan, 'repoId': 'media-drive',
                                     'snapshotId': args.snapshot, 'path': args.path, 'target': args.target}
    request = urllib.request.Request('http://' + ip + ':9898/v1.Backrest/' + method,
                                     data=json.dumps(payload).encode(), headers=headers)
    # Backup's RPC waits for completion, rather than returning after enqueueing.
    # Large first backups can take several minutes; status calls remain short.
    with opener.open(request, timeout=3600 if args.action == 'backup' else 60) as response:
        print(json.dumps(json.load(response), indent=2))


if __name__ == '__main__':
    main()
