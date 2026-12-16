#!/usr/bin/env python3
"""Coastal Bend Care Plan: Q3 2026 paid PMPM by LOB, reconciled to finance.

Run:  python3 run.py
Reads data/claims.csv and data/eligibility.csv (git-ignored, member-level).
Writes aggregates only: pmpm_by_lob.csv, recon_summary.csv and, when
data/providers.csv is present, pmpm_by_group.csv.
Exits 1 if paid is outside tolerance of the finance control total.
"""
import csv
import os
import sys
from collections import defaultdict
from datetime import date

Q_START, Q_END = date(2026, 7, 1), date(2026, 9, 30)
MONTH_STARTS = [date(2026, 7, 1), date(2026, 8, 1), date(2026, 9, 1)]
CONTROL_TOTAL = float(os.environ.get("CONTROL_TOTAL", "42312.37"))  # Daniel Osei, finance close
TOLERANCE = 0.005                                                    # 0.5%, agreed at kickoff
DATA = os.environ.get("DATA_DIR", "data")


def d(s):
    return date.fromisoformat(s) if s else None


def read(name):
    with open(os.path.join(DATA, name), newline="") as f:
        return list(csv.DictReader(f))


def write(name, header, rows):
    with open(name, "w", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(header)
        w.writerows(rows)


def main():
    claims, elig = read("claims.csv"), read("eligibility.csv")
    n_raw, raw_paid = len(claims), sum(float(r["net_paid"]) for r in claims)

    # 1. Exact duplicate rows: keep one.
    seen, dedup = set(), []
    for r in claims:
        key = tuple(r.values())
        if key not in seen:
            seen.add(key)
            dedup.append(r)

    # 2. Versions: same claim_id across versions; only the latest received_date counts.
    latest = {}
    for r in dedup:
        latest[r["claim_id"]] = max(latest.get(r["claim_id"], ""), r["received_date"])
    current = [r for r in dedup if r["received_date"] == latest[r["claim_id"]]]

    # 3. Voids: a claim whose latest version is frequency 8 contributes zero.
    live = [r for r in current if r["claim_frequency"] != "8"]

    # 4. Period: Q3 by service_date (assumption, Daniel to confirm).
    in_q = [r for r in live if Q_START <= d(r["service_date"]) <= Q_END]

    # 5. LOB from eligibility on the service date; blank term_date = still active.
    spans = defaultdict(list)
    for e in elig:
        spans[e["member_id"]].append((d(e["eff_date"]), d(e["term_date"]) or date.max, e["lob"]))

    paid, n_claims = defaultdict(float), defaultdict(int)
    oos_n = oos_paid = mismatch_n = 0
    for r in in_q:
        sd, amt = d(r["service_date"]), float(r["net_paid"])
        hit = [lob for a, b, lob in spans[r["member_id"]] if a <= sd <= b]
        if hit:
            lob = hit[0]
        else:  # outside every span: suspect. Kept (finance counts it) but flagged.
            oos_n, oos_paid = oos_n + 1, oos_paid + amt
            lob = spans[r["member_id"]][0][2] if spans[r["member_id"]] else r["lob"]
        if lob != r["lob"]:
            mismatch_n += 1
        paid[lob] += amt
        n_claims[lob] += 1

    # 6. Member-months: enrolled on the 1st of the month, LOB of that span.
    mm = defaultdict(int)
    member_mm = defaultdict(int)
    for m, ss in spans.items():
        for first in MONTH_STARTS:
            for a, b, lob in ss:
                if a <= first <= b:
                    mm[lob] += 1
                    member_mm[m] += 1
                    break

    lobs = sorted(set(paid) | set(mm))
    rows = [[l, mm[l], f"{paid[l]:.2f}", f"{paid[l] / mm[l]:.2f}" if mm[l] else ""] for l in lobs]
    tot_paid, tot_mm = sum(paid.values()), sum(mm.values())
    rows.append(["TOTAL", tot_mm, f"{tot_paid:.2f}", f"{tot_paid / tot_mm:.2f}"])
    write("pmpm_by_lob.csv", ["lob", "member_months", "paid", "pmpm"], rows)

    # Stretch: PMPM by provider group. Paid goes to the rendering NPI's group on the
    # service date (latest eff_from wins on overlap). Each member's member-months go
    # to the group that was paid most for them in Q3; members with no claims are UNATTRIBUTED.
    if os.path.exists(os.path.join(DATA, "providers.csv")):
        roster = defaultdict(list)
        for p in read("providers.csv"):
            roster[p["rendering_npi"]].append((d(p["eff_from"]), d(p["eff_to"]) or date.max, p["group_id"]))
        g_paid, by_member = defaultdict(float), defaultdict(lambda: defaultdict(float))
        for r in in_q:
            sd = d(r["service_date"])
            hit = sorted((a, g) for a, b, g in roster[r["rendering_npi"]] if a <= sd <= b)
            g = hit[-1][1] if hit else "UNMAPPED"
            g_paid[g] += float(r["net_paid"])
            by_member[r["member_id"]][g] += float(r["net_paid"])
        g_mm = defaultdict(int)
        for m, n in member_mm.items():
            g = max(sorted(by_member[m]), key=by_member[m].get) if by_member.get(m) else "UNATTRIBUTED"
            g_mm[g] += n
        write("pmpm_by_group.csv", ["group_id", "member_months", "paid", "pmpm"],
              [[g, g_mm[g], f"{g_paid[g]:.2f}", f"{g_paid[g] / g_mm[g]:.2f}" if g_mm[g] else ""]
               for g in sorted(set(g_paid) | set(g_mm))])

    # Reconciliation bridge (aggregates only) and the go/no-go check.
    var = round(tot_paid - CONTROL_TOTAL, 2) + 0.0
    pct = var / CONTROL_TOTAL
    ok = abs(pct) <= TOLERANCE
    summary = [
        ["raw_rows", n_raw, f"{raw_paid:.2f}"],
        ["exact_duplicate_rows_removed", n_raw - len(dedup), f"{raw_paid - sum(float(r['net_paid']) for r in dedup):.2f}"],
        ["superseded_version_rows_removed", len(dedup) - len(current), ""],
        ["void_rows_removed_claim_nets_to_zero", len(current) - len(live), ""],
        ["rows_outside_q3_service_date_removed", len(live) - len(in_q), ""],
        ["rows_in_table", len(in_q), f"{tot_paid:.2f}"],
        ["flag_outside_eligibility_span_included", oos_n, f"{oos_paid:.2f}"],
        ["flag_claim_lob_differs_from_eligibility", mismatch_n, ""],
        ["finance_control_total", "", f"{CONTROL_TOTAL:.2f}"],
        ["variance", f"{pct:+.4%}", f"{var:+.2f}"],
        ["result", "PASS" if ok else "FAIL", ""],
    ]
    write("recon_summary.csv", ["step", "count", "amount"], summary)

    for s in summary:
        print(f"{s[0]:<42}{str(s[1]):>10}{s[2]:>14}")
    print()
    for r in rows:
        print(f"{r[0]:<6} member_months={r[1]:<4} paid={r[2]:>10} pmpm={r[3]:>8}")
    if not ok:
        sys.exit(f"\nRECONCILIATION FAILED: paid {tot_paid:,.2f} vs control {CONTROL_TOTAL:,.2f} "
                 f"({pct:+.2%}, tolerance ±{TOLERANCE:.1%}). Do not publish.")
    print(f"\nRECONCILIATION PASSED: paid {tot_paid:,.2f} vs control {CONTROL_TOTAL:,.2f} ({pct:+.2%}).")


if __name__ == "__main__":
    main()
