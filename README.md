# RiverWatch – Smart River Water Quality Monitoring System

An IoT and machine-learning prototype for monitoring river water using an ESP32, a TDS sensor and a turbidity sensor. RiverWatch collects sensor readings, displays them on a local web dashboard, applies a trained decision tree for illustrative screening, stores data locally and optionally in Firebase Realtime Database, and sends Telegram notifications.

> **Project scope:** This is an educational prototype, not a certified water-quality instrument. Two sensors cannot determine whether water is safe to drink. The TDS estimate, relative cloudiness index and model require calibration and independent validation for real-world use.

## Features

- Live ESP32 sensor monitoring over Wi-Fi
- Estimated TDS (ppm) and relative cloudiness (%)
- Decision tree ML screening: LOW, ELEVATED, HIGH
- Sensor validity checks and a SENSOR CHECK status
- Live and clearly labeled simulated demo modes
- Telegram notifications with a live-alert cooldown
- Firebase Realtime Database integration with local SQLite fallback
- Historical readings, charts and CSV export
- Embedded dashboard and trained model in a single Python application

## System architecture

```text
TDS sensor ─────────┐
                    ├── ESP32 ── Wi-Fi / HTTP ── Python app.py
Turbidity sensor ───┘                             │
                                                  ├── Decision tree model
                                                  ├── Local SQLite database
                                                  ├── Firebase Realtime Database
                                                  ├── Telegram Bot API
                                                  └── RiverWatch dashboard
```

The laptop hosts the Python server and must remain running for live data collection, cloud synchronization and Telegram notifications. Local monitoring works without internet, but Firebase and Telegram require internet connectivity.

## Hardware requirements

| Component | Quantity |
|---|---:|
| ESP32 DevKit (classic ESP32-WROOM-32, ESP32 Dev Module in Arduino IDE) | 1 |
| Analog TDS sensor with probe and signal-conditioning module | 1 |
| Analog turbidity sensor with probe and interface module | 1 |
| 10 kΩ resistors (equal values, preferably 1% tolerance) | 2 |
| Breadboard and jumper wires | As needed |
| USB data cable | 1 |
| Laptop and 2.4 GHz Wi-Fi / hotspot | 1 |

## Software requirements

- Python 3.10 or later (Python 3.11 recommended)
- Arduino IDE with the Espressif ESP32 board package
- A web browser
- Firebase Realtime Database project and a service account key (optional)
- Telegram bot token and private chat ID (optional)
- Git (for cloning and contributing)

The dashboard, local SQLite storage and trained model use Python's standard library. No separate ML training or web framework installation is required to run the local demonstration. The optional Firebase integration requires the dependency in `requirements.txt`.

## Pin connections

These connections are for the classic ESP32 DevKit and the assumed analog Gravity-style sensor modules. Verify the actual module labels and electrical specifications before connecting.

| Sensor | Module pin | ESP32 pin |
|---|---|---|
| TDS | VCC / + | 3.3V |
| TDS | GND / − | GND |
| TDS | A / AO | GPIO 34 |
| Turbidity | VCC / + | Verified USB 5V / VBUS supply |
| Turbidity | GND / − | GND |
| Turbidity | A / AO | GPIO 35 through voltage divider |
| Turbidity | DO | Not connected |

Connect the TDS probe to its module's separate probe connector. If present, set the turbidity module's A/D switch to **A (analog)**.

### Required turbidity voltage divider

```text
Turbidity AO ── 10 kΩ ──┬── GPIO 35
                        │
                       10 kΩ
                        │
                       GND
```

The two equal resistors reduce the analog voltage to approximately half its original value. For example, 4.1 V from the assumed turbidity module becomes 2.05 V at the ESP32 ADC. The firmware reconstructs the original voltage by multiplying the ADC voltage by two.

**Safety:** Power off before connecting wires. Never connect a 5 V analog output directly to an ESP32 GPIO. Verify the divider midpoint voltage with a multimeter. Keep electronics and connectors dry, and immerse only the manufacturer-approved waterproof sensing portions.

## Project structure

```text
RiverWaterQuality/
├── app.py                         # Python backend, dashboard, trained ML
├── requirements.txt              # Optional Firebase dependency
├── README.md                     # Project documentation
├── .gitignore                    # Prevents credential and runtime-data commits
└── RiverWaterQuality/
    └── RiverWaterQuality.ino      # ESP32 firmware
```

The following private or generated files exist locally and are not committed:

- `config.json`: local configuration and generated device key
- `firebase_key.json`: Firebase service account JSON (if enabled)
- `river_readings.sqlite3`: local database and its SQLite sidecar files

## Getting started

### 1. Clone or download the project

Clone your chosen repository using its actual GitHub URL:

```powershell
git clone https://github.com/YOUR_USERNAME/River-Water-Quality-Monitoring.git
cd River-Water-Quality-Monitoring
```

Alternatively, use GitHub's **Code → Download ZIP**, extract the archive, and open the extracted folder in VS Code.

### 2. Run the local dashboard

From the project folder:

```powershell
python app.py
```

Open **http://127.0.0.1:5000**.

The first launch creates a local `config.json` with a randomly generated device key if one does not already exist. Keep the terminal running. Select **Demo simulation** for an offline demonstration without sensors, Firebase or Telegram.

### 3. Configure Firebase (optional)

1. Open [Firebase Console](https://console.firebase.google.com/).
2. Create a project and a **Realtime Database** in locked mode.
3. Copy the exact Realtime Database root URL from the Data tab.
4. Open Project settings → Service accounts → Generate new private key.
5. Save the downloaded JSON locally as `firebase_key.json`, beside `app.py`.
6. Stop the server and edit the `firebase_url` field of `config.json`.
7. Install the optional dependency:

```powershell
python -m pip install -r requirements.txt
```

If a virtual environment is preferred:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe app.py
```

If Windows application control prevents installation, use approved software or ask your system administrator. Do not disable security policy.

Use locked Firebase client rules (the Admin SDK accesses the database using an appropriately authorized service account):

```json
{
  "rules": {
    ".read": false,
    ".write": false
  }
}
```

Cloud records are separated by source:

```text
river_water/
├── live/
│   └── readings/
└── demo/
    └── readings/
```

The dashboard reports the Firebase sync status for each reading. If cloud services are unavailable, local records remain available and pending writes can be retried.

### 4. Configure Telegram (optional)

1. Open Telegram and create a bot using the official BotFather account.
2. Enter the bot token in `config.json` under `telegram_bot_token`.
3. Open your own bot and send `/start` and `Hello`.
4. Stop the server and run:

```powershell
python app.py --chat-id
```

5. Copy the correct private chat ID into `telegram_chat_id` as a quoted string.
6. Test the integration:

```powershell
python app.py --test-telegram
```

This sends one labeled test message. A successful response indicates that Telegram accepted the request. Verify receipt on your phone. Restart the dashboard after changing the configuration.

### Local configuration template

The application's generated configuration uses the following fields. Preserve the generated device key, and enter real credentials only in your local file:

```json
{
  "port": 5000,
  "device_key": "COPY_THE_LOCALLY_GENERATED_DEVICE_KEY",
  "firebase_url": "",
  "firebase_key_file": "firebase_key.json",
  "telegram_bot_token": "",
  "telegram_chat_id": "",
  "live_alert_cooldown_seconds": 120
}
```

Do not put your Firebase private key into the ESP32 sketch or device-key field.

### 5. Upload the ESP32 firmware

1. Install Arduino IDE and Espressif's ESP32 board package.
2. Open `RiverWaterQuality/RiverWaterQuality.ino`.
3. Connect the ESP32 and laptop to the same trusted Wi-Fi network.
4. In another PowerShell terminal, run `ipconfig` and locate the laptop's active Wi-Fi IPv4 address.
5. Start the Python server and copy the device key from the local `config.json`.
6. Edit these settings in your local sketch:

```cpp
const char* WIFI_SSID = "YOUR_WIFI_NAME";
const char* WIFI_PASSWORD = "YOUR_WIFI_PASSWORD";
const char* SERVER_URL = "http://YOUR_LAPTOP_IPV4:5000/api/ingest";
const char* DEVICE_KEY = "YOUR_LOCALLY_GENERATED_DEVICE_KEY";
```

Replace the example strings with the actual values on your own computer. In particular, do not use localhost or the ESP32's IP as the server's address.

7. In Arduino IDE, choose **ESP32 Dev Module** for the classic ESP32, select the detected COM port, and upload.
8. Open Serial Monitor at **115200 baud**.
9. In the browser dashboard, select **Live sensor**. A successful upload to the server returns HTTP 201.

The project uses plain HTTP on a trusted local network. Do not expose or port-forward the development server to the public internet.

## How the system works

### TDS measurement

The sensor's analog voltage is filtered using median sampling and converted to an estimated TDS value using a sensor-specific empirical voltage formula. A fixed 25°C temperature assumption is used because no temperature sensor is included. Verify and adjust the TDS calibration gain against known reference standards.

### Relative cloudiness

The ESP32 reconstructs the turbidity module's voltage after the divider, then compares it against clear and cloudy reference voltages:

```text
Cloudiness (%) = 100 × (Clear reference voltage − Measured voltage)
                       / (Clear reference voltage − Cloudy reference voltage)
```

The index is limited to 0–100%. The example reference voltages of 4.10 V and 2.00 V are only starting values; measure the actual module response and adjust them after calibration. The index is not calibrated NTU.

### Machine learning model

| Item | Details |
|---|---|
| Algorithm | Supervised decision tree classifier |
| Features | Estimated TDS in ppm and relative cloudiness (%) |
| Training data | 2,536 synthetic samples |
| Embedded model | Exported decision tree stored in app.py |
| Classes | LOW, ELEVATED, HIGH |

The model was trained on synthetic demonstration labels, not independent laboratory measurements. The server also uses an illustrative severity guardrail:

| Screening level | Demonstration logic |
|---|---|
| LOW | TDS below 500 ppm AND cloudiness below 30% |
| ELEVATED | TDS ≥ 500 ppm OR cloudiness ≥ 30%, unless HIGH |
| HIGH | TDS ≥ 750 ppm OR cloudiness ≥ 60% |
| SENSOR CHECK | Invalid sensor reading; ML not evaluated |

These limits do not represent official water-quality standards. A high tree-leaf score is not proof of contamination or drinking-water safety.

### Notification logic

Elevated, high and sensor-check readings can generate Telegram notifications. Live messages are rate-limited by a configurable cooldown (120 seconds by default). Simulated messages are labeled separately and sent to Telegram only when the user explicitly enables sending in demo mode.

## Dashboard demonstration

1. Open http://127.0.0.1:5000.
2. Select **Demo simulation**.
3. Click a sample scenario:

| Scenario | TDS | Relative cloudiness | Illustrative screening |
|---|---:|---:|---|
| Clear | 120 ppm | 8% | LOW |
| Elevated | 530 ppm | 35% | ELEVATED |
| Salty | 850 ppm | 9% | HIGH |
| Muddy | 210 ppm | 78% | HIGH |
| High indicators | 920 ppm | 85% | HIGH |

4. Inspect the generated alert preview.
5. To demonstrate real Telegram delivery, enable the checkbox for sending a real message before generating an elevated or high demo sample. The checkbox resets after each simulation.
6. Verify the delivery status and Firebase sync status when configured.
7. Switch to **Live sensor** to see actual ESP32 readings.

## Example live output

An observed successful hardware communication sample during project testing:

```text
TDS: 58.49 ppm
TDS Voltage: 0.142 V
Turbidity ADC: 1.521 V
Turbidity AO: 3.042 V
Relative Cloudiness: 50.38 %
Sensor Status: Sensor reading received; verify calibration
Server HTTP: 201
Data sent successfully!
```

This sample passes the firmware's electrical/range checks, but calibration has not been confirmed. Actual readings will vary.

## Troubleshooting

| Issue | Resolution |
|---|---|
| Dashboard empty | Start app.py, keep it running and select the correct data source. |
| HTTP -1 | Verify laptop Wi-Fi IPv4 address, trusted network connectivity and firewall access for Python. |
| HTTP 401 | Device key in Arduino code must exactly match local config.json. |
| HTTP 400 | Check JSON payload, sensor validation and expected API field ranges. |
| HTTP 201 | Server accepted the ESP32 reading. |
| Turbidity ADC near 3.1 V; reconstructed value above 5 V | Power off, check the voltage divider, analog switch and common ground. |
| ML NOT EVALUATED | A sensor failed validation; fix the measurement rather than bypassing checks. |
| Telegram COOLDOWN | Live rate limit prevents repeated notifications. |
| Firebase not configured or retrying | Verify the database URL, local key file, installed dependency, network and permissions. |
| No Telegram chat found | Verify the bot username, send /start and Hello, and try the chat-ID command. If the Telegram test succeeds, an existing chat ID is usable. |
| pip.exe blocked | Try the normal Python module invocation using approved software; contact your administrator if policy prevents it. |

## Security and GitHub publishing

- Never publish actual Wi-Fi passwords, Firebase private keys, Telegram bot tokens, device keys, chat IDs, or private runtime databases.
- Leave local config.json and firebase_key.json excluded by .gitignore.
- Use placeholders for WIFI_SSID, WIFI_PASSWORD, SERVER_URL and DEVICE_KEY in the public Arduino sketch.
- In the public copy of app.py, replace any real hard-coded credentials (including any shared device key in DEFAULTS) with empty or placeholder defaults; first startup creates a random local device key.
- Revoke exposed credentials and generate new ones before relying on them. If secrets have already entered Git history, simply deleting the files is not sufficient: revoke the credentials and remove the sensitive history using GitHub's guidance.
- Review staged files and their contents before committing.

## Future enhancements

- Calibrated NTU turbidity measurement and temperature compensation
- Additional sensing parameters and independently validated environmental labels
- A field-validated model trained on representative real river samples
- Secure production transport and remote device authentication
- Long-term trend analysis and calibrated field deployments

## References

- [DFRobot analog TDS sensor](https://wiki.dfrobot.com/sen0244)
- [DFRobot analog turbidity sensor](https://wiki.dfrobot.com/sen0189)
- [Arduino-ESP32 documentation](https://docs.espressif.com/projects/arduino-esp32/en/latest/)
- [Firebase Admin Realtime Database documentation](https://firebase.google.com/docs/database/admin/start)
- [Telegram Bot API](https://core.telegram.org/bots/api)
- [GitHub: Adding locally hosted code](https://docs.github.com/en/migrations/importing-source-code/using-the-command-line-to-import-source-code/adding-locally-hosted-code-to-github)

---

**Project status:** Live ESP32-to-Python sensor transmission was verified with HTTP 201. Telegram test-message acceptance was confirmed. Real Firebase sync and field-calibrated ML accuracy require separate verification.
