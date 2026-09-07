import sqlite3
import tempfile
import unittest
from pathlib import Path

import dashboard


class DashboardTests(unittest.TestCase):
    def test_overdense_line_density(self):
        values = dashboard.calculate_top_meteor_values({"lasting_ms": 19032, "max_snr": 22.72})
        self.assertAlmostEqual(values["q_el_per_m"], 1.214162e17, delta=1e12)

    def test_meteor_filter_rejects_long_low_peak_artifact(self):
        row = {"lasting_ms": 15000, "peaks_count": 2, "lasting_scans": 20, "freq_shift": 50}
        self.assertFalse(dashboard.is_probable_meteor_row(row))

    def test_record_histories_use_independent_rankings(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            database_path = Path(temporary_directory) / "meteors.sqlite3"
            connection = sqlite3.connect(database_path)
            connection.row_factory = sqlite3.Row
            cursor = connection.cursor()
            cursor.execute("""
                CREATE TABLE automatic_data (
                    id INTEGER PRIMARY KEY, utc_date TEXT, utc_time TEXT, event_status TEXT,
                    lasting_ms INTEGER, peaks_count INTEGER, lasting_scans INTEGER,
                    freq_shift INTEGER, max_snr REAL
                )
            """)
            cursor.executemany("""
                INSERT INTO automatic_data VALUES (?, '2026-01-01', '00:00:00.000', 'Fall', ?, 10, 10, 50, ?)
            """, [(1, 6000, None), (2, 10000, 15.0), (3, 5000, 40.0)])
            dashboard.init_top_meteor_records(cursor)
            dashboard.rebuild_top_meteor_records(cursor)
            longest = dashboard.get_current_top_meteor(cursor, "top_meteor_records")
            strongest = dashboard.get_current_top_meteor(cursor, "strongest_echo_records")
            connection.close()

        self.assertEqual(longest["id"], 2)
        self.assertEqual(strongest["id"], 3)


if __name__ == "__main__":
    unittest.main()