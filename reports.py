"""
reports.py  -  High-speed pure-Python/pandas summary engine (no Streamlit).

Consistent definitions used everywhere:
- 6A: active when Total Good > 0 OR Total Rejections > 0 OR Total Runtime > 0
- 5A: Plant Matrix shows all 61 registered machines (Active / Scrap Only / Idle)
- 4A: Mixed machine breakdown provides run-by-run postmortem for >1 entry on a day
- 8A: Export orders with valid Acc Code group by (Order Name, Acc Code); Domestic/blank Acc fall back to normalized (Item Name, Color)
- 2C-Smart: Same-floor multi-machine allocations ignore 0-prod sequential moves & handoffs/absorptions, summing genuine parallel splits & distinct multi-lots
- 1A: Cross-floor (FF + GF) demand syncs active/producing floors while excluding dead 0-prod floor transfers
- 3A: Demand / Produced / Due rounded to whole pieces, negative due clamped to 0, Done date reflects last producing date
- M1: Master Job Order summary builds both All Order Items and Order Rollup tables from the exact same fast engine
"""
import re
import numpy as np
import pandas as pd

from config import EXCEL_SIZES, MACHINE_MASTER, get_size_from_position

_DOMESTIC_KEYS = ("domestic", "corporate", "pet pc", "c.s", "tel", "hip", "regular", "reguler")
_WS_RE = re.compile(r"\s+")
_HYPHEN_RE = re.compile(r"\s*-\s*")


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
    t = _HYPHEN_RE.sub("-", t)
    return _WS_RE.sub(" ", t)


def _is_domestic_or_generic(order_name):
    ol = _norm_text(order_name)
    return any(k in ol for k in _DOMESTIC_KEYS)


def _item_group_key(order_name, acc_code, item_name, color):
    acc_s = str(acc_code).strip() if pd.notna(acc_code) else "-"
    if (not _is_domestic_or_generic(order_name)) and acc_s not in ("", "-", "nan", "None"):
        return f"ACC|{order_name}|{acc_s}"
    return f"ITEM|{order_name}|{_norm_text(item_name)}|{_norm_text(color)}"


def _compute_group_keys(df):
    dom_cache = {}
    norm_cache = {}
    out = []
    for o, a, it, co in zip(
        df["Order Name"].tolist(),
        df["Acc Code"].tolist(),
        df["Item Name"].tolist(),
        df["Color"].tolist(),
    ):
        is_dom = dom_cache.get(o)
        if is_dom is None:
            is_dom = _is_domestic_or_generic(o)
            dom_cache[o] = is_dom
        acc_s = str(a).strip() if (a is not None and a == a) else "-"
        if (not is_dom) and acc_s not in ("", "-", "nan", "None"):
            out.append(f"ACC|{o}|{acc_s}")
        else:
            nit = norm_cache.get(it)
            if nit is None:
                nit = _norm_text(it)
                norm_cache[it] = nit
            nco = norm_cache.get(co)
            if nco is None:
                nco = _norm_text(co)
                norm_cache[co] = nco
            out.append(f"ITEM|{o}|{nit}|{nco}")
    return out


# ---------------------------------------------------------------------------
# Machine / Line / Size / Plant Matrix / Mixed Breakdown summaries
# ---------------------------------------------------------------------------
def consolidate_daily_machines(df_day):
    """One row per Floor+Machine for the day, with runtime-weighted CT and cavity."""
    if df_day.empty:
        return pd.DataFrame()

    floors = df_day["Floor"].tolist()
    lgs = df_day["Line Group"].tolist()
    mcs = df_day["Machine"].tolist()
    szs = df_day["MC Size"].tolist()
    custs = df_day["Customer"].tolist()
    ords = df_day["Order Name"].tolist()
    itms = df_day["Item Name"].tolist()
    cavs = df_day["Cavity"].tolist()
    cts = df_day["CT"].tolist()
    ags = df_day["Shift A Good"].tolist()
    bgs = df_day["Shift B Good"].tolist()
    tgs = df_day["Total Good"].tolist()
    rejs = df_day["Total Rejections"].tolist()
    arts = df_day["Shift A Runtime"].tolist()
    brts = df_day["Shift B Runtime"].tolist()
    trts = df_day["Total Runtime (Hrs)"].tolist()
    cpcs = df_day["Weighted Cap Pcs"].tolist()
    cton = df_day["Weighted Cap Ton"].tolist()
    pton = df_day["Total Prod Ton"].tolist()

    groups = {}
    for i in range(len(floors)):
        groups.setdefault((floors[i], mcs[i]), []).append(i)

    records = []
    for (floor_val, mc) in sorted(groups.keys()):
        idxs = groups[(floor_val, mc)]
        first = idxs[0]
        n = len(idxs)
        ord_set = {ords[i] for i in idxs}
        itm_set = {itms[i] for i in idxs}
        cust_set = {custs[i] for i in idxs}

        mc_rt = sum(trts[i] for i in idxs)
        if mc_rt > 0:
            w_ct = sum(cts[i] * trts[i] for i in idxs) / mc_rt
            w_cav = sum(cavs[i] * trts[i] for i in idxs) / mc_rt
        else:
            w_ct = sum(cts[i] for i in idxs) / n
            w_cav = sum(cavs[i] for i in idxs) / n

        tot_good = sum(tgs[i] for i in idxs)
        cap_pcs = sum(cpcs[i] for i in idxs)
        cap_ton = sum(cton[i] for i in idxs)
        prod_ton = sum(pton[i] for i in idxs)

        records.append({
            "Floor": floor_val,
            "Line Group": lgs[first],
            "Machine": mc,
            "MC Size": szs[first],
            "Customer": custs[first] if len(cust_set) == 1 else "Mixed",
            "Order Name": ords[first] if len(ord_set) == 1 else "Mixed",
            "Item Name": itms[first] if len(itm_set) == 1 else "Mixed",
            "Is Mixed": n > 1,
            "Entry Count": n,
            "Cavity": round(w_cav, 2),
            "CT": round(w_ct, 2),
            "Shift A Good": round(sum(ags[i] for i in idxs), 2),
            "Shift B Good": round(sum(bgs[i] for i in idxs), 2),
            "Total Good": round(tot_good, 2),
            "Total Rejections": round(sum(rejs[i] for i in idxs), 2),
            "Shift A Runtime": round(sum(arts[i] for i in idxs), 2),
            "Shift B Runtime": round(sum(brts[i] for i in idxs), 2),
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

    mask = [(fl, mc) in mixed_pairs for fl, mc in zip(df_day_raw["Floor"].tolist(), df_day_raw["Machine"].tolist())]
    sub = df_day_raw[mask]
    if selected_mc_key and selected_mc_key != "ALL":
        fl_sel, mc_sel = selected_mc_key.split(" | ", 1)
        sub = sub[(sub["Floor"] == fl_sel) & (sub["Machine"] == mc_sel)]

    sub = sub.sort_values(["Floor", "Machine", "Src Row"], kind="stable")
    return pd.DataFrame({
        "Floor": sub["Floor"].values,
        "Machine": sub["Machine"].values,
        "Order Name": sub["Order Name"].values,
        "Acc Code": sub["Acc Code"].values,
        "Item Name": sub["Item Name"].values,
        "Color": sub["Color"].values,
        "CT": sub["CT"].round(2).values,
        "Cavity": sub["Cavity"].round(2).values,
        "Shift A Good": sub["Shift A Good"].round(2).values,
        "Shift B Good": sub["Shift B Good"].round(2).values,
        "Total Good": sub["Total Good"].round(2).values,
        "Total Rejections": sub["Total Rejections"].round(2).values,
        "Runtime (Hrs)": sub["Total Runtime (Hrs)"].round(2).values,
        "Daily Cap (Pcs)": sub["Weighted Cap Pcs"].round(2).values,
        "Daily Prod (Ton)": sub["Total Prod Ton"].round(2).values,
    })


def build_plant_matrix(df_day_all, floor_choice="ALL FLOORS"):
    """5A: Complete 61-machine plant floor status matrix (Active / Scrap Only / Idle)."""
    day_active = running(df_day_all) if not df_day_all.empty else pd.DataFrame()
    cons = consolidate_daily_machines(day_active) if not day_active.empty else pd.DataFrame()
    by_key = {}
    if not cons.empty:
        for r in cons.to_dict("records"):
            by_key[(r["Floor"], r["Machine"])] = r

    planned_by_key = {}
    if not df_day_all.empty:
        for fl, mc, o, it in zip(
            df_day_all["Floor"].tolist(),
            df_day_all["Machine"].tolist(),
            df_day_all["Order Name"].tolist(),
            df_day_all["Item Name"].tolist(),
        ):
            entry = planned_by_key.setdefault((fl, mc), ([], []))
            if o is not None and o == o and o not in entry[0]:
                entry[0].append(o)
            if it is not None and it == it and it not in entry[1]:
                entry[1].append(it)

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
            ords, itms = planned_by_key.get(key, ([], []))
            p_ord = ords[0] if len(ords) == 1 else (f"{ords[0]} (+{len(ords)-1})" if len(ords) > 1 else "-")
            p_itm = itms[0] if len(itms) == 1 else ("Mixed" if len(itms) > 1 else "-")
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
        if act.empty:
            mc_qty = 0
            rt = cap_pcs = prod_pcs = cap_ton = prod_ton = 0.0
        else:
            mc_qty = act.groupby("Date")["Machine"].nunique().sum() if mtd else act["Machine"].nunique()
            rt = float(act["Total Runtime (Hrs)"].sum())
            cap_pcs, prod_pcs = float(act["Weighted Cap Pcs"].sum()), float(act["Total Good"].sum())
            cap_ton, prod_ton = float(act["Weighted Cap Ton"].sum()), float(act["Total Prod Ton"].sum())
        records.append({
            "Line Group": lg,
            "Running MC Qty": int(mc_qty),
            "Runtime (Hrs)": round(rt, 2),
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
    act_all = running(df_subset) if not df_subset.empty else df_subset
    if not act_all.empty and (~act_all["MC Size"].isin(EXCEL_SIZES)).any():
        sizes.append("Other")

    for sz in sizes:
        if act_all.empty:
            act = act_all
        else:
            act = act_all[act_all["MC Size"] == sz] if sz != "Other" else act_all[~act_all["MC Size"].isin(EXCEL_SIZES)]
        if act.empty:
            records.append({"MC Size": sz, "MC QTY": 0, "CT Average": 0.0, "Run Hour Average": 0.0,
                            "Total Cap (Pcs)": 0.0, "Total Prod (Pcs)": 0.0, "% OF Ach Pcs": "0.00%",
                            "Cap (Ton)": 0.0, "Prod (Ton)": 0.0, "% OF Ach Ton": "0.00%"})
            continue
        rt = float(act["Total Runtime (Hrs)"].sum())
        mc_qty = act.groupby("Date")["Machine"].nunique().sum() if mode == "as_of" else act["Machine"].nunique()
        avg_ct = float((act["CT"] * act["Total Runtime (Hrs)"]).sum() / rt) if rt > 0 else float(act["CT"].mean())
        cap_pcs, prod_pcs = float(act["Weighted Cap Pcs"].sum()), float(act["Total Good"].sum())
        cap_ton, prod_ton = float(act["Weighted Cap Ton"].sum()), float(act["Total Prod Ton"].sum())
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
                w_sum = w.sum()
                tot[c] = round((vals.where(m, 0) * w).sum() / w_sum, 2) if w_sum > 0 else (round(vals[m].mean(), 2) if m.any() else 0.0)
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
    q_sum = qty.sum()
    h_sum = hours.sum()
    out.loc[out.index[-1], "Run Hour Average"] = round(h_sum / q_sum, 2) if q_sum > 0 else 0.0
    out.loc[out.index[-1], "CT Average"] = round((ct * hours).sum() / h_sum, 2) if h_sum > 0 else 0.0
    return out


# ---------------------------------------------------------------------------
# Daily job-order view
# ---------------------------------------------------------------------------
def build_job_daily(df_day_raw):
    if df_day_raw.empty:
        return pd.DataFrame()
    records = []
    for (cust, ord_name, acc), grp in df_day_raw.groupby(["Customer", "Order Name", "Acc Code"]):
        good = float(grp["Total Good"].sum())
        ton = float(grp["Total Prod Ton"].sum())
        cap_ton = float(grp["Weighted Cap Ton"].sum())
        cap_pcs = float(grp["Weighted Cap Pcs"].sum())
        day_dem = float(grp.groupby(["Floor", "Machine"])["Demand Qty"].max().sum())
        mcs = sorted(grp["Machine"].unique())
        records.append({
            "Customer": cust, "Order Name": ord_name, "Acc Code": acc,
            "Item Name": grp["Item Name"].iloc[0] if grp["Item Name"].nunique() == 1 else "Mixed items",
            "Demand Qty": round(day_dem),
            "Total Good": good, "Total Prod Ton": round(ton, 2),
            "Running Molds": len(mcs),
            "MC Positions": ", ".join(mcs),
            "Daily Cap (Pcs)": round(cap_pcs, 2), "Daily Prod (Pcs)": round(good, 2),
            "Daily Util (Pcs %)": f"{_pct(good, cap_pcs):.2f}%",
            "Daily Cap (Ton)": round(cap_ton, 2), "Daily Prod (Ton)": round(ton, 2),
            "Daily Util (Ton %)": f"{_pct(ton, cap_ton):.2f}%",
            "Daily Runtime (Hrs)": round(float(grp["Total Runtime (Hrs)"].sum()), 2),
        })
    return pd.DataFrame(records)


# ---------------------------------------------------------------------------
# Ultra-Fast Smart Allocation Engine: 1A + 2C-Smart + 3A + 8A (Pure Python)
# ---------------------------------------------------------------------------
def _reconcile_all_groups(df):
    """Reconciles every canonical _GrpKey across floors & machines in ~0.15s (zero inner DataFrames)."""
    if df.empty:
        return []

    gkeys = _compute_group_keys(df)
    floors = df["Floor"].tolist()
    mcs = df["Machine"].tolist()
    dobjs = df["DateObj"].tolist()
    dates = df["Date"].tolist()
    dems = df["Demand Qty"].tolist()
    uptos = df["Up to Prod"].tolist()
    dues = df["Due Prod Present"].tolist()
    goods = df["Total Good"].tolist()
    louts = df["Last Day Prod Col"].tolist()
    caps = df["Daily Cap Pcs"].tolist()
    tons = df["Total Prod Ton"].tolist()
    rts = df["Total Runtime (Hrs)"].tolist()
    custs = df["Customer"].tolist()
    ords = df["Order Name"].tolist()
    accs = df["Acc Code"].tolist()
    itms = df["Item Name"].tolist()
    cols = df["Color"].tolist()
    wts = df["Unit Wt (kg)"].tolist()
    cavs = df["Cavity"].tolist()
    cts = df["CT"].tolist()
    srcs = df["Src Row"].tolist()

    groups = {}
    for idx, k in enumerate(gkeys):
        groups.setdefault(k, []).append(idx)

    results = []
    for gkey in sorted(groups.keys()):
        idxs = groups[gkey]

        by_floor = {}
        for i in idxs:
            by_floor.setdefault(floors[i], []).append(i)

        floor_slices = []
        all_notes = []
        for fl in sorted(by_floor.keys()):
            f_idxs = by_floor[fl]
            by_mc = {}
            fl_ton = 0.0
            fl_rt = 0.0
            for i in f_idxs:
                by_mc.setdefault(mcs[i], []).append(i)
                fl_ton += tons[i]
                fl_rt += rts[i]

            mc_stats = []
            fl_notes = []
            for mc, m_idxs in by_mc.items():
                m_idxs.sort(key=lambda i: (dobjs[i], srcs[i]))

                by_day = {}
                for i in m_idxs:
                    by_day.setdefault(dobjs[i], []).append(i)

                first_dem = last_dem = 0.0
                first_upto = last_upto = last_due = 0.0
                nov_good = 0.0
                last_prod_dt = None
                last_prod_str = None
                last_out = last_cap = 0.0
                first_dt = last_dt = None
                last_dt_str = ""

                for d_i, (dt_val, d_idxs) in enumerate(by_day.items()):
                    if d_i == 0:
                        first_dt = dt_val
                    last_dt = dt_val
                    last_dt_str = dates[d_idxs[-1]]

                    if len(d_idxs) == 1:
                        i0 = d_idxs[0]
                        d_dem = dems[i0] if dems[i0] > 0 else 0.0
                        d_due = dues[i0]
                        d_upto = uptos[i0]
                        d_good = goods[i0]
                        d_lout = louts[i0]
                        d_cap = caps[i0]
                    else:
                        seen_triples = set()
                        dedup_idxs = []
                        for i in d_idxs:
                            tr = (dems[i], uptos[i], dues[i])
                            if tr not in seen_triples:
                                seen_triples.add(tr)
                                dedup_idxs.append(i)
                        if len(dedup_idxs) > 1 and (
                            len({uptos[i] for i in dedup_idxs}) > 1 or len({dues[i] for i in dedup_idxs}) > 1
                        ):
                            d_dem = sum(dems[i] for i in dedup_idxs if dems[i] > 0)
                            d_due = sum(dues[i] if dues[i] > 0 else 0.0 for i in dedup_idxs)
                            d_upto = sum(uptos[i] for i in dedup_idxs)
                        else:
                            pos_d = [dems[i] for i in dedup_idxs if dems[i] > 0]
                            d_dem = max(pos_d) if pos_d else 0.0
                            d_due = dues[dedup_idxs[-1]]
                            d_upto = uptos[dedup_idxs[-1]]
                        d_good = sum(goods[i] for i in d_idxs)
                        d_lout = sum(louts[i] for i in d_idxs)
                        d_cap = sum(caps[i] for i in d_idxs)

                    if d_dem > 0:
                        if first_dem == 0.0:
                            first_dem = d_dem
                        last_dem = d_dem
                    if d_i == 0:
                        first_upto = d_upto
                    last_upto = d_upto
                    last_due = d_due
                    nov_good += d_good
                    if d_good > 0:
                        last_prod_dt = dt_val
                        last_prod_str = last_dt_str
                    last_out = d_lout
                    last_cap = d_cap

                mc_prod = max(0.0, last_dem - last_due) if last_dem > 0 else max(last_upto, nov_good)
                mc_stats.append({
                    "Machine": mc,
                    "first_date": first_dt,
                    "last_date": last_dt,
                    "last_date_str": last_dt_str,
                    "first_dem": first_dem,
                    "last_dem": last_dem,
                    "first_upto": first_upto,
                    "last_upto": last_upto,
                    "last_due": last_due,
                    "mc_prod": mc_prod,
                    "nov_good": nov_good,
                    "last_prod_dt": last_prod_dt,
                    "last_prod_str": last_prod_str,
                    "last_out": last_out,
                    "last_cap": last_cap,
                })

            floor_max_date = max(m["last_date"] for m in mc_stats)

            # Rule 1 (2C-Smart): Drop earlier-stopped 0-prod machines (sequential moves before prod)
            kept = []
            for m in mc_stats:
                if len(mc_stats) > 1 and m["last_date"] < floor_max_date and m["nov_good"] <= 0 and m["mc_prod"] <= 0:
                    fl_notes.append(f"{m['Machine']} moved (0 prod, ended {m['last_date_str']})")
                    continue
                kept.append(m)
            if not kept:
                kept = [max(mc_stats, key=lambda x: x["last_date"])]

            # Rule 2 (2C-Smart): Detect sequential handoffs & demand-absorption consolidations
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
                            fl_notes.append(f"{m['Machine']} handed off/absorbed into {later['Machine']}")
                            break
                if not is_absorbed:
                    final_mcs.append(m)
            if not final_mcs:
                final_mcs = [max(kept, key=lambda x: x["last_date"])]

            prod_dts = [(m["last_prod_dt"], m["last_prod_str"]) for m in mc_stats if m["last_prod_dt"] is not None]
            lp_dt, lp_str = max(prod_dts, key=lambda x: x[0]) if prod_dts else (None, None)

            floor_slices.append({
                "Floor": fl,
                "Demand": sum(m["last_dem"] for m in final_mcs),
                "Produced": sum(m["mc_prod"] for m in final_mcs),
                "Due": sum(max(0.0, m["last_due"]) for m in final_mcs),
                "NovGood": sum(m["nov_good"] for m in mc_stats),
                "LastDate": floor_max_date,
                "LastDateStr": floor_max_date.strftime("%d-%m-%Y"),
                "LastProdDt": lp_dt,
                "LastProdStr": lp_str,
                "Machines": sorted({m["Machine"] for m in final_mcs}),
                "LastOut": sum(m["last_out"] for m in final_mcs if m["last_date"] == floor_max_date),
                "LastCap": sum(m["last_cap"] for m in final_mcs if m["last_date"] == floor_max_date),
                "Ton": fl_ton,
                "Runtime": fl_rt,
            })
            all_notes.extend(fl_notes)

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
                    all_notes.append(f"{d['Floor']} transfer (0 prod, ended {d['LastDateStr']}) excluded")
                used_slices = active_slices
            else:
                used_slices = floor_slices
                all_notes.append("Split across " + "+".join(s["Floor"] for s in used_slices))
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

        idxs_sorted = sorted(idxs, key=lambda i: (dobjs[i], floors[i], srcs[i]))
        latest_i = idxs_sorted[-1]
        best_color = "-"
        for i in reversed(idxs_sorted):
            cs = str(cols[i]).strip()
            if cs not in ("", "-", "nan", "None"):
                best_color = cs
                break

        all_mcs = sorted({mc for s in used_slices for mc in s["Machines"]})
        floors_label = "+".join(sorted({s["Floor"] for s in used_slices}))

        results.append({
            "_GrpKey": gkey,
            "Customer": custs[latest_i],
            "Order Name": ords[latest_i],
            "Acc Code": accs[latest_i],
            "Item Name": itms[latest_i],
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
            "Unit Wt (kg)": float(wts[latest_i]),
            "Cavity": float(max(cavs[i] for i in idxs)),
            "CT": float(cts[latest_i]),
            "Ledger Note": "; ".join(dict.fromkeys(all_notes)),
        })

    return results


def build_job_mtd(df_mtd):
    rows = _reconcile_all_groups(df_mtd)
    if not rows:
        return pd.DataFrame()
    return pd.DataFrame([
        {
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
        }
        for r in rows
    ])


def build_order_items(df_order, order_name):
    rows = _reconcile_all_groups(df_order)
    if not rows:
        return pd.DataFrame()
    out = pd.DataFrame([
        {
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
            "_GrpKey": r["_GrpKey"],
        }
        for r in rows
    ])
    return out.sort_values(["Item Name", "Color"], kind="stable").reset_index(drop=True)


def build_all_orders_master(df_all_orders):
    """M1: Builds complete All Order Items + Order Rollup tables for every Job Order combined."""
    rows = _reconcile_all_groups(df_all_orders)
    if not rows:
        return pd.DataFrame(), pd.DataFrame()

    df_items = pd.DataFrame([
        {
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
        }
        for r in rows
    ]).sort_values(["Customer", "Job Order", "Item Name"], kind="stable").reset_index(drop=True)

    rollup_rows = []
    for (cust, jo), grp in df_items.groupby(["Customer", "Job Order"], sort=True):
        dem = int(grp["Demand Qty"].sum())
        prod = int(grp["Total Produced (Pcs)"].sum())
        due = int(grp["Remaining Due"].sum())
        ton = round(float(grp["Total Produced (Ton)"].sum()), 2)
        rt = round(float(grp["Total Runtime (Hrs)"].sum()), 2)
        floors = "+".join(sorted({f for fs in grp["Floors"].tolist() for f in str(fs).split("+") if f}))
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
    keys = _compute_group_keys(df_order)
    return df_order[[k == grp_key for k in keys]].copy()


def build_item_timeline(df_item_runs, target_demand):
    if df_item_runs.empty:
        return pd.DataFrame()
    records, cum_pcs, cum_ton = [], 0.0, 0.0
    g = df_item_runs.sort_values(["DateObj", "Floor", "Src Row"], kind="stable")
    for d_val, d_grp in g.groupby("Date", sort=False):
        act = running(d_grp)
        if act.empty:
            continue
        good, ton = float(act["Total Good"].sum()), float(act["Total Prod Ton"].sum())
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
            "Shift A Good (Pcs)": float(act["Shift A Good"].sum()), "Shift B Good (Pcs)": float(act["Shift B Good"].sum()),
            "Day Output (Pcs)": good, "Rejections (Pcs)": float(act["Total Rejections"].sum()),
            "Day Output (Ton)": round(ton, 3), "Runtime (Hrs)": round(float(act["Total Runtime (Hrs)"].sum()), 2),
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
        dt = out[col].dtype
        if dt in ("float64", "float32"):
            if any(k in lc for k in _INT_KEYS) and "ton" not in lc:
                out[col] = [f"{int(round(x)):,}" if (x == x and x is not None) else "-" for x in out[col].tolist()]
            else:
                out[col] = [f"{x:.2f}" if (x == x and x is not None) else "-" for x in out[col].tolist()]
        elif dt in ("int64", "int32"):
            out[col] = [f"{x:,}" for x in out[col].tolist()]
    return out
