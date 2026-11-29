"""
reports.py  -  Pure-pandas summary calculations (no Streamlit).

Consistent definitions used everywhere:
- 6A: a machine/row is "running/active" when Total Good > 0 OR Total Rejections > 0 OR Total Runtime > 0
- 5A: Plant Matrix shows all 61 registered machines (Active / Scrap Only / Idle)
- 4A: Mixed machine breakdown provides run-by-run postmortem for any machine with >1 entry on a day
- 8A: Export orders with valid Acc Code group by (Order Name, Acc Code); Domestic/blank Acc fall back to normalized (Item Name, Color)
- 2C-Smart: Same-floor multi-machine allocations ignore 0-prod sequential moves and handoffs/absorptions, summing genuine parallel splits
- 1A: Cross-floor (FF + GF) demand syncs active/producing floors while excluding dead 0-prod floor transfers
- 3A: Demand / Produced / Due rounded cleanly to whole pieces, negative due clamped to 0, Done date reflects last producing date
- M1: Master Job Order summary builds both All Order Items and Order Rollup tables from the exact same engine
"""
import re
import numpy as np
import pandas as pd

from config import EXCEL_SIZES, MACHINE_MASTER, get_size_from_position

_DOMESTIC_KEYS = ("domestic", "corporate", "pet pc", "c.s", "tel", "hip", "regular", "reguler")


def running(df):
    if df.empty:
        return df
    return df[(df["Total Good"] > 0) | (df["Total Rejections"] > 0) | (df["Total Runtime (Hrs)"] > 0)]


def _pct(num, den):
    return (num / den * 100.0) if den and den > 0 else 0.0


def _norm_text(s):
    if s is None or (not isinstance(s, str) and pd.isna(s)):
        return ""
    t = str(s).replace("\xa0", " ").strip().lower()
    t = re.sub(r"\s*-\s*", "-", t)
    t = re.sub(r"\s+", " ", t)
    return t


def _is_domestic_or_generic(order_name):
    ol = _norm_text(order_name)
    return any(k in ol for k in _DOMESTIC_KEYS)


def _item_group_key(order_name, acc_code, item_name, color):
    acc_s = str(acc_code).strip() if pd.notna(acc_code) else "-"
    if (not _is_domestic_or_generic(order_name)) and acc_s not in ("", "-", "nan", "None"):
        return f"ACC|{order_name}|{acc_s}"
    return f"ITEM|{order_name}|{_norm_text(item_name)}|{_norm_text(color)}"


def _attach_group_key(df):
    out = df.copy()
    out["_GrpKey"] = [
        _item_group_key(o, a, it, co)
        for o, a, it, co in zip(out["Order Name"], out["Acc Code"], out["Item Name"], out["Color"])
    ]
    return out


# ---------------------------------------------------------------------------
# Machine / Line / Size / Plant Matrix / Mixed Breakdown summaries
# ---------------------------------------------------------------------------
def consolidate_daily_machines(df_day):
    """One row per Floor+Machine for the day, with runtime-weighted CT and cavity."""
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
    return pd.DataFrame(records)


def build_mixed_machine_breakdown(df_day_raw, selected_mc_key=None):
    """4A: Run-by-run postmortem breakdown for mixed machines (>1 entry on the same Floor+Machine)."""
    if df_day_raw.empty:
        return pd.DataFrame()
    counts = df_day_raw.groupby(["Floor", "Machine"]).size()
    mixed_pairs = set(counts[counts > 1].index)
    if not mixed_pairs:
        return pd.DataFrame()

    mask = [(fl, mc) in mixed_pairs for fl, mc in zip(df_day_raw["Floor"], df_day_raw["Machine"])]
    sub = df_day_raw[mask].copy()
    if selected_mc_key and selected_mc_key != "ALL":
        fl_sel, mc_sel = selected_mc_key.split(" | ", 1)
        sub = sub[(sub["Floor"] == fl_sel) & (sub["Machine"] == mc_sel)].copy()

    sub = sub.sort_values(["Floor", "Machine", "Src Row"], kind="stable")
    out = pd.DataFrame({
        "Floor": sub["Floor"],
        "Machine": sub["Machine"],
        "Order Name": sub["Order Name"],
        "Acc Code": sub["Acc Code"],
        "Item Name": sub["Item Name"],
        "Color": sub["Color"],
        "CT": sub["CT"].round(2),
        "Cavity": sub["Cavity"].round(2),
        "Shift A Good": sub["Shift A Good"].round(2),
        "Shift B Good": sub["Shift B Good"].round(2),
        "Total Good": sub["Total Good"].round(2),
        "Total Rejections": sub["Total Rejections"].round(2),
        "Runtime (Hrs)": sub["Total Runtime (Hrs)"].round(2),
        "Daily Cap (Pcs)": sub["Weighted Cap Pcs"].round(2),
        "Daily Prod (Ton)": sub["Total Prod Ton"].round(2),
    })
    return out.reset_index(drop=True)


def build_plant_matrix(df_day_all, floor_choice="ALL FLOORS"):
    """5A: Complete 61-machine plant floor status matrix (Active / Scrap Only / Idle)."""
    day_active = running(df_day_all) if not df_day_all.empty else pd.DataFrame()
    cons = consolidate_daily_machines(day_active) if not day_active.empty else pd.DataFrame()
    by_key = {}
    if not cons.empty:
        for _, r in cons.iterrows():
            by_key[(r["Floor"], r["Machine"])] = r

    planned_by_key = {}
    if not df_day_all.empty:
        for (fl, mc), grp in df_day_all.groupby(["Floor", "Machine"]):
            ords = grp["Order Name"].dropna().unique()
            itms = grp["Item Name"].dropna().unique()
            planned_by_key[(fl, mc)] = (
                ords[0] if len(ords) == 1 else (f"{ords[0]} (+{len(ords)-1})" if len(ords) > 1 else "-"),
                itms[0] if len(itms) == 1 else ("Mixed" if len(itms) > 1 else "-"),
            )

    rows = []
    seen = set()
    for m in MACHINE_MASTER:
        fl = m["floor"]
        if floor_choice != "ALL FLOORS" and fl != floor_choice:
            continue
        pos = m["position"]
        sz = get_size_from_position(pos)
        key = (fl, pos)
        seen.add(key)
        if key in by_key:
            r = by_key[key]
            status = "🟢 Active" if r["Total Good"] > 0 else "🟠 Scrap Only"
            rows.append({
                "Floor": fl, "Machine": pos, "MC Size": sz, "Status": status,
                "Order Name": r["Order Name"], "Item Name": r["Item Name"],
                "Total Good": r["Total Good"], "Total Rejections": r["Total Rejections"],
                "Total Runtime (Hrs)": r["Total Runtime (Hrs)"], "Total Prod Ton": r["Total Prod Ton"],
                "Ach Pcs %": r["Ach Pcs %"],
            })
        else:
            p_ord, p_itm = planned_by_key.get(key, ("-", "-"))
            rows.append({
                "Floor": fl, "Machine": pos, "MC Size": sz, "Status": "⚪ Idle",
                "Order Name": p_ord, "Item Name": p_itm,
                "Total Good": 0.0, "Total Rejections": 0.0,
                "Total Runtime (Hrs)": 0.0, "Total Prod Ton": 0.0,
                "Ach Pcs %": "0.00%",
            })

    for key, r in by_key.items():
        if key not in seen:
            rows.append({
                "Floor": r["Floor"], "Machine": r["Machine"], "MC Size": r["MC Size"],
                "Status": "🟡 Unresolved Active",
                "Order Name": r["Order Name"], "Item Name": r["Item Name"],
                "Total Good": r["Total Good"], "Total Rejections": r["Total Rejections"],
                "Total Runtime (Hrs)": r["Total Runtime (Hrs)"], "Total Prod Ton": r["Total Prod Ton"],
                "Ach Pcs %": r["Ach Pcs %"],
            })
    return pd.DataFrame(rows)


def _line_rows(df_subset, mtd):
    if df_subset.empty:
        return pd.DataFrame()
    records = []
    for lg, grp in df_subset.groupby("Line Group"):
        act = running(grp)
        if mtd:
            mc_qty = act.groupby("Date")["Machine"].nunique().sum()
        else:
            mc_qty = act["Machine"].nunique()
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
    records = []
    sizes = list(EXCEL_SIZES)
    if not df_subset.empty:
        other_active = running(df_subset[~df_subset["MC Size"].isin(EXCEL_SIZES)])
        if not other_active.empty:
            sizes.append("Other")

    for sz in sizes:
        if df_subset.empty:
            act = df_subset
        else:
            grp = df_subset[df_subset["MC Size"] == sz] if sz != "Other" else df_subset[~df_subset["MC Size"].isin(EXCEL_SIZES)]
            act = running(grp)
        if act.empty:
            records.append({"MC Size": sz, "MC QTY": 0, "CT Average": 0.0, "Run Hour Average": 0.0,
                            "Total Cap (Pcs)": 0.0, "Total Prod (Pcs)": 0.0, "% OF Ach Pcs": "0.00%",
                            "Cap (Ton)": 0.0, "Prod (Ton)": 0.0, "% OF Ach Ton": "0.00%"})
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


def build_shift_daily(df_active):
    """9A: Daily Shift A vs Shift B summary table sorted chronologically."""
    if df_active.empty:
        return pd.DataFrame()
    g = (
        df_active.groupby(["DateObj", "Date"], as_index=False)[
            ["Shift A Good", "Shift B Good", "Shift A Rej", "Shift B Rej",
             "Shift A Runtime", "Shift B Runtime", "Shift A Prod Ton", "Shift B Prod Ton"]
        ]
        .sum()
        .sort_values("DateObj")
        .drop(columns=["DateObj"])
        .reset_index(drop=True)
    )
    for c in ["Shift A Runtime", "Shift B Runtime", "Shift A Prod Ton", "Shift B Prod Ton"]:
        g[c] = g[c].round(2)
    return g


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
            tot[pc] = f"{_pct(_num(df, num_c).sum(), _num(df, den_c).sum()):.2f}%"
    return pd.concat([df, pd.DataFrame([tot])], ignore_index=True)


def add_size_total_row(df):
    sums = ["MC QTY", "Total Cap (Pcs)", "Total Prod (Pcs)", "Cap (Ton)", "Prod (Ton)"]
    out = add_total_row(df, "MC Size", sums, [])
    if df.empty:
        return out
    qty = _num(df, "MC QTY")
    hours = _num(df, "Run Hour Average") * qty
    ct = _num(df, "CT Average")
    out.loc[out.index[-1], "Run Hour Average"] = round(hours.sum() / qty.sum(), 2) if qty.sum() > 0 else 0.0
    out.loc[out.index[-1], "CT Average"] = round((ct * hours).sum() / hours.sum(), 2) if hours.sum() > 0 else 0.0
    return out


# ---------------------------------------------------------------------------
# Daily job-order view
# ---------------------------------------------------------------------------
def build_job_daily(df_day_raw):
    if df_day_raw.empty:
        return pd.DataFrame()
    records = []
    for (cust, ord_name, acc), grp in df_day_raw.groupby(["Customer", "Order Name", "Acc Code"]):
        good, ton = grp["Total Good"].sum(), grp["Total Prod Ton"].sum()
        cap_ton, cap_pcs = grp["Weighted Cap Ton"].sum(), grp["Weighted Cap Pcs"].sum()
        day_dem = grp.groupby(["Floor", "Machine"])["Demand Qty"].max().sum()
        records.append({
            "Customer": cust, "Order Name": ord_name, "Acc Code": acc,
            "Item Name": grp["Item Name"].iloc[0] if grp["Item Name"].nunique() == 1 else "Mixed items",
            "Demand Qty": round(day_dem),
            "Total Good": good, "Total Prod Ton": round(ton, 2),
            "Running Molds": grp["Machine"].nunique(),
            "MC Positions": ", ".join(sorted(grp["Machine"].unique())),
            "Daily Cap (Pcs)": round(cap_pcs, 2), "Daily Prod (Pcs)": round(good, 2),
            "Daily Util (Pcs %)": f"{_pct(good, cap_pcs):.2f}%",
            "Daily Cap (Ton)": round(cap_ton, 2), "Daily Prod (Ton)": round(ton, 2),
            "Daily Util (Ton %)": f"{_pct(ton, cap_ton):.2f}%",
            "Daily Runtime (Hrs)": round(grp["Total Runtime (Hrs)"].sum(), 2),
        })
    return pd.DataFrame(records)


# ---------------------------------------------------------------------------
# Smart Allocation Engine: 1A (Cross-Floor) + 2C-Smart (Same-Floor) + 3A (Round) + 8A (Group)
# ---------------------------------------------------------------------------
def _latest_sorted(grp):
    return grp.sort_values(["DateObj", "Floor", "Src Row"], kind="stable")


def _summarize_single_floor(fl_grp):
    """2C-Smart: Reconciles multi-machine rows on ONE floor for a single (Order, GroupKey)."""
    notes = []
    mc_stats = []
    for mc, mg in fl_grp.groupby("Machine", sort=False):
        mg = mg.sort_values(["DateObj", "Src Row"], kind="stable")
        day_rows = []
        for dt_val, dg in mg.groupby("DateObj", sort=True):
            dedup = dg.drop_duplicates(subset=["Demand Qty", "Up to Prod", "Due Prod Present"])
            if len(dedup) > 1 and (dedup["Up to Prod"].nunique() > 1 or dedup["Due Prod Present"].nunique() > 1):
                d_dem = float(dedup.loc[dedup["Demand Qty"] > 0, "Demand Qty"].sum())
                d_due = float(dedup["Due Prod Present"].clip(lower=0).sum())
                d_upto = float(dedup["Up to Prod"].sum())
            else:
                pos_dems = dedup.loc[dedup["Demand Qty"] > 0, "Demand Qty"]
                d_dem = float(pos_dems.max()) if not pos_dems.empty else 0.0
                d_due = float(dedup["Due Prod Present"].iloc[-1])
                d_upto = float(dedup["Up to Prod"].iloc[-1])
            d_good = float(dg["Total Good"].sum())
            d_last_out = float(dg["Last Day Prod Col"].sum())
            d_cap = float(dg["Daily Cap Pcs"].sum())
            day_rows.append({
                "DateObj": dt_val, "Date": dg["Date"].iloc[-1],
                "Demand": d_dem, "Due": d_due, "UpTo": d_upto,
                "Good": d_good, "LastOut": d_last_out, "Cap": d_cap,
            })
        df_d = pd.DataFrame(day_rows)
        pos_all = df_d.loc[df_d["Demand"] > 0, "Demand"]
        first_dem = float(pos_all.iloc[0]) if not pos_all.empty else 0.0
        last_dem = float(pos_all.iloc[-1]) if not pos_all.empty else 0.0
        first_upto = float(df_d["UpTo"].iloc[0])
        last_upto = float(df_d["UpTo"].iloc[-1])
        last_due = float(df_d["Due"].iloc[-1])
        nov_good = float(df_d["Good"].sum())
        prod_days = df_d[df_d["Good"] > 0]
        last_prod_dt = prod_days["DateObj"].iloc[-1] if not prod_days.empty else None
        last_prod_str = prod_days["Date"].iloc[-1] if not prod_days.empty else None

        if last_dem > 0:
            mc_prod = max(0.0, last_dem - last_due)
        else:
            mc_prod = max(last_upto, nov_good)

        mc_stats.append({
            "Machine": mc,
            "first_date": df_d["DateObj"].iloc[0],
            "last_date": df_d["DateObj"].iloc[-1],
            "last_date_str": df_d["Date"].iloc[-1],
            "first_dem": first_dem,
            "last_dem": last_dem,
            "first_upto": first_upto,
            "last_upto": last_upto,
            "last_due": last_due,
            "mc_prod": mc_prod,
            "nov_good": nov_good,
            "last_prod_dt": last_prod_dt,
            "last_prod_str": last_prod_str,
            "last_out": float(df_d["LastOut"].iloc[-1]),
            "last_cap": float(df_d["Cap"].iloc[-1]),
        })

    floor_max_date = max(m["last_date"] for m in mc_stats)

    # Rule 1: Drop earlier-stopped 0-prod machines (sequential mold moves before production)
    kept = []
    for m in mc_stats:
        if len(mc_stats) > 1 and m["last_date"] < floor_max_date and m["nov_good"] <= 0 and m["mc_prod"] <= 0:
            notes.append(f"{m['Machine']} moved (0 prod, ended {m['last_date_str']})")
            continue
        kept.append(m)
    if not kept:
        kept = [max(mc_stats, key=lambda x: x["last_date"])]

    # Rule 2: Detect sequential handoffs & demand-absorption consolidations
    final_mcs = []
    for m in kept:
        is_absorbed = False
        if m["last_date"] < floor_max_date:
            for later in kept:
                if later["Machine"] == m["Machine"] or later["last_date"] <= m["last_date"]:
                    continue
                non_overlap = m["last_date"] < later["first_date"]
                upto_continued = (m["last_upto"] > 0) and (abs(later["first_upto"] - m["last_upto"]) <= max(5.0, 0.01 * m["last_upto"]))
                same_dem_handoff = non_overlap and (m["last_dem"] > 0) and (abs(later["last_dem"] - m["last_dem"]) <= 2.0)
                dem_jump = later["last_dem"] - later["first_dem"]
                absorbed_dem = (m["last_dem"] > 0) and (dem_jump >= 0.75 * m["last_dem"]) and (later["last_dem"] >= m["last_dem"])

                if (non_overlap and (upto_continued or same_dem_handoff)) or absorbed_dem:
                    is_absorbed = True
                    notes.append(f"{m['Machine']} handed off/absorbed into {later['Machine']}")
                    break
        if not is_absorbed:
            final_mcs.append(m)
    if not final_mcs:
        final_mcs = [max(kept, key=lambda x: x["last_date"])]

    fl_dem = sum(m["last_dem"] for m in final_mcs)
    fl_prod = sum(m["mc_prod"] for m in final_mcs)
    fl_due = sum(max(0.0, m["last_due"]) for m in final_mcs)
    fl_nov_good = sum(m["nov_good"] for m in mc_stats)
    prod_dts = [(m["last_prod_dt"], m["last_prod_str"]) for m in mc_stats if m["last_prod_dt"] is not None]
    last_prod_dt, last_prod_str = max(prod_dts, key=lambda x: x[0]) if prod_dts else (None, None)

    latest_row = _latest_sorted(fl_grp).iloc[-1]
    return {
        "Floor": latest_row["Floor"],
        "Demand": fl_dem,
        "Produced": fl_prod,
        "Due": fl_due,
        "NovGood": fl_nov_good,
        "LastDate": floor_max_date,
        "LastDateStr": floor_max_date.strftime("%d-%m-%Y"),
        "LastProdDt": last_prod_dt,
        "LastProdStr": last_prod_str,
        "Machines": sorted({m["Machine"] for m in final_mcs}),
        "LastOut": sum(m["last_out"] for m in final_mcs if m["last_date"] == floor_max_date),
        "LastCap": sum(m["last_cap"] for m in final_mcs if m["last_date"] == floor_max_date),
        "Ton": float(fl_grp["Total Prod Ton"].sum()),
        "Runtime": float(fl_grp["Total Runtime (Hrs)"].sum()),
        "Notes": notes,
        "LatestRow": latest_row,
    }


def _reconcile_item_group(grp):
    """1A + 2C-Smart + 3A: Reconciles one (Order, GroupKey) across all present floors."""
    floor_slices = [_summarize_single_floor(fg) for _, fg in grp.groupby("Floor", sort=True)]
    notes = []
    for s in floor_slices:
        notes.extend(s["Notes"])

    overall_max_date = max(s["LastDate"] for s in floor_slices)

    # 1A: Smart cross-floor split vs. transfer
    if len(floor_slices) > 1:
        active_slices = [
            s for s in floor_slices
            if (s["NovGood"] > 0) or (s["Produced"] > 0) or (s["LastDate"] == overall_max_date)
        ]
        dropped = [s for s in floor_slices if s not in active_slices]
        if active_slices and dropped:
            for d in dropped:
                notes.append(f"{d['Floor']} transfer (0 prod, ended {d['LastDateStr']}) excluded")
            used_slices = active_slices
        else:
            used_slices = floor_slices
            notes.append("Split across " + "+".join(s["Floor"] for s in used_slices))
    else:
        used_slices = floor_slices

    raw_dem = sum(s["Demand"] for s in used_slices)
    raw_prod = sum(s["Produced"] for s in used_slices)
    raw_due = sum(s["Due"] for s in used_slices)

    # 3A (Round): clean whole-piece rounding + clamp negative/1-pc residual
    r_dem = int(round(raw_dem))
    r_prod = int(round(raw_prod))
    r_due = max(0, int(round(raw_due)))
    if r_dem > 0 and r_due <= 1 and r_prod >= r_dem - 1:
        r_due = 0
        if r_prod < r_dem:
            r_prod = r_dem
    elif r_dem > 0 and r_due > 0 and abs((r_prod + r_due) - r_dem) <= 1:
        r_prod = max(0, r_dem - r_due)

    fulfill = _pct(r_prod, r_dem)

    prod_dates = [(s["LastProdDt"], s["LastProdStr"]) for s in floor_slices if s["LastProdDt"] is not None]
    last_prod_str = max(prod_dates, key=lambda x: x[0])[1] if prod_dates else None

    if r_dem > 0 and r_due == 0:
        status = f"Done on {last_prod_str}" if last_prod_str else "Done"
        is_done = True
    elif r_prod > 0:
        status = "In Progress"
        is_done = False
    else:
        status = "Not Started"
        is_done = False

    g_sorted = _latest_sorted(grp)
    latest = g_sorted.iloc[-1]
    valid_colors = [c for c in g_sorted["Color"].tolist() if str(c).strip() not in ("", "-", "nan", "None")]
    best_color = valid_colors[-1] if valid_colors else "-"

    all_mcs = sorted({mc for s in used_slices for mc in s["Machines"]})
    floors_label = "+".join(sorted({s["Floor"] for s in used_slices}))

    return {
        "Customer": latest["Customer"],
        "Order Name": latest["Order Name"],
        "Acc Code": latest["Acc Code"],
        "Item Name": latest["Item Name"],
        "Color": best_color,
        "Floors": floors_label,
        "Demand Qty": r_dem,
        "Total Produced (Pcs)": r_prod,
        "Remaining Due": r_due,
        "Fulfillment %": f"{fulfill:.2f}%",
        "Status": status,
        "Is Completed": is_done,
        "Last Run Date": last_prod_str or overall_max_date.strftime("%d-%m-%Y"),
        "Last MC Run": ", ".join(all_mcs),
        "Last Day Cap (Pcs)": round(sum(s["LastCap"] for s in used_slices), 2),
        "Last Day Output (Pcs)": round(sum(s["LastOut"] for s in used_slices), 2),
        "Total Produced (Ton)": round(sum(s["Ton"] for s in floor_slices), 2),
        "Total Runtime (Hrs)": round(sum(s["Runtime"] for s in floor_slices), 2),
        "Unit Wt (kg)": float(latest["Unit Wt (kg)"]),
        "Cavity": float(g_sorted["Cavity"].max()),
        "CT": float(latest["CT"]),
        "Ledger Note": "; ".join(dict.fromkeys(notes)),
    }


def build_job_mtd(df_mtd):
    if df_mtd.empty:
        return pd.DataFrame()
    df_g = _attach_group_key(df_mtd)
    records = []
    for gkey, grp in df_g.groupby("_GrpKey", sort=True):
        r = _reconcile_item_group(grp)
        records.append({
            "Customer": r["Customer"],
            "Order Name": r["Order Name"],
            "Acc Code": r["Acc Code"],
            "Item Name": r["Item Name"],
            "Color": r["Color"],
            "Floors": r["Floors"],
            "Order Qty": r["Demand Qty"],
            "Due Production": r["Remaining Due"],
            "As of Production": r["Total Produced (Pcs)"],
            "As of %": r["Fulfillment %"],
            "Last Run Date": r["Last Run Date"],
            "Last MC Assigned": r["Last MC Run"],
            "Last Day Cap (Pcs)": r["Last Day Cap (Pcs)"],
            "Last Day Output (Pcs)": r["Last Day Output (Pcs)"],
            "Last Day Util %": f"{_pct(r['Last Day Output (Pcs)'], r['Last Day Cap (Pcs)']):.2f}%",
            "Total Prod Ton": r["Total Produced (Ton)"],
            "Total Runtime (Hrs)": r["Total Runtime (Hrs)"],
            "Is Completed": r["Is Completed"],
            "Ledger Note": r["Ledger Note"],
        })
    return pd.DataFrame(records)


def build_order_items(df_order, order_name):
    if df_order.empty:
        return pd.DataFrame()
    df_g = _attach_group_key(df_order)
    records = []
    for gkey, grp in df_g.groupby("_GrpKey", sort=True):
        r = _reconcile_item_group(grp)
        records.append({
            "Job Order": order_name,
            "Acc Code": r["Acc Code"],
            "Item Name": r["Item Name"],
            "Color": r["Color"],
            "Floors": r["Floors"],
            "Demand Qty": r["Demand Qty"],
            "Total Produced (Pcs)": r["Total Produced (Pcs)"],
            "Remaining Due": r["Remaining Due"],
            "Fulfillment %": r["Fulfillment %"],
            "Status": r["Status"],
            "Last Run Date": r["Last Run Date"],
            "Last MC Run": r["Last MC Run"],
            "Total Produced (Ton)": r["Total Produced (Ton)"],
            "Total Runtime (Hrs)": r["Total Runtime (Hrs)"],
            "Unit Wt (kg)": r["Unit Wt (kg)"],
            "Cavity": r["Cavity"],
            "CT": r["CT"],
            "Ledger Note": r["Ledger Note"],
            "_GrpKey": gkey,
        })
    out = pd.DataFrame(records)
    if not out.empty:
        out = out.sort_values(["Item Name", "Color"], kind="stable").reset_index(drop=True)
    return out


def build_all_orders_master(df_all_orders):
    """M1: Builds complete All Order Items + Order Rollup tables for every Job Order combined."""
    if df_all_orders.empty:
        return pd.DataFrame(), pd.DataFrame()

    df_g = _attach_group_key(df_all_orders)
    item_rows = []
    for gkey, grp in df_g.groupby("_GrpKey", sort=True):
        r = _reconcile_item_group(grp)
        item_rows.append({
            "Customer": r["Customer"],
            "Job Order": r["Order Name"],
            "Acc Code": r["Acc Code"],
            "Item Name": r["Item Name"],
            "Color": r["Color"],
            "Floors": r["Floors"],
            "Demand Qty": r["Demand Qty"],
            "Total Produced (Pcs)": r["Total Produced (Pcs)"],
            "Remaining Due": r["Remaining Due"],
            "Fulfillment %": r["Fulfillment %"],
            "Status": r["Status"],
            "Last Run Date": r["Last Run Date"],
            "Last MC Run": r["Last MC Run"],
            "Total Produced (Ton)": r["Total Produced (Ton)"],
            "Total Runtime (Hrs)": r["Total Runtime (Hrs)"],
            "Ledger Note": r["Ledger Note"],
        })

    df_items = pd.DataFrame(item_rows)
    if df_items.empty:
        return df_items, pd.DataFrame()
    df_items = df_items.sort_values(["Customer", "Job Order", "Item Name"], kind="stable").reset_index(drop=True)

    rollup_rows = []
    for (cust, jo), grp in df_items.groupby(["Customer", "Job Order"], sort=True):
        dem = int(grp["Demand Qty"].sum())
        prod = int(grp["Total Produced (Pcs)"].sum())
        due = int(grp["Remaining Due"].sum())
        ton = round(float(grp["Total Produced (Ton)"].sum()), 2)
        rt = round(float(grp["Total Runtime (Hrs)"].sum()), 2)
        floors = "+".join(sorted({f for fs in grp["Floors"] for f in str(fs).split("+") if f}))
        done_cnt = int(grp["Status"].str.startswith("Done").sum())
        total_cnt = len(grp)
        if dem > 0 and due == 0:
            ord_status = "Completed"
        elif prod > 0:
            ord_status = f"In Progress ({done_cnt}/{total_cnt} items done)"
        else:
            ord_status = "Not Started"
        rollup_rows.append({
            "Customer": cust,
            "Job Order": jo,
            "Floors": floors,
            "Items": total_cnt,
            "Demand Qty": dem,
            "Total Produced (Pcs)": prod,
            "Remaining Due": due,
            "Fulfillment %": f"{_pct(prod, dem):.2f}%",
            "Status": ord_status,
            "Total Produced (Ton)": ton,
            "Total Runtime (Hrs)": rt,
        })
    df_rollup = pd.DataFrame(rollup_rows).sort_values(["Customer", "Job Order"], kind="stable").reset_index(drop=True)
    return df_items, df_rollup


def filter_order_rows_for_item(df_order, grp_key):
    """Returns all raw rows matching a specific canonical _GrpKey for the Item Daily Timeline."""
    if df_order.empty:
        return df_order.copy()
    df_g = _attach_group_key(df_order)
    return df_g[df_g["_GrpKey"] == grp_key].drop(columns=["_GrpKey"]).copy()


def build_item_timeline(df_item_runs, target_demand):
    if df_item_runs.empty:
        return pd.DataFrame()
    records, cum_pcs, cum_ton = [], 0.0, 0.0
    g = df_item_runs.sort_values(["DateObj", "Floor", "Src Row"], kind="stable")
    for d_val, d_grp in g.groupby("Date", sort=False):
        act = running(d_grp)
        if act.empty:
            continue
        good, ton = act["Total Good"].sum(), act["Total Prod Ton"].sum()
        cum_pcs += good
        cum_ton += ton
        rem = max(0, int(round(target_demand - cum_pcs))) if target_demand > 0 else 0
        if target_demand > 0 and round(cum_pcs) >= round(target_demand):
            status = f"Demand Done ({d_val})" if round(cum_pcs - good) < round(target_demand) else "Buffer / Over-run"
        else:
            status = "In Progress"
        records.append({
            "Date": d_val, "Floor": ", ".join(sorted(act["Floor"].unique())),
            "Active Machines": ", ".join(sorted(act["Machine"].unique())),
            "Shift A Good (Pcs)": act["Shift A Good"].sum(), "Shift B Good (Pcs)": act["Shift B Good"].sum(),
            "Day Output (Pcs)": good, "Rejections (Pcs)": act["Total Rejections"].sum(),
            "Day Output (Ton)": round(ton, 3), "Runtime (Hrs)": round(act["Total Runtime (Hrs)"].sum(), 2),
            "Cumulative Output (Pcs)": cum_pcs, "Cumulative Output (Ton)": round(cum_ton, 2),
            "Remaining Due (Pcs)": rem, "Status": status,
        })
    return pd.DataFrame(records)


# ---------------------------------------------------------------------------
# Display formatting
# ---------------------------------------------------------------------------
_INT_KEYS = ("good", "rej", "pcs", "qty", "production", "due", "output", "cap", "items")


def clean_and_format_dataframe(df):
    out = df.copy()
    for col in out.columns:
        lc = col.lower()
        if out[col].dtype in ("float64", "float32"):
            if any(k in lc for k in _INT_KEYS) and "ton" not in lc:
                out[col] = out[col].apply(lambda x: f"{int(round(x)):,}" if pd.notna(x) and str(x) != "-" else "-")
            else:
                out[col] = out[col].apply(lambda x: f"{x:.2f}" if pd.notna(x) and str(x) != "-" else "-")
        elif out[col].dtype in ("int64", "int32"):
            out[col] = out[col].apply(lambda x: f"{x:,}" if pd.notna(x) and str(x) != "-" else "-")
    return out
