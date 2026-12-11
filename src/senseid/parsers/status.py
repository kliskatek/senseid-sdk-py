"""Why a tag has data or not: `SenseidTag.status`."""
from enum import Enum


class TagStatus(str, Enum):
    """The state of a parsed tag. `data` is set only with OK; with any other status `data` is None.

    It is a `str`, so it compares with and serialises as its value (`tag.status == 'no_probe'`).
    The names shared with the SenseBLE app (`BeaconStatus` in `BeaconParser.kt`) mean the same there.
    """
    OK = 'ok'                                    # data decoded
    NOT_SENSEID = 'not_senseid'                  # a plain RAIN, BLE or NFC tag: no Kliskatek sensor data
    UNKNOWN_TYPE = 'unknown_type'                # Kliskatek tag of a type that the definitions do not have
    UNSUPPORTED_VERSION = 'unsupported_version'  # firmware older than the definitions support (BLE v1)
    NO_DATA = 'no_data'                          # sensor tag read without its data (SENSEID mode on a SenseRead tag)
    STALE = 'stale'                              # the tag had not refreshed its datagram yet (SenseRead, Farsens)
    BAD_PAYLOAD = 'bad_payload'                  # fewer bytes or values than the type needs
    OUT_OF_RANGE = 'out_of_range'                # a value outside the valid_range of its channel
    NO_PROBE = 'no_probe'                        # NTC probe not connected (CTN raw code 4095)
    PROBE_SHORT = 'probe_short'                  # NTC probe shorted (CTN raw code 0)
    INVALID = 'invalid'                          # the raw value cannot be converted (NaN, resistance <= 0...)

    def __str__(self) -> str:
        return self.value
