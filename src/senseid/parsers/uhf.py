"""RAIN (UHF) reads: tell the family apart and decode it.

| EPC | Family | Data |
|---|---|---|
| Farsens PEN `00 00 00 A9 3C` + product id (5) + SN | Farsens RM | USER memory: preamble 0xAA, fw, channels |
| SenseID PEN `00 00 00 F1 D3` + type + 0xFF + SN (5) | SenseRead | USER memory: fw, channels, QoS byte |
| SenseID PEN + type + fw + SN (3) + channels | SenseID | in the EPC, from byte 10 |
| anything else | plain RAIN tag ("Rain ID") | none |

`parse_rain()` is what the readers use. The 1.x classes (`SenseidRainTag`, `SenseidSenseReadTag`,
`SenseidFarsensTag`) are thin wrappers over the `*_fields()` functions of this module.
"""
import logging
from typing import Optional

from .decode import Hex, InvalidInputError, decode, to_bytes
from .definitions import definition
from .model import SenseidTag, SenseidTechnologies
from .status import TagStatus

logger = logging.getLogger(__name__)

SENSEID_HEADER_LEN = 10       # PEN (5) + type + fw + SN (3)
SENSEREAD_EPC_LEN = 12        # PEN (5) + type + marker + SN (5)
FARSENS_HEADER_LEN = 10       # PEN (5) + product id (5)


def _rain_id(epc: bytes) -> dict:
    return _fields(epc.hex().upper(), 'Rain ID', 'Standard Rain ID tag', TagStatus.NOT_SENSEID)


def _fields(tag_id: str, name: str, description: str, status: TagStatus, fw_version=None, sn=None, data=None,
            type_def=None) -> dict:
    return {'technology': SenseidTechnologies.RAIN, 'fw_version': fw_version, 'sn': sn, 'id': tag_id, 'name': name,
            'description': description, 'data': data, 'status': status,
            'datasheet_url': type_def.datasheet_url if type_def else None,
            'store_url': type_def.store_url if type_def else None}


# ── Which family ──

def is_farsens_epc(epc: bytes) -> bool:
    pen = definition('farsens').pen_header
    return bool(pen) and epc[:len(pen)] == pen and len(epc) >= FARSENS_HEADER_LEN


def is_senseread_epc(epc: bytes) -> bool:
    """SenseID PEN and the SenseRead marker (0xFF) where a SenseID tag has its fw version, and a full 12-byte EPC."""
    d = definition('senseread')
    return (bool(d.pen_header) and len(epc) >= SENSEREAD_EPC_LEN and epc[:len(d.pen_header)] == d.pen_header
            and epc[len(d.pen_header) + 1] == d.epc_family_marker)


def is_senseid_epc(epc: bytes) -> bool:
    pen = definition('rain').pen_header
    return (bool(pen) and len(epc) >= SENSEID_HEADER_LEN and epc[:len(pen)] == pen
            and epc[len(pen) + 1] != definition('senseread').epc_family_marker)


# ── Each family: the fields of its SenseidTag ──

def senseid_fields(epc: bytes) -> dict:
    """SenseID: type, fw version, SN and the channels, all in the EPC."""
    if not is_senseid_epc(epc):
        return _rain_id(epc)
    type_id, fw_version = epc[5], epc[6]
    type_def = definition('rain').types.get(type_id)
    if type_def is None:
        # Whole EPC as id: we do not know where the identity ends (helps to spot a new type before its YAML entry).
        return _fields(epc.hex().upper(), 'Unknown SenseID type', 'Unknown SenseID type', TagStatus.UNKNOWN_TYPE)
    data, status = decode(type_def.data_def, epc[SENSEID_HEADER_LEN:])
    return _fields(epc[:SENSEID_HEADER_LEN].hex().upper(), type_def.name, type_def.description, status,
                   fw_version=fw_version, sn=int.from_bytes(epc[7:10], 'big'), data=data, type_def=type_def)


def senseread_fields(epc: bytes, user_mem: Optional[bytes]) -> dict:
    """SenseRead: type and SN in the EPC; fw version and channels in the USER memory datagram."""
    if not is_senseread_epc(epc):
        return _rain_id(epc)
    d = definition('senseread')
    tag_id = epc[:SENSEREAD_EPC_LEN].hex().upper()
    sn = int.from_bytes(epc[7:12], 'big')
    type_def = d.types.get(epc[5])
    if type_def is None:
        return _fields(tag_id, 'Unknown senseRead type', 'Unknown senseRead type', TagStatus.UNKNOWN_TYPE, sn=sn)
    fw_version, data, status = None, None, TagStatus.NO_DATA
    if user_mem:
        if user_mem[0] in d.skip_when.fw_version:
            status = TagStatus.STALE        # the R100 had not refreshed the SPI buffer yet
        else:
            fw_version = user_mem[0]
            data, status = decode(type_def.data_def, user_mem[1:])
    return _fields(tag_id, type_def.name, type_def.description, status, fw_version=fw_version, sn=sn, data=data,
                   type_def=type_def)


def farsens_fields(epc: bytes, user_mem: Optional[bytes]) -> dict:
    """Farsens RM: product id in the EPC; preamble, fw version and channels in the USER memory datagram."""
    if not is_farsens_epc(epc):
        return _rain_id(epc)
    d = definition('farsens')
    tag_id = epc.hex().upper()
    product_id = int.from_bytes(epc[5:10], 'big')
    sn = int.from_bytes(epc[10:], 'big') if len(epc) > FARSENS_HEADER_LEN else None
    type_def = d.types.get(product_id)
    if type_def is None:
        return _fields(tag_id, 'Unknown Farsens type', f'Unknown Farsens productId 0x{product_id:02X}',
                       TagStatus.UNKNOWN_TYPE, sn=sn)
    fw_version, data, status = None, None, TagStatus.NO_DATA
    if user_mem and len(user_mem) >= d.data_index:
        if user_mem[0] != d.preamble:
            status = TagStatus.STALE        # SPI not armed yet, or another layout
        else:
            fw_version = user_mem[1]
            data, status = decode(type_def.data_def, user_mem[d.data_index:])
    return _fields(tag_id, type_def.name, type_def.description, status, fw_version=fw_version, sn=sn, data=data,
                   type_def=type_def)


def user_mem_bytes(user_mem: Optional[Hex]) -> Optional[bytes]:
    """The USER memory read as bytes; None if there is none or it is not hex (the tag is still reported)."""
    try:
        return to_bytes(user_mem) or None
    except InvalidInputError:
        logger.debug('USER memory is not hex: %r', user_mem)
        return None


def parse_rain(epc: Hex, user_mem: Optional[Hex] = None) -> Optional[SenseidTag]:
    """Parse one RAIN read. user_mem: the USER memory words read with the EPC (SENSEREAD mode), if any.

    Never raises. Returns None (and logs at debug level) when the EPC is not bytes nor hex."""
    from .farsens import SenseidFarsensTag
    from .rain import SenseidRainTag
    from .senseread import SenseidSenseReadTag

    try:
        epc_bytes = to_bytes(epc)
    except InvalidInputError:
        logger.debug('Not a hex EPC: %r', epc)
        return None
    if epc_bytes is None:
        return None
    user = user_mem_bytes(user_mem)
    pen = definition('farsens').pen_header
    if pen and epc_bytes[:len(pen)] == pen:
        return SenseidFarsensTag._from_fields(farsens_fields(epc_bytes, user))
    if is_senseread_epc(epc_bytes):
        return SenseidSenseReadTag._from_fields(senseread_fields(epc_bytes, user))
    return SenseidRainTag._from_fields(senseid_fields(epc_bytes))


def senseread_read_plan() -> dict:
    """The embedded USER memory read of SENSEREAD mode: one read that covers SenseRead and Farsens datagrams."""
    senseread, farsens = definition('senseread'), definition('farsens')
    return {
        'memory_bank': senseread.memory_bank.value,
        'word_offset': senseread.word_offset,
        'word_count': max(senseread.word_count, farsens.word_count),
    }
