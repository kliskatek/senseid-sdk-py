"""SenseBLE beacons (KL002): the same decoding as the SenseBLE Android app (`BeaconParser.kt`).

A beacon is a SenseBLE one when its advertising data has the local name of the definitions ("KL", complete or
shortened) and manufacturer data of company 0xFFFF. The manufacturer data, after the company id, is
type (1) + fw version (1) + channels. The AD structures can come in any order (e.g. flags first).
"""
import logging
from dataclasses import dataclass
from typing import Dict, Optional, Tuple

from dataclasses_json import dataclass_json

from ..decode import Hex, InvalidInputError, decode, required_bytes, to_bytes
from ..definitions import definition
from ..model import SenseidTag, SenseidTechnologies, init_parsed
from ..status import TagStatus

logger = logging.getLogger(__name__)

COMPANY_ID = 0xFFFF
MAC_LEN = 6
_AD_SHORT_NAME = 0x08
_AD_COMPLETE_NAME = 0x09
_AD_MANUFACTURER = 0xFF


def advertising_structures(adv: bytes) -> Tuple[Optional[str], Dict[int, bytes]]:
    """Local name and manufacturer data by company id, from the AD structures (length, type, data).

    Stops at a zero length (padding) or at a structure that runs past the end."""
    name: Optional[str] = None
    manufacturer: Dict[int, bytes] = {}
    i = 0
    while i < len(adv):
        length = adv[i]
        if length == 0 or i + 1 + length > len(adv):
            break
        ad_type, data = adv[i + 1], adv[i + 2:i + 1 + length]
        if ad_type in (_AD_COMPLETE_NAME, _AD_SHORT_NAME) and (name is None or ad_type == _AD_COMPLETE_NAME):
            name = data.decode('utf-8', errors='replace')
        elif ad_type == _AD_MANUFACTURER and len(data) >= 2:
            manufacturer.setdefault(int.from_bytes(data[:2], 'little'), data[2:])
        i += 1 + length
    return name, manufacturer


def _fields(tag_id: str, name: str, description: str, status: TagStatus, fw_version=None, sn=None, data=None,
            type_def=None) -> dict:
    return {'technology': SenseidTechnologies.BLE, 'fw_version': fw_version, 'sn': sn, 'id': tag_id, 'name': name,
            'description': description, 'data': data, 'status': status,
            'datasheet_url': type_def.datasheet_url if type_def else None,
            'store_url': type_def.store_url if type_def else None}


def ble_fields(beacon: bytes) -> dict:
    """The fields of a SenseidTag from MAC (6 bytes) + advertising data."""
    if len(beacon) < MAC_LEN:
        return _fields(beacon.hex().upper(), 'BLE beacon', 'Standard BLE beacon', TagStatus.BAD_PAYLOAD)
    mac = beacon[:MAC_LEN].hex(sep=':').upper()
    d = definition('ble')
    name, manufacturer = advertising_structures(beacon[MAC_LEN:])
    md = manufacturer.get(COMPANY_ID)
    if name != d.local_name or md is None or len(md) < 2:
        return _fields(mac, 'BLE beacon', 'Standard BLE beacon', TagStatus.NOT_SENSEID)
    type_id, fw_version = md[0], md[1]
    type_def = d.types.get(type_id)
    if type_def is None:
        return _fields(mac, 'Unknown SenseID type', 'Unknown SenseID type', TagStatus.UNKNOWN_TYPE)
    if fw_version < d.min_fw_version:
        return _fields(mac, type_def.name, 'Unsupported SenseID fw version', TagStatus.UNSUPPORTED_VERSION,
                       fw_version=fw_version, sn=0, type_def=type_def)
    data, status = decode(type_def.data_def_for(fw_version), md[2:])
    # The beacon carries no serial number: sn is 0, as in 1.x.
    return _fields(mac, type_def.name, type_def.description, status, fw_version=fw_version, sn=0, data=data,
                   type_def=type_def)


def parse_ble(beacon: Hex, mac: Optional[Hex] = None) -> Optional['SenseidBleTag']:
    """Parse one BLE advertisement. Never raises; None only if the input is not bytes nor hex.

    beacon: MAC (6 bytes) + advertising data, as the readers give it; or, with `mac`, only the advertising data
    (`mac` as bytes or hex, colons allowed)."""
    try:
        raw = to_bytes(beacon)
        if mac is not None:
            raw = to_bytes(mac.replace(':', '') if isinstance(mac, str) else mac) + (raw or b'')
    except InvalidInputError:
        logger.debug('Not a hex beacon: %r (mac %r)', beacon, mac)
        return None
    if raw is None:
        return None
    return SenseidBleTag._from_fields(ble_fields(raw))


@dataclass_json
@dataclass
class SenseidBleTag(SenseidTag):
    """`SenseidBleTag(mac + adv)`: a SenseBLE beacon, or a plain one ("BLE beacon"); id is the MAC.

    Raises InvalidInputError (a TypeError) if the beacon is not bytes nor hex; any content is decoded without
    raising (`status` says why there is no data)."""

    def __init__(self, beacon: Optional[Hex] = None, **fields):
        init_parsed(self, lambda: ble_fields(required_bytes(beacon)), fields)

    def parse_beacon(self, beacon: Hex):
        """Parse again, in place (1.x API)."""
        SenseidTag.__init__(self, **ble_fields(required_bytes(beacon)))
