# ============================================
# PLASTIC-3 OPERATIONS CONSOLE  (FF + GF)
# ============================================
import hashlib
import json
import os
from datetime import datetime

import pandas as pd
import plotly.express as px
import streamlit as st

import exporter
import ingest
import reports
from config import EXCEL_SIZES  # noqa: F401

st.set_page_config(
    page_title="Plastic-3 Operations Console | FF & GF",
    page_icon="🏭",
    layout="wide",
    initial_sidebar_state="locked",
)


def load_css(file_name="style.css"):
    if os.path.exists(file_name):
        with open(file_name) as f:
            st.markdown(f"<style>{f.read()}</style>", unsafe_allow_html=True)


load_css("style.css")

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
NAV = [
    "📅 Daily Data",
    "📊 As of Data (MTD)",
    "📦 Job Order Analysis",
    "🌗 Shiftwise Data",
    "📑 Monthly Master Export",
    "🩺 Data Health",
]
HEALTH_NAV = NAV[-1]

if "corrections" not in st.session_state:
    st.session_state["corrections"] = {"rows": {}, "reviewed": {}}
if "app_launched" not in st.session_state:
    st.session_state["app_launched"] = False


def sort_dates(date_strs):
    return sorted(date_strs, key=lambda s: datetime.strptime(s, "%d-%m-%Y"))


def to_obj(date_str):
    return datetime.strptime(date_str, "%d-%m-%Y")


def corr_full():
    return json.dumps(st.session_state["corrections"], sort_keys=True)


def corr_rows_only():
    return json.dumps({"rows": st.session_state["corrections"]["rows"]}, sort_keys=True)


def go_health():
    st.session_state["nav_choice"] = HEALTH_NAV


def compute_bytes_sig(floor_bytes_dict):
    h = hashlib.md5()
    for fl in sorted(floor_bytes_dict):
        h.update(fl.encode("utf-8"))
        h.update(floor_bytes_dict[fl])
    return h.hexdigest()


# ============================================
# CACHED READERS & COMPUTE ENGINE
# ============================================
@st.cache_data(show_spinner="Scanning workbook tabs...")
def cached_scan(file_bytes):
    return ingest.scan_workbook(file_bytes)


@st.cache_data(show_spinner="Reading and validating production tabs...")
def cached_parse(file_bytes, floor, year, month, last_day, corr_rows_json):
    return ingest.parse_floor(file_bytes, floor, year, month, last_day, corr_rows_json)


@st.cache_data(show_spinner=False)
def cached_all_orders_master(cache_key, _df_source):
    return reports.build_all_orders_master(_df_source)


@st.cache_data(show_spinner=False)
def cached_m1_workbook(cache_key, quality_sig, _all_items, _all_rollup, _quality):
    all_items_tot = reports.add_total_row(
        _all_items,
        "Item Name",
        ["Demand Qty", "Total Produced (Pcs)", "Remaining Due", "Total Produced (Ton)", "Total Runtime (Hrs)"],
        [],
        label_text="Grand Total",
    )
    all_rollup_tot = reports.add_total_row(
        _all_rollup,
        "Job Order",
        ["Items", "Demand Qty", "Total Produced (Pcs)", "Remaining Due", "Total Produced (Ton)", "Total Runtime (Hrs)"],
        [],
        label_text="Grand Total",
    )
    return exporter.build_master_job_orders_workbook(all_items_tot, all_rollup_tot, _quality)


@st.cache_data(show_spinner=False)
def cached_job_mtd(cache_key, as_of_date, _df_mtd_full):
    return reports.build_job_mtd(_df_mtd_full)


@st.cache_data(show_spinner=False)
def cached_master_details(cache_key, quality_sig, _df_curr, _quality):
    return exporter.build_master_workbook(_df_curr, _quality)


@st.cache_data(show_spinner=False)
def cached_excel_bytes(df_clean, quality_sig, _quality):
    return exporter.convert_df_to_excel_bytes(df_clean, _quality)


# ============================================
# TABLE HELPERS
# ============================================
def column_visibility_selector(df, key_prefix="", default_visible_cols=None):
    all_cols = [c for c in df.columns.tolist() if not str(c).startswith("_")]
    if default_visible_cols:
        initial = [c for c in default_visible_cols if c in all_cols]
    else:
        initial = [c for c in all_cols if c not in ("Entry Count", "Is Mixed", "Is Completed")]
    skey = f"{key_prefix}_visible_cols"
    if skey not in st.session_state:
        st.session_state[skey] = initial

    with st.popover("👁 Columns"):
        st.caption("Check or uncheck columns to customize active table view:")
        visible = []
        for col in all_cols:
            if st.checkbox(col, value=col in st.session_state[skey], key=f"{key_prefix}_col_{col}"):
                visible.append(col)
        if st.button("Apply View", key=f"{key_prefix}_apply", use_container_width=True):
            st.session_state[skey] = visible
            st.rerun()
    chosen = [c for c in st.session_state[skey] if c in all_cols]
    return chosen or initial or all_cols


def xl(df):
    return cached_excel_bytes(df, QUALITY_SIG, QUALITY)


def render_table(df_tot, key, dl_label, dl_name, default_cols=None, selector_slot=None):
    if selector_slot is not None:
        with selector_slot:
            v_cols = column_visibility_selector(df_tot, key, default_cols)
    else:
        v_cols = column_visibility_selector(df_tot, key, default_cols)
    clean = reports.clean_and_format_dataframe(df_tot[v_cols])
    st.dataframe(clean, use_container_width=True, hide_index=True)

    date_tag = datetime.now().strftime("%Y%m%d_%H%M")
    versioned_dl_name = f"Plastic3_{floor_choice}_{date_tag}_{dl_name}"
    st.download_button(dl_label, xl(clean), versioned_dl_name, XLSX_MIME, key=f"dl_{key}")
    return clean


def search_filter(df, term):
    t = term.strip().lower()
    if not t or df.empty:
        return df
    m = pd.Series(False, index=df.index)
    for c in ("Order Name", "Job Order", "Item Name", "Customer", "Acc Code"):
        if c in df.columns:
            m |= df[c].astype(str).str.lower().str.contains(t, regex=False)
    return df[m]


# ============================================
# LANDING SCREEN
# ============================================
if not st.session_state["app_launched"]:
    st.markdown('<div class="landing-page-marker"></div>', unsafe_allow_html=True)
    st.markdown("## 🏭 **PLASTIC-3 CONSOLE SETUP**")
    st.markdown("##### Upload your production entry files to launch.")
    st.divider()

    col1, col2 = st.columns(2)
    with col1:
        st.markdown('<div class="setup-card ff"><h3>🏢 First Floor (FF)</h3><p style="color:#64748b !important;">Select FF Excel file</p></div>', unsafe_allow_html=True)
        ff_file = st.file_uploader("Upload First Floor File (.xlsx)", type=["xlsx", "xls"], key="init_ff")
    with col2:
        st.markdown('<div class="setup-card gf"><h3>🏬 Ground Floor (GF)</h3><p style="color:#64748b !important;">Select GF Excel file</p></div>', unsafe_allow_html=True)
        gf_file = st.file_uploader("Upload Ground Floor File (.xlsx)", type=["xlsx", "xls"], key="init_gf")

    with st.expander("💾 Have a saved corrections file from before? (optional)"):
        corr_file = st.file_uploader("Corrections file (.json)", type=["json"], key="init_corr")

    st.divider()
    if st.button("🚀 Launch Dashboard", type="primary", use_container_width=True):
        if ff_file is None and gf_file is None:
            st.error("Please upload at least one floor file to launch.")
        else:
            if ff_file is not None:
                st.session_state["ff_bytes"] = ff_file.getvalue()
            if gf_file is not None:
                st.session_state["gf_bytes"] = gf_file.getvalue()
            if corr_file is not None:
                try:
                    data = json.loads(corr_file.getvalue().decode("utf-8"))
                    st.session_state["corrections"] = {"rows": data.get("rows", {}), "reviewed": data.get("reviewed", {})}
                except Exception as e:
                    st.error(f"Corrections file could not be read ({e}). Launching without it.")
            st.session_state["app_launched"] = True
            st.rerun()
    st.stop()

# ============================================
# LOAD + VALIDATE
# ============================================
st.markdown('<div class="dashboard-page-marker"></div>', unsafe_allow_html=True)


def change_files_button(where="main"):
    if st.button("⚙️ Change Uploaded Files", use_container_width=True, key=f"chg_{where}"):
        for k in ("app_launched", "ff_bytes", "gf_bytes", "df_data_raw", "dashboard_ready", "health"):
            if k == "app_launched":
                st.session_state[k] = False
            else:
                st.session_state.pop(k, None)
        st.rerun()


floor_bytes = {}
if "ff_bytes" in st.session_state:
    floor_bytes["FF"] = st.session_state["ff_bytes"]
if "gf_bytes" in st.session_state:
    floor_bytes["GF"] = st.session_state["gf_bytes"]

scans, read_errors = {}, []
for fl, b in floor_bytes.items():
    try:
        scans[fl] = cached_scan(b)
    except Exception as e:
        read_errors.append(f"{fl}: the file could not be opened as an Excel workbook ({e})")

for msg in read_errors:
    st.error(f"❌ {msg}")

period = ingest.choose_period(scans) if scans else None
if period is None:
    st.error("❌ **No dated daily production tab was found**.")
    change_files_button("fatal")
    st.stop()

corr_rows_sig = corr_rows_only()
results = {}
for fl in scans:
    try:
        results[fl] = cached_parse(floor_bytes[fl], fl, period["year"], period["month"], period["last_day"], corr_rows_sig)
    except Exception as e:
        st.error(f"❌ **{fl} file failed while reading:** {e}.")

if not results:
    change_files_button("fatal2")
    st.stop()

health = ingest.build_health(results, period, corr_full())
frames = [r["records"] for r in results.values() if not r["records"].empty]
if not frames:
    st.error("❌ **No production rows could be read from the uploaded file(s).**")
    change_files_button("fatal3")
    st.stop()

df_all = pd.concat(frames, ignore_index=True)
df_data_with_blank_mc = df_all[~df_all["Excluded"]].copy()
# 7A: Exclude blank-MC planning rows from machine KPIs & standard views
df_data_raw = df_data_with_blank_mc[~df_data_with_blank_mc["Blank MC"]].copy()
st.session_state["df_data_raw"] = df_data_raw
st.session_state["health"] = health
st.session_state["dashboard_ready"] = True

DATA_SIG = compute_bytes_sig(floor_bytes)

# ============================================
# SIDEBAR
# ============================================
with st.sidebar:
    col_logo, col_text = st.columns([1, 2.3], gap="small", vertical_alignment="center")
    with col_logo:
        if os.path.exists("logo.png"):
            st.image("logo.png", use_container_width=True)
        else:
            st.markdown("🏭")
    with col_text:
        st.markdown("### **PLASTIC-3 CONSOLE**")
        st.caption(f"{period['label']} · days 1–{period['last_day']}")
    st.divider()

    nav_choice = st.radio("📍 **Select Module:**", NAV, key="nav_choice")
    st.divider()
    floor_choice = st.radio("🏢 **Floor View:**", ["ALL FLOORS", "FF", "GF"], horizontal=True, key="floor_toggle")
    st.divider()
    hide_zero_runs = st.toggle("🚫 Hide Non-Running Machines", value=True)
    st.divider()

    c = health["counts"]
    if c["errors"]:
        st.error(f"🔴 {c['errors']} error(s) · 🟡 {c['warnings']} warning(s) open")
    elif c["warnings"]:
        st.warning(f"🟡 {c['warnings']} warning(s) open")
    else:
        st.success("🟢 No open data issues")
    st.button("🩺 Open Data Health", use_container_width=True, on_click=go_health, key="sb_health")
    st.divider()

    if st.button("📱 Launch SMS Module", use_container_width=True):
        st.switch_page("pages/sms.py")
    st.divider()
    change_files_button("sidebar")

# ============================================
# STATUS BANNER + COMMON FILTERS
# ============================================
def render_banner(module_key):
    cov = health["coverage"]
    c = health["counts"]
    parts = []
    for fl in sorted(scans):
        ok = int(cov[(cov["Floor"] == fl) & cov["Status"].str.startswith("OK")].shape[0]) if not cov.empty else 0
        parts.append(f"{fl}: {ok}/{period['last_day']} days")
    st.caption(f"📆 **{period['label']}**  ·  " + "  ·  ".join(parts))

    bad = cov[cov["Status"].isin(["Missing", "Unreadable"])] if not cov.empty else cov
    if not bad.empty:
        lst = ", ".join(f"{r.Floor} {r.Date}" for r in bad.itertuples())
        st.error(f"❌ **Missing or unreadable day(s): {lst}.**")
    if c["errors"] or c["warnings"]:
        left, right = st.columns([5, 1.4])
        with left:
            box = st.error if c["errors"] else st.warning
            box(f"🩺 {c['errors']} error(s) and {c['warnings']} warning(s) are still open.")
        with right:
            st.button("Open Data Health", key=f"bn_{module_key}", on_click=go_health, use_container_width=True)
    else:
        st.success("🟢 No open data issues - every day ties to source sheets.")


if floor_choice == "FF" and "ff_bytes" not in st.session_state:
    st.warning("⚠️ **First Floor (FF) file is not uploaded.**")
    st.stop()
if floor_choice == "GF" and "gf_bytes" not in st.session_state:
    st.warning("⚠️ **Ground Floor (GF) file is not uploaded.**")
    st.stop()

df_curr = df_data_raw if floor_choice == "ALL FLOORS" else df_data_raw[df_data_raw["Floor"] == floor_choice].copy()
df_curr_with_blank = df_data_with_blank_mc if floor_choice == "ALL FLOORS" else df_data_with_blank_mc[df_data_with_blank_mc["Floor"] == floor_choice].copy()
# 6A: Active runs include Good > 0 OR Rejections > 0 OR Runtime > 0
df_active = reports.running(df_curr).copy() if hide_zero_runs else df_curr.copy()
QUALITY = exporter.quality_pack(health, floor_choice)
QUALITY_SIG = (
    floor_choice,
    period["label"],
    health["counts"]["errors"],
    health["counts"]["warnings"],
    health["counts"]["reviewed"],
)
BASE_CACHE_KEY = (DATA_SIG, corr_rows_sig, floor_choice)

# ============================================
# MODULE: DAILY DATA
# ============================================
if nav_choice == "📅 Daily Data":
    render_banner("daily")
    all_dates = sort_dates(df_curr["Date"].unique())
    if not all_dates:
        st.info("No data for this floor view.")
        st.stop()

    col_nav1, col_nav2, col_nav3 = st.columns([3.7, 1.1, 1.2])
    with col_nav1:
        daily_mode = st.radio(
            "Daily View Mode:",
            ["📊 Linewise", "🏭 MC Wise", "📏 Sizewise", "📦 Job-Order Wise", "🗺️ Plant Matrix"],
            horizontal=True,
            label_visibility="collapsed",
        )
    with col_nav2:
        selected_date = st.selectbox("Operational Date", all_dates, index=len(all_dates) - 1, label_visibility="collapsed")
    with col_nav3:
        st.button(f"🩺 {health['counts']['open']} open", key="hb_daily", on_click=go_health, use_container_width=True)
    st.divider()

    df_daily_all = df_curr[df_curr["Date"] == selected_date].copy()
    df_daily_raw = df_active[df_active["Date"] == selected_date].copy()

    # 5A: Plant Matrix always shows all registered machines (Active / Scrap Only / Idle)
    if daily_mode == "🗺️ Plant Matrix":
        pm = reports.build_plant_matrix(df_daily_all, floor_choice)
        n_active = int(pm["Status"].str.contains("Active").sum())
        n_scrap = int(pm["Status"].str.contains("Scrap").sum())
        n_idle = int(pm["Status"].str.contains("Idle").sum())
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Registered Machines", f"{len(pm)} MCs")
        c2.metric("🟢 Active Machines", f"{n_active} MCs")
        c3.metric("🟠 Scrap-Only Runs", f"{n_scrap} MCs")
        c4.metric("⚪ Idle Machines", f"{n_idle} MCs")
        st.divider()

        st.markdown(f"### 🗺️ Plant Floor Machine Status Matrix ({selected_date})")
        col_f1, col_f2 = st.columns([1.5, 2.5])
        with col_f1:
            status_filter = st.multiselect(
                "Filter Status:",
                ["🟢 Active", "🟠 Scrap Only", "⚪ Idle", "🟡 Unresolved Active"],
                default=["🟢 Active", "🟠 Scrap Only", "⚪ Idle", "🟡 Unresolved Active"],
                label_visibility="collapsed",
            )
        with col_f2:
            pm_search = st.text_input("Search Matrix", "", placeholder="🔍 Search machine, order, or item...", label_visibility="collapsed", key="pm_search")

        pm_view = pm[pm["Status"].isin(status_filter)].copy()
        if pm_search.strip():
            t = pm_search.strip().lower()
            pm_view = pm_view[
                pm_view["Machine"].str.lower().str.contains(t, regex=False)
                | pm_view["Order Name"].str.lower().str.contains(t, regex=False)
                | pm_view["Item Name"].str.lower().str.contains(t, regex=False)
            ]
        render_table(pm_view, "daily_matrix", f"📥 Export Plant Matrix ({selected_date}) (.xlsx)", f"Plant_Matrix_{selected_date}.xlsx")
        st.stop()

    if df_daily_raw.empty:
        st.info(f"No machine produced on {selected_date} in this view.")
        st.stop()
    df_daily = reports.consolidate_daily_machines(df_daily_raw)

    tot_prod_ton, tot_cap_ton = df_daily["Total Prod Ton"].sum(), df_daily["Weighted Cap Ton"].sum()
    tot_good_pcs, tot_cap_pcs = df_daily["Total Good"].sum(), df_daily["Weighted Cap Pcs"].sum()
    tot_rej, tot_time = df_daily["Total Rejections"].sum(), df_daily["Total Runtime (Hrs)"].sum()
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Prod vs Cap (Tons)", f"{tot_prod_ton:.2f} / {tot_cap_ton:.2f} T", f"Ach: {(tot_prod_ton / tot_cap_ton * 100) if tot_cap_ton > 0 else 0:.2f}%")
    c2.metric("Prod vs Cap (Pieces)", f"{int(round(tot_good_pcs)):,} Pcs", f"Ach: {(tot_good_pcs / tot_cap_pcs * 100) if tot_cap_pcs > 0 else 0:.2f}%")
    c3.metric("Total Rejections", f"{int(round(tot_rej)):,} Pcs", f"Quality Loss: {(tot_rej / tot_good_pcs * 100):.2f}%" if tot_good_pcs > 0 else "0.00%")
    c4.metric("Running Machines", f"{df_daily['Machine'].nunique()} MCs", f"Runtime: {tot_time:.2f} Hrs")
    st.divider()

    if daily_mode == "📊 Linewise":
        st.markdown("### 📈 Line-Wise Performance Summary")
        t = reports.add_total_row(
            reports.compute_line_summary(df_daily_raw),
            "Line Group",
            ["Running MC Qty", "Runtime (Hrs)", "Cap (Pcs)", "Prod (Pcs)", "Cap (Ton)", "Prod (Ton)"],
            [],
        )
        render_table(t, "daily_line", "📥 Export Daily Line Summary (.xlsx)", "Daily_Line_Summary.xlsx")

    elif daily_mode == "🏭 MC Wise":
        st.markdown("### 🏭 Consolidated Machine Performance")
        t = reports.add_total_row(
            df_daily,
            "Machine",
            ["Shift A Good", "Shift B Good", "Total Good", "Total Rejections", "Shift A Runtime", "Shift B Runtime",
             "Total Runtime (Hrs)", "Weighted Cap Pcs", "Weighted Cap Ton", "Total Prod Ton"],
            ["CT", "Cavity"],
            weight_col="Total Runtime (Hrs)",
        )
        render_table(t, "daily_mc", "📥 Export Daily Machine Summary (.xlsx)", "Daily_Machine_Summary.xlsx")

        # 4A: Mixed Machine Postmortem Breakdown (Inside Story)
        mixed_df = df_daily[df_daily["Is Mixed"]].copy()
        if not mixed_df.empty:
            st.divider()
            st.markdown(f"#### 🔍 Inspect Mixed Machine Breakdown (Inside Story — {len(mixed_df)} Mixed Machine(s))")
            col_mx1, col_mx2 = st.columns([2.2, 1.5])
            mixed_keys = [f"{r['Floor']} | {r['Machine']}" for _, r in mixed_df.sort_values(["Floor", "Machine"]).iterrows()]
            with col_mx2:
                show_all_mixed = st.toggle("Show All Mixed Machines Together", value=False, key="show_all_mixed_toggle")
            with col_mx1:
                if show_all_mixed:
                    sel_mx = "ALL"
                    st.caption(f"Showing run-by-run breakdown for all {len(mixed_keys)} mixed machines on {selected_date}.")
                else:
                    sel_mx = st.selectbox("Select Mixed Machine to Inspect:", mixed_keys, key="sel_mixed_mc")

            df_mx = reports.build_mixed_machine_breakdown(df_daily_raw, sel_mx)
            if not df_mx.empty:
                df_mx_tot = reports.add_total_row(
                    df_mx,
                    "Machine",
                    ["Shift A Good", "Shift B Good", "Total Good", "Total Rejections", "Runtime (Hrs)", "Daily Cap (Pcs)", "Daily Prod (Ton)"],
                    ["CT", "Cavity"],
                    weight_col="Runtime (Hrs)",
                )
                mx_file = f"Mixed_Breakdown_{selected_date}_{'ALL' if sel_mx == 'ALL' else sel_mx.replace(' | ', '_')}.xlsx"
                render_table(df_mx_tot, "daily_mc_mixed", "📥 Export Mixed Machine Breakdown (.xlsx)", mx_file)

    elif daily_mode == "📏 Sizewise":
        st.markdown("### 📏 Machine Size Summary")
        t = reports.add_size_total_row(reports.compute_size_summary(df_daily_raw, mode="daily"))
        render_table(t, "daily_size", "📥 Export Daily Size Summary (.xlsx)", "Daily_Size_Summary.xlsx")

    elif daily_mode == "📦 Job-Order Wise":
        st.markdown("### 📦 Active Orders Run On Selected Date")
        col_top1, col_top2 = st.columns([1.2, 2.5])
        job_day = reports.build_job_daily(df_daily_raw)
        with col_top2:
            term = st.text_input("Search Daily Orders", "", placeholder="🔍 Search...", label_visibility="collapsed", key="search_daily_job")
        job_day = search_filter(job_day, term)
        t = reports.add_total_row(
            job_day,
            "Order Name",
            ["Demand Qty", "Total Good", "Total Prod Ton", "Running Molds", "Daily Cap (Pcs)", "Daily Prod (Pcs)",
             "Daily Cap (Ton)", "Daily Prod (Ton)", "Daily Runtime (Hrs)"],
            [],
        )
        render_table(t, "daily_job", "📥 Export Daily Active Job Summary (.xlsx)", "Daily_Job_Summary.xlsx", selector_slot=col_top1)

# ============================================
# MODULE: AS OF (MTD)
# ============================================
elif nav_choice == "📊 As of Data (MTD)":
    render_banner("mtd")
    all_dates = sort_dates(df_curr["Date"].unique())
    if not all_dates:
        st.info("No data for this floor view.")
        st.stop()

    col1, col2, col3 = st.columns([3.5, 1.2, 1.3])
    with col1:
        mtd_mode = st.radio("As-Of View Mode:", ["📊 Linewise", "📏 Sizewise", "📦 Job-Order Wise"], horizontal=True, label_visibility="collapsed")
    with col2:
        as_of_date = st.selectbox("As-Of Cutoff Date", all_dates, index=len(all_dates) - 1, label_visibility="collapsed")
    with col3:
        st.button(f"🩺 {health['counts']['open']} open", key="hb_mtd", on_click=go_health, use_container_width=True)
    st.divider()

    cutoff = to_obj(as_of_date)
    df_mtd = df_active[df_active["DateObj"] <= cutoff].copy()
    df_mtd_full = df_curr[df_curr["DateObj"] <= cutoff].copy()
    run_mtd = reports.running(df_mtd)
    tot_prod, tot_cap = df_mtd["Total Prod Ton"].sum(), df_mtd["Weighted Cap Ton"].sum()
    tot_good, tot_cap_pcs = df_mtd["Total Good"].sum(), df_mtd["Weighted Cap Pcs"].sum()
    cum_mc_days = run_mtd.groupby("Date")["Machine"].nunique().sum() if not run_mtd.empty else 0

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Cumulative Tonnage", f"{tot_prod:.2f} T", f"Cap: {tot_cap:.2f} T")
    c2.metric("Cumulative Pieces", f"{int(round(tot_good)):,} Pcs", f"Cap: {int(round(tot_cap_pcs)):,} Pcs")
    c3.metric("Achievement Rate", f"{(tot_prod / tot_cap * 100) if tot_cap > 0 else 0:.2f}%")
    c4.metric("Cumulative MC-Days", f"{int(cum_mc_days)} MC-Days", f"Runtime: {df_mtd['Total Runtime (Hrs)'].sum():.2f} Hrs")
    st.divider()

    if mtd_mode == "📊 Linewise":
        st.markdown(f"### 📈 Line-Wise Summary (As of {as_of_date})")
        t = reports.add_total_row(
            reports.compute_line_summary_mtd(df_mtd),
            "Line Group",
            ["Running MC Qty", "Runtime (Hrs)", "Cap (Pcs)", "Prod (Pcs)", "Cap (Ton)", "Prod (Ton)"],
            [],
        )
        render_table(t, "mtd_line", "📥 Export As-Of Line Summary (.xlsx)", "AsOf_Line_Summary.xlsx")

    elif mtd_mode == "📏 Sizewise":
        st.markdown(f"### 📏 Machine Size Summary (As of {as_of_date})")
        t = reports.add_size_total_row(reports.compute_size_summary(df_mtd, mode="as_of"))
        render_table(t, "mtd_size", "📥 Export As-Of Size Summary (.xlsx)", "AsOf_Size_Summary.xlsx")

    elif mtd_mode == "📦 Job-Order Wise":
        st.markdown(f"### 📦 Master Order Completion Summary (As of {as_of_date})")
        df_job = cached_job_mtd(BASE_CACHE_KEY, as_of_date, df_mtd_full)
        if df_job.empty:
            st.info("No active or completed job orders logged.")
        else:
            sum_cols = ["Order Qty", "Due Production", "As of Production", "Total Prod Ton", "Total Runtime (Hrs)", "Last Day Cap (Pcs)", "Last Day Output (Pcs)"]
            tab_a, tab_d = st.tabs([
                f"🔄 Active Orders ({int((~df_job['Is Completed']).sum())})",
                f"✅ Completed Orders ({int(df_job['Is Completed'].sum())})",
            ])
            for tab, done, label, skey in [(tab_a, False, "Active", "mtd_job_active"), (tab_d, True, "Completed", "mtd_job_done")]:
                with tab:
                    top1, top2 = st.columns([1.2, 2.5])
                    sub = df_job[df_job["Is Completed"] == done].copy()
                    with top2:
                        term = st.text_input(f"Search {label} Orders", "", placeholder="🔍 Search...", label_visibility="collapsed", key=f"search_{skey}")
                    sub = search_filter(sub, term)
                    if sub.empty:
                        st.info(f"No {label.lower()} job orders.")
                        continue
                    t = reports.add_total_row(sub, "Order Name", sum_cols, [])
                    render_table(t, skey, f"📥 Export {label} MTD Job Summary (.xlsx)", f"{label}_MTD_Job_Summary.xlsx", selector_slot=top1)

# ============================================
# MODULE: JOB ORDER ANALYSIS
# ============================================
elif nav_choice == "📦 Job Order Analysis":
    render_banner("job")
    col_hdr, col_opt = st.columns([2.6, 1.4])
    with col_hdr:
        st.markdown("### 📦 Job Order Lifecycle & Full Period Analysis")
    with col_opt:
        blank_cnt = int(df_curr_with_blank["Blank MC"].sum())
        include_blank_mc = st.toggle(
            f"Include Unassigned Planning Rows ({blank_cnt})",
            value=False,
            help="7A: Blank MC SL rows are excluded from machine KPIs; toggle ON to include them in Job Order Analysis.",
            key="jo_inc_blank",
        )

    df_jo_source = df_curr_with_blank if include_blank_mc else df_curr
    jo_cache_key = (BASE_CACHE_KEY, include_blank_mc)

    # M1: Cached Master Job Order Export (runs once per upload/filter — 0s on dropdown changes)
    all_items_m1, all_rollup_m1 = cached_all_orders_master(jo_cache_key, df_jo_source)
    if not all_items_m1.empty:
        with st.container():
            m_c1, m_c2 = st.columns([2.8, 1.6], vertical_alignment="center")
            with m_c1:
                st.caption(
                    f"📊 **All-Orders Snapshot ({floor_choice}):** {len(all_rollup_m1):,} Job Orders · "
                    f"{len(all_items_m1):,} Items · Total Demand: **{int(all_items_m1['Demand Qty'].sum()):,} Pcs** · "
                    f"Produced: **{int(all_items_m1['Total Produced (Pcs)'].sum()):,} Pcs** · "
                    f"Remaining Due: **{int(all_items_m1['Remaining Due'].sum()):,} Pcs**"
                )
            with m_c2:
                m1_bytes = cached_m1_workbook(jo_cache_key, QUALITY_SIG, all_items_m1, all_rollup_m1, QUALITY)
                date_tag = datetime.now().strftime("%Y%m%d_%H%M")
                st.download_button(
                    "📥 Export Master Job Orders — All Orders (.xlsx)",
                    m1_bytes,
                    f"Plastic3_{floor_choice}_{date_tag}_Master_Job_Orders.xlsx",
                    XLSX_MIME,
                    type="primary",
                    use_container_width=True,
                    key="dl_master_job_orders_m1",
                )
    st.divider()

    orders = sorted({str(o).strip() for o in df_jo_source["Order Name"].dropna().unique() if str(o).strip()})
    if not orders:
        st.info("No Job Orders found.")
        st.stop()

    cs1, cs2 = st.columns([2.5, 1.5])
    with cs1:
        sel_order = st.selectbox("🔍 **Search & Select Job Order:**", orders, key="sel_job_analysis_order")
    df_ord = df_jo_source[df_jo_source["Order Name"] == sel_order].copy()
    with cs2:
        st.markdown("<div style='margin-top: 1.6rem;'></div>", unsafe_allow_html=True)
        floors_present = "+".join(sorted(df_ord["Floor"].unique()))
        st.markdown(f"**Customer:** `{df_ord['Customer'].iloc[0]}` &nbsp;|&nbsp; **Floors:** `{floors_present}`")

    items = reports.build_order_items(df_ord, sel_order)
    tot_dem = int(items["Demand Qty"].sum())
    tot_prod = int(items["Total Produced (Pcs)"].sum())
    tot_due = int(items["Remaining Due"].sum())
    k1, k2, k3, k4 = st.columns(4)
    k1.metric("Total Order Demand", f"{tot_dem:,} Pcs")
    k2.metric("Produced to Date", f"{tot_prod:,} Pcs", f"{items['Total Produced (Ton)'].sum():.2f} Tons")
    k3.metric("Remaining Due Balance", f"{tot_due:,} Pcs")
    k4.metric("Order Fulfillment", f"{(tot_prod / tot_dem * 100) if tot_dem > 0 else 0:.2f}%", "Overall Progress")

    st.markdown("#### 📋 Items Under This Job Order")
    default_cols = ["Job Order", "Acc Code", "Item Name", "Color", "Floors", "Demand Qty", "Total Produced (Pcs)", "Remaining Due", "Fulfillment %", "Status"]
    t = reports.add_total_row(
        items.drop(columns=["_GrpKey"]),
        "Item Name",
        ["Demand Qty", "Total Produced (Pcs)", "Remaining Due", "Total Produced (Ton)", "Total Runtime (Hrs)"],
        [],
    )
    render_table(t, "job_analysis_items", f"📥 Export {sel_order} Item Summary (.xlsx)", f"JobOrder_{sel_order}_Items.xlsx", default_cols=default_cols)

    st.divider()
    st.markdown("#### 🔬 Item & Color Daily Run Lifecycle & Machine Allocations")
    items["Display Label"] = items["Item Name"] + " [" + items["Color"] + "] (Acc: " + items["Acc Code"].astype(str) + ")"
    sel_item_label = st.selectbox("Select Item to Inspect Daily Production Timeline:", items["Display Label"].tolist(), key="sel_job_item_inspect")
    meta = items[items["Display Label"] == sel_item_label].iloc[0]

    col_m1, col_m2, col_m3, col_m4 = st.columns(4)
    col_m1.caption(f"**Item Demand:** {int(meta['Demand Qty']):,} Pcs ({meta['Floors']})")
    col_m2.caption(f"**Unit Weight:** {meta['Unit Wt (kg)']:.4f} kg")
    col_m3.caption(f"**Max Cavity / Latest CT:** {meta['Cavity']:.0f} Cav / {meta['CT']:.1f} s")
    col_m4.caption(f"**Status:** {meta['Status']}")

    item_runs = reports.filter_order_rows_for_item(df_ord, meta["_GrpKey"])
    tl = reports.build_item_timeline(item_runs, meta["Demand Qty"])
    if tl.empty:
        st.info("No active production runs logged in this period for this item.")
    else:
        tl_tot = reports.add_total_row(
            tl,
            "Date",
            ["Shift A Good (Pcs)", "Shift B Good (Pcs)", "Day Output (Pcs)", "Rejections (Pcs)", "Day Output (Ton)", "Runtime (Hrs)"],
            [],
        )
        render_table(tl_tot, "job_timeline", f"📥 Export {sel_order} Timeline (.xlsx)", f"JobOrder_{sel_order}_Timeline.xlsx")

# ============================================
# MODULE: SHIFTWISE DATA (9A: Analytics + WhatsApp Brief)
# ============================================
elif nav_choice == "🌗 Shiftwise Data":
    render_banner("shift")
    st.markdown("### 🌗 Shiftwise Production Analytics & Handover Brief")

    tab_perf, tab_wa = st.tabs(["📊 Shift Performance & Daily Log", "📱 WhatsApp Handover Brief"])

    with tab_perf:
        a_ton, a_good, a_rej, a_hrs = (
            df_active["Shift A Prod Ton"].sum(),
            df_active["Shift A Good"].sum(),
            df_active["Shift A Rej"].sum(),
            df_active["Shift A Runtime"].sum(),
        )
        b_ton, b_good, b_rej, b_hrs = (
            df_active["Shift B Prod Ton"].sum(),
            df_active["Shift B Good"].sum(),
            df_active["Shift B Rej"].sum(),
            df_active["Shift B Runtime"].sum(),
        )

        c1, c2 = st.columns(2)
        with c1:
            st.markdown("#### ☀️ Shift A (Day Shift)")
            ka1, ka2 = st.columns(2)
            ka1.metric("Day Shift Tonnage", f"{a_ton:.2f} T", f"Runtime: {a_hrs:.1f} Hrs")
            ka2.metric("Day Shift Output", f"{int(round(a_good)):,} Pcs", f"Rej: {int(round(a_rej)):,} Pcs")
        with c2:
            st.markdown("#### 🌙 Shift B (Night Shift)")
            kb1, kb2 = st.columns(2)
            kb1.metric("Night Shift Tonnage", f"{b_ton:.2f} T", f"Runtime: {b_hrs:.1f} Hrs")
            kb2.metric("Night Shift Output", f"{int(round(b_good)):,} Pcs", f"Rej: {int(round(b_rej)):,} Pcs")

        st.divider()
        shift_daily = reports.build_shift_daily(df_active)
        if shift_daily.empty:
            st.info("No shift data available for this floor view.")
        else:
            fig_shift = px.bar(
                shift_daily,
                x="Date",
                y=["Shift A Prod Ton", "Shift B Prod Ton"],
                title=f"Daily Shift Comparison — Tonnage ({floor_choice})",
                barmode="group",
                color_discrete_sequence=["#f59e0b", "#0f172a"],
            )
            st.plotly_chart(fig_shift, use_container_width=True)

            st.markdown("#### 📋 Daily Shiftwise Production Log")
            shift_tot = reports.add_total_row(
                shift_daily,
                "Date",
                ["Shift A Good", "Shift B Good", "Shift A Rej", "Shift B Rej",
                 "Shift A Runtime", "Shift B Runtime", "Shift A Prod Ton", "Shift B Prod Ton"],
                [],
            )
            render_table(shift_tot, "daily_shift", "📥 Export Daily Shiftwise Log (.xlsx)", "Daily_Shiftwise_Log.xlsx")

    with tab_wa:
        st.markdown("#### 📱 Shift-Handover WhatsApp Brief Generator")
        st.caption("Copy-paste this formatted brief directly into the plant supervisor WhatsApp group.")
        wa_dates = sort_dates(df_curr["Date"].unique())
        if not wa_dates:
            st.info("No dates available for this floor view.")
        else:
            sel_shift_date = st.selectbox(
                "Select Date for WhatsApp Brief:",
                wa_dates,
                index=len(wa_dates) - 1,
                key="brief_date",
            )
            df_brief = df_curr[df_curr["Date"] == sel_shift_date]
            df_brief_run = reports.running(df_brief)

            s_a_ton = df_brief["Shift A Prod Ton"].sum()
            s_b_ton = df_brief["Shift B Prod Ton"].sum()
            s_a_pcs = df_brief["Shift A Good"].sum()
            s_b_pcs = df_brief["Shift B Good"].sum()
            tot_rej = df_brief["Total Rejections"].sum()
            running_mcs = df_brief_run["Machine"].nunique()

            whatsapp_text = f"""🏭 *PLASTIC-3 SHIFT PRODUCTION BRIEF*
📅 *Date:* {sel_shift_date}
🏢 *Floor:* {floor_choice}
⚙️ *Active Machines:* {running_mcs} MCs

☀️ *Shift A (Day):*
- Output: {int(round(s_a_pcs)):,} Pcs ({s_a_ton:.2f} Tons)

🌙 *Shift B (Night):*
- Output: {int(round(s_b_pcs)):,} Pcs ({s_b_ton:.2f} Tons)

📊 *Summary:*
- Total Production: {(s_a_ton + s_b_ton):.2f} Tons
- Total Good Output: {int(round(s_a_pcs + s_b_pcs)):,} Pcs
- Total Rejections: {int(round(tot_rej)):,} Pcs

_Generated via Plastic-3 Operations Console_"""

            st.text_area("WhatsApp Message Preview (Select & Copy):", whatsapp_text, height=250)

# ============================================
# MODULE: MONTHLY MASTER EXPORT
# ============================================
elif nav_choice == "📑 Monthly Master Export":
    render_banner("master")
    st.markdown("### 📑 Monthly Master Production Ledger (`Details.xlsx`)")
    st.divider()

    master = exporter.master_frame(df_curr)
    c1, c2, c3 = st.columns(3)
    c1.metric("Active Runs Logged", f"{len(master):,} Records")
    c2.metric("Total Monthly Good", f"{int(round(master['T-Good'].sum())):,} Pcs")
    c3.metric("Total Monthly Tonnage", f"{master['Total Prod Ton'].sum():.2f} Tons")
    st.divider()

    xbytes, nrows = cached_master_details(BASE_CACHE_KEY, QUALITY_SIG, df_curr, QUALITY)
    date_tag = datetime.now().strftime("%Y%m%d_%H%M")
    master_dl_name = f"Plastic3_{floor_choice}_{date_tag}_Monthly_Master_Details.xlsx"
    st.download_button("📥 Export Monthly Master Production (Details.xlsx)", xbytes, master_dl_name, XLSX_MIME, use_container_width=True)

# ============================================
# MODULE: DATA HEALTH (Batch Suggestions + Fix Rows)
# ============================================
elif nav_choice == HEALTH_NAV:
    st.markdown("### 🩺 Data Health & Corrections")
    c = health["counts"]
    cov, rc = health["coverage"], health["recon"]
    ok_days = int(rc["Check"].eq("OK").sum()) if (not rc.empty and "Check" in rc.columns) else 0
    k1, k2, k3, k4 = st.columns(4)
    k1.metric("🔴 Open errors", c["errors"])
    k2.metric("🟡 Open warnings", c["warnings"])
    k3.metric("✅ Reviewed", c["reviewed"])
    k4.metric("Days tying to sheet", f"{ok_days} / {len(rc)}")
    st.divider()

    ri = health["row_issues"]
    unresolved = ri[(ri["Category"] == "Machine name") & (ri["Status"] == "Open")] if not ri.empty else pd.DataFrame()

    if not unresolved.empty:
        st.markdown("##### ⚡ Batch Machine Suggestions")
        high_conf = []
        for _, r in unresolved.iterrows():
            sugg_mc, conf, _ = ingest.suggest_machine_fix(df_all, r["Key"])
            if conf == "High":
                high_conf.append((r["Key"], r["Order"], r["Item"], sugg_mc))
        if high_conf:
            if st.button(f"⚡ Accept All High-Confidence Suggestions ({len(high_conf)} items)", type="primary"):
                corr = st.session_state["corrections"]
                for key, order, item, sugg_mc in high_conf:
                    corr["rows"].setdefault(key, {}).update({"mc_sl": sugg_mc, "sig": f"{order}|{item}"})
                st.session_state["corrections"] = corr
                st.success(f"Applied {len(high_conf)} suggestions successfully!")
                st.rerun()

    t_cov, t_rec, t_fix, t_notes, t_file = st.tabs(["🗓 Coverage", "⚖️ Reconciliation", "🛠 Fix Rows", "📋 Sheets & Notes", "💾 Corrections File"])

    with t_cov:
        st.markdown("##### Expected: every day from 1 to latest date")
        rows = []
        for d in range(1, period["last_day"] + 1):
            ds = datetime(period["year"], period["month"], d).strftime("%d-%m-%Y")
            row = {"Date": ds}
            for fl in sorted(scans):
                m = cov[(cov["Floor"] == fl) & (cov["Date"] == ds)]
                row[f"{fl} Status"] = m.iloc[0]["Status"] if not m.empty else "Missing"
            rows.append(row)
        st.dataframe(pd.DataFrame(rows), hide_index=True, use_container_width=True)

    with t_rec:
        st.markdown("##### Reconciliation: Sheet vs Report")
        if not rc.empty:
            st.dataframe(rc, hide_index=True, use_container_width=True)

    with t_fix:
        st.markdown("##### Unresolved Machine Audit & Smart Suggestions")
        if unresolved.empty:
            st.success("🟢 No unresolved machine names found!")
        else:
            for _, r in unresolved.iterrows():
                key = r["Key"]
                row_matches = df_all[df_all["Row Key"] == key]
                if row_matches.empty:
                    continue
                row_data = row_matches.iloc[0]

                col_a, col_b, col_c = st.columns([2, 3, 2])
                with col_a:
                    st.markdown(f"**Date:** {r['Date']}\n\n**Excel Row:** {r['Src Row']}\n\n**Typed:** `{row_data['MC Used']}`")
                with col_b:
                    sugg_mc, conf, reason = ingest.suggest_machine_fix(df_all, key)
                    st.markdown(f"**Order/Item:** {r['Order']} / {r['Item']}\n\n💡 **Suggestion:** `{sugg_mc}` (*{conf}*)\n*{reason}*")
                with col_c:
                    if st.button(f"✅ Accept `{sugg_mc}`", key=f"acc_{key}", use_container_width=True):
                        corr = st.session_state["corrections"]
                        corr["rows"].setdefault(key, {}).update({"mc_sl": sugg_mc, "sig": f"{r['Order']}|{r['Item']}"})
                        st.session_state["corrections"] = corr
                        st.rerun()
                    if st.button("🗑️ Exclude Row", key=f"exc_{key}", use_container_width=True):
                        corr = st.session_state["corrections"]
                        corr["rows"].setdefault(key, {}).update({"exclude": True, "sig": f"{r['Order']}|{r['Item']}"})
                        st.session_state["corrections"] = corr
                        st.rerun()
                st.divider()

        st.dataframe(ri, use_container_width=True, hide_index=True)

    with t_notes:
        st.markdown("##### Sheet Notes & Audit Logs")
        if not health["sheets"].empty:
            st.dataframe(health["sheets"], hide_index=True, use_container_width=True)

    with t_file:
        st.markdown("##### Corrections File Manager")
        payload = json.dumps(st.session_state["corrections"], indent=2)
        st.download_button("📥 Download corrections (.json)", payload, f"corrections_{period['year']}-{period['month']:02d}.json", "application/json")
