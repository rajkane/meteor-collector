#!/usr/bin/env python3
import subprocess
import sqlite3
import datetime
import os
import sys
import logging
import numpy as np

# ==========================================
# GRAVES RADAR DATA ACQUISITION CONFIG
# ==========================================
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "hlohovec.sqlite3")
TUNER_GAIN = "40.2"  # Hardware gain in dB
THRESHOLD_DB = 12.0  # Detection threshold over dynamic noise floor (dB)

TARGET_FREQ_HZ = 143050000  # GRAVES Radar frequency (143.050 MHz)
SPEED_OF_LIGHT_M_S = 299792458.0
SWEEP_RANGE = "143.025M:143.075M:20"  # FFT step 20 Hz for precise Doppler detection
WINDOW_BW_HZ = 3000  # Monitored window +/- 1500 Hz
GUARD_BAND_HZ = 5000  # Sideband width for background noise evaluation
MIN_DURATION_MS = 100  # Minimum echo duration required for database store

logging.basicConfig(level=logging.INFO, format="[%(asctime)s] %(levelname)s: %(message)s")
logger = logging.getLogger("meteor_collector")


def init_db():
    conn = sqlite3.connect(DB_PATH, timeout=5)
    cur = conn.cursor()
    cur.execute("PRAGMA journal_mode = WAL")
    cur.execute("PRAGMA synchronous = NORMAL")
    cur.execute("PRAGMA busy_timeout = 5000")

    # 1. Create table if it does not exist yet
    cur.execute("""
        CREATE TABLE IF NOT EXISTS automatic_data (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            utc_date TEXT,
            utc_time TEXT,
            event_status TEXT,
            lasting_ms INTEGER,
            peaks_count INTEGER,
            lasting_scans INTEGER,
            freq_shift INTEGER,
            max_snr REAL,
            LOS_speed REAL
        )
    """)

    # 2. Schema migration check: ensure older database structures are updated automatically
    cur.execute("PRAGMA table_info(automatic_data)")
    existing_columns = [column[1] for column in cur.fetchall()]

    required_columns = {
        "lasting_scans": "INTEGER",
        "freq_shift": "INTEGER",
        "max_snr": "REAL",
        "LOS_speed": "REAL",
    }

    for col_name, col_type in required_columns.items():
        if col_name not in existing_columns:
            cur.execute(f"ALTER TABLE automatic_data ADD COLUMN {col_name} {col_type}")

    conn.commit()
    conn.close()


def count_spectral_peaks(spectrum_slice, threshold_snr, noise_floor):
    """
    Count real local spectral maxima above the detection threshold.

    Important: do not force a minimum of one peak. The stored peaks_count is
    an event-shape metric, so a scan with no qualifying local maximum must
    contribute zero peaks.
    """
    peaks = 0
    arr = np.asarray(spectrum_slice)

    if len(arr) < 3:
        return 0

    for i in range(1, len(arr) - 1):
        if arr[i] > arr[i - 1] and arr[i] > arr[i + 1]:
            if (arr[i] - noise_floor) >= threshold_snr:
                peaks += 1

    return peaks


def main():
    init_db()

    cmd = [
        "rtl_power",
        "-f", SWEEP_RANGE,
        "-g", TUNER_GAIN,
        "-i", "0.2"
    ]

    print("=" * 70, flush=True)
    print("      GRAVES RADAR METEOR DETECTOR (DSP PRO ENGINE)")
    print("=" * 70, flush=True)
    print(f" Database : {os.path.abspath(DB_PATH)}", flush=True)
    print(f" Target   : {TARGET_FREQ_HZ / 1e6:.3f} MHz (Resolution: 20 Hz/bin)", flush=True)
    print(" Starting acquisition and DSP processing...\n", flush=True)

    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1
        )
    except FileNotFoundError:
        print(" ERROR: 'rtl_power' command not found! Please install rtl-sdr package.", flush=True)
        sys.exit(1)

    # Detector state variables
    in_event = False
    event_start_time = None
    last_event_frame_time = None
    event_intervals = []
    scans_count = 0
    total_peaks_detected = 0
    max_snr_in_event = -999.0
    dominant_freq_shift = 0

    try:
        for line in proc.stdout:
            parts = [p.strip() for p in line.strip().split(',') if p.strip()]
            if len(parts) < 7:
                continue

            try:
                freq_low = float(parts[2])
                freq_step = float(parts[4])
                powers = np.array([float(p) for p in parts[6:]])
            except ValueError:
                continue

            # Build frequency axis for current FFT frame
            freqs = freq_low + np.arange(len(powers)) * freq_step

            # 1. Isolate guard band for dynamic noise floor calculation
            noise_mask = (abs(freqs - TARGET_FREQ_HZ) > (WINDOW_BW_HZ / 2)) & \
                         (abs(freqs - TARGET_FREQ_HZ) <= GUARD_BAND_HZ)

            if not np.any(noise_mask):
                noise_floor = np.mean(powers)
            else:
                # Median estimation remains immune to external target interference
                noise_floor = np.median(powers[noise_mask])

            # 2. Extract GRAVES target signal band
            target_mask = abs(freqs - TARGET_FREQ_HZ) <= (WINDOW_BW_HZ / 2)
            if not np.any(target_mask):
                continue

            target_powers = powers[target_mask]
            target_freqs = freqs[target_mask]

            # 3. Locate dominant peak in target band
            max_bin_idx = np.argmax(target_powers)
            max_power = target_powers[max_bin_idx]
            peak_freq = target_freqs[max_bin_idx]

            # Calculate real-time SNR and Doppler shift
            current_snr = max_power - noise_floor
            current_freq_shift = int(round(peak_freq - TARGET_FREQ_HZ))

            now_utc = datetime.datetime.now(datetime.timezone.utc)
            # UTC timestamp with milliseconds (truncated to 3 digits)
            timestamp_str = now_utc.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]

            # Terminal indicator bar
            meter_len = int(max(0, min(25, current_snr)))
            meter_bar = "█" * meter_len + "░" * (25 - meter_len)

            # Event detection logic
            if current_snr >= THRESHOLD_DB:
                current_scan_peaks = count_spectral_peaks(target_powers, THRESHOLD_DB, noise_floor)

                if not in_event:
                    in_event = True
                    event_start_time = now_utc
                    last_event_frame_time = now_utc
                    event_intervals = []
                    scans_count = 1
                    total_peaks_detected = current_scan_peaks
                    max_snr_in_event = current_snr
                    dominant_freq_shift = current_freq_shift
                else:
                    if last_event_frame_time is not None:
                        dt_seconds = (now_utc - last_event_frame_time).total_seconds()
                        if 0.0 < dt_seconds < 10.0:
                            event_intervals.append(dt_seconds)

                    last_event_frame_time = now_utc
                    scans_count += 1
                    total_peaks_detected += current_scan_peaks
                    if current_snr > max_snr_in_event:
                        max_snr_in_event = current_snr
                        # Update Doppler shift corresponding to peak event intensity
                        dominant_freq_shift = current_freq_shift

                # Print event line with trailing spaces to ensure clean carriage overwrites
                print(
                    f"[{timestamp_str} UTC] SNR: {current_snr:5.1f} dB |{meter_bar}| Shift: {current_freq_shift:+5d} Hz >>> DETECTED <<<    ",
                    flush=True)

            else:
                if in_event:
                    # Echo complete -> calculate the real event duration from
                    # rtl_power timestamps. The first frame has its own integration
                    # interval, so include one representative frame interval.
                    if event_start_time is not None and last_event_frame_time is not None:
                        elapsed_seconds = (last_event_frame_time - event_start_time).total_seconds()
                    else:
                        elapsed_seconds = 0.0

                    if event_intervals:
                        frame_interval_seconds = float(np.median(event_intervals))
                    else:
                        frame_interval_seconds = 0.2

                    duration_ms = int(round(
                        max(0.0, elapsed_seconds) * 1000.0
                        + frame_interval_seconds * 1000.0
                    ))

                    # Doppler-derived line-of-sight (LOS) velocity in km/s.
                    # rtl_power provides the measured spectral peak; this conversion
                    # is performed here from the Doppler frequency shift.
                    LOS_speed = round(
                        dominant_freq_shift * SPEED_OF_LIGHT_M_S
                        / (2.0 * TARGET_FREQ_HZ * 1000.0),
                        3
                    )

                    if duration_ms >= MIN_DURATION_MS:
                        date_str = event_start_time.strftime("%Y-%m-%d")
                        time_str = event_start_time.strftime("%H:%M:%S.%f")[:-3]

                        # Write measured event parameters to SQLite
                        conn = sqlite3.connect(DB_PATH, timeout=5)
                        cur = conn.cursor()
                        cur.execute("PRAGMA busy_timeout = 5000")
                        cur.execute("""
                            INSERT INTO automatic_data
                            (utc_date, utc_time, event_status, lasting_ms, peaks_count, lasting_scans, freq_shift, max_snr, LOS_speed)
                            VALUES (?, ?, 'Fall', ?, ?, ?, ?, ?, ?)
                        """, (date_str, time_str, duration_ms, total_peaks_detected, scans_count, dominant_freq_shift,
                              round(max_snr_in_event, 2), LOS_speed))
                        conn.commit()
                        conn.close()

                        print("\n" + "=" * 70, flush=True)
                        print(f" [DB STORED] {date_str} {time_str} UTC")
                        print(f"  ├─ Duration   : {duration_ms} ms ({scans_count} scans)")
                        print(f"  ├─ Peak SNR   : {max_snr_in_event:.2f} dB")
                        print(f"  ├─ Doppler    : {dominant_freq_shift:+d} Hz (Echo Freq: {(TARGET_FREQ_HZ + dominant_freq_shift) / 1e6:.6f} MHz)")
                        print(f"  ├─ LOS Speed    : {LOS_speed:+.3f} km/s")
                        print(f"  └─ Peak Count : {total_peaks_detected}")
                        print("=" * 70 + "\n", flush=True)

                    in_event = False
                    event_start_time = None
                    last_event_frame_time = None
                    event_intervals = []
                    scans_count = 0
                    total_peaks_detected = 0
                    max_snr_in_event = -999.0
                    dominant_freq_shift = 0

                # ZAKOMENTOVANÉ PRE BEH V SYSTEMD: Quiescent background stream display
                # print(
                #     f"[{timestamp_str} UTC] SNR: {current_snr:5.1f} dB |{meter_bar}| Noise: {noise_floor:.1f} dBm Shift: {current_freq_shift:+5d} Hz      ",
                #     end="\r", flush=True)

    except KeyboardInterrupt:
        print("\n\nTerminating DSP engine...", flush=True)
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=5)


if __name__ == "__main__":
    main()
