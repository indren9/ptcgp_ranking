# MARS — CURRENT VIEW

**Status:** CURRENT
**Documentation reviewed:** 2026-12-28. This is not a technical certification.

**Scope:** `indren9/ptcgp_ranking`, canonical branch `main`. Supported production targets: Pokémon TCG Pocket and Pokémon TCG Live Standard.

## Who decides

- Andrea is the final decision authority.
- A technical PASS is not an approval, and neither is silence.

## Not without Andrea's explicit approval

- Changing MARS methodology (including `MARSConfig`). Such changes are explicit, approved separately and kept apart from bugfix, refactor, acquisition or routing work.
- Changing canonical I/O contracts.
- Changing canonical acquisition policy: production uses the Limitless Tournament API; legacy HTML is for historical validation and rollback only, with no silent fallback.
- Reopening or replacing FROZEN decisions or artifacts.
- Deleting or rewriting history or canonical artifacts.
- Resolving a real conflict between authorities by assumption: stop and ask.

This list adds to the common authorizations in the [Agent Operating Guide §1-bis](https://app.notion.com/p/4070b32ce54781f1aa75fe1ebf66a68c), including code, canonical data, production, schedulers, permissions and automations. It does not replace them.

## Where to read the real state

- Code, tests and documentation: GitHub LIVE. It prevails over any static copy; report the conflict.
- Release windows: `data/reference/pocket_releases.json` and `data/reference/ptcg_live_windows.json`.
- Run parameters: the selected YAML in `config/`. Methodology: `MARS_explained.md`, `core/`, `mars/`.
- Run results: state or pointer → manifest → artifact → hash.
- Architecture standby is in force ([decision](https://github.com/indren9/ptcgp_ranking/issues/38#issuecomment-7221907766)): only narrowly scoped reliability work, on demonstrated need and separate authorization. Refactor and roadmap work stay suspended.
- Operational contracts: [TCG production](ptcg_live_production.md), [private TCG RAW](tcg-private-local-raw-contract.md).
- Current nomination, operational planning and handover: [MARS workspace on Notion](https://app.notion.com/p/41c0b32ce54781c1b67ddc966f02ef06). It is an index and does not certify technical state.
- Chat Madre succession: [specialist protocol](chat_madre_succession_protocol.md).
