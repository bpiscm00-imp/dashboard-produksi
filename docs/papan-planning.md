# Papan Planning

> **Kata kunci: "Papan Planning".** Catatan untuk melanjutkan pengembangan tab Planning.
> Status per 28 Desember 2026: **pengembangan lanjutan ditahan (hold)** atas permintaan pemilik dashboard.

## 1. Yang sudah jadi
| Bagian | Isi | Kode |
|---|---|---|
| Papan harian | Kartu rencana per site dan proses, warna per shift | `planning_engine.py`, `planning_ui.py` |
| Isi rencana | Tabel isian dengan PIN, salin rencana sebelumnya, cek konflik antar planner | `planning_ui.py` |
| Evaluasi | Plan vs aktual per proses dan per mesin | `plan_vs_aktual.py` |
| Tab Filling, Pre-Filling, Packing | Bagian plan vs aktual | `app.py`, `planning_ui.py` |
| Report Harian | Halaman 2 plan vs aktual, bila tanggal itu punya rencana | `report_engine.py` |
| Database | `t_production_plan` (dengan riwayat) dan `t_plan_mesin` | `sql/001_production_plan.sql` |

Saklar di Streamlit Secrets: `PLANNING_AKTIF` (tampil atau sembunyi untuk semua orang) dan `PLANNER_PIN`.

## 2. Keputusan yang berlaku
- Rencana diisi di dashboard dengan satu PIN bersama. Hammer dan Blister ikut direncanakan. Semua proses memakai 3 shift.
- Pcs dihitung dari form OEE. Kg dihitung dari bobot batch, sekali pada hari kerja terakhir batch di mesin itu.
- Timbang hanya dinilai terlaksana atau tidak.
- Hari kerja berganti pukul 06:15. Form shift 3 yang diisi sampai 07:30 masuk hari sebelumnya bila pekerjaannya dimulai sebelum 06:15.
- Di tab proses, hari tanpa rencana dan hari yang belum selesai tidak dinilai.
- Semua hitungan plan vs aktual memakai satu fungsi. Jangan membuat hitungan terpisah di tab lain.
- Satu baris = satu mesin. Batch yang sama di dua mesin = dua baris, dan targetnya dibagi.

## 3. Daftar pengembangan (urutan = usulan prioritas)
**Prioritas 1: membantu keputusan harian**
1. Status aktual di kartu papan (belum jalan, jalan, tercapai).
2. Tampilkan mesin yang masih kosong.

**Prioritas 2: mencegah salah rencana**

3. Tanda bentrok jam langsung di papan (sekarang hanya peringatan saat mengisi).
4. Cek kapasitas mesin dan jumlah orang yang tersedia.
5. Cek total target per batch dan urutan proses, misalnya Press sebelum Mixing.
6. Manpower yang memegang beberapa mesin tidak dihitung dobel.

**Prioritas 3: kenyamanan**

7. Tampilan mingguan.
8. Cetak atau unduh papan.
9. Riwayat perubahan rencana di dashboard (datanya sudah tersimpan).
10. Baris ringkasan papan (jumlah rencana dan manpower) mengikuti filter shift dan site.
11. Papan memperbarui diri otomatis, dan tampilan ponsel.

### Batasan data: sinkron sekali sehari
Data aktual masuk ke Supabase sekali sehari pukul 07:00, jadi realisasi hari berjalan hampir kosong sampai besok pagi.
Rinciannya ada di `docs/optimalisasi-dashboard.md`.

### Lanjutan: status mesin digabung dengan rencana
Dikerjakan **setelah planning dipakai rutin**, belum sekarang. Melanjutkan status mesin di tab "Monitoring Operasional & WIP"
(Aktif, Jalan hari ini, Tidak ada aktivitas hari ini) menjadi:
- Jalan sesuai rencana
- Perlu dicek
- Belum jalan
- Menunggu jadwal
- Jalan tanpa rencana
- Selesai
- Tidak dijadwalkan

Pakai pencocokan mesin yang sudah ada di `plan_vs_aktual.py` (`kunci_mesin`, `kunci_dari_plan`), jangan membuat pencocokan baru.

## 4. Keputusan yang masih terbuka
- Total Output di tab Filling: tetap dari SIC atau diganti ke OEE? Bandingkan dulu lewat panel "Cek angka Total Output" di tab Filling.
- Fitur mana yang dikerjakan lebih dulu, setelah papan dipakai beberapa hari.

## 5. Yang perlu diperiksa saat melanjutkan
- Cocokkan hasil Evaluasi dengan catatan produksi asli. Sejauh ini hitungan baru diuji dengan data contoh.
- Rencana uji coba berisi "TEST" tanggal 29/12/2026: pastikan sudah dikosongkan.
- Banyak entri Mixing bernilai 0 Kg, sehingga pencapaian Mixing bisa terbaca terlalu rendah.
- Mesin yang ada di log tetapi belum di daftar: Filling Manual 29 dan 34, Filling Parfum 99, Filling Otomatis 23, TR 12. Tambahkan lewat `t_plan_mesin` bila dipakai.
