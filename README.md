# UK Online Retailer Demand Forecasting and Inventory Optimization

Vasu Gupta

## Project overview and business question

This project tests whether a forecast-driven, service-level stocking policy can carry less inventory than a simple weeks-of-cover rule while filling the same share of demand.

The analysis uses real retail sales. SQL cleaning builds weekly demand per SKU. SKUs are segmented with ABC (share of revenue) and XYZ (demand variability). Four forecasting methods are backtested on a 26-week holdout the models never saw. Two stocking policies are then simulated week by week over that holdout.

The committed result files cover **1,774 in-scope SKUs**. Scope requires a SKU to have sold for at least a year before the holdout, to have sold in 26 or more history weeks, and to have positive unit demand in the holdout.

## Methodology / pipeline

`02_analysis.py` runs the full pipeline with the Python standard library only (`csv`, `json`, `sqlite3`, `statistics`, `sys`, `pathlib`).

### 1. SQL data cleaning

The script reads a SQLite database with a `raw` sales table and writes cleaned `sales` and `weekly` tables.

Cleaning rules:

- Drop cancellations (`invoice` starting with `C`)
- Drop adjustments and write-offs (`quantity > 0` and `price > 0`)
- Keep real products only (`stock_code` matching five or more leading digits), excluding postage, fees, and vouchers
- Drop the 9-day overlap between the two source sheets (`sheet = 1` invoices that also appear on `sheet = 2`)

Weekly demand is the sum of units and revenue by SKU and week. Week 0 starts on Monday 2009-11-30. The series covers 106 weeks (2009-11-30 through 2011-12-11). Weeks 0–79 are history. The final 26 weeks are the holdout. Weeks 54–79 are the validation window used to choose a forecast method.

Average selling price (`revenue / units` over the full series) values inventory, because unit cost is not in the data.

### 2. ABC-XYZ segmentation

Segmentation uses history only (weeks before the holdout).

- **ABC:** SKUs ranked by training revenue. Class A is the set that first reaches 80% of cumulative training revenue, class B continues through 95%, and class C is the remainder.
- **XYZ:** coefficient of variation of weekly demand over the 80 history weeks. X if CV &lt; 0.75, Y if CV &lt; 1.25, otherwise Z. Weeks with zero demand are included in the mean and population standard deviation.

From `results/sku_segments.csv`:

| Class | SKUs | Share of SKUs | Training revenue (GBP) | Share of training revenue |
| --- | ---: | ---: | ---: | ---: |
| A | 513 | 28.92% | 8,242,500.85 | 79.98% |
| B | 570 | 32.13% | 1,547,020.34 | 15.01% |
| C | 691 | 38.95% | 516,066.20 | 5.01% |
| Total | 1,774 | 100% | 10,305,587.39 | 100% |

| Segment | SKUs | Share of training revenue |
| --- | ---: | ---: |
| AX | 48 | 14.05% |
| AY | 253 | 38.90% |
| AZ | 212 | 27.03% |
| BX | 12 | 0.37% |
| BY | 122 | 3.42% |
| BZ | 436 | 11.22% |
| CY | 41 | 0.38% |
| CZ | 650 | 4.63% |

XYZ totals: 60 X SKUs (14.42% of training revenue), 416 Y SKUs (42.70%), and 1,298 Z SKUs (42.88%). No in-scope SKU is classified CX.

### 3. Forecasting backtest

Four one-week-ahead methods are scored with WAPE (weighted absolute percentage error) and bias:

- Naive (last week)
- 4-week moving average
- Exponential smoothing (α = 0.2)
- Seasonal exponential smoothing: the same smoother on season-free demand, multiplied by a company-wide weekly seasonal index. The index uses only the latest full year of demand available at the forecast origin, with 3-week smoothing. Holiday-shutdown weeks with index below 0.3 are skipped when updating the seasonal level.

Each forecast for week *t* uses data before week *t* only. The method with the lowest validation WAPE is selected; holdout WAPE is reported separately. WAPE is also reported by ABC class.

### 4. Week-by-week inventory policy simulation

Both policies use weekly review, lost sales, and a fixed lead time. The default lead time is 2 weeks (an assumption; lead time is not in the data). Protection period = lead time + 1 review week. Each SKU starts the holdout at its week-80 target stock position. Receipts arrive after the lead time. Unfilled demand is lost. Average inventory is the mean ending on-hand units over the 26 holdout weeks, valued at average selling price. Fill rate is filled revenue divided by demand revenue.

**Rule of thumb:** hold *k* weeks of the trailing 13-week average demand, with the same *k* for every SKU. Tested values: 3, 4, 5, 6, 7, 8, 10, and 12.

**Forecast-driven:** target stock = seasonal forecast over the protection period + safety stock. Safety stock uses a normal z-score for the class cycle-service target, the standard deviation of recent season-free forecast errors (last 26 weeks), and √(protection period). Tested service-level sets:

- Uniform 90%, 95%, and 98%
- ABC 98/95/90%
- ABC 99/97/92%

The script treats ABC 98/95/90% as the headline forecast-driven policy.

## Key findings

All figures below are taken from the committed result files.

### Forecast accuracy

Validation window (method selection) and 26-week holdout, from `results/forecast_accuracy.csv`:

| window | method | wape | bias | wape_A | wape_B | wape_C |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| validation | Naive (last week) | 0.9783 | 0.0161 | 0.8788 | 1.1472 | 1.3222 |
| validation | 4-week moving average | 0.9106 | 0.0801 | 0.8097 | 1.0834 | 1.257 |
| validation | Exponential smoothing | 0.923 | 0.1626 | 0.8179 | 1.1032 | 1.2833 |
| validation | Seasonal exponential smoothing | 0.8264 | 0.0321 | 0.722 | 0.9949 | 1.204 |
| holdout | Naive (last week) | 0.8392 | -0.0104 | 0.7618 | 0.9171 | 1.1359 |
| holdout | 4-week moving average | 0.7281 | -0.0387 | 0.6521 | 0.8017 | 1.0247 |
| holdout | Exponential smoothing | 0.6981 | -0.0664 | 0.623 | 0.774 | 0.9854 |
| holdout | Seasonal exponential smoothing | 0.7395 | 0.0497 | 0.6625 | 0.8101 | 1.0462 |

Seasonal exponential smoothing has the lowest validation WAPE (0.8264) and is the method selected on validation. On the holdout, exponential smoothing has the lowest WAPE (0.6981). Holdout WAPE is lowest on class A and highest on class C for every method.

### Inventory policy comparison

Holdout simulation results from `results/policy_comparison.csv`. Fill rates are shares of demand revenue. Inventory and lost sales are in GBP.

| policy | fill_rate | avg_inventory_gbp | lost_sales_gbp | fill_A | fill_B | fill_C | inv_A | inv_B | inv_C |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Rule of thumb: 3 weeks of cover | 0.7588 | 168914 | 768547 | 0.7941 | 0.6344 | 0.5518 | 130653 | 25826 | 12435 |
| Rule of thumb: 4 weeks of cover | 0.8299 | 272845 | 541826 | 0.8631 | 0.7147 | 0.6313 | 215068 | 39407 | 18370 |
| Rule of thumb: 5 weeks of cover | 0.8717 | 385452 | 408944 | 0.9021 | 0.7664 | 0.689 | 306614 | 54127 | 24710 |
| Rule of thumb: 6 weeks of cover | 0.8993 | 502751 | 320729 | 0.9269 | 0.8042 | 0.7335 | 401959 | 69474 | 31319 |
| Rule of thumb: 7 weeks of cover | 0.9181 | 623262 | 261096 | 0.9429 | 0.8324 | 0.7688 | 499865 | 85280 | 38117 |
| Rule of thumb: 8 weeks of cover | 0.9312 | 745949 | 219299 | 0.9537 | 0.8531 | 0.7963 | 599386 | 101481 | 45082 |
| Rule of thumb: 10 weeks of cover | 0.9481 | 995500 | 165358 | 0.967 | 0.8823 | 0.8357 | 801507 | 134617 | 59376 |
| Rule of thumb: 12 weeks of cover | 0.9586 | 1249169 | 132036 | 0.9747 | 0.9027 | 0.8621 | 1006768 | 168401 | 74001 |
| Forecast-driven: uniform 90% | 0.9249 | 591648 | 239323 | 0.9438 | 0.8554 | 0.8203 | 444884 | 96883 | 49882 |
| Forecast-driven: uniform 95% | 0.937 | 699236 | 200646 | 0.9539 | 0.8741 | 0.8451 | 523786 | 115960 | 59489 |
| Forecast-driven: uniform 98% | 0.9468 | 822721 | 169588 | 0.9617 | 0.8906 | 0.8668 | 614212 | 137913 | 70597 |
| Forecast-driven: ABC 98/95/90% | 0.9419 | 780054 | 185261 | 0.9617 | 0.8741 | 0.8203 | 614212 | 115960 | 49882 |
| Forecast-driven: ABC 99/97/92% | 0.947 | 856799 | 168758 | 0.9659 | 0.8839 | 0.8293 | 675097 | 128586 | 53116 |

Comparisons that sit next to each other on fill rate:

- Forecast-driven uniform 90% fills 0.9249 of demand with £591,648 average inventory. The 7-week rule fills 0.9181 with £623,262.
- Forecast-driven uniform 95% fills 0.9370 with £699,236. The 8-week rule fills 0.9312 with £745,949.
- Headline ABC 98/95/90% fills 0.9419 with £780,054 average inventory and £185,261 lost sales. Class fill rates are 0.9617 (A), 0.8741 (B), and 0.8203 (C).
- Forecast-driven uniform 98% fills 0.9468 with £822,721. The 10-week rule fills 0.9481 with £995,500.
- The 12-week rule reaches the highest fill rate in the table (0.9586) with £1,249,169 average inventory.

Raising weeks of cover or the service-level target raises fill rate and average inventory, and lowers lost sales. Class A fill rates are higher than class B and class C fill rates under every policy in the table.

## Repository structure

```
.
├── 02_analysis.py                 # Full analysis pipeline (standard library only)
├── LICENSE
├── README.md
└── results/
    ├── sku_segments.csv           # ABC-XYZ label, training revenue, CV, and average price per SKU
    ├── forecast_accuracy.csv      # Validation and holdout WAPE/bias for four methods
    └── policy_comparison.csv      # Holdout fill rate, inventory, and lost sales by policy
```

`results/sku_segments.csv` columns: `sku`, `abc`, `xyz`, `train_revenue_gbp`, `cv_weekly_demand`, `avg_price_gbp`.

## How to run

Requires Python 3 with the standard library only. No third-party packages.

The script expects a SQLite database whose `raw` table contains the sales lines (`invoice`, `stock_code`, `invoice_date`, `quantity`, `price`, `sheet`). That database is an input to the script and is not stored in this repository.

```bash
python3 02_analysis.py retail.db results
```

Optional third argument: lead time in weeks (default `2`).

```bash
python3 02_analysis.py retail.db results 2
```

The script creates the output directory if needed and writes:

- `results/sku_segments.csv`
- `results/forecast_accuracy.csv`
- `results/policy_comparison.csv`
- `results/summary.json`

It also prints the summary JSON to stdout.

The three CSV files already in `results/` are the recorded outputs of this analysis. Re-running the script regenerates them from the input database.

## License

MIT. See [LICENSE](LICENSE).
