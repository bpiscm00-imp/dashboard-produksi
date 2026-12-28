import streamlit as st
import pandas as pd
import numpy as np
import plotly.express as px
from datetime import datetime, timedelta
import calendar

from compliance_engine import (
    get_rapport_cards_range,
    get_daily_compliance_trend,
    send_fonnte_wa,
    build_wa_msg_operator,
    build_wa_msg_qc,
    is_qc_status_patuh,
    get_wip_operational as raw_get_wip_operational,
    get_age_mixing as raw_get_age_mixing
)
from report_engine import generate_report, format_tanggal_id
try:
    from compliance_engine import ENGINE_VERSION
except ImportError:   # compliance_engine.py versi lama (belum punya penanda versi)
    ENGINE_VERSION = "LAMA - perlu diperbarui"
from kpi_core import (
    ALIAS_JENIS_MESIN, normalize_jenis_mesin, format_line_number, get_real_subbrand,
    DEFAULT_TARGET_PER_JAM, build_target_dict, get_target_info, get_target_capacity,
    calc_gross_per_jam, hitung_konteks_oee, hitung_komponen_oee_per_line,
    kunci_batch, hitung_ringkasan_batch, KOLOM_RINGKASAN_BATCH,
    kelompok_proses, hitung_prefilling_runs, filter_runs_periode, skor_prefilling, hitung_packing,
    tahap_proses, hitung_wip_batch, format_lead_time, format_jeda_hari, KOLOM_WIP,
)

st.set_page_config(page_title="Dashboard Produksi & Kepatuhan", layout="wide")

# ==========================================
# 1. KONEKSI SUPABASE POSTGRESQL & LOAD DATA
# ==========================================
conn = st.connection("postgres", type="sql")

SQL_OEE_TMPL = """
        SELECT 
            timestamp AS "TIMESTAMP",
            operator AS "OPERATOR",
            no_batch AS "NO_BATCH",
            spv_penanggung_jawab AS "SPV_PENANGGUNG_JAWAB",
            tanggal_produksi AS "TANGGAL_PRODUKSI",
            area AS "AREA",
            varian_produk AS "VARIAN_PRODUK",
            jam_mulai_aktual AS "JAM_MULAI_AKTUAL",
            jam_selesai_aktual AS "JAM_SELESAI_AKTUAL",
            waktu_istirahat_menit AS "WAKTU_ISTIRAHAT_MENIT",
            capain_produksi_pcs AS "CAPAIN_PRODUKSI_PCS",
            jumlah_man_power AS "JUMLAH_MAN_POWER",
            kemas_rusak_produksi AS "KEMAS_RUSAK_PRODUKSI",
            alasan_kemas_rusak AS "ALASAN_KEMAS_RUSAK",
            durasi_bersih_menit AS "Durasi Bersih",
            proses AS "PROSES",
            mesin_full AS "MESIN_FULL",
            no_mesin_line AS "NO_MESIN_LINE",
            nama_mesin AS "NAMA_MESIN"
        FROM t_oee_logs
        {where}
        ORDER BY timestamp ASC;
    """

SQL_SIC_TMPL = """
        SELECT 
            timestamp AS "TIMESTAMP",
            operator AS "OPERATOR",
            no_batch AS "NO_BATCH",
            subbrand AS "SUBBRAND",
            nama_mesin AS "NAMA_MESIN",
            no_mesin_line AS "NO_MESIN_LINE",
            cycle AS "CYCLE",
            status_alur AS "STATUS_ALUR",
            output_pcs AS "OUTPUT_PCS",
            alasan_khusus AS "ALASAN_KHUSUS",
            mesin_full AS "MESIN_FULL"
        FROM t_sic_logs
        {where}
        ORDER BY timestamp ASC;
    """

SQL_QC_TMPL = """
        SELECT 
            timestamp AS "TIMESTAMP",
            operator AS "OPERATOR",
            no_batch AS "NO_BATCH",
            subbrand AS "SUBBRAND",
            nama_mesin AS "NAMA_MESIN",
            no_mesin_line AS "NO_MESIN_LINE",
            status_monitoring AS "STATUS_MONITORING",
            status_monitoring AS "STATUS_ALUR",
            reject_pcs AS "REJECT_PCS",
            reproses_pcs AS "REPROSES_PCS",
            alasan_reject_repro AS "ALASAN_REJECT_REPRO",
            mesin_full AS "MESIN_FULL"
        FROM t_qc_logs
        {where}
        ORDER BY timestamp ASC;
    """

SQL_WHERE_PERIODE = "WHERE timestamp >= :start AND timestamp <= :end"
# Kunci batch toleran salah ketik: huruf O = angka 0, huruf I = angka 1 (sama dengan kpi_core.kunci_batch)
SQL_WHERE_BATCH = "WHERE translate(upper(btrim(no_batch)), 'OI', '01') = ANY(:keys)"

@st.cache_data(ttl=300, show_spinner=False)
def load_data_from_supabase(start_date, end_date):
    """
    Menarik data dari Supabase PostgreSQL dengan Server-Side Date Filtering.
    """
    # Filter tanggal dibaca sebagai WIB (+07:00). Kolom timestamp di Supabase bertipe timestamptz (disimpan UTC);
    # tanpa offset, tanggal akan dibaca UTC sehingga bergeser 7 jam dari waktu penginputan sebenarnya.
    start_str = f"{start_date} 00:00:00+07:00"
    end_str = f"{end_date} 23:59:59+07:00"




    params = {"start": start_str, "end": end_str}

    df_oee = conn.query(SQL_OEE_TMPL.format(where=SQL_WHERE_PERIODE), params=params, ttl=300)
    df_sic = conn.query(SQL_SIC_TMPL.format(where=SQL_WHERE_PERIODE), params=params, ttl=300)
    df_qc = conn.query(SQL_QC_TMPL.format(where=SQL_WHERE_PERIODE), params=params, ttl=300)

    # Master target kapasitas per subbrand (tabel t_master_target). Jika belum ada -> kosong.
    kolom_target = ['SUBBRAND', 'JENIS_MESIN', 'NO_MESIN_LINE', 'TARGET_PER_JAM']
    try:
        df_target = conn.query(
            'SELECT subbrand AS "SUBBRAND", jenis_mesin AS "JENIS_MESIN", no_mesin_line AS "NO_MESIN_LINE", '
            'target_per_jam AS "TARGET_PER_JAM" FROM t_master_target;',
            ttl=300
        )
    except Exception:
        try:
            # Skema lama (belum ada kolom jenis_mesin / no_mesin_line)
            df_target = conn.query(
                'SELECT subbrand AS "SUBBRAND", target_per_jam AS "TARGET_PER_JAM" FROM t_master_target;',
                ttl=300
            )
            df_target['JENIS_MESIN'] = None
            df_target['NO_MESIN_LINE'] = None
        except Exception:
            df_target = pd.DataFrame(columns=kolom_target)

    return df_qc, df_sic, df_oee, df_target

@st.cache_data(ttl=300, show_spinner=False)
def load_all_data_for_monthly_qc():
    """
    Menarik seluruh data historical khusus untuk grafik Tren Bulanan Tab 2.
    """
    query_oee_full = 'SELECT timestamp AS "TIMESTAMP", no_batch AS "NO_BATCH", proses AS "PROSES", mesin_full AS "MESIN_FULL", capain_produksi_pcs AS "CAPAIN_PRODUKSI_PCS" FROM t_oee_logs;'
    query_qc_full = 'SELECT timestamp AS "TIMESTAMP", no_batch AS "NO_BATCH", nama_mesin AS "NAMA_MESIN", no_mesin_line AS "NO_MESIN_LINE", reject_pcs AS "REJECT_PCS", reproses_pcs AS "REPROSES_PCS" FROM t_qc_logs;'

    try:
        df_oee_f = conn.query(query_oee_full, ttl=300)
        df_qc_f = conn.query(query_qc_full, ttl=300)
        
        # Samakan timezone: UTC -> WIB (tz-naive), sama seperti clean_data()
        for _df in (df_oee_f, df_qc_f):
            ts = pd.to_datetime(_df['TIMESTAMP'], utc=True, errors='coerce', format='mixed')
            _df['TIMESTAMP'] = ts.dt.tz_convert('Asia/Jakarta').dt.tz_localize(None)

        # t_oee_logs.nama_mesin kosong di DB -> nama mesin berasal dari kolom PROSES
        df_oee_f['NAMA_MESIN'] = normalize_jenis_mesin(df_oee_f['PROSES'])
        df_oee_f['NO_MESIN_LINE'] = df_oee_f['MESIN_FULL'].astype(str).str.extract(r'-\s*0*(\d+)')[0].fillna('')
        df_qc_f['NAMA_MESIN'] = normalize_jenis_mesin(df_qc_f['NAMA_MESIN'])
        return df_qc_f.reset_index(drop=True), df_oee_f.reset_index(drop=True)
    except Exception as e:
        st.warning(f"Gagal memuat data tren bulanan: {e}")
        return pd.DataFrame(), pd.DataFrame()

# ==========================================
# 2. CACHING FUNGSI KOMPUTASI BERAT ENGINE
# ==========================================
@st.cache_data(ttl=300, show_spinner=False)
def cached_get_wip_operational(df_sic, df_oee):
    res = raw_get_wip_operational(df_sic, df_oee)
    return res.reset_index(drop=True) if not res.empty else res

@st.cache_data(ttl=300, show_spinner=False)
def cached_get_age_mixing(df_sic, df_oee):
    res = raw_get_age_mixing(df_sic, df_oee)
    return res.reset_index(drop=True) if not res.empty else res

@st.cache_data(ttl=300, show_spinner=False)
def load_ringkasan_batch(batch_keys, start_date, end_date):
    """
    Summary produksi per batch (Filling/Press). Riwayat SELURUH tanggal dimuat hanya untuk batch yang beraktivitas
    pada periode, sehingga Output Total Batch tidak terpotong oleh filter tanggal.
    """
    keys = list(batch_keys)
    if not keys:
        return pd.DataFrame(columns=KOLOM_RINGKASAN_BATCH)
    params = {"keys": keys}
    r_oee = conn.query(SQL_OEE_TMPL.format(where=SQL_WHERE_BATCH), params=params, ttl=300)
    r_sic = conn.query(SQL_SIC_TMPL.format(where=SQL_WHERE_BATCH), params=params, ttl=300)
    r_qc = conn.query(SQL_QC_TMPL.format(where=SQL_WHERE_BATCH), params=params, ttl=300)
    c_qc, c_sic, c_oee, _, _ = clean_data(r_qc, r_sic, r_oee)
    return hitung_ringkasan_batch(c_oee, c_sic, c_qc, start_date, end_date)


@st.cache_data(ttl=300, show_spinner=False)
def load_prefilling_runs(batch_keys):
    """Riwayat penuh batch Pre-Filling (Mixing/TR/Hammer) -> satu baris per batch & proses, lengkap dengan bobot Kg."""
    keys = list(batch_keys)
    if not keys:
        return pd.DataFrame(), pd.DataFrame()
    params = {"keys": keys}
    r_oee = conn.query(SQL_OEE_TMPL.format(where=SQL_WHERE_BATCH), params=params, ttl=300)
    r_sic = conn.query(SQL_SIC_TMPL.format(where=SQL_WHERE_BATCH), params=params, ttl=300)
    r_qc = conn.query(SQL_QC_TMPL.format(where=SQL_WHERE_BATCH), params=params, ttl=300)
    c_qc, c_sic, c_oee, _, _ = clean_data(r_qc, r_sic, r_oee)
    return hitung_prefilling_runs(c_oee, c_sic, c_qc)


@st.cache_data(ttl=300, show_spinner=False)
def load_wip_batch(batch_keys):
    """Riwayat penuh batch (OEE + SIC) untuk tabel WIP: Pre-Filling -> Filling/Press -> Packing."""
    keys = list(batch_keys)
    if not keys:
        return hitung_wip_batch(pd.DataFrame(), pd.DataFrame(), None)
    params = {"keys": keys}
    r_oee = conn.query(SQL_OEE_TMPL.format(where=SQL_WHERE_BATCH), params=params, ttl=300)
    r_sic = conn.query(SQL_SIC_TMPL.format(where=SQL_WHERE_BATCH), params=params, ttl=300)
    r_qc = conn.query(SQL_QC_TMPL.format(where=SQL_WHERE_BATCH), params=params, ttl=300)
    c_qc, c_sic, c_oee, _, _ = clean_data(r_qc, r_sic, r_oee)
    return hitung_wip_batch(c_oee, c_sic, None)


@st.cache_data(ttl=300, show_spinner=False)
def load_data_kepatuhan(win_start, win_end):
    """Muat + bersihkan data untuk jendela waktu audit kepatuhan (terpisah dari rentang tanggal di sidebar)."""
    r_qc, r_sic, r_oee, _ = load_data_from_supabase(win_start, win_end)
    c_qc, c_sic, c_oee, _, _ = clean_data(r_qc, r_sic, r_oee)
    return c_oee, c_sic, c_qc


@st.cache_data(ttl=300, show_spinner=False)
def load_aktual_plan(awal, akhir):
    """Data aktual untuk plan vs aktual (satu sumber untuk semua tab). Definisi hitungan: plan_vs_aktual.py."""
    from plan_vs_aktual import TOLERANSI_HARI, aktual_kosong, hitung_aktual, proses_mesin, PROSES_KG
    # Form shift 3 / form terlambat diisi beberapa hari setelah tanggal kerjanya -> jendela muat dilebihkan
    win_end = min(akhir + timedelta(days=TOLERANSI_HARI), pd.Timestamp.now(tz="Asia/Jakarta").date())
    if awal > win_end:
        return aktual_kosong()
    r_qc, r_sic, r_oee, _ = load_data_from_supabase(awal, win_end)
    if r_oee.empty and r_sic.empty:
        return aktual_kosong()
    _, c_sic, c_oee, _, _ = clean_data(r_qc, r_sic, r_oee)
    h_oee = h_sic = None
    pre = c_oee[c_oee['NAMA_MESIN'].map(proses_mesin).isin(PROSES_KG)] if not c_oee.empty else c_oee
    if not pre.empty:
        params = {"keys": sorted({kunci_batch(x) for x in pre['NO_BATCH']})}
        q_oee, q_sic, q_qc = (conn.query(t.format(where=SQL_WHERE_BATCH), params=params, ttl=300) for t in (SQL_OEE_TMPL, SQL_SIC_TMPL, SQL_QC_TMPL))
        _, h_sic, h_oee, _, _ = clean_data(q_qc, q_sic, q_oee)
    return hitung_aktual(c_oee, c_sic, h_oee, h_sic)


@st.cache_data(ttl=300, show_spinner=False)
def cached_get_rapport_cards_range(df_oee, df_sic, df_qc, start_date, end_date):
    return get_rapport_cards_range(df_oee, df_sic, df_qc, start_date, end_date)

@st.cache_data(ttl=300, show_spinner=False)
def cached_get_daily_compliance_trend(df_oee, df_sic, df_qc, start_date, end_date):
    return get_daily_compliance_trend(df_oee, df_sic, df_qc, start_date, end_date)

# ==========================================
# 3. CLEANSING & PIPELINE PENGOLAHAN DATA
# ==========================================
# ==========================================
# NORMALISASI NAMA JENIS MESIN
# ==========================================
@st.cache_data(ttl=300, show_spinner=False)
def clean_data(df_qc, df_sic, df_oee):
    # 1. Pastikan setiap DataFrame memiliki RangeIndex murni (0..N)
    df_qc = df_qc.reset_index(drop=True)
    df_sic = df_sic.reset_index(drop=True)
    df_oee = df_oee.reset_index(drop=True)

    for df in [df_qc, df_sic, df_oee]:
        if 'NO_MESIN_LINE' not in df.columns:
            if 'MESIN_FULL' in df.columns:
                df['NO_MESIN_LINE'] = df['MESIN_FULL'].astype(str).str.extract(r'(\d+)')[0].fillna('')
            elif 'NO_MESIN' in df.columns:
                df['NO_MESIN_LINE'] = df['NO_MESIN'].astype(str)
            else:
                df['NO_MESIN_LINE'] = ''

        for col in ['NO_BATCH', 'NAMA_MESIN', 'SUBBRAND', 'VARIAN_PRODUK', 'NO_MESIN_LINE', 'MESIN_FULL', 'PROSES']:
            if col in df.columns:
                df[col] = df[col].fillna('').astype(str).str.strip().str.replace(r'\.0$', '', regex=True)
                df[col] = df[col].replace({'nan': '', 'None': '', 'NaN': '', '<NA>': ''})

        # NO_MESIN_LINE di t_oee_logs kosong di DB -> turunkan dari MESIN_FULL ("Press - 06" -> "6")
        if 'MESIN_FULL' in df.columns:
            no_line_kosong = df['NO_MESIN_LINE'] == ''
            line_dari_full = df['MESIN_FULL'].str.extract(r'-\s*0*(\d+)')[0].fillna('')
            df.loc[no_line_kosong, 'NO_MESIN_LINE'] = line_dari_full[no_line_kosong]

    def fix_timestamp(ts_series):
        """Normalisasi ke waktu WIB (Asia/Jakarta) tanpa info timezone (tz-naive)."""
        if pd.api.types.is_datetime64_any_dtype(ts_series):
            ts = ts_series
        else:
            # Coba parse ISO8601 (termasuk offset +00) apa adanya
            ts = pd.to_datetime(ts_series, utc=True, errors='coerce', format='mixed')
            if ts.isna().mean() > 0.5:
                # Fallback format lama (mis. data dari Google Sheets: 10.30.00 / 1,5)
                ts_clean = ts_series.astype(str).str.replace(',', '', regex=False).str.replace('.', ':', regex=False)
                ts = pd.to_datetime(ts_clean, dayfirst=True, format='mixed', errors='coerce')
        if getattr(ts.dt, 'tz', None) is not None:
            ts = ts.dt.tz_convert('Asia/Jakarta').dt.tz_localize(None)
        return ts

    df_qc['TIMESTAMP'] = fix_timestamp(df_qc['TIMESTAMP'])
    # FIX: jangan membuat kolom 'Timestamp' baru (menyebabkan kolom TIMESTAMP duplikat).
    if 'Timestamp' in df_sic.columns and 'TIMESTAMP' not in df_sic.columns:
        df_sic = df_sic.rename(columns={'Timestamp': 'TIMESTAMP'})
    df_sic['TIMESTAMP'] = fix_timestamp(df_sic['TIMESTAMP'])
    df_oee['TIMESTAMP'] = fix_timestamp(df_oee['TIMESTAMP'])

    if 'NAMA_MESIN' in df_qc.columns: df_qc['NAMA_MESIN'] = normalize_jenis_mesin(df_qc['NAMA_MESIN'])
    if 'NAMA_MESIN' in df_sic.columns: df_sic['NAMA_MESIN'] = normalize_jenis_mesin(df_sic['NAMA_MESIN'])
    if 'PROSES' in df_oee.columns: df_oee['NAMA_MESIN'] = normalize_jenis_mesin(df_oee['PROSES'])

    invalid_batches = ['', '-', 'nan', 'None', 'NAT']
    for df in [df_qc, df_sic, df_oee]:
        if 'NO_BATCH' in df.columns:
            df['NO_BATCH_CLEAN'] = df['NO_BATCH'].where(~df['NO_BATCH'].str.upper().isin(invalid_batches), np.nan)

    valid_batches = pd.concat([
        df_qc[['TIMESTAMP', 'NAMA_MESIN', 'NO_BATCH_CLEAN']].dropna(),
        df_sic[['TIMESTAMP', 'NAMA_MESIN', 'NO_BATCH_CLEAN']].dropna(),
        df_oee[['TIMESTAMP', 'NAMA_MESIN', 'NO_BATCH_CLEAN']].dropna()
    ], ignore_index=True)
    valid_batches['TANGGAL'] = valid_batches['TIMESTAMP'].dt.date
    
    ref_batch = valid_batches.groupby(['TANGGAL', 'NAMA_MESIN'])['NO_BATCH_CLEAN'].agg(lambda x: x.mode()[0] if not x.mode().empty else np.nan).to_dict()

    for df in [df_qc, df_sic, df_oee]:
        df['TANGGAL_TEMP'] = df['TIMESTAMP'].dt.date
        # Menggunakan List Comprehension tanpa re-indexing alignment:
        df['BATCH_FILLED'] = [ref_batch.get((t, m), np.nan) for t, m in zip(df['TANGGAL_TEMP'], df['NAMA_MESIN'])]
        df['NO_BATCH'] = df['NO_BATCH_CLEAN'].fillna(df['BATCH_FILLED']).fillna("")
        df.drop(columns=['NO_BATCH_CLEAN', 'TANGGAL_TEMP', 'BATCH_FILLED'], errors='ignore', inplace=True)

    def pisahkan_anomali_batch(df, sumber):
        kondisi_kosong = df['NO_BATCH'] == ""
        kondisi_timbang = df['NAMA_MESIN'].str.contains('Timbang', case=False, na=False)
        
        df_anomali = df[kondisi_kosong & ~kondisi_timbang].copy().reset_index(drop=True)
        df_anomali['SUMBER_DATA'] = sumber
        df_anomali['KETERANGAN_ANOMALI'] = 'No Batch Kosong (Bukan Proses Timbang)'
        
        df_bersih = df[~kondisi_kosong | kondisi_timbang].copy().reset_index(drop=True)
        return df_bersih, df_anomali

    df_qc, df_qc_anomali = pisahkan_anomali_batch(df_qc, 'QC')
    df_sic, df_sic_anomali = pisahkan_anomali_batch(df_sic, 'SIC')
    df_oee, df_oee_anomali = pisahkan_anomali_batch(df_oee, 'OEE')
    df_anomali_batch = pd.concat([df_qc_anomali, df_sic_anomali, df_oee_anomali], ignore_index=True)

    valid_qc = df_qc[df_qc['NO_BATCH'] != ""]
    valid_sic = df_sic[df_sic['NO_BATCH'] != ""]
    valid_oee = df_oee[df_oee['NO_BATCH'] != ""]

    all_batches = list(set(valid_qc['NO_BATCH']).union(set(valid_sic['NO_BATCH'])).union(set(valid_oee['NO_BATCH'])))
    
    sb_qc_map = valid_qc.groupby('NO_BATCH')['SUBBRAND'].first().to_dict() if 'SUBBRAND' in valid_qc.columns else {}
    sb_sic_map = valid_sic.groupby('NO_BATCH')['SUBBRAND'].first().to_dict() if 'SUBBRAND' in valid_sic.columns else {}
    sb_oee_map = valid_oee.groupby('NO_BATCH')['VARIAN_PRODUK'].first().to_dict() if 'VARIAN_PRODUK' in valid_oee.columns else {}

    master_sb = {}
    for b in all_batches:
        vals = [sb_qc_map.get(b, ''), sb_sic_map.get(b, ''), sb_oee_map.get(b, '')]
        valid_vals = [v for v in vals if v and str(v).upper() not in ['NAN', 'NONE', '']]
        master_sb[b] = valid_vals[0] if valid_vals else 'UNKNOWN'

    # Map dengan Dict murni
    df_qc['SUBBRAND_MASTER'] = df_qc['NO_BATCH'].map(dict(master_sb)).fillna('UNKNOWN')
    df_sic['SUBBRAND_MASTER'] = df_sic['NO_BATCH'].map(dict(master_sb)).fillna('UNKNOWN')
    df_oee['SUBBRAND_MASTER'] = df_oee['NO_BATCH'].map(dict(master_sb)).fillna('UNKNOWN')

    # Identifikasi Anomali Double Input SIC (>30 Menit)
    if 'CYCLE' in df_sic.columns:
        df_sic = df_sic.sort_values(by=['NO_BATCH', 'NAMA_MESIN', 'CYCLE', 'TIMESTAMP']).reset_index(drop=True)
        df_sic['TIME_DIFF'] = df_sic.groupby(['NO_BATCH', 'NAMA_MESIN', 'CYCLE'])['TIMESTAMP'].diff()
    else:
        df_sic = df_sic.sort_values(by=['NO_BATCH', 'NAMA_MESIN', 'TIMESTAMP']).reset_index(drop=True)
        df_sic['TIME_DIFF'] = df_sic.groupby(['NO_BATCH', 'NAMA_MESIN'])['TIMESTAMP'].diff()
    
    df_sic_anomali_double = df_sic[df_sic['TIME_DIFF'] > pd.Timedelta(minutes=30)].copy().reset_index(drop=True)
    if not df_sic_anomali_double.empty:
        df_sic_anomali_double['KETERANGAN_ANOMALI'] = 'Double Input SIC (>30 Menit)'
    
    df_sic_bersih = df_sic.copy()

    if 'OUTPUT_PCS' in df_sic_bersih.columns: df_sic_bersih['OUTPUT_PCS'] = pd.to_numeric(df_sic_bersih['OUTPUT_PCS'], errors='coerce').fillna(0)
    if 'REJECT_PCS' in df_qc.columns: df_qc['REJECT_PCS'] = pd.to_numeric(df_qc['REJECT_PCS'], errors='coerce').fillna(0)
    if 'REPROSES_PCS' in df_qc.columns: df_qc['REPROSES_PCS'] = pd.to_numeric(df_qc['REPROSES_PCS'], errors='coerce').fillna(0)
    if 'KEMAS_RUSAK_PRODUKSI' in df_oee.columns: df_oee['KEMAS_RUSAK_PRODUKSI'] = pd.to_numeric(df_oee['KEMAS_RUSAK_PRODUKSI'], errors='coerce').fillna(0)

    for df in [df_qc, df_sic_bersih, df_oee, df_sic_anomali_double, df_anomali_batch]:
        for col in df.select_dtypes(include=['object']).columns:
            df[col] = df[col].astype(str)

    return df_qc, df_sic_bersih, df_oee, df_sic_anomali_double, df_anomali_batch

# ==========================================
# 4. HELPER FUNCTIONS
# ==========================================
def apply_column_filters(df, key_prefix):
    """
    Filter per kolom untuk tabel. User memilih kolom yang ingin difilter, lalu:
      - kolom angka  -> slider rentang (min - max)
      - kolom teks   -> pilih nilai (multiselect) dan/atau cari teks yang mengandung kata kunci
    """
    if df.empty:
        return df

    df_f = df
    with st.expander("🔎 Filter per Kolom", expanded=False):
        kolom_dipilih = st.multiselect(
            "Pilih kolom yang ingin difilter:", list(df.columns), key=f"{key_prefix}_kolom"
        )

        for col in kolom_dipilih:
            if pd.api.types.is_numeric_dtype(df[col]):
                lo, hi = float(np.floor(df[col].min())), float(np.ceil(df[col].max()))
                if lo == hi:
                    st.caption(f"**{col}**: seluruh baris bernilai {lo:,.0f}")
                    continue
                step = 1.0 if (hi - lo) > 200 else 0.01
                rentang = st.slider(col, min_value=lo, max_value=hi, value=(lo, hi), step=step, key=f"{key_prefix}_{col}_rentang")
                df_f = df_f[df_f[col].between(rentang[0], rentang[1])]
            else:
                c1, c2 = st.columns([3, 2])
                opsi = sorted(df[col].astype(str).unique().tolist())
                nilai = c1.multiselect(f"{col} - pilih nilai", opsi, key=f"{key_prefix}_{col}_nilai")
                kata = c2.text_input(f"{col} - mengandung teks", key=f"{key_prefix}_{col}_kata")
                if nilai:
                    df_f = df_f[df_f[col].astype(str).isin(nilai)]
                if kata.strip():
                    df_f = df_f[df_f[col].astype(str).str.contains(kata.strip(), case=False, na=False, regex=False)]

        st.caption(f"Menampilkan {len(df_f):,} dari {len(df):,} baris")

    return df_f.reset_index(drop=True)

# ==========================================
# 5. EKSEKUSI TAMPILAN DASHBOARD
# ==========================================
st.title("🏭 Dashboard Cerdas Produksi, QC & Kepatuhan")

try:
    st.sidebar.header("Filter Data Global")
    st.sidebar.caption(f"⚙️ Versi engine compliance: {ENGINE_VERSION}")
    
    if st.sidebar.button("🔄 Sync / Refresh Data Terkini", use_container_width=True):
        st.cache_data.clear()
        st.rerun()

    today = pd.Timestamp.now().date()
    default_start = today.replace(day=1)
    default_end = today

    date_range = st.sidebar.date_input(
        "Pilih Rentang Tanggal Produksi:",
        value=(default_start, default_end)
    )

    if isinstance(date_range, tuple) and len(date_range) == 2:
        start_date, end_date = date_range
    elif isinstance(date_range, tuple) and len(date_range) == 1:
        start_date = end_date = date_range[0]
    else:
        start_date, end_date = default_start, default_end

    periode_info = f"{start_date.strftime('%d %b %Y')} s.d. {end_date.strftime('%d %b %Y')}"
    st.info(f"📅 **Periode Data Aktif:** {periode_info} *(Server-Side SQL Filter)*")

    with st.spinner("Memuat data dari Supabase PostgreSQL..."):
        raw_qc, raw_sic, raw_oee, df_target = load_data_from_supabase(start_date, end_date)
        df_qc, df_sic, df_oee, df_anomali_double, df_anomali_batch = clean_data(raw_qc, raw_sic, raw_oee)

    df_qc_full = df_qc.copy()
    df_sic_full = df_sic.copy()
    df_oee_full = df_oee.copy()

    # TAB NAVIGATION
    # Tab Planning TERSEMBUNYI secara default. Untuk menampilkan, isi di Streamlit Secrets: PLANNING_AKTIF = true
    planning_aktif = st.secrets.get("PLANNING_AKTIF", False) is True
    _tabs = st.tabs((["🗓️ Planning"] if planning_aktif else []) + [
        "📊 Proses Filling: Ringkasan & OEE",
        "🧪 Proses Pre-Filling (Kg)",
        "📦 Proses Packing (Pcs)",
        "🔍 Kualitas (QC) & Alur", 
        "⚠️ Verifikasi Data Anomali",
        "📋 Kepatuhan & Rapport Card",
        "🏭 Monitoring Operasional & WIP",
        "📄 Report Harian (H-1)"
    ])
    tab1, tab_pre, tab_pack, tab2, tab3, tab4, tab5, tab6 = _tabs[-8:]

    # ==========================================
    # TAB PLANNING: PAPAN HARIAN & ISI RENCANA
    # ==========================================
    if planning_aktif:
        from planning_ui import data_plan_report, tampilkan_planning, tampilkan_plan_vs_aktual
        with _tabs[0]:
            tampilkan_planning(conn, load_aktual_plan)

    # ==========================================
    # TAB 1: RINGKASAN EKSEKUTIF & OEE
    # ==========================================
    with tab1:
        st.subheader("Indikator Performa Utama (KPI) - Fokus OEE & Performa Subbrand")
        
        # Seluruh perhitungan KPI ada di kpi_core.hitung_konteks_oee (dipakai juga oleh Report Harian)
        _ctx = hitung_konteks_oee(df_oee, df_qc, df_sic, df_target)
        df_oee_perf = _ctx['df_oee_perf']
        df_oee_perf_fp = _ctx['df_oee_perf_fp']
        dict_target_subbrand = _ctx['dict_target_subbrand']
        total_reject_kemas_oee = _ctx['total_reject_kemas_oee']
        quality_rate = _ctx['quality_rate']
        performance_rate = _ctx['performance_rate']
        availability_rate = _ctx['availability_rate']
        nilai_oee = _ctx['nilai_oee']
        kondisi_fp = _ctx['kondisi_fp']
        total_output_fp = _ctx['total_output_fp']

        # Transparansi: subbrand yang belum punya target memakai default
        if not dict_target_subbrand:
            st.warning(f"⚠️ Master target (tabel `t_master_target`) kosong/belum ada. Semua subbrand memakai target default {DEFAULT_TARGET_PER_JAM:,.0f} pcs/jam, sehingga Performance & OEE belum akurat.")
        else:
            sb_tanpa_target = sorted(
                df_oee_perf_fp.loc[
                    (df_oee_perf_fp['SUMBER_TARGET'] == 'Default') & (df_oee_perf_fp['SUBBRAND_DISPLAY'] != '-'),
                    'SUBBRAND_DISPLAY'
                ].unique()
            )
            if sb_tanpa_target:
                with st.expander(f"⚠️ {len(sb_tanpa_target)} subbrand belum punya target (memakai default {DEFAULT_TARGET_PER_JAM:,.0f} pcs/jam)"):
                    st.write(sb_tanpa_target)

        col1, col2, col3, col4, col5, col6 = st.columns(6)
        col1.metric("Total Output (Filling & Press)", f"{total_output_fp:,.0f} Pcs")
        col2.metric("QTY Reject Kemasan (OEE)", f"{total_reject_kemas_oee:,.0f} Pcs")
        col3.metric("Quality Rate", f"{quality_rate * 100:.2f} %")
        col4.metric("Performance Rate (Gross FP)", f"{performance_rate * 100:.2f} %")
        col5.metric("Availability Rate", f"{availability_rate * 100:.0f} %")
        col6.metric("Nilai OEE", f"{nilai_oee:.2f} %")

        st.markdown("---")
        if planning_aktif:
            tampilkan_plan_vs_aktual(conn, load_aktual_plan, ('Press', 'Filling'), start_date, end_date,
                                     df_sic_lama=df_sic[kondisi_fp] if not df_sic.empty else df_sic, df_oee_lama=df_oee_perf_fp)
        
        col_chart1, col_chart2 = st.columns(2)
        with col_chart1:
            st.markdown("**10 Subbrand dengan Produksi Tertinggi (Pcs)**")
            if not df_sic.empty:
                output_per_brand = df_sic.groupby('SUBBRAND_MASTER')['OUTPUT_PCS'].sum().reset_index()
                output_per_brand = output_per_brand.sort_values(by='OUTPUT_PCS', ascending=False).head(10)
                
                fig_brand = px.bar(output_per_brand, x='OUTPUT_PCS', y='SUBBRAND_MASTER', orientation='h',
                                   labels={'OUTPUT_PCS': 'Total Output', 'SUBBRAND_MASTER': 'Varian Produk'},
                                   color='OUTPUT_PCS', color_continuous_scale='Blues')
                fig_brand.update_layout(yaxis={'categoryorder':'total ascending'}, showlegend=False, height=400)
                st.plotly_chart(fig_brand, use_container_width=True)
            else:
                st.info("Data SIC belum tersedia pada rentang tanggal ini.")

        with col_chart2:
            st.markdown("**Perbandingan Capaian (Khusus Mesin Filling & Press)**")
            df_sic_fp = df_sic[kondisi_fp].copy().reset_index(drop=True) if not df_sic.empty else pd.DataFrame()

            if not df_sic_fp.empty:
                capaian_mesin_sic = df_sic_fp.groupby('NAMA_MESIN')['OUTPUT_PCS'].median().round(0).reset_index()
                capaian_mesin_sic = capaian_mesin_sic.sort_values(by='OUTPUT_PCS', ascending=False).head(10)
                
                fig_mesin = px.bar(capaian_mesin_sic, x='NAMA_MESIN', y='OUTPUT_PCS',
                                   labels={'OUTPUT_PCS': 'Median Output / Cycle (Pcs)', 'NAMA_MESIN': 'Nama Mesin'},
                                   color='OUTPUT_PCS', color_continuous_scale='Teal', text='OUTPUT_PCS')
                fig_mesin.update_layout(height=400)
                st.plotly_chart(fig_mesin, use_container_width=True)
            else:
                st.info("Data Filling & Press belum tersedia.")

        st.markdown("---")
        st.markdown("### 📊 Analisis Komponen OEE per Nomor/Line Mesin")

        list_mesin_tren = sorted(df_sic_fp['NAMA_MESIN'].unique().tolist()) if not df_sic_fp.empty else []
        if list_mesin_tren:
            col_fil1, col_fil2 = st.columns([2, 3])
            with col_fil1:
                pilih_mesin_tren = st.selectbox("Pilih Jenis Mesin untuk Analisis Detail Line:", list_mesin_tren, key="sb_mesin_oee_tab1")
            with col_fil2:
                mode_tampilan = st.radio("Mode Tampilan Grafik Komponen OEE:", ["Agregat Total (Bar Chart)", "Tren Harian (Line Chart)"], horizontal=True, key="radio_oee_mode_tab1")

            df_oee_line_selected = df_oee_perf_fp[df_oee_perf_fp['NAMA_MESIN_KEY'].str.upper() == pilih_mesin_tren.upper()].copy().reset_index(drop=True)
            df_oee_line_selected['LINE_DISPLAY'] = df_oee_line_selected['NO_MESIN_LINE_KEY'].apply(format_line_number)

            if mode_tampilan == "Agregat Total (Bar Chart)":
                oee_by_line = hitung_komponen_oee_per_line(df_oee_line_selected)
                df_line_kpi = pd.DataFrame(oee_by_line)
                if not df_line_kpi.empty:
                    col_oee1, col_oee2 = st.columns(2)
                    with col_oee1:
                        st.markdown(f"**Nilai OEE Total ({pilih_mesin_tren})**")
                        fig_oee = px.bar(df_line_kpi, x='Nomor Mesin', y='OEE (%)', text='OEE (%)', color='OEE (%)', color_continuous_scale='Teal')
                        fig_oee.update_traces(texttemplate='%{text:.2f}%', textposition='outside')
                        fig_oee.update_layout(height=350, yaxis_range=[0, 115])
                        st.plotly_chart(fig_oee, use_container_width=True)

                    with col_oee2:
                        st.markdown(f"**Performance Rate Total ({pilih_mesin_tren})**")
                        fig_perf = px.bar(df_line_kpi, x='Nomor Mesin', y='Performance (%)', text='Performance (%)', color='Performance (%)', color_continuous_scale='Blues')
                        fig_perf.update_traces(texttemplate='%{text:.2f}%', textposition='outside')
                        fig_perf.update_layout(height=350, yaxis_range=[0, 115])
                        st.plotly_chart(fig_perf, use_container_width=True)

                    col_oee3, col_oee4 = st.columns(2)
                    with col_oee3:
                        st.markdown(f"**Quality Rate Total ({pilih_mesin_tren})**")
                        fig_qual = px.bar(df_line_kpi, x='Nomor Mesin', y='Quality (%)', text='Quality (%)', color='Quality (%)', color_continuous_scale='Greens')
                        fig_qual.update_traces(texttemplate='%{text:.2f}%', textposition='outside')
                        fig_qual.update_layout(height=350, yaxis_range=[0, 115])
                        st.plotly_chart(fig_qual, use_container_width=True)

                    with col_oee4:
                        st.markdown(f"**Availability Rate Total ({pilih_mesin_tren})**")
                        fig_avail = px.bar(df_line_kpi, x='Nomor Mesin', y='Availability (%)', text='Availability (%)', color='Availability (%)', color_continuous_scale='Purples')
                        fig_avail.update_traces(texttemplate='%{text:.0f}%', textposition='outside')
                        fig_avail.update_layout(height=350, yaxis_range=[0, 115])
                        st.plotly_chart(fig_avail, use_container_width=True)
                else:
                    st.info("Data komponen OEE per line belum tersedia.")
            else:
                df_oee_line_selected['TANGGAL'] = df_oee_line_selected['TIMESTAMP'].dt.date
                daily_oee_list = []
                for (tgl, line_name), group in df_oee_line_selected.groupby(['TANGGAL', 'LINE_DISPLAY']):
                    c_pcs = group['CAPAIN_PRODUKSI_PCS'].sum()
                    rej_pcs = group['REJECT_PCS'].sum()
                    rep_pcs = group['REPROSES_PCS'].sum()
                    den_q = c_pcs + rej_pcs + rep_pcs
                    q_line = (c_pcs / den_q * 100) if den_q > 0 else 100.0

                    valid_perf = group[group['GROSS_CAPAIAN_PER_JAM'] > 0]
                    p_line = (valid_perf['GROSS_CAPAIAN_PER_JAM'] / valid_perf['TARGET_SUBBRAND_JAM']).clip(upper=1.0).mean() * 100 if not valid_perf.empty else 85.0
                    a_line = 100.0
                    oee_line = (q_line / 100.0) * (p_line / 100.0) * (a_line / 100.0) * 100.0

                    daily_oee_list.append({'Tanggal': tgl, 'Nomor Mesin': line_name, 'OEE (%)': round(oee_line, 2), 'Performance (%)': round(p_line, 2), 'Quality (%)': round(q_line, 2), 'Availability (%)': round(a_line, 2)})

                df_daily_kpi = pd.DataFrame(daily_oee_list)
                if not df_daily_kpi.empty:
                    df_daily_kpi = df_daily_kpi.sort_values(by=['Tanggal', 'Nomor Mesin'])
                    col_oee1, col_oee2 = st.columns(2)
                    with col_oee1:
                        st.markdown(f"**Tren Harian Nilai OEE ({pilih_mesin_tren})**")
                        fig_oee = px.line(df_daily_kpi, x='Tanggal', y='OEE (%)', color='Nomor Mesin', markers=True)
                        fig_oee.update_traces(hovertemplate='<b>%{data.name}</b><br>Tanggal: %{x}<br>OEE: %{y:.2f}%<extra></extra>')
                        fig_oee.update_layout(height=350, yaxis_range=[0, 110], legend=dict(orientation="h", yanchor="bottom", y=-0.3, xanchor="center", x=0.5))
                        st.plotly_chart(fig_oee, use_container_width=True)

                    with col_oee2:
                        st.markdown(f"**Tren Harian Performance Rate ({pilih_mesin_tren})**")
                        fig_perf = px.line(df_daily_kpi, x='Tanggal', y='Performance (%)', color='Nomor Mesin', markers=True)
                        fig_perf.update_traces(hovertemplate='<b>%{data.name}</b><br>Tanggal: %{x}<br>Performance: %{y:.2f}%<extra></extra>')
                        fig_perf.update_layout(height=350, yaxis_range=[0, 110], legend=dict(orientation="h", yanchor="bottom", y=-0.3, xanchor="center", x=0.5))
                        st.plotly_chart(fig_perf, use_container_width=True)

                    col_oee3, col_oee4 = st.columns(2)
                    with col_oee3:
                        st.markdown(f"**Tren Harian Quality Rate ({pilih_mesin_tren})**")
                        fig_qual = px.line(df_daily_kpi, x='Tanggal', y='Quality (%)', color='Nomor Mesin', markers=True)
                        fig_qual.update_traces(hovertemplate='<b>%{data.name}</b><br>Tanggal: %{x}<br>Quality: %{y:.2f}%<extra></extra>')
                        fig_qual.update_layout(height=350, yaxis_range=[0, 110], legend=dict(orientation="h", yanchor="bottom", y=-0.3, xanchor="center", x=0.5))
                        st.plotly_chart(fig_qual, use_container_width=True)

                    with col_oee4:
                        st.markdown(f"**Tren Harian Availability Rate ({pilih_mesin_tren})**")
                        fig_avail = px.line(df_daily_kpi, x='Tanggal', y='Availability (%)', color='Nomor Mesin', markers=True)
                        fig_avail.update_traces(hovertemplate='<b>%{data.name}</b><br>Tanggal: %{x}<br>Availability: %{y:.0f}%<extra></extra>')
                        fig_avail.update_layout(height=350, yaxis_range=[0, 110], legend=dict(orientation="h", yanchor="bottom", y=-0.3, xanchor="center", x=0.5))
                        st.plotly_chart(fig_avail, use_container_width=True)
                else:
                    st.info("Data harian komponen OEE per line belum tersedia.")

            st.markdown("---")

            # TABEL DETAIL ANALISIS OEE (seluruh jenis mesin Filling & Press, bukan hanya yang dipilih)
            st.markdown("**📋 Tabel Detail Analisis OEE (Seluruh Mesin Filling & Press)**")
            if not df_oee_perf_fp.empty:
                df_table_oee = df_oee_perf_fp.copy()
                df_table_oee['LINE_DISPLAY'] = df_table_oee['NO_MESIN_LINE_KEY'].apply(format_line_number)
                df_table_oee['Tanggal Produksi'] = df_table_oee['TIMESTAMP'].dt.strftime('%Y-%m-%d')
                df_table_oee['Subbrand'] = df_table_oee['SUBBRAND_DISPLAY']
                df_table_oee['Jenis Mesin'] = df_table_oee['NAMA_MESIN_KEY']

                mesin_full_valid = df_table_oee['MESIN_FULL'].astype(str).str.strip().replace({'nan': '', 'None': ''}) if 'MESIN_FULL' in df_table_oee.columns else pd.Series('', index=df_table_oee.index)
                df_table_oee['Mesin_Full'] = np.where(
                    mesin_full_valid != '',
                    mesin_full_valid,
                    df_table_oee['NAMA_MESIN_KEY'] + " - " + df_table_oee['LINE_DISPLAY']
                )

                df_table_oee['Capaian Produksi Gross'] = df_table_oee['GROSS_OUTPUT_PCS']
                df_table_oee['Total Reject'] = df_table_oee['REJECT_PCS']
                df_table_oee['Total Repproses'] = df_table_oee['REPROSES_PCS']
                df_table_oee['Durasi'] = pd.to_numeric(df_table_oee['Durasi Bersih'], errors='coerce').fillna(0)

                df_table_oee['Capaian (Gross) / Jam'] = pd.to_numeric(df_table_oee['GROSS_CAPAIAN_PER_JAM'], errors='coerce').fillna(0)
                df_table_oee['Target Kapasitas / Jam'] = pd.to_numeric(df_table_oee['TARGET_SUBBRAND_JAM'], errors='coerce').fillna(0)
                df_table_oee['Sumber Target'] = df_table_oee['SUMBER_TARGET']

                df_table_oee['Availability'] = 100.0
                df_table_oee['Quality'] = df_table_oee.apply(lambda r: (r['CAPAIN_PRODUKSI_PCS'] / r['GROSS_OUTPUT_PCS'] * 100) if r['GROSS_OUTPUT_PCS'] > 0 else 100.0, axis=1)

                df_table_oee['Raw_Performance'] = df_table_oee.apply(lambda r: (r['GROSS_CAPAIAN_PER_JAM'] / r['TARGET_SUBBRAND_JAM'] * 100) if r['TARGET_SUBBRAND_JAM'] > 0 else 85.0, axis=1)
                df_table_oee['Performance'] = df_table_oee['Raw_Performance'].clip(upper=100.0)
                df_table_oee['Status Target'] = df_table_oee['Raw_Performance'].apply(lambda x: f"⚡ Over Target ({x:.1f}%)" if x > 100.0 else "✅ Normal")

                df_table_oee['OEE'] = (df_table_oee['Availability'] / 100) * (df_table_oee['Performance'] / 100) * (df_table_oee['Quality'] / 100) * 100

                kolom_tampil = [
                    'Tanggal Produksi', 'NO_BATCH', 'Subbrand', 'Jenis Mesin', 'Mesin_Full',
                    'Capaian Produksi Gross', 'Total Reject', 'Total Repproses',
                    'Durasi', 'Capaian (Gross) / Jam', 'Target Kapasitas / Jam', 'Sumber Target',
                    'Availability', 'Performance', 'Quality', 'OEE', 'Status Target'
                ]

                df_table_display = df_table_oee[kolom_tampil].rename(columns={'NO_BATCH': 'No Batch'}).sort_values(by='Tanggal Produksi', ascending=False).reset_index(drop=True)

                # Filter per kolom (opsional, dipilih user)
                df_table_display = apply_column_filters(df_table_display, key_prefix="oee_detail")

                st.dataframe(
                    df_table_display.style.format({
                        'Capaian Produksi Gross': '{:,.0f}',
                        'Total Reject': '{:,.0f}',
                        'Total Repproses': '{:,.0f}',
                        'Durasi': '{:,.0f}',
                        'Capaian (Gross) / Jam': '{:,.0f}',
                        'Target Kapasitas / Jam': '{:,.0f}',
                        'Availability': '{:.2f}%',
                        'Performance': '{:.2f}%',
                        'Quality': '{:.2f}%',
                        'OEE': '{:.2f}%'
                    }),
                    use_container_width=True
                )
            else:
                st.info("Tidak ada data detail OEE pada periode ini.")

            # ==========================================
            # TABEL SUMMARY PRODUKSI PER NO BATCH (FILLING / PRESS)
            # ==========================================
            st.markdown("---")
            st.markdown("### 🧾 Summary Produksi per No Batch (Filling & Press)")
            st.caption(
                "Menampilkan batch yang beraktivitas pada periode ini. **Output di Periode** mengikuti filter tanggal, sedangkan "
                "**Output Total Batch** mencakup seluruh riwayat batch (semua mesin dan hari, termasuk di luar periode). "
                "Hanya proses milik batch itu sendiri (Filling atau Press) yang dihitung. Satu batch dengan beberapa penulisan nama produk "
                "ditampilkan dengan nama yang paling sering dipakai."
            )

            if df_oee_perf_fp.empty:
                st.info("Tidak ada batch Filling/Press pada periode ini.")
            else:
                _keys_batch = tuple(sorted({kunci_batch(x) for x in df_oee_perf_fp['NO_BATCH'].dropna()}))
                df_batch = pd.DataFrame()
                try:
                    with st.spinner("Memuat riwayat batch..."):
                        df_batch = load_ringkasan_batch(_keys_batch, start_date, end_date)
                except Exception as e_batch:
                    st.error(f"Gagal memuat summary batch: {e_batch}")

                if df_batch.empty:
                    st.info("Tidak ada data summary batch untuk periode ini.")
                else:
                    fb1, fb2 = st.columns([1, 2])
                    with fb1:
                        pilih_proses_batch = st.multiselect("Proses:", ["Filling", "Press"], default=["Filling", "Press"], key="batch_filter_proses")
                    with fb2:
                        # Daftar subbrand mengikuti Proses yang dipilih; pilihan lama yang tidak relevan dibersihkan
                        opsi_sb_batch = sorted(df_batch[df_batch['Proses'].isin(pilih_proses_batch)]['Subbrand'].dropna().unique().tolist())
                        if "batch_filter_subbrand" in st.session_state:
                            st.session_state["batch_filter_subbrand"] = [x for x in st.session_state["batch_filter_subbrand"] if x in opsi_sb_batch]
                        pilih_sb_batch = st.multiselect("Subbrand (kosongkan = semua):", opsi_sb_batch, key="batch_filter_subbrand")

                    df_b_view = df_batch[df_batch['Proses'].isin(pilih_proses_batch)]
                    if pilih_sb_batch:
                        df_b_view = df_b_view[df_b_view['Subbrand'].isin(pilih_sb_batch)]
                    df_b_view = df_b_view.reset_index(drop=True)

                    mb1, mb2, mb3, mb4 = st.columns(4)
                    mb1.metric("Jumlah Batch", f"{len(df_b_view):,}")
                    mb2.metric("Output di Periode", f"{df_b_view['Output di Periode'].sum():,.0f} Pcs")
                    mb3.metric("Output Total Batch", f"{df_b_view['Output Total Batch'].sum():,.0f} Pcs")
                    mb4.metric("Batch Lintas Periode", f"{int((df_b_view['Status'] != 'Selesai dalam periode').sum()):,}")

                    if df_b_view.empty:
                        st.info("Tidak ada batch yang sesuai dengan filter Proses/Subbrand.")
                    else:
                        st.dataframe(
                            df_b_view.style.format({
                                'Output di Periode': '{:,.0f}',
                                'Output Total Batch': '{:,.0f}',
                                'Reject (QC)': '{:,.0f}',
                                'Reproses (QC)': '{:,.0f}',
                                'Quality Rate': '{:.2f}%',
                                'Output SIC (Total Batch)': '{:,.0f}',
                                'Jumlah Hari': '{:,.0f}',
                            }),
                            use_container_width=True
                        )

            # ANALISIS TREN & STABILITAS OUTPUT ANTAR CYCLE
            st.markdown("---")
            st.markdown("### 📈 Analisis Tren & Stabilitas Output antar Cycle")

            df_sic_tren = df_sic_fp[df_sic_fp['NAMA_MESIN'] == pilih_mesin_tren].copy().reset_index(drop=True) if not df_sic_fp.empty else pd.DataFrame()
            if not df_sic_tren.empty:
                if 'STATUS_ALUR' in df_sic_tren.columns:
                    kondisi_istirahat_sanitasi = df_sic_tren['STATUS_ALUR'].astype(str).str.contains('ISTIRAHAT|SANITASI|BREAK|STOP', case=False, na=False)
                    df_sic_produktif = df_sic_tren[(df_sic_tren['OUTPUT_PCS'] > 0) & (~kondisi_istirahat_sanitasi)].copy().reset_index(drop=True)
                else:
                    df_sic_produktif = df_sic_tren[df_sic_tren['OUTPUT_PCS'] > 0].copy().reset_index(drop=True)

                df_sic_produktif['NO_MESIN_LINE'] = df_sic_produktif['NO_MESIN_LINE'].apply(format_line_number) if 'NO_MESIN_LINE' in df_sic_produktif.columns else "Line Unknown"

                df_sic_produktif = df_sic_produktif.sort_values(by=['NO_BATCH', 'NO_MESIN_LINE', 'TIMESTAMP']).reset_index(drop=True)
                df_sic_produktif['CYCLE_AKTIF'] = df_sic_produktif.groupby(['NO_BATCH', 'NO_MESIN_LINE']).cumcount() + 1
                df_sic_produktif['DIFF_OUTPUT'] = df_sic_produktif.groupby(['NO_BATCH', 'NO_MESIN_LINE'])['OUTPUT_PCS'].diff().fillna(0)

                col_diff1, col_diff2 = st.columns(2)
                with col_diff1:
                    st.markdown(f"**Tren Rata-rata Output ({pilih_mesin_tren})**")
                    tren_cycle = df_sic_produktif[df_sic_produktif['CYCLE_AKTIF'] <= 10].groupby(['NO_MESIN_LINE', 'CYCLE_AKTIF'])['OUTPUT_PCS'].mean().round(0).reset_index()
                    if not tren_cycle.empty:
                        fig_tren = px.line(tren_cycle, x='CYCLE_AKTIF', y='OUTPUT_PCS', color='NO_MESIN_LINE', markers=True,
                                           labels={'OUTPUT_PCS': 'Rata-rata Output (Pcs)', 'CYCLE_AKTIF': 'Siklus Aktif ke-', 'NO_MESIN_LINE': 'Nomor Mesin'})
                        fig_tren.update_traces(hovertemplate='<b>%{data.name}</b><br>Siklus ke-%{x}<br>Output: %{y:,.0f} Pcs<extra></extra>')
                        fig_tren.update_xaxes(dtick=1) 
                        fig_tren.update_layout(legend=dict(orientation="h", yanchor="bottom", y=-0.3, xanchor="center", x=0.5))
                        st.plotly_chart(fig_tren, use_container_width=True)
                    else:
                        st.info("Data trend belum tersedia.")

                with col_diff2:
                    st.markdown(f"**Rata-rata Penurunan/Penambahan Output ({pilih_mesin_tren})**")
                    st.caption("*Melihat mesin mana yang paling stabil antar siklus.*")
                    df_diff_valid = df_sic_produktif[df_sic_produktif['CYCLE_AKTIF'] > 1]
                    diff_avg = df_diff_valid.groupby('NO_MESIN_LINE')['DIFF_OUTPUT'].mean().round(0).reset_index()
                    if not diff_avg.empty:
                        fig_diff = px.bar(diff_avg, x='NO_MESIN_LINE', y='DIFF_OUTPUT',
                                          labels={'DIFF_OUTPUT': 'Selisih Output (Pcs)', 'NO_MESIN_LINE': 'Nomor Mesin'},
                                          color='DIFF_OUTPUT', color_continuous_scale='RdBu', text='DIFF_OUTPUT')
                        fig_diff.add_hline(y=0, line_dash="dash", line_color="black")
                        st.plotly_chart(fig_diff, use_container_width=True)
                    else:
                        st.info("Data differensial belum cukup (butuh minimal 2 siklus aktif).")
            else:
                st.info("Data stabilitas siklus belum tersedia untuk mesin terpilih.")
        else:
            st.info("Data mesin belum tersedia pada periode terpilih.")

    # ==========================================
    # TAB 2: KUALITAS (QC) & ALUR
    # ==========================================
    with tab2:
        st.subheader("🔍 Ringkasan Performance Kualitas & Analisis Defect (QC)")

        tot_reject = pd.to_numeric(df_qc['REJECT_PCS'], errors='coerce').fillna(0).sum() if 'REJECT_PCS' in df_qc.columns else 0
        tot_reproses = pd.to_numeric(df_qc['REPROSES_PCS'], errors='coerce').fillna(0).sum() if 'REPROSES_PCS' in df_qc.columns else 0
        tot_capaian = pd.to_numeric(df_oee['CAPAIN_PRODUKSI_PCS'], errors='coerce').fillna(0).sum() if 'CAPAIN_PRODUKSI_PCS' in df_oee.columns else 0
        
        total_gross_qc = tot_capaian + tot_reject + tot_reproses
        overall_quality = (tot_capaian / total_gross_qc * 100) if total_gross_qc > 0 else 100.0

        q_col1, q_col2, q_col3, q_col4 = st.columns(4)
        q_col1.metric("Total Reject (QC)", f"{tot_reject:,.0f} Pcs")
        q_col2.metric("Total Repproses (QC)", f"{tot_reproses:,.0f} Pcs")
        q_col3.metric("Total Defect (QC)", f"{(tot_reject + tot_reproses):,.0f} Pcs")
        q_col4.metric("Overall Quality Rate", f"{overall_quality:.2f} %")

        st.markdown("---")
        st.markdown("### 📈 Tren Bulanan Reject Rate & Reproses Rate (Keseluruhan Periode Data)")
        
        df_qc_temp_full, df_oee_perf_full = load_all_data_for_monthly_qc()
        
        if not df_oee_perf_full.empty:
            df_qc_temp_full['NO_BATCH_KEY'] = df_qc_temp_full['NO_BATCH'].astype(str).str.strip()
            df_qc_temp_full['NAMA_MESIN_KEY'] = df_qc_temp_full['NAMA_MESIN'].astype(str).str.strip().str.title()
            df_qc_temp_full['NO_MESIN_LINE_KEY'] = df_qc_temp_full['NO_MESIN_LINE'].astype(str).str.strip().str.replace('.0', '', regex=False) if 'NO_MESIN_LINE' in df_qc_temp_full.columns else ''
            df_qc_temp_full['REJECT_PCS'] = pd.to_numeric(df_qc_temp_full['REJECT_PCS'], errors='coerce').fillna(0)
            df_qc_temp_full['REPROSES_PCS'] = pd.to_numeric(df_qc_temp_full['REPROSES_PCS'], errors='coerce').fillna(0)

            qc_grouped_full = df_qc_temp_full.groupby(['NO_BATCH_KEY', 'NAMA_MESIN_KEY', 'NO_MESIN_LINE_KEY']).agg({
                'REJECT_PCS': 'sum',
                'REPROSES_PCS': 'sum'
            }).reset_index()

            df_oee_perf_full['NO_BATCH_KEY'] = df_oee_perf_full['NO_BATCH'].astype(str).str.strip()
            df_oee_perf_full['NAMA_MESIN_KEY'] = df_oee_perf_full['NAMA_MESIN'].astype(str).str.strip().str.title()
            if 'NO_MESIN_LINE' in df_oee_perf_full.columns:
                df_oee_perf_full['NO_MESIN_LINE_KEY'] = df_oee_perf_full['NO_MESIN_LINE'].fillna('').astype(str).str.strip().str.replace('.0', '', regex=False).replace({'nan': '', 'None': ''})
                if 'MESIN_FULL' in df_oee_perf_full.columns:
                    _line_full = df_oee_perf_full['MESIN_FULL'].fillna('').astype(str).str.extract(r'-\s*0*(\d+)')[0].fillna('')
                    _kosong = df_oee_perf_full['NO_MESIN_LINE_KEY'] == ''
                    df_oee_perf_full.loc[_kosong, 'NO_MESIN_LINE_KEY'] = _line_full[_kosong]
            elif 'MESIN_FULL' in df_oee_perf_full.columns:
                df_oee_perf_full['NO_MESIN_LINE_KEY'] = df_oee_perf_full['MESIN_FULL'].astype(str).str.extract(r'(\d+)')[0].fillna('')
            else:
                df_oee_perf_full['NO_MESIN_LINE_KEY'] = ''

            df_oee_perf_full = df_oee_perf_full.merge(qc_grouped_full, on=['NO_BATCH_KEY', 'NAMA_MESIN_KEY', 'NO_MESIN_LINE_KEY'], how='left')
            df_oee_perf_full['REJECT_PCS'] = pd.to_numeric(df_oee_perf_full['REJECT_PCS'], errors='coerce').fillna(0)
            df_oee_perf_full['REPROSES_PCS'] = pd.to_numeric(df_oee_perf_full['REPROSES_PCS'], errors='coerce').fillna(0)
            df_oee_perf_full['CAPAIN_PRODUKSI_PCS'] = pd.to_numeric(df_oee_perf_full['CAPAIN_PRODUKSI_PCS'], errors='coerce').fillna(0)

            list_mesin_qc = sorted(df_oee_perf_full[df_oee_perf_full['NAMA_MESIN_KEY'].str.contains('Filling|Press', case=False, na=False)]['NAMA_MESIN_KEY'].unique().tolist())
            if not list_mesin_qc:
                list_mesin_qc = sorted(df_oee_perf_full['NAMA_MESIN_KEY'].unique().tolist())

            if list_mesin_qc:
                pilih_mesin_qc_bulanan = st.selectbox("Pilih Jenis Mesin untuk Tren QC:", list_mesin_qc, key="sb_mesin_qc_bulanan")

                df_qc_monthly = df_oee_perf_full[df_oee_perf_full['NAMA_MESIN_KEY'].str.upper() == pilih_mesin_qc_bulanan.upper()].copy().reset_index(drop=True)
                df_qc_monthly['BULAN_TAHUN'] = df_qc_monthly['TIMESTAMP'].dt.strftime('%Y-%m')

                monthly_summary = df_qc_monthly.groupby('BULAN_TAHUN').agg({
                    'CAPAIN_PRODUKSI_PCS': 'sum',
                    'REJECT_PCS': 'sum',
                    'REPROSES_PCS': 'sum'
                }).reset_index()

                monthly_summary['GROSS_OUTPUT'] = monthly_summary['CAPAIN_PRODUKSI_PCS'] + monthly_summary['REJECT_PCS'] + monthly_summary['REPROSES_PCS']
                monthly_summary['Reject Rate (%)'] = monthly_summary.apply(lambda r: (r['REJECT_PCS'] / r['GROSS_OUTPUT'] * 100) if r['GROSS_OUTPUT'] > 0 else 0.0, axis=1).round(2)
                monthly_summary['Reproses Rate (%)'] = monthly_summary.apply(lambda r: (r['REPROSES_PCS'] / r['GROSS_OUTPUT'] * 100) if r['GROSS_OUTPUT'] > 0 else 0.0, axis=1).round(2)
                monthly_summary = monthly_summary.sort_values(by='BULAN_TAHUN')

                col_m1, col_m2 = st.columns(2)
                with col_m1:
                    st.markdown(f"**Tren Bulanan Reject Rate (%) - {pilih_mesin_qc_bulanan}**")
                    if not monthly_summary.empty:
                        fig_rej_m = px.line(monthly_summary, x='BULAN_TAHUN', y='Reject Rate (%)', markers=True, color_discrete_sequence=['#EF553B'],
                                            labels={'BULAN_TAHUN': 'Bulan', 'Reject Rate (%)': 'Reject Rate (%)'})
                        fig_rej_m.update_traces(hovertemplate='Bulan: %{x}<br>Reject Rate: %{y:.2f}%<extra></extra>')
                        fig_rej_m.update_layout(height=350)
                        st.plotly_chart(fig_rej_m, use_container_width=True)
                    else:
                        st.info("Data tren bulanan belum tersedia.")

                with col_m2:
                    st.markdown(f"**Tren Bulanan Reproses Rate (%) - {pilih_mesin_qc_bulanan}**")
                    if not monthly_summary.empty:
                        fig_rep_m = px.line(monthly_summary, x='BULAN_TAHUN', y='Reproses Rate (%)', markers=True, color_discrete_sequence=['#FECB52'],
                                            labels={'BULAN_TAHUN': 'Bulan', 'Reproses Rate (%)': 'Reproses Rate (%)'})
                        fig_rep_m.update_traces(hovertemplate='Bulan: %{x}<br>Reproses Rate: %{y:.2f}%<extra></extra>')
                        fig_rep_m.update_layout(height=350)
                        st.plotly_chart(fig_rep_m, use_container_width=True)
                    else:
                        st.info("Data tren bulanan belum tersedia.")

                st.markdown("---")
                st.markdown(f"### 📊 Perbandingan Defect Rate per Line Mesin ({pilih_mesin_qc_bulanan})")
                st.caption("Menampilkan persentase Reject Rate (%) dan Reproses Rate (%) untuk setiap line mesin pada periode aktif.")

                df_qc_line_data = df_oee_perf[df_oee_perf['NAMA_MESIN_KEY'].str.upper() == pilih_mesin_qc_bulanan.upper()].copy().reset_index(drop=True) if not df_oee_perf.empty else pd.DataFrame()

                if not df_qc_line_data.empty:
                    df_qc_line_data['LINE_DISPLAY'] = df_qc_line_data['NO_MESIN_LINE_KEY'].apply(format_line_number)
                    
                    summary_line_qc = df_qc_line_data.groupby('LINE_DISPLAY').agg({
                        'CAPAIN_PRODUKSI_PCS': 'sum',
                        'REJECT_PCS': 'sum',
                        'REPROSES_PCS': 'sum'
                    }).reset_index()

                    summary_line_qc['GROSS_OUTPUT'] = summary_line_qc['CAPAIN_PRODUKSI_PCS'] + summary_line_qc['REJECT_PCS'] + summary_line_qc['REPROSES_PCS']
                    summary_line_qc['Reject Rate (%)'] = summary_line_qc.apply(lambda r: (r['REJECT_PCS'] / r['GROSS_OUTPUT'] * 100) if r['GROSS_OUTPUT'] > 0 else 0.0, axis=1).round(2)
                    summary_line_qc['Reproses Rate (%)'] = summary_line_qc.apply(lambda r: (r['REPROSES_PCS'] / r['GROSS_OUTPUT'] * 100) if r['GROSS_OUTPUT'] > 0 else 0.0, axis=1).round(2)
                    summary_line_qc = summary_line_qc.sort_values(by='LINE_DISPLAY')

                    col_c1, col_c2 = st.columns(2)
                    with col_c1:
                        st.markdown(f"**Reject Rate (%) per Line Mesin ({pilih_mesin_qc_bulanan})**")
                        if not summary_line_qc.empty:
                            fig_bar_rej = px.bar(
                                summary_line_qc, x='LINE_DISPLAY', y='Reject Rate (%)',
                                text='Reject Rate (%)', color='Reject Rate (%)', color_continuous_scale='Reds',
                                labels={'LINE_DISPLAY': 'Nomor Mesin', 'Reject Rate (%)': 'Reject Rate (%)'}
                            )
                            max_rej = summary_line_qc['Reject Rate (%)'].max()
                            fig_bar_rej.update_traces(texttemplate='%{text:.2f}%', textposition='outside')
                            fig_bar_rej.update_layout(height=350, yaxis_range=[0, max(max_rej * 1.25, 5)], showlegend=False)
                            st.plotly_chart(fig_bar_rej, use_container_width=True)
                        else:
                            st.info("Data tidak tersedia.")

                    with col_c2:
                        st.markdown(f"**Reproses Rate (%) per Line Mesin ({pilih_mesin_qc_bulanan})**")
                        if not summary_line_qc.empty:
                            fig_bar_rep = px.bar(
                                summary_line_qc, x='LINE_DISPLAY', y='Reproses Rate (%)',
                                text='Reproses Rate (%)', color='Reproses Rate (%)', color_continuous_scale='YlOrBr',
                                labels={'LINE_DISPLAY': 'Nomor Mesin', 'Reproses Rate (%)': 'Reproses Rate (%)'}
                            )
                            max_rep = summary_line_qc['Reproses Rate (%)'].max()
                            fig_bar_rep.update_traces(texttemplate='%{text:.2f}%', textposition='outside')
                            fig_bar_rep.update_layout(height=350, yaxis_range=[0, max(max_rep * 1.25, 5)], showlegend=False)
                            st.plotly_chart(fig_bar_rep, use_container_width=True)
                        else:
                            st.info("Data tidak tersedia.")
                else:
                    st.info("Tidak ada data kualitas per line untuk jenis mesin yang dipilih pada rentang tanggal ini.")
        else:
            st.info("Data kualitas bulanan belum tersedia.")

    # ==========================================
    # TAB 3: VERIFIKASI ANOMALI
    # ==========================================
    with tab3:
        st.subheader("Daftar Data Anomali (Perlu Pengecekan Admin)")
        st.info("Data di bawah ini telah disingkirkan dari perhitungan grafik utama agar tidak merusak akurasi perhitungan.")
        
        st.markdown("**1. Data Double Input SIC (Selisih > 30 Menit)**")
        st.dataframe(df_anomali_double, use_container_width=True)
        
        st.markdown("**2. Data No Batch Tidak Valid (Selain Proses Timbang)**")
        st.dataframe(df_anomali_batch, use_container_width=True)

    # ==========================================
    # TAB 4: KEPATUHAN & RAPPORT CARD COMPLIANCE
    # ==========================================
    with tab4:
        st.subheader("📋 Rapport Card Compliance Operator & Missed QC Checklist")
        
        # Fitur kirim WhatsApp (Fonnte) NONAKTIF secara default. Untuk mengaktifkan kembali, isi di Streamlit Secrets:
        #   WA_AKTIF = true, FONNTE_TOKEN = "...", WA_TARGET = "..."   (token & nomor jangan ditulis di kode)
        fonnte_token = st.secrets.get("FONNTE_TOKEN", "")
        wa_target_no = st.secrets.get("WA_TARGET", "")
        wa_aktif = st.secrets.get("WA_AKTIF", False) is True and bool(fonnte_token) and bool(wa_target_no)
        
        col_m1, col_m2 = st.columns([2, 3])
        with col_m1:
            mode_audit = st.radio("Pilih Opsi Tampilan Audit:", ["Harian (Specific Date)", "Bulanan (Full Month)"], horizontal=True)
        
        max_dt = df_oee_full['TIMESTAMP'].max() if not df_oee_full.empty and pd.notna(df_oee_full['TIMESTAMP'].max()) else pd.Timestamp.now()
        
        if mode_audit == "Harian (Specific Date)":
            with col_m2:
                audit_date = st.date_input("Pilih Tanggal Audit Kepatuhan:", value=(max_dt - timedelta(days=1)).date())
                start_audit_str = audit_date.strftime("%Y-%m-%d")
                end_audit_str = audit_date.strftime("%Y-%m-%d")
                periode_judul = f"Tanggal {audit_date.strftime('%d %B %Y')}"
                
                start_trend_str = (audit_date - timedelta(days=6)).strftime("%Y-%m-%d")
                end_trend_str = end_audit_str
                judul_trend = f"Tren Kepatuhan 7 Hari Terakhir ({(audit_date - timedelta(days=6)).strftime('%d %b')} s.d. {audit_date.strftime('%d %b %Y')})"
        else:
            with col_m2:
                col_bln, col_thn = st.columns(2)
                with col_bln:
                    pilih_bulan = st.selectbox("Pilih Bulan:", list(range(1, 13)), index=max_dt.month - 1, format_func=lambda x: datetime(2000, x, 1).strftime('%B'))
                with col_thn:
                    pilih_tahun = st.number_input("Pilih Tahun:", min_value=2024, max_value=2030, value=max_dt.year)
                
                last_day = calendar.monthrange(pilih_tahun, pilih_bulan)[1]
                start_audit_str = f"{pilih_tahun:04d}-{pilih_bulan:02d}-01"
                end_audit_str = f"{pilih_tahun:04d}-{pilih_bulan:02d}-{last_day:02d}"
                periode_judul = f"Bulan {datetime(pilih_tahun, pilih_bulan, 1).strftime('%B %Y')}"
                
                start_trend_str = start_audit_str
                end_trend_str = end_audit_str
                judul_trend = f"Tren Kepatuhan Harian ({periode_judul})"

        # Data kepatuhan dimuat sesuai tanggal/bulan audit yang dipilih, TIDAK bergantung pada rentang tanggal di sidebar.
        # (Mis. pada awal bulan sidebar hanya berisi tanggal 1, sehingga audit hari terakhir bulan lalu tidak lengkap.)
        # Jendela = (awal audit / awal tren) - 1 hari s.d. akhir audit + 1 hari, agar tanggal kerja (cut-off 06:15) lengkap.
        _hari_ini = pd.Timestamp.now(tz="Asia/Jakarta").date()
        _win_start = min(pd.Timestamp(start_audit_str).date(), pd.Timestamp(start_trend_str).date()) - timedelta(days=1)
        _win_end = min(pd.Timestamp(end_audit_str).date() + timedelta(days=1), _hari_ini)
        if start_date <= _win_start and end_date >= _win_end:
            df_oee_k, df_sic_k, df_qc_k = df_oee_full, df_sic_full, df_qc_full
        else:
            with st.spinner("Memuat data kepatuhan sesuai tanggal audit..."):
                df_oee_k, df_sic_k, df_qc_k = load_data_kepatuhan(_win_start, _win_end)
        st.caption(f"Data kepatuhan dimuat untuk {_win_start.strftime('%d %b %Y')} s.d. {_win_end.strftime('%d %b %Y')} (mengikuti tanggal audit, bukan filter sidebar).")

        compliance_res = cached_get_rapport_cards_range(df_oee_k, df_sic_k, df_qc_k, start_audit_str, end_audit_str)

        c1, c2, c3 = st.columns(3)
        c1.metric("Kepatuhan Dept OEE - SIC", compliance_res['skorDeptOEESIC'])
        c2.metric("Kepatuhan Dept QC", compliance_res['skorDeptQC'])
        c3.metric("Akurasi Output (OEE vs SIC)", compliance_res['skorAkurasi'])

        st.markdown("---")
        st.markdown(f"### 📈 {judul_trend}")
        
        df_daily_trend = cached_get_daily_compliance_trend(df_oee_k, df_sic_k, df_qc_k, start_trend_str, end_trend_str)

        if not df_daily_trend.empty:
            df_trend_melted = df_daily_trend.melt(
                id_vars=['Tanggal'], 
                value_vars=['Tim Produksi (OEE & SIC)', 'Tim QC (Inspector)'],
                var_name='Tim', 
                value_name='Compliance Rate (%)'
            ).dropna()

            fig_trend = px.line(
                df_trend_melted, x='Tanggal', y='Compliance Rate (%)', color='Tim', markers=True,
                color_discrete_map={'Tim Produksi (OEE & SIC)': '#008080', 'Tim QC (Inspector)': '#2B5B84'}
            )
            fig_trend.update_traces(hovertemplate='<b>%{data.name}</b><br>Tanggal: %{x}<br>Compliance Rate: %{y:.1f}%<extra></extra>')
            fig_trend.update_layout(height=350, yaxis_range=[0, 110], legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1))
            st.plotly_chart(fig_trend, use_container_width=True)
        else:
            st.info("Tidak ada aktivitas data produksi/QC pada rentang waktu ini.")

        st.markdown("---")
        st.markdown(f"### 📊 Perbandingan Compliance Rate User ({periode_judul})")
        
        col_g1, col_g2 = st.columns(2)
        with col_g1:
            st.markdown("**1. Tim Operator Produksi (OEE & SIC)**")
            df_prod_comp = compliance_res['dfProdCompliance']
            if not df_prod_comp.empty and df_prod_comp['Total Batch'].sum() > 0:
                df_prod_comp = df_prod_comp.sort_values(by='Compliance Rate (%)', ascending=True)
                fig_prod_comp = px.bar(
                    df_prod_comp, x='Compliance Rate (%)', y='Operator', orientation='h',
                    text='Compliance Rate (%)', color='Compliance Rate (%)', color_continuous_scale='Teal',
                    labels={'Compliance Rate (%)': 'Compliance Rate (%)', 'Operator': 'Nama Operator'}, hover_data=['Total Batch']
                )
                fig_prod_comp.update_traces(texttemplate='%{text:.1f}%', textposition='outside')
                fig_prod_comp.update_layout(height=380, xaxis_range=[0, 115], showlegend=False)
                st.plotly_chart(fig_prod_comp, use_container_width=True)
            else:
                st.info(f"Tidak ada data aktivitas operator produksi pada {periode_judul}.")

        with col_g2:
            st.markdown("**2. Tim Inspector QC**")
            df_qc_comp = compliance_res['dfQCCompliance']
            if not df_qc_comp.empty and df_qc_comp['Total Batch'].sum() > 0:
                df_qc_comp = df_qc_comp.sort_values(by='Compliance Rate (%)', ascending=True)
                fig_qc_comp = px.bar(
                    df_qc_comp, x='Compliance Rate (%)', y='Inspector QC', orientation='h',
                    text='Compliance Rate (%)', color='Compliance Rate (%)', color_continuous_scale='Blues',
                    labels={'Compliance Rate (%)': 'Compliance Rate (%)', 'Inspector QC': 'Nama Inspector'}, hover_data=['Total Batch']
                )
                fig_qc_comp.update_traces(texttemplate='%{text:.1f}%', textposition='outside')
                fig_qc_comp.update_layout(height=380, xaxis_range=[0, 115], showlegend=False)
                st.plotly_chart(fig_qc_comp, use_container_width=True)
            else:
                st.info(f"Tidak ada data aktivitas inspector QC pada {periode_judul}.")

        st.markdown("---")
        st.markdown(f"### 👤 Detail Rapport Card Individual ({periode_judul})")
        
        op_cards = compliance_res['operatorCards']
        if op_cards:
            op_names = [card['operator'] for card in op_cards]
            selected_op = st.selectbox("🔍 Pilih Nama User untuk Detail Catatan:", op_names)
            card_user = next((c for c in op_cards if c['operator'] == selected_op), None)
            
            if card_user:
                status_color = "🔴" if card_user['statusCompliance'] == "NON-COMPLIANT" else "🟡" if card_user['statusCompliance'] == "REVIEW OUTPUT" else "🟢"
                st.markdown(f"**Status Operator:** {status_color} `{card_user['statusCompliance']}` | **Mesin:** {card_user['mesinList']} | **Total Catatan:** {card_user['totalIssue']} Item")
                
                if card_user['kelalaianInput']:
                    st.markdown("**❌ Kelalaian Input Form / Late Log (>30 Menit):**")
                    for k in card_user['kelalaianInput']:
                        tgl_k = f" ({k['tanggal']})" if k.get('tanggal') else ""
                        _cat = f"\n  ℹ️ {k['catatan']}" if k.get('catatan') else ""
                        st.error(f"• **{k['mesin']}**{tgl_k} (Batch: `{k['batch']}`)\n  ↳ _{k['keterangan']}_{_cat}")
                        
                if card_user['selisihOutput']:
                    st.markdown("**⚠️ Selisih Output Data (OEE vs SIC):**")
                    for s in card_user['selisihOutput']:
                        tgl_s = f" ({s['tanggal']})" if s.get('tanggal') else ""
                        sign = "+" if s['selisih'] > 0 else ""
                        st.warning(f"• **{s['mesin']}**{tgl_s} (Batch: `{s['batch']}`)\n  ↳ Akurasi: **{s['akurasi']}** (OEE: {s['oeeOut']:,.0f} vs SIC: {s['sicOut']:,.0f} | Diff: {sign}{s['selisih']:,.0f} Pcs)")
                
                if wa_aktif and st.button(f"📲 Kirim Rapport Card {selected_op} via WhatsApp (Fonnte)"):
                    msg_wa = build_wa_msg_operator(card_user, periode_judul)
                    res_wa = send_fonnte_wa(fonnte_token, wa_target_no, msg_wa)
                    if res_wa.get("status") or res_wa.get("detail"):
                        st.success(f"Pesan WhatsApp Rapport Card {selected_op} Berhasil Dikirim!")
                    else:
                        st.error(f"Gagal mengirim WA: {res_wa.get('reason', 'Unknown Error')}")
        else:
            st.success(f"🎉 Seluruh operator 100% COMPLIANT pada {periode_judul}! Tidak ditemukan kelalaian input, late log, maupun selisih output.")

        st.markdown("---")
        st.markdown(f"### 🚨 Missed Checklist QC (Batch Belum Diisi Form QC)")
        qc_pending = compliance_res['qcPendingList']
        
        if qc_pending:
            st.dataframe(pd.DataFrame(qc_pending), use_container_width=True)
            if wa_aktif and st.button("📲 Send Alert Missed QC List via WhatsApp (Fonnte)"):
                msg_qc = build_wa_msg_qc(qc_pending, periode_judul)
                res_qc = send_fonnte_wa(fonnte_token, wa_target_no, msg_qc)
                if res_qc.get("status") or res_qc.get("detail"):
                    st.success("Pesan Alert Missed QC Checklist Berhasil Dikirim!")
                else:
                    st.error(f"Gagal mengirim WA: {res_qc.get('reason', 'Unknown Error')}")
        else:
            st.success(f"✅ Seluruh form QC telah terisi lengkap untuk {periode_judul}.")

    # ==========================================
    # TAB 5: MONITORING OPERASIONAL & WIP
    # ==========================================
    with tab5:
        st.subheader("🏭 Monitoring Operasional Mesin & WIP (Sesuai Periode Filter)")
        
        st.markdown("### 📊 Status Operasional Line Mesin (Periode Filter)")
        
        raw_m_oee = df_oee_full['NAMA_MESIN'].dropna().astype(str).str.strip().str.title().unique() if not df_oee_full.empty else []
        raw_m_sic = df_sic_full['NAMA_MESIN'].dropna().astype(str).str.strip().str.title().unique() if not df_sic_full.empty else []
        
        all_raw_machines = set(raw_m_oee).union(set(raw_m_sic))
        
        list_kategori_mesin = sorted([
            m for m in all_raw_machines 
            if m and not m.replace('.', '').isdigit() and len(m) > 2 and m.upper() not in ['NAN', 'NONE', 'UNKNOWN', '']
        ])

        if list_kategori_mesin:
            pilih_kat_mesin = st.selectbox("🔍 Pilih Jenis / Kategori Mesin:", list_kategori_mesin, key="sb_kat_mesin_tab5")

            df_oee_tab5 = df_oee.copy()
            if 'NO_MESIN_LINE' not in df_oee_tab5.columns:
                df_oee_tab5['NO_MESIN_LINE'] = ''
            if 'CAPAIN_PRODUKSI_PCS' not in df_oee_tab5.columns:
                df_oee_tab5['CAPAIN_PRODUKSI_PCS'] = 0

            df_sic_tab5 = df_sic.copy()
            if 'NO_MESIN_LINE' not in df_sic_tab5.columns:
                df_sic_tab5['NO_MESIN_LINE'] = ''
            if 'OUTPUT_PCS' not in df_sic_tab5.columns:
                df_sic_tab5['OUTPUT_PCS'] = 0

            logs_oee = df_oee_tab5[['NAMA_MESIN', 'NO_MESIN_LINE', 'TIMESTAMP', 'NO_BATCH', 'CAPAIN_PRODUKSI_PCS']].rename(
                columns={'CAPAIN_PRODUKSI_PCS': 'OUTPUT_PCS'}
            )
            logs_sic = df_sic_tab5[['NAMA_MESIN', 'NO_MESIN_LINE', 'TIMESTAMP', 'NO_BATCH', 'OUTPUT_PCS']]
            
            df_all_logs = pd.concat([logs_oee, logs_sic], ignore_index=True)
            df_all_logs['NAMA_MESIN_CLEAN'] = df_all_logs['NAMA_MESIN'].astype(str).str.strip().str.title()
            df_all_logs['OUTPUT_PCS'] = pd.to_numeric(df_all_logs['OUTPUT_PCS'], errors='coerce').fillna(0)
            df_all_logs['LINE_DISPLAY'] = df_all_logs['NO_MESIN_LINE'].apply(format_line_number)

            df_selected_kat = df_all_logs[df_all_logs['NAMA_MESIN_CLEAN'] == pilih_kat_mesin].copy()

            df_oee_full_tab5 = df_oee_full.copy()
            if 'NO_MESIN_LINE' not in df_oee_full_tab5.columns:
                df_oee_full_tab5['NO_MESIN_LINE'] = ''
            
            df_sic_full_tab5 = df_sic_full.copy()
            if 'NO_MESIN_LINE' not in df_sic_full_tab5.columns:
                df_sic_full_tab5['NO_MESIN_LINE'] = ''

            full_oee_lines = df_oee_full_tab5[df_oee_full_tab5['NAMA_MESIN'].astype(str).str.strip().str.title() == pilih_kat_mesin]['NO_MESIN_LINE'].apply(format_line_number) if not df_oee_full_tab5.empty else pd.Series(dtype=str)
            full_sic_lines = df_sic_full_tab5[df_sic_full_tab5['NAMA_MESIN'].astype(str).str.strip().str.title() == pilih_kat_mesin]['NO_MESIN_LINE'].apply(format_line_number) if not df_sic_full_tab5.empty else pd.Series(dtype=str)
            
            all_known_lines = sorted(list(set(pd.concat([full_oee_lines, full_sic_lines]).unique())))

            if not all_known_lines:
                all_known_lines = ["Line Unknown"]

            line_summary = []
            for l_name in all_known_lines:
                line_logs = df_selected_kat[df_selected_kat['LINE_DISPLAY'] == l_name]
                tot_out = line_logs['OUTPUT_PCS'].sum()
                
                last_batch = "-"
                if not line_logs.empty:
                    valid_b = line_logs[line_logs['NO_BATCH'].astype(str).str.strip() != '']['NO_BATCH']
                    if not valid_b.empty:
                        last_batch = valid_b.iloc[-1]
                
                status_str = "Aktif Beroperasi" if tot_out > 0 else "Idle / Non-Aktif"
                line_summary.append({
                    'LINE_DISPLAY': l_name,
                    'TOTAL_OUTPUT': tot_out,
                    'NO_BATCH': last_batch,
                    'STATUS': status_str
                })
            
            df_line_status = pd.DataFrame(line_summary)
            
            cnt_running = (df_line_status['STATUS'] == 'Aktif Beroperasi').sum()
            cnt_idle = (df_line_status['STATUS'] == 'Idle / Non-Aktif').sum()
            cnt_total = len(df_line_status)

            m_col1, m_col2, m_col3 = st.columns(3)
            m_col1.metric("🟢 Line Aktif Beroperasi", f"{cnt_running} Line")
            m_col2.metric("🔘 Line Idle / Non-Aktif", f"{cnt_idle} Line")
            m_col3.metric(f"🏭 Total Line ({pilih_kat_mesin})", f"{cnt_total} Line")

            st.markdown("---")

            with st.expander(f"📌 Tampilkan Kartu Status Line - {pilih_kat_mesin} ({cnt_total} Line)", expanded=True):
                cols_per_row = 4
                line_list = df_line_status.to_dict('records')
                
                for i in range(0, len(line_list), cols_per_row):
                    cols = st.columns(cols_per_row)
                    for j, l_data in enumerate(line_list[i:i+cols_per_row]):
                        with cols[j]:
                            is_running = l_data['STATUS'] == 'Aktif Beroperasi'
                            card_bg = "#1e4620" if is_running else "#3a3a3a"
                            border_color = "#2e7d32" if is_running else "#616161"
                            status_icon = "🟢 AKTIF" if is_running else "🔘 IDLE"
                            
                            st.markdown(
                                f"""
                                <div style="background-color: {card_bg}; padding: 12px; border-radius: 8px; border: 1px solid {border_color}; margin-bottom: 10px;">
                                    <h5 style="margin:0; color: white;">{l_data['LINE_DISPLAY']}</h5>
                                    <p style="margin:2px 0; font-size: 11px; color: #a5d6a7;"><b>Mesin:</b> {pilih_kat_mesin}</p>
                                    <p style="margin:2px 0; font-size: 12px; color: #ddd;"><b>Status:</b> {status_icon}</p>
                                    <p style="margin:2px 0; font-size: 11px; color: #bbb;"><b>Batch Terakhir:</b> {l_data['NO_BATCH']}</p>
                                    <p style="margin:2px 0; font-size: 11px; color: #bbb;"><b>Total Output:</b> {l_data['TOTAL_OUTPUT']:,.0f} Pcs</p>
                                </div>
                                """,
                                unsafe_allow_html=True
                            )
        else:
            st.info("Tidak ada data jenis mesin yang terdeteksi.")

        st.markdown("---")
        # ==========================================
        # TABEL WIP PER BATCH: PRE-FILLING -> FILLING/PRESS -> PACKING
        # ==========================================
        st.markdown("### 📋 Tabel WIP Operasional (Tracking Batch)")
        st.caption(
            "Satu baris = satu batch, dihitung dari **riwayat penuh batch** (rentang sidebar hanya menentukan batch mana yang tampil: yang beraktivitas pada periode). "
            "**Mulai/Selesai** = log pertama/terakhir tahap itu (jam mulai OEE diperkirakan dari jam input dikurangi durasi bersih). "
            "**Tunggu** = Mulai tahap berikut − Selesai tahap sebelumnya (**Paralel** bila tumpang tindih). "
            "**Pcs memakai OEE**; SIC hanya ditambahkan untuk run yang masih berjalan (setelah entri OEE terakhir), sehingga tidak dobel. "
            "Bobot Kg: Mixing → TR → Hammer (satu nilai per batch). Sealer/Kartoning tidak menjumlahkan pcs."
        )
        _keys_wip = set()
        for _df_w in (df_oee, df_sic):
            if _df_w is not None and not _df_w.empty:
                _m = _df_w['NAMA_MESIN'].map(tahap_proses).notna()
                _keys_wip |= {kunci_batch(x) for x in _df_w.loc[_m, 'NO_BATCH'].dropna()}
        df_wip, df_wip_fp, df_wip_tl = pd.DataFrame(), pd.DataFrame(), pd.DataFrame()
        if _keys_wip:
            try:
                with st.spinner("Memuat riwayat batch untuk tabel WIP..."):
                    df_wip, df_wip_fp, df_wip_tl = load_wip_batch(tuple(sorted(_keys_wip)))
            except Exception as e_wip:
                st.error(f"Gagal memuat tabel WIP: {e_wip}")

        if df_wip is None or df_wip.empty:
            st.info("Data WIP Operasional tidak ditemukan pada periode ini.")
        else:
            wf1, wf2, wf3 = st.columns([1, 2, 1])
            with wf1:
                pilih_tahap_wip = st.multiselect("Tahap Terakhir:", ["Pre-Filling", "Filling/Press", "Packing"], default=["Pre-Filling", "Filling/Press", "Packing"], key="wip_filter_tahap")
            with wf2:
                opsi_sb_wip = sorted(df_wip[df_wip['Tahap Terakhir'].isin(pilih_tahap_wip)]['Subbrand'].dropna().unique().tolist())
                if "wip_filter_subbrand" in st.session_state:
                    st.session_state["wip_filter_subbrand"] = [x for x in st.session_state["wip_filter_subbrand"] if x in opsi_sb_wip]
                pilih_sb_wip = st.multiselect("Subbrand (kosongkan = semua):", opsi_sb_wip, key="wip_filter_subbrand")
            with wf3:
                cari_batch_wip = st.text_input("Cari No Batch:", key="wip_cari_batch")

            df_wip_view = df_wip[df_wip['Tahap Terakhir'].isin(pilih_tahap_wip)]
            if pilih_sb_wip:
                df_wip_view = df_wip_view[df_wip_view['Subbrand'].isin(pilih_sb_wip)]
            if cari_batch_wip.strip():
                df_wip_view = df_wip_view[df_wip_view['No Batch'].astype(str).str.contains(cari_batch_wip.strip(), case=False, regex=False)]
            df_wip_view = df_wip_view.reset_index(drop=True)

            mw1, mw2, mw3, mw4 = st.columns(4)
            mw1.metric("Jumlah Batch", f"{len(df_wip_view):,}")
            mw2.metric("Batch Filling/Press > 1 Hari Proses", f"{int((df_wip_view['Filling/Press: Hari Proses'] > 1).sum()):,}")
            _med_tunggu = df_wip_view['Tunggu ke Filling/Press'].dropna()
            mw3.metric("Median Tunggu ke Filling/Press", format_lead_time(_med_tunggu.median()) if len(_med_tunggu) else "-")
            _med_lt = df_wip_view['Total Lead Time'].dropna()
            mw4.metric("Median Total Lead Time", format_lead_time(_med_lt.median()) if len(_med_lt) else "-")

            if df_wip_view.empty:
                st.info("Tidak ada batch yang sesuai filter.")
            else:
                def _fmt_tgl(v):
                    return "-" if pd.isna(v) else v.strftime('%d/%m/%Y %H:%M')

                def _fmt_angka(desimal):
                    return lambda v: "-" if pd.isna(v) else f"{v:,.{desimal}f}"

                def highlight_selisih_wip(val):
                    if isinstance(val, (int, float)) and not pd.isna(val):
                        if val > 0:
                            return 'background-color: #5c2c16; color: #ffcc80;'
                        if val < 0:
                            return 'background-color: #4a1212; color: #ef9a9a;'
                    return ''

                tampil_wip = df_wip_view[KOLOM_WIP]
                fmt_wip = {
                    'Pre-Filling: Mulai': _fmt_tgl, 'Pre-Filling: Selesai': _fmt_tgl,
                    'Filling/Press: Mulai': _fmt_tgl, 'Filling/Press: Selesai': _fmt_tgl,
                    'Packing: Mulai': _fmt_tgl, 'Packing: Selesai': _fmt_tgl,
                    'Pre-Filling: Durasi': format_lead_time, 'Filling/Press: Durasi': format_lead_time, 'Packing: Durasi': format_lead_time,
                    'Tunggu ke Filling/Press': format_lead_time, 'Tunggu ke Packing': format_lead_time, 'Total Lead Time': format_lead_time,
                    'Filling/Press: Jeda Terpanjang': format_jeda_hari,
                    'Pre-Filling: Bobot (Kg)': _fmt_angka(1), 'Filling/Press: Hari Proses': _fmt_angka(0),
                    'Filling/Press: Pcs': _fmt_angka(0), 'Packing: Pcs': _fmt_angka(0), 'Selisih FP vs Packing (Pcs)': _fmt_angka(0),
                }
                styler_wip = tampil_wip.style.format(fmt_wip)
                if hasattr(styler_wip, 'map'):
                    styler_wip = styler_wip.map(highlight_selisih_wip, subset=['Selisih FP vs Packing (Pcs)'])
                else:
                    styler_wip = styler_wip.applymap(highlight_selisih_wip, subset=['Selisih FP vs Packing (Pcs)'])
                st.dataframe(styler_wip, use_container_width=True, height=450)
                st.caption("Selisih FP vs Packing: oranye = FP lebih besar dari Packing (belum dipacking); merah = Packing lebih besar dari FP (periksa input).")

            # ---------- Tampilan detail (hybrid): linimasa Filling/Press per batch
            st.markdown("#### 🔎 Linimasa Batch (Filling/Press dikerjakan beberapa kali)")
            _fp_batches = df_wip[df_wip['Filling/Press: Hari Proses'].notna()].copy()
            hanya_multi = st.checkbox("Hanya batch dengan Filling/Press lebih dari 1 hari proses", value=True, key="wip_hanya_multi")
            if hanya_multi:
                _fp_batches = _fp_batches[_fp_batches['Filling/Press: Hari Proses'] > 1]
            if _fp_batches.empty:
                st.info("Tidak ada batch yang memenuhi kriteria untuk ditampilkan linimasanya.")
            else:
                _fp_batches = _fp_batches.sort_values('Filling/Press: Hari Proses', ascending=False)
                _opsi = {f"{r['No Batch']} | {r['Subbrand']} | {int(r['Filling/Press: Hari Proses'])} hari proses": r['_batch_key'] for _, r in _fp_batches.iterrows()}
                _pilih = st.selectbox("Pilih batch:", list(_opsi.keys()), key="wip_pilih_batch")
                _bk = _opsi[_pilih]
                _r = df_wip[df_wip['_batch_key'] == _bk].iloc[0]
                lt1, lt2, lt3, lt4, lt5 = st.columns(5)
                lt1.metric("Tunggu ke Filling/Press", format_lead_time(_r['Tunggu ke Filling/Press']))
                lt2.metric("Hari Proses FP", f"{int(_r['Filling/Press: Hari Proses'])}")
                lt3.metric("Jeda Terpanjang", format_jeda_hari(_r['Filling/Press: Jeda Terpanjang']))
                lt4.metric("Pcs Filling/Press", "-" if pd.isna(_r['Filling/Press: Pcs']) else f"{_r['Filling/Press: Pcs']:,.0f}")
                lt5.metric("Total Lead Time", format_lead_time(_r['Total Lead Time']))

                _tl = df_wip_tl[df_wip_tl['_batch_key'] == _bk].copy()
                if not _tl.empty:
                    _tl['Selesai_gr'] = _tl.apply(lambda x: max(x['Selesai'], x['Mulai'] + pd.Timedelta(minutes=30)), axis=1)
                    _urut = _tl.sort_values('Mulai')['Label'].tolist()
                    fig_tl = px.timeline(_tl, x_start='Mulai', x_end='Selesai_gr', y='Label', color='Tahap',
                                         color_discrete_map={'Pre-Filling': '#F28E2B', 'Filling/Press': '#2B7A8C', 'Packing': '#8E6BBF'},
                                         category_orders={'Label': _urut}, hover_data={'Pcs': ':,.0f', 'Selesai_gr': False})
                    fig_tl.update_yaxes(autorange="reversed", title=None)
                    fig_tl.update_layout(xaxis_title=None, legend_title="Tahap", height=max(260, 55 * len(_tl) + 120))
                    st.plotly_chart(fig_tl, use_container_width=True)

                _en = df_wip_fp[df_wip_fp['_batch_key'] == _bk].sort_values('Mulai')
                if not _en.empty:
                    _en_view = _en[['Tanggal Kerja', 'Mesin', 'Mulai', 'Selesai', 'Pcs', 'Pcs Kumulatif', 'Sumber', 'Jeda (Hari)']].reset_index(drop=True)
                    _en_view['Tanggal Kerja'] = _en_view['Tanggal Kerja'].dt.strftime('%d/%m/%Y')
                    st.dataframe(
                        _en_view.style.format({'Mulai': _fmt_tgl, 'Selesai': _fmt_tgl, 'Pcs': _fmt_angka(0), 'Pcs Kumulatif': _fmt_angka(0), 'Jeda (Hari)': format_jeda_hari}),
                        use_container_width=True)
                    st.caption("Jeda (Hari) hanya terisi pada entri pertama di hari kerja baru: **Berurutan** = hari berikutnya langsung, selain itu = jumlah hari tanpa aktivitas.")

        # ---------- Age Mixing (tidak berubah)
        st.markdown("### ⏱️ Age Mixing (Aging Ruahan Ke Filling)")
        df_age_res = cached_get_age_mixing(df_sic, df_oee)
        if not df_age_res.empty:
            df_age_res = df_age_res.reset_index(drop=True)
            def highlight_aging(val):
                if isinstance(val, (int, float)) and val > 24.0:
                    return 'background-color: #7f1d1d; color: white;'
                return ''

            styler_age = df_age_res.style
            if hasattr(styler_age, 'map'):
                styler_age = styler_age.map(highlight_aging, subset=['Umur Ruahan (Jam)'])
            else:
                styler_age = styler_age.applymap(highlight_aging, subset=['Umur Ruahan (Jam)'])

            st.dataframe(
                styler_age,
                use_container_width=True,
                height=450
            )
        else:
            st.info("Data Age Mixing tidak ditemukan pada periode ini.")

    # ==========================================
    # TAB PRE-FILLING: MIXING, TR, HAMMER (KG)
    # ==========================================
    with tab_pre:
        st.subheader("🧪 Proses Pre-Filling: Mixing, TR & Hammer (Satuan Kg)")
        st.caption(
            "Satuan **Kg**, terpisah dari Filling/Press (Pcs). **Bobot batch** diambil dari output SIC yang berulang di setiap cycle "
            "(satu nilai per mesin, tidak dijumlahkan antar cycle). Bila kosong pada Mixing 500/200 Kg, dipakai angka kapasitas pada nama mesin. "
            "Output dihitung sekali per batch pada **tanggal selesai**-nya. Proses Timbang dikecualikan."
        )
        if planning_aktif:
            tampilkan_plan_vs_aktual(conn, load_aktual_plan, ('Mixing', 'TR', 'Hammer', 'Timbang'), start_date, end_date)
        df_pre_anchor = df_oee[df_oee['NAMA_MESIN'].map(kelompok_proses).isin(['Mixing', 'TR', 'Hammer'])] if not df_oee.empty else df_oee
        if df_pre_anchor.empty:
            st.info("Tidak ada data Mixing/TR/Hammer pada periode ini.")
        else:
            _keys_pre = tuple(sorted({kunci_batch(x) for x in df_pre_anchor['NO_BATCH'].dropna()}))
            runs_all, mesin_all = pd.DataFrame(), pd.DataFrame()
            try:
                with st.spinner("Memuat riwayat batch Pre-Filling..."):
                    runs_all, mesin_all = load_prefilling_runs(_keys_pre)
            except Exception as e_pre:
                st.error(f"Gagal memuat data Pre-Filling: {e_pre}")
            runs_p, mesin_p = filter_runs_periode(runs_all, mesin_all, start_date, end_date)

            if runs_p is None or runs_p.empty:
                st.info("Tidak ada batch Pre-Filling yang selesai pada periode ini.")
            else:
                skor_pre = skor_prefilling(runs_p)
                kol_pre = st.columns(3)
                for kol, g, ikon in zip(kol_pre, ('Mixing', 'TR', 'Hammer'), ('🧪', '🔩', '🔨')):
                    with kol:
                        sk = skor_pre[g]
                        st.markdown(f"#### {ikon} {g}")
                        st.metric("Output", f"{sk['output_kg']:,.0f} Kg")
                        a1, a2 = st.columns(2)
                        a1.metric("Jumlah Batch", f"{sk['jumlah_batch']:,}")
                        a2.metric("Kg per Jam", "N/A" if pd.isna(sk['kg_per_jam']) else f"{sk['kg_per_jam']:,.1f}")
                        b1, b2 = st.columns(2)
                        b1.metric("Quality Rate", "N/A" if pd.isna(sk['quality']) else f"{sk['quality']:.2f} %")
                        b2.metric("Reject + Reproses", f"{sk['reject_kg'] + sk['reproses_kg']:,.0f} Kg")
                        if sk['batch_tanpa_kg']:
                            st.caption(f"⚠️ {sk['batch_tanpa_kg']} batch belum tercatat kg-nya (tidak ikut dihitung).")
                st.caption("Output tidak dijumlahkan antar proses karena batch yang sama melewati beberapa proses (Mixing → TR → Hammer).")

                warna_pre = {'Mixing': '#F28E2B', 'TR': '#E15759', 'Hammer': '#B07AA1'}
                gc1, gc2 = st.columns(2)
                with gc1:
                    if mesin_p is not None and not mesin_p.empty:
                        df_gm = mesin_p.groupby(['Proses', 'Mesin'], as_index=False)['Kg'].sum().sort_values('Kg', ascending=False)
                        fig_gm = px.bar(df_gm, x='Mesin', y='Kg', color='Proses', color_discrete_map=warna_pre, title="Output per Mesin (Kg)", text_auto=',.0f')
                        fig_gm.update_layout(xaxis_title="Mesin", yaxis_title="Output (Kg)", legend_title="Proses")
                        st.plotly_chart(fig_gm, use_container_width=True)
                with gc2:
                    df_gt = runs_p.assign(Kg=runs_p['_kg'].fillna(0)).groupby(['Tanggal Selesai', 'Proses'], as_index=False)['Kg'].sum()
                    fig_gt = px.line(df_gt, x='Tanggal Selesai', y='Kg', color='Proses', color_discrete_map=warna_pre, markers=True, title="Tren Harian Output (Kg)")
                    fig_gt.update_layout(xaxis_title="Tanggal Selesai", yaxis_title="Output (Kg)", legend_title="Proses")
                    st.plotly_chart(fig_gt, use_container_width=True)

                st.markdown("### 📋 Detail Batch Pre-Filling")
                pilih_proses_pre = st.multiselect("Proses:", ['Mixing', 'TR', 'Hammer'], default=['Mixing', 'TR', 'Hammer'], key="pre_filter_proses")
                kolom_tampil_pre = ['Tanggal Mulai', 'Tanggal Selesai', 'No Batch', 'Subbrand', 'Proses', 'Mesin', 'Bobot Batch (Kg)', 'Sumber Kg',
                                    'Durasi (Jam)', 'Kg per Jam', 'Man Power', 'Reject (Kg)', 'Reproses (Kg)', 'Quality Rate']
                df_pre_view = runs_p[runs_p['Proses'].isin(pilih_proses_pre)][kolom_tampil_pre].sort_values(['Tanggal Selesai', 'No Batch'], ascending=[False, True]).reset_index(drop=True)
                df_pre_view = apply_column_filters(df_pre_view, "pre_tbl")
                if df_pre_view.empty:
                    st.info("Tidak ada baris yang sesuai filter.")
                else:
                    st.dataframe(
                        df_pre_view.style.format({'Bobot Batch (Kg)': '{:,.1f}', 'Durasi (Jam)': '{:,.2f}', 'Kg per Jam': '{:,.1f}', 'Man Power': '{:,.0f}',
                                                  'Reject (Kg)': '{:,.1f}', 'Reproses (Kg)': '{:,.1f}', 'Quality Rate': '{:.2f}%'}, na_rep="-"),
                        use_container_width=True)

    # ==========================================
    # TAB PACKING: MANUAL (TANPA MESIN) & BERBASIS MESIN
    # ==========================================
    with tab_pack:
        st.subheader("📦 Proses Packing (Satuan Pcs)")
        if planning_aktif:
            tampilkan_plan_vs_aktual(conn, load_aktual_plan, ('Packing', 'Blister'), start_date, end_date)
        pk = hitung_packing(df_oee, df_qc, df_sic, df_target)
        sub_man, sub_mesin = st.tabs(["🖐️ Packing Manual (tanpa mesin)", "⚙️ Conveyer, Blister & Sealer/Kartoning (berbasis mesin)"])

        def _tampil_detail_packing(kelompok, kunci):
            dd = pk['detail']
            dd = dd[dd['Kelompok'] == kelompok].drop(columns=['Kelompok']).reset_index(drop=True)
            dd = apply_column_filters(dd, kunci)
            if dd.empty:
                st.info("Tidak ada baris yang sesuai filter.")
            else:
                st.dataframe(dd.style.format({'Output (Pcs)': '{:,.0f}', 'Reject Kemasan (OEE)': '{:,.0f}', 'Durasi (Menit)': '{:,.0f}', 'Man Power': '{:,.0f}',
                                              'Pcs per Jam-Orang': '{:,.1f}', 'Output per Jam': '{:,.0f}', 'Target per Jam': '{:,.0f}', 'Performance': '{:.2f}%'}, na_rep="-"),
                             use_container_width=True)

        def _grafik_packing(kelompok, warna, judul_mesin):
            gA, gB = st.columns(2)
            pm = pk['per_mesin']
            pm = pm[pm['Kelompok'] == kelompok].sort_values('Output (Pcs)', ascending=False)
            hr = pk['harian']
            hr = hr[hr['Kelompok'] == kelompok]
            with gA:
                if not pm.empty:
                    f1 = px.bar(pm, x='Mesin', y='Output (Pcs)', title=f"Output per {judul_mesin} (Pcs)", text_auto=',.0f', color_discrete_sequence=[warna])
                    f1.update_layout(xaxis_title=judul_mesin, yaxis_title="Output (Pcs)")
                    st.plotly_chart(f1, use_container_width=True)
            with gB:
                if not hr.empty:
                    f2 = px.line(hr, x='Tanggal', y='Output (Pcs)', markers=True, title="Tren Harian Output (Pcs)", color_discrete_sequence=[warna])
                    f2.update_layout(xaxis_title="Tanggal", yaxis_title="Output (Pcs)")
                    st.plotly_chart(f2, use_container_width=True)

        with sub_man:
            sk = pk['manual']
            if not sk:
                st.info("Tidak ada data Packing manual pada periode ini.")
            else:
                st.caption("Proses **manual tanpa mesin**: OEE, Availability, dan Performance tidak dihitung. Produktivitas diukur per jam-orang (Output ÷ (durasi jam × man power)). "
                           "Quality Rate = Output ÷ (Output + Reject QC + Reproses QC).")
                r1 = st.columns(4)
                r1[0].metric("Total Output", f"{sk['output']:,.0f} Pcs")
                r1[1].metric("Reject Kemasan (OEE)", f"{sk['reject_kemas']:,.0f} Pcs")
                r1[2].metric("Reject + Reproses (QC)", f"{sk['qc_reject'] + sk['qc_reproses']:,.0f} Pcs")
                r1[3].metric("Quality Rate", "N/A" if pd.isna(sk['quality']) else f"{sk['quality']:.2f} %")
                r2 = st.columns(4)
                r2[0].metric("Produktivitas", "N/A" if pd.isna(sk['pcs_jam_orang']) else f"{sk['pcs_jam_orang']:,.1f} Pcs/Jam-Orang")
                r2[1].metric("Rata-rata Man Power", "N/A" if pd.isna(sk['man_power_rata2']) else f"{sk['man_power_rata2']:,.1f} Orang")
                r2[2].metric("Jumlah Line Aktif", f"{sk['jumlah_mesin']:,}")
                r2[3].metric("Jumlah Batch", f"{sk['jumlah_batch']:,}")
                _grafik_packing('Packing Manual', '#8E6BBF', 'Line')
                st.markdown("### 📋 Detail Packing Manual")
                _tampil_detail_packing('Packing Manual', "pack_man_tbl")

        with sub_mesin:
            sk = pk['mesin']
            st.caption("Proses **berbasis mesin** (Blister, Conveyer). Sealer/Kartoning belum punya form OEE sehingga hanya terlihat dari SIC (tabel di bawah).")
            if not sk:
                st.info("Tidak ada data OEE Blister/Conveyer pada periode ini.")
            else:
                r1 = st.columns(4)
                r1[0].metric("Total Output", f"{sk['output']:,.0f} Pcs")
                r1[1].metric("Reject Kemasan (OEE)", f"{sk['reject_kemas']:,.0f} Pcs")
                r1[2].metric("Reject + Reproses (QC)", f"{sk['qc_reject'] + sk['qc_reproses']:,.0f} Pcs")
                r1[3].metric("Quality Rate", "N/A" if pd.isna(sk['quality']) else f"{sk['quality']:.2f} %")
                r2 = st.columns(4)
                r2[0].metric("Output per Jam", "N/A" if pd.isna(sk['output_per_jam']) else f"{sk['output_per_jam']:,.0f} Pcs/Jam")
                r2[1].metric("Performance Rate", "N/A" if sk['performance'] is None else f"{sk['performance']:.2f} %")
                r2[2].metric("Availability Rate", "N/A" if sk['availability'] is None else f"{sk['availability']:.0f} %")
                r2[3].metric("Nilai OEE", "N/A" if sk['oee'] is None else f"{sk['oee']:.2f} %")
                if sk['performance'] is None:
                    st.info("Performance, Availability, dan OEE akan tampil setelah target kapasitas **khusus jenis mesin** diisi di `t_master_target` "
                            "(kolom `jenis_mesin` = Blister / Conveyer). Target umum per subbrand tidak dipakai karena itu kecepatan Filling.")
                else:
                    st.caption(f"Performance dihitung dari {sk['cakupan_target']:.0%} baris yang punya target khusus mesin.")
                _grafik_packing('Packing Mesin', '#6B5B95', 'Mesin')
                st.markdown("### 📋 Detail Packing Mesin")
                _tampil_detail_packing('Packing Mesin', "pack_mesin_tbl")
            if not pk['sic_mesin'].empty:
                st.markdown("### 🧾 Output SIC per Mesin (termasuk Sealer/Kartoning)")
                st.dataframe(pk['sic_mesin'].style.format({'Output SIC (Pcs)': '{:,.0f}', 'Jumlah Batch': '{:,.0f}'}), use_container_width=True)


    # ==========================================
    # TAB 6: REPORT HARIAN (H-1) -> PDF / PNG A4
    # ==========================================
    with tab6:
        st.subheader("📄 Report Harian Produksi, QC & Kepatuhan")

        # Acuan waktu WIB (server cloud biasanya berjalan di UTC)
        report_date = (pd.Timestamp.now(tz="Asia/Jakarta") - pd.Timedelta(days=1)).date()
        st.info(
            f"Report dibuat untuk periode **H-1: {format_tanggal_id(report_date)}**. "
            "Data diambil langsung dari Supabase untuk tanggal tersebut, tidak bergantung pada filter tanggal di sidebar. "
            "Isi report: KPI Produksi, KPI QC (termasuk rata-rata Reject & Reproses Rate), rata-rata komponen OEE per kategori mesin, "
            "ringkasan Compliance, dan Compliance Rate per user."
        )

        if st.button("🧾 Generate Report", type="primary", key="btn_generate_report"):
            try:
                with st.spinner("Menyusun report..."):
                    # Rentang H-1 s.d. H0 agar logika tanggal kerja (cut-off 06:15) pada compliance lengkap
                    r_qc, r_sic, r_oee, r_target = load_data_from_supabase(report_date - timedelta(days=1), report_date + timedelta(days=1))
                    c_qc, c_sic, c_oee, _, _ = clean_data(r_qc, r_sic, r_oee)
                    plan_rep, pesan_plan = data_plan_report(conn, load_aktual_plan, report_date) if planning_aktif else (None, None)
                    st.session_state["report_hasil"] = {**generate_report(report_date, c_oee, c_sic, c_qc, r_target, plan_rep), "pesan_plan": pesan_plan}
            except Exception as e_rep:
                st.session_state.pop("report_hasil", None)
                st.error(f"Gagal membuat report: {e_rep}")

        hasil = st.session_state.get("report_hasil")
        if hasil and hasil.get("tanggal") == report_date:
            for w_ in hasil["data"].get("peringatan", []):
                st.warning(w_)
            nama_file = f"Daily_Report_{report_date.strftime('%Y-%m-%d')}"
            if hasil.get("pesan_plan"):
                st.caption(hasil["pesan_plan"])
            png_plan = hasil.get("png_plan")
            col_d1, col_d2, col_d3 = st.columns([1, 1, 3] if not png_plan else 3)
            with col_d1:
                st.download_button("⬇️ Download PDF (A4)", data=hasil["pdf"], file_name=f"{nama_file}.pdf",
                                   mime="application/pdf", use_container_width=True)
            with col_d2:
                st.download_button("🖼️ Download Gambar (PNG)", data=hasil["png"], file_name=f"{nama_file}.png",
                                   mime="image/png", use_container_width=True)
            if png_plan:
                col_d3.download_button("🖼️ Download Gambar Plan (PNG)", data=png_plan, file_name=f"{nama_file}_Plan.png",
                                       mime="image/png", use_container_width=True)
            st.image(hasil["png"], caption=f"Pratinjau report {format_tanggal_id(report_date)}", use_container_width=True)
            if png_plan:
                st.image(png_plan, caption="Halaman 2: plan vs aktual", use_container_width=True)
        elif hasil:
            st.caption("Report yang tersimpan berasal dari tanggal sebelumnya. Klik **Generate Report** untuk membuat report H-1 terbaru.")


except Exception as e:
    st.error(f"Terjadi kesalahan pada aplikasi: {e}")
