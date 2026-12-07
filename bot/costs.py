import csv, json, os, re
from . import config as c
_cfg = {}
def load_config():
    """costs.json (COSTS_JSON env, default costs.json). Missing file = empty config."""
    p = os.environ.get("COSTS_JSON", "costs.json")
    if p not in _cfg:
        try: _cfg[p] = json.load(open(p))
        except Exception as e:
            print("costs.json not loaded: " + type(e).__name__); _cfg[p] = {}
    return _cfg[p]
def load_cogs():
    """Optional CSV override: columns sku,cogs (extra columns ignored, blank cogs skipped)."""
    if not os.path.exists(c.COGS_CSV): return {}
    out = {}
    with open(c.COGS_CSV, newline="") as f:
        for r in csv.DictReader(f):
            k, v = (r.get("sku") or "").strip(), (r.get("cogs") or "").strip()
            if k and v:
                try: out[k] = float(v.replace("$", ""))
                except ValueError: pass
    return out
def line_key(li):
    v = li.get("variant") or {}
    return (li.get("sku") or v.get("sku") or "").strip() or li["title"]
def norm(x):
    return " ".join(re.sub(r"[^a-z0-9]+", " ", (x or "").lower()).split())
def fields(li):
    """All text we match on: line title, name, variant title, product title/type, tags, sku."""
    p = li.get("product") or {}; v = li.get("variant") or {}
    sku = ((li.get("sku") or v.get("sku")) or "").strip()
    texts = [li.get("title"), li.get("name"), li.get("variantTitle"), v.get("title"), p.get("title")]
    return sku, [norm(t) for t in texts if t], norm(p.get("productType")), {norm(t) for t in (p.get("tags") or [])}
def classify(li, cfg=None):
    """Matching costs.json item or None. SKU, SKU prefix, product type, tag, then title substring."""
    cfg = load_config() if cfg is None else cfg
    sku, texts, ptype, tags = fields(li)
    for it in cfg.get("items", []):
        if sku and (sku in it.get("skus", []) or any(sku.lower().startswith(x.lower()) for x in it.get("sku_prefixes", []))): return it
        if ptype and ptype in {norm(x) for x in it.get("product_types", [])}: return it
        if tags & {norm(x) for x in it.get("tags", [])}: return it
        for sub in it.get("title_contains", []):
            n = norm(sub)
            if n and any(n in t for t in texts): return it
    return None
def resolve(li, cfg=None):
    """(item, is_default). Falls back to unmapped_default unless an exclude word appears."""
    cfg = load_config() if cfg is None else cfg
    it = classify(li, cfg)
    if it: return it, False
    d = cfg.get("unmapped_default")
    if d:
        _, texts, ptype, tags = fields(li)
        blob = " ".join(texts + [ptype] + sorted(tags))
        if not any(norm(w) in blob for w in d.get("exclude_words", [])): return d, True
    return None, False
def display(li):
    return (li.get("name") or li.get("title") or "").strip()
def unit_cost(li, cogs, cfg=None):
    """costs.json item, then CSV override by sku, then Shopify unit cost. None if none."""
    cfg = load_config() if cfg is None else cfg
    it, _ = resolve(li, cfg)
    if it:
        if "unit_cost" in it: return float(it["unit_cost"])
        t = cfg.get("unit_costs_by_type", {}).get(it.get("type"))
        if t is not None: return float(t)
    k = line_key(li)
    if k in cogs: return cogs[k]
    uc = (((li.get("variant") or {}).get("inventoryItem") or {}).get("unitCost") or {}).get("amount")
    return float(uc) if uc not in (None, "") else None
def books_in(li, it):
    if not it: return 0
    return it.get("books_per_unit", 1 if it.get("type") == "book" else 0)
def _tier(books, tiers, cfg):
    """(cost, estimated?). Exact tier, else linear interpolation between neighbours,
    else extrapolation above the top tier at shipping_extrapolate_per_book."""
    t = {int(k): float(v) for k, v in tiers.items()}
    if books in t: return t[books], False
    lo = [k for k in t if k < books]; hi = [k for k in t if k > books]
    if lo and hi:
        a, b = max(lo), min(hi)
        return t[a] + (t[b] - t[a]) * (books - a) / (b - a), True
    if hi: return t[min(hi)], True
    top = max(t)
    return t[top] + float(cfg.get("shipping_extrapolate_per_book", 0)) * (books - top), True
COUNT_STATUSES = None
def real_fee(o):
    """(fee, True) from Shopify Payments transaction fees on successful sale/capture transactions, else (None, False)."""
    tot, found = 0.0, False
    for t in o.get("transactions") or []:
        if t.get("kind") not in ("SALE", "CAPTURE") or t.get("status") != "SUCCESS": continue
        for f in t.get("fees") or []:
            try:
                tot += float(f["amount"]["amount"]) + float((f.get("taxAmount") or {}).get("amount") or 0); found = True
            except Exception: pass
    return (tot, True) if found else (None, False)
def filter_status(orders):
    """Keep paid and partially refunded orders (costs.json order_statuses overrides). Orders without status data are kept."""
    allowed = {x.upper() for x in load_config().get("order_statuses", ["PAID", "PARTIALLY_REFUNDED"])}
    zero = load_config().get("exclude_zero_total", True)
    return [o for o in orders if (not o.get("displayFinancialStatus") or o["displayFinancialStatus"] in allowed)
            and not (zero and is_zero_total(o))]
def is_zero_total(o):
    try: return float(o["totalPriceSet"]["shopMoney"]["amount"]) < 0.005
    except Exception: return False
def order_costs(o, cogs):
    cfg = load_config()
    gross = float(o["totalPriceSet"]["shopMoney"]["amount"])
    def _m(k):
        try: return float(o[k]["shopMoney"]["amount"])
        except Exception: return None
    tax = _m("totalTaxSet") or 0.0
    rev = gross - tax                      # sales tax is not income; shipping charged stays in revenue
    fee, fee_real = real_fee(o)
    if fee is None: fee, fee_real = gross * c.FEE_PCT / 100 + c.FEE_FIXED, False
    cur = _m("currentTotalTaxSet")
    tax_refunded = max(0.0, tax - cur) if cur is not None else 0.0
    cg, missing, lines, books, nonbook, gift_set, tags = 0.0, [], 0, 0, False, False, set()
    unmapped, assumed_books, ground = [], [], False
    units_cost = pack_cost = 0.0
    dropship = other = 0
    for li in o["lineItems"]["nodes"]:
        lines += 1
        it, is_def = resolve(li, cfg)
        if it and it.get("drop_ship"): dropship += 1
        else: other += 1
        u = unit_cost(li, cogs, cfg)
        if u is None: missing.append(line_key(li))
        else: cg += u * li["quantity"]; units_cost += u * li["quantity"]
        b = books_in(li, it)
        books += b * li["quantity"]
        if not b: nonbook = True
        if it and it.get("gift_set"): gift_set = True
        if it and it.get("ships_ground"): ground = True
        if it and it.get("assumed"): tags.add("estimated: " + it["assumed"])
        if it and it.get("wholesale"): tags.add("wholesale orders use retail packaging/label rules")
        if is_def: assumed_books.append(display(li)); tags.add("unmapped products assumed to be books")
        elif not it: unmapped.append(display(li))
    dropship_only = dropship > 0 and other == 0
    # packaging: first matching rule in costs.json (drop-ship-only orders never get packaging)
    pk = cfg.get("packaging_costs", {})
    if pk and cfg.get("packaging_rules") and not dropship_only:
        boxes = None
        for r in cfg["packaging_rules"]:
            w = r.get("when", {})
            if w.get("gift_set") and not gift_set: continue
            if "min_books" in w and books < w["min_books"]: continue
            if "max_books" in w and books > w["max_books"]: continue
            boxes = r["boxes"]
            if r.get("assumed"): tags.add("packaging assumed: " + r["assumed"])
            break
        if boxes: pack_cost = sum(float(pk.get(x, 0)) for x in boxes); cg += pack_cost
    # shipping label (drop-ship-only orders buy no label; delivery is inside the unit cost)
    tiers = cfg.get("shipping_label_by_books")
    if dropship_only:
        ship = 0.0
    elif tiers:
        if books > 0:
            ship, est = _tier(books, tiers, cfg)
            if est: tags.add("label cost estimated (interpolated/extrapolated) for some book counts")
        elif cfg.get("no_book_shipping") is not None: ship = float(cfg["no_book_shipping"])
        else:
            ship, _ = _tier(1, tiers, cfg); tags.add("label cost for orders with no books assumed")
        if nonbook and books > 0 and cfg.get("non_book_adds_shipping") is None:
            tags.add("extra shipping for non-book items assumed $0")
        elif nonbook and books > 0: ship += float(cfg["non_book_adds_shipping"])
    else:
        ship = c.SHIP_DEFAULT
        if not ship: tags.add("shipping not included yet")
    if tiers and ground and cfg.get("ground_label") is not None: ship = max(ship, float(cfg["ground_label"]))
    express = cfg.get("express_label")
    if express is not None and not dropship_only and any("express" in str((x or {}).get("title") or "").lower() for x in ((o.get("shippingLines") or {}).get("nodes") or [])):
        ship = float(express); tags.add("express label flat rate")
    ret = max(0.0, float(o["totalRefundedSet"]["shopMoney"]["amount"]) - tax_refunded)
    return {"fee_real": fee_real, "tax": tax, "revenue": rev, "fees": fee, "cogs": cg, "shipping": ship, "returns": ret,
            "missing_cogs": missing, "lines": lines, "books": books, "tags": tags,
            "unmapped": unmapped, "assumed_books": assumed_books,
            "units_cost": units_cost, "packaging": pack_cost}

def is_low_price_book(li, r=None):
    r = r or (load_config().get("wholesale") or {}).get("low_price_book_rule") or {}
    try: price = float(li["originalUnitPriceSet"]["shopMoney"]["amount"])
    except Exception: return False
    blob = " ".join(fields(li)[1])
    return price <= float(r.get("max_unit_price", 10)) and any(norm(x) in blob for x in r.get("title_contains", []))
def author_of(li, cfg=None):
    cfg = load_config() if cfg is None else cfg
    blob = " ".join(fields(li)[1]); it = classify(li, cfg)
    if it and it.get("type") == "book":
        for a in cfg.get("authors", []):
            if norm(a) in blob: return a
    return None
def components(li, cfg=None):
    """List of author names inside a known bundle, else None."""
    cfg = load_config() if cfg is None else cfg
    blob = " ".join(fields(li)[1])
    for k, v in cfg.get("bundle_components", {}).items():
        if norm(k) in blob: return v
    return None
def extras(li, cfg=None):
    """Non-book contents of a known bundle/gift set (plush, coloring book, bath book), else None."""
    cfg = load_config() if cfg is None else cfg
    blob = " ".join(fields(li)[1])
    for k, v in cfg.get("bundle_extras", {}).items():
        if norm(k) in blob: return v
    return None
def product_labels(li, cfg=None):
    """The individual products one line item expands into, for the per-product units list.
    A standalone book counts under its author; a known bundle expands into its component
    books plus any non-book contents (bundle_extras); a units_labels title maps to its
    short label; anything else (coloring book, tote, plush, unknown bundles) counts under
    its own mapped or display name - never as a book."""
    cfg = load_config() if cfg is None else cfg
    a = author_of(li, cfg)
    if a: return [a]
    comp = components(li, cfg) or []
    ext = extras(li, cfg) or []
    if comp or ext: return comp + ext
    blob = " ".join(fields(li)[1])
    for k, v in cfg.get("units_labels", {}).items():
        if norm(k) in blob: return [v]
    it = classify(li, cfg)
    if it and it.get("type") not in (None, "book", "bundle", "gift_set"):
        return [it.get("label") or it.get("name") or display(li) or "?"]
    return [display(li) or (it or {}).get("name") or "?"]
def _is_ws_line(li, w):
    sku = ((li.get("sku") or (li.get("variant") or {}).get("sku")) or "").strip()
    blob = " ".join(fields(li)[1])
    r = w.get("low_price_book_rule") or {}
    low = bool(r.get("enabled")) and is_low_price_book(li, r)
    return low or (bool(sku) and any(sku.startswith(x) for x in w.get("sku_prefixes", []))) or \
           any(norm(x) in blob for x in w.get("title_words", []))
def _is_ws_order(o, w):
    tags = {norm(t) for t in (o.get("tags") or [])}
    if tags & {norm(t) for t in w.get("order_tags", [])}: return True
    src = (norm(o.get("sourceName")) + " " + norm((o.get("app") or {}).get("name"))).strip()
    return bool(src) and any(norm(x) and norm(x) in src for x in w.get("source_names", []))
def is_pos_order(o):
    """Shopify POS (in-person point of sale) order: the Admin API sourceName is exactly
    'pos'. Exact match on the normalized value, never a substring, so an app or source
    name that merely contains 'pos' stays counted."""
    return norm(o.get("sourceName")) == "pos"
def split_pos(orders):
    """(online_orders, pos_orders). In-person POS sales are not online-store sales:
    excluded from website revenue, costs, profit, order counts, the sale feed, /costs,
    /unmapped and /top, like wholesale. Unlike marketplace orders they are not reported
    separately anywhere."""
    keep, pos = [], []
    for o in orders:
        (pos if is_pos_order(o) else keep).append(o)
    return keep, pos
def split_wholesale(orders):
    """(retail_orders, n_excluded). Rule in costs.json wholesale.mixed_order_rule.
    POS orders are already gone from the result; n_excluded counts wholesale only."""
    orders = split_pos(filter_status(orders))[0]   # POS removed first; not counted in n_excluded below
    w = load_config().get("wholesale")
    if not w or w.get("mixed_order_rule") == "include_all": return orders, 0
    rule = w.get("mixed_order_rule", "exclude_order"); keep, n = [], 0
    for o in orders:
        lines = o["lineItems"]["nodes"]; ws = [li for li in lines if _is_ws_line(li, w)]
        if not ws and not _is_ws_order(o, w): keep.append(o); continue
        if rule == "exclude_lines" and ws and len(ws) < len(lines) and not _is_ws_order(o, w):
            rest = [li for li in lines if li not in ws]
            rev = sum(float(li["originalUnitPriceSet"]["shopMoney"]["amount"]) * li["quantity"] for li in rest)
            o2 = dict(o); o2["lineItems"] = {"nodes": rest}
            o2["totalPriceSet"] = {"shopMoney": {"amount": str(rev)}}
            o2["totalRefundedSet"] = {"shopMoney": {"amount": "0"}}
            keep.append(o2)
        else: n += 1
    return keep, n

def _mp_cfg():
    m = load_config().get("marketplace")
    return m if m and m.get("enabled", True) else None
def _is_mp_order(o, m):
    """Marketplace-imported order. Positive evidence only, most specific first:
    exact order id (registered after inspection), the seller-id auto-tag,
    then source/app values observed from a real import. Anything else stays counted,
    including sources never seen before."""
    oid = (o.get("id") or "").split("/")[-1]
    if oid and oid in {str(x).split("/")[-1] for x in m.get("order_ids", [])}: return True
    tags = {norm(t) for t in (o.get("tags") or [])}
    if tags & {norm(t) for t in m.get("order_tags", [])}: return True
    src = (norm(o.get("sourceName")) + " " + norm((o.get("app") or {}).get("name"))).strip()
    return bool(src) and any(norm(x) and norm(x) in src for x in m.get("source_names", []))
def amazon_order_id(o):
    """The Amazon order id Marketplace Connect stamps on an order (custom attribute), or None."""
    for a in (o.get("customAttributes") or []):
        if norm(a.get("key")) == "amazon order id" and (a.get("value") or "").strip(): return a["value"].strip()
    return None
def is_draft_copy(o):
    """Order created from a Shopify draft order (e.g. a manual copy made to buy a label)."""
    return "draft" in (norm(o.get("sourceName")) + " " + norm((o.get("app") or {}).get("name")))
def drop_duplicate_amazon(orders):
    """One Shopify order per Amazon order id. A draft-order copy that carries an Amazon order id
    is always dropped (the real Marketplace Connect import is the sale, even when it falls in
    another reporting period). Any other same-id duplicate keeps the earliest created.
    Orders with no Amazon order id are never touched."""
    orders = [o for o in orders if not (amazon_order_id(o) and is_draft_copy(o))]
    by = {}
    for o in orders:
        k = amazon_order_id(o)
        if k: by.setdefault(k, []).append(o)
    drop = set()
    for grp in by.values():
        if len(grp) < 2: continue
        keep = min(grp, key=lambda o: o.get("createdAt") or "")
        drop |= {id(o) for o in grp if o is not keep}
    return [o for o in orders if id(o) not in drop]
def split_marketplace(orders):
    """(retail_orders, marketplace_orders). Unlike wholesale this returns the excluded
    list itself so callers can report separate marketplace revenue from it."""
    orders = drop_duplicate_amazon(orders)
    m = _mp_cfg()
    if not m: return orders, []
    keep, mp = [], []
    for o in orders:
        (mp if _is_mp_order(o, m) else keep).append(o)
    return keep, mp
def marketplace_reason(o):
    """Why an order counts as marketplace, or None."""
    m = _mp_cfg()
    if not m: return None
    oid = (o.get("id") or "").split("/")[-1]
    if oid and oid in {str(x).split("/")[-1] for x in m.get("order_ids", [])}: return "registered order id"
    tags = {norm(t) for t in (o.get("tags") or [])}
    hit = tags & {norm(t) for t in m.get("order_tags", [])}
    if hit: return "order tag " + "/".join(sorted(hit))
    src = (norm(o.get("sourceName")) + " " + norm((o.get("app") or {}).get("name"))).strip()
    for x in m.get("source_names", []):
        if norm(x) and norm(x) in src: return "source/app " + x
    return None
def marketplace_revenue(mp_orders):
    """Amazon sales figures for excluded marketplace orders. Returns a dict:
    {orders, valued, unvalued, revenue}. revenue is a definitive dollar total ONLY when
    every counted order's money fields are actually present and consistent:
    totalPriceSet, totalRefundedSet and totalTaxSet must exist, and a refunded order must
    also carry currentTotalTaxSet (refunded tax). Missing tax does NOT prove the marketplace
    withheld it, and a missing refund field is never zero-filled: such orders make the
    aggregate unavailable (revenue=None) and are counted in unvalued. A paid order whose
    gross is zero is also unvalidated: zero monetary fields on a paid import cannot be
    distinguished from a connector that lacks the order's money data, so a reported 0 is
    never treated as a real $0 sale; it is counted in orders/unvalued, never as revenue. Eligibility is marketplace-specific
    (status allowlist only, cancelled skipped) and deliberately does NOT reuse the retail
    filter, whose zero-total exclusion would silently hide these orders from the count.
    Cohort: orders created in the reported period."""
    n = valued = 0; rev = 0.0
    allowed = {x.upper() for x in load_config().get("order_statuses", ["PAID", "PARTIALLY_REFUNDED"])}
    for o in mp_orders:
        if o.get("cancelledAt"): continue
        st = o.get("displayFinancialStatus")
        if st and st.upper() not in allowed: continue
        n += 1
        def _m(k):
            try: return float(o[k]["shopMoney"]["amount"])
            except Exception: return None
        gross, refunded, tax, cur = _m("totalPriceSet"), _m("totalRefundedSet"), _m("totalTaxSet"), _m("currentTotalTaxSet")
        if gross is None or refunded is None or tax is None: continue          # unvalued: no fabrication
        if gross <= 0: continue                                                # zero-filled paid import: unvalidated, not a real $0 sale
        if refunded > 0 and cur is None: continue                              # refunded tax unknown
        tax_refunded = max(0.0, tax - cur) if cur is not None else 0.0
        rev += (gross - tax) - max(0.0, refunded - tax_refunded); valued += 1
    return {"orders": n, "valued": valued, "unvalued": n - valued,
            "revenue": rev if valued == n and n else (0.0 if n == 0 else None)}
def amazon_profit(o):
    """Profit for a seller-fulfilled (FBM) Amazon order: sale price ex tax - Amazon fees - product cost,
    packaging and label (same rules as website orders). None when the order is not FBM Amazon.
    {"ok": True, profit, fees, estimated} or {"ok": False, why}. Never partial, never zero-filled."""
    if marketplace_name(o) != "Amazon": return None
    if "fbm" not in {norm(t) for t in (o.get("tags") or [])}: return None
    r = marketplace_revenue([o])
    if r["valued"] != 1: return {"ok": False, "why": "sale price not available"}
    f = load_config().get("amazon_fees") or {}
    if f.get("referral_pct") is None: return {"ok": False, "why": "Amazon fee rate not set"}
    try:
        k = order_costs(o, load_cogs())
    except Exception:
        return {"ok": False, "why": "order cost unreadable"}
    if k["missing_cogs"]: return {"ok": False, "why": "product cost missing"}
    rev = r["revenue"]
    fees = rev * float(f["referral_pct"]) / 100 + float(f.get("per_item") or 0) * sum(li["quantity"] for li in o["lineItems"]["nodes"])
    est = bool(f.get("assumed") or k["tags"] or k["assumed_books"])
    return {"ok": True, "profit": rev - fees - k["cogs"] - k["shipping"], "fees": fees, "revenue": rev, "estimated": est}
def marketplace_name(o):
    """'Walmart' when the order carries a Walmart tag (seller id or 'Walmart US'), otherwise 'Amazon'."""
    m = _mp_cfg() or {}
    wt = {norm(t) for t in m.get("walmart_tags", [])}
    return "Walmart" if wt and ({norm(t) for t in (o.get("tags") or [])} & wt) else "Amazon"
def split_by_marketplace(mp_orders):
    """{'Amazon': [...], 'Walmart': [...]} (empty lists kept out)."""
    out = {}
    for o in mp_orders: out.setdefault(marketplace_name(o), []).append(o)
    return out
def marketplace_line(mp_orders, period_label="this period", name="Amazon"):
    """Display line for the excluded marketplace set, or None when there are none."""
    r = marketplace_revenue(mp_orders)
    if not r["orders"]: return None
    if r["revenue"] is None or r["unvalued"]:
        return (f"🛒 {name}: {r['orders']} order(s) placed {period_label} - "
                f"sales unavailable pending amount validation")
    return f"🛒 {name} revenue ${r['revenue']:,.0f}"
def config_tag():
    """Short fingerprint of costs.json so readings can be traced to a config."""
    import hashlib
    try: return hashlib.sha1(open(os.environ.get("COSTS_JSON", "costs.json"), "rb").read()).hexdigest()[:7]
    except Exception: return "none"

def wholesale_reason(o):
    """Why an order counts as wholesale (for /top), or None."""
    w = load_config().get("wholesale")
    if not w or w.get("mixed_order_rule") == "include_all": return None
    tags = {norm(t) for t in (o.get("tags") or [])}
    hit = tags & {norm(t) for t in w.get("order_tags", [])}
    if hit: return "order tag " + "/".join(sorted(hit))
    src = (norm(o.get("sourceName")) + " " + norm((o.get("app") or {}).get("name"))).strip()
    for x in w.get("source_names", []):
        if norm(x) and norm(x) in src: return "source/app " + x
    r = w.get("low_price_book_rule") or {}
    for li in o["lineItems"]["nodes"]:
        sku = ((li.get("sku") or (li.get("variant") or {}).get("sku")) or "").strip()
        if sku and any(sku.startswith(x) for x in w.get("sku_prefixes", [])): return "wholesale SKU"
        if any(norm(x) in " ".join(fields(li)[1]) for x in w.get("title_words", [])): return "'wholesale' in title"
        if r.get("enabled") and is_low_price_book(li, r): return "low-price book line (list price <= $%g)" % float(r.get("max_unit_price", 10))
    return None
def exclusion_reason(o):
    """None if the order is counted, else a short reason string."""
    st = o.get("displayFinancialStatus"); allowed = {x.upper() for x in load_config().get("order_statuses", ["PAID", "PARTIALLY_REFUNDED"])}
    if st and st not in allowed: return f"status {st}"
    if load_config().get("exclude_zero_total", True) and is_zero_total(o): return "$0 total (fully discounted)"
    mr = marketplace_reason(o)
    if mr: return "marketplace: " + mr
    if split_wholesale([o])[1]: return "wholesale: " + (wholesale_reason(o) or "rule")
    if o.get("cancelledAt"): return "cancelled"
    return None
