# Scanner

`SenseidReaderScanner` looks for readers on four sources at once and keeps the list of the ones it sees.

| Source | Finds | How | Needs |
|---|---|---|---|
| `serial` | NUR (Sampo, Stix); KL-SBLE-LCR | USB ids of the serial ports (`SERIAL_RULES`), every second | `pyserial` (`senseid[discovery]`) |
| `pcsc` | ACR1552 | PC/SC reader names with `ACR1552` and `PICC`, every second | `pyscard` (`senseid[nfc]`) |
| `mdns` | Impinj Speedway and R700, ThingMagic M6 | mDNS `_http._tcp` service names | `zeroconf` (`senseid[discovery]`) |
| `wsd` | Zebra FX9600 / FX7500 | A WS-Discovery probe every 5 s | nothing |

A source whose dependency is missing stays off and logs once what to install. The RED4S is not found: connect it by
its port.

```python
from senseid.readers.scanner import ScannerEvent, SenseidReaderScanner

def changed(event, info):
    print(event.value, info.driver.value, info.connection_string)

scanner = SenseidReaderScanner(event_callback=changed, autostart=True)
...
scanner.stop()
```

## API

| | |
|---|---|
| `SenseidReaderScanner(notification_callback=None, autostart=False, event_callback=None, serial_rules=None, sources=('serial', 'pcsc', 'mdns', 'wsd'))` | `sources` picks the sources; `serial_rules` adds USB readers (below). |
| `start(reset=False)` | Starts (again, after a stop). `reset=True` forgets the readers seen, so every one is reported again. |
| `stop()` | Stops every source at once (a few hundredths of a second). No event arrives after it returns. |
| `get_readers()` / `readers` | The readers seen now, each once even if two sources see it. |
| `wait_for_reader_of_type(driver, timeout_s=-1)` | The first reader of that driver, waiting for one; `None` on timeout (`timeout_s <= 0`: no limit). |
| `with SenseidReaderScanner(...) as scanner:` | Starts, and stops at the end of the block. |

## Events

- `event_callback(event, info)` gets `ScannerEvent.ADDED` or `ScannerEvent.REMOVED` and the
  `SenseidReaderConnectionInfo`.
- A reader that changes (new IP, an R700 switched between IoT and LLRP mode) comes as `REMOVED` of the old one and
  `ADDED` of the new one.
- The 1.x `notification_callback(info)` is called on every event too, without saying which: reread `get_readers()`.
- Events come from one thread of the scanner (`senseid-scanner-events`), in order. A slow callback delays the next
  events but not the discovery. An exception in a callback is logged.
- The callback may call `stop()`.

## Sources

- **serial**: matches each serial port's USB vendor and product id, and for some readers the start of its USB serial
  number. On Windows, `pyserial` drops serial numbers with hyphens (`KL-SBLE-LCR-...`), so the scanner reads them
  from the registry. To find another USB reader:

  ```python
  from senseid.readers import SupportedSenseidReader
  from senseid.readers.scanner import SenseidReaderScanner, SerialRule

  scanner = SenseidReaderScanner(serial_rules=[SerialRule(SupportedSenseidReader.REDRCP, vid=0x1A86, pid=0x7523)])
  ```

  Use a VID:PID that only that reader has (or a `serial_prefix`): a generic USB-serial bridge would match any cable.
- **pcsc**: when the last smart card reader is unplugged, Windows stops the smart card service; the scanner takes that
  as "no readers", so the ACR1552 is removed.
- **mdns**: `SpeedwayR-...` is an Impinj Speedway (`IMPINJ_LLRP`); `impinj-...` is an R700, in IoT mode
  (`IMPINJ_IOT`) if its REST API answers and in LLRP mode otherwise; `ThingMagic Mercury...` is an M6
  (`THINGMAGIC_LLRP`). Readers are kept by service name, so a removal is seen even when the address record has expired.
  Without a network at start it retries every 10 s.
- **wsd**: a reader is one whose answer names RDMP (ISO 24791) or an FX model, or names Zebra and is not a printer. A
  reader that misses 3 probes in a row (about 15 s) is removed.

The sources can also be used one by one (`SerialPortScanner`, `PcscScanner`, `MulticastDnsServiceDiscoveryScanner`,
`WsDiscoveryScanner`), with `notification_callback` and `removal_callback`, `start()` and `stop()`.
