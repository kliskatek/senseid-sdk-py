# Readers

Every reader is a `SenseidReader` (`senseid/readers/base.py`) and has the same methods. Make one with
`create_SenseidReader(info)`, where `info` is a `SenseidReaderConnectionInfo` (from the scanner or written by hand)
or just the driver.

```python
from senseid.readers import SenseidReaderConnectionInfo, SupportedSenseidReader, create_SenseidReader

info = SenseidReaderConnectionInfo(driver=SupportedSenseidReader.NURAPY, connection_string='COM6')
reader = create_SenseidReader(info)
```

A driver whose extra is not installed raises `ImportError` naming it (`pip install "senseid[nur]"`).

## Lifecycle

| Call | What it does |
|---|---|
| `connect(connection_string) -> bool` | Connects and reads the details. `False` on failure, with the reason in `last_error`. Connecting again disconnects first. |
| `start_inventory_async(notification_callback, error_callback=None) -> bool` | Starts inventorying. If it is already running, only the callbacks change. `False` if the reader refused (`last_error`). |
| `stop_inventory_async() -> bool` | Stops. When it returns, the tag callback will not be called again. |
| `disconnect()` | Stops if needed and closes. Safe to call when not connected. |
| `resume_from_error() -> bool` | After an error: reconnects with the same settings and starts again. |
| `with reader:` | Disconnects at the end of the block, also on an exception. |

`reader.state` is `DISCONNECTED`, `CONNECTED`, `RUNNING` or `ERROR`; `is_connected()` and `is_running()` read it.
Every call can be repeated (stopping twice, disconnecting when not connected), and the commands to the reader run one
at a time: a call that waits more than 20 s for another raises `SenseidReaderError(BUSY)`.

## Callbacks and threads

- Tags and errors are handed to the app **from a thread of the SDK** (`senseid-<Driver>-delivery`), one at a time,
  through a queue. The thread that talks to the reader never runs app code, so a slow callback does not hold the
  reader up, and stop and disconnect always get the reader's answer.
- **No tag arrives after `stop_inventory_async()` or `disconnect()` returns.** Tags still queued are dropped, and a
  callback already running is waited for (up to 2 s).
- An exception in a callback is logged and delivery goes on.
- If the app falls far behind (10 000 tags queued), new tags are dropped until it catches up, with a warning in the
  log.
- The callbacks may call the reader (stop it, for instance).
- GUI apps: hand the tag to the GUI thread from the callback (a queue, `call_soon_threadsafe`...).

## Errors

The `error_callback` receives a `SenseidReaderError` with `error_type` and `message`:

| `error_type` | When |
|---|---|
| `CONNECTION_LOST` | The reader stopped answering or the link dropped (network, USB unplugged). The reader goes to `ERROR`. |
| `NFC_TAG_COMMS_ERROR` | ACR1552: the tag stopped answering (taken off the reader). `resume_from_error()` reports `NFC_RECOVERED` once the tag is back, or this error again. |

Commands raise `SenseidReaderError` with `NOT_CONNECTED` (not connected) or `BUSY` (see above).
After `CONNECTION_LOST`, `resume_from_error()` reconnects and restarts; if that fails it reports the error again, so
the app can keep offering to resume.

## Settings

| Call | Notes |
|---|---|
| `get_details()` | `SenseidReaderDetails`: model, region, firmware, serial number, antenna count, tx power range, technology. |
| `get_tx_power()` / `set_tx_power(dbm)` | Values outside the reader's range are clamped (with a warning). |
| `get_antenna_config()` / `set_antenna_config([bool, ...])` | Index 0 is port 1. At least one stays enabled (port 1 if none). |
| `get_supported_modes()` / `get_mode()` / `set_mode(mode)` | `SenseidReaderMode` or its name. |

Settings apply right away, also while running. The LLRP readers and the R700 take power, antennas and mode only when
an inventory starts, so the SDK restarts the inventory to apply them.

## Modes: SENSEID and SENSEREAD

- `SENSEID` (default on RAIN readers): inventory only. Enough for SenseID tags, whose reading is in the EPC.
- `SENSEREAD`: each inventory also reads **6 words of USER memory from word 0x100** (`senseread_read_plan()`). That
  covers the SenseRead datagrams (2 words AT/CTN, 3 RHAT, 4 ACC/MGF) and the Farsens ones (6); each parser takes only
  its own bytes. Reading past a tag's datagram does no harm (checked on the R700 and the M6 with an EVAL-SREAD-RHAT:
  same read rate with 3, 4 and 6 words).
- In both modes each read is decoded by its EPC: Farsens PEN (`00 00 00 A9 3C`) → Farsens; Kliskatek PEN
  (`00 00 00 F1 D3`) with `0xFF` in byte 6 → SenseRead; Kliskatek PEN otherwise → SenseID; anything else → a plain
  RAIN tag (`status=not_senseid`). In SENSEID mode a SenseRead or Farsens tag comes with `status=no_data`.
- SenseRead tags answer the Read with zeros when they have no fresh sample (by design, so that they never send old
  data): those reads come with `status=stale`. With the M6, about 1 read in 3 has data.
- `NDEF` and `BULK` are the ACR1552 modes (below).

## Reader notes

### Impinj R700 (`IMPINJ_IOT`)

REST API of the IoT Device Interface. The connection string is the IP; `username` and `password` in the connection
info, if they are not the reader's defaults. The reader must be in IoT mode; in LLRP mode use `IMPINJ_LLRP` (the
scanner tells them apart). If the tag stream drops, the driver reports `CONNECTION_LOST`.

In SENSEREAD the USER read goes as one-shot tag accesses, one per singulation, which `impinj-iot` (0.6.0 or later)
keeps queued while the inventory runs. It is not embedded in the inventory because, with the embedded read, the R700
(firmware 10.3.0) stops reading each SenseRead tag 2-10 s after the start: it still inventories the tag, without the
data, until the inventory restarts.

### Impinj Speedway and R700 in LLRP mode (`IMPINJ_LLRP`), Zebra FX9600 / FX7500 (`ZEBRA_LLRP`)

LLRP on sllurp. One LLRP client at a time per reader.

### ThingMagic Mercury6 (`THINGMAGIC_LLRP`)

An LLRP client of the SDK itself (no sllurp). Tested on firmware 4.19.4.3, region EU3.

- The M6 does not detect every antenna, and with antenna detection on it transmits on no port at all: 0 tags and no
  error. The driver turns detection off while connected and back on when it disconnects, so **enable only the ports
  that have an antenna** (default: port 1).
- Defaults: RF mode 1 (Miller 4, 250 kHz), Tari 25 us, the reader's power, session S1 with target AB. With target A a
  tag that stays powered is read once and then never again.
- **Tari 25 us is needed for SenseID.** With 12.5 us the M6 does not read SenseID tags (EVAL-SID-RHAT fw 2), and the
  tag stays hung until it loses power. SenseRead tags are read with both.
- The settings the driver changes (antenna configuration, target, antenna detection) are put back on disconnect.

### Nordic ID NUR (`NURAPY`)

USB serial (Sampo, Stix). The connection string is the serial port.

### Phychips RED4S (`REDRCP`)

USB serial. The scanner does not find it: give its port. The RED4S has no embedded read, so SENSEREAD alternates a
short inventory with an explicit Read of each SenseRead or Farsens tag; SenseID tags are reported on every inventory.

### Kliskatek KL-SBLE-LCR (`KLSBLELCR`)

The SenseBLE reader: it powers the tags by UHF and receives their BLE beacons, over USB serial. Tags come as
`SenseidBleTag` with the MAC as id. This driver has not moved to the base class yet: see
[`klsblelcr-pendiente.md`](klsblelcr-pendiente.md) (in Spanish).

### ACS ACR1552 (`ACR1552`)

NFC over PC/SC; the connection string is the PC/SC reader name (the `PICC` interface). No tx power nor antennas.

- `NDEF` (default): polls for a tag and parses its NDEF message.
- `BULK`: switches the tag firmware to bulk sampling and hands over each sample of its buffer as it is written.

## Writing a driver

A driver subclasses `SenseidReader` and implements only what talks to its reader: `_connect`, `_disconnect`,
`_read_details`, `_start`, `_stop`, `_get_tx_power` / `_set_tx_power`, `_get_antenna_config` /
`_set_antenna_config` and `_apply_mode`. It hands tags over with `_deliver_rain(epc, user_mem, ...)` or `_deliver(tag)`
from whatever thread receives them, and reports a lost link with `_report_error(...)`. The base class does the rest
(states, locking, delivery thread, validation). `tests/test_reader_base.py` has a complete fake driver.
