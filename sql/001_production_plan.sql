-- Planning produksi harian (tahap 1).
-- Jalankan sekali di Supabase > SQL Editor. Aman dijalankan ulang; tidak menyentuh tabel yang sudah ada.

BEGIN;

CREATE TABLE IF NOT EXISTS public.t_production_plan (
    id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tanggal_produksi date        NOT NULL,
    proses           text        NOT NULL CHECK (proses IN ('Timbang','Hammer','TR','Mixing','Press','Filling','Blister','Packing')),
    shift            smallint    NOT NULL CHECK (shift BETWEEN 1 AND 3),
    site             text        NOT NULL CHECK (site IN ('BB10','BB11','BB12','BA21')),
    mesin            text        NOT NULL CHECK (mesin <> ''),
    produk           text        NOT NULL CHECK (produk <> ''),
    no_batch         text        NOT NULL DEFAULT '',      -- untuk Timbang: nomor timbang
    target           numeric     CHECK (target >= 0),
    uom              text        NOT NULL CHECK (uom IN ('Kg','Pcs')),
    manpower         integer     CHECK (manpower >= 0),
    jam_mulai        time,
    jam_selesai      time,
    catatan          text        NOT NULL DEFAULT '',
    pic              text        NOT NULL CHECK (pic <> ''),
    dibuat_pada      timestamptz NOT NULL DEFAULT now(),
    diganti_pada     timestamptz,                          -- terisi = versi lama (riwayat), bukan rencana aktif
    CHECK (proses = 'Timbang' OR target > 0)
);

CREATE INDEX IF NOT EXISTS idx_production_plan_aktif
    ON public.t_production_plan (tanggal_produksi, proses, shift) WHERE diganti_pada IS NULL;

-- Daftar mesin untuk dropdown. Tambah mesin: INSERT baris baru. Mesin tidak dipakai: ubah aktif menjadi false.
CREATE TABLE IF NOT EXISTS public.t_plan_mesin (
    proses text    NOT NULL,
    mesin  text    NOT NULL,
    urutan integer NOT NULL DEFAULT 100,
    aktif  boolean NOT NULL DEFAULT true,
    PRIMARY KEY (proses, mesin)
);

INSERT INTO public.t_plan_mesin (proses, mesin, urutan) VALUES
    ('Hammer', 'Hammer - 123', 1),
    ('Hammer', 'Hammer - 134', 2),
    ('TR', 'TR - 8', 1),
    ('TR', 'TR - 9', 2),
    ('TR', 'TR - 10', 3),
    ('Mixing', 'Mixing 500 kg - 25', 1),
    ('Mixing', 'Mixing 500 kg - 28', 2),
    ('Mixing', 'Mixing 500 kg - 107', 3),
    ('Mixing', 'Mixing 500 kg - 109', 4),
    ('Mixing', 'Mixing 200 kg - 34', 5),
    ('Mixing', 'Mixing 200 kg - 80', 6),
    ('Mixing', 'Mixing 200 kg - 105', 7),
    ('Mixing', 'Mixing 80 kg - 6', 8),
    ('Mixing', 'Mixing 80 kg - 7', 9),
    ('Mixing', 'Mixing Serbuk - 11', 10),
    ('Mixing', 'Mixing Serbuk - 12', 11),
    ('Press', 'Press - 1', 1),
    ('Press', 'Press - 2', 2),
    ('Press', 'Press - 3', 3),
    ('Press', 'Press - 4', 4),
    ('Press', 'Press - 5', 5),
    ('Press', 'Press - 6', 6),
    ('Press', 'Press - 8', 7),
    ('Press', 'Press - 9', 8),
    ('Press', 'Press - 10', 9),
    ('Filling', 'Filling Otomatis - 1', 1),
    ('Filling', 'Filling Otomatis - 2', 2),
    ('Filling', 'Filling Otomatis - 3', 3),
    ('Filling', 'Filling Otomatis - 4', 4),
    ('Filling', 'Filling Otomatis - 5', 5),
    ('Filling', 'Filling Otomatis - 17', 6),
    ('Filling', 'Filling Otomatis - 18', 7),
    ('Filling', 'Filling Otomatis - 19', 8),
    ('Filling', 'Filling Manual - 30', 9),
    ('Filling', 'Filling Manual - 31', 10),
    ('Filling', 'Filling Manual - 32', 11),
    ('Filling', 'Filling Manual - 47', 12),
    ('Filling', 'Filling Manual - 48', 13),
    ('Filling', 'Filling Otomatis Body Lotion - 24', 14),
    ('Filling', 'Filling Otomatis Body Lotion - 31', 15),
    ('Filling', 'Filling Otomatis Body Lotion - 32', 16),
    ('Filling', 'Filling Otomatis Lipstick - 36', 17),
    ('Filling', 'Filling Otomatis Lipstick - 94', 18),
    ('Filling', 'Filling Otomatis Parfum - 97', 19),
    ('Filling', 'Filling Otomatis Parfum - 98', 20),
    ('Filling', 'Filling Otomatis Parfum - 100', 21),
    ('Filling', 'Filling Otomatis Sachet - 35', 22),
    ('Filling', 'Filling Otomatis Sachet - 89', 23),
    ('Filling', 'Filling Otomatis Sachet - 90', 24),
    ('Filling', 'Filling Otomatis Sachet - 91', 25),
    ('Filling', 'Filling Otomatis Serum - 20', 26),
    ('Filling', 'Filling Otomatis Serum - 21', 27),
    ('Filling', 'Filling Otomatis Serum - 22', 28),
    ('Filling', 'Filling Otomatis Tube - 33', 29),
    ('Filling', 'Filling Otomatis Tube - 75', 30),
    ('Filling', 'Filling Otomatis Tube - 95', 31),
    ('Blister', 'Blister - 131', 1),
    ('Packing', 'Packing Line - 1', 1),
    ('Packing', 'Packing Line - 2', 2),
    ('Packing', 'Packing Line - 3', 3),
    ('Packing', 'Packing Line - 4', 4),
    ('Packing', 'Packing Line - 5', 5),
    ('Packing', 'Packing Line - 6', 6),
    ('Packing', 'Packing Line - 7', 7),
    ('Packing', 'Packing Line - 8', 8),
    ('Packing', 'Packing Line - 9', 9),
    ('Packing', 'Packing Line - 10', 10)
ON CONFLICT (proses, mesin) DO NOTHING;

-- Tutup akses lewat API publik Supabase. Dashboard memakai koneksi Postgres langsung (pemilik tabel), jadi tetap bisa baca/tulis.
ALTER TABLE public.t_production_plan ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.t_plan_mesin ENABLE ROW LEVEL SECURITY;

COMMIT;
