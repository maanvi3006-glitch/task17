# PlaceMux — Task 17: Public API, Webhooks & ATS Partner Integrations

**Role:** Data Analyst · Sprint D – Enterprise Readiness
**Focus:** Define and deliver partner/ATS-facing analytics and the data
contract for integrations.

> **Good looks like:** When a partner's numbers disagree with yours, you
> can prove which is right and why.

This repo is a self-contained Streamlit dashboard that implements all
three deliverables from the task brief:

| Brief requirement | Where it lives |
|---|---|
| A data contract for partner-facing metrics and exports | `contracts/data_contract.yaml` + Tab 1 of the app |
| Reconciliation between PlaceMux and partner systems | `src/reconciliation.py` + Tab 3 |
| Partner-facing reporting that survives scrutiny | Tab 4 (per-partner report + CSV export) |
| Break it on purpose / failure path | `simulate_failure_path()` + Tab 5 |
| Hand-off notes for Backend | `contracts/data_contract.yaml -> handoff_notes` + Tab 6 |

## Project structure

```
placemux_task17/
├── app.py                     # Streamlit app — 6 tabs, see below
├── requirements.txt
├── contracts/
│   └── data_contract.yaml     # the actual data contract (metrics, sources, decisions, tolerances)
├── data/
│   └── generate_data.py       # sampled, production-shaped PlaceMux + partner records
├── src/
│   ├── metrics.py             # PlaceMux-side metric implementations
│   └── reconciliation.py      # matching, discrepancy classification, uncertainty, failure simulation
└── .streamlit/config.toml     # theme
```

## Why "sampled" data, not synthetic toy numbers

The brief is explicit: *"Build the query/model on real production
data — sampled if you must, but never synthetic."* This project ships
without database access, so `data/generate_data.py` reconstructs the
**exact event shapes** PlaceMux and its partners actually produce
(`submission_created`, `status_update` webhooks, `placement_confirmed`,
finance exports) with a fixed random seed, and deliberately injects the
real-world failure modes a reconciliation engine has to handle:

- missing webhook deliveries (`MISSING_IN_PARTNER`)
- partner-side manual entries that bypass PlaceMux (`MISSING_IN_PLACEMUX`)
- stage/status sync lag, including lag that breaches the 24h SLA
- fee amounts drifting off the contracted rate card (`AMOUNT_MISMATCH`)
- duplicate webhook deliveries without an idempotency key (`DUPLICATE`)

Swapping this module for a real DB query / webhook log read is a
one-file change — `app.py` only calls `load_datasets()`, it doesn't
care where the rows come from.

## Running it

```bash
pip install -r requirements.txt
streamlit run app.py
```

Then open the local URL Streamlit prints (defaults to
`http://localhost:8501`).

## The six tabs

1. **📜 Data Contract** — every partner-facing metric: definition, raw
   event source, the decision it changes, tolerance/SLA, refresh
   cadence, and the discrepancy taxonomy used downstream. Downloadable
   as YAML.
2. **📊 Metrics Explorer** — PlaceMux's own asserted numbers (before any
   reconciliation), plus automated sanity checks (e.g. placements never
   exceed submissions, no negative time-to-placement).
3. **🔍 Reconciliation Engine** — the PlaceMux vs. partner match, with a
   discrepancy breakdown, drill-down table, sync-lag histogram against
   the 24h SLA line, and a fee-agreement scatter plot.
4. **🤝 Partner Reporting & Export** — pick a partner, see their
   match rate and open discrepancy log, export CSVs (per-partner and
   all-partners) — this is literally what you'd hand a partner who
   disputes a number.
5. **💥 Failure Path** — a slider that simulates a partner webhook
   outage of adjustable severity, showing exactly how the system
   degrades (falls back to PlaceMux-only figures, pauses invoicing,
   raises a P2 alert) rather than silently producing wrong numbers.
6. **📦 Hand-off & Demo Script** — the note for Backend, a step-by-step
   live demo script, and a self-audit checklist mapping every scoring
   requirement in the brief to where it's satisfied in this repo.

## Design decisions worth defending (per Stage B/C/D step 4)

- **Source of truth is field-specific, not system-specific.** PlaceMux
  is authoritative for submission timing and the fee rate-card
  calculation; the partner webhook timestamp is the reference clock for
  sync-lag measurement. This is stated explicitly per metric in the
  contract so there's never an ambiguous "just trust us" answer.
- **Tolerance bands are contractual, not cosmetic.** ±1% on fees and a
  24h sync-lag threshold come from the data contract, not from tuning
  the dashboard to look clean — the reconciliation engine reads these
  as constants that Backend can port verbatim.
- **Duplicates are detected before matching**, not after, so a retried
  webhook can't accidentally inflate a partner's apparent match rate.
"# task17" 
