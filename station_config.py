"""Load and validate the station-wide TOML configuration."""

from __future__ import annotations

from pathlib import Path
import tomllib
from typing import Any

PROJECT_DIR = Path(__file__).resolve().parent
CONFIG_PATH = PROJECT_DIR / "station.toml"


class StationConfigError(RuntimeError):
    """Raised when station.toml is missing or contains invalid values."""


def _require_section(data: dict[str, Any], name: str) -> dict[str, Any]:
    section = data.get(name)
    if not isinstance(section, dict):
        raise StationConfigError(f"station.toml: [{name}] section is missing or invalid")
    return section


def _require(data: dict[str, Any], section: str, key: str, expected_type: type) -> Any:
    value = data[section].get(key)
    if expected_type is float:
        valid = isinstance(value, (int, float)) and not isinstance(value, bool)
    elif expected_type is int:
        valid = isinstance(value, int) and not isinstance(value, bool)
    else:
        valid = isinstance(value, expected_type)
    if not valid:
        raise StationConfigError(
            f"station.toml: [{section}].{key} must be {expected_type.__name__}"
        )
    return value


def load_station_config(path: Path | str = CONFIG_PATH) -> dict[str, Any]:
    """Read station.toml, validate fields used by the applications, and return it."""
    config_path = Path(path)
    if not config_path.is_file():
        raise StationConfigError(
            f"Station configuration not found: {config_path}. "
            "Place station.toml in the project root."
        )

    try:
        with config_path.open("rb") as config_file:
            data = tomllib.load(config_file)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise StationConfigError(f"Cannot read {config_path}: {exc}") from exc

    required_sections = (
        "station", "antenna", "receiver", "radar", "acquisition",
        "detector", "time", "database", "processing", "dashboard", "showers",
    )
    for section_name in required_sections:
        _require_section(data, section_name)

    # Required identity and display fields.
    for key in ("id", "name", "country", "coordinate_reference"):
        _require(data, "station", key, str)
    _require(data, "station", "latitude_deg", float)
    _require(data, "station", "longitude_deg", float)
    _require(data, "antenna", "type", str)
    _require(data, "antenna", "elements", int)
    _require(data, "antenna", "azimuth_deg", float)
    _require(data, "antenna", "elevation_deg", float)
    if "display_name" in data["receiver"]:
        _require(data, "receiver", "display_name", str)
    _require(data, "receiver", "manufacturer", str)
    _require(data, "receiver", "model", str)
    _require(data, "receiver", "tuner_gain_db", float)
    _require(data, "receiver", "frequency_correction_ppm", float)
    _require(data, "radar", "name", str)
    _require(data, "radar", "frequency_hz", int)
    _require(data, "acquisition", "center_frequency_hz", int)
    _require(data, "acquisition", "sample_rate_hz", int)
    _require(data, "acquisition", "rtl_block_bytes", int)
    _require(data, "acquisition", "capture_queue_blocks", int)
    _require(data, "acquisition", "fft_size", int)
    _require(data, "acquisition", "fft_hop_samples", int)
    _require(data, "detector", "threshold_db", float)
    _require(data, "detector", "continue_threshold_db", float)
    _require(data, "detector", "end_after_below_frames", int)
    _require(data, "detector", "window_bandwidth_hz", int)
    _require(data, "detector", "guard_bandwidth_hz", int)
    _require(data, "detector", "minimum_duration_ms", int)
    _require(data, "detector", "maximum_duration_ms", int)
    _require(data, "time", "reference", str)
    _require(data, "time", "synchronization", str)
    _require(data, "time", "ntp_monitor_interval_seconds", float)
    _require(data, "database", "filename", str)
    _require(data, "processing", "non_meteor_low_peak_ratio", float)
    _require(data, "processing", "spectrogram_years", int)
    _require(data, "processing", "solar_longitude_bins", int)
    _require(data, "processing", "trail_diffusion_coefficient_m2_s", float)
    _require(data, "dashboard", "title_prefix", str)
    _require(data, "dashboard", "refresh_retry_count", int)
    _require(data, "dashboard", "refresh_retry_delay_seconds", int)
    _require(data, "showers", "enabled", bool)
    items = _require(data, "showers", "items", list)
    seen_codes: set[str] = set()
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            raise StationConfigError(f"station.toml: [showers].items[{index}] must be a table")
        for key in ("code", "name"):
            value = item.get(key)
            if not isinstance(value, str) or not value.strip():
                raise StationConfigError(
                    f"station.toml: [showers].items[{index}].{key} must be a non-empty string"
                )
        code = item["code"].strip().upper()
        if code in seen_codes:
            raise StationConfigError(f"station.toml: duplicate meteor-shower code: {code}")
        seen_codes.add(code)
        longitude = item.get("solar_longitude")
        if (
            not isinstance(longitude, (int, float))
            or isinstance(longitude, bool)
            or not 0.0 <= float(longitude) < 360.0
        ):
            raise StationConfigError(
                f"station.toml: [showers].items[{index}].solar_longitude must be in [0, 360)"
            )

    station = data["station"]
    antenna = data["antenna"]
    acquisition = data["acquisition"]
    detector = data["detector"]
    dashboard = data["dashboard"]

    if not -90.0 <= float(station["latitude_deg"]) <= 90.0:
        raise StationConfigError("station.latitude_deg must be between -90 and 90")
    if not -180.0 <= float(station["longitude_deg"]) <= 180.0:
        raise StationConfigError("station.longitude_deg must be between -180 and 180")
    if not 0 <= float(antenna["azimuth_deg"]) < 360:
        raise StationConfigError("antenna.azimuth_deg must be in [0, 360)")
    if not -90 <= float(antenna["elevation_deg"]) <= 90:
        raise StationConfigError("antenna.elevation_deg must be between -90 and 90")
    if acquisition["rtl_block_bytes"] <= 0 or acquisition["rtl_block_bytes"] % 2:
        raise StationConfigError("acquisition.rtl_block_bytes must be a positive even number")
    complex_samples_per_block = acquisition["rtl_block_bytes"] // 2
    if acquisition["sample_rate_hz"] <= 0 or acquisition["center_frequency_hz"] <= 0:
        raise StationConfigError("acquisition sample rate and centre frequency must be positive")
    if acquisition["capture_queue_blocks"] < 1:
        raise StationConfigError("acquisition.capture_queue_blocks must be at least 1")
    if acquisition["fft_size"] <= 0 or acquisition["fft_size"] % complex_samples_per_block:
        raise StationConfigError(
            "acquisition.fft_size must be a positive multiple of rtl_block_bytes / 2"
        )
    if acquisition["fft_hop_samples"] != acquisition["fft_size"]:
        raise StationConfigError(
            "This collector currently supports non-overlapping FFT windows only; "
            "fft_hop_samples must equal fft_size"
        )
    if data["radar"]["frequency_hz"] <= 0:
        raise StationConfigError("radar.frequency_hz must be positive")
    if detector["window_bandwidth_hz"] <= 0 or detector["guard_bandwidth_hz"] <= 0:
        raise StationConfigError("detector bandwidths must be positive")
    if detector["guard_bandwidth_hz"] <= detector["window_bandwidth_hz"] / 2:
        raise StationConfigError(
            "detector.guard_bandwidth_hz must extend beyond half the monitored bandwidth"
        )
    if detector["threshold_db"] < 0:
        raise StationConfigError("detector.threshold_db must be non-negative")
    if not 0 <= detector["continue_threshold_db"] <= detector["threshold_db"]:
        raise StationConfigError(
            "detector.continue_threshold_db must be between 0 and threshold_db"
        )
    if detector["end_after_below_frames"] < 1:
        raise StationConfigError("detector.end_after_below_frames must be at least 1")
    if detector["minimum_duration_ms"] <= 0 or detector["maximum_duration_ms"] <= detector["minimum_duration_ms"]:
        raise StationConfigError("detector duration limits are invalid")

    # Both the target band and its noise-reference band must fit inside the
    # complex baseband Nyquist interval. Keep DC outside the noise guard band.
    target_offset_hz = abs(data["radar"]["frequency_hz"] - acquisition["center_frequency_hz"])
    if target_offset_hz + detector["guard_bandwidth_hz"] >= acquisition["sample_rate_hz"] / 2:
        raise StationConfigError(
            "detector target/noise bands must fit within the sampled Nyquist interval"
        )
    if target_offset_hz <= detector["guard_bandwidth_hz"]:
        raise StationConfigError(
            "the configured DC centre lies inside the detector noise-reference guard band"
        )
    if not 0.0 <= float(data["processing"]["non_meteor_low_peak_ratio"]) <= 1.0:
        raise StationConfigError("processing.non_meteor_low_peak_ratio must be between 0 and 1")
    if data["processing"]["spectrogram_years"] <= 0 or data["processing"]["solar_longitude_bins"] <= 0:
        raise StationConfigError("processing spectrogram dimensions must be positive")
    if dashboard["refresh_retry_count"] < 1:
        raise StationConfigError("dashboard.refresh_retry_count must be at least 1")
    if dashboard["refresh_retry_delay_seconds"] < 1:
        raise StationConfigError("dashboard.refresh_retry_delay_seconds must be at least 1")
    for key in ("show_antenna_information", "show_receiver_information", "show_radar_information"):
        if not isinstance(dashboard.get(key), bool):
            raise StationConfigError(f"dashboard.{key} must be true or false")
    if not dashboard.get("refresh_minutes_utc") or any(
        not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= 59
        for value in dashboard["refresh_minutes_utc"]
    ):
        raise StationConfigError("dashboard.refresh_minutes_utc must be a non-empty list of minutes 0..59")
    if not isinstance(dashboard.get("show_coordinates"), bool):
        raise StationConfigError("dashboard.show_coordinates must be true or false")

    # Enforce UTC as the system-wide time standard requested for this project.
    if data["time"]["reference"].upper() != "UTC":
        raise StationConfigError("time.reference must remain 'UTC'")

    return data


def build_dashboard_identity(config: dict[str, Any]) -> tuple[str, str]:
    """Build the dashboard title and subtitle from station configuration."""
    station = config["station"]
    antenna = config["antenna"]
    receiver = config["receiver"]
    radar = config["radar"]
    dashboard = config["dashboard"]

    title = f"{dashboard['title_prefix']} {station['name']}".strip()
    parts: list[str] = []

    if dashboard.get("show_antenna_information", True):
        elements = int(antenna.get("elements", 0))
        antenna_name = f"{elements}-element {antenna['type']}" if elements > 0 else antenna["type"]
        parts.append(f"Antenna: {antenna_name}")
        parts.append(f"Azimuth: {float(antenna['azimuth_deg']):g}°")
        parts.append(f"Elevation: {float(antenna['elevation_deg']):g}°")

    if dashboard.get("show_receiver_information", True):
        receiver_name = receiver.get("display_name") or " ".join(
            value for value in (receiver.get("manufacturer", ""), receiver.get("model", "")) if value
        )
        if receiver_name:
            parts.append(receiver_name)

    if dashboard.get("show_radar_information", True):
        parts.append(f"{radar['name']} {int(radar['frequency_hz']) / 1e6:.3f} MHz")

    if dashboard.get("show_coordinates", False):
        latitude = float(station["latitude_deg"])
        longitude = float(station["longitude_deg"])
        lat_suffix = "N" if latitude >= 0 else "S"
        lon_suffix = "E" if longitude >= 0 else "W"
        parts.append(f"Coordinates: {abs(latitude):.6f}° {lat_suffix}, {abs(longitude):.6f}° {lon_suffix}")

    return title, " | ".join(parts)
