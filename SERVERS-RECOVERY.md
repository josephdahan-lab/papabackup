# Rebuilding the other servers

Every night at 00:30, precision pulls from each server everything needed to rebuild it: system settings, apps, scripts, service setups and the Immich database. It does this over Tailscale, so it works for the servers in France too. Big data folders such as photos and movies are **not** included; see *Not backed up* at the end.

Each server's backup is in **`/nas/Backup/servers/<server>/`** on precision. Because that is inside `Backup`, it is also copied to every backup drive (Media and Home). The *Other Servers* panel on the PapaBackup home page shows when each server was last backed up.

| Path in the server's folder | What it is |
|---|---|
| `files/` | The backed-up folders under their original paths (`files/etc/…`, `files/home/joseph/…`) |
| `etc.tar.gz` | `/etc` with owners and permissions kept, to restore system settings exactly |
| `info/packages.txt` | Packages that were installed by hand, ready for `apt install` |
| `info/services.txt` | Custom services and whether they were enabled |
| `info/crontabs.txt`, `info/fstab.txt`, `info/disks.txt`, `info/docker.txt`, `info/python.txt` | Scheduled jobs, mounted drives, disk layout, containers, Python packages |
| `.deleted/<date>/` | Files that changed or were deleted, kept for 30 days |

## What gets backed up

| Server | What | Not included |
|---|---|---|
| **josephpi4** (Pi 4, photo frame) | `/etc`, `/usr/local`, `/root`, `/home/joseph` (papaframe app and settings, `scripts`, `monitor`), `/home/jd8444` | papaframe's resized-photo cache, the USB Pictures copy (it comes from the NAS) |
| **maxistreams** (Dell Inspiron 3847) | `/etc` (Samba, services), `/usr/local`, `/root`, `/home/joseph`, `/home/maxime` (Streaming app, LiveBus, BRIAN-PORTFOLIO, FilmPlay, gba-out) | Movies and TV on the SSDs, toolchains, Streaming `output/` |
| **didierhp** (HP ENVY 13) | `/etc`, `/usr/local`, `/root`, `/home/joseph` (Immich setup: `docker-compose.yml`), the 2 newest Immich database dumps (`files/immich-db/`) | Everything on the photo drive (`/mnt/data`), Immich's own database folder (the dumps replace it) |
| **pictureframedidier2** (Pi Zero W, photo frame) | `/etc`, `/usr/local`, `/root`, `/home/joseph` (papaframe app and settings) | Its photo drive |

Never included anywhere: caches, `.vscode-server`, Python `.venv` folders (rebuilt during the restore) and log files.

## Before you start (every server)

1. **Install a fresh OS** that matches the old one:

    | Server | OS to install |
    |---|---|
    | josephpi4 | Raspberry Pi OS 64-bit (Debian 13 "trixie"), with Raspberry Pi Imager |
    | pictureframedidier2 | Raspberry Pi OS **32-bit** Lite (trixie). The Pi Zero W can't run 64-bit |
    | maxistreams | Ubuntu Server 24.04 LTS |
    | didierhp | Ubuntu Server 26.04 LTS |

    In Raspberry Pi Imager, open the settings: set the hostname, the user `joseph`, SSH, and Wi-Fi.

2. **Join Tailscale** with the same machine name. In the Tailscale admin page, delete the old dead machine first, so the new one gets the old name.

        curl -fsSL https://tailscale.com/install.sh | sh
        sudo tailscale up --hostname=<server>

3. **Copy the backup to the new machine.** Run this on the new machine. `100.114.62.98` is precision's Tailscale address:

        sudo mkdir -p /restore
        sudo rsync -a --info=progress2 --rsync-path="sudo rsync" joseph@100.114.62.98:/nas/Backup/servers/<server>/ /restore/

    If precision is down, plug in any backup drive and copy its `Backup/servers/<server>/` folder instead. The drives lose file owners, so restore system files from `etc.tar.gz` (as below), not from `files/etc`.

4. **Reinstall the packages:**

        sudo apt update
        sudo apt install -y $(grep -v '^#' /restore/info/packages.txt)

## josephpi4

1. Do *Before you start* steps 1 to 4.
2. **Restore the home folders and scripts:**

        sudo rsync -a /restore/files/home/ /home/
        sudo rsync -a /restore/files/usr/local/ /usr/local/
        sudo chown -R joseph: /home/joseph; sudo chown -R jd8444: /home/jd8444

3. **Restore the system settings you need** from `etc.tar.gz`. Don't unpack all of it over a fresh system, only these pieces:

        cd / && sudo tar -xzpf /restore/etc.tar.gz etc/samba etc/systemd/system etc/fstab etc/msmtprc etc/cron.d

4. **Rebuild papaframe's Python environment:**

        cd ~/papaframe && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt

5. **Mount the drives.** Plug the USB drive in, then run the command below. The NAS share mounts by itself.

        sudo mkdir -p /mnt/usb /mnt/nas && sudo mount -a

6. **Start the services** listed in `info/services.txt`:

        sudo systemctl daemon-reload
        sudo systemctl enable --now papaframe-server papamonitor papamonitor-web glances smbd nmbd

7. **Refill the photos:** papaframe's next sync recopies Joseph, Tricia and Scans from the NAS. Press *Sync now* on the frame's web page to start it right away.

## maxistreams

1. Do *Before you start* steps 1 to 4.
2. **Restore the home folders:**

        sudo rsync -a /restore/files/home/ /home/
        sudo chown -R maxime: /home/maxime; sudo chown -R joseph: /home/joseph

3. **Restore Samba and the services:**

        cd / && sudo tar -xzpf /restore/etc.tar.gz etc/samba etc/systemd/system etc/msmtprc
        sudo smbpasswd -a maxime

    `smbpasswd` asks for Maxime's network-share password, which is not in the backup.

4. **Mount the media SSDs.** If the SSDs survived, add their two lines from `info/fstab.txt` to `/etc/fstab`, then:

        sudo mkdir -p /mnt/ssd1 /mnt/ssd2 && sudo mount -a

    If an SSD died, its movies and TV are not backed up and have to be downloaded again.

5. **Start streaming.** `Streaming/output/` refills by itself as the channels play.

        sudo systemctl daemon-reload
        sudo systemctl enable --now maxistreams maxistreams-channels papamonitor papamonitor-web smbd nmbd

## didierhp

1. Do *Before you start* steps 1 to 4. Install Docker the same way as before:

        sudo snap install docker

2. **Plug in Didier's photo drive** (exFAT, 4.5 TB) and mount it with the `/mnt/data` line from `info/fstab.txt`.

        sudo mkdir -p /mnt/data && sudo mount -a

    The photos are **not** in this backup. If the drive is lost too, Immich will come back with empty albums.

3. **Restore the home folder and system settings:**

        sudo rsync -a /restore/files/home/joseph/ /home/joseph/
        sudo chown -R joseph: /home/joseph
        cd / && sudo tar -xzpf /restore/etc.tar.gz etc/samba etc/systemd/system etc/msmtprc

4. **Restore Immich's database before the first full start.** Start only the database, load the newest dump, then start the rest:

        cd ~/immich-app
        sudo docker compose up -d database
        sleep 20
        gunzip -c $(ls /restore/files/immich-db/*.sql.gz | tail -1) | sed "s/SELECT pg_catalog.set_config('search_path', '', false);/SELECT pg_catalog.set_config('search_path', 'public, pg_catalog', true);/g" | sudo docker exec -i immich_postgres psql --dbname=postgres --username=postgres
        sudo docker compose up -d

    Immich then rebuilds its thumbnails from the pictures, which takes several hours. All 257,318 photos keep their albums, people and faces.

5. **Start the remaining services:**

        sudo systemctl daemon-reload
        sudo systemctl enable --now papamonitor papamonitor-web smbd nmbd

## pictureframedidier2

1. Do *Before you start* steps 1 to 4.
2. **Restore the frame app:**

        rsync -a /restore/files/home/joseph/ /home/joseph/
        cd / && sudo tar -xzpf /restore/etc.tar.gz etc/systemd/system etc/fstab

3. **Plug in its photo drive**, then mount it. Its photos are not in this backup; if the drive is lost, refill it with photos from Didier's HP.

        sudo mkdir -p /mnt/data && sudo mount -a

4. **Start the frame:**

        sudo systemctl daemon-reload
        sudo systemctl enable --now papaframe-server papamonitor papamonitor-web smbd nmbd

## Not backed up

These are deliberately left out for now and can be added later.

| What | Size | Note |
|---|---|---|
| didierhp: Didier's pictures | 690 GB | **Now copied separately**: every night 02:00–05:00 Paris time to `/nas/Didier/pictures/`, then onto the Home drive. To refill his drive: `rsync -rt --info=progress2 joseph@100.114.62.98:/nas/Didier/pictures/ /mnt/data/pictures/` |
| didierhp: rest of the photo drive (`duplicates`, `photos`, `Trash`, `documents`, `gopro`) | ~1.5 TB | Old PC dumps, iPhone backups, duplicates |
| maxistreams: movies and TV | 2.7 TB | Can be downloaded again |
| pictureframedidier2: photo drive | 33 GB | Probably also in Didier's pictures |
| josephpi4: USB Pictures | 119 GB | A copy of `/nas/Pictures`, which is already backed up |
