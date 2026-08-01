"""
metrics.py
----------
Implements each metric defined in contracts/data_contract.yaml directly
against the PlaceMux-side data. These are the numbers PlaceMux asserts
before any reconciliation with the partner happens (i.e. "our side of
the story"), used for the Metrics Explorer tab and partner exports.
"""

import numpy as np
import pandas as pd


def candidates_submitted(placemux_df: pd.DataFrame, by="partner_id") -> pd.DataFrame:
    out = placemux_df.groupby(by)["candidate_id"].nunique().reset_index()
    out.columns = [by, "candidates_submitted"]
    return out.sort_values("candidates_submitted", ascending=False)


def placements_confirmed(placemux_df: pd.DataFrame, by="partner_id") -> pd.DataFrame:
    hired = placemux_df[placemux_df["placemux_stage"] == "HIRED"]
    out = hired.groupby(by)["candidate_id"].nunique().reset_index()
    out.columns = [by, "placements_confirmed"]
    return out.sort_values("placements_confirmed", ascending=False)


def time_to_placement_days(placemux_df: pd.DataFrame, by="partner_id") -> pd.DataFrame:
    hired = placemux_df[placemux_df["placemux_stage"] == "HIRED"].copy()
    hired["ttp_days"] = (hired["placement_confirmed_ts"] - hired["submission_ts"]).dt.days
    out = hired.groupby(by)["ttp_days"].agg(["mean", "median", "std", "count"]).reset_index()
    out.columns = [by, "mean_days", "median_days", "std_days", "n_placements"]
    return out.round(1).sort_values("median_days")


def funnel_conversion(placemux_df: pd.DataFrame) -> pd.DataFrame:
    total = placemux_df.groupby("partner_id")["candidate_id"].nunique()
    hired = placemux_df[placemux_df["placemux_stage"] == "HIRED"].groupby("partner_id")["candidate_id"].nunique()
    out = pd.DataFrame({"submitted": total, "hired": hired}).fillna(0)
    out["conversion_rate_pct"] = (out["hired"] / out["submitted"] * 100).round(1)
    return out.reset_index().sort_values("conversion_rate_pct", ascending=False)


def revenue_summary(placemux_df: pd.DataFrame, by="partner_id") -> pd.DataFrame:
    hired = placemux_df[placemux_df["placemux_stage"] == "HIRED"]
    out = hired.groupby(by)["placemux_fee_amount"].sum().reset_index()
    out.columns = [by, "total_fees_inr"]
    return out.sort_values("total_fees_inr", ascending=False)


def sanity_checks(placemux_df: pd.DataFrame) -> list:
    """
    Stage B/C step 3: 'sanity-check the magnitude'.
    Returns a list of (check_name, passed: bool, detail) tuples so the
    dashboard can show these as pass/fail chips, not just numbers.
    """
    checks = []

    hired = placemux_df[placemux_df["placemux_stage"] == "HIRED"]
    n_hired = len(hired)
    n_total = len(placemux_df)
    checks.append((
        "Placements <= Submissions",
        n_hired <= n_total,
        f"{n_hired} placements out of {n_total} submissions",
    ))

    neg_ttp = hired[(hired["placement_confirmed_ts"] < hired["submission_ts"])]
    checks.append((
        "No negative time-to-placement",
        len(neg_ttp) == 0,
        f"{len(neg_ttp)} rows with placement date before submission date",
    ))

    zero_fee_hires = hired[hired["placemux_fee_amount"] <= 0]
    checks.append((
        "Every HIRED row has a non-zero fee",
        len(zero_fee_hires) == 0,
        f"{len(zero_fee_hires)} HIRED rows with fee <= 0",
    ))

    dup_keys = placemux_df.duplicated(subset=["requisition_id", "candidate_id"]).sum()
    checks.append((
        "No duplicate (requisition_id, candidate_id) in PlaceMux source",
        dup_keys == 0,
        f"{dup_keys} duplicate keys found",
    ))

    return checks
