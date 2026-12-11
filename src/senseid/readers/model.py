"""Reader data model: enums, connection info, details and the error type."""
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional

from dataclasses_json import config, dataclass_json

from ..parsers import SenseidTechnologies


class SenseidReaderMode(Enum):
    SENSEID = 'SENSEID'       # RAIN inventory only, sensor data in EPC (default SenseID family)
    SENSEREAD = 'SENSEREAD'   # RAIN inventory + embedded User-memory read (Kliskatek senseRead, Farsens RM)
    NDEF = 'NDEF'             # NFC: read the NDEF message
    BULK = 'BULK'             # NFC: read the bulk sample buffer


class ReaderState(Enum):
    DISCONNECTED = 'disconnected'
    CONNECTED = 'connected'
    RUNNING = 'running'
    ERROR = 'error'


class SenseidReaderError(Exception):
    """Error reported by a reader, to the error callback or raised by a command.

    error_type values used by the SDK: CONNECTION_LOST, NOT_CONNECTED, BUSY, START_FAILED, plus driver specific ones
    (NFC_TAG_COMMS_ERROR, NFC_RECOVERED).
    """
    CONNECTION_LOST = 'CONNECTION_LOST'
    NOT_CONNECTED = 'NOT_CONNECTED'
    BUSY = 'BUSY'
    START_FAILED = 'START_FAILED'

    def __init__(self, error_type: str, message: str = ''):
        self.error_type = error_type
        self.message = message
        super().__init__(f'{error_type}: {message}')


class SupportedSenseidReader(Enum):
    ACR1552 = 'ACR1552'
    IMPINJ_IOT = 'IMPINJ_IOT'
    IMPINJ_LLRP = 'IMPINJ_LLRP'
    KLSBLELCR = 'KLSBLELCR'
    NURAPY = 'NURAPY'
    REDRCP = 'REDRCP'
    THINGMAGIC_LLRP = 'THINGMAGIC_LLRP'
    ZEBRA_LLRP = 'ZEBRA_LLRP'


@dataclass_json
@dataclass
class SenseidReaderConnectionInfo:
    driver: SupportedSenseidReader
    connection_string: str
    username: Optional[str] = None
    # Never written by to_json()/to_dict(): it would end up in logs and saved files.
    password: Optional[str] = field(default=None, repr=False, metadata=config(exclude=lambda _: True))


@dataclass_json
@dataclass
class SenseidReaderDetails:
    model_name: Optional[str] = None
    region: Optional[str] = None
    firmware_version: Optional[str] = None
    antenna_count: Optional[int] = None
    min_tx_power: Optional[float] = None
    max_tx_power: Optional[float] = None
    technology: Optional[SenseidTechnologies] = None
    serial_number: Optional[str] = None
