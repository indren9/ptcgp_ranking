<div align="center">

# PTCGP Ranking · MARS

<img src="docs/assets/github-social-preview-final.jpg" alt="PTCGP Ranking MARS — Meta-Adjusted Regularized Score" width="100%">

**Reproducible, uncertainty-aware Pokémon TCG Pocket and Pokémon TCG Live deck ranking built from the Limitless Tournament API.**

[![Release: v1.0.1](https://img.shields.io/badge/release-v1.0.1-blue.svg)](https://github.com/indren9/ptcgp_ranking/releases/tag/v1.0.1)
[![Python 3.14](https://img.shields.io/badge/Python-3.14-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-2ea44f.svg)](LICENSE)
[![Tests](https://github.com/indren9/ptcgp_ranking/actions/workflows/tests.yml/badge.svg)](https://github.com/indren9/ptcgp_ranking/actions/workflows/tests.yml)
[![Pocket source: Limitless Tournament API](https://img.shields.io/badge/Pocket%20source-Limitless%20Tournament%20API-6f42c1)](https://docs.limitlesstcg.com/developer)

[Quick start](#quick-start) · [Latest completed meta](#latest-completed-meta) · [Documentation Wiki](https://github.com/indren9/ptcgp_ranking/wiki) · [MARS](#mars-in-one-minute)

</div>

PTCGP Ranking turns atomic Pokémon TCG Pocket and Pokémon TCG Live tournament
evidence into local metagame and matchup aggregates, then ranks decks with
**MARS** (Meta-Adjusted Regularized Score). It produces a ranking, heatmap,
Excel report, and reproducibility manifest while keeping uncertainty visible.

## Data source

For both supported games, the canonical production source is the
[officially documented Limitless Tournament API](https://docs.limitlesstcg.com/developer).
The pipeline reads event-level tournament discovery, details, standings, and
pairings; selects a versioned release/window scope; and aggregates the evidence
locally. Exact tournament IDs and immutable, hash-validated raw evidence support
replay. API failure never silently falls back to legacy HTML acquisition.

For **Pokémon TCG Pocket**, `game = POCKET` uses the Pocket release catalog and
latest-completed Standard-set semantics.

For **Pokémon TCG Live**, `game = PTCG` targets **Pokémon TCG Live Standard**:
`format = STANDARD`, online public tournaments, platform `PTCGL`, and decklists
required. Expansion and Standard-rotation boundaries come from the dedicated
TCG Live window catalog. See [`docs/ptcg_live_production.md`](docs/ptcg_live_production.md).

Legacy HTML acquisition remains available only for explicit rollback and
historical diagnostics. See [Limitless Tournament API Acquisition](https://github.com/indren9/ptcgp_ranking/wiki/Limitless-Tournament-API)
for the complete source boundary.

## Pipeline

```mermaid
flowchart LR
    A[Limitless Tournament API] --> B[Frozen tournament evidence]
    B --> C[Local meta + matchup reconstruction]
    C --> D[Dense directional contracts]
    D --> E[MARS]
    E --> F[Ranking / Heatmap / Report]
```

Limitless supplies atomic tournament evidence. PTCGP Ranking performs release
selection, deck identity normalization, aggregation, uncertainty handling, and
MARS locally. Canonical technical identity is `deck_id`; `deck_name` is display
metadata.

<!-- latest-completed-meta:start -->

## See MARS in action

### Latest completed Pocket meta: C1 — Dual Fusion

`Pokémon TCG Pocket` `Standard` `40 decks` `27,845 decisive matches` `84.62–100.00% coverage`

![Observed win-rate heatmap for the top 10 MARS decks](public/latest-meta/heatmap.png)

| Rank | Deck | Score % | MAS % | LB % | BT % | Coverage % |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 1 | Hoopa ex Mega Absol ex | 94.42 | 54.51 | 52.56 | 78.24 | 100.00 |
| 2 | Mega Altaria ex Espeon | 93.82 | 54.20 | 52.13 | 79.97 | 100.00 |
| 3 | Hoopa ex Mega Sableye ex | 92.71 | 55.51 | 51.73 | 78.72 | 100.00 |
| 4 | Mega Altaria ex Greninja | 92.01 | 53.72 | 51.53 | 77.59 | 100.00 |
| 5 | Suicune ex Baxcalibur | 90.36 | 53.14 | 51.18 | 74.29 | 100.00 |
| 6 | Dedenne ex Indeedee ex | 88.81 | 53.35 | 49.77 | 86.07 | 100.00 |
| 7 | Vespiquen ex Shuckle ex | 86.88 | 52.87 | 50.32 | 71.71 | 100.00 |
| 8 | Magnezone Miraidon ex | 86.83 | 52.46 | 50.10 | 74.38 | 100.00 |
| 9 | Miraidon ex Magnezone | 76.83 | 52.38 | 48.31 | 68.32 | 97.44 |
| 10 | Entei ex Charizard | 75.84 | 51.73 | 48.35 | 65.45 | 97.44 |

[Download the full ranking CSV](public/latest-meta/ranking.csv) · [Inspect the provenance manifest](public/latest-meta/manifest.json) · [Read the MARS methodology](MARS_explained.md)

`MAS_%` is posterior-smoothed performance against the observed meta; `LB_%` subtracts the configured uncertainty penalty. `BT_%` is regularized Bradley–Terry strength across the matchup graph. `Score_%` maps the standardized LB/BT composite through the normal CDF and is not a match win probability. `Coverage_%` is the share of core opponents with observed decisive matchup evidence.

> [!IMPORTANT]
> MARS is an analytical ranking of this observed, completed meta—not a tournament forecast. Sparse matchups, player skill, and later metagame shifts remain outside the score.

Built from public tournament data provided by [Limitless TCG](https://limitlesstcg.com/). See the official [Limitless developer guide](https://docs.limitlesstcg.com/developer). This independent project is not affiliated with or endorsed by Limitless TCG.

<!-- latest-completed-meta:end -->

## Pokémon TCG Live demonstration snapshot

The repository also includes a real public **Pokémon TCG Live Standard**
demonstration snapshot produced by the same Tournament API -> Core -> MARS
architecture:

- [ranking CSV](public/tcg-live/latest-meta/ranking.csv)
- [heatmap](public/tcg-live/latest-meta/heatmap.png)
- [provenance manifest](public/tcg-live/latest-meta/manifest.json)

This snapshot demonstrates the supported TCG Live path end to end. It may be
intentionally regenerated when useful, but it is **not** a continuously updated
public meta service and carries no freshness SLA.

The current snapshot (CRI, generated 2026-09-06) uses the earlier 00:00 UTC window
`[2026-05-21, 2026-07-16)`; the official boundaries are at 17:00 UTC. It has not
been regenerated (see [issue #36](https://github.com/indren9/ptcgp_ranking/issues/36)).

## Python support

**Requires Python 3.14.**

The project uses a **single active Python baseline** rather than a continuous
`>=` version range.

- Active and recommended project runtime: **Python 3.14**.
- Python **3.12 was historically validated but is not currently supported**.
- Python **3.13 is not validated and is not supported**.
- GitHub CI and Pocket GitHub shadow/production run on **Python 3.14**.
- The Windows scheduler remains on its **current deployed runtime and virtual
  environment, unchanged**.

## Quick start

```bash
git clone https://github.com/indren9/ptcgp_ranking.git
cd ptcgp_ranking
python -m venv .venv
python -m pip install -r requirements.txt
python -m cli.deck_ranking run --config config/pocket.yaml --progress
```

Run the same production architecture for Pokémon TCG Live Standard with:

```bash
python -m cli.deck_ranking run --config config/tcg.yaml --progress
```

Activate the virtual environment before installing and running. The command
performs Tournament API acquisition, local reconstruction, MARS, and reporting.
Results are written below `outputs/`, scoped by game, format, and release.

For a notebook, open [`notebooks/live_ranking.ipynb`](notebooks/live_ranking.ipynb),
select Pocket or TCG Live, and choose **Run All**. Live runs automatically ensure
catalog freshness. CLI and notebook share the production ranking pipeline. The
notebook uses the selected profile's acquisition, analysis, and local-output
settings. Canonical OneDrive publication remains in the production CLI/job
wrappers. See the
[runtime contract](docs/automatic_catalog_refresh.md) for operational details.

The retained `--skip-scrape` name is a compatibility flag for a no-network
downstream rebuild from saved/frozen inputs. It is distinct from exact Tournament
API OFFLINE replay. See [Getting Started](https://github.com/indren9/ptcgp_ranking/wiki/Getting-Started).

## Reproducibility

```text
LIVE acquisition → frozen evidence → exact refs/hashes → deterministic OFFLINE replay
```

HTTP response caching is an optimization, not the source of truth. Frozen,
validated evidence is. Exact OFFLINE replay makes zero network calls and rebuilds
the normalized acquisition contracts deterministically.

For completed Pocket metas, GitHub Actions can now perform the complete rollover
after a successful expansion-catalog refresh: derive the newly completed set,
acquire canonical Tournament API evidence, persist immutable raw privately,
replay it OFFLINE, run Core + MARS, validate the public bundle, and publish only
after every gate passes. Any failure leaves the previously published snapshot
unchanged.

Pokémon TCG Live uses the same frozen-evidence and exact OFFLINE replay model.
Its public demonstration snapshot is refreshed intentionally rather than through
a required continuous GitHub Actions schedule.

See [Reproducibility](https://github.com/indren9/ptcgp_ranking/wiki/Reproducibility).

## MARS in one minute

MARS combines a conservative lower-bound signal (`LB`) with regularized
Bradley–Terry strength (`BT`):

```text
z_comp = alpha × z(LB) + (1 - alpha) × z(BT)
Score_% = 100 × Phi(z_comp)
```

The shipped profiles use `Z_PENALTY: 1.96`. `Score_%` is a percentile-like
analytical composite, not a matchup win probability, and **MARS is not a
tournament forecast**. Read the [Wiki summary](https://github.com/indren9/ptcgp_ranking/wiki/MARS-Methodology)
or the canonical [MARS methodology](MARS_explained.md).

## Outputs

A normal run can produce a ranked CSV, observed win-rate heatmap, styled Excel
matchup report, machine-readable run manifest, and coverage diagnostics. The
`user`, `reproducible`, and `debug` profiles control persistence depth. See
[Outputs](https://github.com/indren9/ptcgp_ranking/wiki/Outputs) and the
[saved output contract](docs/output_contract.md).

## Game scope

| Game | Production acquisition | Public example contract |
| --- | --- | --- |
| Pokémon TCG Pocket | Limitless Tournament API is canonical/default | Living public preview with validated periodic rollover |
| Pokémon TCG Live Standard | Limitless Tournament API, `game = PTCG`, `STANDARD`, online `PTCGL`, public tournaments with decklists | Public demonstration snapshot; intentionally refreshable, no continuous-publication requirement |

Both games use the same downstream Core contracts and source-agnostic MARS
pipeline. TCG Live window and eligibility semantics are frozen separately in
[`docs/ptcg_live_production.md`](docs/ptcg_live_production.md).

## Documentation

The [GitHub Wiki](https://github.com/indren9/ptcgp_ranking/wiki) is the detailed
documentation layer: [Getting Started](https://github.com/indren9/ptcgp_ranking/wiki/Getting-Started),
[Limitless Tournament API](https://github.com/indren9/ptcgp_ranking/wiki/Limitless-Tournament-API),
[Architecture](https://github.com/indren9/ptcgp_ranking/wiki/Architecture),
[Reproducibility](https://github.com/indren9/ptcgp_ranking/wiki/Reproducibility),
[MARS Methodology](https://github.com/indren9/ptcgp_ranking/wiki/MARS-Methodology),
[Outputs](https://github.com/indren9/ptcgp_ranking/wiki/Outputs),
[Latest Completed Meta](https://github.com/indren9/ptcgp_ranking/wiki/Latest-Completed-Meta), and
[FAQ](https://github.com/indren9/ptcgp_ranking/wiki/FAQ).

## Attribution and license

Tournament evidence is provided by [Limitless TCG](https://limitlesstcg.com/)
through its [developer-documented API](https://docs.limitlesstcg.com/developer).
PTCGP Ranking performs the local aggregation, uncertainty handling, and MARS
analysis. This independent project is not affiliated with or endorsed by
Limitless TCG.

Released under the [MIT License](LICENSE). Pokémon and related names are
trademarks of their respective owners; see [NOTICE](NOTICE). The MIT License
covers this repository's code, and no license is asserted for third-party
tournament data.

## Pokémon TCG Live production

Pokémon TCG Live Standard is a fully supported production target. The frozen
Tournament API acquisition, eligibility, window-selection, Core/MARS, replay,
and publication contract is documented in
[`docs/ptcg_live_production.md`](docs/ptcg_live_production.md).
