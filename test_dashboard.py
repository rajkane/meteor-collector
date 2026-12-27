"""Unit tests for the Meteor Radar Hlohovec dashboard.

Run from the project directory (where dashboard.py is located):
    python -m unittest -v test_dashboard

The tests use temporary SQLite databases and do not modify the station database.
"""

import datetime
import math
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import dashboard


class DashboardTests(unittest.TestCase):
    """Regression tests for dashboard calculations, filtering and record history."""

    @staticmethod
    def _create_automatic_data_table(connection):
        """Create the current automatic_data columns used by dashboard rebuilds."""
        connection.execute(
            """CREATE TABLE automatic_data (
                id INTEGER PRIMARY KEY,
                utc_date TEXT NOT NULL,
                utc_time TEXT NOT NULL,
                event_status TEXT,
                lasting_ms INTEGER,
                peaks_count INTEGER,
                lasting_scans INTEGER,
                freq_shift INTEGER,
                freq_shift_hz REAL,
                max_snr REAL
            )"""
        )

    @staticmethod
    def _insert_event(connection, event_id, lasting_ms, max_snr,
                      peaks_count=10, lasting_scans=10,
                      event_status="Fall", freq_shift=50,
                      freq_shift_hz=50.0):
        connection.execute(
            """INSERT INTO automatic_data (
                id, utc_date, utc_time, event_status, lasting_ms,
                peaks_count, lasting_scans, freq_shift, freq_shift_hz, max_snr
            ) VALUES (?, '2026-01-01', '00:00:00.000', ?, ?, ?, ?, ?, ?, ?)""",
            (event_id, event_status, lasting_ms, peaks_count, lasting_scans,
             freq_shift, freq_shift_hz, max_snr),
        )

    def test_overdense_line_density(self):
        """The physical line-density estimate remains tied to the current model."""
        values = dashboard.calculate_top_meteor_values(
            {"lasting_ms": 19032, "max_snr": 22.72}
        )
        self.assertAlmostEqual(values["q_el_per_m"], 1.214162e17, delta=1e12)

    def test_meteor_filter_rejects_long_low_peak_artifact(self):
        row = {
            "lasting_ms": 15000,
            "peaks_count": 2,
            "lasting_scans": 20,
            "freq_shift": 50,
        }
        self.assertFalse(dashboard.is_probable_meteor_row(row))

    def test_meteor_filter_accepts_long_event_at_configured_peak_ratio(self):
        # The current configured threshold is 0.20; the comparison rejects only
        # ratios strictly below it.
        row = {
            "lasting_ms": 15000,
            "peaks_count": 4,
            "lasting_scans": 20,
            "freq_shift": 50,
        }
        self.assertTrue(dashboard.is_probable_meteor_row(row))

    def test_meteor_filter_rejects_non_positive_and_maximum_capture_duration(self):
        for duration in (0, -1, dashboard.MAX_CAPTURE_MS):
            with self.subTest(duration=duration):
                row = {
                    "lasting_ms": duration,
                    "peaks_count": 10,
                    "lasting_scans": 10,
                }
                self.assertFalse(dashboard.is_probable_meteor_row(row))

    def test_meteor_filter_rejects_unparseable_numeric_values(self):
        # Values that cannot be converted to integers are rejected by the
        # current filter implementation.
        for row in (
            {"lasting_ms": "not-a-number", "peaks_count": 2, "lasting_scans": 10},
            {"lasting_ms": 1000, "peaks_count": "not-a-number", "lasting_scans": 10},
            {"lasting_ms": 1000, "peaks_count": 2, "lasting_scans": "not-a-number"},
        ):
            with self.subTest(row=row):
                self.assertFalse(dashboard.is_probable_meteor_row(row))

    def test_meteor_filter_allows_short_event_without_peak_count(self):
        # Missing/NULL peak counts are treated as zero. The current filter
        # requires a positive peak count only for events >= 10 seconds.
        row = {"lasting_ms": 1000, "peaks_count": None, "lasting_scans": 10}
        self.assertTrue(dashboard.is_probable_meteor_row(row))

    def test_solar_longitude_fallback_is_normalized_and_deterministic(self):
        dates = (
            datetime.datetime(2026, 1, 1, 12),
            datetime.datetime(2026, 3, 20, 12),
            datetime.datetime(2026, 6, 21, 12),
            datetime.datetime(2026, 9, 22, 12),
            datetime.datetime(2026, 12, 21, 12),
        )
        for date in dates:
            with self.subTest(date=date):
                first = dashboard._approximate_solar_longitude(date)
                second = dashboard._approximate_solar_longitude(date)
                self.assertTrue(math.isfinite(first))
                self.assertGreaterEqual(first, 0.0)
                self.assertLess(first, 360.0)
                self.assertEqual(first, second)

    def test_solar_longitude_uses_fallback_when_astropy_conversion_fails(self):
        date = datetime.datetime(2026, 3, 20, 12)
        expected = dashboard._approximate_solar_longitude(date)
        previous_warning_state = dashboard._solar_longitude_fallback_warned
        try:
            dashboard._solar_longitude_fallback_warned = False
            with mock.patch.object(dashboard, "Time", side_effect=RuntimeError("test failure")):
                actual = dashboard._solar_longitude(date)
            self.assertAlmostEqual(actual, expected, places=10)
        finally:
            dashboard._solar_longitude_fallback_warned = previous_warning_state

    def test_record_histories_use_independent_rankings(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            database_path = Path(temporary_directory) / "meteors.sqlite3"
            connection = sqlite3.connect(database_path)
            connection.row_factory = sqlite3.Row
            try:
                self._create_automatic_data_table(connection)
                self._insert_event(connection, 1, 6000, None)
                self._insert_event(connection, 2, 10000, 15.0)
                self._insert_event(connection, 3, 5000, 40.0)

                cursor = connection.cursor()
                dashboard.init_top_meteor_records(cursor)
                dashboard.rebuild_top_meteor_records(cursor)

                longest = dashboard.get_current_top_meteor(
                    cursor, "top_meteor_records"
                )
                strongest = dashboard.get_current_top_meteor(
                    cursor, "strongest_echo_records"
                )

                self.assertEqual(longest["id"], 2)
                self.assertEqual(strongest["id"], 3)
            finally:
                connection.close()

    def test_rebuild_excludes_blocked_events(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            database_path = Path(temporary_directory) / "meteors.sqlite3"
            connection = sqlite3.connect(database_path)
            connection.row_factory = sqlite3.Row
            try:
                self._create_automatic_data_table(connection)
                self._insert_event(connection, 10, 8000, 25.0)
                self._insert_event(connection, 11, 7000, 20.0)

                cursor = connection.cursor()
                dashboard.init_top_meteor_records(cursor)
                cursor.execute(
                    """INSERT INTO blocked_events (source_event_id, reason, blocked_at)
                       VALUES (?, ?, ?)""",
                    (10, "Unit-test blocked event", "2026-01-01T00:00:00+00:00"),
                )
                dashboard.rebuild_top_meteor_records(cursor)

                longest = dashboard.get_current_top_meteor(
                    cursor, "top_meteor_records"
                )
                strongest = dashboard.get_current_top_meteor(
                    cursor, "strongest_echo_records"
                )
                self.assertEqual(longest["id"], 11)
                self.assertEqual(strongest["id"], 11)
            finally:
                connection.close()

    def test_database_migration_adds_current_collector_columns(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            database_path = Path(temporary_directory) / "migration.sqlite3"
            connection = sqlite3.connect(database_path)
            try:
                connection.execute(
                    """CREATE TABLE automatic_data (
                        id INTEGER PRIMARY KEY,
                        utc_date TEXT,
                        utc_time TEXT,
                        event_status TEXT,
                        lasting_ms INTEGER
                    )"""
                )
                cursor = connection.cursor()
                dashboard.migrate_database(cursor)
                columns = {
                    row[1]
                    for row in cursor.execute("PRAGMA table_info(automatic_data)")
                }
                for required_column in (
                    "freq_shift",
                    "lasting_scans",
                    "peaks_count",
                    "max_snr",
                    "freq_shift_hz",
                    "LOS_speed",
                    "radial_wind_ms",
                ):
                    with self.subTest(column=required_column):
                        self.assertIn(required_column, columns)
            finally:
                connection.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
