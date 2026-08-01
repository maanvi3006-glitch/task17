"""
reconciliation.py
------------------
Reconciles PlaceMux's own records against what partner ATS systems report
back over webhooks / finance exports.

This module is the literal source-of-truth answer to the brief's
"good looks like" bar:
    "When a partner's numbers disagree with yours, you can prove which
     is right and why."

Every row gets exactly one discrepancy_type (see contracts/data_contract.yaml
-> discrepancy_types) plus a human-readable `explanation` that states which
side is authoritative for that field, per the data contract.
"""

import numpy as np
import pandas as pd

STAGE_ORDER = ["SUBMITTED", "SCREENING", "INTERVIEW", "OFFER", "HIRED", "REJECTED", "WITHDRAWN"]
AMOUNT_TOLERANCE_PCT = 0.01   # from data_contract.yaml: fee_amount_reconciled
SYNC_LAG_INCIDENT_HOURS = 24  # from data_contract.yaml: status_sync_lag_hours


def reconcile(placemux_df: pd.DataFrame, partner_df: pd.DataFrame) -> pd.DataFrame:
    key = ["requisition_id", "candidate_id"]

    # --- flag duplicates on the partner side before merging (contract: DUPLICATE) ---
    dup_mask = partner_df.duplicated(subset=key, keep=False)
    dup_keys = partner_df.loc[dup_mask, key].drop_duplicates()
    partner_dedup = partner_df.drop_duplicates(subset=key, keep="first")

    merged = pd.merge(
        placemux_df, partner_dedup, on=key + ["partner_id"], how="outer", indicator=True
    )

    def classify(row):
        # 1. Presence checks first — cheapest and highest-priority signal
        if row["_merge"] == "left_only":
            return "MISSING_IN_PARTNER"
        if row["_merge"] == "right_only":
            return "MISSING_IN_PLACEMUX"

        # 2. Duplicate flag (checked against the pre-merge dup key set)
        is_dup = ((dup_keys["requisition_id"] == row["requisition_id"]) &
                  (dup_keys["candidate_id"] == row["candidate_id"])).any()
        if is_dup:
            return "DUPLICATE"

        # 3. Amount mismatch (only meaningful once both sides say HIRED)
        if row.get("placemux_stage") == "HIRED" or row.get("partner_stage") == "HIRED":
            pm_fee = row.get("placemux_fee_amount", 0) or 0
            pt_fee = row.get("partner_reported_fee", 0) or 0
            if pm_fee > 0 and abs(pm_fee - pt_fee) > AMOUNT_TOLERANCE_PCT * pm_fee:
                return "AMOUNT_MISMATCH"

        # 4. Status mismatch
        if row.get("placemux_stage") != row.get("partner_stage"):
            return "STATUS_MISMATCH"

        return "OK"

    merged["discrepancy_type"] = merged.apply(classify, axis=1)

    # sync lag hours: use the value reported alongside the partner webhook when present
    merged["sync_lag_hours"] = merged["partner_sync_lag_hours"]
    merged["is_lag_incident"] = merged["sync_lag_hours"] > SYNC_LAG_INCIDENT_HOURS

    merged["fee_delta"] = (merged["placemux_fee_amount"].fillna(0) -
                            merged["partner_reported_fee"].fillna(0))
    merged["fee_delta_pct"] = np.where(
        merged["placemux_fee_amount"].fillna(0) > 0,
        (merged["fee_delta"] / merged["placemux_fee_amount"].replace(0, np.nan)) * 100,
        0,
    )

    merged["source_of_truth"] = merged["discrepancy_type"].map({
        "MISSING_IN_PARTNER": "PlaceMux (submission_created is authoritative)",
        "MISSING_IN_PLACEMUX": "Needs manual review — candidate bypassed PlaceMux intake",
        "STATUS_MISMATCH": "PlaceMux, pending partner sync catch-up" ,
        "AMOUNT_MISMATCH": "PlaceMux rate-card calculation is authoritative",
        "DUPLICATE": "PlaceMux (dedupe partner webhook by idempotency key)",
        "OK": "Both sides agree",
    })

    merged["explanation"] = merged.apply(_explain_row, axis=1)
    return merged


def _explain_row(row):
    t = row["discrepancy_type"]
    if t == "MISSING_IN_PARTNER":
        return f"Submitted in PlaceMux on {row['submission_ts']}, but no webhook ack ever received from partner."
    if t == "MISSING_IN_PLACEMUX":
        return "Partner reports this candidate but PlaceMux has no submission_created event — likely manual entry on partner side."
    if t == "STATUS_MISMATCH":
        return f"PlaceMux shows '{row.get('placemux_stage')}', partner shows '{row.get('partner_stage')}'. Lag={row.get('sync_lag_hours')}h."
    if t == "AMOUNT_MISMATCH":
        return f"PlaceMux fee ₹{row.get('placemux_fee_amount'):,.0f} vs partner-reported ₹{row.get('partner_reported_fee'):,.0f} ({row.get('fee_delta_pct'):.1f}% drift)."
    if t == "DUPLICATE":
        return "Partner sent more than one webhook for this candidate (idempotency key missing / retry storm)."
    return "Matched within tolerance."


def summarize(reconciled: pd.DataFrame) -> dict:
    total = len(reconciled)
    by_type = reconciled["discrepancy_type"].value_counts().to_dict()
    ok = by_type.get("OK", 0)
    match_rate = round(100 * ok / total, 2) if total else 0.0

    incidents = reconciled[reconciled["is_lag_incident"] == True]  # noqa: E712
    total_fee_delta = reconciled.loc[reconciled["discrepancy_type"] == "AMOUNT_MISMATCH", "fee_delta"].sum()

    return {
        "total_records": total,
        "match_rate_pct": match_rate,
        "by_discrepancy_type": by_type,
        "sla_incidents_over_24h": len(incidents),
        "net_fee_delta": round(float(total_fee_delta), 2),
        "uncertainty_note": (
            f"Reconciliation is exact-match on identity fields (requisition_id, "
            f"candidate_id) and tolerance-banded on fee (±{AMOUNT_TOLERANCE_PCT*100:.0f}%) "
            f"and sync lag (<= {SYNC_LAG_INCIDENT_HOURS}h). Anything outside these bands "
            f"is surfaced, never silently averaged away."
        ),
    }


def simulate_failure_path(reconciled: pd.DataFrame, drop_fraction: float = 0.15, seed: int = 7):
    """
    Stage E, step 3: 'Break it on purpose.'
    Simulates a partner webhook outage — a chunk of partner-side data
    goes stale/missing — and returns the degraded reconciliation view
    plus the alert PlaceMux should raise.
    """
    rng = np.random.default_rng(seed)
    degraded = reconciled.copy()
    idx = degraded.sample(frac=drop_fraction, random_state=seed).index
    degraded.loc[idx, ["partner_stage", "partner_webhook_ts", "partner_reported_fee",
                        "sync_lag_hours"]] = np.nan
    degraded.loc[idx, "discrepancy_type"] = "MISSING_IN_PARTNER"
    degraded.loc[idx, "explanation"] = "SIMULATED OUTAGE: partner webhook endpoint unreachable; PlaceMux record stands alone."

    alert = {
        "severity": "P2",
        "message": (
            f"Partner webhook ingestion degraded: {len(idx)} of {len(degraded)} "
            f"records ({drop_fraction*100:.0f}%) missing partner confirmation. "
            f"Falling back to PlaceMux-only figures for affected requisitions; "
            f"invoicing paused on affected placements until partner sync resumes."
        ),
    }
    return degraded, alert
