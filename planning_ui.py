"""
planning_ui.py
Tab Planning: papan harian + isi rencana. Dipanggil dari app.py lewat tampilkan_planning(conn).
Tabel database dibuat oleh sql/001_production_plan.sql. Aturan & validasi ada di planning_engine.py.
"""
import hmac
import time as _time
from datetime import timedelta

import pandas as pd
import streamlit as st
from sqlalchemy import text

from planning_engine import (
    SITE, PROSES_UOM, JAM_SHIFT, KOLOM_ISIAN, label_shift, format_angka,
    siapkan_tabel, rapikan_baris, validasi, tanpa_nomor, html_papan,
)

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


def _klik_simpan(conn, slot, baris, pic):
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
    cari_tanggal_sebelumnya.clear()
    _buang_draf(slot)
    ss["plan_papan_tgl"] = slot[0]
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

    b1, b2, b3, _ = st.columns([1.3, 1.6, 1.3, 2])
    b1.button("Kosongkan rencana" if kosongkan else "Simpan rencana", type="primary", key="plan_simpan", disabled=not berubah or bool(salah),
              on_click=_klik_simpan, args=(conn, slot, baris, pic.strip()), use_container_width=True)
    sumber = cari_tanggal_sebelumnya(conn, tgl, proses, shift)
    b2.button(f"Salin dari {_tanggal_id(sumber)}" if sumber else "Tidak ada rencana sebelumnya", key="plan_salin", disabled=sumber is None,
              on_click=_klik_salin, args=(conn, slot, sumber), use_container_width=True)
    b3.button("Batalkan perubahan", key="plan_batal", disabled=not berubah, on_click=_klik_batal, args=(slot,), use_container_width=True)

    pesan = ss.pop("plan_pesan", None)
    if pesan:
        getattr(st, pesan[0])(pesan[1])
    if berubah:
        if kosongkan:
            st.warning("Semua baris dihapus. Klik **Kosongkan rencana** untuk menyimpan slot ini sebagai kosong.")
        if salah:
            st.error("**Lengkapi sebelum menyimpan**\n" + "".join(f"\n- {x}" for x in salah))
        if ingat:
            st.warning("**Perlu dicek, tetap bisa disimpan**\n" + "".join(f"\n- {x}" for x in ingat))
    lain_draf = [s for s, d in ss["plan_draf"].items() if s != slot
                 and tanpa_nomor(rapikan_baris(d["isi"], s[1])) != tanpa_nomor(rapikan_baris(d["asli"], s[1]))]
    if lain_draf:
        st.caption("Belum disimpan di: " + "; ".join(f"{p} shift {s} ({t:%d/%m})" for t, p, s in lain_draf))
    st.caption("Tambah baris: klik baris kosong paling bawah. Hapus baris: centang di kiri tabel, lalu klik ikon tempat sampah.")
    with st.expander("Produk belum ada di pilihan?"):
        st.text_input("Ketik nama produk lalu tekan Enter", key="plan_produk_baru", on_change=_tambah_produk, args=(slot,))


@st.fragment
def tampilkan_planning(conn):
    """Fragment: mengisi tabel tidak menghitung ulang tab lain."""
    st.subheader("🗓️ Planning Produksi Harian")
    hari_ini = pd.Timestamp.now(tz="Asia/Jakarta").date()
    try:
        tab_papan, tab_isi = st.tabs(["Papan harian", "Isi rencana"])
        with tab_papan:
            _papan(conn, hari_ini)
        with tab_isi:
            _isi(conn, hari_ini)
    except Exception as e:
        if "t_production_plan" in str(e) or "t_plan_mesin" in str(e):
            st.warning("Tabel planning belum bisa dibaca. Jalankan `sql/001_production_plan.sql` di Supabase SQL Editor, lalu muat ulang halaman.")
            with st.expander("Detail"):
                st.code(str(e))
        else:
            st.error(f"Tab Planning mengalami kesalahan: {e}")
