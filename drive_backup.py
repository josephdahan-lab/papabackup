#!/usr/bin/env python3
"""Back up the NAS to whichever backup drive is plugged in (recognised by its NTFS label).

  Media (Seagate 4 TB):  Pictures, Videos, Music, Immich database, HomeVideos/OldTapes, Backup, homeassistant,
                         backups (Vaultwarden), archive, .papaframe
  Home  (WD 4 TB):       HomeVideos, WorkVideos, Backup (includes precision's system backup and the other
                         servers), homeassistant, backups (Vaultwarden), archive, .papaframe, Didier/pictures

For each folder: copy new and changed files, and remove files that are gone from the NAS. Removed or replaced
files are not lost straight away: they move to .deleted/<date>/ on the drive (empty it when space runs low).
Afterwards, a random sample of files is re-read from the drive and compared to the NAS by checksum.
The drives are NTFS so Windows can read them too.  usage: drive_backup.py [LABEL] [--dry-run]
"""
import datetime, glob, hashlib, os, random, re, shutil, subprocess, sys, time

# Each backup drive is recognised by its NTFS label. Used by the PapaBackup web page too.
DRIVES = {
    'Media': dict(name='Seagate Expansion', size='4 TB', where='At home',
                  folders=[('Pictures', 'Pictures'), ('Videos', 'Videos'), ('Music', 'Music'), ('IMMICH', 'Immich'),
                           # the irreplaceable / small folders, so they are on both drives
                           ('HomeVideos/OldTapes', 'OldTapes'), ('Backup', 'Backup'), ('homeassistant', 'homeassistant'),
                           ('backups', 'backups'), ('archive', 'archive'), ('.papaframe', 'papaframe')]),
    'Home': dict(name='WD My Passport', size='4 TB', where='At home',
                 folders=[('HomeVideos', 'HomeVideos'), ('WorkVideos', 'WorkVideos'), ('Backup', 'Backup'),
                          ('homeassistant', 'homeassistant'), ('backups', 'backups'), ('archive', 'archive'),
                          ('.papaframe', 'papaframe'),
                          ('Didier/pictures', 'DidierPictures')]),   # copied nightly from didierhp (didier_pictures_sync.sh)
}
JOBS = {k: v['folders'] for k, v in DRIVES.items()}
NAS = '/nas'
LOGDIR = os.path.expanduser('~/.config/papabackup/drive-logs')
DRY = '--dry-run' in sys.argv
args = [a for a in sys.argv[1:] if not a.startswith('--')] if __name__ == '__main__' else []
STAMP = datetime.datetime.now().strftime('%Y-%m-%d_%H%M')
LOGF = None


def say(*a):
    line = ' '.join(str(x) for x in a)
    print(line, flush=True)
    if LOGF: LOGF.write(line + '\n'); LOGF.flush()


def sh(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


def find_drive():
    for label in (args or JOBS):
        dev = f'/dev/disk/by-label/{label}'
        if os.path.exists(dev):
            return label, os.path.realpath(dev)
    sys.exit('No backup drive found (looked for labels: ' + ', '.join(args or JOBS) + '). Is it plugged in?')


def mount(label, dev):
    cur = sh(['findmnt', '-n', '-o', 'TARGET,OPTIONS', dev]).stdout.split()
    if cur and 'rw' in cur[1].split(','):
        return cur[0]
    if cur:
        sh(['sudo', 'umount', dev])
    mnt = f'/mnt/backup-{label.lower()}'
    sh(['sudo', 'mkdir', '-p', mnt])
    r = sh(['sudo', 'mount', '-t', 'ntfs3', '-o', 'uid=1000,gid=1000,iocharset=utf8,noatime', dev, mnt])
    if r.returncode:
        sys.exit(f'Could not mount {dev}: {r.stderr.strip()} (if Windows was not shut down cleanly, run: sudo ntfsfix -d {dev})')
    return mnt


def immich_sources():
    # the two newest database dumps plus the compose file and restore scripts; old dumps are not kept on the drive
    dumps = sorted(glob.glob(f'{NAS}/immich/backups/immich-db-backup-*.sql.gz'))[-2:]
    return dumps + [p for p in (f'{NAS}/_config-backup-immich-app', f'{NAS}/immich-restore.sh', f'{NAS}/immich-precheck.sh') if os.path.exists(p)]


def rsync(src, dst, deleted_dir):
    cmd = ['sudo', 'nice', '-n', '10', 'ionice', '-c3', 'rsync', '-rt', '--modify-window=2', '--delete', '--delete-delay',
           '--exclude=.zfs', '--exclude=.Trash-*', '--exclude=@eaDir', '--exclude=.rsync-partial', '--info=stats2,progress0', '--human-readable']
    if deleted_dir:
        cmd += ['--backup', f'--backup-dir={deleted_dir}']
    if DRY:
        cmd.append('--dry-run')
    cmd += (src if isinstance(src, list) else [src.rstrip('/') + '/']) + [dst.rstrip('/') + '/']
    t0 = time.time()
    r = sh(cmd)
    stats = {k: v for k, v in re.findall(r'^(Number of regular files transferred|Number of deleted files|Total transferred file size|Total file size): (.+)$', r.stdout, re.M)}
    return r.returncode, stats, (r.stderr.strip().splitlines() or [''])[-3:], time.time() - t0


def sha(p):
    h = hashlib.sha256()
    with open(p, 'rb') as fh:
        for b in iter(lambda: fh.read(1 << 20), b''):
            h.update(b)
    return h.hexdigest()


def verify(pairs, n=150):
    files = []
    for src, dst in pairs:
        for dp, dn, fn in os.walk(dst):
            dn[:] = [d for d in dn if not d.startswith('.deleted')]
            files += [(os.path.join(src, os.path.relpath(os.path.join(dp, f), dst)), os.path.join(dp, f)) for f in fn]
    bad = 0
    for s, d in random.sample(files, min(n, len(files))):
        try:
            if sha(s) != sha(d):
                bad += 1; say(f'  MISMATCH: {d}')
        except OSError as e:
            bad += 1; say(f'  could not read: {d} ({e})')
    return min(n, len(files)), bad


def main():
    global LOGF
    label, dev = find_drive()
    mnt = mount(label, dev)
    os.makedirs(LOGDIR, exist_ok=True)
    LOGF = open(os.path.join(LOGDIR, f'{STAMP}-{label}.log'), 'w')
    disk = re.sub(r'\d+$', '', dev)
    say(f'Backup to "{label}" ({dev}, mounted at {mnt}) {"DRY RUN " if DRY else ""}started {STAMP}')
    smart = sh(['sudo', 'smartctl', '-H', '-A', '-d', 'sat', disk]).stdout
    if 'overall-health' in smart:
        attrs = {k: v for k, v in re.findall(r'^\s*\d+\s+(Reallocated_Sector_Ct|Current_Pending_Sector|Offline_Uncorrectable)\s.*?(\d+)\s*$', smart, re.M)}
        say('Drive health:', 'PASSED' if 'PASSED' in smart else 'CHECK!', attrs)
    else:
        say('Drive health: not available through this USB enclosure')
    deleted_root = os.path.join(mnt, '.deleted', STAMP)
    pairs, ok = [], True
    for src, name in JOBS[label]:
        dst = os.path.join(mnt, name)
        os.makedirs(dst, exist_ok=True)
        if src == 'IMMICH':
            code, st, err, secs = rsync(immich_sources(), dst, None)
        else:
            code, st, err, secs = rsync(os.path.join(NAS, src), dst, os.path.join(deleted_root, name))
            pairs.append((os.path.join(NAS, src), dst))
        ok &= code in (0, 24)          # 24 = a file vanished during the copy (normal on a live NAS)
        say(f'{name:12} {"ok" if code in (0, 24) else "FAILED (rsync " + str(code) + ")"} in {secs/60:.0f} min: '
            f'{st.get("Number of regular files transferred", "?")} files copied ({st.get("Total transferred file size", "?")}), '
            f'{st.get("Number of deleted files", "?")} removed, {st.get("Total file size", "?")} in total')
        if code not in (0, 24):
            say('   ', *err)
    if not DRY:
        n, bad = verify(pairs)
        say(f'Checked {n} random files against the NAS by checksum: {"all identical" if not bad else str(bad) + " PROBLEMS"}')
        ok &= not bad
        df = os.statvfs(mnt)
        free = df.f_bavail * df.f_frsize / 1e12
        dsize = sh(['du', '-sb', os.path.join(mnt, '.deleted')]).stdout.split()
        say(f'Free on drive: {free:.2f} TB; older versions kept in .deleted: {int(dsize[0]) / 1e9 if dsize else 0:.1f} GB')
        rb = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'RECOVERY.md')
        if os.path.exists(rb):
            shutil.copy(rb, os.path.join(mnt, 'RECOVERY.md'))
        with open(os.path.join(mnt, 'BACKUP-INFO.txt'), 'w') as fh:
            fh.write(f'Backup drive "{label}" of the NAS. Last backup: {STAMP} ({"OK" if ok else "with problems"}).\r\n'
                     f'Folders: {", ".join(n for _, n in JOBS[label])}.\r\n'
                     'Files deleted or replaced on the NAS since earlier backups are in the hidden .deleted folder, by date.\r\n')
    say('RESULT:', 'OK' if ok else 'PROBLEMS - see above')
    sys.exit(0 if ok else 1)


if __name__ == '__main__':
    main()
