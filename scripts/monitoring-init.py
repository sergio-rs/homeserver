#!/usr/bin/env python3
"""Prepare private monitoring accounts and configure Beszel and Uptime Kuma."""
import getpass
import argparse
import json
import os
import re
import runpy
import secrets
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
m = runpy.run_path(str(ROOT / 'scripts/arr-init.py'))
CODE_NEEDED = 2  # scripts/monitoring-kuma.cjs's exit status when Kuma asks for a two-step code


def prepare():
    env = m['load_env']()
    for key, value in {'KUMA_USER': (env.get('JELLYFIN_USER') or getpass.getuser()),
                       'KUMA_PASSWORD': secrets.token_urlsafe(24),
                       'BESZEL_EMAIL': (env.get('IMMICH_EMAIL') or getpass.getuser() + '@homeserver.local'),
                       'BESZEL_PASSWORD': secrets.token_urlsafe(24)}.items():
        if not env.get(key):
            m['set_env'](key, value)
    for name in ('uptime-kuma', 'beszel/data', 'beszel/socket', 'beszel/agent'):
        (Path(env['APPDATA_DIR']) / name).mkdir(parents=True, exist_ok=True)
    # Prevent Docker from creating directories for missing secret file mounts.
    for name in ('key.pub', 'token'):
        path = Path(env['APPDATA_DIR']) / 'beszel/agent' / name
        if not path.exists():
            path.touch(mode=0o600)
    drive = Path(env['MEDIA_DRIVE'])
    # A media disk set up in fstab but not mounted: writing here would land on the main disk. A
    # server with one disk keeps MEDIA_DRIVE as a plain folder, and that's fine.
    in_fstab = any(line.split()[1:2] == [str(drive)] for line in Path('/etc/fstab').read_text().splitlines()
                   if line.strip() and not line.lstrip().startswith('#')) if Path('/etc/fstab').exists() else False
    if in_fstab and not drive.is_mount():
        raise RuntimeError(f'the media disk ({drive}) is not mounted: plug it in, or sudo mount {drive}')
    drive.mkdir(parents=True, exist_ok=True)
    (drive / '.beszel').mkdir(exist_ok=True)
    print('Monitoring folders and private credentials prepared.')


def beszel_alerts(threads):
    """Beszel's alerts for the host: {name: {'value': threshold, 'min': minutes over it}}.
    No Disk alert: free space is the network watch's (scripts/bootstrap-host.sh), which knows every
    mounted disk, and a failing disk is scripts/disk-health.py's."""
    return {
        # A slow leak shows days before a container's memory limit stops it.
        'Memory': {'value': 85, 'min': 10},
        # The hottest sensor. A laptop used as a server throttles near 95 °C; a fan full of dust gets here first.
        'Temperature': {'value': 85, 'min': 10},
        # The 15-minute load over one and a half times the CPU's threads: work is queuing, not a burst.
        'LoadAvg15': {'value': round(threads * 1.5), 'min': 10},
        # The agent stopped reporting, so the charts and the alerts above are blind.
        'Status': {'value': 0, 'min': 5},
    }


def beszel():
    env = m['load_env']()
    base = 'http://' + m['container_ip']('beszel') + ':8090'
    auth = m['http']('POST', base + '/api/collections/users/auth-with-password',
                     {'identity': env['BESZEL_EMAIL'], 'password': env['BESZEL_PASSWORD']})
    if auth['record'].get('role') != 'admin':
        # Beszel refuses to send a non-admin's alerts to a private address ("Only admins can send to
        # internal destinations"), and ntfy is one: the alerts fired and nothing reached the phone.
        # The account it makes from USER_EMAIL is a plain user, and also a superuser, who can change that.
        superuser = m['http']('POST', base + '/api/collections/_superusers/auth-with-password',
                              {'identity': env['BESZEL_EMAIL'], 'password': env['BESZEL_PASSWORD']})
        m['http']('PATCH', f"{base}/api/collections/users/records/{auth['record']['id']}", {'role': 'admin'},
                  {'Authorization': superuser['token']})
    headers = {'Authorization': auth['token']}
    def call(method, path, body=None):
        return m['http'](method, base + path, body, headers)
    systems = call('GET', '/api/collections/systems/records?perPage=200')['items']
    system = next((s for s in systems if s['host'] == '/beszel_socket/beszel.sock'), None)
    if system is None:
        system = call('POST', '/api/collections/systems/records',
                      {'name': 'Homeserver', 'host': '/beszel_socket/beszel.sock',
                       'port': '45876', 'users': [auth['record']['id']], 'status': 'pending'})
    fingerprints = call('GET', '/api/collections/fingerprints/records?perPage=200')['items']
    fingerprint = next((f for f in fingerprints if f['system'] == system['id']), None)
    if fingerprint is None:
        fingerprint = call('POST', '/api/collections/fingerprints/records',
                           {'system': system['id'], 'token': secrets.token_urlsafe(32)})
    folder = Path(env['APPDATA_DIR']) / 'beszel/agent'
    wanted = {'key.pub': call('GET', '/api/beszel/info')['key'] + '\n', 'token': fingerprint['token'] + '\n'}
    new = [name for name, value in wanted.items() if not (folder / name).exists() or (folder / name).read_text() != value]
    for filename in new:
        path = folder / filename
        path.write_text(wanted[filename])
        path.chmod(0o600)
    if new:
        # The agent reads both files once, when it starts, and on a first setup it started on empty
        # ones: it then refuses Beszel's key, and the page shows the server as down.
        subprocess.run(['docker', 'restart', 'beszel-agent'], check=True, stdout=subprocess.DEVNULL)
    # Alerts to the phone through ntfy (same network; Shoutrrr's ntfy URL).
    topic = env.get('NTFY_TOPIC') or 'homeserver'
    # Beszel's page makes this record the first time someone signs in. Before that there is none, and
    # Beszel fills a new one with its own defaults whatever is sent, so the hook goes in afterwards.
    settings = (call('GET', '/api/collections/user_settings/records?perPage=1')['items']
                or [call('POST', '/api/collections/user_settings/records', {'user': auth['record']['id']})])[0]
    hooks = settings['settings'].get('webhooks') or []
    hook = f'ntfy://ntfy:8080/{topic}?scheme=http'
    if hook not in hooks:
        # Replaces any other hook for the topic (an earlier run's, with other options), so one alert
        # doesn't arrive twice.
        kept = [h for h in hooks if not h.startswith(f'ntfy://ntfy:8080/{topic}?')]
        call('PATCH', f"/api/collections/user_settings/records/{settings['id']}",
             {'settings': {**settings['settings'], 'webhooks': [*kept, hook]}})
    alerts = call('GET', '/api/collections/alerts/records?perPage=200')['items']
    for name, wanted in beszel_alerts(os.cpu_count() or 1).items():
        alert = next((a for a in alerts if a['system'] == system['id'] and a['name'] == name), None)
        if alert is None:
            call('POST', '/api/collections/alerts/records',
                 {'user': auth['record']['id'], 'system': system['id'], 'name': name, **wanted})
        elif any(alert.get(k) != v for k, v in wanted.items()):
            call('PATCH', f"/api/collections/alerts/records/{alert['id']}", wanted)
    print('Beszel host registered; agent credentials saved privately; '
          'memory, temperature, load and "stopped reporting" alerts to ntfy.')


def kuma():
    env = m['load_env']()
    base = 'http://' + m['container_ip']('uptime-kuma') + ':3001'
    for attempt in range(45):
        try:
            result = m['http']('GET', base + '/socket.io/?EIO=4&transport=polling', timeout=3)
            if isinstance(result, str) and result.startswith('0{'):
                break
        except Exception:
            pass
        time.sleep(2)
    else:
        raise RuntimeError('Kuma Socket.IO endpoint did not become ready')
    # This server's own checks, added to the shared ones or laid over them by name (same format).
    own = ROOT / 'local/monitors.json'
    own = own.read_text() if own.exists() else '[]'
    # Addresses that differ per server (${NAME} in either file) come from .env.
    named = sorted(set(re.findall(r'\$\{([A-Z0-9_]+)\}',
                                  (ROOT / 'config/monitoring/monitors.json').read_text() + own)))
    # The apps of modules that are off get no check, or a new server's phone rings for each one.
    services = lambda *profile: set(subprocess.run(['docker', 'compose', *profile, 'config', '--services'], cwd=ROOT,
                                                   capture_output=True, text=True, check=True).stdout.split())
    off = ','.join(sorted(services('--profile', '*') - services()))
    command = ['docker', 'exec', '-e', 'KUMA_USER', '-e', 'KUMA_PASSWORD', '-e', 'KUMA_SESSION', '-e', 'KUMA_CODE',
               '-e', 'NTFY_TOPIC', '-e', 'OFF_SERVICES', '-e', 'LOCAL_MONITORS',
               *[arg for name in named for arg in ('-e', name)],
               'uptime-kuma', 'node', '/setup/monitoring-kuma.cjs']
    settings = {**os.environ, 'KUMA_USER': env['KUMA_USER'], 'KUMA_PASSWORD': env['KUMA_PASSWORD'],
                'KUMA_SESSION': env.get('KUMA_SESSION', ''), 'KUMA_CODE': '',
                'NTFY_TOPIC': env.get('NTFY_TOPIC') or 'homeserver', 'OFF_SERVICES': off,
                'LOCAL_MONITORS': own,
                **{name: env.get(name, '') for name in named}}
    status = kuma_setup(command, settings)
    if status == CODE_NEEDED:
        # An account with two-step verification: a person types the code once, and the session Kuma
        # gives back signs the next runs in (a deploy's, an agent's) until its password changes.
        if not sys.stdin.isatty():
            raise RuntimeError("Kuma's account has two-step verification, and its saved session is missing or "
                               'no longer valid: run `make monitoring-init` in a terminal and type the code '
                               'from your authenticator app. Later runs need no code')
        code = input('Two-step code for Uptime Kuma (the 6 digits in your authenticator app): ')
        status = kuma_setup(command, {**settings, 'KUMA_CODE': ''.join(code.split())})
    if status:
        raise RuntimeError('Kuma was not configured (the reason is on the line above)')


def kuma_setup(command, settings):
    """Runs Kuma's setup script and returns its exit status. The line with the session Kuma gave it
    goes to .env as soon as it comes, never to the screen."""
    with subprocess.Popen(command, env=settings, stdout=subprocess.PIPE, text=True) as process:
        for line in process.stdout:
            if line.startswith('KUMA_SESSION='):
                m['set_env']('KUMA_SESSION', line.split('=', 1)[1].strip())
            else:
                print(line, end='', flush=True)
    return process.returncode


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--prepare', action='store_true')
    args = parser.parse_args()
    try:
        if args.prepare:
            prepare()
        else:
            on = m['services_on']()  # uptime and metrics are extras of their own, each can be off
            if 'beszel' in on:
                beszel()
            if 'uptime-kuma' in on:
                kuma()
    except Exception as error:
        raise SystemExit(f'Monitoring setup failed: {error or type(error).__name__}')
