"""
reports.py  -  Pure-pandas summary calculations (no Streamlit).

Implements:
- 6A: Active/running definition = (Total Good > 0) | (Total Rejections > 0) | (Total Runtime (Hrs) > 0)
- 7A: Zero-activity blank-MC planning rows excluded from MC/Line/Size KPIs, optional in Job Order Analysis
- 4A: Mixed Machine postmortem breakdown helper
- 5A: Full 61-machine Plant Matrix against MACHINE_MASTER (Active / Scrap Only / Idle)
- 8A: Export orders grouped by (Order Name, Acc Code); Domestic/blank-Acc grouped by normalized (Item Name, Color)
- 2C-Smart: Per-floor machine reconciliation (resolves aliases, drops 0-prod mold moves, detects demand absorption, sums true parallel splits)
- 1A: Cross-floor sync (sums split FF+GF allocations; drops dead 0-prod floor transfers with audit note)
- 3A: Rounded whole-piece demands/produced/due, negative due clamped to 0, accurate Done-on-<last producing date> status
- M1: Master All-Job-Orders builder (Tab 1 All Order Items + Tab 2 Order Rollup)
"""
import re
import numpy as np
import pandas as pd

from config import EXCEL_SIZES, MACHINE_MASTER

_NON_EXPORT_RE = re.compile(
    r"\b(domestic|corporate|pet\s*pc|c\.?s\.?|tel|hip|regular|reguler)\b",
    re.IGNORECASE,
)


def running(df):
    """6A: Active row if it has good output, rejections, or runtime."""
    if df is None or df.empty:
        return df
    return df[
        (df["Total Good"] > 0)
        | (df["Total Rejections"] > 0)
        | (df["Total Runtime (Hrs)"] > 0)
    ]


def machine_eligible(df):
    """7A: Excludes zero-activity blank-MC planning rows from machine/line/size tables."""
    if df is None or df.empty:
        return df
    if "Is Blank MC" not in df.columns:
        return df
    is_dead_blank = (
        df["Is Blank MC"].fillna(False)
        & (df["Total Good"] <= 0)
        & (df["Total Rejections"] <= 0)
        & (df["Total Runtime (Hrs)"] <= 0)
    )
    return df[~is_dead_blank]


def _pct(num, den):
    return (num / den * 100.0) if den and den > 0 else 0.0


def _norm_text(s):
    if s is None or (not isinstance(s, str) and pd.isna(s)):
        return ""
    t = str(s).replace("\xa0", " ").lower().strip()
    t = re.sub(r"[\s\-_]+", " ", t)
    return t.strip()


def _is_export_acc(order_name, acc_code):
    acc = str(acc_code).strip()
    if acc in ("", "-", "nan", "None", "0"):
        return False
    if _NON_EXPORT_RE.search(str(order_name)):
        return False
    return True


def _item_group_key(order_name, acc_code, item_name, color):
    """8A: Export orders with valid Acc Code group by (Order, Acc); Domestic/blank-Acc fall back to normalized (Item, Color)."""
    if _is_export_acc(order_name, acc_code):
        return ("ACC", str(order_name).strip(), str(acc_code).strip())
    return ("ITEM", str(order_name).strip(), _norm_text(item_name), _norm_text(color))


def _latest_sorted(grp):
    return grp.sort_values(["DateObj", "Floor", "Src Row"], kind="stable")


# ---------------------------------------------------------------------------
# Machine / Line / Size summaries & Plant Matrix (5A) & Mixed Postmortem (4A)
# ---------------------------------------------------------------------------
def consolidate_daily_machines(df_day):
    """One row per Floor+Machine for the day, with runtime-weighted CT and cavity."""
    df_day = machine_eligible(df_day)
    if df_day.empty:
        return pd.DataFrame()
    records = []
    for (floor_val, mc), group in df_day.groupby(["Floor", "Machine"]):
        orders = group["Order Name"].unique()
        items = group["Item Name"].unique()
        mc_rt = group["Total Runtime (Hrs)"].sum()
        if mc_rt > 0:
            w_ct = (group["CT"] * group["Total Runtime (Hrs)"]).sum() / mc_rt
            w_cav = (group["Cavity"] * group["Total Runtime (Hrs)"]).sum() / mc_rt
        else:
            w_ct, w_cav = group["CT"].mean(), group["Cavity"].mean()
        tot_good = group["Total Good"].sum()
        cap_pcs = group["Weighted Cap Pcs"].sum()
        cap_ton = group["Weighted Cap Ton"].sum()
        prod_ton = group["Total Prod Ton"].sum()
        records.append({
            "Floor": floor_val,
            "Line Group": group["Line Group"].iloc[0],
            "Machine": mc,
            "MC Size": group["MC Size"].iloc[0],
            "Customer": group["Customer"].iloc[0] if group["Customer"].nunique() == 1 else "Mixed",
            "Order Name": orders[0] if len(orders) == 1 else "Mixed",
            "Item Name": items[0] if len(items) == 1 else "Mixed",
            "Is Mixed": len(group) > 1,
            "Entry Count": len(group),
            "Cavity": round(w_cav, 2),
            "CT": round(w_ct, 2),
            "Shift A Good": round(group["Shift A Good"].sum(), 2),
            "Shift B Good": round(group["Shift B Good"].sum(), 2),
            "Total Good": round(tot_good, 2),
            "Total Rejections": round(group["Total Rejections"].sum(), 2),
            "Shift A Runtime": round(group["Shift A Runtime"].sum(), 2),
            "Shift B Runtime": round(group["Shift B Runtime"].sum(), 2),
            "Total Runtime (Hrs)": round(mc_rt, 2),
            "Weighted Cap Pcs": round(cap_pcs, 2),
            "Weighted Cap Ton": round(cap_ton, 2),
            "Total Prod Ton": round(prod_ton, 2),
            "Ach Pcs %": f"{_pct(tot_good, cap_pcs):.2f}%",
            "Ach Ton %": f"{_pct(prod_ton, cap_ton):.2f}%",
        })
    return pd.DataFrame(records).sort_values(["Floor", "Machine"], kind="stable").reset_index(drop=True)


def build_mixed_breakdown(df_day_raw, selected_floor_mc=None):
    """4A: Detailed run-by-run postmortem for mixed machines on the selected date."""
    df_day = machine_eligible(df_day_raw)
    if df_day.empty:
        return pd.DataFrame()
    counts = df_day.groupby(["Floor", "Machine"]).size()
    mixed_pairs = set(counts[counts > 1].index)
    if not mixed_pairs:
        return pd.DataFrame()

    mask = df_day.apply(lambda r: (r["Floor"], r["Machine"]) in mixed_pairs, axis=1)
    sub = df_day[mask].copy()
    if selected_floor_mc and selected_floor_mc != "ALL":
        fl, mc = selected_floor_mc.split(" | ", 1)
        sub = sub[(sub["Floor"] == fl) & (sub["Machine"] == mc)].copy()
    if sub.empty:
        return pd.DataFrame()

    sub = sub.sort_values(["Floor", "Machine", "Src Row"], kind="stable")
    return pd.DataFrame({
        "Floor": sub["Floor"],
        "Machine": sub["Machine"],
        "Order Name": sub["Order Name"],
        "Acc Code": sub["Acc Code"],
        "Item Name": sub["Item Name"],
        "Color": sub["Color"],
        "Cavity": sub["Cavity"].round(2),
        "CT": sub["CT"].round(2),
        "Shift A Good": sub["Shift A Good"].round(2),
        "Shift B Good": sub["Shift B Good"].round(2),
        "Total Good": sub["Total Good"].round(2),
        "Rejections": sub["Total Rejections"].round(2),
        "Runtime (Hrs)": sub["Total Runtime (Hrs)"].round(2),
        "Cap (Pcs)": sub["Weighted Cap Pcs"].round(2),
        "Prod (Ton)": sub["Total Prod Ton"].round(2),
    }).reset_index(drop=True)


def build_plant_matrix(df_day_all, floor_choice="ALL FLOORS"):
    """5A: Full 61-machine Plant Matrix (25 FF + 36 GF) showing Active / Scrap Only / Idle status."""
    masters = [
        m for m in MACHINE_MASTER
        if floor_choice == "ALL FLOORS" or m["floor"] == floor_choice
    ]
    act = running(machine_eligible(df_day_all)) if df_day_all is not None and not df_day_all.empty else pd.DataFrame()

    by_mc = {}
    if not act.empty:
        cons = consolidate_daily_machines(act)
        for _, r in cons.iterrows():
            by_mc[(r["Floor"], r["Machine"])] = r

    rows = []
    seen = set()
    for m in masters:
        key = (m["floor"], m["position"])
        seen.add(key)
        sz = next((s for s in sorted(EXCEL_SIZES, key=len, reverse=True) if s in m["position"].upper()), "Other")
        if key in by_mc:
            r = by_mc[key]
            status = "🟢 Active" if r["Total Good"] > 0 else "🟡 Scrap Only"
            rows.append({
                "Floor": m["floor"],
                "Line Group": r["Line Group"],
                "Machine": m["position"],
                "MC Size": sz,
                "Status": status,
                "Order Name": r["Order Name"],
                "Item Name": r["Item Name"],
                "Total Good": r["Total Good"],
                "Rejections": r["Total Rejections"],
                "Runtime (Hrs)": r["Total Runtime (Hrs)"],
                "Prod (Ton)": r["Total Prod Ton"],
                "Ach Pcs %": r["Ach Pcs %"],
            })
        else:
            prefix = m["position"][:1].upper()
            lg = f"{m['floor']} Line {'A-B' if prefix in ('A','B') else 'C-D' if prefix in ('C','D') else 'E-F' if prefix in ('E','F') else 'Other'}"
            rows.append({
                "Floor": m["floor"],
                "Line Group": lg,
                "Machine": m["position"],
                "MC Size": sz,
                "Status": "⚪ Idle",
                "Order Name": "-",
                "Item Name": "-",
                "Total Good": 0.0,
                "Rejections": 0.0,
                "Runtime (Hrs)": 0.0,
                "Prod (Ton)": 0.0,
                "Ach Pcs %": "0.00%",
            })

    for key, r in by_mc.items():
        if key not in seen:
            rows.append({
                "Floor": r["Floor"],
                "Line Group": r["Line Group"],
                "Machine": f"{r['Machine']} (Unregistered)",
                "MC Size": r["MC Size"],
                "Status": "🟢 Active" if r["Total Good"] > 0 else "🟡 Scrap Only",
                "Order Name": r["Order Name"],
                "Item Name": r["Item Name"],
                "Total Good": r["Total Good"],
                "Rejections": r["Total Rejections"],
                "Runtime (Hrs)": r["Total Runtime (Hrs)"],
                "Prod (Ton)": r["Total Prod Ton"],
                "Ach Pcs %": r["Ach Pcs %"],
            })

    df_mat = pd.DataFrame(rows)
    active_cnt = int(df_mat["Status"].str.contains("Active|Scrap").sum()) if not df_mat.empty else 0
    return df_mat, active_cnt, len(masters)


def _line_rows(df_subset, mtd):
    df_subset = machine_eligible(df_subset)
    if df_subset.empty:
        return pd.DataFrame()
    records = []
    for lg, grp in df_subset.groupby("Line Group"):
        act = running(grp)
        if act.empty:
            continue
        mc_qty = act.groupby("Date")["Machine"].nunique().sum() if mtd else act["Machine"].nunique()
        cap_pcs, prod_pcs = act["Weighted Cap Pcs"].sum(), act["Total Good"].sum()
        cap_ton, prod_ton = act["Weighted Cap Ton"].sum(), act["Total Prod Ton"].sum()
        records.append({
            "Line Group": lg,
            "Running MC Qty": int(mc_qty),
            "Runtime (Hrs)": round(act["Total Runtime (Hrs)"].sum(), 2),
            "Cap (Pcs)": round(cap_pcs, 2),
            "Prod (Pcs)": round(prod_pcs, 2),
            "Pcs Ach %": f"{_pct(prod_pcs, cap_pcs):.2f}%",
            "Cap (Ton)": round(cap_ton, 2),
            "Prod (Ton)": round(prod_ton, 2),
            "Ton Ach %": f"{_pct(prod_ton, cap_ton):.2f}%",
        })
    return pd.DataFrame(records)


def compute_line_summary(df_subset):
    return _line_rows(df_subset, mtd=False)


def compute_line_summary_mtd(df_subset):
    return _line_rows(df_subset, mtd=True)


def compute_size_summary(df_subset, mode="daily"):
    df_subset = machine_eligible(df_subset)
    records = []
    sizes = list(EXCEL_SIZES)
    other_active = running(df_subset[~df_subset["MC Size"].isin(EXCEL_SIZES)]) if not df_subset.empty else pd.DataFrame()
    if not other_active.empty:
        sizes.append("Other")

    for sz in sizes:
        grp = (
            df_subset[df_subset["MC Size"] == sz]
            if sz != "Other"
            else df_subset[~df_subset["MC Size"].isin(EXCEL_SIZES)]
        ) if not df_subset.empty else pd.DataFrame()
        act = running(grp)
        if act.empty:
            records.append({
                "MC Size": sz, "MC QTY": 0, "CT Average": 0.0, "Run Hour Average": 0.0,
                "Total Cap (Pcs)": 0.0, "Total Prod (Pcs)": 0.0, "% OF Ach Pcs": "0.00%",
                "Cap (Ton)": 0.0, "Prod (Ton)": 0.0, "% OF Ach Ton": "0.00%",
            })
            continue
        rt = act["Total Runtime (Hrs)"].sum()
        mc_qty = act.groupby("Date")["Machine"].nunique().sum() if mode == "as_of" else act["Machine"].nunique()
        avg_ct = (act["CT"] * act["Total Runtime (Hrs)"]).sum() / rt if rt > 0 else act["CT"].mean()
        cap_pcs, prod_pcs = act["Weighted Cap Pcs"].sum(), act["Total Good"].sum()
        cap_ton, prod_ton = act["Weighted Cap Ton"].sum(), act["Total Prod Ton"].sum()
        records.append({
            "MC Size": sz,
            "MC QTY": int(mc_qty),
            "CT Average": round(avg_ct, 2),
            "Run Hour Average": round(rt / mc_qty if mc_qty > 0 else 0.0, 2),
            "Total Cap (Pcs)": round(cap_pcs, 2),
            "Total Prod (Pcs)": round(prod_pcs, 2),
            "% OF Ach Pcs": f"{_pct(prod_pcs, cap_pcs):.2f}%",
            "Cap (Ton)": round(cap_ton, 2),
            "Prod (Ton)": round(prod_ton, 2),
            "% OF Ach Ton": f"{_pct(prod_ton, cap_ton):.2f}%",
        })
    return pd.DataFrame(records)


# ---------------------------------------------------------------------------
# Sub Total / Grand Total rows
# ---------------------------------------------------------------------------
_PCT_PAIRS = [
    ("% OF Ach Pcs", "Total Prod (Pcs)", "Total Cap (Pcs)"),
    ("% OF Ach Ton", "Prod (Ton)", "Cap (Ton)"),
    ("Pcs Ach %", "Prod (Pcs)", "Cap (Pcs)"),
    ("Ton Ach %", "Prod (Ton)", "Cap (Ton)"),
    ("Ach Pcs %", "Total Good", "Weighted Cap Pcs"),
    ("Ach Ton %", "Total Prod Ton", "Weighted Cap Ton"),
    ("Daily Util (Pcs %)", "Daily Prod (Pcs)", "Daily Cap (Pcs)"),
    ("Daily Util (Ton %)", "Daily Prod (Ton)", "Daily Cap (Ton)"),
    ("Last Day Util %", "Last Day Output (Pcs)", "Last Day Cap (Pcs)"),
    ("As of %", "As of Production", "Order Qty"),
    ("Fulfillment %", "Total Produced (Pcs)", "Demand Qty"),
]


def _num(df, c):
    return pd.to_numeric(df[c], errors="coerce")


def add_total_row(df, label_col, sum_cols, avg_cols, weight_col=None, label_text="Sub Total"):
    if df.empty:
        return df
    tot = {}
    for c in df.columns:
        if c == label_col:
            tot[c] = label_text
        elif c in sum_cols:
            v = _num(df, c).sum()
            tot[c] = round(v, 2) if isinstance(v, (float, np.floating)) else v
        elif c in avg_cols:
            vals = _num(df, c)
            m = vals > 0
            if weight_col and weight_col in df.columns:
                w = _num(df, weight_col).where(m, 0)
                tot[c] = round((vals.where(m, 0) * w).sum() / w.sum(), 2) if w.sum() > 0 else (round(vals[m].mean(), 2) if m.any() else 0.0)
            else:
                tot[c] = round(vals[m].mean(), 2) if m.any() else 0.0
        else:
            tot[c] = "-"
    for pc, num_c, den_c in _PCT_PAIRS:
        if pc in df.columns and num_c in df.columns and den_c in df.columns:
            tot[pc] = f"{_pct(_num(df, num_c).sum(), _num(df, den_c).sum()):.2f
