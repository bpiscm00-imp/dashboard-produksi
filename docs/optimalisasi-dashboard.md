# Optimalisasi Dashboard: ringkasan dan lanjutan

Kata kunci: **"Optimalisasi Dashboard"** atau **"Status Mesin"**. Terakhir diperbarui 28/12/2026.

**Status: ditahan (hold).** Pengguna memperbaiki sumber input (form) lebih dulu. Jangan mengubah kode atau menggabungkan pull request
sebelum pengguna meminta.

## 1. Fakta yang menentukan semuanya
- Data SIC, OEE, dan QC diisi lewat form ke Google Sheet, lalu disalin ke Supabase **sekali sehari pukul 07:00**.
- Proses salinnya tidak ada di repo ini. Alat yang dipakai belum diketahui (Apps Script atau lainnya).
- Akibatnya:
  - Data hari berjalan hampir kosong sampai sinkron berikutnya.
  - Form shift 3 yang diisi 07:00–07:30 baru masuk keesokan harinya, sehingga angka kemarin bisa kurang sepanjang hari ini.
  - Plan vs aktual pada hari berjalan belum bisa dipakai. Evaluasi hari sebelumnya bisa, dengan catatan shift 3 di atas.

## 2. Status mesin (kode selesai, ditahan)
- Pull request #3, branch `claude/status-mesin`. Lolos uji dengan data uji, **belum dengan data Supabase asli**.
- Aturan yang sudah disetujui: Aktif (input dalam 2 jam terakhir, `BATAS_AKTIF_MENIT`), Jalan hari ini, Tidak ada aktivitas hari ini.
  Hari kerja berganti 06:15 WIB dan tidak mengikuti filter tanggal. Pcs = jumlah SIC, OEE hanya bila SIC kosong, tidak dijumlahkan.
- **Jangan digabung selama sinkron masih sekali sehari**, karena semua mesin akan terbaca tidak aktif.

| Pilihan | Hasil | Kekurangan |
|---|---|---|
| A. Sinkron tiap 15–30 menit (disarankan) | Status mesin bisa dipakai hampir seperti sekarang | Proses sinkron perlu diubah |
| B. Dashboard membaca Google Sheet langsung untuk hari ini | Data paling baru | Perlu akses Google, lebih lambat, dua sumber data |
| C. Ubah menjadi "Aktivitas mesin kemarin" | Cocok dengan sinkron harian | Tidak menjawab mesin mana yang jalan sekarang |

Bila memilih A:
- Proses sinkron harus aman dijalankan berulang (tidak membuat baris ganda).
- Tampilkan jam input terakhir yang masuk ke Supabase, bukan hanya jam dashboard memuat data.
- Beri peringatan bila data sudah lama tidak bertambah.
- Sesuaikan batas 2 jam dengan jarak pengisian SIC ditambah jeda sinkron.

Bila sinkron tetap sekali sehari: geser ke sekitar 07:45 supaya form shift 3 ikut masuk.

Setelah planning dipakai rutin, status digabung dengan rencana. Daftarnya ada di `docs/papan-planning.md`.

## 3. Perbaikan angka (disetujui, belum dikerjakan)
1. **Reject dan reproses QC terhitung ganda** bila satu batch punya beberapa entri OEE di mesin yang sama. Bagi sesuai output tiap entri.
   Lokasi: `hitung_konteks_oee` di `kpi_core.py` dan tren bulanan QC di `app.py`.
2. **Quality Rate, OEE, dan QTY Reject Kemasan di tab Filling** ikut menghitung proses lain. Hitung hanya Filling dan Press.
3. **10 Subbrand Tertinggi** mencampur Pcs dan Kg. Hitung hanya Filling dan Press.
4. **Availability**: tulis "Belum diukur", bukan 100%. OEE diberi keterangan "Performance × Quality, belum termasuk downtime".
5. **Double input SIC**: betulkan tulisan di tab Anomali menjadi "masih ikut dihitung" dan perketat aturan deteksinya (mesin dan tanggal).
   Datanya belum dikeluarkan dari perhitungan.
6. **Tanggal bawaan filter** memakai waktu WIB. Dengan sinkron harian, pertimbangkan berakhir di hari kemarin.

Sebelum diterapkan: siapkan panel perbandingan angka lama dan baru yang tersembunyi dari viewer. Report Harian memakai rumus yang sama.

## 4. Saran lain (belum disetujui)
- **Kecepatan:** hitung tren Kepatuhan sekali jalan, muat tab saat dibuka, gabungkan pengambilan riwayat batch, cek indeks database.
  Pada data uji: muat pertama ±12 detik, 7 detik di antaranya tab Kepatuhan; audit bulanan ±30 detik.
- **Tampilan:** kartu KPI terpotong, nama tab terlalu panjang, halaman terlalu panjang, format angka dan bulan belum seragam,
  belum ada halaman ringkasan. Pengguna utama: Asmen dan Manajer, lewat laptop.
- **Ketahanan:** kunci versi Streamlit, ganti `use_container_width`, tambah uji otomatis, hapus `gspread` dan `oauth2client`.

## 5. Yang membantu bila diperbaiki di form
Berdasarkan log OEE dan rumus dashboard:
- **Mesin dan nomor mesin dipilih dari daftar**, bukan diketik. Ditemukan "Pres", "Hummer", "Moxing", dan nomor yang tampak salah seperti Press 110.
- **Nomor batch divalidasi.** 34 dari 2.019 nomor batch ditulis dengan lebih dari satu cara karena O/0 dan I/1 tertukar.
- **Kg wajib diisi** untuk Mixing, TR, dan Hammer.
- **Downtime dicatat** (menit dan alasan), supaya Availability bisa dihitung.
- **Tanggal produksi dan shift** diisi menurut waktu kerja, bukan waktu mengisi form, terutama shift 3.

**Penting:** bila judul kolom, nama mesin, atau pilihan isian di form berubah, proses sinkron dan dashboard bisa ikut terdampak.
Cek pembacaan nama mesin di `kpi_core.py` dan `plan_vs_aktual.py`.

## 6. Yang ditanyakan saat dilanjutkan
1. Apa saja yang berubah di form?
2. Proses salin ke Supabase memakai apa, dan apakah jadwalnya bisa dipersering?
3. Mulai dari status mesin (A, B, atau C) atau dari perbaikan angka?
