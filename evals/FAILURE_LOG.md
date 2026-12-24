# Chip Exposure Tracker eval failure log

Each row is a failure the evals or stress tests caught in the code as it was on main (0dffafa), what proved it, and the fix.

| Id | Caught by | What was wrong | Proof on the old code | Fix | Now |
|---|---|---|---|---|---|
| F1 | duplicate_company_counted_once, its simulation twin, stress | A company added twice in the editor (or once by ticker and once by name in other letter case) was counted every time in every total and in the simulation | Alpha plus Beta lost 35 instead of 15; simulation 65 instead of 45 | `clean` keeps the first row for each ticker or name and lists the rest; the app says which were counted once | Pass |
| F2 | recovery_path_straight_line | A one year recovery path divided by zero | ZeroDivisionError | One year returns the year 1 loss | Pass |
| F3 | live_revenue_picks_latest_full_year, stress | One malformed row in an SEC filing made the whole live pull for that company fail | ValueError on a bad date, so the company fell back to old figures | Bad rows are skipped, good ones still used | Pass |
| F4 | stress | A live revenue of zero or below replaced the filed figure, which then removed the company from every chart | Company dropped from the basket | Only revenue above zero is taken from the SEC | Pass |
| F5 | review of app.py | The scenario download wrote company names as typed, so a name starting with = ran as a formula in Excel | `=cmd|...` written as is | Download goes through `safe_csv` | Pass |
| F6 | review of app.py | A hot redeploy keeps old model code in memory, so new imports could fail live (this broke the live Valuation Engine for 35 minutes on Dec 24) | Same pattern as Valuation Engine | `app.py` reloads the tracker modules before importing | Pass |

Held without changes: 400 random baskets of 1 to 60 companies with tiny, huge and zero values; loss rates from 0.01% to 100%; 500 companies x 25,000 simulations in under a second; repeat simulations identical.

Controls: swapped answers fail 12/12, every numeric answer nudged fails, 12/12 planted bugs caught.

## Reviewer round

| Finding | Fix | Test |
|---|---|---|
| F3 was only partly fixed: a filing row with no value or no filed date still broke the live pull | Those rows are skipped too | test_filing_rows_missing_value_or_date_filed_are_skipped |
| Live revenue under $5M rounded to 0.0bn and dropped the company | Keeps the filed figure | test_tiny_live_revenue_keeps_the_filed_figure |
| Two different companies sharing a name were merged | A name repeat counts only when the tickers agree or one is blank | test_same_name_with_different_tickers_is_kept |
| A cell like " =cmd" slipped past the formula guard | Leading spaces ignored in the check | covered with the D&O fix |
