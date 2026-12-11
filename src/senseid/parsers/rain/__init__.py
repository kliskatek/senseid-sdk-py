"""SenseID RAIN tags: the data in the EPC. The parsing is in `senseid.parsers.uhf`."""
from dataclasses import dataclass
from typing import Optional

from dataclasses_json import dataclass_json

from ..decode import Hex, required_bytes
from ..model import SenseidTag, init_parsed
from ..uhf import senseid_fields


@dataclass_json
@dataclass
class SenseidRainTag(SenseidTag):
    """`SenseidRainTag(epc)`: a SenseID tag, or a plain RAIN tag ("Rain ID") if the EPC is not SenseID's.

    Raises InvalidInputError (a TypeError) if epc is not bytes nor hex. Better: `senseid.parsers.parse_rain()`,
    which also tells SenseRead and Farsens apart and never raises."""

    def __init__(self, epc: Optional[Hex] = None, **fields):
        init_parsed(self, lambda: senseid_fields(required_bytes(epc)), fields)

    def parse_epc(self, epc: Hex):
        """Parse again, in place (1.x API)."""
        SenseidTag.__init__(self, **senseid_fields(required_bytes(epc)))
