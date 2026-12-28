"""
planning_engine.py
Aturan rencana produksi (TANPA Streamlit dan TANPA database): daftar proses, jam shift, validasi isian,
dan HTML papan harian. Tampilan & simpan/baca database ada di planning_ui.py.
"""
import html
from datetime import time

import pandas as pd

SITE = ['BB10', 'BB11', 'BB12', 'BA21']

# Proses -> satuan target. Timbang tidak punya target (hanya dinilai terlaksana / tidak).
PROSES_UOM = {
    'Timbang': '', 'Hammer': 'Kg', 'TR': 'Kg', 'Mixing': 'Kg',
    'Press': 'Pcs', 'Filling': 'Pcs', 'Blister': 'Pcs', 'Packing': 'Pcs',
}
MESIN_TIMBANG = 'Timbang (semua)'

JAM_SHIFT = {
    1: (time(7, 0), time(15, 0)),
    2: (time(15, 0), time(23, 0)),
    3: (time(23, 0), time(7, 0)),      # berakhir pada hari berikutnya
}

# Kolom yang diisi planner per baris rencana (nama kolom = nama kolom tabel t_production_plan)
KOLOM_TEKS = ['site', 'mesin', 'produk', 'no_batch', 'catatan']
KOLOM_ANGKA = ['target', 'manpower']
KOLOM_JAM = ['jam_mulai', 'jam_selesai']
KOLOM_ISIAN = ['site', 'mesin', 'produk', 'no_batch', 'target', 'manpower', 'jam_mulai', 'jam_selesai', 'catatan']


def label_shift(s):
    a, b = JAM_SHIFT[int(s)]
    return f"Shift {int(s)} ({a:%H:%M}–{b:%H:%M})"


def format_angka(x):
    """12500 -> '12.500'; 12.5 -> '12,5'."""
    if x is None or pd.isna(x):
        return '-'
    teks = f"{float(x):,.2f}".rstrip('0').rstrip('.')
    return teks.replace(',', '#').replace('.', ',').replace('#', '.')


def _teks(v):
    if v is None or (not isinstance(v, str) and pd.isna(v)):
        return ''
    return str(v).strip()


def _angka(v):
    if v is None or pd.isna(v):
        return None
    return float(v)


def _jam(v):
    if v is None or isinstance(v, float) or v is pd.NaT or v == '':
        return None
    if isinstance(v, str):
        return time.fromisoformat(v)
    if isinstance(v, pd.Timestamp):
        return v.time()
    return v


def siapkan_tabel(baris):
    """List of dict / DataFrame -> DataFrame KOLOM_ISIAN dengan tipe data tetap (agar aman untuk st.data_editor)."""
    df = pd.DataFrame(baris).reindex(columns=KOLOM_ISIAN).reset_index(drop=True)
    for k in KOLOM_TEKS:
        df[k] = pd.Series([_teks(v) or None for v in df[k]], dtype=object)
    for k in KOLOM_ANGKA:
        df[k] = pd.to_numeric(df[k], errors='coerce').astype(float)
    for k in KOLOM_JAM:
        df[k] = pd.Series([_jam(v) for v in df[k]], dtype=object)
    return df


def rapikan_baris(df, proses):
    """
    Ubah isi tabel menjadi list of dict siap simpan. Baris yang belum diisi apa pun (hanya site/jam bawaan) dibuang.
    Setiap baris membawa '_no' = nomor baris pada tabel, untuk pesan kesalahan.
    """
    hasil = []
    for i, r in enumerate(siapkan_tabel(df).to_dict('records'), start=1):
        b = {k: _teks(r[k]) for k in KOLOM_TEKS}
        b.update({k: _angka(r[k]) for k in KOLOM_ANGKA})
        b.update({k: _jam(r[k]) for k in KOLOM_JAM})
        terisi = any(b[k] for k in ('produk', 'no_batch', 'catatan')) or any(b[k] is not None for k in KOLOM_ANGKA)
        if proses == 'Timbang':
            b['mesin'] = MESIN_TIMBANG
        elif b['mesin']:
            terisi = True
        if terisi:
            b['_no'] = i
            hasil.append(b)
    return hasil


def _rentang_menit(b, shift):
    """(mulai, selesai) dalam menit sejak 00:00 tanggal produksi. Shift 3 dapat melewati tengah malam."""
    if b['jam_mulai'] is None or b['jam_selesai'] is None:
        return None
    a = b['jam_mulai'].hour * 60 + b['jam_mulai'].minute
    z = b['jam_selesai'].hour * 60 + b['jam_selesai'].minute
    if int(shift) == 3 and a < 12 * 60:      # mis. 01:00-05:00 pada shift 3 = dini hari berikutnya
        a, z = a + 1440, z + 1440
    if z <= a:
        z += 1440
    return a, z


def validasi(baris, proses, shift, pic, mesin_valid, baris_shift_lain=()):
    """
    Return (kesalahan, peringatan). Kesalahan mencegah simpan; peringatan tidak.
    baris_shift_lain: rencana proses & tanggal yang sama pada shift lain (dict dengan kunci 'shift'), untuk cek bentrok jam.
    """
    salah, ingat = [], []
    if baris and not _teks(pic):
        salah.append('Nama PIC belum diisi')
    timbang = proses == 'Timbang'
    terpakai = [(x['mesin'], _rentang_menit(x, x['shift']), f"shift {x['shift']}") for x in baris_shift_lain]
    for b in baris:
        n = f"Baris {b['_no']}: "
        if b['site'] not in SITE:
            salah.append(n + 'site belum dipilih')
        if not timbang:
            if not b['mesin']:
                salah.append(n + 'mesin belum dipilih')
            elif b['mesin'] not in mesin_valid:
                salah.append(n + f"mesin {b['mesin']} tidak ada di daftar mesin aktif {proses}")
            if b['target'] is None or b['target'] <= 0:
                salah.append(n + 'target harus lebih dari 0')
        elif b['target'] is not None and b['target'] < 0:
            salah.append(n + 'Kg tidak boleh negatif')
        if not b['produk']:
            salah.append(n + 'produk belum diisi')
        if b['manpower'] is not None and (b['manpower'] < 0 or b['manpower'] != int(b['manpower'])):
            salah.append(n + 'manpower harus bilangan bulat')
        if not b['no_batch']:
            ingat.append(n + ('no timbang' if timbang else 'no batch') + ' masih kosong')
        rentang = _rentang_menit(b, shift)
        if rentang is None:
            ingat.append(n + 'jam mulai / selesai belum lengkap')
        if not timbang and b['mesin']:
            if rentang is not None:
                for mesin, r2, asal in terpakai:
                    if mesin == b['mesin'] and r2 is not None and rentang[0] < r2[1] and r2[0] < rentang[1]:
                        ingat.append(n + f"jam {b['mesin']} bentrok dengan {asal}")
            terpakai.append((b['mesin'], rentang, f"baris {b['_no']}"))
    return salah, ingat


def tanpa_nomor(baris):
    return [{k: b[k] for k in KOLOM_ISIAN} for b in baris]


def label_baris(b):
    return f"{b['mesin'] or 'Mesin belum dipilih'}, batch {b['no_batch'] or '-'}, {b['produk'] or 'produk belum diisi'}"


def rencana_hilang(asli, baris):
    """Rencana tersimpan (mesin + batch) yang tidak ada lagi pada isian baru, jadi akan hilang dari papan bila disimpan."""
    sisa = [(b['mesin'], b['no_batch']) for b in baris]
    hilang = []
    for b in asli:
        k = (b['mesin'], b['no_batch'])
        if k in sisa:
            sisa.remove(k)
        else:
            hilang.append(b)
    return hilang


def salin_ke_mesin(b, daftar_mesin):
    """Baris baru untuk batch yang sama di mesin lain. Target & MP dikosongkan supaya dibagi planner, tidak terhitung dobel."""
    return [{**{k: b[k] for k in KOLOM_ISIAN}, 'mesin': m, 'target': None, 'manpower': None} for m in daftar_mesin]


_CSS_PAPAN = """<style>
.pb-wrap{overflow-x:auto}
.pb{border-collapse:collapse;min-width:1240px;width:100%;table-layout:fixed;font-size:14px;line-height:1.3}
.pb th,.pb td{border:1px solid rgba(128,128,128,.35);padding:6px;vertical-align:top;text-align:left}
.pb thead th{background:rgba(128,128,128,.14)}
.pb th small{display:block;font-weight:400;opacity:.8}
.pb .site{width:64px;font-size:16px;background:rgba(128,128,128,.14)}
.pb-k{border-radius:6px;padding:6px 8px;margin-bottom:6px;overflow-wrap:anywhere}
.pb-k b,.pb-k span{display:block}
.pb-1{background:rgba(66,146,230,.20)}.pb-2{background:rgba(255,160,40,.24)}.pb-3{background:rgba(140,100,230,.22)}
.pb-legenda{display:flex;flex-wrap:wrap;gap:6px 14px;margin-bottom:8px;font-size:14px}
.pb-legenda span{padding:2px 10px;border-radius:6px}
</style>"""


def html_papan(df, daftar_site):
    """Papan harian: baris = site, kolom = proses, kartu per rencana (warna = shift). Semua teks isian di-escape."""
    e = lambda v: html.escape(_teks(v))

    def kepala(p):
        x = df[df['proses'] == p]
        if x.empty:
            isi = 'Tidak ada'
        elif PROSES_UOM[p]:
            isi = f"{format_angka(x['target'].sum())} {PROSES_UOM[p]}"
        else:
            isi = f"{len(x)} timbangan"
        return f"<th>{p}<small>{isi}</small></th>"

    def kartu(r):
        timbang = r['proses'] == 'Timbang'
        judul = (e(r['no_batch']) or 'Timbang') if timbang else e(r['mesin'])
        bagian = [f"<b>{judul}</b>", f"<span>{e(r['produk'])}</span>"]
        if not timbang:
            bagian.append(f"<span>Batch {e(r['no_batch']) or '-'}</span>")
        if not pd.isna(r['target']):
            bagian.append(f"<b>{format_angka(r['target'])} {PROSES_UOM[r['proses']] or 'Kg'}</b>")
        jam = f"{r['jam_mulai']:%H:%M}–{r['jam_selesai']:%H:%M}" if _jam(r['jam_mulai']) and _jam(r['jam_selesai']) else f"Shift {r['shift']}"
        orang = '' if pd.isna(r['manpower']) else f", {format_angka(r['manpower'])} orang"
        bagian.append(f"<span>{jam}{orang}</span>")
        if _teks(r['catatan']):
            bagian.append(f"<span>{e(r['catatan'])}</span>")
        return f"<div class='pb-k pb-{int(r['shift'])}'>{''.join(bagian)}</div>"

    d = df.sort_values(['shift', 'mesin', 'id'])
    badan = []
    for s in daftar_site:
        sel = []
        for p in PROSES_UOM:
            x = d[(d['site'] == s) & (d['proses'] == p)]
            sel.append(f"<td>{''.join(kartu(r) for r in x.to_dict('records'))}</td>")
        badan.append(f"<tr><th class='site'>{s}</th>{''.join(sel)}</tr>")
    legenda = ''.join(f"<span class='pb-{s}'>{label_shift(s)}</span>" for s in JAM_SHIFT)
    return (f"{_CSS_PAPAN}<div class='pb-legenda'>{legenda}</div><div class='pb-wrap'><table class='pb'><thead><tr>"
            f"<th class='site'>Site</th>{''.join(kepala(p) for p in PROSES_UOM)}</tr></thead><tbody>{''.join(badan)}</tbody></table></div>")
