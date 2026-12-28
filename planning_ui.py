"""
planning_ui.py
Tab Planning (papan harian, isi rencana, evaluasi) dan bagian plan vs aktual pada tab proses. Dipanggil dari app.py.
Tabel database dibuat oleh sql/001_production_plan.sql. Aturan isian ada di planning_engine.py, hitungan plan vs aktual di plan_vs_aktual.py.
"""
import hmac
import inspect
import time as _time
from datetime import timedelta

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from sqlalchemy import text

from planning_engine import (
    SITE, PROSES_UOM, JAM_SHIFT, KOLOM_ISIAN, label_baris, label_shift, format_angka,
    siapkan_tabel, rapikan_baris, rencana_hilang, salin_ke_mesin, validasi, tanpa_nomor, html_papan,
)
from kpi_core import CUTOFF_MENIT
from plan_vs_aktual import GRACE_MENIT, hari_kerja_kini, hitung_evaluasi, rekap_evaluasi, evaluasi_periode

MAKS_PIN_SALAH = 5
JEDA_PIN_DETIK = 60


class RencanaBerubah(Exception):
    """Rencana pada slot yang sama sudah disimpan orang lain sejak dibuka."""


# ==========================================
# DATABASE
# ==========================================
SQL_RENCANA = """
    SELECT id, tanggal_produksi, proses, shift, site, mesin, produk, no_batch, target, manpower,
           jam_mulai, jam_selesai, catatan, pic, dibuat_pada
    FROM t_production_plan
    WHERE diganti_pada IS NULL AND tanggal_produksi = :tgl
    ORDER BY id
"""


@st.cache_data(ttl=30, show_spinner=False)
def muat_rencana(_conn, tgl):
    """Rencana aktif pada satu tanggal produksi."""
    df = _conn.query(SQL_RENCANA, params={"tgl": tgl}, ttl=0)
    for k in ('target', 'manpower'):
        df[k] = pd.to_numeric(df[k], errors='coerce')
    return df


@st.cache_data(ttl=30, show_spinner=False)
def muat_rencana_rentang(_conn, awal, akhir):
    df = _conn.query("SELECT tanggal_produksi, proses, shift, mesin, target, manpower FROM t_production_plan "
                     "WHERE diganti_pada IS NULL AND tanggal_produksi BETWEEN :a AND :b", params={"a": awal, "b": akhir}, ttl=0)
    for k in ('target', 'manpower'):
        df[k] = pd.to_numeric(df[k], errors='coerce')
    return df


@st.cache_data(ttl=300, show_spinner=False)
def muat_mesin(_conn):
    df = _conn.query("SELECT proses, mesin FROM t_plan_mesin WHERE aktif ORDER BY proses, urutan, mesin", ttl=0)
    return {p: g['mesin'].tolist() for p, g in df.groupby('proses')}


@st.cache_data(ttl=3600, show_spinner=False)
def muat_produk(_conn):
    """Pilihan produk = nama yang benar-benar dipakai operator (180 hari terakhir), agar plan mudah dicocokkan dengan aktual."""
    df = _conn.query(
        "SELECT DISTINCT btrim(varian_produk) AS produk FROM t_oee_logs "
        "WHERE timestamp >= now() - interval '180 days' AND btrim(coalesce(varian_produk, '')) NOT IN ('', '-') "
        "UNION SELECT DISTINCT produk FROM t_production_plan WHERE diganti_pada IS NULL ORDER BY 1", ttl=0)
    return df['produk'].tolist()


@st.cache_data(ttl=30, show_spinner=False)
def cari_tanggal_sebelumnya(_conn, tgl, proses, shift):
    df = _conn.query(
        "SELECT max(tanggal_produksi) AS tgl FROM t_production_plan "
        "WHERE diganti_pada IS NULL AND proses = :p AND shift = :s AND tanggal_produksi < :tgl",
        params={"p": proses, "s": shift, "tgl": tgl}, ttl=0)
    v = df['tgl'].iloc[0]
    return None if pd.isna(v) else pd.Timestamp(v).date()


def simpan_rencana(conn, slot, baris, pic, id_lama):
    """
    Ganti seluruh rencana satu slot (tanggal, proses, shift) dalam satu transaksi. Baris lama tidak dihapus, hanya ditandai
    'diganti_pada', sehingga riwayat perubahan tetap ada. id_lama = id yang tampil saat slot dibuka; bila berbeda dengan
    isi database sekarang, berarti ada orang lain yang menyimpan lebih dulu -> RencanaBerubah.
    """
    tgl, proses, shift = slot
    kunci = {"tgl": tgl, "p": proses, "s": shift}
    with conn.session as s:
        s.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": f"plan|{tgl}|{proses}|{shift}"})
        kini = [r[0] for r in s.execute(text(
            "SELECT id FROM t_production_plan WHERE diganti_pada IS NULL AND tanggal_produksi = :tgl AND proses = :p AND shift = :s"), kunci)]
        if sorted(kini) != sorted(id_lama):
            s.rollback()
            raise RencanaBerubah()
        s.execute(text(
            "UPDATE t_production_plan SET diganti_pada = now() "
            "WHERE diganti_pada IS NULL AND tanggal_produksi = :tgl AND proses = :p AND shift = :s"), kunci)
        if baris:
            s.execute(text(
                "INSERT INTO t_production_plan (tanggal_produksi, proses, shift, site, mesin, produk, no_batch, target, uom, "
                "manpower, jam_mulai, jam_selesai, catatan, pic) VALUES (:tgl, :p, :s, :site, :mesin, :produk, :no_batch, :target, "
                ":uom, :manpower, :jam_mulai, :jam_selesai, :catatan, :pic)"),
                [{**kunci, **b, "manpower": None if b["manpower"] is None else int(b["manpower"]),
                  "uom": PROSES_UOM[proses] or 'Kg', "pic": pic} for b in tanpa_nomor(baris)])
        s.commit()


# ==========================================
# PIN PLANNER
# ==========================================
@st.cache_resource(show_spinner=False)
def _penghitung_pin():
    return {"salah": 0, "kunci_sampai": 0.0}      # dipakai bersama semua pengunjung, agar PIN tidak bisa ditebak lewat refresh


def _cek_pin():
    ss, h = st.session_state, _penghitung_pin()
    isian = str(ss.get("plan_pin") or "")
    ss["plan_pin"] = ""
    if _time.time() < h["kunci_sampai"]:
        ss["plan_pin_pesan"] = f"Terlalu banyak PIN salah. Coba lagi dalam {int(h['kunci_sampai'] - _time.time()) + 1} detik."
        return
    if hmac.compare_digest(isian.encode(), str(st.secrets.get("PLANNER_PIN", "")).encode()):
        h["salah"] = 0
        ss["plan_buka"] = True
        ss.pop("plan_pin_pesan", None)
        return
    h["salah"] += 1
    ss["plan_pin_pesan"] = "PIN salah."
    if h["salah"] >= MAKS_PIN_SALAH:
        h["salah"], h["kunci_sampai"] = 0, _time.time() + JEDA_PIN_DETIK


# ==========================================
# HELPER TAMPILAN
# ==========================================
_HARI = ["Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"]


def _tanggal_id(d):
    return f"{_HARI[d.weekday()]}, {d:%d/%m/%Y}"


def _geser(kunci, n):
    st.session_state[kunci] = st.session_state[kunci] + timedelta(days=n)


def _pilih_tanggal(kunci, awal):
    st.session_state.setdefault(kunci, awal)
    a, b, c = st.columns([1, 4, 1], vertical_alignment="bottom")
    a.button("◀", key=f"{kunci}_mundur", on_click=_geser, args=(kunci, -1), help="Hari sebelumnya", use_container_width=True)
    c.button("▶", key=f"{kunci}_maju", on_click=_geser, args=(kunci, 1), help="Hari berikutnya", use_container_width=True)
    return b.date_input("Tanggal produksi", key=kunci, format="DD/MM/YYYY")


# ==========================================
# PAPAN HARIAN
# ==========================================
def _papan(conn, hari_ini):
    k1, k2, k3 = st.columns([2, 1, 1], vertical_alignment="bottom")
    with k1:
        tgl = _pilih_tanggal("plan_papan_tgl", hari_ini)
    shift = k2.selectbox("Shift", [0] + list(JAM_SHIFT), format_func=lambda x: label_shift(x) if x else "Semua shift", key="plan_papan_shift")
    site = k3.selectbox("Site", ["Semua site"] + SITE, key="plan_papan_site")

    df = muat_rencana(conn, tgl)
    st.markdown(f"#### {_tanggal_id(tgl)}")
    if df.empty:
        st.info("Belum ada rencana untuk tanggal ini. Isi lewat tab **Isi rencana**.")
        return
    simpan_akhir = pd.to_datetime(df['dibuat_pada'], utc=True).max().tz_convert('Asia/Jakarta')
    st.caption(f"{len(df)} rencana, {format_angka(df['manpower'].sum())} manpower. PIC: {', '.join(sorted(df['pic'].unique()))}. "
               f"Terakhir disimpan {simpan_akhir:%d/%m/%Y %H:%M} WIB.")
    if shift:
        df = df[df['shift'] == shift]
    daftar_site = SITE if site == "Semua site" else [site]
    df = df[df['site'].isin(daftar_site)]
    if df.empty:
        st.info("Tidak ada rencana yang sesuai filter.")
    else:
        st.html(html_papan(df, daftar_site))


# ==========================================
# ISI RENCANA
# ==========================================
def _buka_slot(conn, slot):
    """
    Isi awal tabel hanya diganti saat slot berpindah / disalin / disimpan. Selama mengetik, st.data_editor memegang
    perubahannya sendiri. Draf per slot disimpan supaya isian tidak hilang saat berpindah proses / shift / tanggal.
    """
    ss = st.session_state
    if ss.get("plan_slot") == slot:
        return
    draf = ss.setdefault("plan_draf", {}).get(slot)
    if draf is None:
        muat_rencana.clear()
        df = muat_rencana(conn, slot[0])
        df = df[(df['proses'] == slot[1]) & (df['shift'] == slot[2])]
        asli = siapkan_tabel(df)
        draf = {"id_lama": df['id'].tolist(), "asli": asli, "isi": asli, "pic": df['pic'].iloc[0] if len(df) else None}
    ss["plan_draf"][slot] = draf
    ss["plan_slot"] = slot
    ss["plan_awal"] = draf["isi"]
    ss["plan_versi"] = ss.get("plan_versi", 0) + 1
    if draf["pic"] and not ss.get("plan_pic"):
        ss["plan_pic"] = draf["pic"]


def _ganti_isi(slot, isi):
    ss = st.session_state
    ss["plan_draf"][slot]["isi"] = isi
    ss["plan_awal"] = isi
    ss["plan_versi"] += 1


def _buang_draf(slot):
    ss = st.session_state
    ss["plan_draf"].pop(slot, None)
    ss.pop("plan_slot", None)


def _klik_salin(conn, slot, tgl_sumber):
    ss = st.session_state
    try:
        df = muat_rencana(conn, tgl_sumber)
    except Exception as e:
        ss["plan_pesan"] = ("error", f"Gagal menyalin rencana: {e}")
        return
    df = df[(df['proses'] == slot[1]) & (df['shift'] == slot[2])]
    baru = siapkan_tabel(df)
    baru['no_batch'] = None
    lama = tanpa_nomor(rapikan_baris(ss["plan_draf"][slot]["isi"], slot[1]))
    _ganti_isi(slot, siapkan_tabel(lama + baru.to_dict('records')))
    ss["plan_pesan"] = ("info", f"{len(baru)} baris disalin dari {_tanggal_id(tgl_sumber)}. Nomor batch dikosongkan, belum disimpan.")


def _klik_batal(slot):
    _buang_draf(slot)
    st.session_state["plan_pesan"] = ("info", "Perubahan dibatalkan.")


def _minta_simpan(slot):
    """Simpan dijalankan di _isi setelah tabel dibaca ulang, agar ketikan terakhir sebelum klik ikut tersimpan."""
    st.session_state["plan_minta_simpan"] = slot


def _tambah_mesin(slot, sumber):
    ss = st.session_state
    pilihan = ss.get("plan_mesin_lain") or []
    b = sumber.get(ss.get("plan_baris_sumber"))
    if not pilihan or b is None:
        return
    isi = tanpa_nomor(rapikan_baris(ss["plan_draf"][slot]["isi"], slot[1]))
    _ganti_isi(slot, siapkan_tabel(isi + salin_ke_mesin(b, pilihan)))
    ss["plan_mesin_lain"] = []
    ss["plan_pesan"] = ("info", f"{len(pilihan)} baris ditambahkan untuk batch {b['no_batch'] or '-'}. Isi target dan MP tiap mesin, lalu simpan.")


def _simpan(conn, slot, baris, pic):
    ss = st.session_state
    if not ss.get("plan_buka"):
        return
    try:
        simpan_rencana(conn, slot, baris, pic, ss["plan_draf"][slot]["id_lama"])
    except RencanaBerubah:
        ss["plan_pesan"] = ("error", "Belum disimpan: rencana ini baru saja diubah orang lain. Klik **Batalkan perubahan** untuk memuat versi "
                                     "terbaru, lalu isi ulang perubahan Anda.")
        return
    except Exception as e:
        ss["plan_pesan"] = ("error", f"Gagal menyimpan, isian Anda masih ada di tabel. Detail: {e}")
        return
    muat_rencana.clear()
    muat_rencana_rentang.clear()
    cari_tanggal_sebelumnya.clear()
    _buang_draf(slot)
    ss["plan_papan_tujuan"] = slot[0]      # dipakai sebelum papan digambar pada putaran berikutnya
    nama = f"{slot[1]} shift {slot[2]}, {_tanggal_id(slot[0])}"
    ss["plan_pesan"] = ("success", f"{len(baris)} rencana {nama} tersimpan." if baris else f"Rencana {nama} dikosongkan.")


def _tambah_produk(slot):
    ss = st.session_state
    nama = " ".join(str(ss.get("plan_produk_baru") or "").split())
    if nama:
        ss.setdefault("plan_produk_ekstra", []).append(nama)
        _ganti_isi(slot, ss["plan_draf"][slot]["isi"])      # pilihan kolom berubah -> tabel dibuat ulang dari isian terakhir
        ss["plan_pesan"] = ("info", f"\"{nama}\" ditambahkan ke pilihan produk.")
    ss["plan_produk_baru"] = ""


def _isi(conn, hari_ini):
    ss = st.session_state
    if not str(st.secrets.get("PLANNER_PIN", "")):
        st.info("Pengisian rencana belum diaktifkan. Admin perlu mengisi `PLANNER_PIN` di Streamlit Secrets.")
        return
    if not ss.get("plan_buka"):
        with st.form("plan_form_pin", width=420):
            st.text_input("PIN planner", type="password", key="plan_pin", autocomplete="off")
            st.form_submit_button("Buka", type="primary", on_click=_cek_pin)
        if ss.get("plan_pin_pesan"):
            st.error(ss["plan_pin_pesan"])
        st.caption("Semua orang bisa melihat papan harian. Hanya planner yang tahu PIN bisa mengisi.")
        return

    k1, k2, k3, k4 = st.columns([2.4, 1, 1.3, 1.3], vertical_alignment="bottom")
    with k1:
        tgl = _pilih_tanggal("plan_isi_tgl", hari_ini + timedelta(days=1))
    proses = k2.selectbox("Proses", list(PROSES_UOM), index=list(PROSES_UOM).index("Press"), key="plan_isi_proses")
    shift = k3.selectbox("Shift", list(JAM_SHIFT), format_func=label_shift, key="plan_isi_shift")
    slot = (tgl, proses, shift)
    _buka_slot(conn, slot)
    pic = k4.text_input("PIC", key="plan_pic", placeholder="Nama planner")
    draf = ss["plan_draf"][slot]
    timbang = proses == "Timbang"

    mesin = muat_mesin(conn).get(proses, [])
    if not timbang and not mesin:
        st.warning(f"Belum ada mesin aktif untuk {proses} di tabel `t_plan_mesin`.")
    # Nilai yang sudah tersimpan tetap ada di pilihan walau mesin dinonaktifkan / produk tidak lagi muncul di log
    opsi_mesin = list(dict.fromkeys(mesin + ss["plan_awal"]["mesin"].dropna().tolist()))
    opsi_produk = sorted(set(muat_produk(conn)) | set(ss.get("plan_produk_ekstra", [])) | set(ss["plan_awal"]["produk"].dropna()), key=str.upper)

    st.markdown(f"#### {proses} shift {shift}, {_tanggal_id(tgl)}")
    C = st.column_config
    satuan = PROSES_UOM[proses] or "Kg"
    hasil = st.data_editor(
        ss["plan_awal"], key=f"plan_tabel_{ss['plan_versi']}", num_rows="dynamic", hide_index=True, use_container_width=True,
        column_order=[k for k in KOLOM_ISIAN if not (timbang and k == "mesin")],
        column_config={
            "site": C.SelectboxColumn("Site", options=SITE, default=SITE[0], width=80),
            "mesin": C.SelectboxColumn("Mesin", options=opsi_mesin, width=170),
            "produk": C.SelectboxColumn("Produk / varian", options=opsi_produk, width=220),
            "no_batch": C.TextColumn("No timbang" if timbang else "No batch", max_chars=60, width=110),
            "target": C.NumberColumn("Kg (opsional)" if timbang else f"Target ({satuan})", min_value=0, format="localized", width=120),
            "manpower": C.NumberColumn("MP", help="Rencana manpower (orang)", min_value=0, step=1, width=65),
            "jam_mulai": C.TimeColumn("Mulai", default=JAM_SHIFT[shift][0], format="HH:mm", width=80),
            "jam_selesai": C.TimeColumn("Selesai", default=JAM_SHIFT[shift][1], format="HH:mm", width=85),
            "catatan": C.TextColumn("Catatan", max_chars=300, width=120),
        },
    )
    draf["isi"] = siapkan_tabel(hasil)
    baris = rapikan_baris(hasil, proses)
    berubah = tanpa_nomor(baris) != tanpa_nomor(rapikan_baris(draf["asli"], proses))

    df_hari = muat_rencana(conn, tgl)
    lain = df_hari[(df_hari['proses'] == proses) & (df_hari['shift'] != shift)].to_dict('records')
    salah, ingat = validasi(baris, proses, shift, pic, set(mesin), lain)
    kosongkan = berubah and not baris

    if ss.pop("plan_minta_simpan", None) == slot and berubah and not salah:
        _simpan(conn, slot, baris, pic.strip())
        try:
            st.rerun(scope="fragment")
        except st.errors.StreamlitAPIException:      # sedang memuat seluruh halaman, bukan hanya bagian planning
            st.rerun()

    b1, b2, b3, _ = st.columns([1.3, 1.6, 1.3, 2])
    b1.button("Kosongkan rencana" if kosongkan else "Simpan rencana", type="primary", key="plan_simpan", disabled=not berubah or bool(salah),
              on_click=_minta_simpan, args=(slot,), use_container_width=True)
    sumber = cari_tanggal_sebelumnya(conn, tgl, proses, shift)
    b2.button(f"Salin dari {_tanggal_id(sumber)}" if sumber else "Tidak ada rencana sebelumnya", key="plan_salin", disabled=sumber is None,
              on_click=_klik_salin, args=(conn, slot, sumber), use_container_width=True)
    b3.button("Batalkan perubahan", key="plan_batal", disabled=not berubah, on_click=_klik_batal, args=(slot,), use_container_width=True)

    if not timbang and baris:
        with st.popover("➕ Batch yang sama di mesin lain"):
            sumber_baris = {b['_no']: b for b in baris}
            st.selectbox("Baris yang disalin", list(sumber_baris), format_func=lambda n: f"Baris {n}: {label_baris(sumber_baris[n])}" if n in sumber_baris else str(n),
                         key="plan_baris_sumber")
            st.multiselect("Mesin tambahan", mesin, key="plan_mesin_lain", placeholder="Pilih satu atau beberapa mesin")
            st.button("Tambahkan baris", key="plan_tambah_mesin", on_click=_tambah_mesin, args=(slot, sumber_baris))

    pesan = ss.pop("plan_pesan", None)
    if pesan:
        getattr(st, pesan[0])(pesan[1])
    if berubah:
        if kosongkan:
            st.warning("Semua baris dihapus. Klik **Kosongkan rencana** untuk menyimpan slot ini sebagai kosong.")
        hilang = [] if kosongkan else rencana_hilang(rapikan_baris(draf["asli"], proses), baris)
        if hilang:
            st.warning("**Rencana tersimpan ini akan diganti dan hilang dari papan**\n" + "".join(f"\n- {label_baris(b)}" for b in hilang)
                       + "\n\nKalau maksudnya menambah mesin, klik **Batalkan perubahan**, lalu pakai **Batch yang sama di mesin lain**.")
        if salah:
            st.error("**Lengkapi sebelum menyimpan**\n" + "".join(f"\n- {x}" for x in salah))
        if ingat:
            st.warning("**Perlu dicek, tetap bisa disimpan**\n" + "".join(f"\n- {x}" for x in ingat))
    lain_draf = [s for s, d in ss["plan_draf"].items() if s != slot
                 and tanpa_nomor(rapikan_baris(d["isi"], s[1])) != tanpa_nomor(rapikan_baris(d["asli"], s[1]))]
    if lain_draf:
        st.caption("Belum disimpan di: " + "; ".join(f"{p} shift {s} ({t:%d/%m})" for t, p, s in lain_draf))
    st.caption("Satu baris = satu kartu di papan. Mengubah baris yang sudah ada berarti mengganti rencananya. "
               "Tambah baris: klik baris kosong paling bawah. Hapus baris: centang di kiri tabel, lalu klik ikon tempat sampah.")
    with st.expander("Produk belum ada di pilihan?"):
        st.text_input("Ketik nama produk lalu tekan Enter", key="plan_produk_baru", on_change=_tambah_produk, args=(slot,))


# ==========================================
# PLAN VS AKTUAL
# ==========================================
_WARNA = {
    **dict.fromkeys(("Sesuai", "Tercapai", "Terlaksana"), "color:#1a8a4a;font-weight:600"),
    **dict.fromkeys(("Mendekati", "Jalan tanpa plan", "Tidak di-plan", "Target kosong", "OEE belum diisi", "Kg belum dicatat", "Batch berlanjut"),
                    "color:#b36b00;font-weight:600"),
    **dict.fromkeys(("Plan tidak jalan", "Tidak berproduksi", "Di bawah plan"), "color:#d63b3b;font-weight:600"),
}


def _tabel(df):
    persen = [k for k in df.columns if k.endswith("%")]
    angka = [k for k in df.select_dtypes("number").columns if k not in persen]
    gaya = df.style.format({**{k: (lambda v: "" if pd.isna(v) else format_angka(v)) for k in angka},
                            **{k: (lambda v: "" if pd.isna(v) else f"{v:.1f}%".replace(".", ",")) for k in persen}})
    status = [k for k in ("Status Mesin", "Status Output") if k in df.columns]
    if status:
        gaya = gaya.map(lambda v: _WARNA.get(v, ""), subset=status)
    # placeholder (sel kosong) baru ada di Streamlit versi lebih baru; tanpa itu sel kosong tampil "None"
    opsi = {"placeholder": "-"} if "placeholder" in inspect.signature(st.dataframe).parameters else {}
    st.dataframe(gaya, use_container_width=True, hide_index=True, height=min(38 + 35 * len(df), 720), **opsi)


def _sekarang():
    return pd.Timestamp.now(tz="Asia/Jakarta").tz_localize(None)


def _evaluasi(conn, muat_aktual):
    kini = hari_kerja_kini(_sekarang()).date()
    k1, k2, k3 = st.columns([2, 1, 1.4], vertical_alignment="bottom")
    with k1:
        tgl = _pilih_tanggal("plan_eval_tgl", kini - timedelta(days=1))
    batas = k2.number_input('Batas "Mendekati" (%)', 1, 100, 90, key="plan_eval_batas")
    sembunyi = k3.checkbox("Sembunyikan mesin tanpa plan dan aktual", value=True, key="plan_eval_sembunyi")
    st.markdown(f"#### Evaluasi plan vs aktual, {_tanggal_id(tgl)}")
    if tgl > kini:
        st.info("Tanggal ini belum berjalan, jadi belum ada data aktual.")
        return
    if tgl == kini:
        st.warning("Hari kerja ini belum selesai. Mesin yang belum mengisi form masih terbaca **Plan tidak jalan**.")
    plan = muat_rencana(conn, tgl)
    if plan.empty:
        st.info("Tidak ada rencana pada tanggal ini, sehingga semua aktual terbaca **Jalan tanpa plan**.")
    aktual, sic_jalan = muat_aktual(tgl, tgl)
    detail = hitung_evaluasi(plan, aktual, sic_jalan, tgl, muat_mesin(conn), batas / 100)
    _tabel(rekap_evaluasi(detail))
    st.markdown("**Rincian per mesin**")
    if sembunyi:
        detail = detail[detail['Status Mesin'] != '-']
    if detail.empty:
        st.info("Tidak ada plan maupun aktual pada tanggal ini.")
    else:
        _tabel(detail)
    st.caption("Pcs dari form OEE. Kg = bobot batch, dihitung sekali pada hari kerja terakhir batch di mesin itu. Timbang dinilai terlaksana atau tidak. "
               "Hari kerja berganti pukul 06:15.")


def _pesan_gagal(e):
    if "t_production_plan" in str(e) or "t_plan_mesin" in str(e):
        st.warning("Tabel planning belum bisa dibaca. Jalankan `sql/001_production_plan.sql` di Supabase SQL Editor, lalu muat ulang halaman.")
        with st.expander("Detail"):
            st.code(str(e))
    else:
        st.error(f"Bagian planning mengalami kesalahan: {e}")


def _perbandingan_output(aktual, awal, akhir, proses, df_sic_fp, df_oee_fp):
    """Total Output harian: cara lama (SIC, tanggal kalender) vs OEE kalender vs usulan (OEE, hari kerja)."""
    def harian(df, kol):
        if df is None or len(df) == 0:
            return pd.Series(dtype=float)
        return pd.to_numeric(df[kol], errors='coerce').fillna(0).groupby(pd.to_datetime(df['TIMESTAMP']).dt.normalize()).sum()

    a = aktual[aktual['proses'].isin(proses) & aktual['tanggal'].between(pd.Timestamp(awal), pd.Timestamp(akhir))]
    t = pd.DataFrame({
        'Sekarang (SIC, ganti hari 00:00)': harian(df_sic_fp, 'OUTPUT_PCS'),
        'OEE, ganti hari 00:00': harian(df_oee_fp, 'CAPAIN_PRODUKSI_PCS'),
        'Usulan (OEE, ganti hari 06:15)': a.groupby('tanggal')['nilai'].sum(),
    }).fillna(0.0).sort_index()
    if t.empty:
        st.info("Tidak ada data pada periode ini.")
        return
    lama, baru = t.columns[0], t.columns[2]
    t['Selisih usulan vs sekarang'] = t[baru] - t[lama]
    t['Selisih %'] = (t[baru] / t[lama].where(t[lama] > 0) - 1) * 100
    tl, tb = t[lama].sum(), t[baru].sum()
    c1, c2, c3 = st.columns(3)
    c1.metric("Total sekarang (SIC)", f"{format_angka(tl)} Pcs")
    c2.metric("Total usulan (OEE)", f"{format_angka(tb)} Pcs")
    c3.metric("Selisih", f"{format_angka(tb - tl)} Pcs", f"{(tb / tl - 1) * 100:+.1f}%".replace(".", ",") if tl > 0 else None, delta_color="off")
    t.insert(0, 'Tanggal', [d.strftime('%d/%m/%Y') for d in t.index])
    _tabel(t.reset_index(drop=True))
    st.caption("Metrik Total Output di atas masih memakai cara sekarang. Tabel ini untuk memutuskan apakah akan diganti.")


def _persen(v):
    return "-" if pd.isna(v) else f"{v:.1f}%".replace(".", ",")


def _rekap_gabungan(r, hari, satuan):
    target, akt, lain = r['Target'].sum(), r['Aktual Output'].sum(), r['Aktual tanpa plan'].sum()
    n, ok = int(r['Mesin di-plan'].sum()), int(r['Plan & jalan'].sum())
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Target plan", f"{format_angka(target)} {satuan}")
    c2.metric("Aktual mesin ter-plan", f"{format_angka(akt)} {satuan}", help="Dari form OEE")
    c3.metric("Pencapaian plan", f"{akt / target * 100:.1f}%".replace(".", ",") if target > 0 else "-")
    c4.metric("Kepatuhan mesin", f"{ok / n * 100:.1f}%".replace(".", ",") if n else "-", help="Mesin ter-plan yang jalan dibagi semua mesin ter-plan, dihitung per hari")
    st.caption(f"Dinilai: {len(hari)} hari kerja yang selesai dan punya rencana ({hari[0]:%d/%m} s.d. {hari[-1]:%d/%m}). {ok} dari {n} mesin-hari jalan. "
               f"Output tanpa plan pada hari yang sama: {format_angka(lain)} {satuan}.")


def _rekap_per_proses(r, d, hari):
    """Kg tidak dijumlahkan antar proses: batch yang sama melewati Mixing, TR, lalu Hammer."""
    for kol, x in zip(st.columns(len(r)), r.to_dict('records')):
        with kol:
            n, ok = int(x['Mesin di-plan']), int(x['Plan & jalan'])
            st.markdown(f"**{x['Proses']}**")
            if not n:
                st.caption("Tidak ada rencana pada periode ini.")
            elif x['UOM'] == '-':
                st.metric("Terlaksana", f"{ok} dari {n} hari", help="Timbang tidak punya target Kg, hanya dinilai terlaksana atau tidak")
            else:
                st.metric("Pencapaian plan", _persen(x['Pencapaian %']))
                st.caption(f"Aktual {format_angka(x['Aktual Output'])} dari target {format_angka(x['Target'])} Kg  \n"
                           f"Kepatuhan mesin {_persen(x['Kepatuhan mesin %'])} ({ok} dari {n} mesin-hari)  \n"
                           f"Tanpa plan {format_angka(x['Aktual tanpa plan'])} Kg")
    st.caption(f"Dinilai: {len(hari)} hari kerja yang selesai dan punya rencana ({hari[0]:%d/%m} s.d. {hari[-1]:%d/%m}). "
               "Kg = bobot batch, dihitung sekali pada hari kerja terakhir batch di mesin itu (ganti hari 06:15).")
    kosong = int((d['Status Output'] == 'Kg belum dicatat').sum())
    if kosong:
        st.warning(f"{kosong} mesin-hari sudah jalan tetapi Kg batch-nya belum dicatat, sehingga pencapaian terbaca lebih rendah dari sebenarnya.")


def data_plan_report(conn, muat_aktual, tgl):
    """
    Data halaman plan vs aktual pada Report Harian (hitungan sama dengan tab Evaluasi). Return (data | None, pesan | None).
    Tidak pernah melempar error, agar report utama tetap terbentuk.
    """
    try:
        plan = muat_rencana(conn, tgl)
        if plan.empty:
            return None, "Halaman plan vs aktual tidak disertakan karena tidak ada rencana pada tanggal ini."
        aktual, sic_jalan = muat_aktual(tgl, tgl)
        detail = hitung_evaluasi(plan, aktual, sic_jalan, tgl, muat_mesin(conn))
        # Form shift 3 masih bisa masuk sampai akhir masa tenggang (07:30) keesokan harinya
        tutup = pd.Timestamp(tgl) + pd.Timedelta(days=1, minutes=CUTOFF_MENIT + GRACE_MENIT)
        return {"rekap": rekap_evaluasi(detail), "detail": detail[detail['Status Mesin'] != '-'].reset_index(drop=True),
                "belum_lengkap": _sekarang() < tutup}, None
    except Exception as e:
        return None, f"Halaman plan vs aktual tidak dapat dibuat: {e}"


def tampilkan_plan_vs_aktual(conn, muat_aktual, proses, awal, akhir, df_sic_lama=None, df_oee_lama=None):
    """Bagian plan pada tab proses. Hanya hari kerja yang sudah selesai dan punya rencana yang dinilai."""
    try:
        satuan = PROSES_UOM[proses[0]]
        st.markdown(f"### 🎯 Plan vs aktual: {', '.join(proses[:-1])} & {proses[-1]}")
        plan = muat_rencana_rentang(conn, awal, akhir)
        ada_plan = plan['proses'].isin(proses).any()
        aktual, sic_jalan = muat_aktual(awal, akhir) if ada_plan or df_sic_lama is not None else (None, None)
        d, hari = evaluasi_periode(plan, aktual, sic_jalan, awal, akhir, _sekarang(), muat_mesin(conn), proses) if ada_plan else (pd.DataFrame(), [])
        if not hari:
            st.info("Belum ada hari kerja selesai yang punya rencana pada periode ini.")
        else:
            r = rekap_evaluasi(d, proses)
            if satuan == 'Kg':
                _rekap_per_proses(r, d, hari)
            else:
                _rekap_gabungan(r, hari, satuan)
            g = d[d['UOM'] != '-'].groupby(['Proses', 'Mesin / Line'], sort=False)[['Target', 'Aktual']].sum().reset_index()
            g = g.iloc[::-1]
            fig = go.Figure([
                go.Bar(y=g['Mesin / Line'], x=g['Aktual'], orientation='h', name='Aktual', marker_color='#2F6FB0',
                       hovertemplate='%{y}<br>Aktual: %{x:,.0f}<extra></extra>'),
                go.Scatter(y=g['Mesin / Line'], x=g['Target'].where(g['Target'] > 0), mode='markers', name='Target plan',
                           marker=dict(symbol='line-ns', size=20, line=dict(width=4, color='#E4572E')),
                           hovertemplate='%{y}<br>Target: %{x:,.0f}<extra></extra>'),
            ])
            fig.update_layout(height=max(260, 90 + 34 * len(g)), margin=dict(t=40, b=10), xaxis_title=satuan, separators=',.',
                              legend=dict(orientation='h', yanchor='bottom', y=1.0, xanchor='right', x=1))
            st.plotly_chart(fig, use_container_width=True, key=f"plan_grafik_{'_'.join(proses)}")
            with st.expander("Rincian per hari dan mesin"):
                x = d.copy()
                x['Tanggal'] = x['Tanggal'].dt.strftime('%d/%m/%Y')
                _tabel(x)
        if df_sic_lama is not None:
            with st.expander("🔍 Cek angka Total Output: cara sekarang vs usulan"):
                _perbandingan_output(aktual, awal, akhir, proses, df_sic_lama, df_oee_lama)
    except Exception as e:
        _pesan_gagal(e)
    st.markdown("---")


@st.fragment
def tampilkan_planning(conn, muat_aktual):
    """Fragment: mengisi tabel tidak menghitung ulang tab lain. muat_aktual(awal, akhir) -> (df_aktual, sic_jalan)."""
    st.subheader("🗓️ Planning Produksi Harian")
    hari_ini = pd.Timestamp.now(tz="Asia/Jakarta").date()
    tujuan = st.session_state.pop("plan_papan_tujuan", None)
    if tujuan:
        st.session_state["plan_papan_tgl"] = tujuan
    tab_papan, tab_isi, tab_eval = st.tabs(["Papan harian", "Isi rencana", "Evaluasi plan vs aktual"])
    for tab, isi in ((tab_papan, lambda: _papan(conn, hari_ini)), (tab_isi, lambda: _isi(conn, hari_ini)),
                     (tab_eval, lambda: _evaluasi(conn, muat_aktual))):
        with tab:
            try:
                isi()
            except Exception as e:
                _pesan_gagal(e)
