# senseid

[![PyPI - Version](https://img.shields.io/pypi/v/senseid.svg)](https://pypi.org/project/senseid)
[![PyPI - Python Version](https://img.shields.io/pypi/pyversions/senseid.svg)](https://pypi.org/project/senseid)

Python SDK for the Kliskatek SenseID battery-free sensor tags (temperature, humidity, acceleration, magnetic field...).
It decodes what the tags send over RAIN RFID (UHF), BLE and NFC, and drives the supported readers through one API.

- **Parsers**: SenseID (data in the EPC), SenseRead and Farsens (data in USER memory), SenseBLE beacons and SenseNFC.
  They never raise on odd input: you get the tag, with `data=None` and the reason in `tag.status`.
- **Readers**: Impinj R700 and Speedway, Zebra FX9600/FX7500, ThingMagic M6, Nordic ID NUR, Phychips RED4S,
  Kliskatek KL-SBLE-LCR (BLE) and ACS ACR1552 (NFC), all with the same methods and callbacks.
- **Scanner**: finds readers on USB, PC/SC and the network, and reports when they appear and disappear.

## Installation

Python 3.10 or later. `pip install senseid` installs only the parsers. Each reader is an extra:

```console
pip install senseid                    # parsers only
pip install "senseid[zebra]"           # one reader
pip install "senseid[nur,discovery]"   # a reader and the scanner
pip install "senseid[all]"             # everything
```

| Extra | Brings |
|---|---|
| `zebra` | Zebra FX9600 / FX7500 (`zebra-llrp`) |
| `impinj` | Impinj R700 in IoT mode and Speedway / R700 in LLRP mode (`impinj-iot`, `impinj-llrp`) |
| `thingmagic` | ThingMagic M6 (nothing more: the driver is part of the SDK) |
| `nur` | Nordic ID NUR readers: Sampo, Stix (`nurapy`) |
| `redrcp` | Phychips RED4S (`redrcp`) |
| `sble` | Kliskatek KL-SBLE-LCR, the SenseBLE reader (`driver-sble-py-klsblelcf`) |
| `nfc` | ACS ACR1552 and the PC/SC part of the scanner (`driver-snfc-py-acr1552`, `pyscard`) |
| `discovery` | The scanner's network (mDNS) and USB serial sources (`zeroconf`, `pyserial`) |
| `all` | All of the above |

Using a reader whose extra is missing raises an `ImportError` that names the extra to install.

## Decode a tag

```python
from senseid.parsers import parse_rain, parse_ble, parse_nfc

tag = parse_rain('000000F1D3050100A1B29411D204')            # SenseID: the reading is in the EPC
print(tag.name, tag.sn, tag.status)                          # EVAL-SID-RHAT 41394 ok
for d in tag.data:
    print(d.magnitude, d.value, d.unit_short)                # Humidity 45.0 %  /  Temperature 12.34 C

tag = parse_rain('000000F1D305FF0000000001', user_mem='019411D204000000')    # SenseRead: EPC + USER memory
tag = parse_ble('F44C9252C6FD03094B4C09FFFFFF050275307530')                   # MAC + advertising data
tag = parse_nfc(ndef, uid='04AABBCCDD')         # ndef: the NDEF message read from a SenseNFC tag (bytes or hex)
```

`tag.status` says why a tag has no data: `not_senseid`, `unknown_type`, `unsupported_version`, `no_data` (a
SenseRead tag read without its USER memory), `stale` (no fresh sample yet), `bad_payload`, `out_of_range`,
`no_probe` / `probe_short` (CTN thermistor), `invalid`. See [Parsers](https://github.com/kliskatek/senseid-sdk-py/blob/main/documentation/parsers.md).

## Read tags with a reader

```python
import time
from senseid.readers import SupportedSenseidReader, create_SenseidReader
from senseid.readers.scanner import SenseidReaderScanner

with SenseidReaderScanner() as scanner:                      # needs senseid[discovery]
    info = scanner.wait_for_reader_of_type(SupportedSenseidReader.ZEBRA_LLRP, timeout_s=10)
if info is None:
    raise SystemExit('no reader found')

with create_SenseidReader(info) as reader:                   # disconnects at the end
    if not reader.connect(info.connection_string):
        raise SystemExit(reader.last_error)
    reader.set_tx_power(27)                                  # dBm, clamped to the reader's range
    reader.set_antenna_config([True, False, False, False])   # port 1 only
    reader.start_inventory_async(
        lambda tag: print(tag.id, tag.name, tag.data),
        error_callback=lambda error: print('reader error:', error))
    time.sleep(10)
    reader.stop_inventory_async()                            # no tag arrives after this returns
```

The callbacks are called from a thread of the SDK, one at a time, never from the thread that talks to the reader: a
slow callback does not hold the reader up. `connect()` returns `False` with the reason in `reader.last_error`, and a
lost connection goes to the `error_callback` as `CONNECTION_LOST`; `reader.resume_from_error()` reconnects and
starts again. Details in [Readers](https://github.com/kliskatek/senseid-sdk-py/blob/main/documentation/readers.md).

## Supported readers

| Reader | Driver | Extra | Connection string | Modes | Found by the scanner |
|---|---|---|---|---|---|
| Impinj R700 (IoT mode) | `IMPINJ_IOT` | `impinj` | IP | SENSEID, SENSEREAD | mDNS |
| Impinj Speedway R120/R220/R420, R700 in LLRP mode | `IMPINJ_LLRP` | `impinj` | IP | SENSEID, SENSEREAD | mDNS |
| Zebra FX9600 / FX7500 | `ZEBRA_LLRP` | `zebra` | IP | SENSEID, SENSEREAD | WS-Discovery |
| ThingMagic Mercury6 (M6) | `THINGMAGIC_LLRP` | `thingmagic` | IP | SENSEID, SENSEREAD | mDNS |
| Nordic ID Sampo / Stix | `NURAPY` | `nur` | serial port | SENSEID, SENSEREAD | USB |
| Phychips RED4S | `REDRCP` | `redrcp` | serial port | SENSEID, SENSEREAD | no: give its port |
| Kliskatek KL-SBLE-LCR (BLE) | `KLSBLELCR` | `sble` | serial port | - | USB |
| ACS ACR1552 (NFC) | `ACR1552` | `nfc` | PC/SC reader name | NDEF, BULK | PC/SC |

**Modes** (`reader.set_mode(...)`): `SENSEID` only inventories, enough for the SenseID tags. `SENSEREAD` also reads
6 words of USER memory with each inventory, for the SenseRead and Farsens tags (SenseID tags keep working). Some
readers have their own notes (antennas, Tari, power): see [Readers](https://github.com/kliskatek/senseid-sdk-py/blob/main/documentation/readers.md).

## Find readers

```python
from senseid.readers.scanner import ScannerEvent, SenseidReaderScanner

def changed(event, info):                                    # from the scanner's own thread
    print(event.value, info.driver.value, info.connection_string)

with SenseidReaderScanner(event_callback=changed) as scanner:
    input('Press Enter to stop\n')
    print(scanner.get_readers())
```

See [Scanner](https://github.com/kliskatek/senseid-sdk-py/blob/main/documentation/scanner.md) for each source and
how to add a USB reader.

## Examples

In [`examples/`](https://github.com/kliskatek/senseid-sdk-py/tree/main/examples):

- `parse_tags.py`: decode each family without a reader.
- `inventory.py`: inventory with any reader, e.g. `python examples/inventory.py NURAPY COM6 --mode SENSEREAD`.
- `scan_readers.py`: show the readers that appear and disappear.
- `discover_mdns.py`: list every mDNS service on the network.

## Upgrading from 1.x

- `pip install senseid` no longer installs the readers: use `senseid[all]`, or the extras you need.
- Python 3.10 or later.
- The 1.x classes and calls still work (`SenseidRainTag`, `SenseidBleTag`, `create_SenseidReader`,
  `SenseidReaderScanner(notification_callback=...)`...). The changes in behaviour are in the
  [CHANGELOG](https://github.com/kliskatek/senseid-sdk-py/blob/main/CHANGELOG.md).

## License

`senseid` is distributed under the terms of the [MIT](https://spdx.org/licenses/MIT.html) license.
