"""
plan_vs_aktual.py
SATU sumber hitungan plan vs aktual (TANPA Streamlit), dipakai oleh Evaluasi di tab Planning dan bagian plan di tab proses,
sehingga angkanya selalu sama di setiap tab.

Definisi aktual:
  - Press / Filling / Blister / Packing : Pcs dari form OEE, dijumlahkan.
  - Mixing / TR / Hammer                : Kg = bobot batch per mesin (kpi_core.hitung_prefilling_runs), dihitung SEKALI pada
                                          hari kerja terakhir batch itu di mesin tersebut.
  - Timbang                             : hanya dinilai terlaksana / tidak.
  - Hari kerja berganti pukul 06:15 (lihat hari_kerja_oee).
Mesin dicocokkan dengan proses + nomor mesin, karena nama di log tidak seragam
('Filling Otomatis - 94' = 'Filling Otomatis Lipstick - 94'). Filling Manual dipisah dari Filling Otomatis.
"""
import re

import numpy as np
import pandas as pd

from kpi_core import CUTOFF_MENIT, _label_mesin, _norm_line_target, hitung_prefilling_runs, kelompok_proses, kunci_batch
from planning_engine import MESIN_TIMBANG, PROSES_UOM

PROSES_KG = ('Mixing', 'TR', 'Hammer')
GRACE_MENIT = 75             # form boleh diisi s.d. 07:30 untuk pekerjaan malam sebelumnya (sama dengan engine compliance)
TOLERANSI_HARI = 3           # tanggal produksi isian operator dipakai bila form terlambat diisi maksimal sekian hari
KOLOM_AKTUAL = ['tanggal', 'proses', 'kunci', 'label', 'nilai', 'status_kg']

SESUAI, TIDAK_JALAN, TANPA_PLAN = 'Sesuai', 'Plan tidak jalan', 'Jalan tanpa plan'


# ==========================================
# NORMALISASI MESIN & TANGGAL
# ==========================================
def proses_mesin(nama):
    """Nama jenis mesin (sudah melalui clean_data) -> proses pada planning. None bila tidak direncanakan (Conveyer, Sealer, dst)."""
    n = str(nama).strip().upper()
    if 'TIMBANG' in n:
        return 'Timbang'
    g = kelompok_proses(n)
    if g in PROSES_KG:
        return g
    if n.startswith('BLIS'):
        return 'Blister'
    if g == 'Packing Manual':
        return 'Packing'
    if n.startswith('PRES') or n == 'P':
        return 'Press'
    if 'FILLING' in n or n.startswith('PARU'):
        return 'Filling'
    return None


def kunci_mesin(nama, line='', nama_lengkap=''):
    """Kunci pencocokan, mis. 'Press|3', 'Filling Manual|31', 'Filling|31'. None bila di luar proses planning."""
    p = proses_mesin(nama)
    if p is None or p == 'Timbang':
        return p
    no = _norm_line_target(line)
    if not no:
        for teks in (nama_lengkap, nama):
            m = re.search(r'(\d+)\s*$', str(teks))
            if m:
                no = _norm_line_target(m.group(1))
                break
    return f"{'Filling Manual' if p == 'Filling' and 'MANUAL' in str(nama).upper() else p}|{no}"


def kunci_dari_plan(proses, mesin):
    """'Filling Otomatis Tube - 75' -> 'Filling|75'."""
    if proses == 'Timbang':
        return 'Timbang'
    nama, _, no = str(mesin).rpartition(' - ')
    return kunci_mesin(nama or mesin, no)


def hari_kerja_oee(ts, durasi_menit=None, tanggal_produksi=None):
    """
    Hari kerja sebuah form OEE:
      1. Form diisi terlambat (tanggal produksi 1-3 hari sebelum waktu isi) -> tanggal produksi isian operator.
      2. Diisi sebelum 06:15 -> hari sebelumnya.
      3. Diisi 06:15-07:30 dan pekerjaannya dimulai sebelum 06:15 -> hari sebelumnya (shift 3 mengisi form saat selesai).
      4. Selain itu -> tanggal waktu isi.
    """
    ts = pd.Series(pd.to_datetime(ts, errors='coerce')).reset_index(drop=True)
    hari = ts.dt.normalize()
    menit = ts.dt.hour * 60 + ts.dt.minute
    durasi = pd.Series(0.0, index=ts.index) if durasi_menit is None else \
        pd.to_numeric(pd.Series(durasi_menit).reset_index(drop=True), errors='coerce').fillna(0).clip(0, 1440)
    malam = (menit < CUTOFF_MENIT) | ((menit < CUTOFF_MENIT + GRACE_MENIT) & (menit - durasi < CUTOFF_MENIT))
    hasil = hari - pd.to_timedelta(malam.astype(int), unit='D')
    if tanggal_produksi is not None:
        tp = pd.to_datetime(pd.Series(tanggal_produksi).reset_index(drop=True).astype(str), errors='coerce', format='mixed')
        if getattr(tp.dt, 'tz', None) is not None:
            tp = tp.dt.tz_localize(None)
        tp = tp.dt.normalize()
        beda = (hari - tp).dt.days
        hasil = hasil.where(~beda.between(1, TOLERANSI_HARI), tp)
    return hasil


# ==========================================
# AKTUAL
# ==========================================
def aktual_kosong():
    return pd.DataFrame(columns=KOLOM_AKTUAL), set()


def _siapkan(df, oee):
    if df is None or df.empty:
        return pd.DataFrame()
    d = df.reset_index(drop=True).copy()
    line = d['NO_MESIN_LINE'] if 'NO_MESIN_LINE' in d.columns else [''] * len(d)
    full = d['MESIN_FULL'] if 'MESIN_FULL' in d.columns else [''] * len(d)
    d['proses'] = d['NAMA_MESIN'].map(proses_mesin)
    d['kunci'] = [kunci_mesin(a, b, c) for a, b, c in zip(d['NAMA_MESIN'], line, full)]
    d['label'] = [MESIN_TIMBANG if p == 'Timbang' else _label_mesin(a, str(k).split('|')[-1]) for p, a, k in zip(d['proses'], d['NAMA_MESIN'], d['kunci'])]
    d['tanggal'] = hari_kerja_oee(d['TIMESTAMP'], d.get('Durasi Bersih'), d.get('TANGGAL_PRODUKSI')) if oee else hari_kerja_oee(d['TIMESTAMP'])
    return d[d['proses'].notna() & d['tanggal'].notna()].copy()


def hitung_aktual(df_oee, df_sic, riwayat_oee=None, riwayat_sic=None):
    """
    df_oee / df_sic: data clean_data() pada jendela waktu. riwayat_*: riwayat PENUH batch Mixing/TR/Hammer yang muncul di jendela itu
    (bobot batch tidak boleh terpotong filter tanggal).
    Return (df_aktual, sic_jalan). df_aktual: satu baris per form OEE. sic_jalan: {(tanggal, kunci)} mesin yang tercatat di SIC.
    """
    o = _siapkan(df_oee, True)
    s = _siapkan(df_sic, False)
    sic_jalan = set(zip(s['tanggal'], s['kunci'])) if not s.empty else set()
    if o.empty:
        return aktual_kosong()[0], sic_jalan
    kg = o['proses'].isin(PROSES_KG)
    o['nilai'] = pd.to_numeric(o['CAPAIN_PRODUKSI_PCS'], errors='coerce').fillna(0).astype(float)
    o.loc[kg | (o['proses'] == 'Timbang'), 'nilai'] = 0.0
    o['status_kg'] = ''

    if kg.any():
        r = _siapkan(riwayat_oee if riwayat_oee is not None else df_oee, True)
        r = r[r['proses'].isin(PROSES_KG)].copy()
        r['batch'] = r['NO_BATCH'].map(kunci_batch)
        akhir = r.sort_values('TIMESTAMP').groupby(['batch', 'proses', 'kunci'])[['tanggal', 'TIMESTAMP']].last()
        _, per_mesin = hitung_prefilling_runs(riwayat_oee if riwayat_oee is not None else df_oee,
                                              riwayat_sic if riwayat_sic is not None else df_sic, None)
        bobot = {}
        for m in per_mesin.to_dict('records'):
            daftar = [kunci_mesin(*x.rpartition(' - ')[::2]) if ' - ' in x else kunci_mesin(x) for x in str(m['Mesin']).split(', ')]
            ada = [k for k in daftar if (m['_batch_key'], m['Proses'], k) in akhir.index]
            if ada:      # bobot cadangan untuk beberapa mesin sekaligus -> dicatat satu kali di mesin terakhir
                k = max(ada, key=lambda x: akhir.loc[(m['_batch_key'], m['Proses'], x), 'TIMESTAMP'])
                kk = (m['_batch_key'], m['Proses'], k)
                bobot[kk] = bobot.get(kk, 0.0) + float(m['Kg'])
        o['batch'] = o['NO_BATCH'].map(kunci_batch)
        sudah = set()
        for i in o.index[kg]:
            kk = (o.at[i, 'batch'], o.at[i, 'proses'], o.at[i, 'kunci'])
            if kk in akhir.index and akhir.loc[kk, 'tanggal'] > o.at[i, 'tanggal']:
                o.at[i, 'status_kg'] = 'berlanjut'
            elif kk not in bobot:
                o.at[i, 'status_kg'] = 'kosong'
            elif kk not in sudah:
                o.at[i, 'nilai'] = bobot[kk]
                sudah.add(kk)
    return o[KOLOM_AKTUAL].reset_index(drop=True), sic_jalan


# ==========================================
# EVALUASI (layout sheet Evaluasi)
# ==========================================
def hitung_evaluasi(plan, aktual, sic_jalan, tanggal, mesin_master, batas=0.9, proses=None):
    """
    Satu baris per mesin untuk satu hari kerja. mesin_master: {proses: [nama mesin]}. Mesin di luar master tetap muncul bila ada plan / aktual.
    """
    tgl = pd.Timestamp(tanggal).normalize()
    daftar = list(proses or PROSES_UOM)
    p = plan[(pd.to_datetime(plan['tanggal_produksi']) == tgl) & plan['proses'].isin(daftar)].copy()
    a = aktual[(aktual['tanggal'] == tgl) & aktual['proses'].isin(daftar)]
    p['kunci'] = [kunci_dari_plan(x, y) for x, y in zip(p['proses'], p['mesin'])]

    label = {}
    for pr in daftar:
        for m in ([MESIN_TIMBANG] if pr == 'Timbang' else mesin_master.get(pr, [])):
            label.setdefault((pr, kunci_dari_plan(pr, m)), m)
        for df, kol in ((p, 'mesin'), (a, 'label')):
            x = df[df['proses'] == pr]
            for k, m in zip(x['kunci'], x[kol]):
                label.setdefault((pr, k), m)
    gp, ga = dict(tuple(p.groupby('kunci'))), dict(tuple(a.groupby('kunci')))

    baris = []
    for (pr, k), m in label.items():
        x, y = gp.get(k), ga.get(k)
        uom = PROSES_UOM[pr]
        n_plan, n_akt = (0 if x is None else len(x)), (0 if y is None else len(y))
        target = float(x['target'].fillna(0).sum()) if uom and n_plan else 0.0
        nilai = float(y['nilai'].sum()) if uom and n_akt else 0.0
        hanya_sic = n_plan > 0 and n_akt == 0 and (tgl, k) in sic_jalan
        stat_kg = set() if y is None else set(y['status_kg'])
        if n_plan and (n_akt or hanya_sic):
            mesin_st = SESUAI
        elif n_plan:
            mesin_st = TIDAK_JALAN
        else:
            mesin_st = TANPA_PLAN if n_akt else '-'
        if mesin_st == '-':
            out = '-'
        elif mesin_st == TANPA_PLAN:
            out = 'Tidak di-plan'
        elif mesin_st == TIDAK_JALAN:
            out = 'Tidak berproduksi'
        elif hanya_sic:
            out = 'OEE belum diisi'
        elif not uom:
            out = 'Terlaksana'
        elif target <= 0:
            out = 'Target kosong'
        elif nilai >= target:
            out = 'Tercapai'
        elif 'kosong' in stat_kg:
            out = 'Kg belum dicatat'
        elif 'berlanjut' in stat_kg:
            out = 'Batch berlanjut'
        else:
            out = 'Mendekati' if nilai / target >= batas else 'Di bawah plan'
        baris.append({
            'Proses': pr, 'Mesin / Line': m, 'UOM': uom or '-', 'Target': target if uom else np.nan, 'Aktual': nilai if uom else np.nan,
            'Selisih': nilai - target if uom else np.nan, 'Plan: jml baris': n_plan, 'Aktual: jml entri': n_akt,
            'Pencapaian %': nilai / target * 100 if target > 0 else np.nan,
            'MP rencana': float(x['manpower'].fillna(0).sum()) if n_plan else 0.0, 'Status Mesin': mesin_st, 'Status Output': out,
        })
    return pd.DataFrame(baris)


def rekap_evaluasi(detail, proses=None):
    """Ringkasan per proses. Bila detail berisi beberapa hari, satuan 'mesin' menjadi mesin-hari."""
    hasil = []
    for pr in (proses or PROSES_UOM):
        d = detail[detail['Proses'] == pr]
        di_plan = d[d['Plan: jml baris'] > 0]
        kg_pcs = bool(PROSES_UOM[pr])
        t, a = di_plan['Target'].sum(), di_plan['Aktual'].sum()
        n, ok = len(di_plan), int((d['Status Mesin'] == SESUAI).sum())
        hasil.append({
            'Proses': pr, 'Mesin di-plan': n, 'UOM': PROSES_UOM[pr] or '-', 'Target': t if kg_pcs else np.nan,
            'Aktual Output': a if kg_pcs else np.nan, 'Pencapaian %': a / t * 100 if kg_pcs and t > 0 else np.nan,
            'Kepatuhan mesin %': ok / n * 100 if n else np.nan, 'Plan & jalan': ok,
            'Plan tidak jalan': int((d['Status Mesin'] == TIDAK_JALAN).sum()), 'Jalan tanpa plan': int((d['Status Mesin'] == TANPA_PLAN).sum()),
            'Aktual tanpa plan': d.loc[d['Plan: jml baris'] == 0, 'Aktual'].sum() if kg_pcs else np.nan, 'MP rencana': d['MP rencana'].sum(),
        })
    return pd.DataFrame(hasil)


def hari_kerja_kini(sekarang):
    """Hari kerja yang sedang berjalan (tz-naive WIB)."""
    return hari_kerja_oee([sekarang]).iloc[0]


def evaluasi_periode(plan, aktual, sic_jalan, awal, akhir, sekarang, mesin_master, proses, batas=0.9):
    """Detail seluruh hari kerja yang SUDAH selesai dan PUNYA rencana untuk proses tsb. Return (detail + kolom 'Tanggal', daftar tanggal)."""
    p = plan[plan['proses'].isin(proses)]
    tgl = pd.to_datetime(p['tanggal_produksi'])
    batas_hari = hari_kerja_kini(sekarang)
    hari = sorted(t for t in tgl.unique() if pd.Timestamp(awal) <= t <= pd.Timestamp(akhir) and t < batas_hari)
    bagian = []
    for h in hari:
        d = hitung_evaluasi(plan, aktual, sic_jalan, h, mesin_master, batas, proses)
        d = d[d['Status Mesin'] != '-'].copy()
        d.insert(0, 'Tanggal', pd.Timestamp(h))
        bagian.append(d)
    return (pd.concat(bagian, ignore_index=True) if bagian else pd.DataFrame()), hari
