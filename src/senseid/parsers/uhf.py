"""RAIN (UHF) reads: tell the family apart and parse with the right parser.

One place for what every UHF driver used to repeat:
- Farsens PEN at the start of the EPC: a Farsens RM tag (data in USER memory);
- SenseID PEN with the 0xFF family marker at byte 6: a SenseRead tag (data in USER memory);
- anything else: a SenseID tag (data in the EPC) or a plain RAIN tag ("Rain ID").
"""
import logging
from typing import Optional, Union

from . import SenseidTag

logger = logging.getLogger(__name__)

Hex = Union[str, bytes, bytearray]


def _hex(value: Optional[Hex]) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).hex().upper()
    return str(value).replace(' ', '').upper()


def parse_rain(epc: Hex, user_mem: Optional[Hex] = None) -> Optional[SenseidTag]:
    """Parse one RAIN read. user_mem: the USER memory words read with the EPC (SENSEREAD mode), if any.

    Returns None (and logs at debug level) when the EPC is not valid hex."""
    from .farsens import SenseidFarsensTag
    from .farsens.yaml import SENSEID_FARSENS_DEF
    from .rain import SenseidRainTag
    from .senseread import SenseidSenseReadTag, is_senseid_senseread_epc

    epc_hex = _hex(epc)
    try:
        epc_bytes = bytes.fromhex(epc_hex)
    except (TypeError, ValueError):
        logger.debug('Not a hex EPC: %r', epc)
        return None
    user_hex = _hex(user_mem) or None
    try:
        if epc_bytes[:len(SENSEID_FARSENS_DEF.pen_header)] == bytes(SENSEID_FARSENS_DEF.pen_header):
            return SenseidFarsensTag(epc=epc_hex, user_mem_hex=user_hex)
        if is_senseid_senseread_epc(epc_bytes):
            return SenseidSenseReadTag(epc=epc_hex, user_mem_hex=user_hex)
        return SenseidRainTag(epc=epc_hex)
    except Exception:  # noqa: BLE001
        logger.debug('Could not parse EPC %s (user %s)', epc_hex, user_hex, exc_info=True)
        return None


def senseread_read_plan() -> dict:
    """The embedded USER memory read of SENSEREAD mode: one read that covers SenseRead and Farsens datagrams."""
    from .farsens.yaml import SENSEID_FARSENS_DEF
    from .senseread.yaml import SENSEID_SENSEREAD_DEF
    return {
        'memory_bank': SENSEID_SENSEREAD_DEF.memory_bank.value,
        'word_offset': SENSEID_SENSEREAD_DEF.word_offset,
        'word_count': max(SENSEID_SENSEREAD_DEF.word_count, SENSEID_FARSENS_DEF.word_count),
    }
