import time, json, os, re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from . import config as c, shopify, telegram, report, costs, tiktok_connect, etsy, etsy_connect
STATE = os.environ.get("STATE_PATH", "state.json")  # use a Railway volume for persistence
def redact(msg):
    for k in ("TELEGRAM_BOT_TOKEN", "SHOPIFY_ADMIN_TOKEN", "SHOPIFY_CLIENT_SECRET", "SHOPIFY_CLIENT_ID", "META_ACCESS_TOKEN", "KLAVIYO_API_KEY"):
        v = os.environ.get(k)
        if v: msg = msg.replace(v, "[REDACTED]")
    msg = re.sub(r"shp(?:at|ca|ss)_[A-Za-z0-9]+", "[REDACTED]", msg)
    return re.sub(r"bot\d+:[A-Za-z0-9_-]+", "bot[REDACTED]", re.sub(r"access_token=[^&\s]+", "access_token=[REDACTED]", msg))
def alert_send(text):
    """Sale alerts go to the home chat, plus any chat ids in ALERT_EXTRA_CHAT_IDS (comma-separated)."""
    telegram.send(text)
    for cid in [x.strip() for x in (os.environ.get("ALERT_EXTRA_CHAT_IDS") or "").split(",") if x.strip()]:
        for attempt in range(3):                      # a network blip must not silently drop a recipient's alert
            try: telegram.send(text, chat_id=cid); break
            except Exception as e:
                print(f"extra alert recipient failed (try {attempt + 1}/3): {type(e).__name__}")
                if attempt < 2: time.sleep(2 * (attempt + 1))
def load():
    try: s = json.load(open(STATE))
    except Exception: s = {}
    s.setdefault("alerted", []); s.setdefault("recheck", {}); s.setdefault("seen", []); s.setdefault("pending", []); s.setdefault("last_poll", None); s.setdefault("sent_slots", [])
    return s
def etsy_poll(s, max_age_h):
    """Etsy receipts touched since the last check. Alerts only fresh paid receipts by their
    original sale time, seeds everything else silently; first-ever run seeds without alerts.
    Failures never touch Shopify reporting: the caller catches everything."""
    es = s.setdefault("etsy", {"last_poll": None, "seen": [], "alerted": []})
    fresh_etsy = not es["last_poll"]
    now = datetime.now(timezone.utc)
    # First-ever poll seeds only a short recent window (full history would page thousands of
    # receipts every cycle); anything older is picked up later only if it changes.
    if es["last_poll"]:
        since = (datetime.fromisoformat(es["last_poll"]) - timedelta(minutes=5)).timestamp()
    else:
        since = (now - timedelta(hours=max(max_age_h, 48))).timestamp()
    for r in etsy.modified_since(since):
        rid = r["receipt_id"]
        if rid in es["alerted"]:
            continue
        age_h = (now - r["created"]).total_seconds() / 3600
        if not fresh_etsy and 0 <= age_h <= max_age_h:
            alert_send(etsy.sale_message(r, etsy.receipt_profit(r)))
            es["alerted"].append(rid)
            print(f"alert (etsy): receipt {rid} sold {r['created'].isoformat()}")
        elif rid not in es["seen"]:
            es["seen"].append(rid)
            if not fresh_etsy: print(f"seeded (no alert): etsy receipt {rid} sold {r['created'].isoformat()}")
    es["seen"] = es["seen"][-2000:]; es["alerted"] = es["alerted"][-2000:]
    es["last_poll"] = now.isoformat()
def save(s):
    """Atomic write: temp file in the same directory, fsync, rename."""
    tmp = STATE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(s, f); f.flush(); os.fsync(f.fileno())
    os.replace(tmp, STATE)
def check_state_path():
    d = os.path.dirname(os.path.abspath(STATE))
    try:
        os.makedirs(d, exist_ok=True)
        t = os.path.join(d, ".write_test"); open(t, "w").write("x"); os.remove(t)
    except Exception as e:
        print(f"WARNING: state path {STATE} is not writable ({type(e).__name__}); alerts may repeat after restarts"); return
    if not (os.path.ismount(d) or os.stat(d).st_dev != os.stat("/").st_dev):
        print(f"WARNING: {STATE} is not on a mounted volume. State is lost on every redeploy, which can re-send old alerts. Mount a Railway volume and set STATE_PATH=/data/state.json")
    else:
        print(f"state path {STATE} is on a mounted volume")
def new_sale_decision(o, s, keep_ids, max_age_h):
    """Returns 'alert', 'seed' (mark seen silently) or 'skip' (leave for later)."""
    if o["id"] in s.get("alerted", []): return "skip"
    if o["id"] in s["seen"] and o["id"] not in s.get("recheck", {}): return "skip"
    if o["cancelledAt"]: return "seed" if o["id"] not in s["pending"] else "skip"
    age_h = (datetime.now(timezone.utc) - datetime.fromisoformat(o["createdAt"].replace("Z", "+00:00"))).total_seconds() / 3600
    st = o.get("displayFinancialStatus")
    if st in ("PENDING", "AUTHORIZED", "PARTIALLY_PAID", "UNPAID"):
        if age_h <= 24 * 7 and o["id"] not in s["pending"]: s["pending"].append(o["id"])
        return "skip"
    if o["id"] not in keep_ids: return "seed"         # marketplace, wholesale, voided, refunded etc.
    if age_h <= max_age_h: return "alert"              # genuinely new order
    if o["id"] in s["pending"]: return "alert"         # we saw it unpaid and it has since been paid
    return "seed"                                      # older order that was just touched: never alert
def marketplace_sale_decision(o, s, max_age_h):
    """Identified marketplace (Amazon) order. 'alert' only a fresh PAID sale by ORIGINAL
    marketplace sale time (processedAt); 'seed' silently anything stale, future-dated,
    undated or cancelled; 'skip' leaves a fresh unpaid order for a later poll. Pending ids
    are never remembered, so an old imported unpaid order that later flips paid seeds instead
    of replaying as a new sale."""
    if o["id"] in s.get("alerted", []): return "skip"
    if o["id"] in s["seen"] and o["id"] not in s.get("recheck", {}): return "skip"
    if o["cancelledAt"]: return "seed"
    if costs.amazon_order_id(o) and costs.is_draft_copy(o): return "seed"   # manual draft copy of an Amazon order: never a new sale
    pa = o.get("processedAt")
    if not pa: return "seed"                             # original sale date unknown: never alert
    try: age_h = (datetime.now(timezone.utc) - datetime.fromisoformat(pa.replace("Z", "+00:00"))).total_seconds() / 3600
    except Exception: return "seed"
    if age_h < -0.25 or age_h > max_age_h: return "seed"   # future-dated past clock skew, or stale import
    st = o.get("displayFinancialStatus")
    if st == "PAID": return "alert"                      # a new sale, nothing else
    if st in ("PENDING", "AUTHORIZED", "PARTIALLY_PAID", "UNPAID"):
        return "skip"                                    # fresh but unpaid: re-evaluate next poll
    return "seed"                                        # REFUNDED / PARTIALLY_REFUNDED / VOIDED / EXPIRED / unknown: never a new-sale alert
def record_sale_decision(o, s, decision, max_age_h, marketplace=False):
    """Keep legacy seen IDs safe, but revisit new silent seeds if payment changes."""
    oid = o["id"]
    first_seen = oid not in s["seen"]
    if first_seen: s["seen"].append(oid)
    if oid in s["pending"]: s["pending"].remove(oid)
    if decision == "alert":
        if oid not in s.setdefault("alerted", []): s["alerted"].append(oid)
        s.setdefault("recheck", {}).pop(oid, None)
    else:
        stamp = o.get("processedAt" if marketplace else "createdAt")
        try:
            expires = datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp() + max_age_h * 3600
        except (AttributeError, TypeError, ValueError):
            expires = 0
        # Only newly seeded orders enter recheck. Never replay legacy seen orders.
        if expires > time.time() and (first_seen or oid in s.setdefault("recheck", {})):
            s["recheck"][oid] = expires
    save(s)
    return first_seen

def main():
    tiktok_connect.start()
    s = load()
    fresh = not s["last_poll"]
    check_state_path()
    print(f"state: {len(s['seen'])} seen orders, last_poll {s['last_poll']}" + (" (NO SAVED STATE: new deploy or no volume at STATE_PATH=" + STATE + ")" if fresh else ""))
    from .version import VERSION
    print("starting", VERSION, "costs.json", costs.config_tag())
    if not c.DRY_RUN: telegram.startup_check()
    if not s["last_poll"]:
        s["last_poll"] = datetime.now(timezone.utc).isoformat()
    while True:
        try:
            since = (datetime.fromisoformat(s["last_poll"]) - timedelta(minutes=0 if fresh else 5)).strftime("%Y-%m-%dT%H:%M:%SZ")
            cogs = costs.load_cogs()
            got = shopify.orders(since, field="updated_at")
            keep_ids = {o["id"] for o in costs.split_wholesale(costs.split_marketplace(got)[0])[0]}  # marketplace first, then wholesale
            mp_ids = {o["id"] for o in costs.split_marketplace(got)[1]}
            max_age_h = float(os.environ.get("ALERT_MAX_AGE_HOURS", "6"))
            s["recheck"] = {oid: expiry for oid, expiry in s["recheck"].items() if expiry > time.time()}
            for o in got:
                if o["id"] in mp_ids:
                    d = marketplace_sale_decision(o, s, max_age_h)
                    if d == "alert":
                        alert_send(report.amazon_sale_message(o))
                        print(f"alert (amazon): order {o.get('name')} id {o['id'].split('/')[-1]} status {o.get('displayFinancialStatus')} sold {o.get('processedAt')}")
                    if d in ("alert", "seed"):
                        first_seen = record_sale_decision(o, s, d, max_age_h, marketplace=True)
                        if d == "seed" and first_seen: print(f"seeded (no alert): order {o.get('name')} status {o.get('displayFinancialStatus')} source {o.get('sourceName')} sold {o.get('processedAt')}")
                    continue
                d = new_sale_decision(o, s, keep_ids, max_age_h)
                if d == "alert":
                    alert_send(report.sale_message(o, cogs))
                    print(f"alert: order {o.get('name')} id {o['id'].split('/')[-1]} status {o.get('displayFinancialStatus')} source {o.get('sourceName')} created {o.get('createdAt')} updated {o.get('updatedAt')}")
                if d in ("alert", "seed"):
                    first_seen = record_sale_decision(o, s, d, max_age_h)
                    if d == "seed" and first_seen: print(f"seeded (no alert): order {o.get('name')} status {o.get('displayFinancialStatus')} created {o.get('createdAt')} updated {o.get('updatedAt')}")
            if etsy.available():
                try: etsy_poll(s, max_age_h)
                except Exception as e: print("etsy poll error:", redact(type(e).__name__))
            s["alerted"] = s["alerted"][-5000:]
            s["seen"] = s["seen"][-5000:]; s["pending"] = s["pending"][-500:]
            s["last_poll"] = datetime.now(timezone.utc).isoformat()
            now = datetime.now(ZoneInfo(c.TZ)); today = now.strftime("%Y-%m-%d")
            for t in c.TIMES:
                slot = f"{today} {t}"
                if now.strftime("%H:%M") >= t and slot not in s["sent_slots"]:
                    telegram.send(report.scoreboard())
                    # creative report disabled in v1: report.creative_report()
                    s["sent_slots"] = (s["sent_slots"] + [slot])[-20:]
            now_w = datetime.now(ZoneInfo(c.TZ)); wk = (now_w - timedelta(days=now_w.weekday())).strftime("%Y-%m-%d")
            days = ["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"]
            if (days.index(c.WEEKLY_DAY) if c.WEEKLY_DAY in days else 0) == now_w.weekday() and now_w.strftime("%H:%M") >= c.WEEKLY_TIME \
               and wk not in s.setdefault("weekly_sent", []) and time.time() > s.get("weekly_retry_after", 0):
                try:
                    telegram.send(report.weekly_recap()); s["weekly_sent"] = (s["weekly_sent"] + [wk])[-10:]; save(s)
                except Exception as e:
                    print("weekly recap error:", redact(type(e).__name__ + ": " + str(e))); s["weekly_retry_after"] = time.time() + 600
            s["tg_offset"], reqs = telegram.commands(s.get("tg_offset", 0))
            for chat_id, p_ in reqs:
                if p_ == "etsyconnect":
                    if str(chat_id) != str(telegram._chat_id()) or not isinstance(chat_id, int) or chat_id <= 0:
                        continue  # Never publish a connection capability in a group.
                    try:
                        link = etsy_connect.new_link()
                        telegram.send("Connect Etsy to goatbot: " + link + "\nThis private link expires in 15 minutes. Goatbot will read shop and order data only; nothing is listed or changed. Reporting begins after the first orders are verified.", chat_id=chat_id)
                    except Exception:
                        telegram.send("Etsy connection is not configured yet. Existing reporting is unchanged.", chat_id=chat_id)
                elif p_ == "tiktokconnect":
                    if str(chat_id) != str(telegram._chat_id()) or not isinstance(chat_id, int) or chat_id <= 0:
                        continue  # Never publish a connection capability in a group.
                    try:
                        link = tiktok_connect.new_link()
                        telegram.send("Connect TikTok to goatbot: " + link + "\nThis private link expires in 15 minutes. TikTok will show broad permissions. Reporting remains disabled until account verification.", chat_id=chat_id)
                    except Exception:
                        telegram.send("TikTok connection is not configured yet. Existing reporting is unchanged.", chat_id=chat_id)
                elif p_ == "costs":
                    csv_text, n, n_no, n_un = report.costs_template()
                    telegram.send_document("cost-mapping.csv", csv_text, f"{n} products/variants from the last {c.COSTS_DAYS} days; {n_un} are not mapped in costs.json, {n_no} have no Shopify cost per item set. Add the unmapped ones to costs.json.", chat_id=chat_id)
                elif p_ == "breakdown": telegram.send(report.breakdown(), chat_id=chat_id)
                elif p_.startswith("order "): telegram.send(report.explain_order(p_.split(" ", 1)[1], set(s["seen"])), chat_id=chat_id)
                elif p_ == "top":
                    for part in report.top_report(): telegram.send(part, chat_id=chat_id)
                elif p_ == "week": telegram.send(report.weekly_recap(), chat_id=chat_id)
                elif p_ == "unmapped": telegram.send(report.unmapped_report(), chat_id=chat_id)
                else: telegram.send(report.scoreboard(p_), chat_id=chat_id)
            save(s)
        except Exception as e:
            print("error:", redact(type(e).__name__ + ": " + str(e)))
        time.sleep(c.POLL)
if __name__ == "__main__": main()
