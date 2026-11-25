# KTS Baltic Platform

This repository is in the discovery phase. It currently contains only a read-only Erply discovery utility; it does not contain a production application, forecasting, a database schema, or a web UI.

## Erply discovery

1. Copy `.env.example` to `.env` and set the three supplied Erply credentials locally.
2. Run `python scripts/discovery/erply_discovery.py` from the repository root.
3. Review `docs/discovery/ERPLY_DISCOVERY.md`.

The script has a fixed allow-list of Erply retrieval requests. It cannot call a create, update, or delete API request. It uses small samples (ten records per product, stock, or purchase probe; five per sales-boundary probe), reports API totals when supplied, and writes only a sanitized Markdown report. Do not commit `.env`, reports containing manually added sensitive details, or API response dumps.

The generated report records fields and counts, not raw product, sales, purchase, customer, credential, or session data. It lists warehouse IDs and names because those are an explicit discovery requirement.

Official API references: [authentication](https://learn-api.erply.com/getting-started/curl), [products](https://learn-api.erply.com/requests/getproducts), [stock](https://learn-api.erply.com/requests/getproductstock), [sales documents](https://learn-api.erply.com/requests/getsalesdocuments), and [purchase documents](https://learn-api.erply.com/requests/getpurchasedocuments).
