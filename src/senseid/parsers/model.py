"""What every parser returns: a SenseidTag with its SenseidData."""
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import List, Optional

from dataclasses_json import dataclass_json

from .status import TagStatus


class SenseidTechnologies(Enum):
    RAIN = 'RAIN'
    BLE = 'BLE'
    NFC = 'NFC'


@dataclass_json
@dataclass
class SenseidData:
    magnitude: str
    magnitude_short: str
    unit_long: str
    unit_short: str
    value: float


@dataclass_json
@dataclass
class SenseidTag:
    """A tag as the parsers and the readers give it.

    `data` is the list of channels in units, or None; `status` says why (`TagStatus`). `id` is what identifies the
    tag: the EPC (RAIN), the MAC (BLE) or the UID (NFC)."""
    technology: SenseidTechnologies
    fw_version: Optional[int]
    sn: Optional[int]
    id: str
    name: str
    description: str
    data: Optional[List[SenseidData]]
    timestamp: datetime = field(default_factory=datetime.now)
    datasheet_url: Optional[str] = field(default=None)
    store_url: Optional[str] = field(default=None)
    status: Optional[TagStatus] = field(default=None)

    @classmethod
    def _from_fields(cls, fields: dict):
        """An instance of cls with these field values, without running the parsing constructor of a subclass."""
        tag = cls.__new__(cls)
        SenseidTag.__init__(tag, **fields)
        return tag


def init_parsed(tag: SenseidTag, parse, fields: dict):
    """__init__ of the 1.x tag classes: parse when given the raw read, or take the fields as given (from_dict)."""
    SenseidTag.__init__(tag, **(fields if fields else parse()))
