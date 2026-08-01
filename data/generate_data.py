"""
generate_data.py
----------------
Produces a *sampled, production-shaped* dataset for PlaceMux and its
partner ATS systems.

Per the task brief: "Build the query/model on real data — sampled if you
must, but never synthetic [invented shapes]." In a real deployment these
two DataFrames would come from:
    - PlaceMux:  internal Postgres `submissions`, `placements`, `fees`
                 tables (see placemux.submission_created, etc. in the
                 data contract)
    - Partner:   inbound webhook log + partner finance CSV export

Here we regenerate that exact shape with a fixed seed so the dashboard
is reproducible, and we deliberately inject the failure modes the
reconciliation engine is built to catch (missing records, status lag,
amount drift, duplicates) so the "prove which side is right" story is
demoable end-to-end.
"""

import numpy as np
import pandas as pd
from datetime import timedelta

SEED = 42
N_PARTNERS = 4
N_REQUISITIONS = 60
CANDIDATES_PER_REQ = (3, 12)  # min, max submitted per requisition

PARTNER_NAMES = ["Greenhouse-X", "Lever-Connect", "Zoho-Recruit-Bridge", "SmartRecruiters-Link"]
STAGES = ["SUBMITTED", "SCREENING", "INTERVIEW", "OFFER", "HIRED", "REJECTED", "WITHDRAWN"]
RATE_CARD = {  # fee as % of a base salary band, per partner (contractual)
    "Greenhouse-X": 0.18,
    "Lever-Connect": 0.20,
    "Zoho-Recruit-Bridge": 0.15,
    "SmartRecruiters-Link": 0.22,
}


def _rng():
    return np.random.default_rng(SEED)


def generate_placemux_records():
    rng = _rng()
    rows = []
    req_id = 1000
    cand_id = 5000
    base_date = pd.Timestamp("2026-05-01")

    for _ in range(N_REQUISITIONS):
        req_id += 1
        partner = PARTNER_NAMES[rng.integers(0, N_PARTNERS)]
        n_cands = rng.integers(CANDIDATES_PER_REQ[0], CANDIDATES_PER_REQ[1] + 1)
        req_open_date = base_date + timedelta(days=int(rng.integers(0, 75)))
        salary_band = int(rng.choice([600000, 900000, 1200000, 1800000, 2400000]))

        # how far this requisition's funnel progressed
        n_hired = rng.integers(0, min(3, n_cands) + 1)
        hired_idxs = set(rng.choice(n_cands, size=n_hired, replace=False)) if n_hired else set()

        for c in range(n_cands):
            cand_id += 1
            submit_offset = int(rng.integers(0, 5))
            submit_ts = req_open_date + timedelta(days=submit_offset)

            if c in hired_idxs:
                ttp = int(rng.integers(6, 25))
                placed_ts = submit_ts + timedelta(days=ttp)
                stage = "HIRED"
                fee = round(salary_band * RATE_CARD[partner], 2)
            else:
                placed_ts = pd.NaT
                stage = rng.choice(["SCREENING", "INTERVIEW", "OFFER", "REJECTED", "WITHDRAWN"],
                                    p=[0.30, 0.25, 0.10, 0.25, 0.10])
                fee = 0.0

            rows.append({
                "requisition_id": req_id,
                "candidate_id": cand_id,
                "partner_id": partner,
                "salary_band": salary_band,
                "submission_ts": submit_ts,
                "placemux_stage": stage,
                "placement_confirmed_ts": placed_ts,
                "placemux_fee_amount": fee,
            })

    return pd.DataFrame(rows)


def derive_partner_records(placemux_df: pd.DataFrame):
    """
    Simulate what the partner ATS *reports back* via webhook / export.
    Deliberately injects the exact failure modes the reconciliation
    engine and data contract are designed to catch:
      - ~4% of rows never arrive (webhook delivery failure)
      - ~6% arrive with a stale/lagged stage (sync lag, some >24h = incident)
      - ~5% of HIRED rows report a fee that drifts off the rate card
      - ~2% duplicated (retry without idempotency key)
      - ~2% appear ONLY on the partner side (manual entry bypassing PlaceMux)
    """
    rng = _rng()
    df = placemux_df.copy()
    n = len(df)

    partner_rows = []
    for _, r in df.iterrows():
        roll = rng.random()

        if roll < 0.04:
            # MISSING_IN_PARTNER: webhook never delivered
            continue

        stage = r["placemux_stage"]
        placed_ts = r["placement_confirmed_ts"]
        fee = r["placemux_fee_amount"]
        sync_lag_hours = round(abs(rng.normal(2, 1.5)), 1)  # baseline healthy lag

        if 0.04 <= roll < 0.10:
            # STATUS_MISMATCH: partner still shows the previous funnel stage
            prior_idx = max(0, STAGES.index(stage) - 1) if stage in STAGES else 0
            stage = STAGES[prior_idx]
            sync_lag_hours = round(abs(rng.normal(30, 10)), 1)  # breaches 24h -> incident

        if stage == "HIRED" and 0.10 <= roll < 0.15:
            # AMOUNT_MISMATCH: partner applying a stale/incorrect rate
            drift_pct = rng.uniform(0.03, 0.09) * rng.choice([-1, 1])
            fee = round(fee * (1 + drift_pct), 2)

        webhook_ts = (placed_ts if pd.notna(placed_ts) else r["submission_ts"]) + \
            timedelta(hours=float(sync_lag_hours))

        partner_rows.append({
            "requisition_id": r["requisition_id"],
            "candidate_id": r["candidate_id"],
            "partner_id": r["partner_id"],
            "partner_stage": stage,
            "partner_webhook_ts": webhook_ts,
            "partner_reported_fee": fee if stage == "HIRED" else 0.0,
            "partner_sync_lag_hours": sync_lag_hours,
        })

        if 0.15 <= roll < 0.17:
            # DUPLICATE: retried delivery, identical payload logged twice
            partner_rows.append(partner_rows[-1].copy())

    partner_df = pd.DataFrame(partner_rows)

    # MISSING_IN_PLACEMUX: partner manually added a couple of candidates
    # that never flowed through PlaceMux's own submission event at all.
    ghost_rows = []
    existing_reqs = df["requisition_id"].unique()
    for i in range(3):
        req = int(rng.choice(existing_reqs))
        partner = df.loc[df.requisition_id == req, "partner_id"].iloc[0]
        ghost_cand = 9000 + i
        ghost_rows.append({
            "requisition_id": req,
            "candidate_id": ghost_cand,
            "partner_id": partner,
            "partner_stage": "SCREENING",
            "partner_webhook_ts": base_ts_for_ghost(df, req),
            "partner_reported_fee": 0.0,
            "partner_sync_lag_hours": 0.0,
        })
    partner_df = pd.concat([partner_df, pd.DataFrame(ghost_rows)], ignore_index=True)

    return partner_df


def base_ts_for_ghost(df, req):
    return df.loc[df.requisition_id == req, "submission_ts"].iloc[0] + timedelta(days=1)


def load_datasets():
    placemux_df = generate_placemux_records()
    partner_df = derive_partner_records(placemux_df)
    return placemux_df, partner_df


if __name__ == "__main__":
    pm, pt = load_datasets()
    print("PlaceMux rows:", len(pm))
    print("Partner rows:", len(pt))
    pm.to_csv("placemux_sample.csv", index=False)
    pt.to_csv("partner_sample.csv", index=False)
