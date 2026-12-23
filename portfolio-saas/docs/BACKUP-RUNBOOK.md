# Backup and restore runbook

Two nightly facts to know first:

- The server dumps the Portfolio database at 03:15 UTC, encrypts it with a
  passphrase, and keeps **one** copy on its own disk. If the server is lost, that
  copy is lost too.
- **Decision (Parham, 23 December 2026): the second copy goes only to his external
  USB drive.** No storage company is used. `scripts/offsite_backup.sh` can send
  the file to one, but it is not set up and nothing runs it.

## Copy to the USB drive (Parham does these)

1. **Save the passphrase away from the server**, once. Without it every copy is
   useless. This stores it in the Mac's Keychain and prints nothing:

   ```bash
   security add-generic-password -U -a portfolio -s portfolio-backup-passphrase -w "$(ssh vps cat /root/.portfolio_backup_passphrase)"
   ```

   Then keep a second copy in a password manager or on paper, not on the drive.
2. **Plug in the drive.** It needs at least 50 GB free.
3. **Run the copy** from the `portfolio-saas` folder, with the drive's own name:

   ```bash
   scripts/pull_vps_archive_to_usb.sh /Volumes/YOUR_DRIVE
   ```

   It checks every checksum and must end with `Done`. It also copies the other
   app's backup and the retired-app archive.
4. **Repeat every week**, and unplug the drive afterwards. If the server is lost,
   everything since the last copy is lost too. Nothing reminds you or alerts.
5. **Tidy up now and then.** Each copy adds about 4 GB and the script never deletes
   old ones. Keep at least the newest three.
6. **Do one real restore test** ("Restore test on a real dump" below).

## Sizes (measured 22 December 2026)

| What | Size |
| --- | --- |
| Newest encrypted dump | 3.93 GB (steady at 3.6 to 3.8 GiB since 29 November) |
| Seven daily copies | about 27.5 GB |
| Live database, which a restore rebuilds | 27 GB |
| Codal filing files (MinIO), **not in the dump** | 13 GB |

The dump does not cover the Codal files, `.env.production` or the secrets folder.
Codal files can be downloaded again from Codal, slowly. Keep the secrets in a
password manager.

## Outside storage (not chosen, kept as an option)

"Reached" means the server opened a connection on 22 December 2026. No upload was
tried, so real upload speed is unknown everywhere. Prices change; check before
paying.

| Destination | Cost for about 28 GB | From the Iranian server | Main weakness |
| --- | --- | --- | --- |
| ParsPack storage | From 16,000 toman a month; its page calculates the exact price | Reached | Same company and network as the server itself |
| ArvanCloud storage | Not found; ask in the panel | Reached in under 0.01 s | Same country as the server |
| Hetzner Storage Box, 1 TB | €3.20 a month before VAT | Reached, but slow (below) | Paying and signing up from Iran may be refused |
| Backblaze B2 | Under $1 a month ($6.95 per TB, plus reading back) | Reached; speed not tested | Paying and signing up from Iran may be refused |
| USB drive (`pull_vps_archive_to_usb.sh`) | Free | Works from the Mac | Only as fresh as the last time it was plugged in |

Downloads from two Hetzner sites ran at about 0.1 MB/s. If uploads are as slow, one
copy takes about 10 hours, and reading it back takes as long again. Links abroad
can also be cut during an internet shutdown, so a daily copy suits a company
inside Iran. A second, occasional copy abroad or on USB covers the rest.

The storage company only ever holds an encrypted file.

### Switching it on, if that ever changes

1. **Save the passphrase** as in step 1 of the USB section.
2. **Create a private bucket** at the chosen company, and an access key that can
   use only that bucket. Turn on versioning if offered: it lets you undo a deletion
   by someone who breaks into the server.
3. **Install the copy tool** on the server:

   ```bash
   ssh vps apt-get install -y rclone
   ```

4. **Create the settings file.** Open it with the command below, paste the lines
   under it with your own values, then save.

   ```bash
   ssh -t vps "umask 077; nano /root/.portfolio-offsite.env"
   ```

   ```text
   OFFSITE_DEST=offsite:YOUR_BUCKET/portfolio
   OFFSITE_KEEP=7
   RCLONE_BWLIMIT=8M
   RCLONE_CONFIG_OFFSITE_TYPE=s3
   RCLONE_CONFIG_OFFSITE_PROVIDER=Other
   RCLONE_CONFIG_OFFSITE_ENDPOINT=https://YOUR_ENDPOINT
   RCLONE_CONFIG_OFFSITE_ACCESS_KEY_ID=YOUR_KEY
   RCLONE_CONFIG_OFFSITE_SECRET_ACCESS_KEY=YOUR_SECRET
   RCLONE_CONFIG_OFFSITE_NO_CHECK_BUCKET=true
   ```

5. **Run it once by hand**, outside market hours. It must end with
   `offsite backup OK`.

   ```bash
   ssh vps "set -a; . /root/.portfolio-offsite.env; nice -n 15 /opt/apps/portfolio-repo/portfolio-saas/scripts/offsite_backup.sh"
   ```

6. **Schedule it** at 04:45 UTC, after the nightly dump (which ends about 04:16)
   and before the market opens. Run `ssh -t vps crontab -e` and add this one line:

   ```text
   45 4 * * * set -a; . /root/.portfolio-offsite.env; nice -n 15 /opt/apps/portfolio-repo/portfolio-saas/scripts/offsite_backup.sh >> /var/log/portfolio-offsite.log 2>&1
   ```

7. **Do one real restore test** (next section). Until then, nobody has shown that a
   real dump comes back.

After the first good run, the hourly server check sends an alert when no copy has
succeeded for 48 hours.

## What has been shown to work

| Question | Answer on 23 December 2026 |
| --- | --- |
| Does the restore method work? | Yes, on made-up data only. GitHub runs it (`restore-test.yml`). |
| Is the newest real backup whole? | Yes. It was read on the server from start to end in 3 min 8 s: 39.9 GB unpacked. The member tables that were counted had as many rows as the live ones. |
| Has a real backup been restored? | **In part, yes.** The rehearsal below passed on the server on 23 December, 10:02 to 10:09 UTC. It read 5,106 tables and 39,785,362 rows in 164 s, then restored 604 MB in 166 s. All 58 restored tables match. The other 5,015 market-data tables were read but not loaded. Still open: a full restore, a restore of Bama's backup, and a copy outside the server. |
| How long does a full restore take? | Not measured. A guess is 30 to 60 minutes, plus copying the file to the new machine. |

The nightly job used to read only the dump's table of contents, which sits at the
start. Given only the first half of the real 23 December file, that check still listed
all 5,106 tables and would have passed it. `ops/host/vps-backup.sh` now reads every row
before it keeps the file. That takes effect once the new copy is installed on the
server ([`ops/host/README.md`](../ops/host/README.md), Install).

## Rehearsal on the server (part of a real dump)

`scripts/rehearse_restore.sh` restores a real dump into a throwaway database with
no network, then deletes it. Everything members typed in is loaded and counted. The
largest market-data tables are read but not loaded, because the disk has no room.
It never touches the live database. It took 7 minutes on 23 December and
needs under 3 GB of disk. It refuses to start above 81% disk or under 1,400 MB of free memory.

Run it outside market hours and not between 03:15 and 04:30 UTC. It must end with
`restore rehearsal passed`:

```bash
ssh vps 'BACKUP_PASSPHRASE_FILE=/root/.portfolio_backup_passphrase bash -s -- $(ls -t /var/backups/portfolio/daily-*.dump.enc | head -1)' < portfolio-saas/scripts/rehearse_restore.sh
```

## Restore test on a real dump

GitHub runs this whole chain on made-up data (`restore-test.yml`). Never upload a
real dump to GitHub. The server has too little free disk for it (22 GB free, about
40 GB needed), and so does an 8 GB laptop. Rent a machine by the hour with 4 GB of
memory and 60 GB of disk, install Docker, and delete the machine afterwards.

1. Copy to it: `restore_check.sh`, the newest `.dump.enc`, its `.sha256`, and the
   passphrase in a file named `pass`. Put all four in one empty folder.
2. In that folder, start a database with production's exact version and user name
   (a dump does not load without the user `portfolio`):

   ```bash
   docker run -d --name restore -e POSTGRES_USER=portfolio -e POSTGRES_PASSWORD=throwaway -v "$PWD:/work:ro" timescale/timescaledb:2.17.2-pg16 -c max_locks_per_transaction=1024
   ```

   The last setting matters: the tick table has about 2,500 child tables, and
   counting it fails with "out of shared memory" on the default.

3. Run the check inside it (the image needs three small tools first):

   ```bash
   docker exec restore apk add --no-cache bash openssl coreutils
   ```

   ```bash
   docker exec -e PGHOST=/var/run/postgresql -e PGUSER=portfolio -e BACKUP_PASSPHRASE_FILE=/work/pass restore bash -c 'bash /work/restore_check.sh /work/daily-*.dump.enc'
   ```

It must end with `restore check passed`. Repeat after a TimescaleDB upgrade, and
about every three months.

## Real disaster: bring Portfolio back

On a new server, start only the `db` service, then use the same order as
`restore_check.sh`, but into the real database name:

1. Create an empty database and run `CREATE EXTENSION timescaledb`. The version
   must match the old server's, and the database user must be `portfolio`.
2. `SELECT timescaledb_pre_restore();`
3. Decrypt and restore:

   ```bash
   openssl enc -d -aes-256-cbc -pbkdf2 -iter 310000 -pass file:pass -in daily-DATE.dump.enc | pg_restore --exit-on-error --no-owner --no-acl -d portfolio
   ```

4. `SELECT timescaledb_post_restore();` Skipping this leaves TimescaleDB's
   background work, such as compression, switched off.
5. Restore `.env.production`, then deploy as usual.

**MinIO image:** Docker Hub and Quay no longer serve the image that
`docker-compose.prod.yml` names, so a new server gets it from our own copy. Before
step 5, either run `docker login ghcr.io` so the deploy can fetch it, or load the
file from the USB drive. Both ways are under "MinIO image" in
[`README.md`](../README.md#production). This has not been tried on a real empty server.
