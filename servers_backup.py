#!/usr/bin/env python3
"""Nightly backup of the other servers: everything needed to rebuild them (system settings, apps, scripts,
service setups, Immich database). Not their big data folders (photos, media).

Runs as root on precision (root crontab, 00:30). Pulls each server over SSH/Tailscale with joseph's key and
`sudo rsync` on the far side. Result per server in /nas/Backup/servers/<name>/:
    files/        the backed-up folders under their original paths (files/etc, files/home/joseph, ...)
    etc.tar.gz    /etc with owners and permissions, to restore system settings exactly
    info/         packages.txt, services.txt, crontabs.txt, fstab.txt, disks.txt, docker.txt
    .deleted/     changed or deleted files, kept 30 days
Status for PapaBackup: /nas/Backup/servers/status.json.   usage: servers_backup.py [server ...]
"""
import datetime, json, os, shutil, subprocess, sys, time

ROOT = '/nas/Backup/servers'
KEY = '/home/joseph/.ssh/id_ed25519'
SSH = ['ssh', '-i', KEY, '-o', 'UserKnownHostsFile=/home/joseph/.ssh/known_hosts', '-o', 'BatchMode=yes',
       '-o', 'ConnectTimeout=20', '-o', 'ServerAliveInterval=30']
KEEP_DAYS = 30
COMMON_EXCLUDES = ['.cache/', '__pycache__/', 'node_modules/', '.venv/', 'venv/', '.local/share/Trash/', '.npm/',
                   '.vscode-server/', '.cursor-server/', '*.pyc', '*.log', '*.log.[0-9]*', '/home/*/snap/']

SERVERS = {
    'josephpi4': dict(host='joseph@josephpi4', desc='Raspberry Pi 4 - photo frame, monitor',
                      paths=['/etc', '/usr/local', '/root', '/home/joseph', '/home/jd8444'],
                      exclude=['/home/joseph/papaframe/cache/', '/home/joseph/papaframe/*.tmp', '/home/joseph/.codex/',
                               '/home/joseph/.dotnet/', '/home/*/.mozilla/', '/home/*/.config/chromium/']),
    'maxistreams': dict(host='joseph@100.88.249.69', desc="Maxime's streaming server",
                        paths=['/etc', '/usr/local', '/root', '/home/joseph', '/home/maxime'],
                        exclude=['/home/maxime/toolchains/', '/home/maxime/gbamedia-linux/',
                                 '/home/maxime/Streaming/output/', '/home/maxime/.dotnet/']),
    'didierhp': dict(host='joseph@100.90.117.15', desc="Didier's HP - Immich, file share",
                     paths=['/etc', '/usr/local', '/root', '/home/joseph'],
                     exclude=['/home/joseph/immich-app/postgres/', '/home/joseph/.claude/'],
                     immich_dumps='/mnt/data/immich_library/backups'),
    'pictureframedidier2': dict(host='joseph@100.125.163.42', desc="Didier's photo frame (Pi Zero W)",
                                paths=['/etc', '/usr/local', '/root', '/home/joseph'],
                                exclude=['/home/joseph/papaframe/frame_display.log*']),
}

INFO_SCRIPT = r'''
mkdir -p /tmp/srvinfo && cd /tmp/srvinfo && rm -f *.txt
{ echo "# $(hostname) - $(. /etc/os-release; echo $PRETTY_NAME) $(uname -m)"; echo "# Packages installed by hand. Reinstall with: sudo apt install -y \$(grep -v '^#' packages.txt)"; apt-mark showmanual; } > packages.txt
{ echo "# Custom service files (in /etc/systemd/system) and whether they are enabled"
  for f in /etc/systemd/system/*.service; do [ -L "$f" ] && continue; n=$(basename $f); echo "$n $(systemctl is-enabled $n 2>/dev/null) $(systemctl is-active $n 2>/dev/null)"; done
  echo; echo "# All enabled services"; systemctl list-unit-files --type=service --state=enabled --no-legend | awk '{print $1}'; } > services.txt
{ for u in root $(ls /home); do c=$(crontab -l -u $u 2>/dev/null); [ -n "$c" ] && { echo "### crontab of $u"; echo "$c"; echo; }; done; echo "### /etc/cron.d"; ls /etc/cron.d; } > crontabs.txt
cp /etc/fstab fstab.txt
{ lsblk -o NAME,SIZE,FSTYPE,LABEL,UUID,MOUNTPOINT; echo; df -h -x tmpfs -x devtmpfs -x squashfs -x overlay; echo; tailscale status --self --peers=false 2>/dev/null; ip -br addr; } > disks.txt
if command -v docker >/dev/null; then { docker ps -a --format '{{.Names}}  {{.Image}}  {{.Status}}'; echo; for c in $(docker ps -aq); do docker inspect -f '{{.Name}}: {{range .Mounts}}{{.Source}} -> {{.Destination}}; {{end}}' $c; done; } > docker.txt; fi
{ pip3 list --user 2>/dev/null; for v in /home/*/*/.venv; do [ -d "$v" ] && { echo "### $v"; "$v/bin/pip" freeze 2>/dev/null; }; done; } > python.txt
tar cf - *.txt
'''


def log(msg):
    print(f'{datetime.datetime.now():%F %T} {msg}', flush=True)


def run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


def backup(name, s):
    dest = os.path.join(ROOT, name)
    stamp = datetime.datetime.now().strftime('%Y-%m-%d_%H%M')
    os.makedirs(os.path.join(dest, 'files'), exist_ok=True)
    os.makedirs(os.path.join(dest, 'info'), exist_ok=True)
    os.chmod(dest, 0o700)
    host = s['host']
    t0 = time.time()

    r = run(SSH + [host, 'true'], timeout=60)
    if r.returncode:
        raise RuntimeError('cannot reach it: ' + (r.stderr.strip().splitlines() or ['no answer'])[-1])

    # 1. folders, under their original paths
    cmd = ['rsync', '-aHR', '--numeric-ids', '--delete', '--delete-excluded', '--stats', '--human-readable',
           '-e', ' '.join(SSH), '--rsync-path=sudo rsync',
           '--backup', f'--backup-dir={dest}/.deleted/{stamp}']
    cmd += [f'--exclude={e}' for e in COMMON_EXCLUDES + s.get('exclude', [])]
    cmd += [f'{host}:{p}' for p in s['paths']] + [os.path.join(dest, 'files') + '/']
    r = run(cmd, timeout=6 * 3600)
    stats = {k: v for k, v in (l.split(': ', 1) for l in r.stdout.splitlines() if ': ' in l)}
    # 23/24 = some files vanished or were unreadable (sockets, files changing): not a failure
    if r.returncode not in (0, 23, 24):
        raise RuntimeError(f'rsync failed ({r.returncode}): ' + r.stderr.strip()[-400:])
    warn = r.stderr.strip().splitlines()[-1] if r.returncode else ''

    # 2. /etc with owners and permissions
    with open(os.path.join(dest, 'etc.tar.gz.new'), 'wb') as f:
        r2 = subprocess.run(SSH + [host, 'sudo tar czf - --numeric-owner -C / etc 2>/dev/null'], stdout=f, timeout=1800)
    if os.path.getsize(os.path.join(dest, 'etc.tar.gz.new')) > 10000:
        os.replace(os.path.join(dest, 'etc.tar.gz.new'), os.path.join(dest, 'etc.tar.gz'))

    # 3. facts about the system
    p = subprocess.run(SSH + [host, 'sudo bash -s'], input=INFO_SCRIPT.encode(), capture_output=True, timeout=600)
    if p.stdout:
        subprocess.run(['tar', 'xf', '-', '-C', os.path.join(dest, 'info')], input=p.stdout)

    # 4. newest 2 Immich database dumps
    if s.get('immich_dumps'):
        d = s['immich_dumps']
        r3 = run(SSH + [host, f'ls -1 {d}/*.sql.gz 2>/dev/null | tail -2'])
        dumps = r3.stdout.split()
        if dumps:
            idir = os.path.join(dest, 'files', 'immich-db')
            os.makedirs(idir, exist_ok=True)
            r4 = run(['rsync', '-t', '-e', ' '.join(SSH), '--rsync-path=sudo rsync'] + [f'{host}:{x}' for x in dumps] + [idir + '/'],
                     timeout=3 * 3600)
            if r4.returncode:
                raise RuntimeError('copying the Immich database dumps failed: ' + r4.stderr.strip()[-300:])
            keep = {os.path.basename(x) for x in dumps}
            for f in os.listdir(idir):
                if f not in keep:
                    os.remove(os.path.join(idir, f))
        else:
            warn = 'no Immich database dump found'

    # 5. drop changed/deleted files older than KEEP_DAYS
    deleted = os.path.join(dest, '.deleted')
    if os.path.isdir(deleted):
        cutoff = time.time() - KEEP_DAYS * 86400
        for x in os.listdir(deleted):
            px = os.path.join(deleted, x)
            if os.path.getmtime(px) < cutoff:
                shutil.rmtree(px, ignore_errors=True)

    size = int(run(['du', '-sb', dest]).stdout.split()[0])
    return dict(ok=True, size=size, secs=int(time.time() - t0), warning=warn,
                copied=stats.get('Number of regular files transferred', '?'),
                copied_size=stats.get('Total transferred file size', '?'),
                files=stats.get('Number of files', '?').split(' ')[0])


def save(status, status_file):
    tmp = status_file + '.tmp'
    json.dump(status, open(tmp, 'w'), indent=1)
    os.chmod(tmp, 0o644)
    os.replace(tmp, status_file)


def main():
    names = [a for a in sys.argv[1:] if not a.startswith('-')] or list(SERVERS)
    os.makedirs(ROOT, exist_ok=True)
    os.chmod(ROOT, 0o755)
    status_file = os.path.join(ROOT, 'status.json')
    try:
        status = json.load(open(status_file))
    except Exception:
        status = {}
    failed = 0
    for name in names:
        s = SERVERS[name]
        log(f'{name}: starting')
        started = datetime.datetime.now().astimezone().isoformat(timespec='seconds')
        status.setdefault(name, {})['running_since'] = started
        save(status, status_file)
        try:
            res = backup(name, s)
            log(f"{name}: OK in {res['secs']} s, {res['copied']} files copied ({res['copied_size']}), {res['size'] / 1e9:.2f} GB in total"
                + (f" - note: {res['warning']}" if res['warning'] else ''))
        except Exception as e:
            failed += 1
            res = dict(ok=False, error=str(e))
            log(f'{name}: FAILED - {e}')
        prev = status.get(name, {})
        res.update(started=started, finished=datetime.datetime.now().astimezone().isoformat(timespec='seconds'),
                   desc=s['desc'])
        res['last_ok'] = res['finished'] if res['ok'] else prev.get('last_ok')
        status[name] = res
        save(status, status_file)
    guide = '/home/joseph/papabackup/SERVERS-RECOVERY.md'
    if os.path.exists(guide):
        shutil.copy(guide, os.path.join(ROOT, 'RESTORE-GUIDE.md'))
    sys.exit(1 if failed else 0)


if __name__ == '__main__':
    main()
