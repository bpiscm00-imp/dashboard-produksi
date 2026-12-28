"""
status_mesin.py
Status mesin pada hari kerja berjalan (TANPA Streamlit dan TANPA database), untuk tab Monitoring Operasional & WIP.

  - Aktif                         : input SIC / OEE terakhir paling lama BATAS_AKTIF_MENIT yang lalu.
  - Jalan hari ini                : ada input hari ini, tetapi sudah lebih lama dari batas itu.
  - Tidak ada aktivitas hari ini  : belum ada input pada hari kerja berjalan.
Hari kerja berganti 06:15 WIB. Penentuan hari kerja & pencocokan mesin memakai plan_vs_aktual.py, agar sama dengan planning.
"""
import numpy as np
import pandas as pd

from kpi_core import _label_mesin, _modus_positif, _norm_line_target, kunci_batch, nominal_kg_mesin, normalize_jenis_mesin
from plan_vs_aktual import PROSES_KG, hari_kerja_kini, hari_kerja_oee, kunci_mesin, proses_mesin
from planning_engine import PROSES_UOM, format_angka

BATAS_AKTIF_MENIT = 120          # ubah di sini bila batas "Aktif" berubah
HARI_DAFTAR_MESIN = 90           # daftar mesin = mesin yang punya input pada sekian hari terakhir ...
MIN_INPUT_DAFTAR = 3             # ... minimal sebanyak ini, supaya nomor mesin salah ketik tidak ikut

AKTIF, JALAN, TIDAK_ADA = 'Aktif', 'Jalan hari ini', 'Tidak ada aktivitas hari ini'
KOLOM_STATUS = ['Status', 'Proses', 'Mesin', 'Batch terakhir', 'input_terakhir', 'menit_lalu', 'Output hari ini']


def _wib(ts):
    return pd.to_datetime(ts, utc=True, errors='coerce').dt.tz_convert('Asia/Jakarta').dt.tz_localize(None)


def _siapkan(df):
    """Tambah kunci mesin, proses, dan label. df: kolom NAMA, MESIN_FULL, NO_MESIN_LINE. Baris tanpa nama mesin dibuang."""
    d = df.reset_index(drop=True).copy()
    teks = lambda k: d[k].fillna('').astype(str).str.strip()
    full = teks('MESIN_FULL')
    nama = normalize_jenis_mesin(teks('NAMA').where(teks('NAMA') != '', full))
    line = teks('NO_MESIN_LINE').map(_norm_line_target)
    line = line.where(line != '', full.str.extract(r'-\s*0*(\d+)')[0].fillna(''))
    line = line.where(line != '', teks('NAMA').str.extract(r'(\d+)$')[0].fillna(''))
    kunci = []
    for n, l, f in zip(nama, line, full):
        k = kunci_mesin(n, l, f)
        kunci.append(f"{k or n}|{l}" if k in (None, 'Timbang') else k)      # Timbang & mesin di luar planning: per nomor mesin
    d['kunci'] = kunci
    d['proses'] = [proses_mesin(n) or n for n in nama]
    d['label'] = [_label_mesin(n, l) for n, l in zip(nama, line)]
    return d[nama.str.contains('[A-Za-z]', regex=True)].copy()


def _output(proses, sic, oee):
    """Output hari ini satu mesin, sebagai teks beserta satuannya."""
    if proses == 'Timbang':
        return '-'
    if proses not in PROSES_KG:
        # Pcs: jumlah SIC; OEE hanya bila SIC kosong. Keduanya mencatat produksi yang sama, jadi TIDAK dijumlahkan.
        pcs = sic['OUTPUT'].sum()
        return f"{format_angka(round(pcs if pcs > 0 else oee['OUTPUT'].sum()))} Pcs"
    # Kg: output SIC berulang di setiap cycle, jadi satu nilai per batch; cadangan = kapasitas pada nama mesin
    total, ada, kosong = 0.0, 0, 0
    semua = pd.concat([sic, oee])
    for b, g in semua.groupby('batch'):
        kg = _modus_positif(sic.loc[sic['batch'] == b, 'OUTPUT'])
        if pd.isna(kg):
            kg = next((v for v in map(nominal_kg_mesin, g['label']) if not pd.isna(v)), np.nan)
        if pd.isna(kg):
            kosong += 1
        else:
            total, ada = total + kg, ada + 1
    if not ada:
        return 'Belum dicatat'
    return f"{format_angka(total)} Kg" + (f", {kosong} belum dicatat" if kosong else '')


def hitung_status_mesin(df_oee, df_sic, df_daftar, sekarang):
    """
    df_oee    : TIMESTAMP, NAMA, MESIN_FULL, NO_MESIN_LINE, NO_BATCH, OUTPUT, DURASI, TANGGAL_PRODUKSI  (log mentah, UTC)
    df_sic    : TIMESTAMP, NAMA, MESIN_FULL, NO_MESIN_LINE, NO_BATCH, OUTPUT
    df_daftar : NAMA, MESIN_FULL, NO_MESIN_LINE, JUMLAH, TERAKHIR, BATCH  (rekap input HARI_DAFTAR_MESIN hari terakhir)
    sekarang  : waktu WIB tanpa zona waktu
    Return (DataFrame KOLOM_STATUS, tanggal hari kerja berjalan).
    """
    hari = hari_kerja_kini(sekarang)
    bagian = []
    for sumber, df in (('OEE', df_oee), ('SIC', df_sic)):
        if df is None or df.empty:
            continue
        d = _siapkan(df)
        d['ts'] = _wib(d['TIMESTAMP'])
        d = d[d['ts'].notna()].reset_index(drop=True)
        if d.empty:
            continue
        hk = hari_kerja_oee(d['ts'], d['DURASI'], d['TANGGAL_PRODUKSI']) if sumber == 'OEE' else hari_kerja_oee(d['ts'])
        d = d[(hk == hari).values].copy()
        d['sumber'] = sumber
        d['OUTPUT'] = pd.to_numeric(d['OUTPUT'], errors='coerce').fillna(0.0).astype(float)
        d['NO_BATCH'] = d['NO_BATCH'].fillna('').astype(str).str.strip().replace({'-': '', 'nan': '', 'None': ''})
        d['batch'] = d['NO_BATCH'].map(kunci_batch)
        bagian.append(d[['sumber', 'kunci', 'proses', 'label', 'ts', 'NO_BATCH', 'batch', 'OUTPUT']])
    kini = pd.concat(bagian, ignore_index=True) if bagian else pd.DataFrame(columns=['kunci'])

    # Label = penulisan nama yang paling sering dipakai, karena satu mesin bisa ditulis beberapa cara
    daftar = {}
    if df_daftar is not None and not df_daftar.empty:
        m = _siapkan(df_daftar)
        m['JUMLAH'] = pd.to_numeric(m['JUMLAH'], errors='coerce').fillna(0)
        m['ts'] = _wib(m['TERAKHIR'])
        for k, g in m.groupby('kunci'):
            akhir = g.sort_values('ts').iloc[-1]
            daftar[k] = {'proses': akhir['proses'], 'label': g.groupby('label')['JUMLAH'].sum().idxmax(), 'n': g['JUMLAH'].sum(),
                         'ts': akhir['ts'], 'batch': akhir['BATCH']}

    baris = []
    for k, g in (kini.groupby('kunci') if len(kini) else ()):
        g = g.sort_values('ts')
        akhir = g.iloc[-1]
        isi = g.loc[g['NO_BATCH'] != '', 'NO_BATCH']
        menit = max((pd.Timestamp(sekarang) - akhir['ts']).total_seconds() / 60, 0.0)
        baris.append((AKTIF if menit <= BATAS_AKTIF_MENIT else JALAN, akhir['proses'], daftar.get(k, {}).get('label', akhir['label']),
                      isi.iloc[-1] if len(isi) else '-', akhir['ts'], menit,
                      _output(akhir['proses'], g[g['sumber'] == 'SIC'], g[g['sumber'] == 'OEE'])))
    ada = set(kini['kunci'])
    for k, v in daftar.items():
        if k not in ada and v['n'] >= MIN_INPUT_DAFTAR:
            batch = '-' if pd.isna(v['batch']) or not str(v['batch']).strip() else str(v['batch']).strip()
            baris.append((TIDAK_ADA, v['proses'], v['label'], batch, v['ts'], np.nan, '-'))
    return pd.DataFrame(baris, columns=KOLOM_STATUS), hari


def urutan_proses(daftar_proses):
    """Urutan alur produksi, lalu proses lain (Conveyer, Sealer, dst.) menurut abjad."""
    alur = list(PROSES_UOM)
    return sorted(set(daftar_proses), key=lambda p: (alur.index(p) if p in alur else len(alur), p))


def teks_lama(menit):
    menit = int(menit)
    return f"{menit} mnt lalu" if menit < 60 else f"{menit // 60} jam {menit % 60} mnt lalu"


def tabel_status(df, status):
    """Baris satu status, siap tampil. Jalan hari ini: yang paling lama tanpa input di atas. Lainnya: urut proses dan mesin."""
    d = df[df['Status'] == status].copy()
    alur = {p: i for i, p in enumerate(urutan_proses(df['Proses']))}
    d['_p'] = d['Proses'].map(alur)
    d['_n'] = pd.to_numeric(d['Mesin'].str.extract(r'(\d+)$')[0], errors='coerce')
    d['Mesin'] = d['Mesin'].str.replace(r'^Filling Otomatis (?=[A-Za-z])', 'Filling ', regex=True)      # agar muat di kolom
    d = d.sort_values('input_terakhir') if status == JALAN else d.sort_values(['_p', '_n', 'Mesin'])
    if status == TIDAK_ADA:
        d['Input terakhir'] = [f"{t:%d/%m/%Y %H:%M}" for t in d['input_terakhir']]
        return d[['Mesin', 'Batch terakhir', 'Input terakhir']].reset_index(drop=True)
    d['Input terakhir'] = [f"{t:%H:%M} ({teks_lama(m)})" for t, m in zip(d['input_terakhir'], d['menit_lalu'])]
    return d[['Mesin', 'Batch terakhir', 'Input terakhir', 'Output hari ini']].reset_index(drop=True)
