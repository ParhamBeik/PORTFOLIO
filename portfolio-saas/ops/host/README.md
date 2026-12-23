# The server's own scripts

These files run on the shared VPS outside every container. They used to exist
only there. **Git is now the source; the server gets a copy by hand** (see
Install). `scripts/` is different: those files run straight from the deployed
checkout, so a release updates them.

```bash
portfolio-saas/ops/host/check_drift.sh          # does the server match git? read-only
portfolio-saas/ops/host/check_drift.sh --diff   # show the differences (may show a secret someone pasted there)
```

`files.txt` lists each file and where it lives on the server.

## What runs, and when

Times are UTC, the server's clock. Tehran is 3 h 30 min ahead.

| When | Job | What it does | Log |
| --- | --- | --- | --- |
| every minute | `vps-throttle-guard.sh` | Busy disk: limits four background workers to 0.25 CPU (state `SOFT`). Under 450 MB of memory, 85% disk or 4 GiB free: stops them (state `STOPPED`). Undoes both after three calm minutes; a limit it cannot lift is logged as `THROTTLE_RESTORE_FAILED` and tried again every minute. State: `/run/vps-throttle.state`. | `vps-throttle.log` |
| every minute | `scripts/ops_metrics.sh` | Records load, memory, disk and containers ([MONITORING.md](../../docs/MONITORING.md)). | `vps-metrics/` |
| every 5 min | `scripts/watchdog_prices.sh` | Restarts the price workers when prices are over 15 min old, and sends a warning. | `portfolio-watchdog.log` |
| hourly, minute 0 | `scripts/ops_check.sh` | Checks disk, services, backups and collectors, and sends a warning. | `portfolio-ops-check.log` |
| every 5 min | `datamoat-collect.py` `crypto`, `tgju` | Saves public price lists into the `datamoat` tables of the Portfolio database. | `vps-datamoat.log` |
| twice an hour | `datamoat-collect.py` `sheypoor_*` | Saves car and property adverts. | same |
| every minute 05:30-08:59, Sat-Wed | `datamoat-collect.py tsetmc` | Saves the stock exchange's market watch. Blocked since 2026-12-16, see below. | same |
| daily 03:15 | `vps-backup.sh` | Encrypted dump of the Portfolio and Bama databases; keeps one of each. Takes about an hour. | `vps-backup.log` |
| daily 04:35 | `vps-scorecard.py` | Writes a one-page summary of the server. | `vps-scorecard.md` |
| Friday 01:50 | `vps-self-optimize.sh` | Compacts and reindexes tables; removes unused Docker images and old logs. | `vps-self-optimize.log` |
| 1st of the month 02:20 | `vps-export-monthly.sh` | Exports last month's rows to `/var/backups/parquet`. | `vps-parquet.log` |
| on each release | `app-release` | Checks out and deploys one of the four apps. | the GitHub Actions run |
| never | `vps-disk-watermark.sh` | Replaced by the guard on 2026-12-11. Kept because it is still on the server. | - |

`crontab.root` is root's crontab as installed.

## How a warning reaches a person

A script calls `scripts/host_alert.py`, which tries every channel that has
values in `/opt/apps/portfolio-repo/portfolio-saas/.env.production`, and always
adds the warning to the console's "Recent alerts" list.

| Problem | Who notices | How soon |
| --- | --- | --- |
| Disk at 80% | `ops_check.sh` | within an hour |
| Workers stopped to save memory or disk | `ops_check.sh` | within an hour |
| Backup failed | `vps-backup.sh` | at once |
| Backup older than 36 hours or missing | `ops_check.sh` | within an hour |
| Service stopped, or running but not responding | `ops_check.sh` | within an hour |
| Prices older than 15 minutes | `watchdog_prices.sh` | within 5 minutes |
| Release stuck for over an hour | `ops_check.sh` | on the second hourly check |
| Collector saved nothing for 4 days | `ops_check.sh` | within an hour |
| A site does not answer from abroad, or its certificate ends within 14 days | GitHub, `site-watch.yml` | about 20 minutes, see below |

The same problem is emailed once a day; a new problem is emailed at once.

The app's own warnings (quota, archive queue, disk forecast) do not use email
yet; they show in the console only.

### The check from outside

If the whole server or its network is down, nothing on it can send a warning.
So GitHub asks both sites four times an hour (`.github/workflows/site-watch.yml`,
`.github/scripts/site_watch.py`). It keeps trying for five minutes before it
calls a site down, because a release can pause one for up to 100 seconds.

- **The warning is one GitHub issue**, assigned to the repository's owner. Being
  assigned is what makes GitHub notify you, by email and in the GitHub app. Check
  once at <https://github.com/settings/notifications> that "Participating,
  @mentions and custom" includes Email. The issue gets a comment when the list of
  problems changes, and closes itself with a comment when everything is back.
- **It looks from abroad.** If Iran's international connection is cut, it says
  "down" while people in Iran can still open the sites.
- **GitHub's schedule is not exact.** Runs start late when GitHub is busy, and
  some are skipped. After 60 days without activity in the repository GitHub
  switches the schedule off; turn it on again under
  Actions, "Site watch", "Enable workflow".
- To pause it, use "Disable workflow" on the same page.

### Turn email on

Email works from this server: on 2026-12-22 it reached Gmail, Brevo, Zoho,
Fastmail and others on their mail ports. Telegram is blocked. Only the values
are missing.

1. Create the sending account. Either works:
   - **Gmail**: turn on 2-Step Verification, then create an "App password" at
     <https://myaccount.google.com/apppasswords>. Your normal password will not work.
   - **Brevo** (free): verify a sender address, then create an SMTP key under
     "SMTP & API".
2. Open the settings file on the server:

   ```bash
   ssh -t vps nano /opt/apps/portfolio-repo/portfolio-saas/.env.production
   ```

   Use `nano`. Releases lock this exact file, and some editors replace it.
3. Set these lines. Change the two that exist, add the others:

   | Variable | Gmail | Brevo |
   | --- | --- | --- |
   | `ALERT_EMAIL_TO` | the address that should receive warnings | same |
   | `EMAIL_HOST` (exists, says `localhost`) | `smtp.gmail.com` | `smtp-relay.brevo.com` |
   | `EMAIL_PORT` | `587` | `587` |
   | `EMAIL_HOST_USER` | the Gmail address | the SMTP login Brevo shows |
   | `EMAIL_HOST_PASSWORD` | the app password, without spaces | the SMTP key |
   | `EMAIL_USE_TLS` | `1` | `1` |
   | `DEFAULT_FROM_EMAIL` (exists) | the Gmail address | the verified sender |

4. Save with Ctrl+O, Enter, then leave with Ctrl+X.
5. Send yourself a test:

   ```bash
   ssh vps 'cd /opt/apps/portfolio-repo/portfolio-saas && python3 scripts/host_alert.py --env-file .env.production --compose-file docker-compose.prod.yml test-alert "It works"'
   ```

   It should print `host_alert: test-alert delivered`, and the mail should
   arrive within a minute. If not, the line above it names the missing variable
   or the error: `SMTPAuthenticationError 535` means a wrong user or password.

Warnings work from that moment, with no restart. Password-reset mail uses the
same values, but the app reads them only at the next release.

## Install

Merging releases `scripts/ops_check.sh` and `scripts/host_alert.py` by itself.
The files below are copied by hand, **after** that release: they come from the
deployed checkout and call its `host_alert.py`. Avoid 03:15-04:30 UTC, when the
backup runs. Every "undo" puts back the copy saved in step 0.

0. Save today's versions (does not overwrite an earlier save):

   ```bash
   ssh vps 'mkdir -p /root/host-ops-undo && cp -pn /usr/local/sbin/vps-*.sh /usr/local/sbin/vps-scorecard.py /opt/apps/vps-datamoat/collect.py /root/host-ops-undo/'
   ```

1. Collectors: correct guard state, one line per failure, slower retries.

   ```bash
   ssh vps 'install -m 755 /opt/apps/portfolio-repo/portfolio-saas/ops/host/datamoat-collect.py /opt/apps/vps-datamoat/collect.py'
   ```

   Undo:

   ```bash
   ssh vps 'install -m 755 /root/host-ops-undo/collect.py /opt/apps/vps-datamoat/collect.py'
   ```

2. Backup: warns when it fails.

   ```bash
   ssh vps 'install -m 755 /opt/apps/portfolio-repo/portfolio-saas/ops/host/vps-backup.sh /usr/local/sbin/vps-backup.sh'
   ```

   Undo:

   ```bash
   ssh vps 'install -m 755 /root/host-ops-undo/vps-backup.sh /usr/local/sbin/vps-backup.sh'
   ```

3. Monthly export: waits for a calm server, warns when it gives up.

   ```bash
   ssh vps 'install -m 755 /opt/apps/portfolio-repo/portfolio-saas/ops/host/vps-export-monthly.sh /usr/local/sbin/vps-export-monthly.sh'
   ```

   Undo:

   ```bash
   ssh vps 'install -m 755 /root/host-ops-undo/vps-export-monthly.sh /usr/local/sbin/vps-export-monthly.sh'
   ```

4. Weekly clean-up: no longer deletes workers the guard has stopped.

   ```bash
   ssh vps 'install -m 755 /opt/apps/portfolio-repo/portfolio-saas/ops/host/vps-self-optimize.sh /usr/local/sbin/vps-self-optimize.sh'
   ```

   Undo:

   ```bash
   ssh vps 'install -m 755 /root/host-ops-undo/vps-self-optimize.sh /usr/local/sbin/vps-self-optimize.sh'
   ```

5. Scorecard: counts the guard's current events.

   ```bash
   ssh vps 'install -m 755 /opt/apps/portfolio-repo/portfolio-saas/ops/host/vps-scorecard.py /usr/local/sbin/vps-scorecard.py'
   ```

   Undo:

   ```bash
   ssh vps 'install -m 755 /root/host-ops-undo/vps-scorecard.py /usr/local/sbin/vps-scorecard.py'
   ```

6. Log rotation: the tool itself, which the server does not have.

   ```bash
   ssh vps 'apt-get install -y logrotate'
   ```

   Undo:

   ```bash
   ssh vps 'apt-get purge -y logrotate'
   ```

7. Log rotation: the rules for these logs. The second half only prints what it would do.

   ```bash
   ssh vps 'install -m 644 /opt/apps/portfolio-repo/portfolio-saas/ops/host/logrotate.conf /etc/logrotate.d/portfolio-host && logrotate -d /etc/logrotate.d/portfolio-host'
   ```

   Undo:

   ```bash
   ssh vps 'rm /etc/logrotate.d/portfolio-host'
   ```

8. Throttle guard: gives containers without a CPU limit all their cores back.
   This does nothing while a limit is active; if it prints `busy`, try again later.

   ```bash
   ssh vps 'grep -q "^OK" /run/vps-throttle.state && install -m 755 /opt/apps/portfolio-repo/portfolio-saas/ops/host/vps-throttle-guard.sh /usr/local/sbin/vps-throttle-guard.sh || echo busy'
   ```

   Undo:

   ```bash
   ssh vps 'install -m 755 /root/host-ops-undo/vps-throttle-guard.sh /usr/local/sbin/vps-throttle-guard.sh'
   ```

9. Lift the limits the old guard left behind. See which containers are stuck
   (250000000 means a quarter of one core):

   ```bash
   ssh vps 'docker inspect -f "{{.Name}} {{.HostConfig.NanoCpus}}" bama-ml portfolio-saas-celery_worker_codal-1 portfolio-saas-celery_worker_archive-1'
   ```

   On 2026-12-22 all three were. This frees them without a restart. It does not
   depend on this change, so it can be run before the merge. A release also
   fixes the two Portfolio workers, but not `bama-ml`, which belongs to Bama:

   ```bash
   ssh vps 'docker update --cpus=4 bama-ml portfolio-saas-celery_worker_codal-1 portfolio-saas-celery_worker_archive-1'
   ```

   Undo (back to a quarter core):

   ```bash
   ssh vps 'docker update --cpus=0.25 bama-ml portfolio-saas-celery_worker_codal-1 portfolio-saas-celery_worker_archive-1'
   ```

10. Weekly clean-up and release script: old images. Step 4 again, plus
   `app-release`, which now keeps two of each image instead of five. Not during a
   release.

   ```bash
   ssh vps 'cp -pn /usr/local/sbin/app-release /root/host-ops-undo/ && cp -p /usr/local/sbin/vps-self-optimize.sh /root/host-ops-undo/vps-self-optimize.before-images.sh && cd /opt/apps/portfolio-repo/portfolio-saas/ops/host && install -m 755 app-release vps-self-optimize.sh /usr/local/sbin/'
   ```

   Undo:

   ```bash
   ssh vps 'install -m 755 /root/host-ops-undo/app-release /usr/local/sbin/app-release && install -m 755 /root/host-ops-undo/vps-self-optimize.before-images.sh /usr/local/sbin/vps-self-optimize.sh'
   ```

11. Check: every line should say `same`.

   ```bash
   portfolio-saas/ops/host/check_drift.sh
   ```

The crontab and `vps-disk-watermark.sh` are unchanged.

## Known, and left alone

- **`tsetmc` cannot be fixed here.** The last save was 2026-12-16 08:55 UTC. Since
  then no connection to any `tsetmc.com` address opens from this server (5 of 5
  addresses), while the same addresses answer from another network and other
  Iranian sites answer from the server. So the server's address is probably
  blocked there; nobody at the exchange has confirmed it. The new collector
  retries every 30 minutes and resumes by itself.
- In `vps-backup.sh`, a failed Portfolio dump also skips Bama's that night. The
  warning names the step it stopped at.
- `runner-watchdog` and its systemd timer also live only on the server.
