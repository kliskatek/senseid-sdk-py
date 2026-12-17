"""Tests of the parser core of the rework (step 3): statuses, BLE AD structures, input types, the schema loader,
the shared decoder, round trips and random data that must never raise."""
import json
import logging
import math
import random
import struct

import pytest

from vectors import BLE, golden_cases, parse, _ble_beacon, _ndef

from senseid.parsers import (InvalidInputError, SenseidTag, TagStatus, parse_ble, parse_nfc, parse_rain,
                             senseread_read_plan)
from senseid.parsers.ble import SenseidBleTag, advertising_structures
from senseid.parsers.decode import convert_one, decode, thermistor_beta_celsius, thermistor_table_celsius
from senseid.parsers.definitions import (BLE_APP_TRANSFORMS, BLE_APP_TYPES, SenseidTransformType, definition,
                                         load_definition)
from senseid.parsers.farsens import SenseidFarsensTag
from senseid.parsers.nfc import convert_to_uint, parse_nfc_bulk_sample, parse_nfc_ndef
from senseid.parsers.rain import SenseidRainTag
from senseid.parsers.senseread import SenseidSenseReadTag, is_senseid_senseread_epc

MAC = 'F44C9252C6FD'
MAC_ID = 'F4:4C:92:52:C6:FD'
AT_EPC = '000000F1D3010100A1B2D204'                  # SenseID AT, 12.34 C
SREAD_CTN_EPC = '000000F1D306FF0000000001'
FARSENS_KINEO_EPC = '000000A93C0000000002000B000000BE'


def _ble_ctn(raw):
    return _ble_beacon(MAC, bytes([0x06, 0x02]) + raw.to_bytes(2, 'little'))


def _rain_ctn(raw):
    return '000000F1D3060100A1B2' + struct.pack('<h', raw).hex()


def _sread_ctn_user(raw):
    return '01' + struct.pack('<h', raw).hex() + '00' * 5


def _consistent(tag):
    """What every parsed tag must be: a status, and data exactly when the status is OK."""
    assert isinstance(tag.status, TagStatus)
    assert (tag.data is not None) == (tag.status is TagStatus.OK), (tag.status, tag.data)
    for d in tag.data or ():
        assert isinstance(d.value, (int, float)) and math.isfinite(d.value)


# ── Status of every golden case ──

def _expected_status(case_id):
    for marker, status in (('-stale', TagStatus.STALE), ('-no-usermem', TagStatus.NO_DATA),
                           ('-bad-preamble', TagStatus.STALE), ('-old-fw', TagStatus.UNSUPPORTED_VERSION),
                           ('not-senseid', TagStatus.NOT_SENSEID), ('unknown-type', TagStatus.UNKNOWN_TYPE),
                           ('nfc-no-data', TagStatus.NO_DATA)):
        if marker in case_id:
            return status
    return None


@pytest.mark.parametrize('case_id,family,args', golden_cases(), ids=[c[0] for c in golden_cases()])
def test_golden_cases_have_a_consistent_status(case_id, family, args):
    tag = parse(family, args)
    _consistent(tag)
    expected = _expected_status(case_id)
    if expected is not None:
        assert tag.status is expected
    elif tag.data is None:
        assert tag.status in (TagStatus.OUT_OF_RANGE, TagStatus.BAD_PAYLOAD), tag.status


# ── CTN: no probe and shorted probe, in the three families that have it ──

@pytest.mark.parametrize('raw,status', [(4095, TagStatus.NO_PROBE), (5000, TagStatus.NO_PROBE),
                                        (0, TagStatus.PROBE_SHORT)])
def test_ctn_without_probe_or_shorted(raw, status, caplog):
    with caplog.at_level(logging.DEBUG):
        tags = [parse_ble(_ble_ctn(raw)), parse_rain(_rain_ctn(raw)),
                parse_rain(SREAD_CTN_EPC, _sread_ctn_user(raw))]
    for tag in tags:
        assert tag.name.endswith('-CTN')
        assert tag.data is None and tag.status is status
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_ctn_negative_raw_is_a_short():
    assert parse_rain(_rain_ctn(-5)).status is TagStatus.PROBE_SHORT


def test_ctn_good_reading():
    tag = parse_ble(_ble_ctn(2048))
    assert tag.status is TagStatus.OK and tag.data[0].value == pytest.approx(24.988867, abs=1e-6)   # 10004.9 ohms, between 24 and 25 C


# ── CTN: the R-T table of the Eaton NRG1104F3950B1F probe (SDK 2.0; 1.x used the beta equation) ──

def _ctn_table(family):
    d = definition(family).types[0x06].data_def[0]
    assert d.transform is SenseidTransformType.THERMISTOR_TABLE
    return d


def _code(r_ohms):
    """The ADC code of the 10 k half bridge for a probe resistance (not rounded)."""
    return 4095 * r_ohms / (r_ohms + 10e3)


def test_ctn_uses_the_probe_table_in_the_three_families():
    tables = {family: _ctn_table(family).coefficients for family in ('rain', 'senseread', 'ble')}
    assert tables['rain'] == tables['senseread'] == tables['ble']
    c = tables['ble']
    assert c[:2] == (-40, 1) and len(c) == 2 + 146          # -40 to 105 C, every degree
    assert (c[2], c[2 + 40], c[2 + 65], c[-1]) == (325000, 32730, 10000, 592.9)   # -40, 0, 25 and 105 C


def test_ctn_table_gives_back_every_point():
    c = _ctn_table('ble').coefficients
    for i, r in enumerate(c[2:]):
        assert thermistor_table_celsius(r, c) == pytest.approx(-40 + i, abs=1e-9)


def test_ctn_table_between_points_is_the_beta_of_the_segment():
    c = _ctn_table('ble').coefficients
    r24, r25 = c[2 + 64], c[2 + 65]
    beta = math.log(r24 / r25) / (1 / 297.15 - 1 / 298.15)
    r = math.sqrt(r24 * r25)
    assert thermistor_table_celsius(r, c) == pytest.approx(thermistor_beta_celsius(r, beta, r25, 25), abs=1e-9)


def test_ctn_table_removes_the_beta_error_at_the_ends():
    # The beta equation (1.x) is 2.1 C away from the probe's table at -30 C and 0.8 C at 105 C.
    c = _ctn_table('rain').coefficients
    for t, r in ((-30, 174040), (105, 592.9)):
        raw = round(_code(r))
        table = parse_rain(_rain_ctn(raw)).data[0].value
        beta = thermistor_beta_celsius(raw * 10e3 / (4095 - raw), 3950, 10e3, 25)
        assert table == pytest.approx(t, abs=0.1)
        assert abs(beta - t) > 0.7
    assert thermistor_table_celsius(174040, c) - thermistor_beta_celsius(174040, 3950, 10e3, 25) == \
        pytest.approx(-2.11, abs=0.01)


def test_ctn_every_code_decodes_and_the_temperature_falls_as_the_code_rises():
    values = [parse_ble(_ble_ctn(raw)).data[0].value for raw in range(1, 4095)]
    assert all(math.isfinite(v) for v in values)
    assert all(a > b for a, b in zip(values, values[1:]))
    assert values[round(_code(592.9)) - 1] == pytest.approx(105, abs=0.2)
    assert values[round(_code(325000)) - 1] == pytest.approx(-40, abs=0.2)


def test_ctn_table_beyond_the_ends_carries_on_the_end_segment():
    c = _ctn_table('ble').coefficients
    hot = math.log(c[-2] / c[-1]) / (1 / 377.15 - 1 / 378.15)       # beta of the 104-105 C segment
    assert thermistor_table_celsius(400, c) == pytest.approx(thermistor_beta_celsius(400, hot, c[-1], 105))
    cold = math.log(c[2] / c[3]) / (1 / 233.15 - 1 / 234.15)        # beta of the -40 to -39 C segment
    assert thermistor_table_celsius(400e3, c) == pytest.approx(thermistor_beta_celsius(400e3, cold, c[2], -40))


def test_thermistor_table_with_ohms():
    channel = _definition('type: float\ntransform: thermistor-table\ncoefficients: [0, 10, 30000, 20000, 10000]'
                          ).types[1].data_def[0]
    assert convert_one(channel, 20000.0) == (pytest.approx(10.0), TagStatus.OK)
    assert convert_one(channel, 0.0) == (None, TagStatus.INVALID)
    assert convert_one(channel, 1e-30) == (None, TagStatus.INVALID)    # so far out that 1/T would be negative


# ── BLE: recognised by its AD structures, like the app ──

def _adv(*structures):
    return ''.join(bytes([len(data) + 1, ad_type]).hex() + data.hex() for ad_type, data in structures)


RHAT_MD = bytes.fromhex('FFFF') + bytes([0x05, 0x02]) + bytes.fromhex('66668000')


@pytest.mark.parametrize('adv', [
    _adv((0x09, b'KL'), (0xFF, RHAT_MD)),                       # as the tags send it
    _adv((0x01, b'\x06'), (0x09, b'KL'), (0xFF, RHAT_MD)),      # flags first
    _adv((0xFF, RHAT_MD), (0x09, b'KL')),                       # name last
    _adv((0x08, b'KL'), (0xFF, RHAT_MD)),                       # shortened name
    _adv((0x09, b'KL'), (0xFF, RHAT_MD)) + '0000000000',        # zero padding at the end
])
def test_ble_recognised_by_structure(adv):
    tag = parse_ble(MAC + adv)
    assert tag.name == 'EVAL-SBLE-RHAT' and tag.status is TagStatus.OK and tag.id == MAC_ID
    assert [d.magnitude_short for d in tag.data] == ['T', 'RH']


@pytest.mark.parametrize('adv', [
    _adv((0x09, b'XX'), (0xFF, RHAT_MD)),                                   # another name
    _adv((0xFF, RHAT_MD)),                                                  # no name
    _adv((0x09, b'KL')),                                                    # no manufacturer data
    _adv((0x09, b'KL'), (0xFF, bytes.fromhex('4C00') + RHAT_MD[2:])),       # another company (Apple)
    _adv((0x09, b'KL'), (0xFF, bytes.fromhex('FFFF05'))),                   # type without fw version
    _adv((0x09, b'KL')) + '0AFFFFFF0502',                                   # AD length past the end
    '',                                                                     # MAC only
])
def test_ble_not_senseid(adv):
    tag = parse_ble(MAC + adv)
    assert tag.name == 'BLE beacon' and tag.status is TagStatus.NOT_SENSEID and tag.id == MAC_ID
    assert tag.data is None


def test_ble_short_payload():
    tag = parse_ble(_ble_beacon(MAC, bytes([0x05, 0x02, 0x66])))
    assert tag.name == 'EVAL-SBLE-RHAT' and tag.status is TagStatus.BAD_PAYLOAD and tag.fw_version == 2


def test_ble_unknown_type():
    tag = parse_ble(_ble_beacon(MAC, bytes([0x77, 0x02, 0, 0])))
    assert tag.id == MAC_ID and tag.status is TagStatus.UNKNOWN_TYPE and tag.name == 'Unknown SenseID type'


def test_ble_without_mac():
    tag = parse_ble('F44C')
    assert tag.status is TagStatus.BAD_PAYLOAD and tag.id == 'F44C'


def test_parse_ble_with_separate_mac():
    adv = _adv((0x09, b'KL'), (0xFF, RHAT_MD))
    for mac in (MAC_ID, MAC, bytes.fromhex(MAC)):
        tag = parse_ble(adv, mac=mac)
        assert tag.id == MAC_ID and tag.status is TagStatus.OK
    assert parse_ble(adv, mac='nothex') is None


def test_advertising_structures_keeps_the_first_of_each_company():
    name, md = advertising_structures(bytes.fromhex(_adv((0x08, b'K'), (0x09, b'KL'), (0x08, b'Z'),
                                                         (0xFF, b'\xff\xff\x01'), (0xFF, b'\xff\xff\x02'))))
    assert name == 'KL' and md == {0xFFFF: b'\x01'}


# ── Input types ──

@pytest.mark.parametrize('convert', [str, lambda h: h.lower(), lambda h: ' '.join(h[i:i + 2] for i in range(0, len(h), 2)),
                                     bytes.fromhex, lambda h: bytearray.fromhex(h),
                                     lambda h: memoryview(bytes.fromhex(h))])
def test_any_input_type(convert):
    assert parse_rain(convert(AT_EPC)).data[0].value == pytest.approx(12.34)
    assert SenseidRainTag(convert(AT_EPC)).data[0].value == pytest.approx(12.34)
    assert SenseidSenseReadTag(convert(SREAD_CTN_EPC), convert(_sread_ctn_user(2048))).status is TagStatus.OK
    assert SenseidBleTag(convert(_ble_ctn(2048))).status is TagStatus.OK


@pytest.mark.parametrize('bad', ['zz', 'ABC', 12, 1.5, ['00']])
def test_bad_input(bad):
    assert parse_rain(bad) is None
    assert parse_ble(bad) is None
    assert parse_nfc(bad).status is TagStatus.NOT_SENSEID
    for cls in (SenseidRainTag, SenseidSenseReadTag, SenseidFarsensTag, SenseidBleTag):
        with pytest.raises(InvalidInputError):
            cls(bad)
    with pytest.raises(TypeError):          # what 1.7.3 raised for the RAIN and BLE classes
        SenseidRainTag(bad)


def test_none_input():
    assert parse_rain(None) is None and parse_ble(None) is None
    for cls in (SenseidRainTag, SenseidSenseReadTag, SenseidFarsensTag, SenseidBleTag):
        with pytest.raises(InvalidInputError):
            cls()


def test_user_memory_not_hex_counts_as_not_read():
    tag = parse_rain(SREAD_CTN_EPC, 'not hex')
    assert tag.status is TagStatus.NO_DATA and tag.name == 'EVAL-SREAD-CTN'


# ── RAIN families ──

def test_parse_rain_picks_the_family():
    assert type(parse_rain(AT_EPC)) is SenseidRainTag
    assert type(parse_rain(SREAD_CTN_EPC)) is SenseidSenseReadTag
    assert type(parse_rain(FARSENS_KINEO_EPC)) is SenseidFarsensTag
    plain = parse_rain('E28011606000020D5A2B3C4D')
    assert type(plain) is SenseidRainTag and plain.status is TagStatus.NOT_SENSEID and plain.name == 'Rain ID'


def test_senseread_epc_needs_twelve_bytes():
    assert is_senseid_senseread_epc(bytes.fromhex(SREAD_CTN_EPC))
    short = bytes.fromhex(SREAD_CTN_EPC)[:9]
    assert not is_senseid_senseread_epc(short)
    tag = parse_rain(short)
    assert tag.name == 'Rain ID' and tag.status is TagStatus.NOT_SENSEID


def test_senseid_epc_without_data():
    tag = parse_rain('000000F1D3010100A1B2')
    assert tag.name == 'EVAL-SID-AT' and tag.status is TagStatus.BAD_PAYLOAD and tag.sn == 0xA1B2


def test_senseread_read_plan():
    assert senseread_read_plan() == {'memory_bank': 'user', 'word_offset': 0x100, 'word_count': 6}


def test_farsens_short_user_memory_is_no_data():
    assert parse_rain(FARSENS_KINEO_EPC, 'AA').status is TagStatus.NO_DATA


# ── NFC ──

def test_nfc_partial_values_are_a_bad_payload():
    tag = parse_nfc(_ndef('kliskatek.com/t/1.html#2345'), '04AABBCCDD')
    assert tag.name == 'EVAL-SNFC-RHAT' and tag.status is TagStatus.BAD_PAYLOAD and tag.data is None


@pytest.mark.parametrize('ndef', [b'', b'\xe1\x40', bytes(20), _ndef('kliskatek.com/t/1.html#a,b'),
                                  '00' * 11, 'nothex'])
def test_nfc_garbage(ndef):
    tag, type_id = parse_nfc_ndef(ndef, 'UID')
    _consistent(tag)
    assert tag.id == 'UID'


def test_nfc_bulk_sample():
    tag = parse_nfc_bulk_sample([2345, 4500], 3, 0x01, uid='UID')
    assert tag.status is TagStatus.OK and tag.description.endswith('(sample 3)')
    assert [d.value for d in tag.data] == [pytest.approx(23.45), pytest.approx(45.0)]
    assert parse_nfc_bulk_sample([1, 2], 0, 0x77) is None


@pytest.mark.parametrize('fragment, temperature', [
    ('-0500,04685', -5.0),     # firmware from 17-dic-2026: '-' and 4 digits
    ('-4500,04685', -45.0),    # SHTC3 minimum
    ('65036,04685', -5.0),     # older firmware: the int16 written as unsigned
    ('02697,04685', 26.97),
    ('12999,04685', 129.99),   # SHTC3 maximum
])
def test_nfc_ndef_negative_temperature(fragment, temperature):
    tag = parse_nfc(_ndef('demo.kliskatek.com/nfc/rhat.html#' + fragment), 'UID')
    assert tag.status is TagStatus.OK
    assert [d.value for d in tag.data] == [pytest.approx(temperature), pytest.approx(46.85)]


def test_nfc_bulk_negative_temperature():
    """The bulk words come as uint16 (`convert_to_uint`); the firmware writes the temperature as int16 LE."""
    words = convert_to_uint((-500).to_bytes(2, 'little', signed=True) + (4685).to_bytes(2, 'little'), 2, False)
    assert words == [65036, 4685]
    tag = parse_nfc_bulk_sample(words, 0, 0x01, uid='UID')
    assert [d.value for d in tag.data] == [pytest.approx(-5.0), pytest.approx(46.85)]
    # humidity stays unsigned
    assert parse_nfc_bulk_sample([2345, 65000], 0, 0x01).data[1].value == pytest.approx(650.0)


def test_convert_to_uint():
    assert convert_to_uint(b'\x01\x00\x02\x00\x03', 2, False) == [1, 2]
    assert convert_to_uint(b'\x01\x00\x02\x00', 2, True) == [256, 512]
    assert convert_to_uint(None, 2, False) is None


# ── Round trips (to_dict/from_dict, to_json/from_json) ──

@pytest.mark.parametrize('tag', [
    SenseidRainTag(AT_EPC), SenseidSenseReadTag(SREAD_CTN_EPC, _sread_ctn_user(2048)),
    SenseidFarsensTag(FARSENS_KINEO_EPC, 'AA01' + '00' * 10), SenseidBleTag(_ble_ctn(4095)),
    parse_nfc(_ndef('kliskatek.com/t/1.html#2345,4500'), 'UID')], ids=lambda t: type(t).__name__)
def test_round_trip(tag):
    cls = type(tag)
    assert cls.from_dict(tag.to_dict()) == tag
    rebuilt = cls.from_json(tag.to_json())
    # dataclasses_json gives the timestamp back with the local time zone: the same instant.
    assert rebuilt.timestamp.timestamp() == pytest.approx(tag.timestamp.timestamp())
    rebuilt.timestamp = tag.timestamp
    assert rebuilt == tag and type(rebuilt) is cls and rebuilt.status is tag.status


def test_status_is_a_string():
    tag = parse_ble(_ble_ctn(4095))
    assert tag.status == 'no_probe' and str(tag.status) == 'no_probe' and f'{tag.status}' == 'no_probe'
    assert json.loads(tag.to_json())['status'] == 'no_probe'


# ── Definitions ──

@pytest.mark.parametrize('family', ['rain', 'senseread', 'farsens', 'ble', 'nfc'])
def test_shipped_definitions_load_clean(family):
    d = definition(family)
    assert d.types and d.warnings == []


def test_ble_definitions_only_use_what_the_app_knows():
    for t in BLE['types'].values():
        for d in t['data_def']:
            assert d['type'] in BLE_APP_TYPES and d['transform'] in BLE_APP_TRANSFORMS


_CHANNEL = 'magnitude: M\n            magnitude_short: m\n            unit_long: U\n            unit_short: u\n'


def _definition(*channels, extra=''):
    text = f'version: 1\n{extra}types:\n    0x01:\n        name: T\n        description: D\n        data_def:\n'
    for c in channels:
        text += '          - ' + _CHANNEL + ''.join(f'            {line}\n' for line in c.splitlines())
    return load_definition(text, 'test.yaml')


def test_loader_reports_unknown_keys():
    d = _definition('type: uint8\ntransform: none\nvalid_rnage: [0, 1]', extra='colour: blue\n')
    assert 0x01 in d.types
    assert len(d.warnings) == 2 and any('valid_rnage' in w for w in d.warnings)


@pytest.mark.parametrize('channel', ['type: uint12\ntransform: none', 'type: uint8\ntransform: cubic',
                                     'type: uint8\ntransform: linear\ncoefficients: [1]',
                                     'type: uint8\nvalid_range: [5, 1]', 'type: uint8\nsentinels: {1: broken}',
                                     'transform: none',
                                     'type: uint16\ntransform: thermistor-table\ncoefficients: [0, 1, 100]',
                                     'type: uint16\ntransform: thermistor-table\ncoefficients: [0, 0, 200, 100]',
                                     'type: uint16\ntransform: thermistor-table\ncoefficients: [0, 1, 100, 100]',
                                     'type: uint16\ntransform: thermistor-table\ncoefficients: [0, 1, 100, 200]',
                                     'type: uint16\ntransform: thermistor-table\ncoefficients: [0, 1, 100, -1]'])
def test_loader_leaves_out_a_bad_type(channel):
    text = _definition(channel)
    assert text.types == {} and len(text.warnings) == 1


def test_loader_keeps_the_good_types():
    d = load_definition('version: 1\ntypes:\n  1: {name: A, description: a, data_def: [{type: uint9}]}\n'
                        '  2: {name: B, description: b, data_def: []}\n', 'x')
    assert list(d.types) == [2] and len(d.warnings) == 1


@pytest.mark.parametrize('text', ['', ': : :', '[1, 2]', 'version: 1'])
def test_loader_never_raises(text):
    d = load_definition(text, 'x')
    assert d.types == {} and d.warnings


# ── The shared decoder ──

def test_all_value_types():
    d = _definition('type: uint8', 'type: int8', 'type: padding', 'type: uint16be', 'type: int16be',
                    'type: uint16', 'type: int16', 'type: float')
    payload = bytes([200, 0xFE, 0x99]) + struct.pack('>Hh', 513, -2) + struct.pack('<Hhf', 513, -2, 1.5)
    data, status = decode(d.types[1].data_def, payload)
    assert status is TagStatus.OK and [x.value for x in data] == [200, -2, 513, -2, 513, -2, 1.5]
    assert decode(d.types[1].data_def, payload[:-1]) == (None, TagStatus.BAD_PAYLOAD)
    assert decode(d.types[1].data_def, None) == (None, TagStatus.NO_DATA)


def test_sentinels_and_valid_range():
    channel = _definition('type: uint16\ntransform: linear\ncoefficients: [0, 0.5]\nvalid_range: [0, 100]\n'
                          'sentinels: {65535: no_probe, 1: stale}').types[1].data_def[0]
    assert convert_one(channel, 65535) == (None, TagStatus.NO_PROBE)
    assert convert_one(channel, 1) == (None, TagStatus.STALE)
    assert convert_one(channel, 200) == (100.0, TagStatus.OK)
    assert convert_one(channel, 202) == (None, TagStatus.OUT_OF_RANGE)


def test_transforms():
    ldr = _definition('type: uint16\ntransform: ldr\ncoefficients: [1.2]').types[1].data_def[0]
    assert convert_one(ldr, (3 << 12) | 100)[0] == pytest.approx(1.2 * 8 * 100)
    ntc_ohms = _definition('type: float\ntransform: thermistor-beta\ncoefficients: [3950, 10000, 25]')
    channel = ntc_ohms.types[1].data_def[0]
    assert convert_one(channel, 10000.0)[0] == pytest.approx(25.0)
    assert convert_one(channel, 0.0) == (None, TagStatus.INVALID)
    plain = _definition('type: float').types[1].data_def[0]
    assert convert_one(plain, float('nan')) == (None, TagStatus.INVALID)
    assert convert_one(plain, float('inf')) == (None, TagStatus.INVALID)


# ── Random data never raises ──

def test_random_data_never_raises():
    rng = random.Random(20261211)
    heads = [b'', bytes.fromhex('000000F1D3'), bytes.fromhex('000000A93C'), bytes.fromhex('000000F1D306FF')]
    for _ in range(3000):
        epc = rng.choice(heads) + rng.randbytes(rng.randrange(0, 20))
        user = rng.choice([None, b'', rng.randbytes(rng.randrange(0, 14))])
        _consistent(parse_rain(epc, user))
        md = bytes([rng.choice(list(BLE['types']) + [0x77]), rng.randrange(256)]) + rng.randbytes(rng.randrange(8))
        _consistent(parse_ble(_ble_beacon(MAC, md)))
        _consistent(parse_ble(rng.randbytes(rng.randrange(0, 40))))
        _consistent(parse_nfc(rng.randbytes(rng.randrange(0, 40))))
        values = [rng.randrange(-70000, 70000) for _ in range(rng.randrange(0, 3))]
        _consistent(parse_nfc(_ndef('kliskatek.com/t/1.html#' + ','.join(map(str, values)))))


def test_lazy_exports():
    import senseid.parsers as p
    assert p.parse_rain is parse_rain and p.parse_ble is parse_ble and p.parse_nfc is parse_nfc
    with pytest.raises(AttributeError):
        p.does_not_exist  # noqa: B018
    assert SenseidTag.__module__ == 'senseid.parsers.model'


def test_ble_layout_by_version():
    """EVAL-SBLE-ACC: v2 is the raw register at +-2 g, v3 is mg (data_def_versions)."""
    from senseid.parsers.ble import SenseidBleTag
    mac = 'F44C9252C6FD'
    v2 = SenseidBleTag(mac + '03094B4C0BFFFFFF0202' + '000000000040')
    v3 = SenseidBleTag(mac + '03094B4C0BFFFFFF0203' + '00000000E803')
    assert [round(d.value, 6) for d in v2.data] == [0, 0, 1.0]
    assert [round(d.value, 6) for d in v3.data] == [0, 0, 1.0]
    assert v2.fw_version == 2 and v3.fw_version == 3
