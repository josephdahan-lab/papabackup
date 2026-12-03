#!/usr/bin/env python3
"""Nightly copy of everything needed to rebuild precision (the server itself, not the NAS data).

Writes /nas/Backup/precision/ (root-only, mode 700):
  etc.tar.gz           all of /etc with owners and permissions (services, Samba, sanoid, fstab, sudoers, ...)
  home/                mirror of /home/joseph without caches and SDKs (apps, docker compose files, .env, scripts)
  jellyfin/            /var/lib/jellyfin (library database copied safely while running; trickplay previews left out)
  info/                crontabs, installed packages, disks and ZFS layout, docker containers, service list
  RECOVERY.md          step-by-step rebuild guide (copied from the PapaBackup folder)
Also /nas/Backup/precision-shared/ (owned by joseph): Jellyfin, info/ and RECOVERY.md for PapaBackup's Google Drive
job and its Recovery page.
The NAS's ZFS snapshots (30 daily, 6 monthly) keep older versions of all of this; the Media and Home backup
drives copy it together with the rest of /nas/Backup.  Run as root:  sudo python3 system_backup.py
"""
import datetime, os, shutil, sqlite3, subprocess, sys, tempfile, time

DEST = '/nas/Backup/precision'
HOME = '/home/joseph'
HERE = os.path.dirname(os.path.abspath(__file__))
HOME_EXCLUDES = ['.cache', '.gradle', 'android-sdk', '.npm', 'node_modules', '__pycache__', '.local/share/Trash',
                 '.android/cache', 'snap', '*.pyc',
                 # the vault has its own encrypted nightly backup; keep its live data and passphrase off plain copies
                 'vaultwarden/data', 'vaultwarden/.backup-passphrase']


def run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


def write(path, text):
    with open(path, 'w') as fh:
        fh.write(text)


def main():
    if os.geteuid() != 0:
        sys.exit('run as root')
    t0 = time.time()
    problems = []
    os.makedirs(DEST, exist_ok=True)
    os.chown(DEST, 0, 0)
    os.chmod(DEST, 0o700)
    info = os.path.join(DEST, 'info')
    os.makedirs(info, exist_ok=True)

    # /etc as a tarball so owners and modes survive copies to NTFS drives
    tmp = os.path.join(DEST, '.etc.tar.gz.tmp')
    r = run(['tar', '--numeric-owner', '--acls', '--xattrs', '-czf', tmp, '-C', '/', 'etc'])
    if r.returncode not in (0, 1):
        problems.append('etc: ' + r.stderr.strip()[-200:])
    else:
        os.replace(tmp, os.path.join(DEST, 'etc.tar.gz'))

    # home folder mirror
    cmd = ['rsync', '-aHAX', '--delete', '--delete-excluded'] + [f'--exclude={e}' for e in HOME_EXCLUDES] + \
          [HOME + '/', os.path.join(DEST, 'home') + '/']
    r = run(cmd)
    if r.returncode not in (0, 24):
        problems.append('home: ' + r.stderr.strip()[-200:])

    # Jellyfin: files, then a consistent copy of its SQLite database on top
    jf = os.path.join(DEST, 'jellyfin')
    r = run(['rsync', '-aHAX', '--delete', '--delete-excluded', '--exclude=data/trickplay', '--exclude=transcodes',
             '/var/lib/jellyfin/', jf + '/'])
    if r.returncode not in (0, 24):
        problems.append('jellyfin: ' + r.stderr.strip()[-200:])
    db = '/var/lib/jellyfin/data/jellyfin.db'
    if os.path.exists(db):
        try:
            with tempfile.NamedTemporaryFile(dir=os.path.join(jf, 'data'), delete=False) as t:
                tmpdb = t.name
            src, dst = sqlite3.connect(f'file:{db}?mode=ro', uri=True), sqlite3.connect(tmpdb)
            src.backup(dst); dst.close(); src.close()
            st = os.stat(db)
            os.chown(tmpdb, st.st_uid, st.st_gid)
            os.replace(tmpdb, os.path.join(jf, 'data', 'jellyfin.db'))
            for side in ('-wal', '-shm'):
                p = os.path.join(jf, 'data', 'jellyfin.db' + side)
                if os.path.exists(p):
                    os.remove(p)
        except Exception as e:
            problems.append(f'jellyfin db: {e}')

    # facts needed to rebuild
    write(os.path.join(info, 'crontab-joseph.txt'), run(['crontab', '-l', '-u', 'joseph']).stdout)
    write(os.path.join(info, 'crontab-root.txt'), run(['crontab', '-l']).stdout)
    write(os.path.join(info, 'apt-manual-packages.txt'), run(['apt-mark', 'showmanual']).stdout)
    write(os.path.join(info, 'dpkg-selections.txt'), run(['dpkg', '--get-selections']).stdout)
    write(os.path.join(info, 'apt-sources.txt'), run(['sh', '-c', 'cat /etc/apt/sources.list.d/* /etc/apt/sources.list 2>/dev/null']).stdout)
    write(os.path.join(info, 'snap-list.txt'), run(['snap', 'list']).stdout)
    write(os.path.join(info, 'pip-user-packages.txt'), run(['sudo', '-u', 'joseph', 'python3', '-m', 'pip', 'list', '--user', '--format=freeze']).stdout)
    write(os.path.join(info, 'disks.txt'), '\n\n'.join(run(c).stdout for c in (
        ['lsblk', '-o', 'NAME,SIZE,TYPE,FSTYPE,LABEL,UUID,MOUNTPOINT,MODEL'], ['zpool', 'status'], ['zpool', 'list'],
        ['zfs', 'list', '-o', 'name,used,avail,mountpoint,compression'], ['zfs', 'get', '-s', 'local', 'all'], ['df', '-h'])))
    write(os.path.join(info, 'docker.txt'), '\n\n'.join(run(c).stdout for c in (
        ['docker', 'ps', '-a', '--format', '{{.Names}}\t{{.Image}}\t{{.Status}}'],
        ['docker', 'inspect', '-f', '{{.Name}}  compose dir: {{index .Config.Labels "com.docker.compose.project.working_dir"}}  mounts: {{range .Mounts}}{{.Source}}:{{.Destination}} {{end}}',
         *run(['docker', 'ps', '-aq']).stdout.split()])))
    write(os.path.join(info, 'services.txt'), run(['systemctl', 'list-unit-files', '--state=enabled', '--no-legend']).stdout)
    write(os.path.join(info, 'network.txt'), run(['ip', '-br', 'addr']).stdout + '\n' + run(['tailscale', 'status']).stdout)
    write(os.path.join(info, 'git-repos.txt'), ''.join(
        f'{d}  {run(["git", "-C", d, "remote", "get-url", "origin"]).stdout.strip()}  '
        f'uncommitted files: {len(run(["git", "-C", d, "status", "--short"]).stdout.splitlines())}\n'
        for d in sorted(os.path.join(HOME, x) for x in os.listdir(HOME)) if os.path.isdir(os.path.join(d, '.git'))))

    kr = os.path.join(DEST, 'usr-share-keyrings')          # apt keys some package sources point to (not in /etc)
    os.makedirs(kr, exist_ok=True)
    for f in os.listdir('/usr/share/keyrings'):
        if not f.startswith(('ubuntu-', 'debian-')):
            shutil.copy2(os.path.join('/usr/share/keyrings', f), kr)

    rb = os.path.join(HERE, 'RECOVERY.md')
    if os.path.exists(rb):
        shutil.copy(rb, os.path.join(DEST, 'RECOVERY.md'))

    # A copy PapaBackup (user joseph) may read: Jellyfin for the Google Drive job, and the rebuild facts and guide
    # for the web page. Owned by joseph, mode 700; no /etc, no home folder secrets.
    shared = os.path.join(os.path.dirname(DEST), 'precision-shared')
    os.makedirs(shared, exist_ok=True)
    own = ['--chown=joseph:joseph', '--chmod=Du=rwx,Dgo=,Fu=rw,Fgo=']
    for src, dst in ((jf + '/', 'jellyfin/'), ('/etc/jellyfin/', 'etc-jellyfin/'), (info + '/', 'info/')):
        r = run(['rsync', '-rlt', '--delete'] + own + [src, os.path.join(shared, dst)])
        if r.returncode not in (0, 24):
            problems.append(f'shared {dst}: ' + r.stderr.strip()[-200:])
    if os.path.exists(rb):
        shutil.copy(rb, os.path.join(shared, 'RECOVERY.md'))
    run(['chown', '-R', 'joseph:joseph', shared]); os.chmod(shared, 0o700)

    secs = int(time.time() - t0)
    size = run(['du', '-sb', DEST]).stdout.split()[0]
    status = 'OK' if not problems else 'PROBLEMS: ' + ' | '.join(problems)
    line = f'{datetime.datetime.now().astimezone().isoformat(timespec="seconds")} {status} ({int(size) / 1e9:.1f} GB, {secs} s)'
    write(os.path.join(info, 'last-run.txt'), line + '\n')
    write(os.path.join(os.path.dirname(DEST), 'precision-last-run.txt'), line + '\n')   # readable by PapaBackup
    print(line, flush=True)
    sys.exit(0 if not problems else 1)


main()
