#!/usr/bin/env python3
"""GRAVES meteor echo collector using continuous RTL-SDR IQ capture.

The RTL-SDR does not attach UTC timestamps to individual samples. The collector
therefore timestamps each synchronous I/Q output block on arrival, groups an
integer number of blocks into an FFT window, and maps the monotonic host clock
to Raspberry Pi UTC. Completed events are persisted by a separate SQLite writer
thread so database I/O does not block the DSP loop. Absolute UTC accuracy still
depends on system-clock synchronisation and USB/host capture latency.
"""

from __future__ import annotations

import datetime as dt
import queue
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import time
import threading
from typing import Callable, Optional

import numpy as np

from station_config import load_station_config

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATION_CONFIG = load_station_config(os.path.join(BASE_DIR, "station.toml"))
STATION = STATION_CONFIG["station"]
ANTENNA = STATION_CONFIG["antenna"]
RECEIVER = STATION_CONFIG["receiver"]
RADAR = STATION_CONFIG["radar"]
ACQUISITION = STATION_CONFIG["acquisition"]
DETECTOR = STATION_CONFIG["detector"]
TIME_CONFIG = STATION_CONFIG["time"]
DATABASE_CONFIG = STATION_CONFIG["database"]

DB_PATH = os.path.join(BASE_DIR, DATABASE_CONFIG["filename"])

# Station and acquisition settings are loaded from station.toml.
TUNER_GAIN_DB = float(RECEIVER["tuner_gain_db"])
FREQ_PPM_ERROR = float(RECEIVER["frequency_correction_ppm"])
TARGET_FREQ_HZ = int(RADAR["frequency_hz"])
CENTER_FREQ_HZ = int(ACQUISITION["center_frequency_hz"])
SAMPLE_RATE_HZ = int(ACQUISITION["sample_rate_hz"])
RTL_BLOCK_BYTES = int(ACQUISITION["rtl_block_bytes"])
CAPTURE_QUEUE_BLOCKS = int(ACQUISITION["capture_queue_blocks"])
FFT_SIZE = int(ACQUISITION["fft_size"])
FFT_HOP_SAMPLES = int(ACQUISITION["fft_hop_samples"])
BIN_WIDTH_HZ = SAMPLE_RATE_HZ / FFT_SIZE

WINDOW_BW_HZ = int(DETECTOR["window_bandwidth_hz"])
GUARD_BAND_HZ = int(DETECTOR["guard_bandwidth_hz"])
THRESHOLD_DB = float(DETECTOR["threshold_db"])
CONTINUE_THRESHOLD_DB = float(DETECTOR["continue_threshold_db"])
END_AFTER_BELOW_FRAMES = int(DETECTOR["end_after_below_frames"])
MIN_DURATION_MS = int(DETECTOR["minimum_duration_ms"])
MAX_DURATION_MS = int(DETECTOR["maximum_duration_ms"])
NTP_MONITOR_INTERVAL_SECONDS = float(TIME_CONFIG["ntp_monitor_interval_seconds"])

FRAME_DURATION_NS = round(FFT_SIZE / SAMPLE_RATE_HZ * 1_000_000_000)
if FFT_SIZE % (RTL_BLOCK_BYTES // 2) != 0:
    raise RuntimeError("FFT_SIZE must be an integer multiple of RTL I/Q transfer blocks.")


def init_db() -> None:
    """Create new tables/columns without changing or deleting historical rows."""
    conn = sqlite3.connect(DB_PATH, timeout=30)
    try:
        cur = conn.cursor()
        cur.execute("PRAGMA journal_mode = WAL")
        cur.execute("PRAGMA synchronous = NORMAL")
        cur.execute("PRAGMA busy_timeout = 5000")
        cur.execute(
            """CREATE TABLE IF NOT EXISTS automatic_data (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                utc_date TEXT NOT NULL,
                utc_time TEXT NOT NULL,
                event_status TEXT,
                lasting_ms INTEGER NOT NULL,
                peaks_count INTEGER NOT NULL DEFAULT 0,
                lasting_scans INTEGER NOT NULL DEFAULT 0,
                freq_shift INTEGER NOT NULL DEFAULT 0,
                max_snr REAL,
                LOS_speed REAL,
                radial_wind_ms REAL,
                freq_shift_hz REAL,
                utc_start_ns INTEGER,
                utc_end_ns INTEGER,
                fft_window_ms REAL,
                timestamp_source TEXT,
                time_sync_status TEXT,
                time_sync_reference TEXT,
                time_sync_service TEXT,
                ntp_offset_ns INTEGER,
                ntp_root_distance_ns INTEGER,
                ntp_delay_ns INTEGER,
                ntp_jitter_ns INTEGER,
                ntp_server TEXT
            )"""
        )
        existing = {row[1] for row in cur.execute("PRAGMA table_info(automatic_data)")}
        additions = {
            "lasting_scans": "INTEGER NOT NULL DEFAULT 0",
            "freq_shift": "INTEGER NOT NULL DEFAULT 0",
            "max_snr": "REAL",
            "LOS_speed": "REAL",
            "radial_wind_ms": "REAL",
            "freq_shift_hz": "REAL",
            "utc_start_ns": "INTEGER",
            "utc_end_ns": "INTEGER",
            "fft_window_ms": "REAL",
            "timestamp_source": "TEXT",
            "time_sync_status": "TEXT",
            "time_sync_reference": "TEXT",
            "time_sync_service": "TEXT",
            "ntp_offset_ns": "INTEGER",
            "ntp_root_distance_ns": "INTEGER",
            "ntp_delay_ns": "INTEGER",
            "ntp_jitter_ns": "INTEGER",
            "ntp_server": "TEXT",
        }
        for name, column_type in additions.items():
            if name not in existing:
                cur.execute(f"ALTER TABLE automatic_data ADD COLUMN {name} {column_type}")

        cur.execute(
            """CREATE TABLE IF NOT EXISTS event_scans (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_id INTEGER NOT NULL,
                scan_index INTEGER NOT NULL,
                sample_start_index INTEGER NOT NULL,
                sample_end_index INTEGER NOT NULL,
                utc_timestamp_ns INTEGER NOT NULL,
                freq_shift_hz REAL NOT NULL,
                snr_db REAL NOT NULL,
                noise_floor_db REAL NOT NULL,
                peak_power_db REAL NOT NULL,
                peaks_count INTEGER NOT NULL DEFAULT 0,
                sample_rate_hz INTEGER NOT NULL,
                fft_size INTEGER NOT NULL,
                UNIQUE(event_id, scan_index),
                FOREIGN KEY(event_id) REFERENCES automatic_data(id)
            )"""
        )
        cur.execute("CREATE INDEX IF NOT EXISTS idx_event_scans_event ON event_scans(event_id, scan_index)")
        conn.commit()
    finally:
        conn.close()


def open_database_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA synchronous = NORMAL")
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def count_spectral_peaks(spectrum_db: np.ndarray, threshold_snr: float, noise_floor_db: float) -> int:
    """Count local spectral maxima above the scan's noise-floor threshold."""
    if spectrum_db.size < 3:
        return 0
    left = spectrum_db[:-2]
    mid = spectrum_db[1:-1]
    right = spectrum_db[2:]
    return int(np.count_nonzero((mid > left) & (mid > right) & ((mid - noise_floor_db) >= threshold_snr)))


def read_exact(stream, byte_count: int) -> Optional[bytes]:
    """Read exactly byte_count bytes, returning None on a clean end of stream."""
    chunks = bytearray()
    while len(chunks) < byte_count:
        part = stream.read(byte_count - len(chunks))
        if not part:
            if not chunks:
                return None
            raise EOFError(
                f"RTL-SDR stream ended mid-block ({len(chunks)}/{byte_count} bytes)."
            )
        chunks.extend(part)
    return bytes(chunks)


def capture_iq_blocks(stream, output_queue, finished, stop_event, errors) -> None:
    """Read and timestamp each fixed-size synchronous RTL-SDR output block.

    This independent reader thread timestamps blocks before FFT processing, so
    Python DSP work in the main thread does not become the timestamp source.
    """
    try:
        while not stop_event.is_set():
            block = read_exact(stream, RTL_BLOCK_BYTES)
            if block is None:
                break

            # Bracket monotonic time with realtime reads to estimate the UTC
            # offset with minimal sampling skew.
            utc_before_ns = time.time_ns()
            block_arrival_mono_ns = time.monotonic_ns()
            utc_after_ns = time.time_ns()
            utc_offset_ns = ((utc_before_ns + utc_after_ns) // 2) - block_arrival_mono_ns

            try:
                output_queue.put_nowait((block, block_arrival_mono_ns, utc_offset_ns))
            except queue.Full:
                errors.append(
                    "I/Q capture queue overflowed; processing could not keep up with the receiver."
                )
                stop_event.set()
                break
    except (OSError, EOFError) as exc:
        if not stop_event.is_set():
            errors.append(str(exc))
    finally:
        finished.set()


def utc_parts_from_ns(timestamp_ns: int) -> tuple[str, str]:
    seconds, nanoseconds = divmod(int(timestamp_ns), 1_000_000_000)
    stamp = dt.datetime.fromtimestamp(seconds, tz=dt.timezone.utc)
    milliseconds = nanoseconds // 1_000_000
    return stamp.strftime("%Y-%m-%d"), stamp.strftime("%H:%M:%S") + f".{milliseconds:03d}"


def spectrum_from_iq(raw_iq: bytes, window: np.ndarray, offsets_hz: np.ndarray):
    """Return dB spectrum and derived peak measurements for one 51.2 ms IQ frame."""
    raw = np.frombuffer(raw_iq, dtype=np.uint8)
    if raw.size != FFT_SIZE * 2:
        raise ValueError(f"Unexpected IQ byte count: {raw.size}; expected {FFT_SIZE * 2}.")

    i_data = raw[0::2].astype(np.float32) - 127.5
    q_data = raw[1::2].astype(np.float32) - 127.5
    iq = (i_data + 1j * q_data).astype(np.complex64)
    fft_values = np.fft.fftshift(np.fft.fft(iq * window))
    power_db = 10.0 * np.log10((np.abs(fft_values) ** 2) + 1e-20)

    relative_to_target = offsets_hz - (TARGET_FREQ_HZ - CENTER_FREQ_HZ)
    noise_mask = (np.abs(relative_to_target) > WINDOW_BW_HZ / 2) & (np.abs(relative_to_target) <= GUARD_BAND_HZ)
    target_mask = np.abs(relative_to_target) <= WINDOW_BW_HZ / 2
    if not np.any(noise_mask) or not np.any(target_mask):
        raise RuntimeError("FFT does not cover the configured target and noise bands.")

    noise_floor_db = float(np.median(power_db[noise_mask]))
    target_indexes = np.flatnonzero(target_mask)
    target_power = power_db[target_indexes]
    local_index = int(np.argmax(target_power))
    peak_index = int(target_indexes[local_index])
    peak_power_db = float(power_db[peak_index])
    snr_db = peak_power_db - noise_floor_db

    # Parabolic interpolation around the FFT maximum gives a sub-bin estimate.
    fractional_bin = 0.0
    if 0 < peak_index < FFT_SIZE - 1:
        y0, y1, y2 = (float(power_db[peak_index - 1]), peak_power_db, float(power_db[peak_index + 1]))
        denominator = y0 - 2.0 * y1 + y2
        if abs(denominator) > 1e-12:
            fractional_bin = max(-0.5, min(0.5, 0.5 * (y0 - y2) / denominator))

    peak_frequency_hz = CENTER_FREQ_HZ + float(offsets_hz[peak_index]) + fractional_bin * BIN_WIDTH_HZ
    freq_shift_hz = peak_frequency_hz - TARGET_FREQ_HZ
    peak_count = count_spectral_peaks(power_db[target_indexes], THRESHOLD_DB, noise_floor_db)
    return {
        "snr_db": float(snr_db),
        "noise_floor_db": noise_floor_db,
        "peak_power_db": peak_power_db,
        "freq_shift_hz": float(freq_shift_hz),
        "peaks_count": peak_count,
    }


class MeteorEvent:
    def __init__(self, timestamp_ns: int, scan_index: int, metrics: dict, time_sync_info: dict):
        self.start_ns = timestamp_ns
        self.last_ns = timestamp_ns
        self.start_scan_index = scan_index
        self.last_scan_index = scan_index
        self.max_snr = float(metrics["snr_db"])
        self.time_sync_info = dict(time_sync_info)
        self.dominant_freq_shift_hz = float(metrics["freq_shift_hz"])
        self.total_peaks = 0
        self.scan_rows = []
        self.add_scan(timestamp_ns, scan_index, metrics)

    def add_scan(self, timestamp_ns: int, scan_index: int, metrics: dict):
        self.last_ns = timestamp_ns
        self.last_scan_index = scan_index
        self.total_peaks += int(metrics["peaks_count"])
        if float(metrics["snr_db"]) > self.max_snr:
            self.max_snr = float(metrics["snr_db"])
            self.dominant_freq_shift_hz = float(metrics["freq_shift_hz"])
        self.scan_rows.append((
            int(scan_index),
            int(scan_index * FFT_HOP_SAMPLES),
            int(scan_index * FFT_HOP_SAMPLES + FFT_SIZE),
            int(timestamp_ns),
            float(metrics["freq_shift_hz"]),
            float(metrics["snr_db"]),
            float(metrics["noise_floor_db"]),
            float(metrics["peak_power_db"]),
            int(metrics["peaks_count"]),
        ))

    @property
    def duration_ms(self) -> int:
        duration_ns = max(0, self.last_ns - self.start_ns) + FRAME_DURATION_NS
        return int(round(duration_ns / 1_000_000))


def update_event_state(
    event_sink: Callable[[MeteorEvent], None],
    active_event: Optional[MeteorEvent],
    below_continue_frames: int,
    timestamp_ns: int,
    scan_index: int,
    metrics: dict,
    time_sync_info: dict,
) -> tuple[Optional[MeteorEvent], int]:
    """Apply start/continue/end hysteresis and the configured maximum event duration.

    An event starts at threshold_db. Once active, scans at or above
    continue_threshold_db are retained. Lower scans are tolerated for the
    configured number of consecutive frames and are not added to event_scans.
    Long continuous echoes are split at the maximum duration; the current
    qualifying scan starts the next segment so no continuation data is lost.
    """
    snr_db = float(metrics["snr_db"])

    if active_event is None:
        if snr_db >= THRESHOLD_DB:
            return MeteorEvent(timestamp_ns, scan_index, metrics, time_sync_info), 0
        return None, 0

    if snr_db < CONTINUE_THRESHOLD_DB:
        below_continue_frames += 1
        if below_continue_frames >= END_AFTER_BELOW_FRAMES:
            event_sink(active_event)
            return None, 0
        return active_event, below_continue_frames

    # A recovered scan continues the event and clears any pending weak-frame gap.
    below_continue_frames = 0
    projected_duration_ns = max(0, timestamp_ns - active_event.start_ns) + FRAME_DURATION_NS
    projected_duration_ms = int(round(projected_duration_ns / 1_000_000))

    if projected_duration_ms > MAX_DURATION_MS:
        event_sink(active_event)
        # This is a continuation segment, so the lower continuation threshold
        # is sufficient to begin it after a maximum-duration rollover.
        active_event = MeteorEvent(timestamp_ns, scan_index, metrics, time_sync_info)
    else:
        active_event.add_scan(timestamp_ns, scan_index, metrics)

    return active_event, 0


def persist_event(conn: sqlite3.Connection, event: MeteorEvent) -> bool:
    """Persist one completed event and its per-scan measurements atomically."""
    if event.duration_ms < MIN_DURATION_MS:
        return False

    # The event time is the estimated start edge of its first 51.2 ms FFT window.
    start_ns = event.start_ns - FRAME_DURATION_NS // 2
    end_ns = event.last_ns + FRAME_DURATION_NS // 2
    date_str, time_str = utc_parts_from_ns(start_ns)
    freq_shift_integer = int(round(event.dominant_freq_shift_hz))
    cur = conn.cursor()
    cur.execute(
        """INSERT INTO automatic_data
           (utc_date, utc_time, event_status, lasting_ms, peaks_count, lasting_scans,
            freq_shift, max_snr, LOS_speed, radial_wind_ms, freq_shift_hz,
            utc_start_ns, utc_end_ns, fft_window_ms, timestamp_source,
            time_sync_status, time_sync_reference, time_sync_service,
            ntp_offset_ns, ntp_root_distance_ns, ntp_delay_ns, ntp_jitter_ns, ntp_server)
           VALUES (?, ?, 'Fall', ?, ?, ?, ?, ?, NULL, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            date_str, time_str, event.duration_ms, event.total_peaks,
            len(event.scan_rows), freq_shift_integer, round(event.max_snr, 2),
            event.dominant_freq_shift_hz, int(start_ns), int(end_ns),
            FRAME_DURATION_NS / 1_000_000.0,
            "rtl_sdr_sync_block_arrival_host_utc_estimate",
            event.time_sync_info.get("status"),
            event.time_sync_info.get("reference"),
            event.time_sync_info.get("service"),
            event.time_sync_info.get("offset_ns"),
            event.time_sync_info.get("root_distance_ns"),
            event.time_sync_info.get("delay_ns"),
            event.time_sync_info.get("jitter_ns"),
            event.time_sync_info.get("server"),
        ),
    )
    event_id = int(cur.lastrowid)
    cur.executemany(
        """INSERT INTO event_scans
           (event_id, scan_index, sample_start_index, sample_end_index, utc_timestamp_ns,
            freq_shift_hz, snr_db, noise_floor_db, peak_power_db, peaks_count,
            sample_rate_hz, fft_size)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        [
            (event_id, *scan, SAMPLE_RATE_HZ, FFT_SIZE)
            for scan in event.scan_rows
        ],
    )
    conn.commit()
    print(
        f"[DB STORED] ID={event_id} {date_str} {time_str} UTC | "
        f"duration={event.duration_ms} ms | scans={len(event.scan_rows)} | "
        f"SNR={event.max_snr:.2f} dB | Doppler={event.dominant_freq_shift_hz:+.2f} Hz | "
        f"peaks={event.total_peaks} | "
        f"time_sync={event.time_sync_info.get('status')} "
        f"({event.time_sync_info.get('reference') or 'no-ref'})",
        flush=True,
    )
    return True


class DatabaseWriter:
    """Persist completed events on a dedicated thread with its own SQLite connection.

    The DSP thread only enqueues completed events. The bounded queue prevents
    unbounded memory growth; a full queue is treated as a fatal acquisition
    error rather than silently dropping a meteor event.
    """

    _STOP = object()

    def __init__(self, queue_size: int = 128):
        if queue_size < 1:
            raise ValueError("Database writer queue_size must be at least 1.")
        self._queue = queue.Queue(maxsize=queue_size)
        self._ready = threading.Event()
        self._thread = threading.Thread(
            target=self._run,
            name="sqlite-event-writer",
            daemon=True,
        )
        self._lock = threading.Lock()
        self._startup_error: Optional[str] = None
        self._event_error: Optional[str] = None
        self._started = False

    def start(self) -> None:
        self._thread.start()
        self._ready.wait()
        if self._startup_error:
            self._thread.join()
            raise RuntimeError(f"Database writer could not start: {self._startup_error}")
        self._started = True
        print("[DB WRITER] Dedicated SQLite writer thread started.", flush=True)

    def submit(self, event: MeteorEvent) -> None:
        """Queue an event without waiting for SQLite I/O on the DSP thread."""
        self.raise_if_failed()
        if not self._started or not self._thread.is_alive():
            raise RuntimeError("Database writer is not running.")
        try:
            self._queue.put_nowait((event, time.monotonic()))
        except queue.Full as exc:
            raise RuntimeError(
                "Database writer queue is full; refusing to discard a completed event."
            ) from exc

    def raise_if_failed(self) -> None:
        with self._lock:
            error = self._event_error or self._startup_error
        if error:
            raise RuntimeError(f"Database writer failed: {error}")

    def _record_event_error(self, message: str) -> None:
        with self._lock:
            if self._event_error is None:
                self._event_error = message

    def _run(self) -> None:
        conn: Optional[sqlite3.Connection] = None
        try:
            try:
                conn = open_database_connection()
            except Exception as exc:
                with self._lock:
                    self._startup_error = f"{type(exc).__name__}: {exc}"
                self._ready.set()
                return

            self._ready.set()
            while True:
                item = self._queue.get()
                try:
                    if item is self._STOP:
                        break

                    event, submitted_at = item
                    started_at = time.monotonic()
                    try:
                        persist_event(conn, event)
                    except Exception as exc:
                        try:
                            conn.rollback()
                        except sqlite3.Error:
                            pass
                        message = f"{type(exc).__name__}: {exc}"
                        self._record_event_error(message)
                        print(f"[DB WRITER] ERROR while storing event: {message}", flush=True)
                    else:
                        queue_wait_ms = (started_at - submitted_at) * 1000.0
                        write_ms = (time.monotonic() - started_at) * 1000.0
                        print(
                            f"[DB WRITER] queue_wait={queue_wait_ms:.1f} ms | "
                            f"write={write_ms:.1f} ms | pending={self._queue.qsize()}",
                            flush=True,
                        )
                finally:
                    self._queue.task_done()
        except Exception as exc:
            message = f"writer thread terminated: {type(exc).__name__}: {exc}"
            self._record_event_error(message)
            self._ready.set()
        finally:
            if conn is not None:
                conn.close()

    def stop(self) -> None:
        """Drain all queued events, then stop the writer thread."""
        if not self._started:
            return
        while self._thread.is_alive():
            try:
                self._queue.put(self._STOP, timeout=0.25)
                break
            except queue.Full:
                continue
        self._thread.join()
        self._started = False
        self.raise_if_failed()
        print("[DB WRITER] Queue drained; SQLite writer stopped.", flush=True)


def _parse_systemd_time_value_ns(value: str) -> Optional[int]:
    """Convert systemd-timesyncd duration text (ns/us/ms/s) to integer nanoseconds."""
    match = re.fullmatch(r"\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+))\s*(ns|us|µs|ms|s)\s*", value)
    if not match:
        return None
    magnitude = float(match.group(1))
    unit = match.group(2)
    factors = {"ns": 1.0, "us": 1_000.0, "µs": 1_000.0, "ms": 1_000_000.0, "s": 1_000_000_000.0}
    return int(round(magnitude * factors[unit]))


def read_ntp_sync_info() -> dict:
    """Read systemd-timesyncd/NTP status without requiring Chrony or GNSS/PPS."""
    info = {
        "status": "UNKNOWN",
        "reference": None,
        "service": TIME_CONFIG["synchronization"],
        "offset_ns": None,
        "root_distance_ns": None,
        "delay_ns": None,
        "jitter_ns": None,
        "server": None,
    }
    timedatectl = shutil.which("timedatectl")
    if not timedatectl:
        return info

    try:
        synchronized = subprocess.run(
            [timedatectl, "show", "--property=NTPSynchronized", "--value"],
            capture_output=True, text=True, timeout=2, check=False,
        )
        if synchronized.returncode == 0:
            info["status"] = (
                "NTP_SYNCED" if synchronized.stdout.strip().lower() == "yes" else "UNSYNCED"
            )

        detail = subprocess.run(
            [timedatectl, "timesync-status"],
            capture_output=True, text=True, timeout=2, check=False,
        )
        if detail.returncode == 0:
            fields = {}
            for line in detail.stdout.splitlines():
                if ":" in line:
                    key, value = line.split(":", 1)
                    fields[key.strip().lower()] = value.strip()

            info["server"] = fields.get("server")
            info["reference"] = fields.get("reference") or info["server"]
            info["offset_ns"] = _parse_systemd_time_value_ns(fields.get("offset", ""))
            info["root_distance_ns"] = _parse_systemd_time_value_ns(fields.get("root distance", "").split("(", 1)[0].strip())
            info["delay_ns"] = _parse_systemd_time_value_ns(fields.get("delay", ""))
            info["jitter_ns"] = _parse_systemd_time_value_ns(fields.get("jitter", ""))
            if fields.get("leap", "").lower() not in ("", "normal") and info["status"] == "NTP_SYNCED":
                info["status"] = "UNSYNCED"
        return info
    except (OSError, subprocess.SubprocessError, ValueError):
        return info


class NtpSyncMonitor:
    """Refresh NTP status off the DSP thread and provide a thread-safe snapshot."""
    def __init__(self, interval_seconds: float = 30.0):
        self.interval_seconds = interval_seconds
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._info = read_ntp_sync_info()
        self._thread = threading.Thread(target=self._run, name="ntp-sync-monitor", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.wait(self.interval_seconds):
            updated = read_ntp_sync_info()
            with self._lock:
                self._info = updated

    def snapshot(self) -> dict:
        with self._lock:
            return dict(self._info)

    def stop(self) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=2.0)


def report_time_sync_status(info: dict) -> None:
    """Report the actual NTP synchronization state available on this station."""
    offset = info.get("offset_ns")
    root_distance = info.get("root_distance_ns")
    offset_text = f"{offset / 1_000_000:+.3f} ms" if offset is not None else "not reported"
    root_text = f"{root_distance / 1_000_000:.3f} ms" if root_distance is not None else "not reported"
    if info["status"] == "NTP_SYNCED":
        print(
            f"[TIME] NTP synchronised; server={info.get('server') or 'not reported'}; "
            f"offset={offset_text}; root_distance={root_text}.", flush=True,
        )
    elif info["status"] == "UNSYNCED":
        print("[TIME] WARNING: system clock is not synchronised to NTP. UTC timestamps are not verified.", flush=True)
    else:
        print("[TIME] WARNING: could not determine NTP synchronisation state; check timedatectl.", flush=True)


def build_rtl_sdr_command() -> list[str]:
    if not shutil.which("rtl_sdr"):
        raise FileNotFoundError("'rtl_sdr' command not found. Install the rtl-sdr package.")
    return [
        "rtl_sdr",
        "-f", str(CENTER_FREQ_HZ),
        "-s", str(SAMPLE_RATE_HZ),
        "-g", str(TUNER_GAIN_DB),
        "-p", str(int(round(FREQ_PPM_ERROR))),
        "-b", str(RTL_BLOCK_BYTES),
        "-S",  # Synchronous reads give the collector explicit, fixed-size block boundaries.
        "-",  # Raw unsigned 8-bit interleaved I/Q to stdout.
    ]


def main() -> None:
    init_db()
    command = build_rtl_sdr_command()

    print("=" * 72, flush=True)
    print(f" STATION           : {STATION['name']} ({STATION['id']})", flush=True)
    print(" GRAVES METEOR RADAR COLLECTOR — CONTINUOUS RTL-SDR IQ", flush=True)
    print(f" Target frequency : {TARGET_FREQ_HZ / 1e6:.6f} MHz", flush=True)
    print(f" RTL-SDR centre   : {CENTER_FREQ_HZ / 1e6:.6f} MHz", flush=True)
    print(f" Sample rate      : {SAMPLE_RATE_HZ:,} samples/s", flush=True)
    print(f" FFT              : {FFT_SIZE:,} samples / {FRAME_DURATION_NS / 1e6:.1f} ms", flush=True)
    print(f" Frequency bins   : {BIN_WIDTH_HZ:.5f} Hz", flush=True)
    print(f" RTL block size   : {RTL_BLOCK_BYTES:,} bytes (~{(RTL_BLOCK_BYTES / 2 / SAMPLE_RATE_HZ) * 1000:.3f} ms each)", flush=True)
    print(f" Capture queue    : {CAPTURE_QUEUE_BLOCKS} blocks (~{CAPTURE_QUEUE_BLOCKS * RTL_BLOCK_BYTES / 2 / SAMPLE_RATE_HZ * 1000:.1f} ms)", flush=True)
    print(f" RTL block align  : {FFT_SIZE // (RTL_BLOCK_BYTES // 2)} synchronous blocks per FFT", flush=True)
    print(
        f" Event thresholds : start={THRESHOLD_DB:.1f} dB, "
        f"continue={CONTINUE_THRESHOLD_DB:.1f} dB, "
        f"end after {END_AFTER_BELOW_FRAMES} consecutive weak frames", flush=True,
    )
    print(f" Event duration   : {MIN_DURATION_MS}..{MAX_DURATION_MS} ms", flush=True)
    print(" Timestamps       : UTC mapped from I/Q block arrival using the disciplined system clock", flush=True)
    print(f" Time source      : {TIME_CONFIG['synchronization']} / NTP (UTC system clock)", flush=True)
    print(" Important        : absolute UTC accuracy depends on NTP quality and USB/host capture latency", flush=True)
    print("=" * 72, flush=True)

    ntp_monitor = NtpSyncMonitor(interval_seconds=NTP_MONITOR_INTERVAL_SECONDS)
    database_writer = DatabaseWriter(queue_size=128)
    database_writer_started = False
    process: Optional[subprocess.Popen] = None
    capture_thread: Optional[threading.Thread] = None
    capture_stop = threading.Event()
    capture_finished = threading.Event()
    capture_errors: list[str] = []
    interrupted = False
    active_event: Optional[MeteorEvent] = None
    below_continue_frames = 0
    frame_index = 0
    pending_blocks = []
    shutdown_errors: list[str] = []

    try:
        database_writer.start()
        database_writer_started = True
        report_time_sync_status(ntp_monitor.snapshot())
        ntp_monitor.start()

        window = np.hanning(FFT_SIZE).astype(np.float32)
        offsets_hz = np.fft.fftshift(np.fft.fftfreq(FFT_SIZE, d=1.0 / SAMPLE_RATE_HZ))
        blocks_per_fft = FFT_SIZE // (RTL_BLOCK_BYTES // 2)

        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=None, bufsize=0)
        assert process.stdout is not None

        block_queue = queue.Queue(maxsize=CAPTURE_QUEUE_BLOCKS)
        capture_thread = threading.Thread(
            target=capture_iq_blocks,
            args=(process.stdout, block_queue, capture_finished, capture_stop, capture_errors),
            name="rtl-sdr-capture",
            daemon=True,
        )
        capture_thread.start()

        while True:
            database_writer.raise_if_failed()
            try:
                block_record = block_queue.get(timeout=0.25)
            except queue.Empty:
                if capture_finished.is_set():
                    break
                continue

            pending_blocks.append(block_record)
            if len(pending_blocks) < blocks_per_fft:
                continue

            # Each configured RTL block is one complete FFT window for this station.
            raw_iq = b"".join(record[0] for record in pending_blocks)
            last_block_mono_ns = pending_blocks[-1][1]
            last_block_utc_offset_ns = pending_blocks[-1][2]
            frame_midpoint_mono_ns = last_block_mono_ns - FRAME_DURATION_NS // 2
            frame_utc_ns = frame_midpoint_mono_ns + last_block_utc_offset_ns
            pending_blocks.clear()

            metrics = spectrum_from_iq(raw_iq, window, offsets_hz)
            active_event, below_continue_frames = update_event_state(
                event_sink=database_writer.submit,
                active_event=active_event,
                below_continue_frames=below_continue_frames,
                timestamp_ns=frame_utc_ns,
                scan_index=frame_index,
                metrics=metrics,
                time_sync_info=ntp_monitor.snapshot(),
            )

            if frame_index % 20 == 0:
                print(
                    f"[{dt.datetime.fromtimestamp(frame_utc_ns / 1e9, dt.timezone.utc).isoformat(timespec='milliseconds')} UTC] "
                    f"SNR={metrics['snr_db']:.1f} dB | "
                    f"Doppler={metrics['freq_shift_hz']:+.1f} Hz | "
                    f"peaks={metrics['peaks_count']}",
                    flush=True,
                )
            frame_index += 1

        if capture_errors:
            raise RuntimeError(capture_errors[0])

    except KeyboardInterrupt:
        interrupted = True
        print("\nStopping acquisition...", flush=True)
    finally:
        capture_stop.set()
        if process is not None and process.poll() is None:
            process.send_signal(signal.SIGINT)
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()

        if capture_thread is not None:
            capture_thread.join(timeout=3)
        if process is not None and process.stdout is not None:
            process.stdout.close()

        if active_event is not None and database_writer_started:
            print("[SHUTDOWN] Queueing the final partially observed event.", flush=True)
            try:
                database_writer.submit(active_event)
            except Exception as exc:
                shutdown_errors.append(str(exc))
                print(f"[SHUTDOWN] Could not queue final event: {exc}", flush=True)

        if database_writer_started:
            try:
                database_writer.stop()
            except Exception as exc:
                shutdown_errors.append(str(exc))
                print(f"[SHUTDOWN] Database writer reported an error: {exc}", flush=True)

        ntp_monitor.stop()

    if capture_errors:
        raise RuntimeError(capture_errors[0])
    if shutdown_errors:
        raise RuntimeError("; ".join(shutdown_errors))
    if not interrupted and process is not None and process.returncode not in (0, -signal.SIGINT, 130):
        raise RuntimeError(f"rtl_sdr exited unexpectedly with code {process.returncode}.")


if __name__ == "__main__":
    main()
