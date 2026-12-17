# Parsers

`pip install senseid` is enough: the parsers need no reader. They accept hex strings or bytes, and **never raise on
odd input**: the tag comes with `data=None` and the reason in `tag.status`.

```python
from senseid.parsers import parse_rain, parse_ble, parse_nfc, senseread_read_plan, TagStatus
```

| Function | Input | Gives |
|---|---|---|
| `parse_rain(epc, user_mem=None)` | The EPC and, for SenseRead and Farsens tags, the USER memory read with it | `SenseidTag`; `None` only if the EPC is not hex |
| `senseread_read_plan()` | | The USER memory read that SENSEREAD needs: `{'memory_bank': 'user', 'word_offset': 256, 'word_count': 6}` |
| `parse_ble(beacon, mac=None)` | The beacon as the KL-SBLE-LCR hands it over (MAC + advertising data), or the advertising data and the MAC apart | `SenseidTag`; `None` only if not hex |
| `parse_nfc(ndef, uid=None)` | The NDEF message read from a SenseNFC tag | `SenseidTag` |
| `parse_nfc_ndef(ndef, uid=None)` | Same | `(SenseidTag, type_id)`; the type id is needed for BULK samples |
| `parse_nfc_bulk_sample(raw_values, sample_index, type_id, uid=None)` | One sample of the BULK buffer | `SenseidTag`; `None` for an unknown type |

`parse_rain` decides the family by the EPC: Farsens PEN `00 00 00 A9 3C`, Kliskatek PEN `00 00 00 F1 D3` with `0xFF`
in byte 6 (SenseRead), Kliskatek PEN otherwise (SenseID), anything else a plain RAIN tag. A BLE beacon is SenseID when
it carries the local name `KL` and manufacturer data of company `0xFFFF`, in any order, as the SenseBLE app decides.

The 1.x classes still work and give the same fields: `SenseidRainTag(epc)`, `SenseidSenseReadTag(epc, user_mem_hex)`,
`SenseidFarsensTag(epc, user_mem_hex)`, `SenseidBleTag(beacon)` (in `senseid.parsers.rain`, `.senseread`, `.farsens`,
`.ble`). Unlike the functions above, they raise `TypeError`/`ValueError` when the input is not hex.

## SenseidTag

| Field | Type | |
|---|---|---|
| `technology` | `SenseidTechnologies` | `RAIN`, `BLE` or `NFC` |
| `id` | `str` | EPC (hex), BLE MAC (`AA:BB:...`) or NFC UID |
| `name`, `description` | `str` | Tag model, e.g. `EVAL-SID-RHAT` |
| `sn` | `int` | Serial number |
| `fw_version` | `int` | Tag firmware |
| `data` | `list[SenseidData]` or `None` | The readings, only when `status` is `ok` |
| `status` | `TagStatus` | Why there is data or not (below) |
| `timestamp` | `datetime` | When it was parsed |
| `datasheet_url`, `store_url` | `str` | From the definitions |

`SenseidData`: `magnitude` (e.g. `Temperature`), `magnitude_short` (`T`), `unit_long` (`Celsius`), `unit_short`
(`C`), `value` (in units).

Tags convert with `to_dict()` / `to_json()` and back with `SenseidTag.from_dict()` / `from_json()`.

## TagStatus

A `str` enum: `tag.status == 'no_probe'` works, and it serialises as its value.

| Status | Meaning |
|---|---|
| `ok` | Data decoded. |
| `not_senseid` | A plain RAIN, BLE or NFC tag: no Kliskatek sensor data. |
| `unknown_type` | A Kliskatek tag of a type the definitions do not have (a newer SDK may). |
| `unsupported_version` | Tag firmware older than the definitions support (SenseBLE fw 1). |
| `no_data` | A SenseRead or Farsens tag read without its USER memory: use SENSEREAD mode. |
| `stale` | The tag had no fresh sample yet (SenseRead answers zeros by design). Discard the read. |
| `bad_payload` | Fewer bytes or values than the type needs. |
| `out_of_range` | A value outside the valid range of its channel. |
| `no_probe` / `probe_short` | CTN: the NTC probe is not connected (raw 4095) or is shorted (raw 0). |
| `invalid` | The raw value cannot be converted (NaN, a resistance of 0...). |

The names shared with the SenseBLE Android app mean the same there.

## Definitions

What each tag type sends, and how to turn it into units, is in YAML files: `src/senseid/definitions/`, the
[`senseid-sdk-definitions`](https://github.com/kliskatek/senseid-sdk-definitions) repository as a git submodule (clone
with `--recursive`). The schema is described in `senseid/parsers/definitions.py`; in short:

| File | Family | Family keys |
|---|---|---|
| `senseid_rain.yaml` | SenseID RAIN, data in the EPC | `pen_header` |
| `senseid_senseread.yaml` | SenseRead RAIN, data in USER memory | `pen_header`, `epc_family_marker`, `memory_bank`, `word_offset`, `word_count`, `skip_when` |
| `senseid_farsens.yaml` | Farsens RAIN, data in USER memory | `pen_header`, `memory_bank`, `word_offset`, `word_count`, `preamble`, `data_index` |
| `senseid_ble.yaml` | SenseBLE beacons | `local_name`, `min_fw_version` |
| `senseid_nfc.yaml` | SenseNFC | `default_type` |

Each type has `name`, `description`, `fw_versions`, `datasheet_url`, `store_url` and its channels (`data_def`):

| Channel key | |
|---|---|
| `magnitude`, `magnitude_short`, `unit_long`, `unit_short` | Names and units |
| `type` | `uint8`, `int8`, `uint16`, `int16` (little-endian), `uint16be`, `int16be`, `float`, `padding` |
| `transform`, `coefficients` | `none`; `linear` (`c0 + c1 * raw`); `thermistor-beta` (`[beta, R0, T0]`); `thermistor-table` (`[T first, step, R0, R1, ... Rn]`: the probe's R-T table, ohms strictly decreasing; between two points, the beta equation through them); `ldr`. In the two thermistor transforms raw is the 12-bit ADC code of a 10 k half bridge, or ohms if `float` |
| `valid_range: [min, max]` | Optional: a value outside gives `out_of_range` |
| `sentinels: {raw: status}` | Optional: raw codes that mean a state, e.g. `4095: no_probe` |

A type with a mistake is left out (the rest still load) and the reason is logged and kept in the definition's
`warnings`; unknown keys are reported the same way. The tests check that the shipped files have no warnings.

`senseid_ble.yaml` is also compiled into the SenseBLE Android app: in that file only add keys, never rename or remove
the ones the app reads, and use only the types and transforms it knows (`BLE_APP_TYPES`, `BLE_APP_TRANSFORMS` in
`definitions.py`).

The CTN (`0x06`, SenseID, SenseRead and SenseBLE) is decoded with the R-T table of its probe, the Eaton
NRG1104F3950B1F (`thermistor-table`, from -40 to 105 C). Up to 1.x it was the beta equation with 3950 K, 10 k
and 25 C, which is still the formula of the datasheets and is up to 2.1 C away from the table at -30 C.
