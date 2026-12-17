"""
kpi_core.py
Logika perhitungan bersama (TANPA Streamlit) yang dipakai oleh dashboard (app.py) dan report harian (report_engine.py),
sehingga angka di dashboard dan report selalu identik.
"""
import re
import pandas as pd
import numpy as np

# ==========================================
# NORMALISASI NAMA JENIS MESIN
# ==========================================
ALIAS_JENIS_MESIN = {
    'Pres': 'Press', 'Hummer': 'Hammer', 'Moxing 500 Kg': 'Mixing 500 Kg',
    'Blis': 'Blister', 'Pac': 'Packing Line', 'Packing': 'Packing Line',
    'Filling Lipstick': 'Filling Otomatis Lipstick',
}

def normalize_jenis_mesin(series):
    """
    Seragamkan nama jenis mesin (tanpa nomor mesin/line):
    'Filling Otomatis 21' -> 'Filling Otomatis', 'Press8' -> 'Press', 'Tr 8' -> 'Tr',
    'Mixing Serbuk 12' -> 'Mixing Serbuk'. Angka di tengah nama (Mixing 500 Kg) tidak diubah.
    """
    s = series.fillna('').astype(str).str.strip()
    s = s.replace({'nan': '', 'None': '', 'NaN': '', '<NA>': ''})
    s = s.str.replace(r'\s*-\s*\d[\d,\s]*$', '', regex=True)   # akhiran " - 5"
    s = s.str.replace(r'\s*\d+$', '', regex=True)               # akhiran angka: "Press 3", "Press8"
    s = s.str.strip().str.title()
    return s.replace(ALIAS_JENIS_MESIN)


# ==========================================
# HELPER & MASTER TARGET
# ==========================================
def format_line_number(val):
    if pd.isna(val) or str(val).strip() in ['', 'nan', 'NaN', 'None', '-']:
        return "Line Unknown"
    val_str = str(val).strip()
    if val_str.startswith("Line "):
        return val_str
    if val_str.endswith('.0'):
        val_str = val_str[:-2]
    return f"Line {val_str}"

def get_real_subbrand(row):
    vp = str(row.get('VARIAN_PRODUK', '')).strip()
    sm = str(row.get('SUBBRAND_MASTER', '')).strip()
    sb = str(row.get('SUBBRAND', '')).strip()
    
    for val in [vp, sm, sb]:
        if val and val.upper() not in ['NAN', 'NONE', 'UNKNOWN', '']:
            return val
    return '-'

DEFAULT_TARGET_PER_JAM = 2500.0

def _norm_line_target(x):
    """'05' / 5 / '5.0' -> '5'. Kosong -> ''."""
    t = str(x).strip()
    if t.lower() in ('', 'nan', 'none', '<na>'):
        return ''
    if t.endswith('.0'):
        t = t[:-2]
    return t.lstrip('0') or '0'

class TargetLookup:
    """Master target bertingkat: (subbrand, jenis mesin, no mesin). Kosong pada jenis/line = berlaku umum."""
    def __init__(self, by_key):
        self.by_key = by_key
        self.subs = sorted({k[0] for k in by_key}, key=len, reverse=True)

    def __bool__(self):
        return bool(self.by_key)

    def resolve_sub(self, sb_upper):
        """Cocok persis dulu, lalu sebagian (key terpanjang diprioritaskan)."""
        if sb_upper in self.subs:
            return sb_upper
        for key in self.subs:
            # key master terkandung di nama produk -> aman.
            # Arah sebaliknya hanya jika nama produk cukup panjang (hindari "12", "Pink", dst).
            if key in sb_upper or (len(sb_upper) >= 12 and sb_upper in key):
                return key
        return None

def build_target_dict(df_target):
    """Ubah tabel master target menjadi TargetLookup {(SUBBRAND, JENIS_MESIN, NO_LINE): target/jam}."""
    if df_target is None or df_target.empty:
        return TargetLookup({})
    d = df_target.copy()
    for col in ('JENIS_MESIN', 'NO_MESIN_LINE'):
        if col not in d.columns:
            d[col] = ''
    d['SUBBRAND'] = d['SUBBRAND'].astype(str).str.strip().str.upper()
    d['JENIS_MESIN'] = normalize_jenis_mesin(d['JENIS_MESIN'].fillna('')).str.upper()
    d['NO_MESIN_LINE'] = d['NO_MESIN_LINE'].apply(_norm_line_target)
    d['TARGET_PER_JAM'] = pd.to_numeric(d['TARGET_PER_JAM'], errors='coerce')
    d = d[(d['SUBBRAND'] != '') & (d['TARGET_PER_JAM'] > 0)]
    d = d.drop_duplicates(['SUBBRAND', 'JENIS_MESIN', 'NO_MESIN_LINE'], keep='last')
    return TargetLookup({
        (r.SUBBRAND, r.JENIS_MESIN, r.NO_MESIN_LINE): float(r.TARGET_PER_JAM) for r in d.itertuples()
    })

def get_target_info(subbrand_str, jenis_mesin, no_line, lookup):
    """
    Return (target/jam, sumber). Urutan pencarian, dipakai yang pertama ketemu:
      1. subbrand + jenis mesin + nomor mesin   -> 'Mesin & Line'
      2. subbrand + jenis mesin                 -> 'Jenis Mesin'
      3. subbrand saja (target umum)            -> 'Umum'
      4. tidak ada                              -> 'Default'
    """
    sb_upper = str(subbrand_str).strip().upper()
    if not sb_upper or sb_upper == '-' or not lookup:
        return DEFAULT_TARGET_PER_JAM, 'Default'
    sb_key = lookup.resolve_sub(sb_upper)
    if sb_key is None:
        return DEFAULT_TARGET_PER_JAM, 'Default'

    jenis = str(jenis_mesin).strip().upper()
    line = _norm_line_target(no_line)
    for kunci, sumber in (((sb_key, jenis, line), 'Mesin & Line'),
                          ((sb_key, jenis, ''), 'Jenis Mesin'),
                          ((sb_key, '', ''), 'Umum')):
        if kunci in lookup.by_key:
            return lookup.by_key[kunci], sumber
    return DEFAULT_TARGET_PER_JAM, 'Default'

def get_target_capacity(subbrand_str, lookup, jenis_mesin='', no_line=''):
    return get_target_info(subbrand_str, jenis_mesin, no_line, lookup)[0]

def calc_gross_per_jam(row):
    durasi_menit = pd.to_numeric(row.get('Durasi Bersih', 0), errors='coerce')
    if pd.isna(durasi_menit) or durasi_menit <= 0:
        return 0.0
    gross_pcs = row.get('GROSS_OUTPUT_PCS', 0.0)
    if durasi_menit < 60:
        return float(gross_pcs)
    else:
        operating_hours = durasi_menit / 60.0
        return float(gross_pcs) / operating_hours


# ==========================================
# PERHITUNGAN KPI OEE (identik dengan Tab 1 dashboard)
# ==========================================
def hitung_konteks_oee(df_oee, df_qc, df_sic, df_target):
    """
    Hitung seluruh komponen KPI Produksi/OEE.
    Return dict berisi: df_oee_perf, df_oee_perf_fp, dict_target_subbrand, total_reject_kemas_oee,
    quality_rate, performance_rate, availability_rate, nilai_oee, kondisi_fp, total_output_fp.
    """
    df_qc_temp = df_qc.copy()
    df_qc_temp['NO_BATCH_KEY'] = df_qc_temp['NO_BATCH'].astype(str).str.strip()
    df_qc_temp['NAMA_MESIN_KEY'] = df_qc_temp['NAMA_MESIN'].astype(str).str.strip().str.title()
    df_qc_temp['NO_MESIN_LINE_KEY'] = df_qc_temp['NO_MESIN_LINE'].astype(str).str.strip().str.replace('.0', '', regex=False) if 'NO_MESIN_LINE' in df_qc_temp.columns else ''

    df_qc_temp['REJECT_PCS'] = pd.to_numeric(df_qc_temp['REJECT_PCS'], errors='coerce').fillna(0)
    df_qc_temp['REPROSES_PCS'] = pd.to_numeric(df_qc_temp['REPROSES_PCS'], errors='coerce').fillna(0)

    qc_grouped = df_qc_temp.groupby(['NO_BATCH_KEY', 'NAMA_MESIN_KEY', 'NO_MESIN_LINE_KEY']).agg({
        'REJECT_PCS': 'sum',
        'REPROSES_PCS': 'sum'
    }).reset_index()

    df_oee_perf = df_oee.copy()
    df_oee_perf['NO_BATCH_KEY'] = df_oee_perf['NO_BATCH'].astype(str).str.strip()
    df_oee_perf['NAMA_MESIN_KEY'] = df_oee_perf['NAMA_MESIN'].astype(str).str.strip().str.title()

    if 'NO_MESIN_LINE' in df_oee_perf.columns:
        df_oee_perf['NO_MESIN_LINE_KEY'] = df_oee_perf['NO_MESIN_LINE'].fillna('').astype(str).str.strip().str.replace('.0', '', regex=False).replace({'nan': '', 'None': ''})
        if 'MESIN_FULL' in df_oee_perf.columns:
            _line_full = df_oee_perf['MESIN_FULL'].fillna('').astype(str).str.extract(r'-\s*0*(\d+)')[0].fillna('')
            _kosong = df_oee_perf['NO_MESIN_LINE_KEY'] == ''
            df_oee_perf.loc[_kosong, 'NO_MESIN_LINE_KEY'] = _line_full[_kosong]
    elif 'MESIN_FULL' in df_oee_perf.columns:
        df_oee_perf['NO_MESIN_LINE_KEY'] = df_oee_perf['MESIN_FULL'].astype(str).str.extract(r'(\d+)')[0].fillna('')
    else:
        df_oee_perf['NO_MESIN_LINE_KEY'] = ''

    df_oee_perf = df_oee_perf.merge(qc_grouped, on=['NO_BATCH_KEY', 'NAMA_MESIN_KEY', 'NO_MESIN_LINE_KEY'], how='left')
    df_oee_perf['REJECT_PCS'] = pd.to_numeric(df_oee_perf['REJECT_PCS'], errors='coerce').fillna(0)
    df_oee_perf['REPROSES_PCS'] = pd.to_numeric(df_oee_perf['REPROSES_PCS'], errors='coerce').fillna(0)
    df_oee_perf['CAPAIN_PRODUKSI_PCS'] = pd.to_numeric(df_oee_perf['CAPAIN_PRODUKSI_PCS'], errors='coerce').fillna(0)

    total_reject_kemas_oee = pd.to_numeric(df_oee['KEMAS_RUSAK_PRODUKSI'], errors='coerce').fillna(0).sum() if 'KEMAS_RUSAK_PRODUKSI' in df_oee.columns else 0
    capaian_oee_pcs = pd.to_numeric(df_oee['CAPAIN_PRODUKSI_PCS'], errors='coerce').fillna(0).sum() if 'CAPAIN_PRODUKSI_PCS' in df_oee.columns else 0
    total_reject_qc = pd.to_numeric(df_qc['REJECT_PCS'], errors='coerce').fillna(0).sum() if 'REJECT_PCS' in df_qc.columns else 0
    total_reproses_qc = pd.to_numeric(df_qc['REPROSES_PCS'], errors='coerce').fillna(0).sum() if 'REPROSES_PCS' in df_qc.columns else 0

    denominasi_quality = capaian_oee_pcs + total_reproses_qc + total_reject_qc
    quality_rate = (capaian_oee_pcs / denominasi_quality) if denominasi_quality > 0 else 1.0

    kondisi_fp_oee = df_oee_perf['NAMA_MESIN_KEY'].astype(str).str.contains('Filling|Press', case=False, na=False)
    df_oee_perf_fp = df_oee_perf[kondisi_fp_oee].copy().reset_index(drop=True)

    df_oee_perf_fp['GROSS_OUTPUT_PCS'] = df_oee_perf_fp['CAPAIN_PRODUKSI_PCS'] + df_oee_perf_fp['REJECT_PCS'] + df_oee_perf_fp['REPROSES_PCS']
    df_oee_perf_fp['GROSS_CAPAIAN_PER_JAM'] = df_oee_perf_fp.apply(calc_gross_per_jam, axis=1)

    dict_target_subbrand = build_target_dict(df_target)
    df_oee_perf_fp['SUBBRAND_DISPLAY'] = df_oee_perf_fp.apply(get_real_subbrand, axis=1)
    _info_target = [
        get_target_info(sb, jm, ln, dict_target_subbrand)
        for sb, jm, ln in zip(df_oee_perf_fp['SUBBRAND_DISPLAY'], df_oee_perf_fp['NAMA_MESIN_KEY'], df_oee_perf_fp['NO_MESIN_LINE_KEY'])
    ]
    df_oee_perf_fp['TARGET_SUBBRAND_JAM'] = [t[0] for t in _info_target]
    df_oee_perf_fp['SUMBER_TARGET'] = [t[1] for t in _info_target]

    df_oee_valid_perf = df_oee_perf_fp[df_oee_perf_fp['GROSS_CAPAIAN_PER_JAM'] > 0].copy().reset_index(drop=True)
    if not df_oee_valid_perf.empty:
        df_oee_valid_perf['RATIO_PERFORMANCE'] = (df_oee_valid_perf['GROSS_CAPAIAN_PER_JAM'] / df_oee_valid_perf['TARGET_SUBBRAND_JAM']).clip(upper=1.0)
        performance_rate = df_oee_valid_perf['RATIO_PERFORMANCE'].mean()
    else:
        performance_rate = 0.85

    availability_rate = 1.0
    nilai_oee = (availability_rate * performance_rate * quality_rate) * 100

    kondisi_fp = df_sic['NAMA_MESIN'].astype(str).str.contains('Filling|Press', case=False, na=False) if not df_sic.empty else []
    total_output_fp = pd.to_numeric(df_sic[kondisi_fp]['OUTPUT_PCS'], errors='coerce').fillna(0).sum() if not df_sic.empty else 0

    return {
        'df_oee_perf': df_oee_perf,
        'df_oee_perf_fp': df_oee_perf_fp,
        'dict_target_subbrand': dict_target_subbrand,
        'total_reject_kemas_oee': total_reject_kemas_oee,
        'quality_rate': quality_rate,
        'performance_rate': performance_rate,
        'availability_rate': availability_rate,
        'nilai_oee': nilai_oee,
        'kondisi_fp': kondisi_fp,
        'total_output_fp': total_output_fp,
    }


def hitung_komponen_oee_per_line(df_line):
    """
    Komponen OEE per nomor mesin/line (identik dengan grafik 'Analisis Komponen OEE per Nomor/Line Mesin').
    df_line: baris df_oee_perf_fp untuk satu jenis mesin, wajib punya kolom LINE_DISPLAY.
    """
    oee_by_line = []
    for line_name, group in df_line.groupby('LINE_DISPLAY'):
        c_pcs = group['CAPAIN_PRODUKSI_PCS'].sum()
        rej_pcs = group['REJECT_PCS'].sum()
        rep_pcs = group['REPROSES_PCS'].sum()
        den_q = c_pcs + rej_pcs + rep_pcs
        q_line = (c_pcs / den_q * 100) if den_q > 0 else 100.0

        valid_perf = group[group['GROSS_CAPAIAN_PER_JAM'] > 0]
        p_line = (valid_perf['GROSS_CAPAIAN_PER_JAM'] / valid_perf['TARGET_SUBBRAND_JAM']).clip(upper=1.0).mean() * 100 if not valid_perf.empty else 85.0
        a_line = 100.0
        oee_line = (q_line / 100.0) * (p_line / 100.0) * (a_line / 100.0) * 100.0

        oee_by_line.append({'Nomor Mesin': line_name, 'OEE (%)': round(oee_line, 2), 'Performance (%)': round(p_line, 2),
                            'Quality (%)': round(q_line, 2), 'Availability (%)': round(a_line, 2)})
    return oee_by_line


def hitung_komponen_oee_per_kategori(df_oee_perf_fp):
    """
    Rata-rata komponen OEE untuk tiap kategori/jenis mesin = rata-rata nilai seluruh nomor mesin di kategori itu
    (nilai tiap nomor mesin dihitung persis seperti grafik per-line di dashboard).
    Return DataFrame: Kategori Mesin, Jumlah Line, OEE (%), Performance (%), Quality (%), Availability (%).
    """
    kolom = ['Kategori Mesin', 'Jumlah Line', 'OEE (%)', 'Performance (%)', 'Quality (%)', 'Availability (%)']
    if df_oee_perf_fp is None or df_oee_perf_fp.empty:
        return pd.DataFrame(columns=kolom)
    rows = []
    for kategori, grp in df_oee_perf_fp.groupby('NAMA_MESIN_KEY'):
        g = grp.copy()
        g['LINE_DISPLAY'] = g['NO_MESIN_LINE_KEY'].apply(format_line_number)
        per_line = pd.DataFrame(hitung_komponen_oee_per_line(g))
        if per_line.empty:
            continue
        rows.append({
            'Kategori Mesin': kategori,
            'Jumlah Line': len(per_line),
            'OEE (%)': per_line['OEE (%)'].mean(),
            'Performance (%)': per_line['Performance (%)'].mean(),
            'Quality (%)': per_line['Quality (%)'].mean(),
            'Availability (%)': per_line['Availability (%)'].mean(),
        })
    return pd.DataFrame(rows, columns=kolom).sort_values('Kategori Mesin').reset_index(drop=True)


def hitung_kpi_qc(df_qc, df_oee):
    """KPI QC (identik dengan Tab 2) + Reject Rate & Reproses Rate terhadap gross output."""
    tot_reject = pd.to_numeric(df_qc['REJECT_PCS'], errors='coerce').fillna(0).sum() if (df_qc is not None and 'REJECT_PCS' in df_qc.columns) else 0
    tot_reproses = pd.to_numeric(df_qc['REPROSES_PCS'], errors='coerce').fillna(0).sum() if (df_qc is not None and 'REPROSES_PCS' in df_qc.columns) else 0
    tot_capaian = pd.to_numeric(df_oee['CAPAIN_PRODUKSI_PCS'], errors='coerce').fillna(0).sum() if (df_oee is not None and 'CAPAIN_PRODUKSI_PCS' in df_oee.columns) else 0
    total_gross = tot_capaian + tot_reject + tot_reproses
    return {
        'total_reject': tot_reject,
        'total_reproses': tot_reproses,
        'total_defect': tot_reject + tot_reproses,
        'overall_quality': (tot_capaian / total_gross * 100) if total_gross > 0 else 100.0,
        'reject_rate': (tot_reject / total_gross * 100) if total_gross > 0 else 0.0,
        'reproses_rate': (tot_reproses / total_gross * 100) if total_gross > 0 else 0.0,
    }


# ==========================================
# SUMMARY PRODUKSI PER NO BATCH (Filling / Press)
# ==========================================
_TABEL_OI = str.maketrans('OI', '01')


def kunci_batch(x):
    """Kunci pencocokan batch: huruf O = angka 0, huruf I = angka 1 (sama dengan engine compliance & query riwayat)."""
    return str(x).strip().upper().translate(_TABEL_OI)


def _modus_teks(seri, abaikan=('', '-', 'NAN', 'NONE')):
    """Nilai teks yang paling sering muncul (seri -> abjad terkecil). Murni Python agar cepat pada ribuan grup."""
    nilai = [str(x).strip() for x in seri]
    nilai = [x for x in nilai if x.upper() not in abaikan]
    if not nilai:
        return '-'
    hitung = {}
    for x in nilai:
        hitung[x] = hitung.get(x, 0) + 1
    tertinggi = max(hitung.values())
    return sorted(k for k, v in hitung.items() if v == tertinggi)[0]


def _status_periode(mulai, terakhir, p0, p1):
    sebelum = mulai < p0
    sesudah = terakhir > p1
    if sebelum and sesudah:
        return 'Lintas periode (sebelum & sesudah)'
    if sebelum:
        return 'Lanjutan dari sebelum periode'
    if sesudah:
        return 'Dimulai di periode, berlanjut setelahnya'
    return 'Selesai dalam periode'


KOLOM_RINGKASAN_BATCH = [
    'Tanggal Mulai', 'Tanggal Terakhir', 'Jumlah Hari', 'No Batch', 'Subbrand', 'Proses',
    'Output di Periode', 'Output Total Batch', 'Reject (QC)', 'Reproses (QC)', 'Quality Rate',
    'Output SIC (Total Batch)', 'Status'
]


def hitung_ringkasan_batch(df_oee, df_sic, df_qc, start_date, end_date):
    """
    Summary produksi per no batch untuk proses Filling dan Press.
    - df_oee / df_sic / df_qc : data SEMUA RIWAYAT batch terkait (sudah melalui clean_data), bukan hanya periode.
    - Batch yang tampil = batch yang punya baris OEE Filling/Press pada [start_date, end_date] (tanggal input, WIB).
    - 'Output di Periode' hanya yang jatuh di periode; 'Output Total Batch' = seluruh riwayat (semua mesin & hari).
    - Satu baris per (batch, proses). Proses lain (Mixing, Hammer, Packing, dst.) tidak dihitung.
    - Reject/Reproses dihitung langsung dari QC per batch (tanpa penggandaan oleh banyaknya baris OEE).
    """
    kosong = pd.DataFrame(columns=KOLOM_RINGKASAN_BATCH)
    if df_oee is None or df_oee.empty:
        return kosong

    p0, p1 = pd.Timestamp(start_date).normalize(), pd.Timestamp(end_date).normalize()

    def _siapkan(df):
        d = df.copy()
        d['_JENIS'] = d['NAMA_MESIN'].astype(str).str.strip().str.title()
        d = d[d['_JENIS'].str.contains('Filling|Press', case=False, na=False)].copy()
        d['PROSES_GRUP'] = np.where(d['_JENIS'].str.contains('Filling', case=False, na=False), 'Filling', 'Press')
        d['BATCH_KEY'] = d['NO_BATCH'].map(kunci_batch)
        return d

    o = _siapkan(df_oee)
    if o.empty:
        return kosong
    o['TGL'] = pd.to_datetime(o['TIMESTAMP'], errors='coerce').dt.normalize()
    o = o[o['TGL'].notna()]
    o['OUT'] = pd.to_numeric(o['CAPAIN_PRODUKSI_PCS'], errors='coerce').fillna(0)
    o['SUBBRAND_DISPLAY'] = o.apply(get_real_subbrand, axis=1)
    o['DI_PERIODE'] = (o['TGL'] >= p0) & (o['TGL'] <= p1)
    o['OUT_PERIODE'] = np.where(o['DI_PERIODE'], o['OUT'], 0)

    kunci = ['BATCH_KEY', 'PROSES_GRUP']
    agg = o.groupby(kunci).agg(
        _no_batch=('NO_BATCH', _modus_teks),
        Subbrand=('SUBBRAND_DISPLAY', _modus_teks),
        _mulai=('TGL', 'min'),
        _terakhir=('TGL', 'max'),
        **{'Jumlah Hari': ('TGL', 'nunique')},
        **{'Output di Periode': ('OUT_PERIODE', 'sum')},
        **{'Output Total Batch': ('OUT', 'sum')},
        _n_periode=('DI_PERIODE', 'sum'),
    ).reset_index()
    agg = agg[agg['_n_periode'] > 0].copy()
    if agg.empty:
        return kosong

    # SIC (pembanding) dan QC per batch & proses
    if df_sic is not None and not df_sic.empty:
        s = _siapkan(df_sic)
        s['_OUT'] = pd.to_numeric(s['OUTPUT_PCS'], errors='coerce').fillna(0)
        sic_g = s.groupby(kunci)['_OUT'].sum().rename('Output SIC (Total Batch)').reset_index()
        agg = agg.merge(sic_g, on=kunci, how='left')
    else:
        agg['Output SIC (Total Batch)'] = 0.0

    if df_qc is not None and not df_qc.empty:
        q = _siapkan(df_qc)
        q['_REJ'] = pd.to_numeric(q['REJECT_PCS'], errors='coerce').fillna(0)
        q['_REP'] = pd.to_numeric(q['REPROSES_PCS'], errors='coerce').fillna(0)
        qc_g = q.groupby(kunci).agg(**{'Reject (QC)': ('_REJ', 'sum'), 'Reproses (QC)': ('_REP', 'sum')}).reset_index()
        agg = agg.merge(qc_g, on=kunci, how='left')
    else:
        agg['Reject (QC)'] = 0.0
        agg['Reproses (QC)'] = 0.0

    for c in ('Output SIC (Total Batch)', 'Reject (QC)', 'Reproses (QC)'):
        agg[c] = agg[c].fillna(0.0)

    denom = agg['Output Total Batch'] + agg['Reject (QC)'] + agg['Reproses (QC)']
    agg['Quality Rate'] = np.where(denom > 0, agg['Output Total Batch'] / denom * 100, 100.0)
    agg['Tanggal Mulai'] = agg['_mulai'].dt.strftime('%Y-%m-%d')
    agg['Tanggal Terakhir'] = agg['_terakhir'].dt.strftime('%Y-%m-%d')
    agg['No Batch'] = agg['_no_batch']
    agg['Proses'] = agg['PROSES_GRUP']
    agg['Status'] = [_status_periode(m, t, p0, p1) for m, t in zip(agg['_mulai'], agg['_terakhir'])]

    return agg.sort_values(['_mulai', 'No Batch'], ascending=[False, True])[KOLOM_RINGKASAN_BATCH].reset_index(drop=True)


# ==========================================
# PENGELOMPOKAN PROSES: PRE-FILLING / FILLING / PACKING
# ==========================================
def kelompok_proses(nama_mesin):
    """
    Kelompok proses dari NAMA_MESIN (sudah dinormalisasi clean_data).
      Pre-Filling (Kg)  : 'Mixing', 'TR', 'Hammer'      (Timbang dikecualikan)
      Packing berbasis mesin (Pcs): 'Packing Mesin'    (Blister, Conveyer, Sealer/Kartoning)
      Packing manual (Pcs): 'Packing Manual'           (Packing Line / Line Packing, tanpa mesin)
    Filling & Press ditangani oleh Tab Filling dan tidak dikelompokkan di sini. Return None bila di luar kelompok.
    """
    n = str(nama_mesin).strip().upper()
    if n.startswith('MIXING'):
        return 'Mixing'
    if re.match(r'^TR(\b|$)', n):
        return 'TR'
    if n.startswith('HAMMER'):
        return 'Hammer'
    if any(k in n for k in ('BLISTER', 'CONVEYER', 'SEALER', 'KARTONING')):
        return 'Packing Mesin'
    if 'PACKING' in n:
        return 'Packing Manual'
    return None


def nominal_kg_mesin(teks_mesin):
    """Kapasitas nominal dari nama mesin, mis. 'Mixing 500 Kg - 107' -> 500. Tidak ada angka kg -> NaN."""
    m = re.search(r'MIXING\s+(\d+)\s*KG', str(teks_mesin).upper())
    return float(m.group(1)) if m else np.nan


def _label_mesin(nama_mesin, no_line):
    nm = str(nama_mesin).strip()
    if nm.upper() == 'TR':
        nm = 'TR'
    ln = _norm_line_target(no_line)
    return f"{nm} - {ln}" if ln else nm


def _modus_positif(seri):
    v = pd.to_numeric(seri, errors='coerce')
    v = v[v > 0]
    return v.mode().iloc[0] if len(v) else np.nan


KOLOM_PREFILLING = [
    'Tanggal Mulai', 'Tanggal Selesai', 'No Batch', 'Subbrand', 'Proses', 'Mesin',
    'Bobot Batch (Kg)', 'Sumber Kg', 'Durasi (Jam)', 'Kg per Jam', 'Man Power',
    'Reject (Kg)', 'Reproses (Kg)', 'Quality Rate'
]


def hitung_prefilling_runs(df_oee, df_sic, df_qc):
    """
    Satu baris = satu batch pada satu proses Pre-Filling (Mixing / TR / Hammer), dihitung dari RIWAYAT penuh batch.
    - Bobot batch (Kg): output SIC pada Mixing/TR/Hammer berulang di setiap cycle (bukan kumulatif), jadi dipakai SATU nilai
      (modus nilai > 0) per mesin, bukan dijumlahkan antar cycle. Bila SIC kosong/0 dipakai angka kapasitas dari nama mesin
      ('Mixing 500 Kg' -> 500). Bila keduanya tidak ada -> NaN ('Belum dicatat').
    - Tanggal Selesai = tanggal OEE terakhir batch pada proses tsb; output dihitung pada tanggal ini (tidak dobel antar periode).
    Return (df_runs, df_per_mesin).
    """
    kosong_r = pd.DataFrame(columns=KOLOM_PREFILLING + ['_mulai', '_selesai', '_kg', '_batch_key', '_reject', '_reproses'])
    kosong_m = pd.DataFrame(columns=['Proses', 'Mesin', 'Kg', '_selesai', '_batch_key'])
    if df_oee is None or df_oee.empty:
        return kosong_r, kosong_m

    GRUP = ('Mixing', 'TR', 'Hammer')
    o = df_oee.copy()
    o['GRUP'] = o['NAMA_MESIN'].map(kelompok_proses)
    o = o[o['GRUP'].isin(GRUP)].copy()
    if o.empty:
        return kosong_r, kosong_m
    o['BATCH_KEY'] = o['NO_BATCH'].map(kunci_batch)
    o['TGL'] = pd.to_datetime(o['TIMESTAMP'], errors='coerce').dt.normalize()
    o = o[o['TGL'].notna()]
    o['MENIT'] = pd.to_numeric(o.get('Durasi Bersih', 0), errors='coerce').fillna(0)
    o['MP'] = pd.to_numeric(o.get('JUMLAH_MAN_POWER', 0), errors='coerce').fillna(0)
    o['MESIN_KEY'] = [_label_mesin(a, b) for a, b in zip(o['NAMA_MESIN'], o.get('NO_MESIN_LINE', pd.Series('', index=o.index)))]
    o['SUBBRAND_DISPLAY'] = o.apply(get_real_subbrand, axis=1)

    agg = o.groupby(['BATCH_KEY', 'GRUP']).agg(
        _no_batch=('NO_BATCH', _modus_teks), Subbrand=('SUBBRAND_DISPLAY', _modus_teks),
        _mulai=('TGL', 'min'), _selesai=('TGL', 'max'), _menit=('MENIT', 'sum'), **{'Man Power': ('MP', 'max')},
        _mesin_oee=('MESIN_KEY', lambda x: sorted(set(x))),
    ).reset_index()

    # --- bobot dari SIC (modus nilai > 0 per mesin)
    bobot_sic = {}
    if df_sic is not None and not df_sic.empty:
        sc = df_sic.copy()
        sc['GRUP'] = sc['NAMA_MESIN'].map(kelompok_proses)
        sc = sc[sc['GRUP'].isin(GRUP)].copy()
        if not sc.empty:
            sc['BATCH_KEY'] = sc['NO_BATCH'].map(kunci_batch)
            sc['MESIN_KEY'] = [_label_mesin(a, b) for a, b in zip(sc['NAMA_MESIN'], sc.get('NO_MESIN_LINE', pd.Series('', index=sc.index)))]
            g = sc.groupby(['BATCH_KEY', 'GRUP', 'MESIN_KEY'])['OUTPUT_PCS'].apply(_modus_positif)
            for (bk, gr, mk), v in g.items():
                bobot_sic.setdefault((bk, gr), {})[mk] = v

    # --- reject / reproses QC per batch & proses
    qc_map = {}
    if df_qc is not None and not df_qc.empty:
        q = df_qc.copy()
        q['GRUP'] = q['NAMA_MESIN'].map(kelompok_proses)
        q = q[q['GRUP'].isin(GRUP)].copy()
        if not q.empty:
            q['BATCH_KEY'] = q['NO_BATCH'].map(kunci_batch)
            q['_REJ'] = pd.to_numeric(q['REJECT_PCS'], errors='coerce').fillna(0)
            q['_REP'] = pd.to_numeric(q['REPROSES_PCS'], errors='coerce').fillna(0)
            qq = q.groupby(['BATCH_KEY', 'GRUP'])[['_REJ', '_REP']].sum()
            for (bk, gr), r in qq.iterrows():
                qc_map[(bk, gr)] = (float(r['_REJ']), float(r['_REP']))

    baris, baris_mesin = [], []
    for r in agg.to_dict('records'):
        bk, gr = r['BATCH_KEY'], r['GRUP']
        sic_m = bobot_sic.get((bk, gr), {})
        # Mesin yang dihitung = mesin pada OEE batch ini. Baris SIC pada nomor mesin lain umumnya salah input (nyasar)
        # dan tidak dijumlahkan, agar bobot batch tidak terhitung ganda.
        total, sumber = 0.0, set()
        ada = False
        for mk in sorted(set(r['_mesin_oee'])):
            v = sic_m.get(mk, np.nan)
            sm = 'SIC'
            if pd.isna(v):
                v = nominal_kg_mesin(mk)
                sm = 'Nominal mesin'
            if pd.isna(v):
                continue
            ada = True
            total += float(v)
            sumber.add(sm)
            baris_mesin.append({'Proses': gr, 'Mesin': mk, 'Kg': float(v), '_selesai': r['_selesai'], '_batch_key': bk})
        if not ada:
            # Cadangan: nomor mesin OEE tidak cocok dengan SIC -> pakai bobot SIC (modus) satu kali
            nilai_sic = [x for x in sic_m.values() if not pd.isna(x)]
            if nilai_sic:
                v = float(pd.Series(nilai_sic).mode().iloc[0])
                ada, total = True, v
                sumber.add('SIC')
                baris_mesin.append({'Proses': gr, 'Mesin': ', '.join(sorted(set(r['_mesin_oee']))), 'Kg': v, '_selesai': r['_selesai'], '_batch_key': bk})
        kg = total if ada else np.nan
        sumber_txt = ' + '.join(sorted(sumber)) if ada else 'Belum dicatat'
        jam = r['_menit'] / 60.0
        rej, rep = qc_map.get((bk, gr), (0.0, 0.0))
        mutu = (kg / (kg + rej + rep) * 100) if (ada and (kg + rej + rep) > 0) else np.nan
        baris.append({
            'Tanggal Mulai': r['_mulai'].strftime('%Y-%m-%d'), 'Tanggal Selesai': r['_selesai'].strftime('%Y-%m-%d'),
            'No Batch': r['_no_batch'], 'Subbrand': r['Subbrand'], 'Proses': gr, 'Mesin': ', '.join(r['_mesin_oee']),
            'Bobot Batch (Kg)': kg, 'Sumber Kg': sumber_txt, 'Durasi (Jam)': round(jam, 2),
            'Kg per Jam': (kg / jam) if (ada and jam > 0) else np.nan, 'Man Power': r['Man Power'],
            'Reject (Kg)': rej, 'Reproses (Kg)': rep, 'Quality Rate': mutu,
            '_mulai': r['_mulai'], '_selesai': r['_selesai'], '_kg': kg, '_batch_key': bk, '_reject': rej, '_reproses': rep,
        })
    df_runs = pd.DataFrame(baris)
    df_m = pd.DataFrame(baris_mesin) if baris_mesin else kosong_m
    return df_runs, df_m


def filter_runs_periode(df_runs, df_per_mesin, start_date, end_date):
    """Ambil run/mesin yang Tanggal Selesai-nya jatuh di periode (setiap run dihitung sekali, pada tanggal selesainya)."""
    p0, p1 = pd.Timestamp(start_date).normalize(), pd.Timestamp(end_date).normalize()
    if df_runs is None or df_runs.empty:
        return df_runs, df_per_mesin
    r = df_runs[(df_runs['_selesai'] >= p0) & (df_runs['_selesai'] <= p1)].reset_index(drop=True)
    if df_per_mesin is None or df_per_mesin.empty:
        return r, df_per_mesin
    m = df_per_mesin[(df_per_mesin['_selesai'] >= p0) & (df_per_mesin['_selesai'] <= p1)].reset_index(drop=True)
    return r, m


def skor_prefilling(df_runs):
    """Scorecard per proses Pre-Filling (Mixing, TR, Hammer) dalam Kg. Tidak dijumlahkan antar proses (batch sama melewati beberapa proses)."""
    hasil = {}
    for g in ('Mixing', 'TR', 'Hammer'):
        d = df_runs[df_runs['Proses'] == g] if (df_runs is not None and not df_runs.empty) else pd.DataFrame()
        if d.empty:
            hasil[g] = {'output_kg': 0.0, 'jumlah_batch': 0, 'batch_tanpa_kg': 0, 'kg_per_jam': np.nan,
                        'quality': np.nan, 'reject_kg': 0.0, 'reproses_kg': 0.0, 'total_jam': 0.0}
            continue
        ada = d['_kg'].notna()
        jam = pd.to_numeric(d['Durasi (Jam)'], errors='coerce').fillna(0)
        kg_ada = float(d.loc[ada, '_kg'].sum())
        ok = ada & (jam > 0)
        kg_jam = float(d.loc[ok, '_kg'].sum() / jam[ok].sum()) if jam[ok].sum() > 0 else np.nan
        rej, rep = float(d.loc[ada, '_reject'].sum()), float(d.loc[ada, '_reproses'].sum())
        mutu = kg_ada / (kg_ada + rej + rep) * 100 if (kg_ada + rej + rep) > 0 else np.nan
        hasil[g] = {'output_kg': kg_ada, 'jumlah_batch': int(len(d)), 'batch_tanpa_kg': int((~ada).sum()),
                    'kg_per_jam': kg_jam, 'quality': mutu, 'reject_kg': rej, 'reproses_kg': rep,
                    'total_jam': float(jam.sum())}
    return hasil


# ==========================================
# PROSES PACKING (Pcs): manual (tanpa mesin) & berbasis mesin (Blister, Conveyer, Sealer/Kartoning)
# ==========================================
KOLOM_PACKING_DETAIL = [
    'Tanggal', 'No Batch', 'Subbrand', 'Kelompok', 'Mesin', 'Output (Pcs)', 'Reject Kemasan (OEE)',
    'Durasi (Menit)', 'Man Power', 'Pcs per Jam-Orang', 'Output per Jam', 'Target per Jam', 'Sumber Target', 'Performance'
]


def hitung_packing(df_oee, df_qc, df_sic, df_target):
    """
    Packing manual: Output, Reject, Quality, Produktivitas (Pcs per Jam-Orang). TIDAK ada OEE/Availability/Performance (tanpa mesin).
    Packing mesin (Blister, Conveyer, Sealer/Kartoning): Output, Reject, Quality, Output per Jam; Performance & OEE hanya dihitung
    dari baris yang punya target KHUSUS jenis mesin di master target (target umum subbrand & bawaan 2.500 pcs/jam TIDAK dipakai).
    Quality = Output / (Output + Reject QC + Reproses QC), sama dengan definisi di Tab Filling.
    """
    hasil = {'manual': None, 'mesin': None, 'detail': pd.DataFrame(columns=KOLOM_PACKING_DETAIL),
             'harian': pd.DataFrame(columns=['Tanggal', 'Kelompok', 'Output (Pcs)']),
             'per_mesin': pd.DataFrame(columns=['Kelompok', 'Mesin', 'Output (Pcs)', 'Reject Kemasan (OEE)', 'Durasi (Jam)']),
             'sic_mesin': pd.DataFrame(columns=['Mesin', 'Output SIC (Pcs)', 'Jumlah Batch'])}
    GR = ('Packing Manual', 'Packing Mesin')

    # --- QC per kelompok
    qc_sum = {g: (0.0, 0.0) for g in GR}
    if df_qc is not None and not df_qc.empty:
        q = df_qc.copy()
        q['KELOMPOK'] = q['NAMA_MESIN'].map(kelompok_proses)
        for g in GR:
            x = q[q['KELOMPOK'] == g]
            qc_sum[g] = (float(pd.to_numeric(x['REJECT_PCS'], errors='coerce').fillna(0).sum()),
                         float(pd.to_numeric(x['REPROSES_PCS'], errors='coerce').fillna(0).sum()))

    # --- SIC (pembanding & satu-satunya sumber untuk Sealer/Kartoning)
    if df_sic is not None and not df_sic.empty:
        sc = df_sic.copy()
        sc['KELOMPOK'] = sc['NAMA_MESIN'].map(kelompok_proses)
        sc = sc[sc['KELOMPOK'] == 'Packing Mesin'].copy()
        if not sc.empty:
            sc['_OUT'] = pd.to_numeric(sc['OUTPUT_PCS'], errors='coerce').fillna(0)
            sc['Mesin'] = sc['NAMA_MESIN'].astype(str).str.strip().str.title()
            hasil['sic_mesin'] = sc.groupby('Mesin').agg(**{'Output SIC (Pcs)': ('_OUT', 'sum'), 'Jumlah Batch': ('NO_BATCH', 'nunique')}).reset_index()

    if df_oee is None or df_oee.empty:
        return hasil
    o = df_oee.copy()
    o['KELOMPOK'] = o['NAMA_MESIN'].map(kelompok_proses)
    o = o[o['KELOMPOK'].isin(GR)].copy()
    if o.empty:
        return hasil

    o['TGL'] = pd.to_datetime(o['TIMESTAMP'], errors='coerce').dt.normalize()
    o['OUT'] = pd.to_numeric(o['CAPAIN_PRODUKSI_PCS'], errors='coerce').fillna(0)
    o['REJ'] = pd.to_numeric(o.get('KEMAS_RUSAK_PRODUKSI', 0), errors='coerce').fillna(0)
    o['MENIT'] = pd.to_numeric(o.get('Durasi Bersih', 0), errors='coerce').fillna(0)
    o['MP'] = pd.to_numeric(o.get('JUMLAH_MAN_POWER', 0), errors='coerce').fillna(0)
    o['MESIN_KEY'] = [_label_mesin(a, b) for a, b in zip(o['NAMA_MESIN'], o.get('NO_MESIN_LINE', pd.Series('', index=o.index)))]
    o['SUB'] = o.apply(get_real_subbrand, axis=1)
    o['JAM'] = o['MENIT'] / 60.0
    o['JAM_ORANG'] = o['JAM'] * o['MP']
    o['PCS_JAM_ORANG'] = np.where(o['JAM_ORANG'] > 0, o['OUT'] / o['JAM_ORANG'].replace(0, np.nan), np.nan)
    o['OUT_JAM'] = np.where(o['JAM'] > 0, o['OUT'] / o['JAM'].replace(0, np.nan), np.nan)

    # --- target & performance (hanya packing mesin, hanya baris yang punya target asli)
    lookup = build_target_dict(df_target)
    tgt, sumber, perf = [], [], []
    for r in o.itertuples(index=False):
        if r.KELOMPOK == 'Packing Mesin' and lookup:
            t, sm = get_target_info(r.SUB, r.NAMA_MESIN, r.NO_MESIN_LINE if hasattr(r, 'NO_MESIN_LINE') else '', lookup)
            # Target "Umum" per subbrand adalah kecepatan Filling/Press, bukan kapasitas Blister/Conveyer/Sealer.
            # Hanya target yang khusus jenis mesin (atau mesin & line) yang dipakai.
            if sm not in ('Jenis Mesin', 'Mesin & Line'):
                t, sm = np.nan, 'Belum ada target khusus mesin'
        elif r.KELOMPOK == 'Packing Mesin':
            t, sm = np.nan, 'Belum ada target khusus mesin'
        else:
            t, sm = np.nan, '-'
        tgt.append(t)
        sumber.append(sm)
        perf.append(min(r.OUT_JAM / t, 1.0) * 100 if (not pd.isna(t) and t > 0 and not pd.isna(r.OUT_JAM)) else np.nan)
    o['TARGET'], o['SUMBER_TARGET'], o['PERF'] = tgt, sumber, perf

    det = pd.DataFrame({
        'Tanggal': o['TGL'].dt.strftime('%Y-%m-%d'), 'No Batch': o['NO_BATCH'].astype(str).str.strip(), 'Subbrand': o['SUB'],
        'Kelompok': o['KELOMPOK'], 'Mesin': o['MESIN_KEY'], 'Output (Pcs)': o['OUT'], 'Reject Kemasan (OEE)': o['REJ'],
        'Durasi (Menit)': o['MENIT'], 'Man Power': o['MP'], 'Pcs per Jam-Orang': o['PCS_JAM_ORANG'], 'Output per Jam': o['OUT_JAM'],
        'Target per Jam': o['TARGET'], 'Sumber Target': o['SUMBER_TARGET'], 'Performance': o['PERF'],
    }).sort_values(['Tanggal', 'Mesin'], ascending=[False, True]).reset_index(drop=True)
    hasil['detail'] = det
    hasil['harian'] = o.groupby([o['TGL'].dt.strftime('%Y-%m-%d').rename('Tanggal'), 'KELOMPOK'])['OUT'].sum().rename('Output (Pcs)').reset_index().rename(columns={'KELOMPOK': 'Kelompok'})
    hasil['per_mesin'] = o.groupby(['KELOMPOK', 'MESIN_KEY']).agg(**{'Output (Pcs)': ('OUT', 'sum'), 'Reject Kemasan (OEE)': ('REJ', 'sum'), 'Durasi (Jam)': ('JAM', 'sum')}).reset_index().rename(columns={'KELOMPOK': 'Kelompok', 'MESIN_KEY': 'Mesin'})

    def _skor(g):
        x = o[o['KELOMPOK'] == g]
        if x.empty:
            return None
        out = float(x['OUT'].sum())
        rej_q, rep_q = qc_sum[g]
        mutu = out / (out + rej_q + rep_q) * 100 if (out + rej_q + rep_q) > 0 else np.nan
        d = {'output': out, 'reject_kemas': float(x['REJ'].sum()), 'qc_reject': rej_q, 'qc_reproses': rep_q, 'quality': mutu,
             'jumlah_batch': int(x['NO_BATCH'].map(kunci_batch).nunique()), 'jumlah_mesin': int(x['MESIN_KEY'].nunique())}
        ok = x['JAM_ORANG'] > 0
        d['pcs_jam_orang'] = float(x.loc[ok, 'OUT'].sum() / x.loc[ok, 'JAM_ORANG'].sum()) if ok.any() else np.nan
        d['man_power_rata2'] = float(x.loc[x['MP'] > 0, 'MP'].mean()) if (x['MP'] > 0).any() else np.nan
        okj = x['JAM'] > 0
        d['output_per_jam'] = float(x.loc[okj, 'OUT'].sum() / x.loc[okj, 'JAM'].sum()) if okj.any() else np.nan
        if g == 'Packing Mesin':
            ada_t = x['PERF'].notna()
            d['cakupan_target'] = float(ada_t.mean())
            d['performance'] = float(x.loc[ada_t, 'PERF'].mean()) if ada_t.any() else None
            d['availability'] = 100.0 if ada_t.any() else None
            d['oee'] = (mutu * d['performance'] / 100.0) if (ada_t.any() and not pd.isna(mutu)) else None
        return d
    hasil['manual'] = _skor('Packing Manual')
    hasil['mesin'] = _skor('Packing Mesin')
    return hasil


# ==========================================
# WIP TRACKING PER BATCH: Pre-Filling -> Filling/Press -> Packing
# ==========================================
CUTOFF_MENIT = 6 * 60 + 15      # batas hari kerja 06:15 (sama dengan engine compliance)


def tahap_proses(nama_mesin):
    """Tahap WIP dari NAMA_MESIN: 'Pre-Filling' (Mixing/TR/Hammer), 'Filling/Press', 'Packing'. Timbang & lainnya -> None."""
    g = kelompok_proses(nama_mesin)
    if g in ('Mixing', 'TR', 'Hammer'):
        return 'Pre-Filling'
    if g in ('Packing Manual', 'Packing Mesin'):
        return 'Packing'
    n = str(nama_mesin).strip().upper()
    if 'FILLING' in n or n.startswith('PRESS'):
        return 'Filling/Press'
    return None


def format_lead_time(jam):
    """
    Durasi (jam, float) -> teks: <1 jam = menit ('35m'); 1-24 jam = '5j 20m'; >=24 jam = '2 hari 4 jam'.
    Nilai negatif (tahap berikut mulai sebelum tahap sebelumnya selesai) = 'Paralel'. NaN = '-'.
    """
    if jam is None or pd.isna(jam):
        return '-'
    if jam < 0:
        return 'Paralel'
    menit = int(round(jam * 60))
    if menit < 60:
        return f"{menit}m"
    if menit < 24 * 60:
        j, m = divmod(menit, 60)
        return f"{j}j {m}m" if m else f"{j}j"
    hari, sisa = divmod(menit, 24 * 60)
    j = int(sisa / 60.0 + 0.5)
    if j == 24:
        hari, j = hari + 1, 0
    return f"{hari} hari {j} jam" if j else f"{hari} hari"


def format_jeda_hari(v):
    """Jeda antar hari proses (hari tanpa aktivitas): NaN='-' (hanya 1 hari), 0='Berurutan', n='n hari'."""
    if v is None or pd.isna(v):
        return '-'
    return 'Berurutan' if int(v) == 0 else f"{int(v)} hari"


def _siapkan_event_wip(df, sumber):
    """Ubah log OEE / SIC menjadi daftar event per mesin dengan TS_START, TS_END, PCS."""
    if df is None or df.empty:
        return pd.DataFrame()
    d = df.copy()
    d['TAHAP'] = d['NAMA_MESIN'].map(tahap_proses)
    d = d[d['TAHAP'].notna()].copy()
    if d.empty:
        return pd.DataFrame()
    d['GRUP'] = d['NAMA_MESIN'].map(kelompok_proses)
    d['BATCH_KEY'] = d['NO_BATCH'].map(kunci_batch)
    d['TS_END'] = pd.to_datetime(d['TIMESTAMP'], errors='coerce')
    d = d[d['TS_END'].notna()].copy()
    nama = d['NAMA_MESIN'].astype(str).str.strip()
    nama = nama.where(d['GRUP'] != 'Packing Manual', 'Packing Line')      # 'Line Packing' = 'Packing Line'
    d['NAMA'] = nama
    line = d['NO_MESIN_LINE'] if 'NO_MESIN_LINE' in d.columns else pd.Series('', index=d.index)
    d['MESIN_KEY'] = [_label_mesin(a, b) for a, b in zip(d['NAMA'], line)]
    if sumber == 'OEE':
        men = pd.to_numeric(d['Durasi Bersih'], errors='coerce').fillna(0) if 'Durasi Bersih' in d.columns else pd.Series(0, index=d.index)
        men = men.clip(lower=0, upper=1440)
        d['TS_START'] = d['TS_END'] - pd.to_timedelta(men, unit='m')      # OEE diisi di akhir proses -> jam mulai diperkirakan
        d['PCS'] = pd.to_numeric(d['CAPAIN_PRODUKSI_PCS'], errors='coerce').fillna(0)
        d['SUB'] = d.apply(get_real_subbrand, axis=1)
    else:
        d['TS_START'] = d['TS_END']
        d['PCS'] = pd.to_numeric(d['OUTPUT_PCS'], errors='coerce').fillna(0)
        d['SUB'] = d['SUBBRAND'].astype(str).str.strip() if 'SUBBRAND' in d.columns else '-'
    d['SUMBER'] = sumber
    d['HARI_KERJA'] = (d['TS_START'] - pd.Timedelta(minutes=CUTOFF_MENIT)).dt.normalize()
    return d[['BATCH_KEY', 'NO_BATCH', 'TAHAP', 'GRUP', 'NAMA', 'MESIN_KEY', 'TS_START', 'TS_END', 'PCS', 'SUB', 'SUMBER', 'HARI_KERJA']]


def _tandai_pcs_hitung(ev):
    """
    Pcs yang dihitung: OEE = angka resmi. SIC hanya dihitung bila terjadi SETELAH entri OEE terakhir mesin tsb
    (run yang masih berjalan / OEE belum diisi). Dengan begitu pcs tidak terhitung dobel (SIC dan OEE mencatat produksi yang sama).
    Sealer/Kartoning (tanpa form OEE) tidak ikut menjumlahkan pcs agar tidak dobel dengan Blister/Conveyer.
    """
    ev = ev.copy()
    ev['BERJALAN'] = False
    ev['PCS_HITUNG'] = 0.0
    if ev.empty:
        return ev
    last_oee = ev[ev['SUMBER'] == 'OEE'].groupby(['BATCH_KEY', 'MESIN_KEY'])['TS_END'].max().rename('LAST_OEE')
    ev = ev.merge(last_oee, on=['BATCH_KEY', 'MESIN_KEY'], how='left')
    sic = ev['SUMBER'] == 'SIC'
    ev.loc[sic, 'BERJALAN'] = ev.loc[sic, 'LAST_OEE'].isna() | (ev.loc[sic, 'TS_END'] > ev.loc[sic, 'LAST_OEE'])
    tanpa_oee = ev['NAMA'].str.upper().str.contains('SEALER|KARTONING', regex=True)
    ok = ((ev['SUMBER'] == 'OEE') | ev['BERJALAN']) & ~tanpa_oee
    ev.loc[ok, 'PCS_HITUNG'] = ev.loc[ok, 'PCS']
    return ev.drop(columns=['LAST_OEE'])


def _label_sumber_pcs(pcs_oee, pcs_sic_berjalan):
    if pcs_sic_berjalan > 0 and pcs_oee > 0:
        return 'OEE + SIC berjalan'
    if pcs_sic_berjalan > 0:
        return 'SIC (OEE belum ada)'
    return 'OEE'


KOLOM_WIP = [
    'No Batch', 'Subbrand', 'Tahap Terakhir',
    'Pre-Filling: Proses', 'Pre-Filling: Mulai', 'Pre-Filling: Selesai', 'Pre-Filling: Durasi', 'Pre-Filling: Bobot (Kg)',
    'Tunggu ke Filling/Press',
    'Filling/Press: Mulai', 'Filling/Press: Selesai', 'Filling/Press: Durasi', 'Filling/Press: Hari Proses',
    'Filling/Press: Jeda Terpanjang', 'Filling/Press: Pcs',
    'Tunggu ke Packing',
    'Packing: Mulai', 'Packing: Selesai', 'Packing: Durasi', 'Packing: Pcs',
    'Selisih FP vs Packing (Pcs)', 'Total Lead Time', 'Sumber Pcs',
]


def hitung_wip_batch(df_oee, df_sic, df_qc=None):
    """
    WIP per batch: Pre-Filling (Mixing/TR/Hammer, Kg) -> Filling/Press (Pcs) -> Packing (Pcs).
    Data harus RIWAYAT penuh batch (bukan hanya periode). Return (df_wip, df_fp_entri, df_timeline).
    Lead time dalam JAM (float) agar bisa diurutkan; tampilan diformat oleh format_lead_time / format_jeda_hari.
    """
    kosong = (pd.DataFrame(columns=KOLOM_WIP + ['_batch_key', '_mulai_awal']),
              pd.DataFrame(columns=['_batch_key', 'Tanggal Kerja', 'Mesin', 'Mulai', 'Selesai', 'Pcs OEE', 'Pcs SIC Berjalan', 'Pcs', 'Pcs Kumulatif', 'Sumber', 'Jeda (Hari)']),
              pd.DataFrame(columns=['_batch_key', 'Tahap', 'Label', 'Mulai', 'Selesai', 'Pcs']))
    ev = pd.concat([_siapkan_event_wip(df_oee, 'OEE'), _siapkan_event_wip(df_sic, 'SIC')], ignore_index=True)
    if ev.empty:
        return kosong
    ev = _tandai_pcs_hitung(ev)

    # ---------- Bobot Kg Pre-Filling (Mixing > TR > Hammer; satu nilai per batch, bukan penjumlahan antar proses)
    bobot = {}
    runs, _ = hitung_prefilling_runs(df_oee, df_sic, None)
    if runs is not None and not runs.empty:
        for g in ('Mixing', 'TR', 'Hammer'):
            r = runs[(runs['Proses'] == g) & runs['_kg'].notna()]
            for bk, kg in zip(r['_batch_key'], r['_kg']):
                bobot.setdefault(bk, (kg, g))
    pre_sic = ev[(ev['TAHAP'] == 'Pre-Filling') & (ev['SUMBER'] == 'SIC')]
    for (bk, g), x in pre_sic.groupby(['BATCH_KEY', 'GRUP']):          # cadangan: batch yang baru berjalan (OEE belum ada)
        if bk in bobot:
            continue
        v = _modus_positif(x['PCS'])
        if pd.isna(v):
            v = nominal_kg_mesin(x['MESIN_KEY'].iloc[0])
        if not pd.isna(v):
            bobot[bk] = (float(v), g)

    # ---------- Agregat per batch & tahap
    agg = ev.groupby(['BATCH_KEY', 'TAHAP']).agg(
        mulai=('TS_START', 'min'), selesai=('TS_END', 'max'), hari=('HARI_KERJA', 'nunique')).reset_index()
    stage = {(r.BATCH_KEY, r.TAHAP): r for r in agg.itertuples(index=False)}
    ev['PCS_OEE'] = np.where(ev['SUMBER'] == 'OEE', ev['PCS_HITUNG'], 0.0)
    ev['PCS_SIC'] = np.where(ev['SUMBER'] == 'SIC', ev['PCS_HITUNG'], 0.0)
    pcs_t = ev.groupby(['BATCH_KEY', 'TAHAP'])[['PCS_OEE', 'PCS_SIC']].sum().rename(columns={'PCS_OEE': 'oee', 'PCS_SIC': 'sic'}).to_dict('index')
    pre_proses = {}
    gp = ev[ev['TAHAP'] == 'Pre-Filling'].groupby(['BATCH_KEY', 'GRUP'])['TS_START'].min().reset_index().sort_values('TS_START')
    for bk, x in gp.groupby('BATCH_KEY'):
        pre_proses[bk] = ' → '.join(x['GRUP'])

    # ---------- Subbrand: OEE Filling/Press, lalu Packing, lalu Pre-Filling; cadangan SIC
    sub_oee = ev[ev['SUMBER'] == 'OEE'].groupby(['BATCH_KEY', 'TAHAP'])['SUB'].agg(_modus_teks).to_dict()
    sub_sic = ev[ev['SUMBER'] == 'SIC'].groupby('BATCH_KEY')['SUB'].agg(_modus_teks).to_dict()

    def _sub(bk):
        for tahap in ('Filling/Press', 'Packing', 'Pre-Filling'):
            m = sub_oee.get((bk, tahap), '-')
            if m != '-':
                return m
        return sub_sic.get(bk, '-')

    ev_idx = {bk: g for bk, g in ev.groupby('BATCH_KEY')}
    jam = lambda a, b: (b - a).total_seconds() / 3600.0
    baris = []
    for bk, g in ev_idx.items():
        no_batch = _modus_teks(g['NO_BATCH'])
        st_pre, st_fp, st_pk = stage.get((bk, 'Pre-Filling')), stage.get((bk, 'Filling/Press')), stage.get((bk, 'Packing'))
        pc_fp = pcs_t.get((bk, 'Filling/Press'), {'oee': 0.0, 'sic': 0.0})
        pc_pk = pcs_t.get((bk, 'Packing'), {'oee': 0.0, 'sic': 0.0})
        pcs_fp, pcs_pk = pc_fp['oee'] + pc_fp['sic'], pc_pk['oee'] + pc_pk['sic']

        # jeda terpanjang antar hari proses Filling/Press (hari tanpa aktivitas)
        jeda = np.nan
        if st_fp is not None:
            hari = sorted(g[g['TAHAP'] == 'Filling/Press']['HARI_KERJA'].unique())
            if len(hari) > 1:
                jeda = max((b - a).days - 1 for a, b in zip(hari, hari[1:]))

        semua_mulai = [x.mulai for x in (st_pre, st_fp, st_pk) if x is not None]
        semua_selesai = [x.selesai for x in (st_pre, st_fp, st_pk) if x is not None]
        tahap_terakhir = 'Packing' if st_pk is not None else ('Filling/Press' if st_fp is not None else 'Pre-Filling')
        sumber = []
        if st_fp is not None:
            sumber.append('FP ' + _label_sumber_pcs(pc_fp['oee'], pc_fp['sic']))
        if st_pk is not None:
            sumber.append('Packing ' + _label_sumber_pcs(pc_pk['oee'], pc_pk['sic']))
        kg = bobot.get(bk, (np.nan, ''))[0]

        baris.append({
            'No Batch': no_batch, 'Subbrand': _sub(bk), 'Tahap Terakhir': tahap_terakhir,
            'Pre-Filling: Proses': pre_proses.get(bk, '-'),
            'Pre-Filling: Mulai': st_pre.mulai if st_pre is not None else pd.NaT,
            'Pre-Filling: Selesai': st_pre.selesai if st_pre is not None else pd.NaT,
            'Pre-Filling: Durasi': jam(st_pre.mulai, st_pre.selesai) if st_pre is not None else np.nan,
            'Pre-Filling: Bobot (Kg)': kg,
            'Tunggu ke Filling/Press': jam(st_pre.selesai, st_fp.mulai) if (st_pre is not None and st_fp is not None) else np.nan,
            'Filling/Press: Mulai': st_fp.mulai if st_fp is not None else pd.NaT,
            'Filling/Press: Selesai': st_fp.selesai if st_fp is not None else pd.NaT,
            'Filling/Press: Durasi': jam(st_fp.mulai, st_fp.selesai) if st_fp is not None else np.nan,
            'Filling/Press: Hari Proses': st_fp.hari if st_fp is not None else np.nan,
            'Filling/Press: Jeda Terpanjang': jeda,
            'Filling/Press: Pcs': pcs_fp if st_fp is not None else np.nan,
            'Tunggu ke Packing': jam(st_fp.selesai, st_pk.mulai) if (st_fp is not None and st_pk is not None) else np.nan,
            'Packing: Mulai': st_pk.mulai if st_pk is not None else pd.NaT,
            'Packing: Selesai': st_pk.selesai if st_pk is not None else pd.NaT,
            'Packing: Durasi': jam(st_pk.mulai, st_pk.selesai) if st_pk is not None else np.nan,
            'Packing: Pcs': pcs_pk if st_pk is not None else np.nan,
            'Selisih FP vs Packing (Pcs)': (pcs_fp - pcs_pk) if st_fp is not None else np.nan,
            'Total Lead Time': jam(min(semua_mulai), max(semua_selesai)),
            'Sumber Pcs': '; '.join(sumber) if sumber else '-',
            '_batch_key': bk, '_mulai_awal': min(semua_mulai),
        })
    df_wip = pd.DataFrame(baris).sort_values('_mulai_awal', ascending=False).reset_index(drop=True)

    # ---------- Detail entri Filling/Press (hybrid: drill-down per batch)
    fp = ev[ev['TAHAP'] == 'Filling/Press']
    if fp.empty:
        df_fp = kosong[1]
    else:
        df_fp = fp.groupby(['BATCH_KEY', 'HARI_KERJA', 'MESIN_KEY']).agg(
            Mulai=('TS_START', 'min'), Selesai=('TS_END', 'max'),
            **{'Pcs OEE': ('PCS_OEE', 'sum'), 'Pcs SIC Berjalan': ('PCS_SIC', 'sum')}).reset_index()
        df_fp['Pcs'] = df_fp['Pcs OEE'] + df_fp['Pcs SIC Berjalan']
        df_fp['Sumber'] = [_label_sumber_pcs(a, b) for a, b in zip(df_fp['Pcs OEE'], df_fp['Pcs SIC Berjalan'])]
        df_fp = df_fp.sort_values(['BATCH_KEY', 'Mulai', 'MESIN_KEY']).reset_index(drop=True)
        df_fp['Pcs Kumulatif'] = df_fp.groupby('BATCH_KEY')['Pcs'].cumsum()
        prev_hari = df_fp.groupby('BATCH_KEY')['HARI_KERJA'].shift()
        beda = (df_fp['HARI_KERJA'] - prev_hari).dt.days
        df_fp['Jeda (Hari)'] = np.where(beda > 0, beda - 1, np.nan)       # hanya di entri pertama pada hari baru
        df_fp = df_fp.rename(columns={'BATCH_KEY': '_batch_key', 'HARI_KERJA': 'Tanggal Kerja', 'MESIN_KEY': 'Mesin'})

    # ---------- Timeline (Pre-Filling per proses, Filling/Press & Packing per hari kerja)
    partes = []
    pf = ev[ev['TAHAP'] == 'Pre-Filling'].groupby(['BATCH_KEY', 'GRUP']).agg(Mulai=('TS_START', 'min'), Selesai=('TS_END', 'max')).reset_index()
    if not pf.empty:
        partes.append(pd.DataFrame({'_batch_key': pf['BATCH_KEY'], 'Tahap': 'Pre-Filling', 'Label': pf['GRUP'],
                                    'Mulai': pf['Mulai'], 'Selesai': pf['Selesai'], 'Pcs': np.nan}))
    for tahap in ('Filling/Press', 'Packing'):
        x = ev[ev['TAHAP'] == tahap].groupby(['BATCH_KEY', 'HARI_KERJA']).agg(
            Mulai=('TS_START', 'min'), Selesai=('TS_END', 'max'), Pcs=('PCS_HITUNG', 'sum')).reset_index()
        if not x.empty:
            partes.append(pd.DataFrame({'_batch_key': x['BATCH_KEY'], 'Tahap': tahap,
                                        'Label': [f"{tahap} {h.strftime('%d/%m')}" for h in x['HARI_KERJA']],
                                        'Mulai': x['Mulai'], 'Selesai': x['Selesai'], 'Pcs': x['Pcs']}))
    df_tl = pd.concat(partes, ignore_index=True) if partes else kosong[2]
    return df_wip, df_fp, df_tl
