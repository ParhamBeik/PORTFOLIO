#!/usr/bin/env python3
import csv
import glob
import os
import re
import statistics
import subprocess
from datetime import datetime, timezone

def run(cmd):
    return subprocess.check_output(cmd, shell=True, text=True, stderr=subprocess.DEVNULL).strip()

host_files = sorted(glob.glob("/var/log/vps-metrics/host-*.tsv"))[-7:]
h_rows = []
for hf in host_files[-1:]:
    with open(hf) as f:
        for r in csv.DictReader(f, delimiter="\t"):
            try:
                h_rows.append((float(r["load1"]), float(r["mem_avail_mb"]), float(r["disk_use_pct"])))
            except Exception:
                pass

c_files = sorted(glob.glob("/var/log/vps-metrics/containers-*.tsv"))[-1:]
c_cpu = {}
for cf in c_files:
    with open(cf) as f:
        for r in csv.DictReader(f, delimiter="\t"):
            try:
                c_cpu.setdefault(r["name"], []).append(float(r["cpu_pct"]))
            except Exception:
                pass

total_cpu_pct = sum(statistics.mean(v) for v in c_cpu.values() if v)
host_cpu_pct = total_cpu_pct / 4.0

df_line = run("df -h / | awk 'NR==2 {print $3 \" / \" $2 \" (\" $5 \", \" $4 \" free)\"}'")
p_db = run("docker exec portfolio-saas-db-1 psql -U portfolio -d portfolio -At -c \"SELECT pg_size_pretty(pg_database_size(current_database()));\"")
p_ht = run("docker exec portfolio-saas-db-1 psql -U portfolio -d portfolio -At -c \"SELECT hypertable_name || '=' || pg_size_pretty(hypertable_size(format('%I.%I', hypertable_schema, hypertable_name)::regclass)) FROM timescaledb_information.hypertables ORDER BY 1;\"")
b_db = run("docker exec bama-postgres psql -U postgres -d bama_saas -At -c \"SELECT pg_size_pretty(pg_database_size(current_database()));\"")
b_rej = run("docker exec bama-postgres psql -U postgres -d bama_saas -At -c \"SELECT pg_size_pretty(pg_total_relation_size('history_ingestreject'));\"")
b_sweep = run("docker exec bama-postgres psql -U postgres -d bama_saas -At -c \"SELECT coalesce(round(avg(duration_s)::numeric, 1)::text, 'n/a') FROM history_jobrun WHERE name='image_sweep' AND started_at >= now() - interval '24 hours';\"")
throttles = 0
if os.path.exists("/var/log/vps-throttle.log"):
    with open("/var/log/vps-throttle.log") as f:
        throttles = sum(
            1 for line in f
            # PAUSE/ACTIVE: the guard before 2026-12-11. SOFT/STOP: the guard now.
            if re.search(r"THROTTLE_(PAUSE|ACTIVE|SOFT|STOP)", line)
        )

print(f"# VPS Quantitative Scorecard ({datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')})")
print(f"- **CPU (latest day avg):** {host_cpu_pct:.1f}% of 4 vCPUs ({total_cpu_pct:.1f}% / 400%) | Target: 75-85%")
if h_rows:
    print(f"- **Load1 avg/max:** {statistics.mean(x[0] for x in h_rows):.2f} / {max(x[0] for x in h_rows):.2f} | **Min Mem Avail:** {min(x[1] for x in h_rows):.0f} MB")
print(f"- **Disk (/):** {df_line}")
print(f"- **Portfolio DB:** {p_db} | Hypertables: {p_ht.replace(chr(10), ' , ')}")
print(f"- **Bama DB:** {b_db} | `history_ingestreject`: {b_rej} | `image_sweep` 24h avg: {b_sweep}s")
print(f"- **Throttle-guard events logged:** {throttles}")

dm_counts = run("docker exec portfolio-saas-db-1 psql -U portfolio -d portfolio -At -c \"SELECT 'crypto='||(SELECT count(*) FROM datamoat.crypto_market_snapshot)||', tgju='||(SELECT count(*) FROM datamoat.tgju_indicator_snapshot)||', sheypoor_cars='||(SELECT count(*) FROM datamoat.sheypoor_car_listing)||', sheypoor_re='||(SELECT count(*) FROM datamoat.sheypoor_realestate_listing);\"")
pq_size = run("du -sh /var/backups/parquet 2>/dev/null | cut -f1 || echo 0")
print(f"- **Data-Moat (Phase 4):** {dm_counts} | **Monthly Exports:** {pq_size}")
