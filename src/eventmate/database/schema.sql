-- EventMate veritabanı şeması (SQLite)
-- Not: SQLite'ta FOREIGN KEY kontrolü varsayılan olarak kapalıdır;
-- connection.py her bağlantıda "PRAGMA foreign_keys = ON;" çalıştırır.

-- Kullanıcılar
CREATE TABLE IF NOT EXISTS users (
    user_id INTEGER PRIMARY KEY,           -- INTEGER PRIMARY KEY: ID otomatik verilir
    name    TEXT,
    email   TEXT UNIQUE                    -- aynı e-posta ile iki kullanıcı olamaz
);

-- Etkinlikler
CREATE TABLE IF NOT EXISTS events (
    event_id     INTEGER PRIMARY KEY,
    title        TEXT NOT NULL,
    -- Kategori yalnızca bu 8 değerden biri olabilir (adlar birebir aynı olmalı)
    category     TEXT NOT NULL CHECK (category IN (
                     'Konser ve müzik etkinlikleri',
                     'Tiyatro ve sahne sanatları',
                     'Spor etkinlikleri',
                     'Eğitim ve seminerler',
                     'Teknoloji ve yazılım etkinlikleri',
                     'Atölyeler',
                     'Festival ve fuarlar',
                     'Üniversite ve kulüp etkinlikleri'
                 )),
    city         TEXT,
    venue        TEXT,
    event_date   TEXT NOT NULL,            -- biçim: 'YYYY-MM-DD HH:MM' (metin olarak sıralanabilir)
    price        REAL NOT NULL CHECK (price >= 0),
    capacity     INTEGER NOT NULL CHECK (capacity > 0),
    sold_tickets INTEGER NOT NULL DEFAULT 0,
    status       TEXT DEFAULT 'aktif' CHECK (status IN ('aktif', 'iptal', 'tamamlandi')),
    -- Satılan bilet sayısı kapasiteyi asla aşamaz (uygulamadaki kontrolün yanında ikinci güvence)
    CHECK (sold_tickets >= 0 AND sold_tickets <= capacity)
);

-- Biletler
CREATE TABLE IF NOT EXISTS tickets (
    ticket_id   INTEGER PRIMARY KEY,
    event_id    INTEGER NOT NULL,
    user_id     INTEGER NOT NULL,
    ticket_code TEXT UNIQUE,               -- her bilet kodu tekil
    created_at  TEXT DEFAULT (datetime('now', 'localtime')),  -- yerel saat (Türkiye)
    FOREIGN KEY (event_id) REFERENCES events (event_id),
    FOREIGN KEY (user_id)  REFERENCES users (user_id),
    UNIQUE (event_id, user_id)             -- bir kullanıcı aynı etkinliğe ikinci bilet alamaz
);

-- Bekleme listesi
CREATE TABLE IF NOT EXISTS waiting_list (
    waiting_id INTEGER PRIMARY KEY,
    event_id   INTEGER NOT NULL,
    user_id    INTEGER NOT NULL,
    position   INTEGER,                    -- sıra numarası (1 = ilk sırada)
    created_at TEXT DEFAULT (datetime('now', 'localtime')),
    FOREIGN KEY (event_id) REFERENCES events (event_id),
    FOREIGN KEY (user_id)  REFERENCES users (user_id),
    UNIQUE (event_id, user_id)             -- bir kullanıcı aynı listeye iki kez giremez
);
