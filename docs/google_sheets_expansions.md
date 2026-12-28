# Google Sheets expansion catalog

The public Pocket expansion catalog is generated from Limitless once per day by
`.github/workflows/update-expansion-catalog.yml`. The workflow commits the file
only when the list changes. Fixed expansions that Limitless does not expose are
maintained in `config/manual_expansions_pocket.csv`, merged with the live list,
and sorted naturally by code before publication.

Import the two-column catalog into a dedicated Google Sheets tab with:

```text
=IMPORTDATA("https://raw.githubusercontent.com/indren9/ptcgp_ranking/main/public/expansions_pocket_standard.csv")
```

The repository and the raw CSV must be publicly readable for `IMPORTDATA` to
work without authentication. Google Sheets checks `IMPORTDATA` sources for
updates periodically while the spreadsheet is open.

To refresh the catalog manually, open the repository's **Actions** page, select
**Update public expansion catalog**, choose **Run workflow**, and wait for the
workflow to finish.

`main` is protected, so the workflow publishes a changed catalog with the same
publisher GitHub App as the completed-meta rollover
(`MARS_PUBLISHER_CLIENT_ID` and `MARS_PUBLISHER_PRIVATE_KEY`). The default
workflow token is read-only, and the job runs only from `main`.

To add another special reprint expansion, append a `code,name` row to
`config/manual_expansions_pocket.csv` and commit it. If Limitless later exposes
the same code, the manual name takes precedence without creating a duplicate.
