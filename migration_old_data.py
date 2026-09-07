import sqlite3
import os
import time
import argparse

BATCH_SIZE = 50_000


def create_cleaned_db(old_db, new_db, overwrite=False):
    if not os.path.exists(old_db):
        print(f"Chyba: Súbor {old_db} neexistuje!")
        return

    if os.path.exists(new_db):
        if not overwrite:
            print(f"Chyba: Výstupný súbor {new_db} už existuje. Použi --overwrite.")
            return
        os.remove(new_db)

    print("Vytváram novú očistenú databázu (iba 'Fall')...")

    conn_old = sqlite3.connect(old_db)
    cur_old = conn_old.cursor()

    conn_new = sqlite3.connect(new_db)
    cur_new = conn_new.cursor()

    cur_new.execute("""
    CREATE TABLE IF NOT EXISTS automatic_data (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        event_status CHAR(5) NOT NULL,
        utc_date DATE NOT NULL,
        utc_time TIME NOT NULL,
        lasting_ms INTEGER NOT NULL,
        peaks_count INTEGER NOT NULL DEFAULT 0,
        lasting_scans INTEGER NOT NULL DEFAULT 0,
        freq_shift INTEGER NOT NULL DEFAULT 0,
        S REAL DEFAULT 0.0,
        N REAL DEFAULT 0.0,
        diff REAL DEFAULT 0.0,
        top_peak_hz INTEGER DEFAULT 0,
        LOS_speed REAL DEFAULT 0.0
    );
    """)

    # Filtrujeme iba 'Fall'
    cur_old.execute("SELECT COUNT(*) FROM automatic_data WHERE event_status = 'Fall'")
    total_rows = cur_old.fetchone()[0]
    print(f"Celkovo 'Fall' záznamov na prenos: {total_rows}")

    start_time = time.time()
    offset = 0

    select_sql = """
    SELECT event_status, utc_date, utc_time, lasting_ms, 
           peaks_count, lasting_scans, freq_shift, S, N, diff, top_peak_hz, LOS_speed
    FROM automatic_data
    WHERE event_status = 'Fall'
    ORDER BY utc_date ASC, utc_time ASC
    LIMIT ? OFFSET ?
    """

    insert_sql = """
    INSERT INTO automatic_data (
        event_status, utc_date, utc_time, lasting_ms, 
        peaks_count, lasting_scans, freq_shift, S, N, diff, top_peak_hz, LOS_speed
    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """

    while True:
        cur_old.execute(select_sql, (BATCH_SIZE, offset))
        rows = cur_old.fetchall()
        if not rows:
            break

        cur_new.executemany(insert_sql, rows)
        conn_new.commit()

        offset += len(rows)
        pct = (offset / total_rows) * 100 if total_rows > 0 else 100
        print(f"Spracované: {offset}/{total_rows} ({pct:.1f}%)")

    print("Vytváram indexy...")
    cur_new.execute("CREATE INDEX IF NOT EXISTS idx_status_date ON automatic_data (event_status, utc_date);")
    cur_new.execute("CREATE INDEX IF NOT EXISTS idx_id_desc ON automatic_data (id DESC);")
    conn_new.commit()

    conn_old.close()
    conn_new.close()

    elapsed = time.time() - start_time
    new_size_mb = os.path.getsize(new_db) / (1024 * 1024)
    print(f"\nHotovo za {elapsed:.2f} s!")
    print(f"Nová veľkosť databázy: {new_size_mb:.2f} MB")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Create a cleaned Fall-only meteor database.")
    parser.add_argument("old_db", help="source SQLite database")
    parser.add_argument("new_db", help="destination SQLite database")
    parser.add_argument("--overwrite", action="store_true", help="replace an existing destination database")
    arguments = parser.parse_args()
    create_cleaned_db(arguments.old_db, arguments.new_db, arguments.overwrite)