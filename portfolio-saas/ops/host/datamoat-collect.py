#!/usr/bin/env python3
"""Throttle-aware free data-moat collector for VPS Phase 4."""
import argparse
import json
import os
import random
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

THROTTLE_STATE = os.environ.get("THROTTLE_STATE_FILE", "/run/vps-throttle.state")
# One `<source>.ok` file per source, touched after every save: ops_check.sh warns
# when one gets old. `<source>.fails` counts the failures since then.
STATE_DIR = os.environ.get("DATAMOAT_STATE_DIR", "/var/lib/vps-datamoat")
# After this many failures in a row, try only every RETRY_SECONDS.
FAILS_BEFORE_SLOWDOWN = 5
RETRY_SECONDS = 1800
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"


def is_throttled() -> bool:
    if not os.path.exists(THROTTLE_STATE):
        return False
    try:
        with open(THROTTLE_STATE) as f:
            # STOPPED = nearly out of memory or disk. SOFT only means a busy disk:
            # these few rows are cheap and cannot be collected later, so keep going.
            return f.read().startswith("STOPPED")
    except OSError:
        return False


def fetch_text(url: str, timeout: int = 12) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", "replace")


def num(v):
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return v
    s = str(v).replace(",", "").strip()
    try:
        return float(s)
    except ValueError:
        return None


def psql_exec(sql: str, stdin_data: str = "") -> None:
    proc = subprocess.run(
        ["docker", "exec", "-i", "portfolio-saas-db-1", "psql", "-v", "ON_ERROR_STOP=1", "-U", "portfolio", "-d", "portfolio"],
        input=sql + ("\n" + stdin_data if stdin_data else ""),
        text=True,
        capture_output=True,
    )
    if proc.returncode != 0:
        # First line only: psql repeats the whole payload in the lines after it.
        raise RuntimeError(f"psql failed: {(proc.stderr.strip().splitlines() or [''])[0]}")


def collect_crypto() -> int:
    now = datetime.now(timezone.utc).isoformat()
    rows = []

    # 1. Nobitex v2 (major IRR/USDT pairs)
    try:
        nb = json.loads(fetch_text("https://apiv2.nobitex.ir/market/stats?srcCurrency=btc,eth,usdt&dstCurrency=rls", timeout=10))
        for pair, s in (nb.get("stats") or {}).items():
            if not isinstance(s, dict):
                continue
            rows.append((
                now, "nobitex", pair.upper(),
                num(s.get("bestBuy")), num(s.get("bestSell")), num(s.get("latest")),
                num(s.get("volumeSrc")), num(s.get("dayChange")),
                json.dumps({"dayLow": s.get("dayLow"), "dayHigh": s.get("dayHigh")}, ensure_ascii=False),
            ))
    except Exception as e:
        print(f"WARN nobitex: {e}", file=sys.stderr)

    # 2. Wallex v1
    try:
        wx = json.loads(fetch_text("https://api.wallex.ir/v1/markets", timeout=10))
        symbols = (wx.get("result") or {}).get("symbols") or {}
        for sym, info in list(symbols.items())[:80]:
            st = info.get("stats") or {}
            rows.append((
                now, "wallex", sym,
                num(st.get("bidPrice")), num(st.get("askPrice")), num(st.get("lastPrice")),
                num(st.get("24h_volume")), num(st.get("24h_ch")),
                json.dumps({"quote": info.get("quoteAsset"), "base": info.get("baseAsset")}, ensure_ascii=False),
            ))
    except Exception as e:
        print(f"WARN wallex: {e}", file=sys.stderr)

    # 3. Bitpin v1
    try:
        bp = json.loads(fetch_text("https://api.bitpin.ir/v1/mkt/markets/", timeout=10))
        kept = 0
        for m in bp.get("results") or []:
            if not isinstance(m, dict) or not m.get("tradable") or m.get("for_test"):
                continue
            ob = m.get("order_book_info") or {}
            pi = m.get("price_info") or {}
            sym = str(m.get("code") or "")[:40]
            if not sym:
                continue
            rows.append((
                now, "bitpin", sym,
                num(ob.get("min")), num(ob.get("max")), num(pi.get("price") or m.get("price")),
                num(m.get("volume_24h")), num(pi.get("change")),
                json.dumps({"base": (m.get("currency1") or {}).get("code"), "quote": (m.get("currency2") or {}).get("code")}, ensure_ascii=False),
            ))
            kept += 1
            if kept >= 80:
                break
    except Exception as e:
        print(f"WARN bitpin: {e}", file=sys.stderr)

    # 4. Ramzinex v1
    try:
        rx = json.loads(fetch_text("https://publicapi.ramzinex.com/exchange/api/v1.0/exchange/pairs", timeout=10))
        kept = 0
        for p in rx.get("data") or []:
            if not isinstance(p, dict):
                continue
            fin = (p.get("financial") or {}).get("last24h") or {}
            sym = str(p.get("url_name") or p.get("pair_id") or "")[:40].upper()
            if not sym:
                continue
            rows.append((
                now, "ramzinex", sym,
                num(p.get("buy")), num(p.get("sell")), num(fin.get("close") or p.get("buy")),
                num(fin.get("base_volume")), num(fin.get("change_percent")),
                json.dumps({"base": (p.get("base_currency_symbol") or {}).get("en"), "quote": (p.get("quote_currency_symbol") or {}).get("en")}, ensure_ascii=False),
            ))
            kept += 1
            if kept >= 80:
                break
    except Exception as e:
        print(f"WARN ramzinex: {e}", file=sys.stderr)

    if not rows:
        return 0
    payload = json.dumps([
        {
            "observed_at": r[0], "source": r[1], "symbol": r[2],
            "best_buy": r[3], "best_sell": r[4], "last_price": r[5],
            "volume_24h": r[6], "change_24h_pct": r[7], "raw": json.loads(r[8]),
        }
        for r in rows
    ], ensure_ascii=False)
    sql = f"""
    INSERT INTO datamoat.crypto_market_snapshot
      (observed_at, source, symbol, best_buy, best_sell, last_price, volume_24h, change_24h_pct, raw)
    SELECT observed_at, source, symbol, best_buy, best_sell, last_price, volume_24h, change_24h_pct, raw
    FROM jsonb_to_recordset($${payload}$$::jsonb) AS x(
      observed_at timestamptz, source text, symbol text,
      best_buy numeric, best_sell numeric, last_price numeric,
      volume_24h numeric, change_24h_pct numeric, raw jsonb
    );
    """
    psql_exec(sql)
    return len(rows)


def collect_tgju() -> int:
    now = datetime.now(timezone.utc).isoformat()
    data = json.loads(fetch_text("https://call1.tgju.org/ajax.json"))
    current = data.get("current") or {}
    rows = []
    for slug, info in current.items():
        if not isinstance(info, dict):
            continue
        p = num(info.get("p"))
        if p is None:
            continue
        rows.append({
            "observed_at": now,
            "slug": slug[:120],
            "price": p,
            "high": num(info.get("h")),
            "low": num(info.get("l")),
            "change_pct": num(info.get("dp")),
            "ts_label": str(info.get("ts") or "")[:64],
        })
    if not rows:
        return 0
    payload = json.dumps(rows, ensure_ascii=False)
    sql = f"""
    INSERT INTO datamoat.tgju_indicator_snapshot
      (observed_at, slug, price, high, low, change_pct, ts_label)
    SELECT observed_at, slug, price, high, low, change_pct, ts_label
    FROM jsonb_to_recordset($${payload}$$::jsonb) AS x(
      observed_at timestamptz, slug text, price numeric, high numeric, low numeric, change_pct numeric, ts_label text
    );
    """
    psql_exec(sql)
    return len(rows)


def _extract_sheypoor_cards(html: str):
    """Extract listing objects from Next.js __next_f RSC payload or fallback to /v/ links."""
    items = []
    seen = set()
    dec = json.JSONDecoder()
    for chunk in re.findall(r"self\.__next_f\.push\(\[1,\"(.*?)\"\]\)", html, re.S):
        if "fullAttributes" not in chunk and "listingID" not in chunk:
            continue
        try:
            text = json.loads(f"\"{chunk}\"")
        except Exception:
            text = chunk.replace("\\\"", "\"")
        idx = 0
        while idx < len(text):
            pos = text.find("{\"listingID\"", idx)
            if pos == -1:
                pos = text.find("{\"id\":", idx)
            if pos == -1:
                break
            try:
                obj, end = dec.raw_decode(text, pos)
                idx = end
                if isinstance(obj, dict) and ("listingID" in obj or "title" in obj) and ("url" in obj or "fullAttributes" in obj):
                    lid = str(obj.get("listingID") or obj.get("id") or "")
                    if lid and lid not in seen:
                        seen.add(lid)
                        items.append(obj)
            except Exception:
                idx = pos + 2

    if not items:
        for path in re.findall(r"href=\"(/v/[^\"]+-(\d+)\.html)\"", html):
            url_path, lid = path
            if lid not in seen:
                seen.add(lid)
                slug_title = urllib.request.unquote(url_path.split("/v/")[1].rsplit("-", 1)[0]).replace("-", " ")
                items.append({"listingID": lid, "title": slug_title, "url": f"https://www.sheypoor.com{url_path}"})
    return items


def collect_sheypoor(kind: str, pages: int = 3) -> int:
    now = datetime.now(timezone.utc).isoformat()
    base_url = "https://www.sheypoor.com/s/iran/car" if kind == "cars" else "https://www.sheypoor.com/s/tehran/real-estate"
    items = []
    seen_ids = set()
    for page in range(1, pages + 1):
        url = base_url if page == 1 else f"{base_url}?p={page}"
        try:
            html = fetch_text(url, timeout=20)
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503):
                print(f"WARN sheypoor {kind} page={page} HTTP {e.code}, stopping pagination", file=sys.stderr)
                break
            raise
        except Exception as e:
            print(f"WARN sheypoor {kind} page={page}: {e}", file=sys.stderr)
            break
        page_items = _extract_sheypoor_cards(html)
        if not page_items:
            break
        for it in page_items:
            lid = str(it.get("listingID") or it.get("id") or "")
            if lid and lid not in seen_ids:
                seen_ids.add(lid)
                items.append(it)
        if page < pages:
            time.sleep(1.2 + random.uniform(0.2, 0.8))

    if not items:
        return 0

    if kind == "cars":
        rows = []
        for it in items:
            price = num(it.get("price"))
            rows.append({
                "observed_at": now,
                "listing_id": str(it.get("listingID") or it.get("id")),
                "title": str(it.get("title") or "")[:300],
                "city": str((it.get("location") or {}).get("city") or it.get("location") or "iran")[:120],
                "price_toman": int(price) if price is not None else None,
                "url": str(it.get("url") or "")[:500],
                "metadata": {"attrs": it.get("fullAttributes") or []},
            })
        payload = json.dumps(rows, ensure_ascii=False)
        sql = f"""
        INSERT INTO datamoat.sheypoor_car_listing
          (observed_at, listing_id, title, city, price_toman, url, metadata)
        SELECT observed_at, listing_id, title, city, price_toman, url, metadata
        FROM jsonb_to_recordset($${payload}$$::jsonb) AS x(
          observed_at timestamptz, listing_id text, title text, city text, price_toman bigint, url text, metadata jsonb
        );
        """
        psql_exec(sql)
        return len(rows)
    else:
        rows = []
        for it in items:
            price = num(it.get("price"))
            cats = it.get("categories") or []
            cat = cats[-1].get("name") if cats and isinstance(cats[-1], dict) else ""
            rows.append({
                "observed_at": now,
                "listing_id": str(it.get("listingID") or it.get("id")),
                "title": str(it.get("title") or "")[:300],
                "neighborhood": str((it.get("location") or {}).get("neighborhood") or "tehran")[:120],
                "category": str(cat)[:120],
                "price_toman": int(price) if price is not None else None,
                "area_sqm": None,
                "url": str(it.get("url") or "")[:500],
                "metadata": {"attrs": it.get("fullAttributes") or []},
            })
        payload = json.dumps(rows, ensure_ascii=False)
        sql = f"""
        INSERT INTO datamoat.sheypoor_realestate_listing
          (observed_at, listing_id, title, neighborhood, category, price_toman, area_sqm, url, metadata)
        SELECT observed_at, listing_id, title, neighborhood, category, price_toman, area_sqm, url, metadata
        FROM jsonb_to_recordset($${payload}$$::jsonb) AS x(
          observed_at timestamptz, listing_id text, title text, neighborhood text, category text,
          price_toman bigint, area_sqm int, url text, metadata jsonb
        );
        """
        psql_exec(sql)
        return len(rows)




def collect_tsetmc() -> int:
    now = datetime.now(timezone.utc).isoformat()
    req = urllib.request.Request(
        "https://cdn.tsetmc.com/api/ClosingPrice/GetMarketWatch",
        headers={"User-Agent": UA, "Referer": "https://main.tsetmc.com/"},
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        data = json.loads(resp.read().decode("utf-8", "replace"))
    items = data.get("marketwatch") or []
    rows = []
    for it in items:
        if not isinstance(it, dict):
            continue
        ins = str(it.get("insCode") or "")
        sym = str((it.get("lva") or it.get("lVal18AFC")) or "")[:64]
        if not ins or not sym:
            continue
        rows.append({
            "observed_at": now,
            "ins_code": ins[:32],
            "symbol": sym,
            "last_price": int((it.get("pdv") or it.get("pDrCotVal"))) if (it.get("pdv") is not None or it.get("pDrCotVal") is not None) else None,
            "close_price": int((it.get("pcl") or it.get("pClosing"))) if (it.get("pcl") is not None or it.get("pClosing") is not None) else None,
            "volume": int((it.get("qtj") or it.get("qTotTran5J"))) if (it.get("qtj") is not None or it.get("qTotTran5J") is not None) else None,
            "value": int((it.get("qtc") or it.get("qTotCap"))) if (it.get("qtc") is not None or it.get("qTotCap") is not None) else None,
            "trades": int((it.get("ztt") or it.get("zTotTran"))) if (it.get("ztt") is not None or it.get("zTotTran") is not None) else None,
        })
    if not rows:
        return 0
    payload = json.dumps(rows, ensure_ascii=False)
    sql = f"""
    INSERT INTO datamoat.tsetmc_intraday_snapshot
      (observed_at, ins_code, symbol, last_price, close_price, volume, value, trades)
    SELECT observed_at, ins_code, symbol, last_price, close_price, volume, value, trades
    FROM jsonb_to_recordset($${payload}$$::jsonb) AS x(
      observed_at timestamptz, ins_code text, symbol text,
      last_price bigint, close_price bigint, volume bigint, value bigint, trades integer
    );
    """
    psql_exec(sql)
    return len(rows)


COLLECTORS = {
    "crypto": collect_crypto,
    "tgju": collect_tgju,
    "sheypoor_cars": lambda: collect_sheypoor("cars"),
    "sheypoor_realestate": lambda: collect_sheypoor("realestate"),
    "tsetmc": collect_tsetmc,
}


def state_file(source: str, kind: str) -> str:
    return os.path.join(STATE_DIR, f"{source}.{kind}")


def failures(source: str):
    """(failures in a row, seconds since the last one)."""
    path = state_file(source, "fails")
    try:
        with open(path) as f:
            return int(f.read()), time.time() - os.path.getmtime(path)
    except (OSError, ValueError):
        return 0, 0.0


def touch(path: str) -> None:
    with open(path, "a"):
        os.utime(path)


def run_source(source: str):
    """Rows saved, or None when it failed or is waiting for its next retry.

    A failure is one log line, not a 40-line traceback every minute: that is what
    grew the log to 90,000 lines while tsetmc.com was unreachable.
    """
    failed, age = failures(source)
    # 30 s of slack, so a cron tick a moment early does not cost a whole extra tick.
    if failed >= FAILS_BEFORE_SLOWDOWN and age < RETRY_SECONDS - 30:
        return None
    try:
        rows = COLLECTORS[source]()
    except Exception as e:
        failed += 1
        with open(state_file(source, "fails"), "w") as f:
            f.write(str(failed))
        # Start the clock for a source that has never worked, or it never warns.
        if not os.path.exists(state_file(source, "ok")):
            touch(state_file(source, "ok"))
        reason = " ".join(str(e).split())[:200]
        print(f"{datetime.now(timezone.utc).isoformat()} FAIL source={source} in_a_row={failed} {type(e).__name__}: {reason}")
        return None
    if rows:
        touch(state_file(source, "ok"))
    if failed:
        os.remove(state_file(source, "fails"))
    return rows


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--source", choices=[*COLLECTORS, "all"], required=True)
    args = p.parse_args()

    if is_throttled():
        print(f"{datetime.now(timezone.utc).isoformat()} SKIP throttled source={args.source}")
        return

    targets = ["crypto", "tgju", "sheypoor_cars", "sheypoor_realestate"] if args.source == "all" else [args.source]
    os.makedirs(STATE_DIR, exist_ok=True)
    summary = {t: run_source(t) for t in targets}
    saved = {t: n for t, n in summary.items() if n is not None}
    if saved:
        print(f"{datetime.now(timezone.utc).isoformat()} OK {json.dumps(saved)}")


if __name__ == "__main__":
    main()
