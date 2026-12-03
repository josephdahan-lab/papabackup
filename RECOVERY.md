# Rebuilding precision

precision is the home server (Dell Precision, Ubuntu 24.04, IP 192.168.1.21 by DHCP, Tailscale 100.x).
It has two parts that fail separately:

| Part | Disk | Holds |
|---|---|---|
| **System** | Samsung 512 GB NVMe (LVM: `/` 100 GB, `/home` 374 GB) | Ubuntu, apps in /home/joseph, Docker, Jellyfin, the Immich database |
| **NAS** | Toshiba 14 TB, ZFS pool `nas`, mounted at `/nas` (single disk, no mirror) | Pictures, Videos, Music, HomeVideos, WorkVideos, Backup, immich, homeassistant, backups |

## Where the backups are

| Backup | Location | Made by |
|---|---|---|
| **System backup** (`/etc`, `/home/joseph`, Jellyfin, package lists, disk layout, crontabs, docker info) | `/nas/Backup/precision/` (root-only), and on the **Media** and **Home** drives under `Backup/precision/` | `papabackup/system_backup.py`, root crontab, nightly 01:30 |
| Older versions of everything on the NAS | ZFS snapshots: 24 hourly, 30 daily, 6 monthly (`ls /nas/.zfs/snapshot`) | sanoid |
| Pictures, Videos, Music, Immich DB, OldTapes, Backup, homeassistant, backups, archive, .papaframe | **Media** drive (Seagate 4 TB, NTFS) | PapaBackup → Backup Drives |
| HomeVideos, WorkVideos, Backup, homeassistant, backups, archive, .papaframe | **Home** drive (WD 4 TB, NTFS) | PapaBackup → Backup Drives |
| Didier's pictures (copied from didierhp, 02:00-05:00 Paris time each night) | `/nas/Didier/pictures/` and the **Home** drive | `papabackup/didier_pictures_sync.sh`, systemd timer `didier-pictures.timer` |
| The other servers (josephpi4, maxistreams, didierhp, pictureframedidier2) | `/nas/Backup/servers/`, so also on both drives. Their own guide: PapaBackup → Recovery guide → Other servers | `papabackup/servers_backup.py`, root crontab, nightly 00:30 |
| Immich database dumps | `/nas/immich/backups/` (daily) and on the Media drive | Immich itself |
| Vaultwarden vault | `/nas/backups/vaultwarden/` (30 days) and encrypted on Google Drive `papabackup/vaultwarden/encrypted` | `vaultwarden/backup.sh`, nightly 02:30 |
| App source code | GitHub `josephdahan-lab/papa*` (uncommitted changes are only in the system backup) | you |

All backup drives are NTFS: they open on Windows and on Linux (`sudo mount -t ntfs3 /dev/sdX1 /mnt/x`).

**Keep outside precision** (on paper or in a second password manager, not only in Vaultwarden):

- the Vaultwarden backup passphrase (file `vaultwarden/.backup-passphrase`; it is deliberately *not* in the system backup)
- the Vaultwarden master password
- Google, GitHub and Tailscale logins

---

## Case 1 — the NVMe (system disk) died, the NAS disk is fine

1. **Install Ubuntu 24.04 Server** on the new disk. User `joseph`, hostname `precision`, enable OpenSSH.
2. **Bring the NAS back** (data is untouched):
    ```bash
    sudo apt install -y zfsutils-linux
    sudo zpool import -f nas          # mounts at /nas
    zfs list
    ```

3. **Unpack the system backup** to a work folder:
    ```bash
    sudo mkdir /root/restore && cd /root/restore
    sudo tar --numeric-owner -xzf /nas/Backup/precision/etc.tar.gz      # -> /root/restore/etc
    sudo cat /nas/Backup/precision/info/apt-manual-packages.txt | head
    ```
    If the NAS disk is also gone, use the Media or Home drive: `Backup/precision/`.

4. **Package sources and keys** (Docker, Jellyfin, Tailscale, NodeSource, GitHub CLI), then the packages:
    ```bash
    sudo cp -a etc/apt/sources.list.d/* /etc/apt/sources.list.d/
    sudo mkdir -p /etc/apt/keyrings && sudo cp -a etc/apt/keyrings/* /etc/apt/keyrings/
    sudo cp -a /nas/Backup/precision/usr-share-keyrings/* /usr/share/keyrings/   # Tailscale, NodeSource, Claude keys
    sudo apt update
    sudo xargs -a /nas/Backup/precision/info/apt-manual-packages.txt apt-get install -y --ignore-missing
    ```

5. **Home folder** (apps, docker compose files and `.env`, scripts):
    ```bash
    sudo rsync -aHAX /nas/Backup/precision/home/ /home/joseph/
    sudo chown -R joseph:joseph /home/joseph
    ```
    Then restore the Vaultwarden data from its own backup (step 9).

6. **Config files** — copy these from `/root/restore/etc/` to `/etc/` (don't copy all of /etc: fstab, netplan and machine-id belong to the new install):
    - `systemd/system/papa*.service`, `papa*.timer`, `glances.service`, `itco-watchdog.service`, `nic-offload-off.service`
    - `samba/smb.conf` (the `[nas]` share), `sanoid/sanoid.conf`, `smartd.conf`, `zfs/zed.d/zed.rc`
    - `sudoers.d/joseph`, `sudoers.d/joseph-nopasswd` (check with `sudo visudo -c`)
    - `fail2ban/` (jail settings), `ssh/sshd_config` and `ssh/ssh_host_*` (so clients don't warn about a new key)
    - `jellyfin/` (`/etc/jellyfin`)

    Then reload systemd and start the services:

    ```bash
    sudo systemctl daemon-reload
    sudo systemctl enable --now papabackup papabookmarks papamonitor papamonitor-web papastreams papastuff glances \
         papawatchdog.timer papabookmarks-watchdog.timer smbd nmbd smartmontools sanoid.timer fail2ban
    ```

7. **Crontabs**:
    ```bash
    crontab /nas/Backup/precision/info/crontab-joseph.txt
    sudo crontab /nas/Backup/precision/info/crontab-root.txt
    ```

8. **Jellyfin**:
    ```bash
    sudo systemctl stop jellyfin
    sudo rsync -aHAX /nas/Backup/precision/jellyfin/ /var/lib/jellyfin/
    sudo chown -R jellyfin:jellyfin /var/lib/jellyfin
    sudo systemctl start jellyfin
    ```
    Video previews (trickplay) are rebuilt by Jellyfin's scheduled task.

9. **Docker apps** (`sudo usermod -aG docker joseph`, log out and in):
    - **Vaultwarden**: unpack the newest `/nas/backups/vaultwarden/vaultwarden-*.tar.gz` into `/home/joseph/` (it holds `vaultwarden/data` and the compose file), then `cd ~/vaultwarden && docker compose up -d`. Put the passphrase back in `~/vaultwarden/.backup-passphrase` (mode 600).
    - **Home Assistant**: config is on the NAS (`/nas/homeassistant/config`): `cd ~/homeassistant && docker compose up -d`.
    - **Immich**: the photos are on the NAS; only the database needs restoring. DB user is `joseph`, database `immich` (see `~/immich-app/.env`).
        ```bash
        cd ~/immich-app
        sudo mkdir -p /srv/immich-postgres
        docker compose pull && docker compose create
        docker start immich_postgres && sleep 15
        DUMP=$(ls -t /nas/immich/backups/immich-db-backup-*.sql.gz | head -1)
        gunzip --stdout "$DUMP" \
          | sed "s/SELECT pg_catalog.set_config('search_path', '', false);/SELECT pg_catalog.set_config('search_path', 'public, pg_catalog', true);/g" \
          | docker exec -i immich_postgres psql --dbname=postgres --username=joseph
        docker compose up -d
        ```
        Thumbnails and transcoded videos in `/nas/immich` survive; if they are missing Immich rebuilds them (Administration → Jobs).

10. **Tailscale**: `sudo tailscale up` and sign in. **Google Drive** for PapaBackup: `rclone config` (remote `gdrive`).
11. **Check**: `systemctl --failed`, `docker ps`, open PapaStuff, PapaBackup (port 9999), Immich, Jellyfin, Home Assistant.

## Case 2 — the Toshiba (NAS disk) died, the system is fine

1. Install the new disk and create the pool with the same name and mount point:
    ```bash
    sudo zpool create -o ashift=12 -O compression=lz4 -O atime=off -O mountpoint=/nas nas /dev/disk/by-id/ata-NEW_DISK
    sudo zfs create nas/Pictures; sudo zfs create nas/immich; sudo zfs create nas/homeassistant
    ```
    (Old layout and settings: `Backup/precision/info/disks.txt`.)

2. Stop the apps that write to /nas: `docker stop immich_server homeassistant; sudo systemctl stop jellyfin papastreams`.
3. Copy back from the drives (mount each one, e.g. `sudo mount -t ntfs3 /dev/disk/by-label/Media /mnt/media`):
    - **Media** → `/nas/Pictures`, `/nas/Videos`, `/nas/Music`; Immich dumps → `/nas/immich/backups/`
    - **Home** → `/nas/HomeVideos`, `/nas/WorkVideos`, `/nas/Backup`, `/nas/homeassistant`, `/nas/backups`, `/nas/archive`, `/nas/.papaframe`

    For example, Pictures, then fix the owner:

    ```bash
    sudo rsync -rt --info=progress2 /mnt/media/Pictures/ /nas/Pictures/
    sudo chown -R joseph:joseph /nas
    ```

4. Immich keeps its database on the NVMe, so it still knows every photo; let it re-scan the library and rebuild thumbnails (Administration → Jobs → Generate Thumbnails, missing).
5. Start everything again and run a ZFS scrub after a day: `sudo zpool scrub nas`.

**Better:** add a second 14 TB disk as a mirror (`sudo zpool attach nas <old-disk> <new-disk>`). Then a dead disk is just a swap, not a restore.

## Case 3 — everything at home is lost

Only what is stored away from the house survives:
- Google Drive `papabackup/`: Vaultwarden (encrypted, needs the passphrase), home folder, Immich database, Jellyfin.
- GitHub: the app code.

Pictures, Videos, Music, HomeVideos, OldTapes and the system backup are only on the NAS and on the two backup drives, which are both kept at home. To protect them against fire or theft, keep one of the two drives somewhere else (work, family) and bring it home now and then to update it.

If one drive was kept away: plug it in, then follow Case 1 and Case 2 with what it holds.
