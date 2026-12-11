"""Parser tests: golden vectors (must not change) and known bugs (xfail until the parser rework fixes them)."""
import json
import logging
import pathlib

import pytest

from vectors import BLE, golden_cases, parse, summary, _ble_beacon

GOLDEN = json.loads((pathlib.Path(__file__).parent / 'golden_parsers.json').read_text(encoding='utf-8'))
CASES = golden_cases()
MAC = 'F44C9252C6FD'


def test_golden_covers_every_case():
    assert sorted(GOLDEN) == sorted(c[0] for c in CASES)


def test_golden_covers_every_type():
    ids = ' '.join(GOLDEN)
    for t in BLE['types'].values():
        assert t['name'] in ids


@pytest.mark.parametrize('case_id,family,args', CASES, ids=[c[0] for c in CASES])
def test_golden(case_id, family, args):
    expected = GOLDEN[case_id]
    try:
        got = summary(parse(family, args))
    except Exception as e:  # noqa: BLE001
        got = {'raises': type(e).__name__}
    if expected.get('data') and got.get('data'):
        for e, g in zip(expected['data'], got['data']):
            assert g[:4] == e[:4]
            assert g[4] == pytest.approx(e[4], rel=1e-9, abs=1e-9)
        expected = {**expected, 'data': None}
        got = {**got, 'data': None}
    assert got == expected


# ── Known bugs (documentation/rework-2026-12.md, 2.2). strict: they must start passing when fixed. ──

def _ble_ctn(raw):
    return _ble_beacon(MAC, bytes([0x06, 0x02]) + raw.to_bytes(2, 'little'))


@pytest.mark.xfail(strict=True, reason='2.2.1: a CTN beacon without probe (4095) raises')
def test_ble_ctn_without_probe_does_not_raise():
    tag = parse('ble', (_ble_ctn(4095),))
    assert tag.name == 'EVAL-SBLE-CTN'


@pytest.mark.xfail(strict=True, reason='2.2.1: a CTN beacon reading 0 raises')
def test_ble_ctn_zero_does_not_raise():
    tag = parse('ble', (_ble_ctn(0),))
    assert tag.name == 'EVAL-SBLE-CTN'


@pytest.mark.xfail(strict=True, reason='2.2.1: a short "KL" beacon raises')
def test_ble_short_beacon_does_not_raise():
    tag = parse('ble', (_ble_beacon(MAC, bytes([0x05, 0x02, 0x66])),))
    assert tag.data is None


@pytest.mark.xfail(strict=True, reason='2.2.4: unknown BLE types all get id "ID"')
def test_ble_unknown_types_keep_their_mac():
    tag = parse('ble', (_ble_beacon(MAC, bytes([0x77, 0x02, 0, 0])),))
    assert MAC[:2] in tag.id.replace(':', '')


@pytest.mark.xfail(strict=True, reason='2.2.4: a flags AD before the name AD hides the SenseID beacon')
def test_ble_beacon_with_flags_first():
    beacon = MAC + '020106' + '03094B4C' + '07FFFFFF' + '0502' + '66668000'
    assert parse('ble', (beacon,)).name == 'EVAL-SBLE-RHAT'


@pytest.mark.xfail(strict=True, reason='2.2.6: the RAIN parser does not take bytes')
def test_rain_accepts_bytes():
    tag = parse('rain', (bytes.fromhex('000000F1D3010100A1B2D204'),))
    assert tag.name == 'EVAL-SID-AT'


@pytest.mark.xfail(strict=True, reason='2.2.3: a SenseRead CTN without probe logs an ERROR traceback')
def test_senseread_ctn_without_probe_is_quiet(caplog):
    with caplog.at_level(logging.WARNING):
        parse('senseread', ('000000F1D306FF0000000001', '01FF0F0000000000'))
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
