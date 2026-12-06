# Sample files

Small hand-made exports, one per kind of business, for trying Zen on data that looks like the real thing. All
names, emails and numbers are made up. Each has what real exports have - the things an analysis must notice before it
can trust a number:

| File | Looks like | What's in it |
|---|---|---|
| `retail_pos_messy.csv` | A shop's point-of-sale register | Title lines above the header, `₹1,299.00` prices, `10%` discounts, day-first dates, a return (negative quantity), mixed-case names, 4 bad rows and a `Total` footer |
| `shopify_orders.csv` | Shopify's orders export | The order number in `Name`; the date and customer only on each order's first line; per-line discounts beside order totals |
| `superstore_sample.csv` | Kaggle's "Superstore" dataset | Only line totals (`Sales`, `Profit`) and a fractional discount; month-first dates |
| `agency_invoices.csv` | A service agency's invoice list | An amount per invoice, no quantity or unit price |
| `cafe_daily_sales.csv` | A cafe's daily sales by item, a year | 1,460 rows: weekends busier, hot drinks up in winter, a slow upward trend - for charts, comparisons and forecasts |

The evals make their own data, with the truth built in (`evals/analysis.py`).
