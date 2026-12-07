# Rryma · rryma.info

*Sa rrymë importon Kosova, dhe sa e paguajmë.* A website that shows, hour by hour, how much electricity Kosovo imports and exports, on which border, at what price, and roughly what it costs. It updates itself every hour and costs nothing to run.

What the site shows:

1. **Right now:** the latest hour's flow on each border (Albania, North Macedonia, Montenegro, Serbia) in MW, Kosovo's net position, that hour's price and cost, consumption, domestic generation, and tomorrow's average price once it is published.
2. **Any period** (24 hours, 7 days, 30 days, 90 days, 12 months, this year, everything): net imports and exports, estimated import bill, export earnings, net bill, average price, imports as a share of consumption, and peak import, each compared with the previous period.
3. **Charts:** net flow, day-ahead price and estimated bill, aligned on the same time axis.
4. **Border by border** physical flows, a **month-by-month** table, and an **hour-by-hour** table for the last 48 hours.
5. Albanian and English, light and dark mode, downloadable CSV/JSON.

## How it works

```
GitHub Actions (every hour)
  └─ scripts/update_data.py ── asks the ENTSO-E Transparency Platform for new data
       ├─ saves hourly raw data in data/raw/<year>.csv
       └─ builds data/meta.json, recent.json, daily.json, monthly.json
  └─ publishes index.html + data/ to GitHub Pages
```

The page itself is one file (`index.html`) that reads the JSON files. There is no server and no database.

## Setup (about 15 minutes, plus a few days waiting for ENTSO-E)

1. **Get an ENTSO-E API token (free).**
   1. Register at https://transparency.entsoe.eu/ and confirm your email.
   2. Send an email to `transparency@entsoe.eu` with the subject **RESTful API access** and the email address you registered with in the body.
   3. When they confirm (usually within 3 working days), log in, open **My Account Settings**, and click **Generate a new token**. Copy it.
2. **Create a public GitHub repository**, for example `rryma`. Public repositories get GitHub Pages and Actions for free.
3. **Upload these files** to the repository, keeping the folder structure. The `.github/workflows/update.yml` file is the automation, so make sure it is there. If the web uploader skips the hidden `.github` folder, use **Add file → Create new file**, type `.github/workflows/update.yml` as the name and paste the contents.
4. **Add the token as a secret:** repository **Settings → Secrets and variables → Actions → New repository secret**. Name: `ENTSOE_TOKEN`. Value: your token.
5. **Turn on Pages:** **Settings → Pages → Build and deployment → Source: GitHub Actions**.
6. **Run it the first time:** **Actions** tab → **Update data and publish site** → **Run workflow**. The first run downloads everything since January 2024 and takes roughly 10–30 minutes. Later runs take about a minute.
7. **Open the site** at `https://<your-username>.github.io/<repository-name>/`. From now on it updates every hour by itself.

## Connecting rryma.info

1. Buy `rryma.info` at any domain registrar (Namecheap, Porkbun, GoDaddy and so on).
2. In the registrar's DNS settings, add these records:
   1. Four **A** records for `@` (the bare domain): `185.199.108.153`, `185.199.109.153`, `185.199.110.153`, `185.199.111.153`
   2. One **CNAME** record for `www` pointing to `<your-username>.github.io`
   3. Delete any other A or "parking" records the registrar added for `@` or `www`.
3. In GitHub: repository **Settings → Pages → Custom domain**, type `rryma.info` and click **Save**.
4. Wait until the DNS check turns green (minutes to a few hours), then tick **Enforce HTTPS**.
5. Recommended: in your GitHub account **Settings → Pages → Add a domain**, verify `rryma.info` so nobody else can attach it to their repository.

No CNAME file is needed in the repository, because the site is published by the GitHub Actions workflow.

## Running it on your own computer

```bash
pip install -r requirements.txt
export ENTSOE_TOKEN=your-token          # Windows PowerShell: $env:ENTSOE_TOKEN="your-token"
python scripts/update_data.py           # fetches new data into data/
python -m http.server 8000              # then open http://localhost:8000
```

Useful options:

1. `python scripts/update_data.py --since 2023-01-01` re-downloads from a given date (for example to add older history; change `DEFAULT_START` in the script to make it permanent).
2. `python scripts/update_data.py --sample --out preview/data` makes **invented** data in `preview/` to try the design without a token. Never publish it; the site shows a warning banner when it is sample data.
3. `python tests/test_parser.py` checks the ENTSO-E parser.

## How the numbers are calculated

1. **Flows:** ENTSO-E cross-border physical flows (data item 12.1.G) between Kosovo (`10Y1001C--00100H`) and each neighbour, in both directions, averaged to whole hours. An average of X MW over one hour is X MWh.
2. **Net position:** flows into Kosovo minus flows out, summed over all four borders. Power that only passes through Kosovo cancels out, so transit is not counted as an import. Border-by-border figures are physical flows and do include transit.
3. **Price:** the day-ahead price of the Kosovo zone on ALPEX as published on ENTSO-E (12.1.D). Hours without a Kosovo price fall back to the Hungarian (HUPX) price. Visitors can switch the whole page to the Hungarian price.
4. **Bill:** for every hour, net import MWh × that hour's price, added up (exports the same way for earnings). **This is an estimate.** Kosovo's actual imports are bought through contracts whose prices are not public, so the official figures from Kosovo Customs and the Kosovo Agency of Statistics will differ. On the site, money paid for imports is shown as negative (money leaving Kosovo) and export earnings as positive.
5. **Consumption and generation:** ENTSO-E actual total load (6.1.A) and actual generation per type (16.1.B&C), where Kosovo publishes them. The site hides these parts if they are missing.

## Things to know

1. Kosovo's data on ENTSO-E can arrive a few hours late, and occasionally a border or a dataset goes missing for a while. The script re-checks the last three days on every run, so late data and corrections are picked up automatically.
2. If ENTSO-E does not publish a Kosovo-zone price, the whole site quietly uses the Hungarian price. `data/meta.json` shows how many recent hours had a Kosovo price (`xk_price_share_30d`).
3. GitHub runs scheduled jobs on a best-effort basis, so an hourly run can start a few minutes late.
4. ENTSO-E data is free to use; before any commercial use, check ENTSO-E's terms for re-use of each dataset. Keep the source credit on the page.
5. Your token stays in GitHub's secret store. It is never written into the website or the data files.

## Files

| Path | What it is |
| --- | --- |
| `index.html` | The whole website (HTML, CSS and JavaScript in one file) |
| `scripts/update_data.py` | Downloads from ENTSO-E and builds the data files |
| `.github/workflows/update.yml` | Runs the update every hour and publishes the site |
| `data/` | Created by the first run: raw hourly CSVs and the JSON the site reads |
| `tests/test_parser.py` | Checks for the ENTSO-E parser |
