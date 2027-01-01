"""Daily job: refresh the price cap, pull smart meter readings, send alerts.

Usage: python jobs/update.py <folder holding the data branch>
This repo's logs are public, so nothing personal is ever printed.
"""
import datetime as dt
import hashlib
import json
import os
import pathlib
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

from vault import derive, seal, unseal

ROOT = pathlib.Path(__file__).resolve().parent.parent
LONDON, UTC = ZoneInfo("Europe/London"), dt.timezone.utc
GLOW = "https://api.glowmarkt.com/api/v0-1"
GLOW_APP = "b0f1b774-a586-4f72-9edd-27ead8aa7a8d"  # Bright's public application ID, not a secret
CAP_URL = "https://utilityprices.co.uk/api/v1/price-cap/regions"  # CC BY 4.0, from Ofgem
WE = [.098, .087, .089, .08, .077, .072, .073, .074, .076, .086, .091, .097]
WG = [.17, .15, .13, .085, .045, .025, .02, .02, .03, .075, .115, .135]
KEEP_HALF_HOURS = 62


def fetch(url, headers=None, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, headers={
        "Content-Type": "application/json", "Accept": "application/json",
        "User-Agent": "EnergyCheck/1.0", **(headers or {})})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


# ---------- price cap ----------

def number(obj, word, lo, hi):
    """The one plausible number whose field name contains `word`."""
    hits = {float(v) for k, v in obj.items()
            if word in k.lower() and isinstance(v, (int, float)) and not isinstance(v, bool) and lo <= v <= hi}
    if len(hits) != 1:
        raise ValueError(f"unexpected price cap fields for {word}")
    return hits.pop()


def read_cap(feed, region):
    row = next(r for r in feed["data"]["regions"] if r["slug"] == region)
    e, g = row["electricity"], row["gas"]
    start = feed["period"]["effectiveFrom"][:10]
    name = f"{dt.date.fromisoformat(start):%B} price cap"
    return {"name": name, "from": start, "eu": number(e, "unit", 5, 100), "es": number(e, "standing", 10, 150),
            "gu": number(g, "unit", 2, 50), "gs": number(g, "standing", 10, 100)}


def annual(rate, e=2500, g=9500):
    return (e * float(rate["eu"] or 0) + 365 * float(rate["es"] or 0)
            + g * float(rate["gu"] or 0) + 365 * float(rate["gs"] or 0)) / 100


def update_cap(market, new):
    """Swap in a newer cap and re-base the forecast list. Returns True if it changed."""
    old = market["cap"]
    if new["from"] <= old["from"]:
        return False
    base = next((c["typ"] for c in market["caps"] if c["from"] == old["from"]), market["caps"][0]["typ"])
    typ = round(base * annual(new) / annual(old))
    market["cap"] = new
    market["caps"] = [{"from": new["from"], "typ": typ, "st": "confirmed"}] + \
                     [c for c in market["caps"] if c["from"] > new["from"]]
    return True


# ---------- smart meter ----------

class LoginFailed(Exception):
    pass


def meter_resources(call):
    out = {}
    for ve in call("/virtualentity"):
        for r in call(f"/virtualentity/{ve['veId']}/resources").get("resources", []):
            kind = {"electricity.consumption": "e", "gas.consumption": "g"}.get(r.get("classifier"))
            if kind and kind not in out:
                out[kind] = (r["resourceId"], 11.22 if str(r.get("baseUnit", "")).lower() in ("m3", "m³") else 1)
    return out


def patient(call, tries=3, wait=5):
    """Retry when Bright is busy or briefly broken."""
    for n in range(tries):
        try:
            return call()
        except urllib.error.HTTPError as err:
            if n == tries - 1 or (err.code != 429 and err.code < 500):
                raise
            time.sleep(wait * (n + 1))


def days_back(usage):
    """Bright can fill in history over several days, so keep asking for 90 days until most of it is here."""
    return 9 if sum(1 for v in usage["d"].values() if v[2]) >= 60 else 90


def pull_meter(user, password, usage, today):
    head = {"applicationId": GLOW_APP}
    try:
        auth = patient(lambda: fetch(GLOW + "/auth", head, {"username": user, "password": password}))
    except urllib.error.HTTPError as err:
        if err.code in (400, 401, 403):
            raise LoginFailed from None
        raise
    if not auth.get("valid") or not auth.get("token"):
        raise LoginFailed
    head["token"] = auth["token"]
    found = meter_resources(lambda path: patient(lambda: fetch(GLOW + path, head)))
    if "e" not in found:
        return False
    start = today - dt.timedelta(days=days_back(usage))
    now = dt.datetime.now(UTC).replace(microsecond=0, tzinfo=None)
    fresh, failed, worked = {}, [], 0
    for kind, (rid, factor) in found.items():
        last, step = today, 9  # newest first, so a gap in old history never blocks recent days
        while last >= start:
            day = max(last - dt.timedelta(days=step - 1), start)
            until = min(dt.datetime.combine(last, dt.time(23, 59, 59)), now)
            q = urllib.parse.urlencode({"from": f"{day}T00:00:00", "to": until.isoformat(),
                                        "period": "PT30M", "offset": 0, "function": "sum"})
            try:
                data = patient(lambda: fetch(f"{GLOW}/resource/{rid}/readings?{q}", head)).get("data", [])
                worked += 1
            except urllib.error.HTTPError as err:
                failed.append(err.code)
                if err.code == 400:  # Bright refuses ranges that start before its history does
                    if step == 1:
                        break
                    step = 1  # go a day at a time to find where it begins
                    continue
                data = []
            for stamp, value in data:
                t = dt.datetime.fromtimestamp(stamp, UTC).astimezone(LONDON)
                slots = fresh.setdefault(str(t.date()), {}).setdefault(kind, [0] * 48)
                slots[t.hour * 2 + t.minute // 30] += (value or 0) * factor
            last = day - dt.timedelta(days=1)
    if failed:
        print(f"Meter requests: {worked} worked, {len(failed)} failed with codes {sorted(set(failed))}")
    if not worked:
        raise RuntimeError("no readings request worked")
    usage["gas"] = "g" in found
    return store_days(usage, fresh, today)


def store_days(usage, fresh, today):
    """Merge new half-hours. A day counts as complete once electricity shows in nearly every slot."""
    any_data = bool(usage["d"])
    for date, kinds in fresh.items():
        e, g = kinds.get("e"), kinds.get("g")
        if not e or sum(e) <= 0:
            continue
        done = date < str(today) and sum(1 for x in e if x > 0) >= 46
        prev = usage["d"].get(date)
        if prev and prev[2] and not done:
            continue
        usage["d"][date] = [round(sum(e), 3), round(sum(g), 3) if g else 0, int(done)]
        usage["h"][date] = {"e": [round(x, 3) for x in e], "g": [round(x, 3) for x in g] if g else []}
        any_data = True
    for old in sorted(usage["h"])[:-KEEP_HALF_HOURS]:
        del usage["h"][old]
    return any_data


# ---------- seasonal shape ----------

def shape(state, kind):
    """Monthly shares of a year's use, from bills once they cover most of a year. Same method as the app."""
    total, count = [0.0] * 12, [0] * 12
    for path, bill in state.items():
        if not path.startswith("bills/") or not bill:
            continue
        value, a, b = float(bill.get(kind + "k") or 0), day_of(bill.get("from")), day_of(bill.get("to"))
        if not value or not a or not b or not 0 <= (b - a).days < 400:
            continue
        length = (b - a).days + 1
        for i in range(length):
            m = (a + dt.timedelta(days=i)).month - 1
            total[m] += value / length
            count[m] += 1
    default = WE if kind == "e" else WG
    if sum(count) < 300:
        return default
    rate = [t / c if c else 0 for t, c in zip(total, count)]
    if any(not r and not (rate[m - 1] and rate[(m + 1) % 12]) for m, r in enumerate(rate)):
        return default
    size = [31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]
    year = [(r or (rate[m - 1] + rate[(m + 1) % 12]) / 2) * size[m] for m, r in enumerate(rate)]
    return [y / sum(year) for y in year]


# ---------- alerts ----------

def day_of(s):
    try:
        return dt.date.fromisoformat(str(s)[:10])
    except ValueError:
        return None


def money(n):
    return f"£{n:,.0f}"


def nice(d):
    return f"{d.day} {d:%B}"


def pick(offers, e, g):
    """Same choice as the app: quotes within £25 a year count as equal, then the lower exit fee wins."""
    if not offers:
        return None
    low = min(annual(o, e, g) for o in offers)
    return min((o for o in offers if annual(o, e, g) - low <= 25),
               key=lambda o: (float(o.get("fee") or 0), annual(o, e, g)))


def alerts(state, usage, market, today):
    """List of (key, tab, title, body). A key is only ever sent once."""
    out, home = [], state.get("app/settings") or {}
    plan, use = home.get("plan") or {}, home.get("usage") or {}
    e, g = float(use.get("e") or 0), float(use.get("g") or 0)
    offers = [v for k, v in state.items() if k.startswith("offers/") and v]
    best = pick(offers, e, g)
    nxt = home.get("next") or {}
    start = day_of(nxt.get("start"))
    waiting = bool(start and start > today)
    if start and not waiting:
        plan = nxt
    if start and (start - today).days in (0, 1):
        when = "today" if start == today else "tomorrow"
        out.append((f"start-{when}-{start}", "energy", f"Your new tariff starts {when}",
                    "Take a gas and electricity reading " + ("now." if start == today else "tomorrow.")))
    end = None if waiting else day_of(plan.get("end"))  # nothing to chase once a new fix is confirmed
    if end:
        left = (end - today).days
        step = next((n for n in (0, 1, 3, 14, 49) if 0 <= left <= n), None)
        if step == 0:
            out.append((f"end0-{end}", "energy", "Your energy fix ends today", "Take a gas and electricity reading now."))
        elif step is not None:
            days = "1 day" if left == 1 else f"{left} days"
            body = f"Your fix ends on {nice(end)}. There is no exit fee to switch from here."
            if best and e:
                body += f" {best['name']} is your best quote at {money(annual(best, e, g))} a year."
            out.append((f"end{step}-{end}", "switch", f"{days} to switch energy", body))
        elif left > 49 and best and plan.get("eu") and e:
            fee = 2 * float(plan.get("fee") or 0)
            gain = (annual(plan, e, g) - annual(best, e, g)) * left / 365 - fee
            seen = day_of(best.get("seen"))
            if gain > 25 and seen and (today - seen).days <= 14:
                out.append((f"deal-{best['name']}-{best.get('eu')}", "switch", "A deal beats your fix",
                            f"{best['name']} would save about {money(gain)} after exit fees."))
    week_on = today + dt.timedelta(days=7)
    if home.get("heat") and today.month in (3, 10) and today.weekday() == 6 and week_on.month != today.month:
        out.append((f"clock-{today}", "heating", "The clocks have changed",
                    "Check your thermostat shows the right time, or the heating will run an hour out."))
    net_end = day_of((home.get("net") or {}).get("end"))
    if net_end:
        left = (net_end - today).days
        step = next((n for n in (7, 30) if 0 <= left <= n), None)
        if step:
            out.append((f"net{step}-{net_end}", "internet", "Broadband contract ending",
                        f"It ends on {nice(net_end)}. Compare deals or ask for a better price."))
    cap = market["cap"]
    if 0 <= (today - day_of(cap["from"])).days <= 14:
        out.append((f"cap-{cap['from']}", "switch", "New price cap in your region",
                    f"Electricity {cap['eu']}p and gas {cap['gu']}p per kWh from {nice(day_of(cap['from']))}."))
    full = sorted(k for k, v in usage["d"].items() if v[2])
    if full:
        last, prior = full[-1], full[-15:-1]
        if len(prior) >= 7 and (today - day_of(last)).days <= 3:
            for i, fuel in ((0, "electricity"), (1, "gas")):
                usual = sum(usage["d"][k][i] for k in prior) / len(prior)
                got = usage["d"][last][i]
                if got > usual * 1.6 and got - usual > (4 if i == 0 else 20):
                    out.append((f"spike{i}-{last}", "energy", f"High {fuel} use on {nice(day_of(last))}",
                                f"{got:.0f} kWh, against a usual {usual:.0f}. Was something left on?"))
        if (today - day_of(last)).days >= 5:
            out.append((f"gap-{last}", "energy", "Meter readings have stopped",
                        f"The last full day was {nice(day_of(last))}. Check the Bright app."))
    if today.day <= 5:
        month = (today.replace(day=1) - dt.timedelta(days=1)).strftime("%Y-%m")
        got = [usage["d"][k] for k in full if k.startswith(month)]
        if len(got) >= 20 and e:
            m = int(month[5:]) - 1
            days = (today.replace(day=1) - dt.timedelta(days=1)).day
            scale = days / len(got)
            te, tg = sum(x[0] for x in got) * scale, sum(x[1] for x in got) * scale
            text = f"About {te:.0f} kWh of electricity" + (f" and {tg:.0f} kWh of gas" if tg else "")
            if tg and plan.get("eu") and day_of(plan.get("end")) and day_of(plan["end"]) >= today:
                cost = (te * float(plan["eu"]) + tg * float(plan["gu"] or 0)
                        + days * (float(plan["es"] or 0) + float(plan["gs"] or 0))) / 100
                text += f", costing about {money(cost)}"
            pace = round((te / (e * shape(state, "e")[m]) - 1) * 100)
            text += f". Electricity was {abs(pace)}% {'above' if pace > 0 else 'below'} the expected pace." if pace else "."
            out.append((f"month-{month}", "energy", "Last month's energy", text))
    return out


def send(state, usage, items):
    """Push each unsent item to each device. Returns False if any delivery failed."""
    from pywebpush import WebPushException, webpush
    devices = [v for k, v in state.items() if k.startswith("push/") and v]
    sent, ok = usage["sent"], True
    for dev in devices:
        tag = hashlib.sha256(dev["sub"]["endpoint"].encode()).hexdigest()[:10]
        if f"{tag}:gone" in sent:
            continue
        hello = ("hello", "home", "EnergyCheck is connected", "The daily job can now reach this phone.")
        for key, tab, title, body in [hello, *items]:
            if f"{tag}:{key}" in sent:
                continue
            try:
                webpush(dev["sub"], json.dumps({"title": title, "body": body, "tab": tab}), ttl=86400,
                        vapid_private_key=dev["priv"], vapid_claims={"sub": "mailto:energycheck@users.noreply.github.com"})
                sent.append(f"{tag}:{key}")
            except WebPushException as err:
                if err.response is not None and err.response.status_code in (404, 410):
                    sent.append(f"{tag}:gone")
                    break
                ok = False
    usage["sent"] = sent[-400:]
    return ok


# ---------- run ----------

def main(folder):
    now = dt.datetime.now(LONDON)
    today = now.date()
    cfg = json.loads((ROOT / "docs/config.json").read_text())
    market_file, usage_file, state_file = (folder / f for f in ("market.json", "usage.json", "state.json"))
    market = json.loads(market_file.read_text())
    status = {"ran": now.isoformat(timespec="minutes"), "cap": "ok", "meter": "nologin", "key": "none", "alerts": "none"}
    try:
        if update_cap(market, read_cap(fetch(CAP_URL), cfg["region"])):
            market_file.write_text(json.dumps(market, indent=1, ensure_ascii=False) + "\n")
    except Exception as err:  # keep yesterday's rates
        status["cap"] = "error"
        print("Price cap not updated:", type(err).__name__)
    passphrase = os.environ.get("DATA_PASSPHRASE", "")
    if passphrase:
        key = derive(passphrase, cfg)
        usage, state, readable = {"d": {}, "h": {}, "sent": []}, {}, True
        if usage_file.exists():
            try:
                usage = unseal(usage_file.read_text(), key)
            except Exception:
                readable = False
        if state_file.exists():
            try:
                state = {k: x["v"] for k, x in unseal(state_file.read_text(), key).items()}
            except Exception:
                readable = False
        status["key"] = "ok" if readable else "mismatch"
        if readable:
            before = json.dumps(usage, sort_keys=True)
            user, password = os.environ.get("BRIGHT_USERNAME", ""), os.environ.get("BRIGHT_PASSWORD", "")
            if user and password:
                try:
                    status["meter"] = "ok" if pull_meter(user, password, usage, today) else "waiting"
                    status["gas"] = bool(usage.get("gas"))
                except LoginFailed:
                    status["meter"] = "login"
                except Exception as err:
                    status["meter"] = "error"
                    print("Meter not read:", type(err).__name__, getattr(err, "code", ""))
            if any(k.startswith("push/") and v for k, v in state.items()):
                try:
                    status["alerts"] = "ok" if send(state, usage, alerts(state, usage, market, today)) else "error"
                except Exception as err:
                    status["alerts"] = "error"
                    print("Alerts not sent:", type(err).__name__)
            if json.dumps(usage, sort_keys=True) != before or not usage_file.exists():
                usage_file.write_text(seal(usage, key))
    (folder / "status.json").write_text(json.dumps(status) + "\n")
    print("Finished:", {k: v for k, v in status.items() if k != "ran"})


if __name__ == "__main__":
    main(pathlib.Path(sys.argv[1]))
