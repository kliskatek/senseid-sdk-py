"""SenseRead RAIN tags (KL004): type and SN in the EPC, the data in USER memory. The parsing is in `senseid.parsers.uhf`."""
from dataclasses import dataclass
from typing import Optional

from dataclasses_json import dataclass_json

from ..decode import Hex, required_bytes
from ..model import SenseidTag, init_parsed
from ..uhf import is_senseread_epc, senseread_fields, user_mem_bytes


def is_senseid_senseread_epc(epc_bytes) -> bool:
    """True if the EPC is a SenseRead one: SenseID PEN, the 0xFF marker at byte 6 and 12 bytes."""
    if epc_bytes is None:
        return False
    return is_senseread_epc(bytes(epc_bytes))


@dataclass_json
@dataclass
class SenseidSenseReadTag(SenseidTag):
    """`SenseidSenseReadTag(epc, user_mem_hex)`: EPC layout PEN (5) + type + 0xFF + SN (5); USER memory datagram
    fw (1) + channels (little-endian) + QoS byte added by the R100.

    A plain RAIN tag ("Rain ID") if the EPC is not SenseRead's. Raises InvalidInputError (a TypeError) if epc is
    not bytes nor hex; a USER memory that is not hex counts as not read."""

    def __init__(self, epc: Optional[Hex] = None, user_mem_hex: Optional[Hex] = None, **fields):
        init_parsed(self, lambda: senseread_fields(required_bytes(epc), user_mem_bytes(user_mem_hex)), fields)

    def parse(self, epc: Hex, user_mem_hex: Optional[Hex]):
        """Parse again, in place (1.x API)."""
        SenseidTag.__init__(self, **senseread_fields(required_bytes(epc), user_mem_bytes(user_mem_hex)))
