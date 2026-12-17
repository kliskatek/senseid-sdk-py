# Changelog

## 2.0.0 (not released yet)

A rework of the readers, the parsers and the scanner. The 1.x names and calls keep working; what changes for an app
is listed under **Changes that can affect you**.

### Changes that can affect you

- **`pip install senseid` installs only the parsers.** Each reader is an extra (`senseid[zebra]`, `[impinj]`,
  `[thingmagic]`, `[nur]`, `[redrcp]`, `[sble]`, `[nfc]`, `[discovery]`); `senseid[all]` installs everything, as
  1.x did. A driver whose extra is missing raises `ImportError` naming it. `usb-monitor` is no longer used.
- **Python 3.10 or later.**
- **Callbacks come from a thread of the SDK**, not from the driver's I/O thread, and no tag arrives after
  `stop_inventory_async()` or `disconnect()` returns. A callback that touched a GUI directly still needs to hand over
  to the GUI thread, as before.
- `connect()` returns `False` on failure (the reason in `last_error`) on every driver; some raised before.
- `create_SenseidReader()` raises on an unknown driver instead of returning `None`.
- Parsers never raise on odd input: a tag that cannot be decoded comes with `data=None` and the reason in the new
  `tag.status`. Before, some inputs raised and others gave made-up values (a CTN without probe gave a temperature).
- A BLE beacon that is not SenseID has its MAC as `id` (it was the whole beacon).
- The scanner reports a reader that changes (new IP, R700 switched between IoT and LLRP) as removed and added.

### Readers

- One base class for every driver except the KL-SBLE-LCR: states, one command at a time, delivery thread, power
  clamped to the reader's range, at least one antenna, settings applied while running (the LLRP readers and the R700
  restart the inventory), context manager.
- `error_callback` with `CONNECTION_LOST` on the Zebra (with `zebra-llrp` 0.7.1), NUR and RED4S (USB unplugged) and
  R700 (stream dropped); `resume_from_error()` on every driver.
- SENSEREAD reads 6 words of USER memory on every RAIN driver, which covers SenseRead and Farsens tags.
- R700 (IoT) in SENSEREAD: the read goes as one-shot tag accesses (`impinj-iot` 0.6.0), not embedded in the
  inventory. With the embedded read the R700 (firmware 10.3.0) stopped reading each SenseRead tag a few seconds
  after the start, until the inventory restarted.
- RED4S: in SENSEREAD mode SenseID tags are reported on every inventory, not only once; it can reconnect after a
  disconnect.
- M6: Tari 25 us by default (needed for SenseID tags); the socket is closed if connecting fails.
- ACR1552: no longer waits forever for a tag.
- The reader factory imports each driver with a plain import, so PyInstaller finds them.

### Parsers

- One schema and one decoder for the five definition files. New functions `parse_rain(epc, user_mem=None)`,
  `parse_ble(beacon, mac=None)`, `parse_nfc(ndef, uid=None)` and `senseread_read_plan()`.
- `tag.status` (`TagStatus`): `ok`, `not_senseid`, `unknown_type`, `unsupported_version`, `no_data`, `stale`,
  `bad_payload`, `out_of_range`, `no_probe`, `probe_short`, `invalid`.
- CTN: probe not connected or shorted gives `no_probe` / `probe_short`, not a temperature.
- CTN (SenseID, SenseRead and SenseBLE): decoded with the R-T table of the Eaton NRG1104F3950B1F probe (new
  transform `thermistor-table` in the definitions), not with the beta equation (3950 K, 10 k, 25 C), which was
  2.1 C off at -30 C, 0.5 C at 0 C and 0.8 C at 105 C, and exact only at 25 and 50 C. The calculated worst case of
  the SenseID and SenseRead CTN goes from 1.21 to 1.05 C between 0 and 70 C and from 2.99 to 2.01 C between -30
  and 105 C; that of the SenseBLE CTN, from 2.24 to 2.07 C and from 4.36 to 3.54 C. At 25 C it does not change.
- BLE: recognised by its advertising structures (local name `KL` and manufacturer data), in any order, as the SenseBLE
  app does.
- BLE: a type can have a layout per beacon version (`data_def_versions` in the definitions). EVAL-SBLE-ACC version 3
  carries X, Y and Z in mg (rev 3 firmware at ±16 g, IN100 burned since 17-dic-2026); version 2, the boards burned
  before, stays the raw register at ±2 g.
- `uint8` / `int8`, `valid_range` and `sentinels` in every family; the 1.x classes support `from_dict` / `from_json`.
- SenseNFC: temperatures below 0 C. The temperature is `int16` in the definitions, and NDEF and BULK values of a
  signed channel are read as two's complement: BULK samples and the NDEF of firmware before 17-dic-2026 (which wrote
  -5.00 C as `65036`) gave 650.36 C. The current firmware writes `-0500`.

### Scanner

- `event_callback(event, info)` with `ScannerEvent.ADDED` / `REMOVED`, from a thread of the scanner, in order.
- `stop()` stops every source at once, in a few hundredths of a second (1-3 s before), and no event arrives after.
- USB serial with `pyserial` on every system (no WMI: no more errors after resuming from sleep); on Windows, serial
  numbers with hyphens are read from the registry. Linux ports come as `/dev/tty...`. `serial_rules=` adds readers.
- The ACR1552 is removed when unplugged (Windows stops the smart card service with the last reader).
- mDNS: removals are seen even when the address record has expired; IP and mode changes are reported; Zeroconf is
  closed on stop.
- WS-Discovery: a Zebra that stops answering is removed after about 15 s; Zebra printers are no longer taken for
  readers.
- `wait_for_reader_of_type` waits without polling; `with SenseidReaderScanner() as scanner:`; `sources=` picks the
  sources.

### Packaging

- Project URLs point to the public repository; the wheel no longer carries `definitions/.git`; the license holder is
  Kliskatek S.L.; `senseid.__version__`.
- New examples (`parse_tags.py`, `inventory.py`, `scan_readers.py`) that run with `pip install senseid[...]`, and
  documentation in `documentation/`.

## 1.7.3 and earlier

See the git history.
