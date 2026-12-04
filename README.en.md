# KFBG Reservoir Monitoring

Version **v1.0.3** · [香港繁體中文](README.md)

Source snapshot of the test platform, LoRa API monitor, measurement collector and accessory connectivity recorder. Publishing this repository does not deploy changes to an existing installation.

## Features

- R3 / R6 overview, level and flow trends, history, reports and reservoir settings.
- Independent reading freshness for level and flow; a valid zero flow remains a successful reading.
- Physical SOS state, press count and recent events. Releasing the button returns to standby.
- Base connection, Nodes, Relays, sensors and SOS connectivity with last contact times.
- Outage / reading-interruption and recovery reports, filters, CSV and XLSX exports.
- Unconfirmed reporting intervals remain unknown for stale Node / Relay contact. Platform thresholds never change device reporting intervals.
- Unknown monitoring gaps are excluded from observed interruption duration. A reading interruption is not proof of device power loss.

## Layout

`platform/` contains the FastAPI web app and UI. `monitor/` reads the Base API every five seconds and publishes a credential-free snapshot. `collector/` forwards completed samples every 30 seconds using a durable deduplicated queue. `recorder/` persists observed connectivity in a separate SQLite database. `deployment/` contains service templates; `tests/` uses temporary databases and synthetic fixtures.

## Local start

Use Python 3.12 or a compatible version. From the repository root:

```sh
python -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements-dev.txt
cp platform/config.yaml.example platform/config.yaml
```

On Windows, activate with `.venv\Scripts\Activate.ps1` and copy the configuration using `Copy-Item`. Fill in a unique administrator login, random session signing key and gateway token in `platform/config.yaml`. Never commit those real values.

```sh
python -m uvicorn app:app --app-dir platform --host 127.0.0.1 --port 18095
```

Open `http://127.0.0.1:18095`. On a new empty database, the existing application creates explicitly marked demo data. Demo values are not field measurements. Existing accounts, calibration and measurement databases are not included in this release.

## LoRa integration and deployment

See the bilingual [deployment guide](deployment/README.md). Tokens stay in private files on the runtime host. Keep the Base console running with Local REST API enabled. Existing reverse SSH tunnel configuration is independent; this repository does not install or modify Base services.

The collector reads completed samples and does not initiate physical sampling. Configure acquisition intervals in the Base console / field devices. If sensors are recreated in the console, verify their new sensor IDs, Node and reservoir mappings.

## Tests

```sh
python -m unittest discover -s tests -p 'test_*.py' -v
npm install
npx playwright install chromium
npm run test:ui
```

Browser tests use mocked endpoints and never connect to Base. Set `BROWSER_EXECUTABLE` for an existing Chromium / Chrome, or `PLAYWRIGHT_MODULE_PATH` for an existing Playwright installation. Generated QA images and results go to ignored `qa/`.

## Release scope

`v1.0.3` retains the v1.0.1 functional baseline and v1.0.2 production support, uses a direct Base-to-production connection and retires test receivers. Token synchronization is a per-installation operation; token values are never part of a release. See [CHANGELOG.md](CHANGELOG.md). `SOURCE_MANIFEST.json` records release source SHA-256 hashes. `VERSION` and the Git tag identify the release.
