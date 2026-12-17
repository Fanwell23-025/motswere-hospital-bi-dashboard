# MRH BI prototype: wireframes (v4, full report)

Low-fidelity, greyscale wireframes for the Motswere Referral Hospital (MRH) management dashboard: a Home page, three pages for each user group, a KPI guide, a hidden Ward profile drill-through page and a hidden ward tooltip page. They show layout only, no real data. The layout grid is the one the report is built on.

All figures in the report are simulated MRH data. The only data statement is the footer on every page: *"Simulated MRH data for this prototype. Connect MRH systems for live figures."*

**Authorship note:** v1 to v4 of these wireframes were drafted with AI assistance (Claude Code) on 28 November 2026, from the student's review briefs. Record this in the AI use log.

## Design rules (every page)

- Each page answers one question, shown under its title. At most 5 content blocks per page (the card row counts as one block); navigation, slicers and the footer are not counted.
- Same layout everywhere: row 1 title + question and the Year, Quarter, Ward dropdowns (synced across pages, wide enough to show "All"); a navigator strip (Home, the three areas, KPI guide, the current area's three pages, Reset filters); row 2 cards; rows 3-4 charts; footer.
- Text at least 12 pt, card values at least 28 pt, nothing cut off, no scrollbars inside visuals.
- Short titles only; each KPI is explained in one sentence in the visual's info tooltip.
- Accessibility: title and alt text on every visual, tab order follows reading order (left to right, top to bottom), meaning never carried by colour alone (labels, ▲ / ▼ arrows, ⚠ / ✓ icons, line styles, marker shapes), colour-blind-safe palette (blue for good / neutral, orange-red for warnings, grey).
- Targets only where sourced (table 'KPI Targets'); everything else reads "Set by MRH".

## Files

| File | Page | Question |
|---|---|---|
| `p00_home.svg` | Home | Choose an area to see how the hospital is doing. |
| `e1_overview.svg` | E1 Overview | Is MRH coping, and where must I act? |
| `e2_capacity_flow.svg` | E2 Capacity and flow | Do we have the beds for the patients coming in? |
| `e3_quality_outcomes.svg` | E3 Quality and outcomes | Are patients getting safe, timely care? |
| `o1_staffing.svg` | O1 Staffing | Which wards and shifts are short of nurses? |
| `o2_workload_overtime.svg` | O2 Workload and overtime | Where is overtime building up, and why? |
| `o3_planning.svg` | O3 Planning | What happens if we add staff, and when are we busiest? |
| `c1_ae_waiting.svg` | C1 A&E waiting | Who waits longest? |
| `c2_wait_drivers.svg` | C2 Wait drivers | What drives long waits? |
| `c3_data_quality.svg` | C3 Data quality | Can we trust these numbers? |
| `p90_kpi_guide.svg` | KPI guide | What does each number mean, and what is its target? |
| `p91_ward_profile_drillthrough.svg` | Ward profile | How is this ward doing? |
| `p92_ward_tooltip.svg` | Ward tooltip | - |
| `navigation.svg` | How the pages link | - |

## Home

Question: *Choose an area to see how the hospital is doing.*

| Block | Shows |
|---|---|
| Tiles | Executive, Operations, Clinical: each with a one-line purpose and buttons to its three pages |
| KPI guide button | Opens the KPI guide |

## E1 Overview (Executive)

Question: *Is MRH coping, and where must I act?* SE 1 duty: (a) resources, (b) quality, (c) enough staff, (d) act on quality reports.

| Block | Shows |
|---|---|
| Cards | Bed occupancy (Alert 85% · ▲ 0.2 pts); Median wait (min) (Set by MRH · ▼ 1.3 min); Seen within target (SATS colours · ▲ 0.4 pts); Stay over 6 hours (Set by MRH · ▲ 0.3 pts); Length of stay (days) (Set by MRH · ▼ 0.1 days); Shifts over ratio (Target 0% · ▲ 1.2 pts) |
| Needs action | Three dynamic lines with ⚠ / ✓: wards over capacity (highest first); % of ward-shifts over the nurse ratio and the worst ward; worst triage category. |
| Bed occupancy by ward | Bars with value labels; labelled 100% capacity and 85% alert-threshold lines. Hover: ward trend tooltip. Right-click: Ward profile. |
| Admissions vs discharges by month | Admissions solid, discharges dashed; continuous month axis. |

## E2 Capacity and flow (Executive)

Question: *Do we have the beds for the patients coming in?* SE 1 duty: (a) manage beds and patient flow.

| Block | Shows |
|---|---|
| Cards | Bed occupancy (Alert 85% · ▲ 0.2 pts); Daily census (▲ 3 vs last month); Ward-days over capacity (Set by MRH · ▲ 4); Net flow (▼ 12 vs last month); Admitted from A&E (Set by MRH · ▲ 0.5 pts) |
| Bed occupancy by ward, last 12 months (heatmap) | Matrix: inpatient wards as rows, month-year as columns, value in every cell; background blue below 85%, light 85-100%, orange above 100%, plus ⚠ above 100%. |
| Ward-days over capacity by ward | Inpatient wards only; bars with value labels. |
| Net flow by month | Admissions minus discharges; above 0 = beds filling up. Value labels. |
| Weekly admissions and 13-week forecast | Complete weeks only; Analytics-pane forecast, length 13, seasonality 52 (or auto). |

## E3 Quality and outcomes (Executive)

Question: *Are patients getting safe, timely care?* SE 1 duty: (b) monitor quality of clinical services, (d) act on quality reports.

| Block | Shows |
|---|---|
| Cards | Seen within target (SATS colours · ▲ 0.4 pts); Stay over 6 hours (Set by MRH · ▲ 0.3 pts); Left without being seen (Set by MRH · ▼ 0.2 pts); Readmission (30 d) (Set by MRH · ▼ 0.2 pts); Mortality (Set by MRH · ▼ 0.1 pts) |
| Timeliness by month | Seen within target (solid) and stay over 6 hours (dashed). |
| Outcomes by month | Readmission within 30 days (solid, first month left out: incomplete 30-day look-back) and mortality (dashed). |
| How encounters ended | Share of encounters by disposition (discharged, admitted, referred, left without being seen, died), A&E vs inpatient, value labels. |

## O1 Staffing (Operations)

Question: *Which wards and shifts are short of nurses?*

| Block | Shows |
|---|---|
| Cards | Patients per nurse (1:30 general, 1:3 ICU); Shifts over ratio (Target 0% · ▲ 1.2 pts); Nurses needed per shift (Set by MRH · ▲ 0.3); Nurses short per shift (Set by MRH · ▲ 0.2) |
| Patients per nurse by ward and shift | Matrix; each cell shows the value and ⚠ when above 1:30 (general) or 1:3 (ICU). |
| Shifts over ratio by ward | Bars with value labels. |
| Nurses needed vs on duty by ward | Average per shift; needed = patients covered ÷ ratio, rounded up. |
| Nurses short by ward | Average nurses short per shift, value labels. |

## O2 Workload and overtime (Operations)

Question: *Where is overtime building up, and why?*

| Block | Shows |
|---|---|
| Cards | Overtime hours (Set by MRH · ▲ 40); Overtime per shift (h) (Set by MRH · ▲ 0.1); Doctors per shift (► 0.0 vs last month); Bed occupancy (Alert 85% · ▲ 0.2 pts) |
| Overtime by ward | Bars with value labels. |
| Overtime by shift | Columns with value labels. |
| Overtime by month | Line with markers. |
| Bed occupancy vs overtime | Scatter, one point per ward-month: do crowded wards drive overtime? |

## O3 Planning (Operations)

Question: *What happens if we add staff, and when are we busiest?*

| Block | Shows |
|---|---|
| Cards | Extra nurses (slider) (0 to 5 per shift); Patients per nurse now (1:30 general, 1:3 ICU); With extra nurses (What-if); Shifts over ratio now (Target 0%); With extra nurses (What-if) |
| A&E arrivals by day and hour | Heatmap matrix: average arrivals per hour, numbers shown in every cell (shading is extra). |
| Daily A&E arrivals with forecast | Line of daily arrivals; Analytics-pane forecast, 90 days, seasonality 7. |

## C1 A&E waiting (Clinical)

Question: *Who waits longest?*

| Block | Shows |
|---|---|
| Cards | Median wait (min) (Set by MRH · ▼ 1.3 min); Seen within target (SATS colours · ▲ 0.4 pts); Stay over 6 hours (Set by MRH · ▲ 0.3 pts); Left without being seen (Set by MRH · ▼ 0.2 pts); A&E attendances (▲ 120 vs last month) |
| Seen within target by triage colour and hour | Heatmap matrix: rows red/orange/yellow/green, columns start hour 0-23, % in every cell. |
| Median wait by triage colour | Bars with value labels. |
| Waits by band | Share of A&E patients by wait band: 0-10, 10-60, 60-240, 240+ min. |
| Seen within target by month | Line with markers. |

## C2 Wait drivers (Clinical)

Question: *What drives long waits?*

| Block | Shows |
|---|---|
| Cards | Median wait (min) (Set by MRH · ▼ 1.3 min); Stay over 6 hours (Set by MRH · ▲ 0.3 pts); Seen within target (SATS colours · ▲ 0.4 pts) |
| Median wait: what drives it | Decomposition tree: diagnosis group, triage colour, ward, day of week. |
| What makes a stay over 6 hours more likely | Key influencers on Stay over 6h (A&E). |
| Median wait by diagnosis group | Bars with value labels. |

## C3 Data quality (Clinical)

Question: *Can we trust these numbers?*

| Block | Shows |
|---|---|
| Cards | Last refresh (date and time); Issues logged (latest run); Rows affected (latest run); Rows loaded (latest run) |
| Rows affected by issue type | Latest pipeline run, MRH tables only (triage register, inpatient admissions, staff roster). Bars with value labels. |
| Rows in and out per load step | Table, latest run: step, rows in, rows out. |

## KPI guide

Question: *What does each number mean, and what is its target?*

| Block | Shows |
|---|---|
| Every KPI | Table: KPI, definition, target, direction, source. Page scrolls; the table does not. |

## Ward profile

Question: *How is this ward doing?*

| Block | Shows |
|---|---|
| Cards | Bed occupancy (Alert 85%); Patients per nurse (Reference level: 1:30 general, 1:3 critical); Length of stay (days) (Set by MRH); Mortality (Set by MRH) |
| Bed occupancy by month | Line with labelled 100% and 85% lines. |
| Patients per nurse by shift | Columns with value labels and ⚠ flag. |
| A&E median wait by triage colour | A&E only (waits are recorded in A&E); empty for inpatient wards. |
| Readmission and mortality by month | Lines, solid and dashed. |

## Ward tooltip

| Block | Shows |
|---|---|
| Tooltip | 320 x 240 report page tooltip: bed occupancy by month for the hovered ward, 100% line |

## Targets

Defined in the model table `'KPI Targets'` (KPI, Definition, Target, Direction, Source) and shown on the KPI guide page. Sourced figures, each labelled by what it is. **Alert threshold** — bed occupancy 85%, crisis risk 90%+ (Bagust, Place and Posnett, 1999, BMJ; a simulation, and the 85% rule is contested by Bain et al., 2010 and Proudlove, 2020), so it is not a target. **Targets** — triage times by SATS colour: red immediate, orange 10, yellow 60, green 240 min (SATS training manual, EMSSA, 2012); shifts over safe ratio 0%. **Reference levels, not targets** — nurse ratios 1:30 general and 1:3 critical care, with benchmarks of 1:10 and 1:1 used as comparison lines. All other KPIs: "Set by MRH".

## Model notes

- 'bi dim_disposition' values in the database: discharged, admitted, referred, left_without_being_seen, died, in_hospital, unknown. There is no "transferred"; the disposition mix shows "referred" instead.
- Data quality page uses only MRH tables in the logs: triage_register, ipms_admissions, staff_roster (dq_issue_log) and the load steps for dim_date, dim_department, fact_encounter, fact_daily_activity, fact_staffing (etl_run_log), latest run only.

## Version history

| Version | Date | Change |
|---|---|---|
| v1 | 2026-11-28 | First draft, before development. Approved. |
| v2 | 2026-11-28 | MRH-only after review: removed the NHS benchmark, England forecast, data-source and Kaggle elements; added quarter slicer, six KPI cards with target and month-on-month change, headline box, exceptions tables, 85% target line, MRH daily admissions forecast, page buttons and footer. Approved by the student. |
| v3 | 2026-11-28 | Executive simplified after review: one "Needs action" panel replaces the headline box and exceptions tables; one line under each card value; Shifts over safe nurse ratio replaces Patients per Nurse; slicers and page buttons in the title row; subtitles moved to info tooltips; admissions vs discharges full width. Simplicity rules apply to all pages. Approved by the student. |
| v4 | 2026-11-28 | Full report: Home, E1-E3, O1-O3, C1-C3, KPI guide, Ward profile drill-through, ward tooltip; shared grid, navigator strip with Reset filters, synced slicers, 12 pt minimum. Approved by the student. |
| v4.1 | 2026-11-28 | After batch 1 review: taller header with three 240 px slicers on the right; E2 occupancy heatmap (last 12 months) replaces the ward lines, weekly admissions with 13-week forecast, inpatient wards only on ward-days over capacity; Left without being seen card on E3 and C1. |
| v4.2 | 2026-11-28 | Batch 3: Ward profile shows length of stay instead of median wait (waits exist in A&E only); A&E wait chart on the profile labelled A&E only. |
