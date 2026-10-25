#!/usr/bin/env python3
"""Build the combined Neurexa library: one window, one HCP cohort, every table joinable (SCRUM-2014).

Background
----------
SCRUM-1197 cut each table to ~500k tokens on its own, so every file kept a different
date window (digital media 2024-03-30, Rx 2025-03-05..13, email Feb 2025, ...) and the
HCP list kept an NPI range. Across files almost nothing joined: claims -> Rx 0%,
Rx -> patient 0.5%, email -> HCP 1%. Selecting every file was ~5M real tokens.

This script replaces that library with ONE coherent slice of the full Neurexa sources:

- One window, WINDOW_START..WINDOW_END: the only 12 months where every activity
  source has data (Rx/claims start 2024-Q2, marketing ends 2025-Q2).
- One HCP cohort: a deterministic hash sample of HCPs with Rx in the window. Most are
  "engaged" (Rx + rep calls + email in the window), the rest are an Rx-only control
  group, so engaged-vs-not questions have an answer.
- Every HCP-level table is filtered to the cohort; patients and claims follow the
  cohort's Rx rows, so every key joins.
- National tables (paid media, website, copay, marketing cost) keep the whole window,
  rolled up so totals stay exact.

The same files are loaded into the Proclaim "Noclaim" workspace (ClickHouse), so the
two demos answer from identical data.

Sources are the full parquets in s3://neurexa-neurexa/<table>/ (gitignored), e.g.:

    for s in claims_processing_activity claims_status copay_activity cost_activity \\
             digitalmedia_activity dim_hcpspecialty dim_patient email_activity hcp_list \\
             hcp_prescribing_activity hcp_specialty_zip paidsearch_activity \\
             paidsocial_activity sales_rep_call_activity sample_activity \\
             speaker_activity speaker_hcp_activity website_activity; do
      aws s3 cp --recursive "s3://neurexa-neurexa/$s/" "data-src/$s/" \\
        --profile <profile> --only-show-errors
    done

Then (pip install duckdb pyarrow pytz):

    python3 scripts/build_combined_library.py --source data-src
    node scripts/generate-library-token-meta.cjs
    pnpm precalculate-library-tokens     # exact per-model counts (needs API keys)

`--measure` also prints the real Claude token count of the whole library (needs
ANTHROPIC_API_KEY) without the precalculate step; use it to size --cohort.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import urllib.request
from pathlib import Path

import duckdb

REPO = Path(__file__).resolve().parents[1]
LIB = REPO / "public" / "library"

WINDOW_START = "2024-07-01"
WINDOW_END = "2025-06-30"
SEED = "scrum-2014"
DEFAULT_COHORT = 170
# Share of the cohort drawn from Rx-only HCPs (no rep call and no email in the window).
CONTROL_SHARE = 0.25

ANCHOR_MODEL = "claude-opus-4-7"

SOURCES = [
    "claims_processing_activity",
    "claims_status",
    "copay_activity",
    "cost_activity",
    "digitalmedia_activity",
    "dim_hcpspecialty",
    "dim_patient",
    "email_activity",
    "hcp_list",
    "hcp_prescribing_activity",
    "hcp_specialty_zip",
    "paidsearch_activity",
    "paidsocial_activity",
    "sales_rep_call_activity",
    "sample_activity",
    "speaker_activity",
    "speaker_hcp_activity",
    "website_activity",
]

# Output tables in manifest order: (id, display name, file stem).
TABLES = [
    ("hcp", "HCPs", "hcp"),
    ("patient", "Patients", "patient"),
    ("rx", "Rx (HCP prescribing activity)", "rx"),
    ("claims", "Claims", "claims"),
    ("rep-calls", "Sales rep calls", "rep_calls"),
    ("samples", "Samples", "samples"),
    ("email", "Email activity", "email"),
    ("speaker-events", "Speaker events", "speaker_events"),
    ("speaker-attendance", "Speaker event attendance", "speaker_attendance"),
    ("paid-media-weekly", "Paid media (weekly)", "paid_media_weekly"),
    ("website-daily", "Website activity (daily)", "website_daily"),
    ("copay-weekly", "Copay claims (weekly)", "copay_weekly"),
    ("marketing-cost-monthly", "Marketing cost (monthly)", "marketing_cost_monthly"),
]

# Shipped as data_guide.md, first in the manifest. The Proclaim workspace carries the same
# facts as table and column descriptions.
DATA_GUIDE = """\
# Neurexa commercial data: {start} to {end}

All files cover one window, {start} to {end} inclusive, and one group of {n} HCPs
(prescribers). Every HCP-level file is limited to those HCPs, so the files join.
Dates are YYYY-MM-DD. NPIs are 10-character strings; keep leading zeros.

The HCP group is a sample, not the whole market: {engaged} HCPs had Rx, rep calls and
email in the window, and {control} had Rx but no rep call and no email.

## HCP-level files (limited to the {n} HCPs)
- hcp: one row per HCP (npi). Specialty, address, targeting flags (neurexa_target,
  bzs_hcp_priority, ped_hcp_priority), contact consent.
- rx: one row per prescription submission (rx_id). npi -> hcp, patient_id -> patient.
  distribution_channel, payer and abandoned are only filled for Zemlora.
  total_trx can be 0 or negative (reversals).
- claims: one row per claim (claim_id) on a prescription in rx (rx_id). Milestone
  dates show how far the claim got; last_status is where it ended.
- patient: one row per patient on those prescriptions. current_prescriber_npi may be
  an HCP outside the group.
- rep_calls: one row per sales rep call (call_id). detailed_products lists the
  products discussed, separated by |.
- samples: samples left on calls (call_id -> rep_calls).
- email: one row per email sent to an HCP. Opens and clicks are rare in this data.
- speaker_events: every speaker program in the window. speaker_attendance links an
  event (event_id) to the HCPs in the group who attended.

## National files (whole market, not limited to the HCP group)
- paid_media_weekly: paid search, paid social and digital media rolled up by week
  (week_start is a Monday), channel, brand_target (DTC or HCP) and indication.
  Digital media has no cost here; its spend is in marketing_cost_monthly.
- marketing_cost_monthly: spend by month, brand_target and channel.
- website_daily: brand website traffic by day.
- copay_weekly: copay claims by week (week is the reported date; it can fall on a
  Saturday, Sunday or Monday).
"""

# Most source dates are stored at 19:00/20:00 UTC of the intended day (weeks land on
# Mondays, months on the 1st, quarters end on the 30th), so the UTC date is the day.
# The connection runs in UTC; never cast in a local zone.
DAY = "CAST({c} AS DATE)"


def day(col: str) -> str:
    return DAY.format(c=col)


def build(con: duckdb.DuckDBPyConnection, src: Path, cohort_size: int) -> None:
    for t in SOURCES:
        con.execute(f"CREATE VIEW src_{t} AS SELECT * FROM read_parquet('{src / t}/*.parquet')")

    w = f"BETWEEN DATE '{WINDOW_START}' AND DATE '{WINDOW_END}'"
    n_control = round(cohort_size * CONTROL_SHARE)
    n_engaged = cohort_size - n_control

    con.execute(f"""
        CREATE TABLE pool AS
        WITH rx AS (SELECT DISTINCT prescriber_npi AS npi FROM src_hcp_prescribing_activity
                    WHERE {day('date_submitted')} {w}),
             ca AS (SELECT DISTINCT npi FROM src_sales_rep_call_activity WHERE {day('call_date')} {w}),
             em AS (SELECT DISTINCT hcp_npi AS npi FROM src_email_activity
                    WHERE {day('created_date_time')} {w})
        SELECT h.npi,
               CASE WHEN ca.npi IS NOT NULL AND em.npi IS NOT NULL THEN 'engaged'
                    WHEN ca.npi IS NULL AND em.npi IS NULL THEN 'control' END AS grp,
               md5('{SEED}:' || h.npi) AS h
        FROM src_hcp_list h
        JOIN rx USING (npi)
        LEFT JOIN ca USING (npi)
        LEFT JOIN em USING (npi)
    """)
    con.execute(f"""
        CREATE TABLE cohort AS
        SELECT npi FROM (SELECT npi FROM pool WHERE grp = 'engaged' ORDER BY h LIMIT {n_engaged})
        UNION ALL
        SELECT npi FROM (SELECT npi FROM pool WHERE grp = 'control' ORDER BY h LIMIT {n_control})
    """)

    # ---- HCP-level facts -------------------------------------------------------------
    con.execute(f"""
        CREATE TABLE out_rx AS
        SELECT id AS rx_id, prescriber_npi AS npi, product_name AS product,
               {day('date_submitted')} AS date_submitted, total_trx, total_units,
               patient_id, distribution_channel, payer, abandoned
        FROM src_hcp_prescribing_activity
        WHERE prescriber_npi IN (SELECT npi FROM cohort) AND {day('date_submitted')} {w}
        ORDER BY date_submitted, rx_id
    """)
    # Claims follow the cohort's Rx; claim processing folds in as one date per milestone.
    con.execute("""
        CREATE TABLE out_claims AS
        WITH ev AS (
            SELECT claim_id,
                   min(CAST(datetime_status AS DATE)) FILTER (WHERE status = 'Benefits Investigation') AS benefits_investigation_date,
                   min(CAST(datetime_status AS DATE)) FILTER (WHERE status = 'SP Referral') AS sp_referral_date,
                   min(CAST(datetime_status AS DATE)) FILTER (WHERE status = 'Shipment Scheduled') AS shipment_scheduled_date,
                   min(CAST(datetime_status AS DATE)) FILTER (WHERE status = 'Shipment Received') AS shipment_received_date,
                   min(CAST(datetime_status AS DATE)) FILTER (WHERE status = 'Abandoned') AS abandoned_date
            FROM src_claims_processing_activity GROUP BY claim_id
        )
        SELECT c.id AS claim_id, c.prescribing_id AS rx_id, c.prescriber_id AS npi, c.patient_id,
               c.product, CAST(c.datetime_start AS DATE) AS received_date,
               ev.benefits_investigation_date, ev.sp_referral_date, ev.shipment_scheduled_date,
               ev.shipment_received_date, ev.abandoned_date,
               CAST(c.datetime_closed AS DATE) AS closed_date,
               c.last_status, c.triaged_to_sp, c.pharmacy, c.oop_cost,
               round(c.dispense_time, 2) AS dispense_time_days
        FROM src_claims_status c LEFT JOIN ev ON ev.claim_id = c.id
        WHERE c.prescribing_id IN (SELECT rx_id FROM out_rx)
        ORDER BY received_date, claim_id
    """)
    con.execute("""
        CREATE TABLE out_patient AS
        SELECT patient_id, product, current_prescriber AS current_prescriber_npi, city, state,
               age_band, prior_non_neurexa_therapies, recent_therapy_switch_6mo,
               trivaxa_propensity, zemlora_propensity, discontinuations,
               remaining AS remaining_fills, DATE '1970-01-01' + CAST(next_due_day AS INTEGER) AS next_due_date
        FROM src_dim_patient
        WHERE patient_id IN (SELECT patient_id FROM out_rx UNION SELECT patient_id FROM out_claims)
        ORDER BY patient_id
    """)
    # The call and email sources repeat some rows exactly; DISTINCT keeps counts honest.
    con.execute(f"""
        CREATE TABLE out_rep_calls AS
        SELECT DISTINCT call_id, npi, {day('call_date')} AS call_date, sales_type, call_type,
               call_activity_type,
               array_to_string(list_sort(CAST(from_json(replace(detailed_products, '''', '"'), '["VARCHAR"]') AS VARCHAR[])), '|') AS detailed_products,
               sales_rep, sales_rep_id, has_datasheet, has_poster, has_checklist
        FROM src_sales_rep_call_activity
        WHERE npi IN (SELECT npi FROM cohort) AND {day('call_date')} {w}
        ORDER BY call_date, call_id
    """)
    con.execute(f"""
        CREATE TABLE out_samples AS
        SELECT call_id, npi, {day('sample_date')} AS sample_date, call_type, sample_product,
               lot_number, quantity
        FROM src_sample_activity
        WHERE npi IN (SELECT npi FROM cohort) AND {day('sample_date')} {w}
        ORDER BY sample_date, call_id
    """)
    # Email: delivered always equals created and bounce/complaint/drop/fail are never set,
    # so created/opened/clicked carry everything; the epoch 1970 sentinel means "never".
    con.execute(f"""
        CREATE TABLE out_email AS
        SELECT DISTINCT hcp_npi AS npi, campaign_id, campaign_name, template_name, email_subject,
               {day('created_date_time')} AS sent_date,
               CASE WHEN year(opened_date_time) > 1970 THEN {day('opened_date_time')} END AS opened_date,
               CASE WHEN year(clicked_date_time) > 1970 THEN {day('clicked_date_time')} END AS clicked_date
        FROM src_email_activity
        WHERE hcp_npi IN (SELECT npi FROM cohort) AND {day('created_date_time')} {w}
          AND coalesce(test, 0) = 0
        ORDER BY sent_date, npi, campaign_id
    """)
    con.execute(f"""
        CREATE TABLE out_speaker_events AS
        SELECT id AS event_id, {day('date')} AS event_date, name AS speaker_name, state AS speaker_state
        FROM src_speaker_activity WHERE {day('date')} {w}
        ORDER BY event_date, event_id
    """)
    con.execute("""
        CREATE TABLE out_speaker_attendance AS
        SELECT speaker_id AS event_id, lpad(CAST(npi AS VARCHAR), 10, '0') AS npi
        FROM src_speaker_hcp_activity
        WHERE speaker_id IN (SELECT event_id FROM out_speaker_events)
          AND lpad(CAST(npi AS VARCHAR), 10, '0') IN (SELECT npi FROM cohort)
        ORDER BY event_id, npi
    """)

    # ---- HCP dimension ---------------------------------------------------------------
    con.execute("""
        CREATE TABLE out_hcp AS
        WITH z AS (SELECT npi, any_value(imsid) AS imsid, any_value(profession_desc) AS profession,
                          any_value(bzs_ic_exclusion) AS bzs_ic_exclusion
                   FROM src_hcp_specialty_zip GROUP BY npi)
        SELECT h.npi, h.first_name, h.last_name, h.degree, h.specialty AS specialty_code,
               s.Specialty AS specialty, z.profession, h.address1, h.city, h.state, h.zip,
               h.neurexa_target, h.bzs_hcp_priority, h.ped_hcp_priority, h.can_contact, h.can_share,
               z.bzs_ic_exclusion, z.imsid
        FROM src_hcp_list h
        LEFT JOIN src_dim_hcpspecialty s ON s.Code = h.specialty
        LEFT JOIN z ON z.npi = h.npi
        WHERE h.npi IN (SELECT npi FROM cohort)
        ORDER BY h.npi
    """)

    # ---- National tables (whole window, rolled up) -----------------------------------
    con.execute(f"""
        CREATE TABLE out_paid_media_weekly AS
        WITH u AS (
            SELECT {day('date')} AS d, 'Paid search' AS source, 'Search' AS channel, brand_target, indication,
                   impressions, clicks_ad AS clicks, cost, NULL::BIGINT AS reach
            FROM src_paidsearch_activity
            UNION ALL
            SELECT {day('date')}, 'Paid social', 'Social', brand_target, indication,
                   impressions, clicks_link, cost, reach
            FROM src_paidsocial_activity
            UNION ALL
            SELECT {day('date')}, 'Digital media', channel, brand_target, indication,
                   exposure, clicks_ad, NULL::DOUBLE, NULL::BIGINT
            FROM src_digitalmedia_activity
        )
        SELECT date_trunc('week', d)::DATE AS week_start, source, channel, brand_target, indication,
               sum(impressions) AS impressions, sum(clicks) AS clicks,
               round(sum(cost), 2) AS cost, sum(reach) AS reach
        FROM u WHERE d {w}
        GROUP BY ALL ORDER BY week_start, source, channel, brand_target, indication
    """)
    con.execute(f"""
        CREATE TABLE out_website_daily AS
        SELECT {day('date')} AS date, visitors, sessions, pageviews, round(duration, 1) AS duration_seconds
        FROM src_website_activity WHERE {day('date')} {w} ORDER BY date
    """)
    # The source's weekly dates drift between Saturday, Sunday and Monday, so the column
    # is the reported week date, not a normalised week start.
    con.execute(f"""
        CREATE TABLE out_copay_weekly AS
        SELECT {day('week')} AS week, claims AS copay_claims
        FROM src_copay_activity WHERE {day('week')} {w} ORDER BY week
    """)
    con.execute(f"""
        CREATE TABLE out_marketing_cost_monthly AS
        SELECT strftime({day('month')}, '%Y-%m') AS month, brand_target, channel, round(cost, 2) AS cost
        FROM src_cost_activity WHERE {day('month')} {w} ORDER BY month, brand_target, channel
    """)


def build_plaintext(name: str, rel_path: str, content: str) -> str:
    """Match buildPlaintext() in generate-library-token-meta.cjs exactly."""
    return f"=== FILE: {name} ===\nPath: {rel_path}\n\n--- CONTENT ---\n{content}\n--- END CONTENT ---"


def anthropic_count_tokens(system: str) -> int:
    api_key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("ANTHROPIC_API_KEY not set (needed for --measure)")
    body = json.dumps(
        {"model": ANCHOR_MODEL, "system": system, "messages": [{"role": "user", "content": "."}]}
    ).encode("utf-8")
    req = urllib.request.Request(
        "https://api.anthropic.com/v1/messages/count_tokens",
        data=body,
        headers={"x-api-key": api_key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
    )
    with urllib.request.urlopen(req) as resp:
        return json.load(resp)["input_tokens"]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--source", type=Path, required=True, help="directory holding <table>/*.parquet")
    ap.add_argument("--cohort", type=int, default=DEFAULT_COHORT, help="HCPs in the cohort")
    ap.add_argument("--out", type=Path, default=LIB, help="where the CSVs and manifest go")
    ap.add_argument("--parquet-out", type=Path, help="also write each table as parquet here (Proclaim load)")
    ap.add_argument("--measure", action="store_true", help="count real Claude tokens per file and in total")
    args = ap.parse_args()

    con = duckdb.connect()
    con.execute("SET TimeZone = 'UTC'")
    build(con, args.source, args.cohort)

    args.out.mkdir(parents=True, exist_ok=True)
    manifest = []
    texts = []
    for tid, name, stem in TABLES:
        path = args.out / f"{stem}.csv"
        con.execute(f"COPY out_{stem} TO '{path}' (HEADER, DELIMITER ',')")
        if args.parquet_out:
            args.parquet_out.mkdir(parents=True, exist_ok=True)
            con.execute(f"COPY out_{stem} TO '{args.parquet_out / (stem + '.parquet')}' (FORMAT parquet)")
        manifest.append({"id": tid, "name": name, "path": f"{stem}.csv"})
        content = path.read_text(encoding="utf-8")
        texts.append((name, f"{stem}.csv", content))
        rows = con.execute(f"SELECT count(*) FROM out_{stem}").fetchone()[0]
        print(f"{stem:24} {rows:>7} rows  {len(content):>9} chars")

    groups = dict(con.execute("SELECT grp, count(*) FROM pool JOIN cohort USING (npi) GROUP BY grp").fetchall())
    guide = DATA_GUIDE.format(
        start=WINDOW_START, end=WINDOW_END, n=args.cohort,
        engaged=groups.get("engaged", 0), control=groups.get("control", 0),
    )
    (args.out / "data_guide.md").write_text(guide, encoding="utf-8")
    manifest.insert(0, {"id": "data-guide", "name": "Data guide", "path": "data_guide.md"})
    texts.insert(0, ("Data guide", "data_guide.md", guide))
    (args.out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    print("cohort:", groups, "fingerprint:", hashlib.sha256(
        ",".join(r[0] for r in con.execute("SELECT npi FROM cohort ORDER BY npi").fetchall()).encode()
    ).hexdigest()[:16])

    if args.measure:
        total = 0
        for name, rel, content in texts:
            n = anthropic_count_tokens(build_plaintext(name, rel, content))
            total += n
            print(f"  {rel:28} {n:>8} tokens ({ANCHOR_MODEL})")
        print(f"  {'TOTAL':28} {total:>8} tokens")
    return 0


if __name__ == "__main__":
    sys.exit(main())
