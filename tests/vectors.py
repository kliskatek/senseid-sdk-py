"""Parser test vectors: one set of inputs per tag type, built from the YAML definitions.

`golden_cases()` covers the inputs every parser must keep decoding exactly as `main` did before the rework (1.7.3 plus the unpublished BLE v2 format); the expected results
live in `golden_parsers.json` (regenerate with `python tests/make_golden.py` only when a change is intended).

Layouts (see `src/senseid/definitions/*.yaml`):
- SenseID RAIN EPC: PEN header (5) + type (1) + fw (1) + SN (3) + data (little-endian).
- SenseRead EPC: PEN header (5) + type (1) + 0xFF marker (1) + SN (5); USER memory: fw (1) + data (LE) + QoS byte.
- Farsens EPC: Farsens PEN (5) + product id (5) + ...; USER memory: preamble 0xAA + fw (1) + data (LE).
- BLE beacon (as the readers hand it over): MAC (6) + AD local name `03 09 'K' 'L'` + AD manufacturer
  `len FF FF FF` + type (1) + fw (1) + data (per type, LE or BE).
- NFC: NDEF URI record whose fragment carries the comma-separated raw values.
"""
import struct

import yaml
from importlib.resources import files

DEFS = files('senseid').joinpath('definitions')


def _load(name):
    return yaml.safe_load(DEFS.joinpath(name).read_text(encoding='utf-8'))


RAIN = _load('senseid_rain.yaml')
SREAD = _load('senseid_senseread.yaml')
FARSENS = _load('senseid_farsens.yaml')
BLE = _load('senseid_ble.yaml')
NFC = _load('senseid_nfc.yaml')

_FMT = {'int16': '<h', 'uint16': '<H', 'int16be': '>h', 'uint16be': '>H', 'float': '<f'}

# Raw values per channel type: low, middle, high (and negative for signed types).
_RAW = {
    'int16': [0, 1234, -1000, 32767],
    'uint16': [0, 4500, 65535],
    'int16be': [0, 3200, -1280],
    'uint16be': [0, 30000, 65535],
    'float': [0.0, 23.5, -12.25],
}
# Thermistor channels carry an ADC12 reading of a 10 k half bridge: keep them inside 1..4094.
_RAW_THERMISTOR = [1000, 2048, 3000]


def _payloads(data_def):
    """A few payloads for a type: the n-th payload uses the n-th raw value of every channel."""
    columns = []
    for d in data_def:
        raws = _RAW_THERMISTOR if d['transform'].startswith('thermistor-') else _RAW[d['type']]
        columns.append((d['type'], raws))
    n = max(len(r) for _, r in columns)
    out = []
    for i in range(n):
        out.append(b''.join(struct.pack(_FMT[t], r[i % len(r)]) for t, r in columns))
    return out


def _hex(b):
    return bytes(b).hex().upper()


def _ble_beacon(mac_hex, md):
    return mac_hex + '03094B4C' + _hex(bytes([len(md) + 3, 0xFF, 0xFF, 0xFF]) + md)


def _ndef(url):
    payload = bytes([0x00]) + url.encode()
    rec = bytes([0xD1, 0x01, len(payload), 0x55]) + payload
    return bytearray(bytes([0xE1, 0x40, 0x00, 0x00, 0x03, len(rec)]) + rec + b'\xFE')


def golden_cases():
    """[(case_id, family, args)] with args the positional arguments of the 1.7.3 parser of that family."""
    cases = []
    pen = bytes(RAIN['pen_header'])
    for tid, t in RAIN['types'].items():
        for fw in t['fw_versions']:
            for i, data in enumerate(_payloads(t['data_def'])):
                epc = pen + bytes([tid, fw]) + bytes.fromhex('00A1B2') + data
                cases.append((f'rain-{t["name"]}-fw{fw}-{i}', 'rain', (_hex(epc),)))
    # An EPC padded to 128 bits, as some readers deliver it, and an unknown type.
    cases.append(('rain-AT-128bit', 'rain', ('000000F1D30101000001230100000000',)))
    cases.append(('rain-unknown-type', 'rain', ('000000F1D37701000001123456',)))
    cases.append(('rain-not-senseid', 'rain', ('E28011606000020D5A2B3C4D',)))

    spen = bytes(SREAD['pen_header'])
    marker = SREAD['epc_family_marker']
    for tid, t in SREAD['types'].items():
        epc = spen + bytes([tid, marker]) + bytes.fromhex('0000000001')
        for fw in t['fw_versions']:
            for i, data in enumerate(_payloads(t['data_def'])):
                user = bytes([fw]) + data + b'\x00'
                user = user.ljust(SREAD['word_count'] * 2, b'\x00')
                cases.append((f'sread-{t["name"]}-fw{fw}-{i}', 'senseread', (_hex(epc), _hex(user))))
        for stale in SREAD['skip_when']['fw_version']:
            cases.append((f'sread-{t["name"]}-stale{stale:02X}', 'senseread',
                          (_hex(epc), _hex(bytes([stale]) + b'\x11' * 7))))
        cases.append((f'sread-{t["name"]}-no-usermem', 'senseread', (_hex(epc), None)))

    fpen = bytes(FARSENS['pen_header'])
    for tid, t in FARSENS['types'].items():
        epc = fpen + tid.to_bytes(5, 'big') + bytes.fromhex('000B000000BE')
        for i, data in enumerate(_payloads(t['data_def'])):
            user = bytes([FARSENS['preamble'], 0x01]) + data
            user = user.ljust(FARSENS['word_count'] * 2, b'\x00')
            cases.append((f'farsens-{t["name"]}-{i}', 'farsens', (_hex(epc), _hex(user))))
        cases.append((f'farsens-{t["name"]}-bad-preamble', 'farsens', (_hex(epc), '00' * 12)))

    mac = 'F44C9252C6FD'
    for tid, t in BLE['types'].items():
        for fw in t['fw_versions']:
            for i, data in enumerate(_payloads(t['data_def'])):
                cases.append((f'ble-{t["name"]}-fw{fw}-{i}', 'ble', (_ble_beacon(mac, bytes([tid, fw]) + data),)))
        cases.append((f'ble-{t["name"]}-old-fw', 'ble',
                      (_ble_beacon(mac, bytes([tid, BLE['min_fw_version'] - 1]) + b'\x00' * 6),)))
    cases.append(('ble-not-senseid', 'ble', (mac + '0201060AFF4C0010050B1C2D3E4F',)))

    for tid, t in NFC['types'].items():
        cases.append((f'nfc-{t["name"]}-fragment', 'nfc', (_ndef('kliskatek.com/t/1.html#2345,4500'), '04AABBCCDD')))
        cases.append((f'nfc-{t["name"]}-legacy', 'nfc', (_ndef('192.168.1.1:80/2345,4500'), '04AABBCCDD')))
    cases.append(('nfc-no-data', 'nfc', (_ndef('kliskatek.com'), '04AABBCCDD')))
    return cases


def parse(family, args):
    """Run the senseid 1.7.3-style parser of a family; returns a SenseidTag."""
    if family == 'rain':
        from senseid.parsers.rain import SenseidRainTag
        return SenseidRainTag(*args)
    if family == 'senseread':
        from senseid.parsers.senseread import SenseidSenseReadTag
        return SenseidSenseReadTag(*args)
    if family == 'farsens':
        from senseid.parsers.farsens import SenseidFarsensTag
        return SenseidFarsensTag(*args)
    if family == 'ble':
        from senseid.parsers.ble import SenseidBleTag
        return SenseidBleTag(*args)
    if family == 'nfc':
        from senseid.parsers.nfc import parse_nfc_ndef
        return parse_nfc_ndef(*args)[0]
    raise ValueError(family)


def summary(tag):
    """What a parser result must keep: the fields apps read, with values rounded for a stable comparison."""
    data = None
    if tag.data is not None:
        data = [[d.magnitude, d.magnitude_short, d.unit_long, d.unit_short,
                 None if d.value is None else round(float(d.value), 9)] for d in tag.data]
    return {
        'technology': tag.technology.value if tag.technology is not None else None,
        'id': tag.id,
        'name': tag.name,
        'description': tag.description,
        'fw_version': tag.fw_version,
        'sn': tag.sn,
        'datasheet_url': tag.datasheet_url,
        'store_url': tag.store_url,
        'data': data,
    }
