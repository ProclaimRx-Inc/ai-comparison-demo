# Neurexa commercial data: 2024-07-01 to 2025-06-30

All files cover one window, 2024-07-01 to 2025-06-30 inclusive, and one group of 170 HCPs
(prescribers). Every HCP-level file is limited to those HCPs, so the files join.
Dates are YYYY-MM-DD. NPIs are 10-character strings; keep leading zeros.
The data is synthetic: Neurexa, its brands, HCPs and patients are generated, not real.

The HCP group is a sample, not the whole market: 128 HCPs had Rx, rep calls and
email in the window, and 42 had Rx but no rep call and no email.

## HCP-level files (limited to the 170 HCPs)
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
- email: one row per email sent to an HCP. opened_date and clicked_date are empty:
  no open or click was recorded in this window.
- speaker_events: every speaker program in the window. speaker_attendance links an
  event (event_id) to the HCPs in the group who attended.

## National files (whole market, not limited to the HCP group)
- paid_media_weekly: paid search, paid social and other digital media rolled up by week
  (week_start is a Monday), channel, brand_target (DTC or HCP) and indication.
  Only Search and Social carry a cost here; the other channels' spend is in
  marketing_cost_monthly.
- marketing_cost_monthly: spend by month, brand_target and channel.
- website_daily: brand website traffic by day.
- copay_weekly: copay claims by week (week is a Sunday).
