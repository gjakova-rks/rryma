#!/usr/bin/env python3
"""Fetch Kosovo electricity data from the ENTSO-E Transparency Platform and
build the JSON files the website reads.

  ENTSOE_TOKEN=xxxx python scripts/update_data.py              # normal hourly update
  ENTSOE_TOKEN=xxxx python scripts/update_data.py --since 2024-01-01   # re-fetch history
  python scripts/update_data.py --sample --out preview          # fake data, for testing only

What it collects (all hourly, Kosovo bidding zone 10Y1001C--00100H):
  * cross-border physical flows with Albania, North Macedonia, Montenegro, Serbia (MW)
  * day-ahead price of the Kosovo zone (ALPEX) and of Hungary (HUPX, regional benchmark)
  * actual total load and actual generation (MW)

Raw data lives in data/raw/<year>.csv (UTC hours). Derived files:
  data/meta.json, data/recent.json (last 90 days, hourly), data/daily.json, data/monthly.json

Each run stops starting new requests after --max-minutes (default 50), saves what it has,
and writes data/progress.json. The next run carries on from there, so a long history
download is spread over several hourly runs instead of hitting the workflow's time limit.
"""
import argparse
import csv
import json
import math
import os
import random
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

API = "https://web-api.tp.entsoe.eu/api"
KOSOVO = "10Y1001C--00100H"
NEIGHBOURS = {  # EIC codes of Kosovo's neighbours on ENTSO-E
    "al": "10YAL-KESH-----5",   # Albania
    "mk": "10YMK-MEPSO----8",   # North Macedonia
    "me": "10YCS-CG-TSO---S",   # Montenegro
    "rs": "10YCS-SERBIATSOV",   # Serbia
}
HUNGARY = "10YHU-MAVIR----U"
BORDERS = list(NEIGHBOURS)
FIELDS = [f"{b}_{d}" for b in BORDERS for d in ("in", "out")] + ["price_xk", "price_hu", "load", "gen"]
LOCAL = ZoneInfo("Europe/Belgrade")  # Kosovo time (CET/CEST)
UTC = timezone.utc
DEFAULT_START = "2024-01-01"
RECENT_DAYS = 90
RES_MIN = {"PT15M": 15, "PT30M": 30, "PT60M": 60}
CHUNK_DAYS = 92          # ENTSO-E allows up to one year per request; 92 days keeps responses small
DEADLINE = None          # time.monotonic() value after which no new request is started


class OutOfTime(Exception):
    """Raised when this run's time budget is used up."""


# ---------------------------------------------------------------- ENTSO-E access
def entsoe_get(session, token, params):
    """GET one document. Returns XML text, or None when ENTSO-E has no data."""
    query = dict(params, securityToken=token)
    for attempt in range(4):
        if DEADLINE is not None and time.monotonic() > DEADLINE:
            raise OutOfTime()
        try:
            r = session.get(API, params=query, timeout=(15, 60))
        except Exception as exc:  # network hiccup
            print(f"    network error ({exc}); retrying")
            time.sleep(5 * (attempt + 1))
            continue
        if r.status_code == 401:
            sys.exit("ENTSO-E rejected the token (HTTP 401). Check the ENTSOE_TOKEN secret.")
        if r.status_code in (429, 500, 502, 503, 504):
            time.sleep(int(r.headers.get("Retry-After", 10 * (attempt + 1))))
            continue
        if "Acknowledgement_MarketDocument" in r.text[:600] or r.status_code == 400:
            if "No matching data" not in r.text:
                print(f"    ENTSO-E said: {r.text[:300]}")
            return None  # "No matching data found" and similar
        if r.status_code != 200:
            print(f"    HTTP {r.status_code}: {r.text[:200]}")
            return None
        return r.text
    print("    gave up after retries")
    return None


def _strip_ns(root):
    for el in root.iter():
        if isinstance(el.tag, str) and "}" in el.tag:
            el.tag = el.tag.split("}", 1)[1]
    return root


def _iso(text):
    return datetime.fromisoformat(text.strip().replace("Z", "+00:00")).astimezone(UTC)


def parse_points(xml_text, value_tag, combine="last", skip_consumption=False):
    """Parse an ENTSO-E document into {resolution_minutes: {utc_datetime: value}}.

    combine="sum" adds parallel series (generation per fuel type);
    combine="last" keeps the latest one (flows, prices).
    Handles curveType A03, where repeated values are left out and must be carried forward.
    """
    out = {}
    if not xml_text:
        return out
    root = _strip_ns(ET.fromstring(xml_text.encode("utf-8")))
    if root.tag.endswith("Acknowledgement_MarketDocument"):
        return out
    for ts in root.iter("TimeSeries"):
        if skip_consumption and ts.find("outBiddingZone_Domain.mRID") is not None:
            continue  # e.g. pumped-storage consumption, not production
        curve = (ts.findtext("curveType") or "A01").strip()
        for period in ts.iter("Period"):
            res = RES_MIN.get((period.findtext("resolution") or "").strip())
            if not res:
                continue
            start = _iso(period.findtext("timeInterval/start"))
            end = _iso(period.findtext("timeInterval/end"))
            step = timedelta(minutes=res)
            n = int((end - start) / step)
            pts = {}
            for p in period.iter("Point"):
                pos, val = p.findtext("position"), p.findtext(value_tag)
                if pos is not None and val is not None:
                    pts[int(pos)] = float(val)
            bucket = out.setdefault(res, {})
            last = None
            for i in range(1, n + 1):
                if i in pts:
                    last = pts[i]
                elif curve != "A03" or last is None:
                    continue
                t = start + (i - 1) * step
                bucket[t] = bucket.get(t, 0.0) + last if combine == "sum" else last
    return out


def to_hourly(by_res):
    """Average sub-hourly values into whole hours (MW average over an hour = MWh).
    Hourly series win over finer ones; incomplete hours are dropped."""
    hourly = {}
    for res in sorted(by_res, reverse=True):
        need = 60 // res
        groups = {}
        for t, v in by_res[res].items():
            groups.setdefault(t.replace(minute=0, second=0, microsecond=0), []).append(v)
        for h, vals in groups.items():
            if h not in hourly and len(vals) == need:
                hourly[h] = sum(vals) / need
    return hourly


def fetch_window(session, token, start, end):
    fmt = lambda d: d.strftime("%Y%m%d%H%M")
    base = {"periodStart": fmt(start), "periodEnd": fmt(end)}
    cols = {}

    def get(field, params, tag="quantity", **kw):
        try:
            xml = entsoe_get(session, token, {**params, **base})
            cols[field] = to_hourly(parse_points(xml, tag, **kw))
        except ET.ParseError as exc:
            print(f"    could not read {field}: {exc}")
            cols[field] = {}
        time.sleep(0.3)

    for b, eic in NEIGHBOURS.items():
        get(f"{b}_in", {"documentType": "A11", "in_Domain": KOSOVO, "out_Domain": eic})
        get(f"{b}_out", {"documentType": "A11", "in_Domain": eic, "out_Domain": KOSOVO})
    get("price_xk", {"documentType": "A44", "in_Domain": KOSOVO, "out_Domain": KOSOVO}, "price.amount")
    get("price_hu", {"documentType": "A44", "in_Domain": HUNGARY, "out_Domain": HUNGARY}, "price.amount")
    get("load", {"documentType": "A65", "processType": "A16", "outBiddingZone_Domain": KOSOVO})
    get("gen", {"documentType": "A75", "processType": "A16", "in_Domain": KOSOVO},
        combine="sum", skip_consumption=True)
    return cols


# ---------------------------------------------------------------- raw store
def hkey(dt):
    return dt.strftime("%Y-%m-%dT%H:00Z")


def load_store(raw_dir):
    store = {}
    for f in sorted(raw_dir.glob("*.csv")):
        with f.open(newline="") as fh:
            for row in csv.DictReader(fh):
                store[row["time_utc"]] = {k: (float(row[k]) if row.get(k) not in (None, "") else None) for k in FIELDS}
    return store


def save_store(store, raw_dir):
    raw_dir.mkdir(parents=True, exist_ok=True)
    years = {}
    for k in sorted(store):
        years.setdefault(k[:4], []).append(k)
    for year, keys in years.items():
        with (raw_dir / f"{year}.csv").open("w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["time_utc"] + FIELDS)
            for k in keys:
                w.writerow([k] + ["" if store[k].get(f) is None else round(store[k][f], 2) for f in FIELDS])


def merge(store, cols):
    changed = 0
    for field, series in cols.items():
        for t, v in series.items():
            row = store.setdefault(hkey(t), {f: None for f in FIELDS})
            if row.get(field) != round(v, 2):
                row[field] = round(v, 2)
                changed += 1
    return changed


# ---------------------------------------------------------------- derived files
def r1(v):
    return None if v is None else round(v, 1)


def build(store, out_dir, sample=False):
    keys = sorted(store)
    flow_keys = [k for k in keys if any(store[k].get(f"{b}_in") is not None for b in BORDERS)]
    if not flow_keys:
        print("No flow data yet - nothing to build.")
        return
    last_flow = datetime.fromisoformat(flow_keys[-1].replace("Z", "+00:00"))
    # A border counts as "reporting" if it had any data in the 30 days before the latest hour.
    recent_cut = hkey(last_flow - timedelta(days=30))
    active = [b for b in BORDERS if any(
        store[k].get(f"{b}_in") is not None or store[k].get(f"{b}_out") is not None
        for k in flow_keys if k >= recent_cut)]

    hours = []
    for k in keys:
        s = store[k]
        net = None
        if active and all(s.get(f"{b}_in") is not None and s.get(f"{b}_out") is not None for b in active):
            net = sum(s[f"{b}_in"] - s[f"{b}_out"] for b in active)
        t = datetime.fromisoformat(k.replace("Z", "+00:00"))
        hours.append((t, k, s, net))

    def agg(group):
        a = {"imp": 0.0, "exp": 0.0, "cost_k": 0.0, "rev_k": 0.0, "cost_h": 0.0, "rev_h": 0.0,
             "pk": 0.0, "ph": 0.0, "npk": 0, "nph": 0, "load": 0.0, "nl": 0, "gen": 0.0, "ng": 0,
             "n": 0, "hi": 0, "pmax": None, "pmin": None}
        for b in BORDERS:
            a[f"{b}_in"] = a[f"{b}_out"] = 0.0
        for t, k, s, net in group:
            pk = s["price_xk"] if s["price_xk"] is not None else s["price_hu"]
            ph = s["price_hu"]
            if pk is not None:
                a["pk"] += pk; a["npk"] += 1
            if ph is not None:
                a["ph"] += ph; a["nph"] += 1
            if s["load"] is not None:
                a["load"] += s["load"]; a["nl"] += 1
            if s["gen"] is not None:
                a["gen"] += s["gen"]; a["ng"] += 1
            if net is None:
                continue
            a["n"] += 1
            a["hi"] += 1 if net > 0 else 0
            imp, exp = max(net, 0.0), max(-net, 0.0)
            a["imp"] += imp; a["exp"] += exp
            if pk is not None:
                a["cost_k"] += imp * pk; a["rev_k"] += exp * pk
            if ph is not None:
                a["cost_h"] += imp * ph; a["rev_h"] += exp * ph
            a["pmax"] = net if a["pmax"] is None else max(a["pmax"], net)
            a["pmin"] = net if a["pmin"] is None else min(a["pmin"], net)
            for b in BORDERS:
                a[f"{b}_in"] += s[f"{b}_in"] or 0.0
                a[f"{b}_out"] += s[f"{b}_out"] or 0.0
        a["pk"] = a["pk"] / a["npk"] if a["npk"] else None
        a["ph"] = a["ph"] / a["nph"] if a["nph"] else None
        return a

    AGG_FIELDS = (["imp", "exp", "cost_k", "rev_k", "cost_h", "rev_h", "pk", "ph", "npk", "nph"]
                  + [f"{b}_{d}" for b in BORDERS for d in ("in", "out")]
                  + ["load", "nl", "gen", "ng", "n", "hi", "pmax", "pmin"])

    def grouped(fmt):
        groups = {}
        for item in hours:
            groups.setdefault(item[0].astimezone(LOCAL).strftime(fmt), []).append(item)
        rows = []
        for label in sorted(groups):
            a = agg(groups[label])
            if a["n"] == 0 and a["npk"] == 0:
                continue
            rows.append([label] + [round(a[f]) if isinstance(a[f], float) and f not in ("pk", "ph", "pmax", "pmin")
                                   else (r1(a[f]) if f in ("pk", "ph", "pmax", "pmin") else a[f]) for f in AGG_FIELDS])
        return rows

    out_dir.mkdir(parents=True, exist_ok=True)
    daily = grouped("%Y-%m-%d")
    monthly = grouped("%Y-%m")
    dump = lambda name, obj: (out_dir / name).write_text(json.dumps(obj, separators=(",", ":")))
    dump("daily.json", {"fields": ["d"] + AGG_FIELDS, "rows": daily})
    dump("monthly.json", {"fields": ["m"] + AGG_FIELDS, "rows": monthly})

    cut = hkey(last_flow - timedelta(days=RECENT_DAYS))
    rfields = ["t"] + [f"{b}_{d}" for b in BORDERS for d in ("in", "out")] + ["net", "px", "ph", "load", "gen"]
    recent = []
    for t, k, s, net in hours:
        if k < cut:
            continue
        recent.append([k] + [r1(s[f"{b}_{d}"]) for b in BORDERS for d in ("in", "out")]
                      + [r1(net), r1(s["price_xk"]), r1(s["price_hu"]), r1(s["load"]), r1(s["gen"])])
    dump("recent.json", {"fields": rfields, "rows": recent})

    price_keys = [k for k in keys if store[k].get("price_xk") is not None or store[k].get("price_hu") is not None]
    last30 = [store[k] for k in flow_keys if k >= recent_cut]
    xk_share = sum(1 for s in last30 if s.get("price_xk") is not None) / max(1, len(last30))
    dump("meta.json", {
        "generated": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "first": flow_keys[0], "latest_flow": flow_keys[-1],
        "latest_price": price_keys[-1] if price_keys else None,
        "active_borders": active, "xk_price_share_30d": round(xk_share, 3),
        "has_load": any(store[k].get("load") is not None for k in flow_keys[-720:]),
        "has_gen": any(store[k].get("gen") is not None for k in flow_keys[-720:]),
        "raw_files": [f"raw/{y}.csv" for y in sorted({k[:4] for k in keys})],
        "sample": sample,
    })
    print(f"Built {len(daily)} days, {len(monthly)} months, {len(recent)} recent hours; "
          f"latest flow hour {flow_keys[-1]}; borders {active}")


# ---------------------------------------------------------------- sample data (testing only)
def synth_store(start, now):
    """Plausible-looking but INVENTED numbers, so the site can be previewed before a token exists."""
    rnd = random.Random(7)
    store, outage = {}, 0
    h = start
    lag_end = now - timedelta(hours=2)
    price_end = (now.astimezone(LOCAL) + timedelta(days=1)).replace(hour=23, minute=0).astimezone(UTC)
    while h <= price_end:
        loc = h.astimezone(LOCAL)
        doy, hr = loc.timetuple().tm_yday, loc.hour + 0.5
        winter = 0.5 * (1 + math.cos(2 * math.pi * (doy - 15) / 365))
        shape = 0.3 * math.exp(-((hr - 9) ** 2) / 6) + 0.5 * math.exp(-((hr - 19.5) ** 2) / 5) - 0.25 * math.exp(-((hr - 4) ** 2) / 6)
        sun = max(0.0, math.sin(math.pi * (hr - 6) / 13)) if 6 < hr < 19 else 0.0
        row = {f: None for f in FIELDS}
        hu = 92 + 48 * winter + 70 * shape - 55 * sun * (1 - winter) + rnd.gauss(0, 12)
        row["price_hu"] = hu
        if h >= datetime(2024, 2, 1, tzinfo=UTC):
            row["price_xk"] = hu - 2 + rnd.gauss(0, 5)
        if h <= lag_end:
            if outage <= 0 and rnd.random() < 0.004:
                outage = rnd.randint(80, 700)
            outage -= 1
            load = 640 + 400 * winter + 260 * shape * (0.6 + 0.6 * winter) + rnd.gauss(0, 22)
            gen = 830 - (290 if outage > 0 else 0) + 70 * sun * (1 - 0.5 * winter) + rnd.gauss(0, 18)
            net = load - gen + rnd.gauss(0, 12)
            transit = 140 + 120 * rnd.random()
            shares = {"al": 0.45, "mk": 0.35, "me": 0.1, "rs": 0.1}
            loops = {"al": 0.6, "mk": 0.25, "me": -0.35, "rs": -0.5}
            for b in BORDERS:
                f = shares[b] * net + loops[b] * transit
                row[f"{b}_in"], row[f"{b}_out"] = max(f, 0.0), max(-f, 0.0)
            row["load"], row["gen"] = load, gen
        store[hkey(h)] = {k: (None if v is None else round(v, 2)) for k, v in row.items()}
        h += timedelta(hours=1)
    return store


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--since", help="fetch from this date (YYYY-MM-DD) instead of the last 3 days")
    ap.add_argument("--out", default="data", help="output folder (default: data)")
    ap.add_argument("--sample", action="store_true", help="write invented sample data instead of fetching")
    ap.add_argument("--max-minutes", type=float, default=50,
                    help="stop starting new requests after this many minutes (default 50); the next run continues")
    args = ap.parse_args()
    global DEADLINE
    started = time.monotonic()
    DEADLINE = started + args.max_minutes * 60

    root = Path(__file__).resolve().parent.parent
    out_dir = (root / args.out) if not Path(args.out).is_absolute() else Path(args.out)
    raw_dir = out_dir / "raw"
    now = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)

    if args.sample:
        if args.out == "data":
            sys.exit("Refusing to write sample data into data/ - use --out preview")
        store = synth_store(datetime.fromisoformat(DEFAULT_START).replace(tzinfo=UTC), now)
        save_store(store, raw_dir)
        build(store, out_dir, sample=True)
        return

    token = os.environ.get("ENTSOE_TOKEN", "").strip()
    if not token:
        sys.exit("Set ENTSOE_TOKEN (your ENTSO-E security token) first.")
    import requests  # only needed for real fetching

    store = load_store(raw_dir)
    progress_file = out_dir / "progress.json"
    fetched_until = None
    if progress_file.exists():
        try:
            fetched_until = datetime.fromisoformat(
                json.loads(progress_file.read_text())["fetched_until"].replace("Z", "+00:00"))
        except (ValueError, KeyError, TypeError):
            print("progress.json is unreadable - ignoring it")
    flow_keys = [k for k in store if store[k].get("al_in") is not None or store[k].get("mk_in") is not None]
    if args.since:
        start = datetime.fromisoformat(args.since).replace(tzinfo=UTC)
    elif fetched_until is not None:
        start = min(fetched_until, now) - timedelta(days=3)
        if fetched_until < now - timedelta(days=4):
            print(f"Continuing the history download from {fetched_until:%Y-%m-%d}.")
    elif flow_keys or store:
        resume = max(flow_keys) if flow_keys else max(store)
        start = min(datetime.fromisoformat(resume.replace("Z", "+00:00")), now) - timedelta(days=3)
    else:
        start = datetime.fromisoformat(DEFAULT_START).replace(tzinfo=UTC)
        print(f"No stored data yet: downloading history from {DEFAULT_START} (takes a while).")
    start = start.replace(hour=0)
    # Day-ahead prices for tomorrow are published around 13:00, so look one day ahead.
    end = (now.astimezone(LOCAL) + timedelta(days=2)).replace(hour=0, minute=0).astimezone(UTC)

    session = requests.Session()
    session.headers["User-Agent"] = "rryma.info (github actions)"
    total = 0
    chunk_start = start
    done_until = None  # end of the last window fetched completely in this run
    while chunk_start < end:
        chunk_end = min(chunk_start + timedelta(days=CHUNK_DAYS), end)
        print(f"Fetching {chunk_start:%Y-%m-%d} -> {chunk_end:%Y-%m-%d}", flush=True)
        t0 = time.monotonic()
        try:
            cols = fetch_window(session, token, chunk_start, chunk_end)
        except OutOfTime:
            print(f"    time budget of {args.max_minutes:g} minutes used up - saving what we have; "
                  "the next run continues from here")
            break
        counts = {f: len(v) for f, v in cols.items() if v}
        print(f"    hours received: {counts or 'none'}  ({time.monotonic() - t0:.0f} s)", flush=True)
        total += merge(store, cols)
        done_until = chunk_end
        chunk_start = chunk_end
    print(f"{total} values new or changed")
    save_store(store, raw_dir)
    if done_until is not None:
        out_dir.mkdir(parents=True, exist_ok=True)
        progress_file.write_text(json.dumps({"fetched_until": hkey(done_until)}) + "\n")
    build(store, out_dir)
    print(f"Finished in {(time.monotonic() - started) / 60:.1f} minutes")


if __name__ == "__main__":
    main()
