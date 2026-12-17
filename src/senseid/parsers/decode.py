"""The one decoder of every family: bytes -> raw values -> values in units, per the channels of a type.

Never raises with odd data: the result is `(data, TagStatus.OK)` or `(None, <why not>)`. All channels or none: if
one channel cannot be decoded, the tag has no data (apps never get a reading with a missing or made-up value).
"""
import math
import struct
from typing import Iterable, List, Optional, Sequence, Tuple, Union

from .definitions import SenseidDataDef, SenseidTransformType, SenseidValueType
from .model import SenseidData
from .status import TagStatus

Hex = Union[str, bytes, bytearray, memoryview]

ADC12_FULL_SCALE = 4095       # thermistor transforms: ADC code of a 10 k half bridge
HALF_BRIDGE_OHMS = 10e3
_THERMISTORS = (SenseidTransformType.THERMISTOR_BETA, SenseidTransformType.THERMISTOR_TABLE)


def thermistor_beta_celsius(r: float, beta: float, r0: float, t0_celsius: float) -> float:
    """The beta equation: 1/T = 1/T0 + ln(R/R0)/beta."""
    t0 = t0_celsius + 273.15
    return 1 / (1 / t0 + 1 / beta * math.log(r / r0)) - 273.15


def thermistor_table_celsius(r: float, coefficients: Sequence[float]) -> float:
    """The probe's R-T table: [T first in C, step in C, R0..Rn in ohms, strictly decreasing].

    Between two points, 1/T is linear in ln R (the beta equation through those two points), so every point of the
    table gives back its own temperature; beyond either end, the end segment carries on the same way."""
    t_first, step = coefficients[0], coefficients[1]
    resistances = coefficients[2:]
    lo, hi = 0, len(resistances) - 2           # the segment [i, i + 1] that holds r, or the end one
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if resistances[mid] >= r:
            lo = mid
        else:
            hi = mid - 1
    i = lo
    inv_a = 1 / (t_first + i * step + 273.15)
    inv_b = 1 / (t_first + (i + 1) * step + 273.15)
    x = math.log(r / resistances[i]) / math.log(resistances[i + 1] / resistances[i])
    inv_t = inv_a + x * (inv_b - inv_a)
    if not inv_t > 0:
        raise ValueError(f'{r} ohms is too far out of the table')
    return 1 / inv_t - 273.15


class InvalidInputError(TypeError, ValueError):
    """The input is not bytes nor a hex string. A TypeError (what 1.7 raised) and a ValueError."""


def to_bytes(value: Optional[Hex]) -> Optional[bytes]:
    """bytes, bytearray, memoryview or a hex string (spaces allowed) to bytes; None stays None."""
    if value is None:
        return None
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value)
    if isinstance(value, str):
        try:
            return bytes.fromhex(value)
        except ValueError:
            raise InvalidInputError(f'not a hex string: {value[:40]!r}') from None
    raise InvalidInputError(f'expected bytes or a hex string, not {type(value).__name__}')


def required_bytes(value: Hex) -> bytes:
    """Like to_bytes, but None is an error too (the EPC or beacon of the 1.x tag classes)."""
    if value is None:
        raise InvalidInputError('expected bytes or a hex string, not None')
    return to_bytes(value)


def read_raw(data_def: Sequence[SenseidDataDef], payload: bytes) -> Union[List[Tuple[SenseidDataDef, float]], TagStatus]:
    """The raw value of each channel (padding skipped), or BAD_PAYLOAD if the payload is too short.

    Bytes after the last channel are ignored (readers pad the EPC or read more USER words than a type needs)."""
    raws = []
    offset = 0
    for d in data_def:
        size = d.type.size
        if offset + size > len(payload):
            return TagStatus.BAD_PAYLOAD
        if d.type is not SenseidValueType.PADDING:
            raws.append((d, struct.unpack_from(d.type.struct_format, payload, offset)[0]))
        offset += size
    return raws


def convert_one(d: SenseidDataDef, raw) -> Tuple[Optional[float], TagStatus]:
    """One raw value to its value in units: sentinels, then transform, then valid_range."""
    if raw in d.sentinels:
        return None, d.sentinels[raw]
    try:
        if d.transform is SenseidTransformType.LINEAR:
            value = d.coefficients[0] + d.coefficients[1] * raw
        elif d.transform in _THERMISTORS:
            if d.type is SenseidValueType.FLOAT:
                r_thermistor = raw            # Farsens: the tag reports the resistance in ohms
                if not r_thermistor > 0:
                    return None, TagStatus.INVALID
            else:
                if raw >= ADC12_FULL_SCALE:
                    return None, TagStatus.NO_PROBE
                if raw <= 0:
                    return None, TagStatus.PROBE_SHORT
                r_thermistor = raw * HALF_BRIDGE_OHMS / (ADC12_FULL_SCALE - raw)
            if d.transform is SenseidTransformType.THERMISTOR_TABLE:
                value = thermistor_table_celsius(r_thermistor, d.coefficients)
            else:
                value = thermistor_beta_celsius(r_thermistor, *d.coefficients)
        elif d.transform is SenseidTransformType.LDR:
            exponent = (int(raw) >> 12) & 0x0F
            fraction = int(raw) & 0x0FFF
            c = d.coefficients[0] if d.coefficients else 1.0
            value = c * (2 ** exponent) * fraction
        else:
            value = raw
    except (ArithmeticError, ValueError, TypeError):
        return None, TagStatus.INVALID
    if isinstance(value, float) and not math.isfinite(value):
        return None, TagStatus.INVALID
    if d.valid_range is not None and not d.valid_range[0] <= value <= d.valid_range[1]:
        return None, TagStatus.OUT_OF_RANGE
    return value, TagStatus.OK


def convert(pairs: Iterable[Tuple[SenseidDataDef, float]]) -> Tuple[Optional[List[SenseidData]], TagStatus]:
    """Raw values to SenseidData. All or nothing: the first channel that fails gives the status."""
    data = []
    for d, raw in pairs:
        value, status = convert_one(d, raw)
        if status is not TagStatus.OK:
            return None, status
        data.append(SenseidData(magnitude=d.magnitude, magnitude_short=d.magnitude_short, unit_long=d.unit_long,
                                unit_short=d.unit_short, value=value))
    return data, TagStatus.OK


def decode(data_def: Sequence[SenseidDataDef], payload: Optional[bytes]) -> Tuple[Optional[List[SenseidData]], TagStatus]:
    """The channels of a type from its payload bytes (None: the data was not read)."""
    if payload is None:
        return None, TagStatus.NO_DATA
    raws = read_raw(data_def, payload)
    if isinstance(raws, TagStatus):
        return None, raws
    return convert(raws)
