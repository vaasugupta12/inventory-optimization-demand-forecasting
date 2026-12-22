"""Step 2 - Demand forecasting and inventory optimization on real retail sales.

Question: can a forecast-driven, service-level-based stocking policy carry less
inventory than a simple "weeks of cover" rule while filling the same share of demand?

Pipeline
  1. SQL: clean the raw sales lines and build weekly demand per SKU.
  2. Segment SKUs: ABC (share of revenue) and XYZ (demand variability).
  3. Forecast: backtest four methods on a 26-week holdout the models never saw.
  4. Inventory: simulate both stocking policies week by week over the holdout.

Standard library only. Usage: python3 02_analysis.py retail.db results [lead_time_weeks]
"""
import csv
import json
import sqlite3
import statistics
import sys
from pathlib import Path

DB, OUT = sys.argv[1], Path(sys.argv[2])
OUT.mkdir(exist_ok=True)

WEEK0 = "2009-11-30"      # Monday before the first sale
N_WEEKS = 106             # 2009-11-30 .. 2011-12-11
TEST_WEEKS = 26           # final 26 weeks are the holdout
TRAIN_END = N_WEEKS - TEST_WEEKS   # weeks 0..79 are history
VAL_START = TRAIN_END - 26         # weeks 54..79 used to choose the forecast method
YEAR = 52
LEAD_TIME = int(sys.argv[3]) if len(sys.argv) > 3 else 2   # weeks from order to receipt (ASSUMPTION - not in the data)
REVIEW = 1                # stock is reviewed and ordered once a week
PROTECT = LEAD_TIME + REVIEW

# ------------------------------------------------------------------ 1. SQL: clean + weekly demand
db = sqlite3.connect(DB)
db.executescript(f"""
DROP TABLE IF EXISTS sales;
CREATE TABLE sales AS
SELECT UPPER(stock_code) AS sku,
       CAST((julianday(date(invoice_date)) - julianday('{WEEK0}')) / 7 AS INTEGER) AS week,
       quantity AS qty,
       quantity * price AS revenue
FROM raw
WHERE invoice NOT LIKE 'C%'                                  -- drop cancellations
  AND quantity > 0 AND price > 0                             -- drop adjustments and write-offs
  AND stock_code GLOB '[0-9][0-9][0-9][0-9][0-9]*'           -- real products only (no postage, fees, vouchers)
  AND NOT (sheet = 1 AND invoice IN (SELECT invoice FROM raw WHERE sheet = 2));  -- the two sheets overlap by 9 days

DROP TABLE IF EXISTS weekly;
CREATE TABLE weekly AS
SELECT sku, week, SUM(qty) AS units, SUM(revenue) AS revenue
FROM sales GROUP BY sku, week;
""")
raw_rows = db.execute("SELECT COUNT(*) FROM raw").fetchone()[0]
clean_rows, clean_rev = db.execute("SELECT COUNT(*), SUM(revenue) FROM sales").fetchone()
all_skus = db.execute("SELECT COUNT(DISTINCT sku) FROM sales").fetchone()[0]

# SKUs in scope: selling for at least a year before the holdout, in 26+ of the history weeks.
scope = db.execute(f"""
SELECT sku,
       SUM(CASE WHEN week < {TRAIN_END} THEN revenue ELSE 0 END) AS train_rev,
       SUM(units) AS units, SUM(revenue) AS revenue
FROM weekly
GROUP BY sku
HAVING MIN(week) <= {TRAIN_END - YEAR}
   AND SUM(CASE WHEN week < {TRAIN_END} THEN 1 ELSE 0 END) >= 26
   AND SUM(CASE WHEN week >= {TRAIN_END} THEN units ELSE 0 END) > 0
""").fetchall()
skus = [r[0] for r in scope]
price = {r[0]: r[3] / r[2] for r in scope}          # average selling price, used to value inventory
train_rev = {r[0]: r[1] for r in scope}
demand = {s: [0.0] * N_WEEKS for s in skus}
in_scope = set(skus)
for sku, week, units in db.execute("SELECT sku, week, units FROM weekly"):
    if sku in in_scope and 0 <= week < N_WEEKS:
        demand[sku][week] = units
scope_rev = sum(r[3] for r in scope)

# ------------------------------------------------------------------ 2. ABC-XYZ segmentation (history only)
ranked = sorted(skus, key=lambda s: -train_rev[s])
total_train_rev = sum(train_rev.values())
abc, cum = {}, 0.0
for s in ranked:
    cum += train_rev[s]
    share = cum / total_train_rev
    abc[s] = "A" if share <= 0.80 else ("B" if share <= 0.95 else "C")
xyz, cv = {}, {}
for s in skus:
    hist = demand[s][:TRAIN_END]
    m = statistics.fmean(hist)
    cv[s] = statistics.pstdev(hist) / m if m else 0.0
    xyz[s] = "X" if cv[s] < 0.75 else ("Y" if cv[s] < 1.25 else "Z")

# ------------------------------------------------------------------ 3. Forecasting
# Seasonal index: company-wide weekly pattern from the most recent full year available at time t.
total = [sum(demand[s][w] for s in skus) for w in range(N_WEEKS)]


def seasonal_index(upto):
    """Index per week-of-year using only weeks before `upto` (no peeking at the future)."""
    base = total[upto - YEAR:upto]                 # the latest full year of company-wide demand
    mean = statistics.fmean(base)
    idx = {}
    for k in range(YEAR):
        window = [base[(k + d) % YEAR] for d in (-1, 0, 1)]   # 3-week smoothing
        idx[(upto - YEAR + k) % YEAR] = max(statistics.fmean(window) / mean, 0.05)
    return idx


def forecasts(series, method, start, end, idx=None):
    """Rolling one-week-ahead forecasts for weeks start..end-1, each using data before that week only."""
    out = []
    level = None
    alpha = 0.2
    for t in range(start - 39, end):
        if t >= start:
            if method == "naive":
                f = series[t - 1]
            elif method == "ma4":
                f = statistics.fmean(series[t - 4:t])
            elif method == "ses":
                f = level
            else:  # seasonal: smoothed level in season-free units, times the index for week t
                f = level * idx[t % YEAR]
            out.append(max(f, 0.0))
        y = series[t]
        if method == "seasonal":
            i = idx[t % YEAR]
            if i < 0.3:          # holiday shutdown weeks carry no signal
                continue
            y = y / i
        level = y if level is None else alpha * y + (1 - alpha) * level
    return out


METHODS = ["naive", "ma4", "ses", "seasonal"]
LABEL = {"naive": "Naive (last week)", "ma4": "4-week moving average",
         "ses": "Exponential smoothing", "seasonal": "Seasonal exponential smoothing"}


def backtest(start, end, idx):
    """WAPE and bias per method (and per ABC class) over weeks start..end-1."""
    res = {}
    for m in METHODS:
        abs_err = {"A": 0.0, "B": 0.0, "C": 0.0}
        err = dict(abs_err)
        act = dict(abs_err)
        for s in skus:
            f = forecasts(demand[s], m, start, end, idx)
            a = demand[s][start:end]
            c = abc[s]
            abs_err[c] += sum(abs(x - y) for x, y in zip(a, f))
            err[c] += sum(y - x for x, y in zip(a, f))
            act[c] += sum(a)
        tot = sum(act.values())
        res[m] = {
            "wape": sum(abs_err.values()) / tot,
            "bias": sum(err.values()) / tot,
            **{f"wape_{c}": abs_err[c] / act[c] for c in "ABC"},
        }
    return res


val = backtest(VAL_START, TRAIN_END, seasonal_index(VAL_START))     # pick the method here...
test = backtest(TRAIN_END, N_WEEKS, seasonal_index(TRAIN_END))      # ...and report it here
best = min(METHODS, key=lambda m: val[m]["wape"])

# ------------------------------------------------------------------ 4. Inventory policy simulation
IDX_TEST = seasonal_index(TRAIN_END)


def simulate(order_up_to):
    """Weekly review, lost sales, fixed lead time. order_up_to(sku, week) -> target stock position."""
    sold_val = dem_val = inv_val = 0.0
    by_class = {c: [0.0, 0.0, 0.0] for c in "ABC"}
    for s in skus:
        p = price[s]
        on_hand = order_up_to(s, TRAIN_END)
        pipeline = [0.0] * LEAD_TIME
        sold = dem = inv = 0.0
        for t in range(TRAIN_END, N_WEEKS):
            on_hand += pipeline.pop(0)                 # receive what was ordered LEAD_TIME weeks ago
            d = demand[s][t]
            sale = min(on_hand, d)
            on_hand -= sale
            sold += sale
            dem += d
            inv += on_hand
            target = order_up_to(s, t + 1)
            pipeline.append(max(target - on_hand - sum(pipeline), 0.0))
        sold_val += sold * p
        dem_val += dem * p
        inv_val += inv / TEST_WEEKS * p
        bc = by_class[abc[s]]
        bc[0] += sold * p; bc[1] += dem * p; bc[2] += inv / TEST_WEEKS * p
    return {"fill_rate": sold_val / dem_val, "avg_inventory": inv_val, "lost_sales": dem_val - sold_val,
            "by_class": {c: {"fill_rate": v[0] / v[1], "avg_inventory": v[2]} for c, v in by_class.items()}}


def baseline_policy(k):
    """Rule of thumb: hold k weeks of the trailing 13-week average demand, same for every SKU."""
    cache = {}

    def target(s, t):
        if (s, t) not in cache:
            cache[(s, t)] = k * statistics.fmean(demand[s][t - 13:t])
        return cache[(s, t)]
    return target


# Forecast-driven policy: forecast over the protection period + safety stock sized to forecast error.
state = {}
for s in skus:
    lv, errs = [], []
    level = None
    for t in range(TRAIN_END - 65, N_WEEKS):
        i = IDX_TEST[t % YEAR]
        if level is not None and i >= 0.3:
            errs.append((t, demand[s][t] / i - level))      # forecast error in season-free units
        lv.append((t, level))
        if i >= 0.3:
            y = demand[s][t] / i
            level = y if level is None else 0.2 * y + 0.8 * level
    state[s] = (dict(lv), errs, level)


def optimized_policy(service):
    """service: dict ABC class -> target cycle service level."""
    z = {c: statistics.NormalDist().inv_cdf(v) for c, v in service.items()}
    cache = {}

    def target(s, t):
        if (s, t) not in cache:
            levels, errs, last = state[s]
            level = levels.get(t, last) or 0.0
            recent = [e for w, e in errs if t - 26 <= w < t]
            sigma = statistics.pstdev(recent) if len(recent) > 3 else 0.0
            season = [IDX_TEST[(t + h) % YEAR] for h in range(PROTECT)]
            mean_demand = level * sum(season)
            safety = z[abc[s]] * sigma * (PROTECT ** 0.5) * statistics.fmean(season)
            cache[(s, t)] = max(mean_demand + safety, 0.0)
        return cache[(s, t)]
    return target


base_runs = {k: simulate(baseline_policy(k)) for k in (3, 4, 5, 6, 7, 8, 10, 12)}
opt_sets = {
    "uniform 90%": {"A": 0.90, "B": 0.90, "C": 0.90},
    "uniform 95%": {"A": 0.95, "B": 0.95, "C": 0.95},
    "uniform 98%": {"A": 0.98, "B": 0.98, "C": 0.98},
    "ABC 98/95/90%": {"A": 0.98, "B": 0.95, "C": 0.90},
    "ABC 99/97/92%": {"A": 0.99, "B": 0.97, "C": 0.92},
}
opt_runs = {name: simulate(optimized_policy(sl)) for name, sl in opt_sets.items()}


def baseline_inventory_at(fill):
    """Inventory the rule of thumb needs to reach a given fill rate (straight-line between tested k)."""
    pts = sorted((r["fill_rate"], r["avg_inventory"]) for r in base_runs.values())
    for (f0, i0), (f1, i1) in zip(pts, pts[1:]):
        if f0 <= fill <= f1:
            return i0 + (i1 - i0) * (fill - f0) / (f1 - f0)
    return None


headline_name = "ABC 98/95/90%"
head = opt_runs[headline_name]
matched = baseline_inventory_at(head["fill_rate"])

# ------------------------------------------------------------------ outputs
with open(OUT / "sku_segments.csv", "w", newline="") as f:
    w = csv.writer(f)
    w.writerow(["sku", "abc", "xyz", "train_revenue_gbp", "cv_weekly_demand", "avg_price_gbp"])
    for s in ranked:
        w.writerow([s, abc[s], xyz[s], round(train_rev[s], 2), round(cv[s], 3), round(price[s], 2)])

with open(OUT / "forecast_accuracy.csv", "w", newline="") as f:
    w = csv.writer(f)
    w.writerow(["window", "method", "wape", "bias", "wape_A", "wape_B", "wape_C"])
    for name, res in (("validation", val), ("holdout", test)):
        for m in METHODS:
            r = res[m]
            w.writerow([name, LABEL[m]] + [round(r[k], 4) for k in ("wape", "bias", "wape_A", "wape_B", "wape_C")])

with open(OUT / "policy_comparison.csv", "w", newline="") as f:
    w = csv.writer(f)
    w.writerow(["policy", "fill_rate", "avg_inventory_gbp", "lost_sales_gbp",
                "fill_A", "fill_B", "fill_C", "inv_A", "inv_B", "inv_C"])
    rows = [(f"Rule of thumb: {k} weeks of cover", r) for k, r in base_runs.items()]
    rows += [(f"Forecast-driven: {n}", r) for n, r in opt_runs.items()]
    for name, r in rows:
        w.writerow([name, round(r["fill_rate"], 4), round(r["avg_inventory"]), round(r["lost_sales"])]
                   + [round(r["by_class"][c]["fill_rate"], 4) for c in "ABC"]
                   + [round(r["by_class"][c]["avg_inventory"]) for c in "ABC"])

seg_counts = {}
seg_rev = {}
for s in skus:
    key = abc[s] + xyz[s]
    seg_counts[key] = seg_counts.get(key, 0) + 1
    seg_rev[key] = seg_rev.get(key, 0.0) + train_rev[s]
abc_counts = {c: sum(1 for s in skus if abc[s] == c) for c in "ABC"}

summary = {
    "raw_rows": raw_rows, "clean_rows": clean_rows, "clean_revenue_gbp": round(clean_rev),
    "all_skus": all_skus, "skus_in_scope": len(skus), "scope_revenue_share": round(scope_rev / clean_rev, 4),
    "abc_counts": abc_counts,
    "abc_sku_share": {c: round(abc_counts[c] / len(skus), 4) for c in "ABC"},
    "abc_xyz_counts": dict(sorted(seg_counts.items())),
    "abc_xyz_revenue_share": {k: round(v / total_train_rev, 4) for k, v in sorted(seg_rev.items())},
    "validation_wape": {m: round(val[m]["wape"], 4) for m in METHODS},
    "holdout_wape": {m: round(test[m]["wape"], 4) for m in METHODS},
    "holdout_bias": {m: round(test[m]["bias"], 4) for m in METHODS},
    "method_chosen_on_validation": best,
    "baseline": {str(k): {"fill_rate": round(r["fill_rate"], 4), "avg_inventory_gbp": round(r["avg_inventory"]),
                          "lost_sales_gbp": round(r["lost_sales"])} for k, r in base_runs.items()},
    "forecast_driven": {n: {"fill_rate": round(r["fill_rate"], 4), "avg_inventory_gbp": round(r["avg_inventory"]),
                            "lost_sales_gbp": round(r["lost_sales"])} for n, r in opt_runs.items()},
    "headline": {
        "policy": headline_name, "fill_rate": round(head["fill_rate"], 4),
        "avg_inventory_gbp": round(head["avg_inventory"]),
        "rule_of_thumb_inventory_at_same_fill_gbp": round(matched) if matched else None,
        "inventory_reduction": round(1 - head["avg_inventory"] / matched, 4) if matched else None,
    },
    "inventory_reduction_at_equal_fill_rate": {
        n: (round(1 - r["avg_inventory"] / baseline_inventory_at(r["fill_rate"]), 4)
            if baseline_inventory_at(r["fill_rate"]) else None)
        for n, r in opt_runs.items()
    },
    "assumptions": {"lead_time_weeks": LEAD_TIME, "review_weeks": REVIEW, "holdout_weeks": TEST_WEEKS,
                    "inventory_valued_at": "average selling price (unit cost is not in the data)"},
}
(OUT / "summary.json").write_text(json.dumps(summary, indent=2))
print(json.dumps(summary, indent=2))
