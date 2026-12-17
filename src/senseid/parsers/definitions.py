"""The SenseID definitions (`definitions/*.yaml`): one schema and one loader for every family.

Each YAML describes the tag types of a family and, for each type, its channels (`data_def`): how many bytes, in
which byte order, and how to turn the raw value into the value in units. The same schema serves the five families:

| File | Family | Family keys |
|---|---|---|
| `senseid_rain.yaml` | SenseID RAIN, data in the EPC | `pen_header` |
| `senseid_senseread.yaml` | SenseRead RAIN, data in USER memory | `pen_header`, `epc_family_marker`, `memory_bank`, `word_offset`, `word_count`, `skip_when` |
| `senseid_farsens.yaml` | Farsens RAIN, data in USER memory | `pen_header`, `memory_bank`, `word_offset`, `word_count`, `preamble`, `data_index` |
| `senseid_ble.yaml` | SenseBLE beacons | `local_name`, `min_fw_version` |
| `senseid_nfc.yaml` | SenseNFC | `default_type` |

Channel keys (`data_def` entries): `magnitude`, `magnitude_short`, `unit_long`, `unit_short`, `type`, `transform`,
`coefficients`, and optionally `valid_range: [min, max]` (checked on the value in units) and
`sentinels: {raw: status}` (raw codes that mean a state rather than a reading, e.g. `4095: no_probe`).

The loader never makes `import senseid` fail: a type with a mistake is left out and the reason is logged and kept
in `SenseidDefinition.warnings` (the tests check that the shipped files have none). Unknown keys are reported the
same way, so a typo does not go unnoticed.

`senseid_ble.yaml` is also compiled into the SenseBLE Android app (`senseble-app`, `BleDefinitions.kt`): in that
file, only add keys, and use only the types and transforms the app knows (`BLE_APP_TYPES`, `BLE_APP_TRANSFORMS`).
"""
import logging
import struct
from dataclasses import dataclass, field
from datetime import date
from enum import Enum
from functools import lru_cache
from importlib.resources import files
from typing import Dict, List, Optional, Tuple

import yaml

from .status import TagStatus

logger = logging.getLogger(__name__)


class SenseidValueType(Enum):
    """How a channel is stored: size, signedness and byte order (no suffix: little-endian)."""
    UINT8 = 'uint8'
    INT8 = 'int8'
    UINT16 = 'uint16'
    INT16 = 'int16'
    UINT16BE = 'uint16be'
    INT16BE = 'int16be'
    FLOAT = 'float'
    PADDING = 'padding'

    @property
    def struct_format(self) -> str:
        return _STRUCT_FORMAT[self.value]

    @property
    def size(self) -> int:
        return struct.calcsize(self.struct_format)


_STRUCT_FORMAT = {'uint8': '<B', 'int8': '<b', 'uint16': '<H', 'int16': '<h', 'uint16be': '>H', 'int16be': '>h',
                  'float': '<f', 'padding': '<x'}


class SenseidTransformType(Enum):
    """How the raw value becomes the value in units (see `decode.py`)."""
    NONE = 'none'
    LINEAR = 'linear'                    # c0 + c1 * raw
    THERMISTOR_BETA = 'thermistor-beta'  # [beta, R0, T0 in C]; raw = ADC12 code of a 10 k half bridge, or ohms (float)
    THERMISTOR_TABLE = 'thermistor-table'  # [T first in C, step in C, R0..Rn in ohms, decreasing]; raw as above
    LDR = 'ldr'                          # uint16: exponent (4 high bits) and fraction (12 low bits): c0 * 2^exp * frac


# Coefficients each transform takes (min, max; None: no max); `none` ignores them.
_COEFFICIENTS = {SenseidTransformType.LINEAR: (2, 2), SenseidTransformType.THERMISTOR_BETA: (3, 3),
                 SenseidTransformType.THERMISTOR_TABLE: (4, None), SenseidTransformType.LDR: (0, 1)}

# What the SenseBLE Android app can decode (BeaconParser.kt): senseid_ble.yaml must not use anything else.
BLE_APP_TYPES = frozenset({'uint8', 'int8', 'uint16', 'int16', 'uint16be', 'int16be', 'float', 'padding'})
BLE_APP_TRANSFORMS = frozenset({'none', 'linear', 'thermistor-beta', 'thermistor-table'})


class SenseidMemoryBank(Enum):
    USER = 'user'
    TID = 'tid'
    RESERVED = 'reserved'


@dataclass(frozen=True)
class SenseidDataDef:
    """One channel of a type."""
    magnitude: str
    magnitude_short: str
    unit_long: str
    unit_short: str
    type: SenseidValueType
    transform: SenseidTransformType = SenseidTransformType.NONE
    coefficients: Tuple[float, ...] = ()
    valid_range: Optional[Tuple[float, float]] = None
    sentinels: Dict[int, TagStatus] = field(default_factory=dict)


@dataclass(frozen=True)
class SenseidTypeDef:
    name: str
    description: str
    data_def: Tuple[SenseidDataDef, ...]
    fw_versions: Tuple[int, ...] = ()    # informative: the parsers do not check it
    datasheet_url: Optional[str] = None
    store_url: Optional[str] = None
    # Layouts that replace data_def for a given version byte (BLE): {fw_version: data_def}.
    data_def_versions: Dict[int, Tuple[SenseidDataDef, ...]] = field(default_factory=dict)

    def data_def_for(self, fw_version: Optional[int]) -> Tuple[SenseidDataDef, ...]:
        """The layout of this firmware version: its own if data_def_versions has it, data_def otherwise."""
        return self.data_def_versions.get(fw_version, self.data_def)


@dataclass(frozen=True)
class SenseidSkipWhen:
    fw_version: Tuple[int, ...] = ()


@dataclass
class SenseidDefinition:
    """A definitions file. The family keys that a file does not have stay at their defaults."""
    version: int = 0
    date: Optional[date] = None
    types: Dict[int, SenseidTypeDef] = field(default_factory=dict)
    pen_header: bytes = b''
    epc_family_marker: Optional[int] = None
    memory_bank: Optional[SenseidMemoryBank] = None
    word_offset: Optional[int] = None
    word_count: Optional[int] = None
    skip_when: SenseidSkipWhen = field(default_factory=SenseidSkipWhen)
    preamble: Optional[int] = None
    data_index: Optional[int] = None
    local_name: Optional[str] = None
    min_fw_version: int = 0
    default_type: Optional[int] = None
    warnings: List[str] = field(default_factory=list)


_DATA_KEYS = {'magnitude', 'magnitude_short', 'unit_long', 'unit_short', 'type', 'transform', 'coefficients',
              'valid_range', 'sentinels'}
_TYPE_KEYS = {'name', 'description', 'data_def', 'data_def_versions', 'fw_versions', 'datasheet_url', 'store_url'}
_TOP_KEYS = {'version', 'date', 'types', 'pen_header', 'epc_family_marker', 'memory_bank', 'word_offset',
             'word_count', 'skip_when', 'preamble', 'data_index', 'local_name', 'min_fw_version', 'default_type'}


class _Invalid(Exception):
    pass


def _str(d: dict, key: str, where: str, required: bool = True) -> Optional[str]:
    value = d.get(key)
    if value is None:
        if required:
            raise _Invalid(f'{where}: missing {key}')
        return None
    if not isinstance(value, (str, int, float)):
        raise _Invalid(f'{where}: {key} must be text')
    return str(value)


def _int(value, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise _Invalid(f'{what} must be an integer, not {value!r}')
    return value


def _number(value, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _Invalid(f'{what} must be a number, not {value!r}')
    return value


def _enum(enum, value, what: str):
    try:
        return enum(value)
    except ValueError:
        known = ', '.join(e.value for e in enum)
        raise _Invalid(f'{what}: unknown {value!r} (known: {known})') from None


def _unknown_keys(d: dict, known: set, where: str, warnings: List[str]):
    for key in d:
        if key not in known:
            warnings.append(f'{where}: unknown key {key!r} (ignored)')


def _data_def(d, where: str, warnings: List[str]) -> SenseidDataDef:
    if not isinstance(d, dict):
        raise _Invalid(f'{where}: a data_def entry must be a mapping')
    _unknown_keys(d, _DATA_KEYS, where, warnings)
    value_type = _enum(SenseidValueType, d.get('type'), f'{where}: type')
    transform = _enum(SenseidTransformType, d.get('transform', 'none'), f'{where}: transform')
    coefficients = d.get('coefficients') or []
    if not isinstance(coefficients, list):
        raise _Invalid(f'{where}: coefficients must be a list')
    coefficients = tuple(_number(c, f'{where}: coefficient') for c in coefficients)
    if transform in _COEFFICIENTS:
        low, high = _COEFFICIENTS[transform]
        if len(coefficients) < low or (high is not None and len(coefficients) > high):
            span = f'{low}-{high}' if high is not None else f'at least {low}'
            raise _Invalid(f'{where}: {transform.value} takes {span} coefficients, not {len(coefficients)}')
    if transform is SenseidTransformType.THERMISTOR_TABLE:
        step, resistances = coefficients[1], coefficients[2:]
        if not step > 0:
            raise _Invalid(f'{where}: thermistor-table: the step must be positive, not {step}')
        if not all(r > 0 for r in resistances) or any(a <= b for a, b in zip(resistances, resistances[1:])):
            raise _Invalid(f'{where}: thermistor-table: the resistances must be positive and strictly decreasing')
    valid_range = d.get('valid_range')
    if valid_range is not None:
        if not isinstance(valid_range, list) or len(valid_range) != 2:
            raise _Invalid(f'{where}: valid_range must be [min, max]')
        valid_range = (_number(valid_range[0], f'{where}: valid_range'), _number(valid_range[1], f'{where}: valid_range'))
        if valid_range[0] > valid_range[1]:
            raise _Invalid(f'{where}: valid_range min > max')
    sentinels = d.get('sentinels') or {}
    if not isinstance(sentinels, dict):
        raise _Invalid(f'{where}: sentinels must be a mapping raw: status')
    sentinels = {_int(raw, f'{where}: sentinel code'): _enum(TagStatus, status, f'{where}: sentinel status')
                 for raw, status in sentinels.items()}
    return SenseidDataDef(
        magnitude=_str(d, 'magnitude', where), magnitude_short=_str(d, 'magnitude_short', where),
        unit_long=_str(d, 'unit_long', where), unit_short=_str(d, 'unit_short', where),
        type=value_type, transform=transform, coefficients=coefficients, valid_range=valid_range,
        sentinels=sentinels)


def _type_def(t, where: str, warnings: List[str]) -> SenseidTypeDef:
    if not isinstance(t, dict):
        raise _Invalid(f'{where}: a type must be a mapping')
    _unknown_keys(t, _TYPE_KEYS, where, warnings)
    data_def = t.get('data_def')
    if not isinstance(data_def, list):
        raise _Invalid(f'{where}: missing data_def')
    fw_versions = t.get('fw_versions') or []
    if not isinstance(fw_versions, list):
        raise _Invalid(f'{where}: fw_versions must be a list')
    versions = t.get('data_def_versions') or {}
    if not isinstance(versions, dict):
        raise _Invalid(f'{where}: data_def_versions must be a mapping fw_version: data_def')
    data_def_versions = {}
    for version, layout in versions.items():
        v = _int(version, f'{where}: data_def_versions')
        if not isinstance(layout, list):
            raise _Invalid(f'{where}: data_def_versions[{v}] must be a list of channels')
        data_def_versions[v] = tuple(_data_def(d, f'{where} data_def_versions[{v}][{i}]', warnings)
                                     for i, d in enumerate(layout))
    return SenseidTypeDef(
        name=_str(t, 'name', where), description=_str(t, 'description', where),
        data_def=tuple(_data_def(d, f'{where} data_def[{i}]', warnings) for i, d in enumerate(data_def)),
        fw_versions=tuple(_int(v, f'{where}: fw_versions') for v in fw_versions),
        datasheet_url=_str(t, 'datasheet_url', where, required=False),
        store_url=_str(t, 'store_url', where, required=False),
        data_def_versions=data_def_versions)


def _byte(value, what: str) -> int:
    value = _int(value, what)
    if not 0 <= value <= 0xFF:
        raise _Invalid(f'{what} must be a byte, not {value}')
    return value


def load_definition(text: str, name: str = 'definition') -> SenseidDefinition:
    """Build a definition from YAML text. Never raises: what cannot be used is left out and listed in `warnings`."""
    warnings: List[str] = []
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as e:
        raw = None
        warnings.append(f'{name}: not valid YAML ({e})')
    if not isinstance(raw, dict):
        if not warnings:
            warnings.append(f'{name}: the file is not a mapping')
        return _logged(SenseidDefinition(warnings=warnings), name)

    _unknown_keys(raw, _TOP_KEYS, name, warnings)
    result = SenseidDefinition(warnings=warnings)

    def top(key, convert):
        if raw.get(key) is None:
            return
        try:
            setattr(result, key, convert(raw[key]))
        except (_Invalid, TypeError, ValueError) as e:
            warnings.append(f'{name}: {key}: {e}')

    top('version', lambda v: _int(v, 'version'))
    top('date', lambda v: v if isinstance(v, date) else date.fromisoformat(str(v)))
    top('pen_header', lambda v: bytes(_byte(b, 'pen_header') for b in v))
    top('epc_family_marker', lambda v: _byte(v, 'epc_family_marker'))
    top('memory_bank', lambda v: _enum(SenseidMemoryBank, v, 'memory_bank'))
    top('word_offset', lambda v: _int(v, 'word_offset'))
    top('word_count', lambda v: _int(v, 'word_count'))
    top('skip_when', lambda v: SenseidSkipWhen(tuple(_byte(b, 'skip_when') for b in (v.get('fw_version') or []))))
    top('preamble', lambda v: _byte(v, 'preamble'))
    top('data_index', lambda v: _int(v, 'data_index'))
    top('local_name', str)
    top('min_fw_version', lambda v: _int(v, 'min_fw_version'))
    top('default_type', lambda v: _int(v, 'default_type'))

    types = raw.get('types')
    if not isinstance(types, dict):
        warnings.append(f'{name}: missing types')
        types = {}
    for type_id, t in types.items():
        where = f'{name} type {type_id!r}'
        try:
            result.types[_int(type_id, where)] = _type_def(t, where, warnings)
        except _Invalid as e:
            warnings.append(f'{e} (type left out)')
    return _logged(result, name)


def _logged(result: SenseidDefinition, name: str) -> SenseidDefinition:
    for w in result.warnings:
        logger.warning('Definitions: %s', w)
    return result


# The package that holds `definitions/` (senseid, or src.senseid when the examples run from a source checkout).
_PACKAGE = __name__.rpartition('.parsers.')[0]


@lru_cache(maxsize=None)
def definition(family: str) -> SenseidDefinition:
    """The definition of a family (`rain`, `senseread`, `farsens`, `ble` or `nfc`), loaded once."""
    resource = files(_PACKAGE).joinpath('definitions').joinpath(f'senseid_{family}.yaml')
    try:
        text = resource.read_text(encoding='utf-8')
    except OSError as e:
        logger.error('Definitions: cannot read senseid_%s.yaml (%s); was the repo cloned without --recursive?',
                     family, e)
        return SenseidDefinition(warnings=[f'senseid_{family}.yaml: cannot be read ({e})'])
    return load_definition(text, f'senseid_{family}.yaml')
