#!/usr/bin/env python3
"""Prepare Immich paths/secrets, then configure its account and external library."""
import getpass
import argparse
import os
import runpy
import secrets
import subprocess
import time
import urllib.error
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
helpers = runpy.run_path(str(ROOT / 'scripts/arr-init.py'))
load_env, set_env, http, container_ip, amd_gpu = (
    helpers[k] for k in ('load_env', 'set_env', 'http', 'container_ip', 'amd_gpu'))


def prepare():
    env = load_env()
    for key, default in {
        'IMMICH_UPLOAD_DIR': str(Path(env['APPDATA_DIR']) / 'immich/upload'),
        'IMMICH_DB_PASSWORD': secrets.token_hex(32),
        'IMMICH_EMAIL': (env.get('JELLYFIN_USER') or getpass.getuser()) + '@homeserver.local',
        'IMMICH_PASSWORD': secrets.token_urlsafe(24),
    }.items():
        if not env.get(key):
            set_env(key, default)
    env = load_env()
    if not Path(env['PHOTOS_DIR']).is_dir():
        raise RuntimeError('PHOTOS_DIR is unavailable; mount the drive first')
    for path in [Path(env['IMMICH_UPLOAD_DIR'])] + [Path(env['APPDATA_DIR']) / 'immich' / name
                  for name in ('postgres', 'model-cache', 'cache', 'database-backups')]:
        path.mkdir(parents=True, exist_ok=True)
    print('Immich paths and private credentials prepared.')
    return env


def settings(config, env, drm='/sys/class/drm'):
    """Set, in Immich's own system config, the settings this repo keeps: the address, face recognition
    and OCR on, and video transcoding on the graphics chip in QSV_DEVICE (Quick Sync on Intel, VA-API on
    AMD) when the machine has one."""
    config['server']['externalDomain'] = 'https://photos.' + env['TS_TAILNET']
    for feature in ('facialRecognition', 'ocr'):
        config['machineLearning'][feature]['enabled'] = True
    device = env.get('QSV_DEVICE', '')
    if os.path.exists(device):
        # By node name (renderD129), which is all Immich takes. Left on "auto" it picks the highest
        # node, and with a second GPU that can be the wrong one: the transcode fails.
        config['ffmpeg'].update(accel='vaapi' if amd_gpu(device, drm) else 'qsv',
                                preferredHwDevice=os.path.realpath(device))
    return config


def configure():
    env = prepare()
    base = 'http://' + container_ip('immich-server') + ':2283/api'
    for attempt in range(60):
        try:
            http('GET', base + '/server/ping')
            break
        except (urllib.error.URLError, OSError):
            time.sleep(2)
    else:
        raise RuntimeError('Immich did not become ready')
    features = http('GET', base + '/server/features')
    if not features['passwordLogin']:
        raise RuntimeError('Password login is disabled; refusing to change existing authentication')
    # Only register on a fresh server. Existing credentials/accounts remain intact.
    config = http('GET', base + '/server/config')
    if not config['isInitialized']:
        http('POST', base + '/auth/admin-sign-up',
             {'email': env['IMMICH_EMAIL'], 'password': env['IMMICH_PASSWORD'], 'name': env.get('JELLYFIN_USER') or getpass.getuser()})
    auth = http('POST', base + '/auth/login',
                {'email': env['IMMICH_EMAIL'], 'password': env['IMMICH_PASSWORD']})
    headers = {'Authorization': 'Bearer ' + auth['accessToken']}
    http('PUT', base + '/system-config', settings(http('GET', base + '/system-config', headers=headers), env), headers)
    libraries = http('GET', base + '/libraries', headers=headers)
    library = next((x for x in libraries if x['ownerId'] == auth['userId']
                    and '/external/photos' in x.get('importPaths', [])), None)
    if not library:
        library = http('POST', base + '/libraries', {'ownerId': auth['userId'],
                       'name': 'Existing photos', 'importPaths': ['/external/photos'],
                       'exclusionPatterns': ['**/Thumbs.db', '**/.DS_Store']}, headers)
    validation = http('POST', base + '/libraries/' + library['id'] + '/validate',
                      {'importPaths': ['/external/photos']}, headers)
    if not validation.get('importPaths') or any(not result.get('isValid') for result in validation['importPaths']):
        raise RuntimeError('External library validation failed')
    http('POST', base + '/libraries/' + library['id'] + '/scan', headers=headers)
    print('Immich account ready; read-only external photo scan queued.')
    print('Login: IMMICH_EMAIL / IMMICH_PASSWORD in the private .env.')


def backup_config(script='backrest-photos.py'):
    """Run with Backrest stopped so its config cannot race this atomic update."""
    status = subprocess.run(['docker', 'inspect', 'backrest', '--format', '{{.State.Running}}'],
                            capture_output=True, text=True, check=True)
    if status.stdout.strip() == 'true':
        raise RuntimeError('Stop Backrest before updating its configuration')
    env = load_env()
    folder = Path(env['APPDATA_DIR']) / 'backrest/config'
    # What Backrest mounts: the drive script adds a plan for a folder of the owner's only if it is there.
    mounts = subprocess.run(['docker', 'inspect', 'backrest', '--format', '{{range .Mounts}}{{.Destination}}:{{end}}'],
                            capture_output=True, text=True, check=True).stdout.strip()
    # A person's own folders for the drive script's plans, beside what the project ships.
    own = ROOT / 'local/backup-drive.json'
    own = own.read_text() if own.exists() else '{}'
    subprocess.run(['docker', 'run', '--rm', '--user', '0', '--env', 'BACKREST_MOUNTS=' + mounts,
                    '--env', 'LOCAL_BACKUP_DRIVE=' + own,
                    '--volume', str(folder) + ':/config',
                    '--volume', str(ROOT / 'scripts' / script) + ':/configure.py:ro',
                    'python:3.13-alpine', 'python', '/configure.py'], check=True)



if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--prepare', action='store_true')
    parser.add_argument('--backup-config', action='store_true')
    parser.add_argument('--backup-drive-config', action='store_true')
    args = parser.parse_args()
    try:
        if args.prepare:
            prepare()
        elif args.backup_config:
            backup_config()
        elif args.backup_drive_config:
            backup_config('backrest-drive.py')
        else:
            configure()
    except Exception as error:
        # Never expose API responses or credential-bearing request details.
        raise SystemExit('Immich setup failed (' + type(error).__name__ + '). Check service readiness and configuration.')
