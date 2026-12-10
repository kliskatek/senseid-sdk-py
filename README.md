# senseid

[![PyPI - Version](https://img.shields.io/pypi/v/senseid.svg)](https://pypi.org/project/senseid)
[![PyPI - Python Version](https://img.shields.io/pypi/pyversions/senseid.svg)](https://pypi.org/project/senseid)

Python SDK for SenseID smart sensor tags. Parse sensor data from RAIN RFID, BLE, and NFC tags, and control supported reader devices through a unified interface.

## Features

- **Multi-technology parsing**: Decode SenseID sensor data from RAIN (UHF RFID), BLE beacons, and NFC tags
- **Unified reader interface**: Control different RFID/NFC readers through a single API
- **Auto-discovery**: Scan for supported readers via serial port, mDNS, and PC/SC
- **YAML-driven definitions**: Tag types and sensor calibration defined in YAML files
- **Sensor data extraction**: Temperature, humidity, and other magnitudes with automatic calibration

## Supported Readers

| Reader | Driver | Interface |
|--------|--------|-----------|
| Impinj R700 | `IMPINJ_IOT` | REST API (IoT Device Interface) |
| Impinj Speedway R420/R220/R120, R700 in LLRP mode | `IMPINJ_LLRP` | LLRP |
| Zebra FX9600 / FX7500 | `ZEBRA_LLRP` | LLRP |
| ThingMagic Mercury6 (M6) | `THINGMAGIC_LLRP` | LLRP (own client, no sllurp) |
| NordicID Sampoo / Stix | `NURAPY` | NUR API |
| Phychips RED4S | `REDRCP` | RedRCP (serial) |
| ACS ACR1552 | `ACR1552` | PC/SC (NFC) |
| Kliskatek BLE Reader | `KLSBLELCR` | BLE |

In SENSEREAD mode every RAIN driver adds one embedded Read of 6 words from USER 0x100: enough for the SenseRead
datagrams (2 words AT/CTN, 3 RHAT, 4 ACC/MGF) and for the Farsens tags (6), and each parser takes only its own bytes.
Reading past a tag's datagram does no harm on the R700 or the M6 (EVAL-SREAD-RHAT read with 3, 4 and 6 words, no
failed reads, same data rate; 10-dic-2026).

### ThingMagic Mercury6 (M6)

Found by mDNS (it announces itself as `ThingMagic Mercury 6 (m6-xxxxxx)`). Tested on firmware 4.19.4.3, region
EU3 (ETSI 302 208), with SENSEID and SENSEREAD (inventory plus Read of USER 0x100) tags.

- The M6 does not detect every antenna, and with antenna detection on it transmits on no port at all: 0 tags and
  no error. The driver turns detection off while connected and back on when it disconnects, so **enable only the
  ports that have an antenna** (the default is port 1).
- Defaults: RF mode 1 (Miller 4, 250 kHz), Tari 25 us, the reader's power, session S1 with target AB. With target A
  a tag that stays energized is read once and then never again.
- **Tari 25 us is needed for SenseID.** The M6 reads SenseID tags with the alternating-TRext firmware
  (EVAL-SID-RHAT fw 2) only with Tari 25 us. With 12.5 us it does not read them, and the tag stays hung (no answer at
  any Tari) until it loses power. Tested 10-dic-2026 on firmware 4.19.4.3.
- SenseRead tags are read with Tari 25 us and with 12.5 us (EVAL-SREAD-RHAT, 10-dic-2026): about 14 reads/s, every
  Read ok, but only about 1 in 3 carries a valid datagram. The rest come back as zeros by design: the tag arms its
  SPI only after a fresh sample and with enough energy, so it never sends old data. The parser gives those reads
  without data; discard them.
- The settings the driver changes (antenna configuration, target, antenna detection) are put back on disconnect.
- Example: `python -m examples.run_thingmagic <ip> [seconds] [ports]` from the repo root.

## Installation

```console
pip install senseid
```

## Quick Start

### Parse a RAIN RFID tag

```python
from senseid.parsers.rain import SenseidRainTag

tag = SenseidRainTag('000000F1D301010000012301')
print(tag.name)          # Tag model name
print(tag.sn)            # Serial number
for d in tag.data:
    print(f"{d.magnitude}: {d.value} {d.unit_short}")
```

### Scan for readers and run inventory

```python
from senseid.parsers import SenseidTag
from senseid.readers import SupportedSenseidReader, create_SenseidReader
from senseid.readers.scanner import SenseidReaderScanner

scanner = SenseidReaderScanner(autostart=True)
connection_info = scanner.wait_for_reader_of_type(SupportedSenseidReader.IMPINJ_IOT, timeout_s=10)
scanner.stop()

if connection_info is None:
    print('No reader found')
    exit()

reader = create_SenseidReader(connection_info)
reader.connect(connection_info.connection_string)

def on_tag(tag: SenseidTag):
    print(f"{tag.name} | SN: {tag.sn} | {tag.data}")

reader.start_inventory_async(notification_callback=on_tag)
input("Press Enter to stop...")
reader.stop_inventory_async()
reader.disconnect()
```

## API Reference

### Parsers

#### `SenseidRainTag(epc: str | bytearray)`

Parses a RAIN RFID EPC into a `SenseidTag` with decoded sensor data. Accepts hex string or bytearray.

#### `SenseidBleTag(beacon: str | bytearray)`

Parses a BLE advertisement payload into a `SenseidTag`.

#### `parse_nfc_ndef(ndef_data: bytearray, uid: str) -> (SenseidTag, type_id)`

Parses NFC NDEF data into a `SenseidTag`.

### `SenseidTag`

| Field | Type | Description |
|-------|------|-------------|
| `technology` | `SenseidTechnologies` | `RAIN`, `BLE`, or `NFC` |
| `id` | `str` | Tag identifier (EPC hex, BLE MAC, NFC UID) |
| `name` | `str` | Tag model name |
| `description` | `str` | Tag description |
| `sn` | `int` | Serial number |
| `fw_version` | `int` | Firmware version |
| `data` | `list[SenseidData]` | Parsed sensor measurements |
| `timestamp` | `datetime` | Read timestamp |

### `SenseidData`

| Field | Type | Description |
|-------|------|-------------|
| `magnitude` | `str` | Measurement name (e.g. "Temperature") |
| `magnitude_short` | `str` | Short name (e.g. "Temp") |
| `unit_long` | `str` | Unit name (e.g. "Celsius") |
| `unit_short` | `str` | Unit symbol (e.g. "C") |
| `value` | `float` | Calibrated value |

### Readers

#### `SenseidReaderScanner`

| Method | Description |
|--------|-------------|
| `start()` | Start scanning for readers (serial, mDNS, PC/SC) |
| `stop()` | Stop scanning |
| `get_readers()` | Get list of discovered readers |
| `wait_for_reader_of_type(type, timeout_s)` | Block until a reader of the given type is found |

#### `SenseidReader`

| Method | Description |
|--------|-------------|
| `connect(connection_string)` | Connect to reader |
| `disconnect()` | Disconnect |
| `get_details()` | Get model, region, firmware, antenna count, power limits |
| `get_tx_power()` / `set_tx_power(dbm)` | Get/set TX power in dBm |
| `get_antenna_config()` / `set_antenna_config(list[bool])` | Get/set active antennas |
| `start_inventory_async(callback)` | Start inventory with tag notification callback |
| `stop_inventory_async()` | Stop inventory |

## License

`senseid` is distributed under the terms of the [MIT](https://spdx.org/licenses/MIT.html) license.
