"""
ingest.py  -  Ultra-fast FF / GF daily production workbook reader that NEVER fails silently.

Engine priority (automatic):
1. python-calamine (Rust Excel parser, if installed) -> ~0.5s for 50 sheets
2. Native C-compiled zipfile + xml.etree.ElementTree (.xlsx) -> ~3-5s for 50 sheets, immune to corrupt AutoFilter XML
3. pandas / openpyxl fallback (for legacy .xls or non-standard workbooks)
"""
import io
import json
import re
import zipfile
import xml.etree.ElementTree as ET
from datetime import datetime

import numpy as np
import pandas as pd

from chess import consolidate_chess_family_mold, is_chess_item  # noqa: F401
from config import EXCEL_SIZES, SORTED_SIZES, get_size_from_position, resolve_machine_info

try:
    import python_calamine as _calamine
except ImportError:
    _calamine = None

ERROR, WARN, INFO = "Error", "Warning", "Info"

_DATE_RE = re.compile(r"(?<!\d)(\d{1,2})[-/._\s](\d{1,2})[-/._\s](\d{4}|\d{2})(?!\d)")
_QUARANTINE = ("util", "handover", "inventory", "inv", "pf", "rel", "sheet", "schedule", "need", "pet", "inj")
_WS_RE = re.compile(r"\s+")


def _scan_names(names):
    out = []
    for pos, name in enumerate(names):
        s = str(name).replace("\xa0", " ").strip()
        rec = {"pos": pos, "name": name, "date": None, "residual": "", "rkey": "", "kind": "non_date", "note": ""}
        m = _DATE_RE.search(s)
        if m:
            d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
            if y < 100:
                y += 2000
            try:
                if not 2000 <= y <= 2099:
                    raise ValueError("year")
                dt = datetime(y, mo, d)
            except ValueError:
                rec.update(kind="invalid_date", note=f"Tab '{s}' looks like a date but is not a valid calendar date")
            else:
                residual = (s[: m.start()] + " " + s[m.end():]).strip()
                rkey = re.sub(r"[\W_]+", "", residual).lower()
                if rkey == "":
                    kind = "date"
                elif any(k in residual.lower() for k in _QUARANTINE):
                    kind = "quarantined"
                else:
                    kind = "variant"
                rec.update(date=dt, residual=residual, rkey=rkey, kind=kind)
        out.append(rec)
    return out


# ============================================
# FAST .XLSX XML ENGINE (0.005s scan, ~3-5s 50-sheet parse)
# ============================================
def _is_zip(file_bytes):
    return len(file_bytes) >= 4 and file_bytes[:2] == b"PK"


def _fast_xlsx_sheet_names(file_bytes):
    with zipfile.ZipFile(io.BytesIO(file_bytes)) as zf:
        root = ET.fromstring(zf.read("xl/workbook.xml"))
    names = []
    for elem in root.iter():
        if elem.tag.endswith("}sheet") or elem.tag == "sheet":
            n = elem.attrib.get("name")
            if n is not None:
                names.append(n)
    return names


def scan_workbook(file_bytes):
    """Extracts sheet names in ~2ms via workbook.xml (no full workbook load)."""
    if _is_zip(file_bytes):
        try:
            names = _fast_xlsx_sheet_names(file_bytes)
            if names:
                return _scan_names(names)
        except Exception:
            pass
    if _calamine is not None:
        try:
            wb = _calamine.CalamineWorkbook.from_filelike(io.BytesIO(file_bytes))
            return _scan_names(wb.sheet_names)
        except Exception:
            pass
    xls = pd.ExcelFile(io.BytesIO(file_bytes))
    return _scan_names(xls.sheet_names)


def _col_idx(ref):
    col = 0
    for ch in ref:
        o = ord(ch)
        if 65 <= o <= 90:
            col = col * 26 + (o - 64)
        else:
            break
    return col - 1


def _make_unique_headers(raw_hdr):
    """Matches pandas duplicate column naming (Col, Col.1, Col.2) and Unnamed: i."""
    counts = {}
    out = []
    for idx, v in enumerate(raw_hdr):
        if v is None or (isinstance(v, float) and np.isnan(v)) or str(v) == "":
            base = f"Unnamed: {idx}"
        else:
            base = str(v)
        n = counts.get(base, 0)
        counts[base] = n + 1
        out.append(base if n == 0 else f"{base}.{n}")
    return out


class _FastXlsxReader:
    """Streams only requested sheets directly from .xlsx XML, bypassing styles & corrupt AutoFilters."""
    def __init__(self, file_bytes):
        self._zf = zipfile.ZipFile(io.BytesIO(file_bytes))
        self._names_set = set(self._zf.namelist())
        self.sheet_names = []
        self._name_to_path = {}
        self._shared = None

        wb_root = ET.fromstring(self._zf.read("xl/workbook.xml"))
        rel_root = ET.fromstring(self._zf.read("xl/_rels/workbook.xml.rels"))
        rid_to_target = {}
        for rel in rel_root:
            rid = rel.attrib.get("Id")
            tgt = rel.attrib.get("Target", "").lstrip("/")
            if tgt.startswith("../"):
                tgt = tgt[3:]
            if not tgt.startswith("xl/"):
                tgt = "xl/" + tgt
            rid_to_target[rid] = tgt

        for elem in wb_root.iter():
            if elem.tag.endswith("}sheet") or elem.tag == "sheet":
                name = elem.attrib.get("name")
                rid = None
                for k, v in elem.attrib.items():
                    if k.endswith("}id") or k == "r:id":
                        rid = v
                        break
                if name is not None:
                    self.sheet_names.append(name)
                    if rid in rid_to_target:
                        self._name_to_path[name] = rid_to_target[rid]

    def _load_shared_strings(self):
        if self._shared is not None:
            return self._shared
        shared = []
        if "xl/sharedStrings.xml" in self._names_set:
            with self._zf.open("xl/sharedStrings.xml") as f:
                for event, elem in ET.iterparse(f, events=("end",)):
                    if elem.tag.endswith("}si") or elem.tag == "si":
                        texts = [
                            te.text for te in elem.iter()
                            if (te.tag.endswith("}t") or te.tag == "t") and te.text
                        ]
                        shared.append("".join(texts))
                        elem.clear()
        self._shared = shared
        return shared

    def read_sheet_rows(self, sheet_name):
        path = self._name_to_path.get(sheet_name)
        if not path or path not in self._names_set:
            raise ValueError(f"Worksheet XML not found for '{sheet_name}'")
        shared = self._load_shared_strings()
        n_shared = len(shared)
        rows = []
        max_col = 0
        seq_row = 0

        with self._zf.open(path) as f:
            for event, elem in ET.iterparse(f, events=("end",)):
                tag = elem.tag
                if tag.endswith("}row") or tag == "row":
                    r_attr = elem.attrib.get("r")
                    r_num = int(r_attr) if r_attr else (seq_row + 1)
                    seq_row = r_num
                    row_vals = {}
                    seq_col = 0
                    for c in elem:
                        ctag = c.tag
                        if not (ctag.endswith("}c") or ctag == "c"):
                            continue
                        ref = c.attrib.get("r")
                        if ref:
                            c_idx = _col_idx(ref)
                            seq_col = c_idx + 1
                        else:
                            c_idx = seq_col
                            seq_col += 1
                        t = c.attrib.get("t", "")
                        val = None
                        if t == "inlineStr":
                            texts = [
                                te.text for te in c.iter()
                                if (te.tag.endswith("}t") or te.tag == "t") and te.text
                            ]
                            val = "".join(texts) if texts else None
                        else:
                            v_el = None
                            for ch in c:
                                if ch.tag.endswith("}v") or ch.tag == "v":
                                    v_el = ch
                                    break
                            if v_el is not None and v_el.text is not None:
                                txt = v_el.text
                                if t == "s":
                                    idx = int(txt)
                                    val = shared[idx] if 0 <= idx < n_shared else None
                                elif t == "b":
                                    val = (txt == "1")
                                elif t == "e":
                                    val = None
                                elif t == "str":
                                    val = txt
                                else:
                                    try:
                                        fv = float(txt)
                                        val = int(fv) if fv.is_integer() else fv
                                    except ValueError:
                                        val = txt
                        if val is not None:
                            row_vals[c_idx] = val
                            if c_idx + 1 > max_col:
                                max_col = c_idx + 1
                    if row_vals:
                        rows.append((r_num, row_vals))
                    elem.clear()
        return rows, max_col

    def close(self):
        self._zf.close()


def _rows_to_df(rows, max_col, sheet_name):
    """Converts sparse (excel_row_num, {col_idx: val}) rows into a DataFrame with exact Src Row."""
    notes = []
    if not rows or max_col == 0:
        return None, 0, [(ERROR, "Header", f"Tab '{str(sheet_name).strip()}': sheet is empty - tab NOT read")]

    hdr_pos = None
    for idx, (r_num, r_dict) in enumerate(rows):
        if r_num > 25:
            break
        ks = {_key(v) for v in r_dict.values() if v is not None}
        if "mcsl" in ks and "ordername" in ks:
            hdr_pos = idx
            break

    if hdr_pos is None:
        return None, 0, [(ERROR, "Header", f"Tab '{str(sheet_name).strip()}': no 'MC SL' / 'Order Name' header row found in the first 25 rows - tab NOT read")]

    hdr_rnum, hdr_dict = rows[hdr_pos]
    if hdr_rnum > 1:
        notes.append((INFO, "Header", f"Tab '{str(sheet_name).strip()}': header found on Excel row {hdr_rnum}"))

    raw_hdr = [hdr_dict.get(c) for c in range(max_col)]
    col_names = _make_unique_headers(raw_hdr)

    data_rows = rows[hdr_pos + 1:]
    if not data_rows:
        df = pd.DataFrame(columns=col_names)
        df["Src Row"] = pd.Series(dtype="int64")
        return df, hdr_rnum - 1, notes

    n = len(data_rows)
    src_rows = np.empty(n, dtype=np.int64)
    col_lists = [[None] * n for _ in range(max_col)]
    for i, (r_num, r_dict) in enumerate(data_rows):
        src_rows[i] = r_num
        for c_idx, val in r_dict.items():
            if c_idx < max_col:
                col_lists[c_idx][i] = val

    data_dict = {col_names[c]: col_lists[c] for c in range(max_col)}
    data_dict["Src Row"] = src_rows
    df = pd.DataFrame(data_dict)
    return df, hdr_rnum - 1, notes


def _calamine_sheet_to_df(cal_wb, name):
    raw_rows = cal_wb.get_sheet_by_name(name).to_python()
    rows = []
    max_col = 0
    for r_i, r in enumerate(raw_rows, 1):
        d = {}
        for c_i, v in enumerate(r):
            if v is not None and v != "":
                d[c_i] = v
                if c_i + 1 > max_col:
                    max_col = c_i + 1
        if d:
            rows.append((r_i, d))
    return _rows_to_df(rows, max_col, name)


def choose_period(scans):
    dates = []
    for sc in scans.values():
        dates += [r["date"] for r in sc if r["kind"] in ("date", "variant")]
    if not dates:
        return None
    latest = max(dates)
    earlier = sorted({d for d in dates if d < latest})
    gap = (latest - earlier[-1]).days if earlier else 0
    return {
        "year": latest.year, "month": latest.month, "last_day": latest.day,
        "latest": latest, "gap_days": gap, "gap_prev": earlier[-1] if earlier else None,
        "label": latest.strftime("%B %Y"),
    }


def _key(h):
    s = str(h).replace("\xa0", " ")
    s = _WS_RE.sub(" ", s).strip().lower()
    return re.sub(r"[^a-z0-9.]", "", s)


_EXACT = {
    "mcsl": "MC SL", "ordername": "Order Name", "acccode": "Acc Code", "itemname": "Item Name",
    "unitwt": "Unit Wt", "cavity": "Cavity", "ct": "CT", "demand": "Demand",
    "uptoprod": "Up to Prod", "lastdayprod": "Last Day Prod",
    "tcounter": "T Counter", "counter": "Counter", "totalcounterb": "Total Counter B", "counterb": "Counter B",
    "agood": "A Good", "bgood": "B Good", "prodton": "Prod Ton A", "prodtonb": "Prod Ton B",
}
REQUIRED = ["MC SL", "Order Name", "Item Name", "Cavity", "CT", "A Good", "B Good"]
OVERRUN_MINOR_LIMIT = 13.0
STRICT_NUM = ["A Good", "B Good", "CT", "Cavity", "Unit Wt"]
SOFT_NUM = ["A Rej", "B Rej", "A Counter", "B Counter"]
LEDGER_NUM = ["Demand", "Up to Prod", "Due Prev", "Due Present", "Last Day Prod"]
_FIELD_OVERRIDE = {"A Good": "a_good", "B Good": "b_good", "CT": "ct", "Cavity": "cavity", "Unit Wt": "unit_wt", "A Rej": "a_rej", "B Rej": "b_rej"}


def _read_sheet_pandas(xls, name):
    notes = []
    df = pd.read_excel(xls, sheet_name=name)
    hdr = 0
    if "mcsl" not in {_key(c) for c in df.columns}:
        probe = pd.read_excel(xls, sheet_name=name, header=None, nrows=25)
        found = None
        for i in range(len(probe)):
            ks = {_key(v) for v in probe.iloc[i].tolist() if pd.notna(v)}
            if "mcsl" in ks and "ordername" in ks:
                found = i
                break
        if found is None:
            return None, 0, [(ERROR, "Header", f"Tab '{str(name).strip()}': no 'MC SL' / 'Order Name' header row found in the first 25 rows - tab NOT read")]
        df = pd.read_excel(xls, sheet_name=name, header=found)
        hdr = found
        notes.append((INFO, "Header", f"Tab '{str(name).strip()}': header found on Excel row {found + 1}"))
    df = df.copy()
    df["Src Row"] = np.arange(len(df)) + hdr + 2
    return df, hdr, notes


def _canonicalize(df, sheet):
    notes = []
    sname = str(sheet).strip()
    cols = [c for c in df.columns if c != "Src Row"]
    keys = [_key(c) for c in cols]
    colmap, color_cols = {}, []
    for orig, k in zip(cols, keys):
        canon = _EXACT.get(k)
        if canon is None:
            if k.startswith("arejec"):
                canon = "A Rej"
            elif k.startswith("breject"):
                canon = "B Rej"
            elif k.startswith("colo"):
                color_cols.append(orig)
                continue
        if canon and canon not in colmap:
            colmap[canon] = orig

    up_i = keys.index("uptoprod") if "uptoprod" in keys else None
    ld_i = keys.index("lastdayprod") if "lastdayprod" in keys else None
    due_idx = [i for i, k in enumerate(keys) if "due" in k]
    prev_i = pres_i = None
    if up_i is not None and ld_i is not None:
        between = [i for i in due_idx if up_i < i < ld_i]
        after = [i for i in due_idx if i > ld_i]
        prev_i = between[0] if between else None
        pres_i = after[0] if after else None
    if pres_i is None and due_idx:
        if len(due_idx) >= 2:
            prev_i, pres_i = due_idx[0], due_idx[-1]
        else:
            pres_i = due_idx[0]
        notes.append((WARN, "Header", f"Tab '{sname}': 'Due' columns matched by fallback order"))
    if pres_i is None:
        notes.append((WARN, "Header", f"Tab '{sname}': present-due column not found"))
    colmap_due = {"Due Prev": cols[prev_i] if prev_i is not None else None,
                  "Due Present": cols[pres_i] if pres_i is not None else None}

    missing_req = [c for c in REQUIRED if c not in colmap]
    if missing_req:
        shown = ", ".join(str(c).strip() for c in cols[:14])
        notes.append((ERROR, "Header", f"Tab '{sname}': required column(s) {missing_req} not found - tab NOT read. Headers: {shown}"))
        return None, notes

    out = pd.DataFrame(index=df.index)
    out["Src Row"] = df["Src Row"].values
    for c in ["MC SL", "Order Name", "Acc Code", "Item Name", "Unit Wt", "Cavity", "CT", "Demand", "Up to Prod",
              "Last Day Prod", "A Good", "A Rej", "B Good", "B Rej"]:
        out[c] = df[colmap[c]] if c in colmap else np.nan
    for c in ["Due Prev", "Due Present"]:
        out[c] = df[colmap_due[c]] if colmap_due[c] is not None else np.nan
    out["A Counter"] = df[colmap["T Counter"]] if "T Counter" in colmap else (df[colmap["Counter"]] if "Counter" in colmap else np.nan)
    out["B Counter"] = df[colmap["Total Counter B"]] if "Total Counter B" in colmap else (df[colmap["Counter B"]] if "Counter B" in colmap else np.nan)

    col = pd.Series(np.nan, index=df.index, dtype=object)
    for cc in color_cols:
        s = df[cc].astype(object)
        ok = s.notna() & (s.astype(str).str.strip() != "")
        col = col.where(col.notna(), s.where(ok))
    out["Color"] = col

    ta = pd.to_numeric(df[colmap["Prod Ton A"]], errors="coerce").fillna(0) if "Prod Ton A" in colmap else 0.0
    tb = pd.to_numeric(df[colmap["Prod Ton B"]], errors="coerce").fillna(0) if "Prod Ton B" in colmap else 0.0
    out["Sheet Ton"] = ta + tb
    return out, notes


def _num_col(series, lead_ok=False):
    s = series
    num = pd.to_numeric(s, errors="coerce").astype("float64")
    bad = s.notna() & num.isna()
    flags = {}
    if bad.any():
        for idx, v in s[bad].items():
            t = str(v).strip()
            if t in ("", "-", "nan", "None", "NaN"):
                continue
            try:
                num.at[idx] = float(t.replace(",", ""))
                continue
            except ValueError:
                pass
            used = None
            if lead_ok:
                m = re.match(r"^\s*(-?\d[\d,]*(?:\.\d+)?)", t)
                if m:
                    used = float(m.group(1).replace(",", ""))
                    num.at[idx] = used
            flags[idx] = (t, used)
    return num, flags


def _clean_txt(v):
    if v is None or (not isinstance(v, str) and pd.isna(v)):
        return None
    t = _WS_RE.sub(" ", str(v).replace("\xa0", " ")).strip()
    return t or None


def _clean_mc(v):
    if v is None or (not isinstance(v, str) and pd.isna(v)):
        return None
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return _clean_txt(v)


def _clean_acc(v):
    if v is None or (not isinstance(v, str) and pd.isna(v)):
        return "-"
    try:
        return str(int(float(v)))
    except (ValueError, TypeError):
        return _clean_txt(v) or "-"


def derive_line_group(floor, mc):
    prefix = str(mc).strip().upper()[:1]
    if prefix in ("A", "B"):
        code = "Line A-B"
    elif prefix in ("C", "D"):
        code = "Line C-D"
    elif prefix in ("E", "F"):
        code = "Line E-F"
    else:
        code = "Line Other"
    return f"{floor} {code}"


def machine_size(resolved_info, text):
    if resolved_info:
        return get_size_from_position(resolved_info["position"])
    t = str(text).upper()
    if "119" in t:
        return "120"
    for sz in SORTED_SIZES:
        if sz in t:
            return sz
    return "Other"


def suggest_machine_fix(df_all, bad_row_key):
    if df_all is None or df_all.empty or bad_row_key not in df_all["Row Key"].values:
        return "A1-160", "Low", "No historical data available"
    row = df_all[df_all["Row Key"] == bad_row_key].iloc[0]
    order, item, floor = row["Order Name"], row["Item Name"], row["Floor"]
    date_val = row["Date"]
    history = df_all[(df_all["Floor"] == floor) & (df_all["Order Name"] == order) & (df_all["Item Name"] == item) & (df_all["Resolved"] == True)]
    if history.empty:
        return ("A1-160" if floor == "FF" else "A1-280TC"), "Low", "No other running instances of this order/item found on this floor"
    mc_counts = history["Machine"].value_counts()
    suggested_mc = mc_counts.index[0]
    same_day_runs = df_all[(df_all["Floor"] == floor) & (df_all["Date"] == date_val) & (df_all["Machine"] == suggested_mc) & (~df_all["Excluded"])]
    is_free = same_day_runs.empty or (same_day_runs["Total Good"].sum() == 0)
    confidence = "High" if (mc_counts.iloc[0] >= 3 and is_free) else "Medium"
    reason = f"Ran this order/item on {mc_counts.iloc[0]} other day(s). Machine was {'free' if is_free else 'busy'} on {date_val}."
    return suggested_mc, confidence, reason


def _process_sheet(raw, floor, dt, sheet, corr_rows):
    date_str = dt.strftime("%d-%m-%Y")
    sname = str(sheet).strip()
    notes, issues = [], []
    canon, cn = _canonicalize(raw, sheet)
    notes += cn
    if canon is None:
        return None, notes

    flags = {}
    for f in STRICT_NUM + SOFT_NUM + LEDGER_NUM:
        vals, fl = _num_col(canon[f], lead_ok=(f in LEDGER_NUM))
        canon[f] = vals
        for idx, (t, u) in fl.items():
            flags.setdefault(int(canon.at[idx, "Src Row"]), []).append((f, t, u))

    canon["MC Raw"] = [_clean_mc(v) for v in canon["MC SL"].tolist()]
    canon["Order Name"] = [_clean_txt(v) for v in canon["Order Name"].tolist()]
    canon["Item Name"] = [_clean_txt(v) for v in canon["Item Name"].tolist()]
    canon["Color"] = [_clean_txt(v) or "-" for v in canon["Color"].tolist()]
    canon["Acc Code"] = [_clean_acc(v) for v in canon["Acc Code"].tolist()]

    src_good = canon["A Good"].fillna(0) + canon["B Good"].fillna(0)
    src_rej = canon["A Rej"].fillna(0) + canon["B Rej"].fillna(0)
    canon["Source Good"] = src_good
    summary = (
        canon["MC Raw"].fillna("").str.lower().str.match(r"^(sub\s*)?total|^grand")
        | canon["Order Name"].fillna("").str.lower().str.match(r"^(sub\s*)?total|^grand")
    )
    identity = canon["MC Raw"].notna() | canon["Order Name"].notna() | canon["Item Name"].notna()
    sheet_good = float(src_good[~summary].sum())

    # 7A: Capture normal rows, production/rejection rows, AND blank-MC planning rows with an Order Name
    has_mc_and_order = canon["MC Raw"].notna() & canon["Order Name"].notna()
    has_activity = identity & ((src_good != 0) | (src_rej != 0))
    is_blank_mc_plan = canon["MC Raw"].isna() & canon["Order Name"].notna() & (src_good == 0) & (src_rej == 0)

    entry = ~summary & (has_mc_and_order | has_activity | is_blank_mc_plan)
    ent = canon[entry].copy()
    ent["Blank MC"] = ent["MC Raw"].isna()
    ent["Item Name"] = ent["Item Name"].fillna("(blank item)")
    ent["MC Raw"] = ent["MC Raw"].fillna("Unassigned")
    ent["Order Name"] = ent["Order Name"].fillna("(blank)")

    res_chess = consolidate_chess_family_mold(ent)
    if isinstance(res_chess, tuple):
        ent, row_map = res_chess
    else:
        ent, row_map = res_chess, {}
    ent = ent.reset_index(drop=True)
    if "Blank MC" not in ent.columns:
        ent["Blank MC"] = ent["MC Raw"].isin(["Unassigned", "(blank)", ""])

    flags_m = {}
    for sr, lst in flags.items():
        flags_m.setdefault(row_map.get(sr, sr), []).extend(lst)

    ent["Row Key"] = [f"{floor}|{date_str}|{int(r)}" for r in ent["Src Row"].tolist()]
    ent["MC Used"] = ent["MC Raw"]
    ent["Excluded"] = False
    ent["Edited"] = False

    applied, stale = set(), []
    if corr_rows:
        prefix = f"{floor}|{date_str}|"
        by_row = {int(r): i for i, r in enumerate(ent["Src Row"].tolist())}
        for key, ov in corr_rows.items():
            if not key.startswith(prefix):
                continue
            try:
                sr = int(key.split("|")[2])
            except (IndexError, ValueError):
                continue
            i = by_row.get(sr)
            if i is None:
                stale.append(key)
                continue
            expected_sig = f"{ent.at[i, 'Order Name']}|{ent.at[i, 'Item Name']}"
            if ov.get("sig") and ov.get("sig") != expected_sig:
                stale.append(key)
                continue
            applied.add(key)
            if ov.get("exclude"):
                ent.at[i, "Excluded"] = True
            for k, col in [("ct", "CT"), ("cavity", "Cavity"), ("unit_wt", "Unit Wt"), ("a_good", "A Good"), ("b_good", "B Good"), ("a_rej", "A Rej"), ("b_rej", "B Rej")]:
                if ov.get(k) is not None:
                    ent.at[i, col] = float(ov[k])
                    ent.at[i, "Edited"] = True
            if ov.get("mc_sl"):
                ent.at[i, "MC Used"] = str(ov["mc_sl"]).strip()
                ent.at[i, "Blank MC"] = False
                ent.at[i, "Edited"] = True

    cache = {}
    mc_used_list = ent["MC Used"].tolist()
    machines, resolved_flags, mc_sizes, line_groups = [], [], [], []
    for mu in mc_used_list:
        if mu not in cache:
            inf = resolve_machine_info(mu, floor)
            pos = inf["position"] if inf else mu
            cache[mu] = (pos, inf is not None, machine_size(inf, mu), derive_line_group(floor, pos))
        pos, res_ok, sz, lg = cache[mu]
        machines.append(pos)
        resolved_flags.append(res_ok)
        mc_sizes.append(sz)
        line_groups.append(lg)

    ent["Machine"] = machines
    ent["Resolved"] = resolved_flags
    ent["MC Size"] = mc_sizes
    ent["Line Group"] = line_groups

    ex = ent["Excluded"]
    ct = ent["CT"].fillna(0)
    cav = ent["Cavity"].fillna(0)
    wt = ent["Unit Wt"].fillna(0)
    ag = ent["A Good"].fillna(0).where(~ex, 0.0)
    bg = ent["B Good"].fillna(0).where(~ex, 0.0)
    ar = ent["A Rej"].fillna(0).where(~ex, 0.0)
    br = ent["B Rej"].fillna(0).where(~ex, 0.0)
    atot = ent["A Counter"].fillna(0)
    btot = ent["B Counter"].fillna(0)
    std = np.where((ct > 0) & (cav > 0), 43200.0 / ct.where(ct > 0, 1) * cav, 0.0)
    a_rt = np.where(std > 0, ag * 12.0 / np.where(std > 0, std, 1), 0.0)
    b_rt = np.where(std > 0, bg * 12.0 / np.where(std > 0, std, 1), 0.0)
    tgood = ag + bg
    trej = ar + br
    tbad = np.where((atot + btot) > tgood, (atot + btot) - tgood, trej)

    ord_list = ent["Order Name"].tolist()
    customers = [o.split("-")[0].strip().upper() if "-" in o else o for o in ord_list]

    rec = pd.DataFrame({
        "Floor": floor, "Line Group": line_groups, "Date": date_str, "DateObj": dt,
        "Machine": machines, "MC SL": machines, "MC SL Source": ent["MC Raw"].values, "MC Used": mc_used_list, "MC Size": mc_sizes,
        "Customer": customers,
        "Order Name": ord_list, "Acc Code": ent["Acc Code"].values, "Item Name": ent["Item Name"].values,
        "Color": ent["Color"].values,
        "Demand Qty": ent["Demand"].fillna(0).values, "Up to Prod": ent["Up to Prod"].fillna(0).values,
        "Due Prod Prev": ent["Due Prev"].fillna(0).values, "Last Day Prod Col": ent["Last Day Prod"].fillna(0).values,
        "Due Prod Present": ent["Due Present"].fillna(0).values,
        "Cavity": cav.values, "CT": ct.values, "Unit Wt (kg)": wt.values, "Unit Wt": wt.values, "STD Cap/Shift": std,
        "A Total": atot.values, "A Good": ag.values, "Shift A Good": ag.values, "Shift A Rej": ar.values, "Shift A Runtime": a_rt,
        "Shift A Prod Ton": (ag * wt / 1000.0).values,
        "B Total": btot.values, "B Good": bg.values, "Shift B Good": bg.values, "Shift B Rej": br.values, "Shift B Runtime": b_rt,
        "Shift B Prod Ton": (bg * wt / 1000.0).values,
        "Total Good": tgood.values, "T-Good": tgood.values, "T-Bad": tbad, "Total Rejections": trej.values,
        "Total Runtime (Hrs)": a_rt + b_rt, "Total Prod Ton": ((ag + bg) * wt / 1000.0).values,
        "Src Row": ent["Src Row"].astype(int).values, "Sheet": sname, "Row Key": ent["Row Key"].values,
        "Source Good": ent["Source Good"].values, "Excluded": ex.values, "Edited": ent["Edited"].values,
        "Sheet Ton": ent["Sheet Ton"].values, "Resolved": resolved_flags,
        "Blank MC": ent["Blank MC"].astype(bool).values,
    })

    ex_l = ex.tolist()
    sg_l = ent["Source Good"].tolist()
    tg_l = tgood.tolist()
    tr_l = trej.tolist()
    bmc_l = ent["Blank MC"].tolist()
    ct_l = ct.tolist()
    cav_l = cav.tolist()
    dem_l = ent["Demand"].fillna(0).tolist()
    sr_l = ent["Src Row"].astype(int).tolist()
    rk_l = ent["Row Key"].tolist()
    itm_l = ent["Item Name"].tolist()

    for i in range(len(ent)):
        if ex_l[i]:
            continue
        prod = sg_l[i] != 0 or tg_l[i] != 0 or tr_l[i] != 0
        if prod:
            if bmc_l[i] or mc_used_list[i] in ("Unassigned", "(blank)"):
                issues.append({
                    "Key": rk_l[i], "Severity": ERROR, "Category": "Machine name", "Floor": floor, "Date": date_str,
                    "Sheet": sname, "Src Row": sr_l[i], "Machine": machines[i],
                    "Order": ord_list[i], "Item": itm_l[i], "Detail": "Machine (MC SL) is blank on a row with production/rejections",
                })
            elif not resolved_flags[i]:
                issues.append({
                    "Key": rk_l[i], "Severity": ERROR, "Category": "Machine name", "Floor": floor, "Date": date_str,
                    "Sheet": sname, "Src Row": sr_l[i], "Machine": machines[i],
                    "Order": ord_list[i], "Item": itm_l[i], "Detail": f"'{mc_used_list[i]}' is not in the {floor} machine master",
                })
            if tg_l[i] > 0 and (ct_l[i] <= 0 or cav_l[i] <= 0):
                issues.append({
                    "Key": rk_l[i], "Severity": WARN, "Category": "Missing CT/Cavity", "Floor": floor, "Date": date_str,
                    "Sheet": sname, "Src Row": sr_l[i], "Machine": machines[i],
                    "Order": ord_list[i], "Item": itm_l[i], "Detail": f"Active run has CT={ct_l[i]}, Cavity={cav_l[i]}",
                })
        elif bmc_l[i]:
            issues.append({
                "Key": rk_l[i], "Severity": WARN, "Category": "Blank MC SL", "Floor": floor, "Date": date_str,
                "Sheet": sname, "Src Row": sr_l[i], "Machine": machines[i],
                "Order": ord_list[i], "Item": itm_l[i], "Detail": f"Planning row has Order '{ord_list[i]}' (Demand {dem_l[i]:.0f}) with blank MC SL",
            })

    parsed_good = float(ent["Source Good"].sum())
    diff = round(sheet_good - parsed_good, 2)
    recon = {
        "Floor": floor, "Date": date_str, "Sheet": sname, "Sheet Good": round(sheet_good, 2),
        "Parsed Good": round(parsed_good, 2),
        "Excluded by you": round(float(ent.loc[ex, "Source Good"].sum()), 2),
        "Edited by you": round(float((tgood[~ex] - ent.loc[~ex, "Source Good"]).sum()), 2),
        "Final Good": round(float(tgood.sum()), 2),
        "Diff": diff,
        "Check": "OK" if abs(diff) < 0.01 else f"Diff ({diff:+,.0f})",
        "Rows": int(len(ent)),
    }
    return {"rec": rec, "issues": issues, "notes": notes, "matches": [], "recon": recon,
            "applied": applied, "stale": stale}, notes


def parse_floor(file_bytes, floor, year, month, last_day, corr_json="{}"):
    corr = json.loads(corr_json) if corr_json else {}
    corr_rows = corr.get("rows", {})

    cal_wb = None
    fast_reader = None
    xls = None
    try:
        if _calamine is not None:
            try:
                cal_wb = _calamine.CalamineWorkbook.from_filelike(io.BytesIO(file_bytes))
                sheet_names = list(cal_wb.sheet_names)
            except Exception:
                cal_wb = None
        if cal_wb is None and _is_zip(file_bytes):
            try:
                fast_reader = _FastXlsxReader(file_bytes)
                sheet_names = list(fast_reader.sheet_names)
            except Exception:
                fast_reader = None
        if cal_wb is None and fast_reader is None:
            xls = pd.ExcelFile(io.BytesIO(file_bytes))
            sheet_names = list(xls.sheet_names)

        scan = _scan_names(sheet_names)

        file_issues, sheet_rows, records, row_issues, matches, recons, cover = [], [], [], [], [], [], []
        in_period = lambda r: r["date"] is not None and r["date"].year == year and r["date"].month == month
        by_day = {}
        for r in scan:
            if r["kind"] in ("date", "variant") and in_period(r):
                by_day.setdefault(r["date"].day, []).append(r)
            elif r["kind"] == "invalid_date":
                file_issues.append({"Severity": WARN, "Category": "Tab Name", "Floor": floor, "Date": "-", "Detail": r["note"]})
                sheet_rows.append({"Floor": floor, "Sheet": str(r["name"]).strip(), "Status": "Ignored (Invalid Date)", "Note": r["note"]})

        def _load(rec_):
            sname_ = rec_["name"]
            if cal_wb is not None:
                raw_, _, rn_ = _calamine_sheet_to_df(cal_wb, sname_)
            elif fast_reader is not None:
                rows_, mcol_ = fast_reader.read_sheet_rows(sname_)
                raw_, _, rn_ = _rows_to_df(rows_, mcol_, sname_)
            else:
                raw_, _, rn_ = _read_sheet_pandas(xls, sname_)
            if raw_ is None:
                return None, rn_
            res_dict, proc_notes = _process_sheet(raw_, floor, rec_["date"], sname_, corr_rows)
            return res_dict, (rn_ + proc_notes)

        for d in range(1, last_day + 1):
            day_recs = by_day.get(d, [])
            date_label = datetime(year, month, d).strftime("%d-%m-%Y")
            if not day_recs:
                cover.append({"Floor": floor, "Date": date_label, "Sheet Used": "-", "Status": "Missing", "Entries": 0, "Good Pcs": 0.0})
                continue

            cands = sorted(day_recs, key=lambda r: (len(r["rkey"]), r["pos"]))
            loaded_res = None
            used = None
            last_err = None

            for idx_c, cand in enumerate(cands):
                try:
                    res_dict, rnotes = _load(cand)
                except Exception as e:
                    last_err = str(e)
                    sheet_rows.append({"Floor": floor, "Sheet": str(cand["name"]).strip(), "Status": "Unreadable", "Note": f"Excel read error: {e}"})
                    continue

                if res_dict is None:
                    last_err = rnotes[-1][2] if rnotes else "Could not parse sheet"
                    sheet_rows.append({"Floor": floor, "Sheet": str(cand["name"]).strip(), "Status": "Unreadable", "Note": last_err})
                    continue

                loaded_res = res_dict
                used = cand
                note_txt = "; ".join(n[2] for n in rnotes) if rnotes else "Clean read"
                sheet_rows.append({"Floor": floor, "Sheet": str(cand["name"]).strip(), "Status": "Used", "Note": note_txt})
                for dup in cands[idx_c + 1:]:
                    sheet_rows.append({"Floor": floor, "Sheet": str(dup["name"]).strip(), "Status": "Skipped Duplicate", "Note": f"Clean primary tab '{str(cand['name']).strip()}' used for {date_label}"})
                break

            if loaded_res is None:
                uname = str(cands[0]["name"]).strip()
                cover.append({"Floor": floor, "Date": date_label, "Sheet Used": uname, "Status": "Unreadable", "Entries": 0, "Good Pcs": 0.0})
                file_issues.append({"Severity": ERROR, "Category": "Sheet Read", "Floor": floor, "Date": date_label, "Detail": f"Tab '{uname}' could not be read: {last_err}"})
                continue

            records.append(loaded_res["rec"])
            row_issues.extend(loaded_res["issues"])
            matches.extend(loaded_res["matches"])
            recons.append(loaded_res["recon"])
            r_df = loaded_res["rec"]
            active_cnt = int(((r_df["Total Good"] > 0) | (r_df["Total Rejections"] > 0) | (r_df["Total Runtime (Hrs)"] > 0)).sum())
            cover.append({"Floor": floor, "Date": date_label, "Sheet Used": str(used["name"]).strip(), "Status": "OK", "Entries": active_cnt, "Good Pcs": float(loaded_res["recon"]["Final Good"])})

        for r in scan:
            if r["kind"] == "quarantined":
                sheet_rows.append({"Floor": floor, "Sheet": str(r["name"]).strip(), "Status": "Quarantined", "Note": "Excluded non-production tab pattern"})
            elif r["kind"] == "non_date":
                sheet_rows.append({"Floor": floor, "Sheet": str(r["name"]).strip(), "Status": "Non-Date Tab", "Note": "Ignored"})

        df_rec = pd.concat(records, ignore_index=True) if records else pd.DataFrame()
        if not df_rec.empty:
            df_rec = _add_weighted_capacity(df_rec)

        return {
            "records": df_rec,
            "row_issues": pd.DataFrame(row_issues),
            "file_issues": pd.DataFrame(file_issues),
            "sheets": pd.DataFrame(sheet_rows),
            "coverage": pd.DataFrame(cover),
            "recon": pd.DataFrame(recons),
            "matches": pd.DataFrame(matches),
        }
    finally:
        if fast_reader is not None:
            try:
                fast_reader.close()
            except Exception:
                pass
        if cal_wb is not None:
            try:
                cal_wb.close()
            except Exception:
                pass
        if xls is not None:
            try:
                xls.close()
            except Exception:
                pass


def _add_weighted_capacity(df):
    df["Helper"] = df["Floor"].astype(str) + "|" + df["Machine"].astype(str) + "|" + df["Date"].astype(str)
    s_col = df["Shift A Runtime"].fillna(0)
    t_col = df["Shift B Runtime"].fillna(0)
    k_col = df["STD Cap/Shift"].fillna(0)
    sum_s = df.groupby("Helper")["Shift A Runtime"].transform("sum")
    sum_t = df.groupby("Helper")["Shift B Runtime"].transform("sum")
    cap_a = np.where(sum_s > 0, np.where(sum_s > 12.01, k_col * (s_col > 0).astype(float), k_col * (s_col / sum_s.where(sum_s > 0, 1))), 0.0)
    cap_b = np.where(sum_t > 0, np.where(sum_t > 12.01, k_col * (t_col > 0).astype(float), k_col * (t_col / sum_t.where(sum_t > 0, 1))), 0.0)
    df["Weighted Cap Pcs"] = cap_a + cap_b
    df["Weighted Cap Ton"] = df["Weighted Cap Pcs"] * df["Unit Wt (kg)"] / 1000.0
    df["Daily Cap Pcs"] = df["Weighted Cap Pcs"]
    df["Daily Cap Ton"] = df["Weighted Cap Ton"]
    return df


def build_health(results, period, corr_json="{}"):
    corr = json.loads(corr_json) if corr_json else {}
    reviewed = corr.get("reviewed", {})
    rows = [r["row_issues"] for r in results.values() if not r["row_issues"].empty]
    ri = pd.concat(rows, ignore_index=True) if rows else pd.DataFrame(columns=["Key", "Severity", "Category", "Floor", "Date", "Sheet", "Src Row", "Machine", "Order", "Item", "Detail"])
    if not ri.empty:
        sig = ri.groupby("Key")["Category"].apply(lambda s: ";".join(sorted(set(s))))
        ri["Status"] = [("Reviewed" if reviewed.get(k) == sig[k] else "Open") for k in ri["Key"]]
        ri["Row Signature"] = ri["Key"].map(sig)
    else:
        ri["Status"], ri["Row Signature"] = [], []

    fi_parts = [r["file_issues"] for r in results.values() if not r["file_issues"].empty]
    fi = pd.concat(fi_parts, ignore_index=True) if fi_parts else pd.DataFrame(columns=["Severity", "Category", "Floor", "Date", "Detail"])
    cov = pd.concat([r["coverage"] for r in results.values() if not r["coverage"].empty], ignore_index=True) if any(not r["coverage"].empty for r in results.values()) else pd.DataFrame()
    rc = pd.concat([r["recon"] for r in results.values() if not r["recon"].empty], ignore_index=True) if any(not r["recon"].empty for r in results.values()) else pd.DataFrame()
    sh = pd.concat([r["sheets"] for r in results.values() if not r["sheets"].empty], ignore_index=True) if any(not r["sheets"].empty for r in results.values()) else pd.DataFrame()
    mt = pd.DataFrame(columns=["Floor", "Raw", "Master", "Rows", "Days"])

    open_ri = ri[(ri["Status"] == "Open") & ri["Severity"].isin([ERROR, WARN])] if not ri.empty else ri
    fi_act = fi[fi["Severity"].isin([ERROR, WARN])] if not fi.empty else fi
    counts = {
        "errors": int((open_ri["Severity"] == ERROR).sum() if not open_ri.empty else 0) + int((fi_act["Severity"] == ERROR).sum() if not fi_act.empty else 0),
        "warnings": int((open_ri["Severity"] == WARN).sum() if not open_ri.empty else 0) + int((fi_act["Severity"] == WARN).sum() if not fi_act.empty else 0),
        "reviewed": int(((ri["Status"] == "Reviewed") & ri["Severity"].isin([ERROR, WARN])).sum()) if not ri.empty else 0,
        "rows_flagged": int(open_ri["Key"].nunique()) if not open_ri.empty else 0,
    }
    counts["open"] = counts["errors"] + counts["warnings"]
    return {"row_issues": ri, "file_issues": fi, "coverage": cov, "recon": rc, "sheets": sh, "matches": mt, "counts": counts, "period": period}
