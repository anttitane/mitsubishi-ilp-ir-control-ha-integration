# Mitsubishi ILP IR Control — Home Assistant Integration

A custom Home Assistant integration for controlling a Mitsubishi air-to-air heat pump (ILP / HVAC) via infrared signals using the companion Raspberry Pi backend ([mitsubishi-ilp-ir-control](https://github.com/anttitane/mitsubishi-ilp-ir-control)).

---

## Documentation Index

This README follows the [Diátaxis](https://diataxis.fr/) documentation framework:

- **[Tutorial: Getting Started](#tutorial-getting-started)** — Install the integration and connect Home Assistant to your Raspberry Pi over verified HTTPS.
- **[How-To Guides](#how-to-guides)** — Upgrade from v1, rotate tokens or change the Pi's IP without losing history, and add a dashboard card.
- **[Reference](#reference)** — Configuration fields, climate entity capabilities, supported modes, and diagnostics redaction.
- **[Explanation](#explanation)** — How command debouncing, TLS CA verification, and v1 → v2 migration work under the hood.

---

## Tutorial: Getting Started

### Prerequisites
- A working Home Assistant installation.
- The [mitsubishi-ilp-ir-control](https://github.com/anttitane/mitsubishi-ilp-ir-control) server (v2.0.0+) running on your Raspberry Pi, along with:
  - Its **API Bearer Token** (`API_TOKEN` from `scripts/setup_auth.py`).
  - Its **local Root CA certificate** (`/etc/mitsubishi-ilp/tls/ca.crt`) if using the included private CA setup.

### 1. Install the custom integration

1. Download or clone this repository.
2. Copy `custom_components/mitsubishi_ilp_ir_control` into your Home Assistant `/config/custom_components/` directory.
3. Restart Home Assistant.

### 2. Add the integration in Home Assistant

1. Go to **Settings → Devices & Services**.
2. Click **+ Add Integration** and search for **Mitsubishi ILP IR Control**.
3. Fill in the connection form:
   - **Raspberry Pi IP Address or Hostname:** your Pi's IP or hostname (e.g., `192.0.2.10` or `mitsubishi-ilp.local`)
   - **API Port:** `8443` *(default for HTTPS)*
   - **Use HTTPS (TLS):** enabled *(recommended)*
   - **Verify SSL Certificate:** enabled *(recommended)*
   - **Custom CA Certificate (PEM, optional):** paste the full PEM contents of `ca.crt` (including `-----BEGIN CERTIFICATE-----` and `-----END CERTIFICATE-----`)
   - **API Bearer Token:** paste your `API_TOKEN`
4. Click **Submit**. Home Assistant validates the TLS certificate, connectivity, and Bearer token live before creating `climate.mitsubishi_ilp_ir_control`.

---

## How-To Guides

### Upgrade from v1 to v2 without losing entity history

Existing v1 config entries (which stored only `host` over HTTP port `8000`) are automatically migrated to v2 on startup while preserving the climate entity's `unique_id`:

1. Deploy v2 of this integration to `/config/custom_components/mitsubishi_ilp_ir_control` and restart Home Assistant.
2. Open **Settings → Devices & Services → Mitsubishi ILP IR Control**.
3. Click **Reconfigure** (or follow the automatic **Re-authenticate** prompt if the Pi is already enforcing authentication).
4. Enter your Pi's IP/hostname, port `8443`, enable HTTPS + SSL verification, paste `ca.crt`, and enter `API_TOKEN`.
5. *(Optional cleanup)* If an empty legacy v1 device entry (`sw_version 1.1`, 0 entities) remains under the integration, you can safely delete it from the device page; your active `climate.mitsubishi_ilp_ir_control` entity stays on the v2 device.

### Rotate your API token or change the Pi's IP address

1. Go to **Settings → Devices & Services → Mitsubishi ILP IR Control → Reconfigure**.
2. Update the host, port, CA certificate, or API Bearer token (leaving the token field blank keeps the existing token).
3. Submit — Home Assistant verifies the new settings and reloads the integration cleanly.

If the token is rotated on the Raspberry Pi first, Home Assistant detects the resulting HTTP `401`/`403` and automatically opens a **Re-authenticate** repair notification in the UI.

### Add a thermostat card to your dashboard

```yaml
- type: thermostat
  entity: climate.mitsubishi_ilp_ir_control
  name: Mitsubishi Heat Pump
  features:
    - type: climate-hvac-modes
      hvac_modes:
        - heat
        - cool
        - "off"
    - type: climate-fan-modes
      fan_modes:
        - Auto
        - Low
        - Medium
        - High
    - type: climate-swing-modes
      swing_modes:
        - Auto
        - Top
        - Middle Top
        - Middle
        - Middle Bottom
        - Bottom
        - Swing
```

### Troubleshooting

- **`TLS/SSL verification failed`:** Confirm the certificate's Subject Alternative Name (SAN) matches the exact IP address or hostname entered in **Host**, and that you pasted the **CA certificate** (`ca.crt`), not the server private key.
- **`Invalid API Bearer token`:** Verify `API_TOKEN` in `/etc/mitsubishi-ilp/secrets.env` on the Pi and restart `mitsubishi-ilp.service` after any token change.
- **`Failed to connect to the controller`:** Confirm `mitsubishi-ilp.service` is running on port `8443` and that your firewall allows traffic from Home Assistant to the Pi.

---

## Reference

### Configuration Fields

| Field | Default | Required | Description |
| :--- | :--- | :--- | :--- |
| `host` | — | Yes | IPv4/IPv6 address or hostname (no scheme or path). |
| `port` | `8443` | Yes | TCP port of the FastAPI server (`1`–`65535`). |
| `use_ssl` | `true` | Yes | Use `https://` when enabled, `http://` when disabled. |
| `verify_ssl` | `true` | Yes | Enforce TLS certificate and hostname/IP verification. |
| `ca_cert` | `""` | No | Custom Root CA PEM for verifying private local certificates. |
| `api_key` | — | Yes | `API_TOKEN` sent in `Authorization: Bearer <token>`. |

### Climate Entity Capabilities

- **Entity domain:** `climate` (`local_polling`)
- **HVAC modes:** `off`, `cool`, `heat`
- **Target temperature:** `16`–`31°C` (1°C whole-degree steps)
- **Current temperature:** Polled from the Raspberry Pi's optional DS1820 1-wire sensor
- **Fan modes:** `Auto`, `Low`, `Medium`, `High`
- **Vertical swing modes:** `Auto`, `Top`, `Middle Top`, `Middle`, `Middle Bottom`, `Bottom`, `Swing`
- **Horizontal swing modes:** `Not Set`, `Left`, `Middle Left`, `Middle`, `Middle Right`, `Right`, `Swing`

### Diagnostics

Downloading diagnostics from the integration page automatically redacts `api_key` and `ca_cert` via Home Assistant's `async_redact_data`.

---

## Explanation

### Why paste `ca_cert` into the integration instead of disabling SSL verification?

Setting `verify_ssl: false` disables certificate validation altogether, leaving the connection vulnerable to on-network man-in-the-middle attacks. Passing your private Root CA's public `ca.crt` PEM builds an isolated TLS 1.2+ `ssl.SSLContext` inside Home Assistant (without modifying the host OS trust store), giving full cryptographic verification of your Raspberry Pi's identity.

### Command Debouncing for IR Transmissions

Because Mitsubishi IR frames transmit the complete HVAC state (power, mode, temperature, fan, and vanes) in a single infrared burst, automations that adjust multiple attributes in quick succession (e.g., setting HVAC mode, temperature, and fan speed) would otherwise trigger multiple back-to-back IR beeps. The integration debounces rapid attribute changes by `0.5s` and sends one consolidated IR frame.

### Managed HTTP Sessions & Timeouts

All requests reuse Home Assistant's shared `aiohttp` client session (`async_get_clientsession`) with a strict 10-second timeout, avoiding per-poll socket exhaustion and keeping polls non-blocking even if the Raspberry Pi is temporarily unreachable.

## License

MIT — see [LICENSE](LICENSE).
