import datetime

# 1. Najprv definujeme premenné
timestamp_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
snr = 14.5
avg_noise = -85.2
meter_len = int(max(0, min(30, snr)))
meter_bar = "█" * meter_len + "░" * (30 - meter_len)

# 2. Až potom spustíme váš riadok
print(f"[{timestamp_str} UTC] SNR: {snr:5.1f} dB |{meter_bar}| Šum: {avg_noise:.1f} dBm", end="\r", flush=True)