"""Farsens RM RAIN tags: product id in the EPC, the data in USER memory. The parsing is in `senseid.parsers.uhf`."""
from dataclasses import dataclass
from typing import Optional

from dataclasses_json import dataclass_json

from ..decode import Hex, required_bytes
from ..model import SenseidTag, init_parsed
from ..uhf import farsens_fields, user_mem_bytes


@dataclass_json
@dataclass
class SenseidFarsensTag(SenseidTag):
    """`SenseidFarsensTag(epc, user_mem_hex)`: EPC PEN `00 00 00 A9 3C` + product id (5, big-endian) + SN; USER
    memory datagram (USER 0x100) preamble 0xAA + fw + channels.

    A plain RAIN tag ("Rain ID") if the EPC is not Farsens'. Raises InvalidInputError (a TypeError) if epc is
    not bytes nor hex; a USER memory that is not hex counts as not read."""

    def __init__(self, epc: Optional[Hex] = None, user_mem_hex: Optional[Hex] = None, **fields):
        init_parsed(self, lambda: farsens_fields(required_bytes(epc), user_mem_bytes(user_mem_hex)), fields)

    def parse(self, epc: Hex, user_mem_hex: Optional[Hex]):
        """Parse again, in place (1.x API)."""
        SenseidTag.__init__(self, **farsens_fields(required_bytes(epc), user_mem_bytes(user_mem_hex)))
