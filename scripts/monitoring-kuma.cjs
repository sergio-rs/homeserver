// Runs inside the pinned Kuma image using its bundled Socket.IO client.
const fs = require('node:fs');
const crypto = require('node:crypto');
const failure = (message, exitCode = 1) => Object.assign(new Error(message), {exitCode});
// Signs the socket in and returns the session to keep, if Kuma gave a new one. An account with
// two-step verification asks for a code from the authenticator app on every password sign-in, and
// no one is there to type it when a deploy or an agent runs this. So the first run, in a terminal,
// takes the code (KUMA_CODE) and keeps the session Kuma answers with (KUMA_SESSION in .env): the
// token a browser keeps for "remember me", which signs in without a code until the password changes.
async function signIn(call, env, needsSetup = () => false) {
    if (env.KUMA_SESSION && (await call('loginByToken', env.KUMA_SESSION)).ok) return null;
    const credentials = { username: env.KUMA_USER, password: env.KUMA_PASSWORD };
    let login = await call('login', credentials);
    if (!login.ok && needsSetup()) {
        const setup = await call('setup', credentials.username, credentials.password);
        if (!setup.ok) throw failure('Account initialization failed');
        login = await call('login', credentials);
    }
    if (login.tokenRequired) {
        if (!env.KUMA_CODE) throw failure('two-step code needed', 2);
        login = await call('login', {...credentials, token: env.KUMA_CODE});
        // Kuma takes each code once: the one just used to sign in on its page is refused here.
        if (!login.ok) throw failure('two-step code not accepted (a code works once: wait for the next one and run this again)');
    }
    if (!login.ok) throw failure(login.msg === 'authIncorrectCreds'
        ? 'wrong user or password (KUMA_USER and KUMA_PASSWORD in .env)' : 'Login failed');
    return login.token || null;
}
// tests/test_monitoring_init.py loads this file for signIn alone, outside the image.
if (require.main !== module) {
    module.exports = {signIn};
    return;
}
const { io } = require('/app/node_modules/socket.io-client');
const socket = io('http://127.0.0.1:3001', { autoConnect: false, reconnection: false });
let needsSetup = false;
let monitors = {};
let notifications = [];
socket.on('setup', () => { needsSetup = true; });
socket.on('monitorList', (list) => { monitors = list; });
socket.on('notificationList', (list) => { notifications = list; });
const call = (event, ...args) => new Promise((resolve, reject) => {
    socket.timeout(20000).emit(event, ...args, (error, result) => {
        if (error) reject(new Error('Socket request timed out'));
        else resolve(result);
    });
});
async function main() {
    await new Promise((resolve, reject) => {
        socket.once('connect', resolve);
        socket.once('connect_error', reject);
        socket.connect();
    });
    const credentials = { username: process.env.KUMA_USER, password: process.env.KUMA_PASSWORD };
    const session = await signIn(call, process.env, () => needsSetup);
    // For monitoring-init.py, which reads this line, saves it in .env and shows it to no one.
    if (session) console.log('KUMA_SESSION=' + session);
    // No DNS cache (nscd, on by default in Kuma 2's image, keeps a name an hour): a recreated
    // container gets a new IP, and Kuma keeps checking the old one for five minutes, so an ordinary
    // deploy restart rings the phone. Docker's DNS is local and quick.
    const general = await call('getSettings');
    if (!general.ok) throw new Error('Could not read settings');
    if (general.data.nscd !== false) {
        const saved = await call('setSettings', {...general.data, nscd: false}, credentials.password);
        if (!saved.ok) throw new Error('Could not turn off the DNS cache');
        console.log('Kuma DNS cache (nscd) turned off.');
    }
    const list = await call('getMonitorList');
    if (!list.ok) throw new Error('Could not read monitors');
    if (process.argv.includes('--report')) {
        for (const monitor of Object.values(monitors)) {
            const result = await call('getMonitorBeats', monitor.id, 1);
            const beats = result.data || [];
            console.log(JSON.stringify({name: monitor.name, active: monitor.active,
                latest: beats.at(-1) ? {status: beats.at(-1).status, time: beats.at(-1).time} : null}));
        }
        return;
    }
    // Two phone channels on the ntfy topic, worded alike: urgent (a down check rings at 5) for
    // what stops playback, normal (4) for the rest. "Back" messages are quiet (2). The title says
    // which service and the message what stops working (the check's description, from monitors.json).
    const title = '{% if heartbeatJSON.status == 0 %}{{ name }} is down{% else %}{{ name }} is back{% endif %}';
    const body = '{% if heartbeatJSON.status == 0 %}{{ monitorJSON.description }} Docker usually restarts it'
        + ' within minutes{% if heartbeatJSON.msg contains "EHOSTUNREACH" %} (its container isn\'t running)'
        + '{% elsif heartbeatJSON.msg contains "ECONNREFUSED" %} (it\'s starting or stopped)'
        + '{% elsif heartbeatJSON.msg contains "timeout" %} (it doesn\'t answer){% endif %}.'
        + '{% else %}It answers again.{% endif %}';
    const channel = (name, down) => ({name, type: 'ntfy', isDefault: down === 4, applyExisting: false,
        ntfyserverurl: 'http://ntfy:8080', ntfytopic: process.env.NTFY_TOPIC || 'homeserver',
        ntfyPriority: 2, ntfyPriorityDown: down, ntfyAuthenticationMethod: 'none',
        ntfyUseTemplate: true, ntfyCustomTitle: title, ntfyCustomMessage: body});
    const ids = {};
    for (const [key, wanted] of [['normal', channel('Phone (ntfy)', 4)], ['urgent', channel('Phone (ntfy, urgent)', 5)]]) {
        const known = notifications.find(n => n.name === wanted.name);
        const saved = await call('addNotification', wanted, known ? known.id : null);
        if (!saved.ok) throw new Error('Notification setup failed');
        ids[key] = known ? known.id : saved.id;
    }
    const phone = channel('Phone (ntfy)', 4);
    // ${NAME} in a check's address comes from .env (monitoring-init passes it); unset, the check is left out.
    const desired = JSON.parse(fs.readFileSync('/setup/monitors.json', 'utf8'));
    // This server's own checks (local/monitors.json, which monitoring-init passes): each is added
    // after the shared ones, or laid over the shared check of the same name.
    for (const own of JSON.parse(process.env.LOCAL_MONITORS || '[]')) {
        const shared = desired.find(t => t.name === own.name);
        if (shared) Object.assign(shared, own);
        else desired.push(own);
    }
    const off = new Set((process.env.OFF_SERVICES || '').split(',').filter(Boolean));
    let checks = 0;
    for (const target of desired) {
        if (target.url && /\$\{/.test(target.url)) {
            target.url = target.url.replace(/\$\{([A-Z0-9_]+)\}/g, (_, name) => process.env[name] || '${' + name + '}');
            if (/\$\{/.test(target.url)) continue;
        }
        const {was, about, urgent, retired, statusGroup, push, ...fields} = target;
        // A push monitor ("push": true) has no address: the deploy and the mount watch report to it
        // (scripts/kuma_push.py), with a token both sides derive from its name and the Kuma password.
        // It sends no alert of its own, as those scripts already do, and counts as down after its
        // "interval" without a push (longer than the timers' cadence: tests/test_kuma_push.py). Its
        // statusGroup keeps it off the Server group, so it stays out of the public site's server light.
        if (push) Object.assign(fields, {type: 'push', retryInterval: fields.interval, maxretries: 0,
            pushToken: crypto.createHash('sha256').update('kuma-push:' + target.name + ':' + credentials.password)
                .digest('hex').slice(0, 32)});
        const existing = Object.values(monitors).find(m => m.name === target.name || (was && m.name === was));
        // A service that was removed, or whose module is off: its check goes too, or it would alert that it's down.
        if (retired || (target.url && off.has(new URL(target.url).hostname))) {
            if (existing) {
                const deleted = await call('deleteMonitor', existing.id);
                if (!deleted.ok) throw new Error('Monitor removal failed: ' + target.name);
                console.log('Monitor removed: ' + target.name);
            }
            continue;
        }
        // A check counts as down after ~5 minutes of failing (a deploy or a restart takes less).
        const settings = {interval: 60, retryInterval: 60, maxretries: 4, ...fields, description: about || '',
            notificationIDList: push ? {} : {[ids.normal]: !urgent, [ids.urgent]: !!urgent}};
        checks++;
        if (existing) {
            const full = await call('getMonitor', existing.id);
            const edited = await call('editMonitor', {...full.monitor, ...settings});
            if (!edited.ok) throw new Error('Monitor update failed: ' + target.name);
            continue;
        }
        const created = await call('add', {type: 'http', method: 'GET',
            timeout: 10, ...settings,
            resendInterval: 0, accepted_statuscodes: ['200-299'],
            maxredirects: 10, parent: null,
            upsideDown: false, ignoreTls: false, active: true, conditions: [],
            kafkaProducerBrokers: [], kafkaProducerSaslOptions: {}, rabbitmqNodes: []});
        if (!created.ok) throw new Error('Monitor creation failed: ' + target.name);
        console.log('Monitor configured: ' + target.name);
    }
    // Public status pages (tailnet-only, like Kuma), saved whole each time (their groups are replaced):
    // - outside: only the ntfy check. A watcher outside the server reads ntfy's state from it
    //   instead of having a route to ntfy, which has no login.
    // - site: every check, in the group Server, or in the group a check names with "statusGroup"
    //   (a device that isn't this server), for a page or script that shows the server's state.
    await call('getMonitorList');  // the monitorList event refreshes `monitors`, new ones included
    const byName = name => Object.values(monitors).find(m => m.name === name);
    const watched = byName('Notifications');
    if (!watched) throw new Error('No monitor named Notifications');
    const apart = desired.filter(t => t.statusGroup).map(t => ({name: t.statusGroup, monitor: byName(t.name)}))
        .filter(group => group.monitor);
    const own = Object.values(monitors).filter(m => m.active && !apart.some(group => group.monitor === m))
        .map(m => ({id: m.id}));
    const pages = [
        {slug: 'outside', title: 'Outside watch', groups: [{name: 'Server', monitorList: [{id: watched.id}]}]},
        {slug: 'site', title: 'Status feed', groups: [{name: 'Server', monitorList: own},
            ...apart.map(group => ({name: group.name, monitorList: [{id: group.monitor.id}]}))]},
    ];
    for (const wanted of pages) {
        let page = await call('getStatusPage', wanted.slug);
        if (!page.ok) {
            const added = await call('addStatusPage', wanted.title, wanted.slug);
            if (!added.ok) throw new Error('Status page creation failed: ' + wanted.slug);
            page = await call('getStatusPage', wanted.slug);
            if (!page.ok) throw new Error('Status page not found after creating it: ' + wanted.slug);
        }
        const savedPage = await call('saveStatusPage', wanted.slug,
            {...page.config, analyticsType: page.config.analyticsType ?? null}, page.config.icon || '',
            wanted.groups);
        if (!savedPage.ok) throw new Error('Status page update failed: ' + wanted.slug);
    }
    console.log('Kuma configured: ' + checks + ' service checks, alerts to ntfy topic ' + phone.ntfytopic + '.');
}
main().catch(error => {
    // Do not print response bodies, account passwords or two-step codes.
    // Status 2: a two-step code is needed, and monitoring-init.py asks for it or says how to give it.
    console.error(error.exitCode === 2 ? 'Kuma asks for a two-step code.' : 'Kuma setup failed: ' + error.message);
    process.exitCode = error.exitCode || 1;
}).finally(() => socket.disconnect());
