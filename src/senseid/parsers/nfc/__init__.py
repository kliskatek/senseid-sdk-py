"""SenseNFC tags (KL003): the NDEF URI record carries the raw values; BULK reads carry samples.

NDEF: CC file `E1 40 ..`, NDEF TLV `03 len`, a short URI record (`D1 01 len 'U'`, URI prefix code, URI). The raw
values go in the URI:
- `host/page.html#VAL1,VAL2` (current) or `IP:PORT/VAL1,VAL2` (legacy): the default type of the definitions;
- `IP:PORT/TYPE_HEX/VAL1,VAL2`: that type, if the definitions have it.
The values are converted with the channels of the type (transform, valid_range...), as in RAIN and BLE.
"""
import logging
from datetime import datetime
from enum import Enum
from typing import List, Optional, Tuple

from ..decode import Hex, InvalidInputError, convert, to_bytes
from ..definitions import SenseidValueType, definition
from ..model import SenseidTag, SenseidTechnologies
from ..status import TagStatus

logger = logging.getLogger(__name__)


class Endianness(Enum):
    LITTLE = False
    BIG = True


URI_PREFIXES = {
    0x00: "", 0x01: "http://www.", 0x02: "https://www.", 0x03: "http://", 0x04: "https://", 0x05: "tel:",
    0x06: "mailto:", 0x07: "ftp://anonymous:anonymous@", 0x08: "ftp://ftp.", 0x09: "ftps://", 0x0A: "sftp://",
    0x0B: "smb://", 0x0C: "nfs://", 0x0D: "ftp://", 0x0E: "dav://", 0x0F: "news:", 0x10: "telnet://",
    0x11: "imap:", 0x12: "rtsp://", 0x13: "urn:", 0x14: "pop:", 0x15: "sip:", 0x16: "sips:", 0x17: "tftp:",
    0x18: "btspp://", 0x19: "btl2cap://", 0x1A: "btgoep://", 0x1B: "tcpobex://", 0x1C: "irdaobex://",
    0x1D: "file://", 0x1E: "urn:epc:id:", 0x1F: "urn:epc:tag:", 0x20: "urn:epc:pat:", 0x21: "urn:epc:raw:",
    0x22: "urn:epc:", 0x23: "urn:nfc:",
}


def convert_to_uint(data, uint_size, endianness):
    """Raw bytes to unsigned integers of uint_size bytes (a trailing incomplete group is dropped)."""
    if data is None:
        return None
    result = []
    for i in range(0, len(data) - uint_size + 1, uint_size):
        result.append(int.from_bytes(bytes(data[i:i + uint_size]), 'big' if endianness else 'little'))
    return result


def _tag(uid: Optional[str], name: str, description: str, status: TagStatus, data=None, type_def=None,
         timestamp: Optional[datetime] = None) -> SenseidTag:
    tag = SenseidTag(technology=SenseidTechnologies.NFC, fw_version=None, sn=None, id=uid or '', name=name,
                     description=description, data=data, status=status,
                     datasheet_url=type_def.datasheet_url if type_def else None,
                     store_url=type_def.store_url if type_def else None)
    if timestamp is not None:
        tag.timestamp = timestamp
    return tag


def _unknown_tag(uid: Optional[str] = None) -> SenseidTag:
    return _tag(uid, 'NFC Tag', 'Unknown NFC tag', TagStatus.NOT_SENSEID)


_SIGNED_TYPES = (SenseidValueType.INT8, SenseidValueType.INT16, SenseidValueType.INT16BE)


def _as_channel_type(d, raw):
    """A raw value as its channel type: a word of a signed type is two's complement.

    BULK words arrive as unsigned (`convert_to_uint`), and SenseNFC firmware before 17-dic-2026 wrote the NDEF value
    unsigned too (-5.00 C as "65036"); the current firmware writes "-0500", which is already negative."""
    if d.type in _SIGNED_TYPES and isinstance(raw, int):
        bits = 8 * d.type.size
        if 1 << (bits - 1) <= raw < 1 << bits:
            return raw - (1 << bits)
    return raw


def _values(type_def, raw_values) -> Tuple[Optional[list], TagStatus]:
    if not raw_values:
        return None, TagStatus.NO_DATA
    if len(raw_values) < len(type_def.data_def):
        return None, TagStatus.BAD_PAYLOAD
    return convert((d, _as_channel_type(d, raw)) for d, raw in zip(type_def.data_def, raw_values))


def _uri(ndef: bytes) -> Optional[str]:
    """The URI of the first record, without its prefix; None if this is not a SenseNFC NDEF."""
    if len(ndef) < 11:
        logger.debug('NDEF too short: %d bytes', len(ndef))
        return None
    if ndef[0] != 0xE1 or ndef[1] != 0x40:
        logger.debug('Not a CC file: %02X %02X', ndef[0], ndef[1])
        return None
    if ndef[4] != 0x03:
        logger.debug('Not an NDEF TLV: %02X', ndef[4])
        return None
    if ndef[9] != 0x55:
        logger.debug('NDEF record is not a URI: %02X', ndef[9])
        return None
    end = min(11 + ndef[8] - 1, len(ndef))      # the payload length counts the URI prefix code
    return ''.join(chr(b) for b in ndef[11:end] if b not in (0xFE, 0x00))


def _extract_type_and_values(url_part: str) -> Tuple[int, Optional[List[int]]]:
    """Type id and raw values from the URI (see the module docstring)."""
    d = definition('nfc')
    try:
        if '#' in url_part:
            return d.default_type, [int(v) for v in url_part.split('#', 1)[1].split(',')]
        if '/' not in url_part:
            return d.default_type, None
        parts = url_part.split('/')
        data_part = parts[-1]
        if len(parts) >= 3:
            try:
                type_id = int(parts[-2], 16)
                if type_id in d.types:
                    return type_id, [int(v) for v in data_part.split(',')]
            except ValueError:
                pass
        if ',' in data_part:
            return d.default_type, [int(v) for v in data_part.split(',')]
    except ValueError as e:
        logger.debug('No values in the NDEF URI %r: %s', url_part, e)
    return d.default_type, None


def parse_nfc_ndef(ndef_data: Hex, uid: Optional[str] = None) -> Tuple[Optional[SenseidTag], Optional[int]]:
    """Parse an NDEF read into (SenseidTag, type id); the type id is what the BULK samples are parsed with.

    Never raises: a tag that is not SenseNFC's gives ("NFC Tag", None)."""
    try:
        ndef = to_bytes(ndef_data) or b''
    except InvalidInputError:
        logger.debug('NDEF is not bytes nor hex: %r', ndef_data)
        return _unknown_tag(uid), None
    url_part = _uri(ndef)
    if url_part is None:
        return _unknown_tag(uid), None
    type_id, raw_values = _extract_type_and_values(url_part)
    type_def = definition('nfc').types.get(type_id)
    if type_def is None:
        return _unknown_tag(uid), None
    data, status = _values(type_def, raw_values)
    tag = _tag(uid, type_def.name, type_def.description, status, data=data, type_def=type_def)
    logger.debug('NDEF parsed -> %s', tag)
    return tag, type_id


def parse_nfc(ndef_data: Hex, uid: Optional[str] = None) -> SenseidTag:
    """Parse an NDEF read (as parse_nfc_ndef, without the type id)."""
    return parse_nfc_ndef(ndef_data, uid)[0]


def parse_nfc_bulk_sample(raw_values: list, sample_index: int, type_id: int, uid: Optional[str] = None,
                          timestamp=None) -> Optional[SenseidTag]:
    """One BULK sample (one raw value per channel) of a type found by a previous NDEF read; None if unknown type."""
    type_def = definition('nfc').types.get(type_id)
    if type_def is None:
        return None
    data, status = _values(type_def, raw_values)
    return _tag(uid, type_def.name, f'{type_def.description} (sample {sample_index})', status, data=data,
                type_def=type_def, timestamp=timestamp)
