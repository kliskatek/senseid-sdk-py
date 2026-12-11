"""SenseID parsers: RAIN EPC (+ USER memory), BLE beacons and NFC NDEF to a SenseidTag with its data in units.

    from senseid.parsers import parse_rain, parse_ble, parse_nfc

    tag = parse_rain('000000F1D3010100A1B2D204')       # SenseID AT -> 12.34 C
    tag = parse_ble(adv, mac='F44C9252C6FD')            # SenseBLE beacon
    tag.data, tag.status                                # [SenseidData...] / TagStatus.OK, or None / why not

The parse functions never raise: they return None only when the input is not bytes nor hex. The tag classes of
1.x (`SenseidRainTag(epc)`, `SenseidBleTag(mac + adv)`...) keep working and give the same result; they raise
`InvalidInputError` (a TypeError) for input that is not hex.
"""
from .decode import InvalidInputError
from .model import SenseidData, SenseidTag, SenseidTechnologies
from .status import TagStatus

__all__ = ['SenseidData', 'SenseidTag', 'SenseidTechnologies', 'TagStatus', 'InvalidInputError',
           'parse_rain', 'parse_ble', 'parse_nfc', 'senseread_read_plan']

_LAZY = {'parse_rain': 'uhf', 'senseread_read_plan': 'uhf', 'parse_ble': 'ble', 'parse_nfc': 'nfc'}


def __getattr__(name):
    # Loaded on first use, so that `import senseid.parsers` does not read the YAML of every family.
    if name in _LAZY:
        from importlib import import_module
        return getattr(import_module(f'.{_LAZY[name]}', __name__), name)
    raise AttributeError(f'module {__name__!r} has no attribute {name!r}')
