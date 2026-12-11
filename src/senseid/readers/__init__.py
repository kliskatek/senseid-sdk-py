"""SenseID readers: one API for every supported reader.

    from senseid.readers import SenseidReaderConnectionInfo, SupportedSenseidReader, create_SenseidReader

    reader = create_SenseidReader(SenseidReaderConnectionInfo(SupportedSenseidReader.ZEBRA_LLRP, '192.168.1.10'))
    if reader.connect('192.168.1.10'):
        reader.start_inventory_async(print)
        ...
        reader.disconnect()

Callbacks are called from a thread of the SDK, never from the reader's own I/O thread; see `base.SenseidReader`.
"""
from typing import Optional, Union

from .base import SenseidReader
from .model import (ReaderState, SenseidReaderConnectionInfo, SenseidReaderDetails, SenseidReaderError,
                    SenseidReaderMode, SupportedSenseidReader)

__all__ = ['SenseidReader', 'ReaderState', 'SenseidReaderConnectionInfo', 'SenseidReaderDetails',
           'SenseidReaderError', 'SenseidReaderMode', 'SupportedSenseidReader', 'create_SenseidReader',
           'get_supported_readers']

def _acr1552():
    from .acr1552 import SenseidAcr1552
    return SenseidAcr1552


def _impinj_iot():
    from .impinj_iot import SenseidImpinjIot
    return SenseidImpinjIot


def _impinj_llrp():
    from .impinj_llrp import SenseidImpinjLlrp
    return SenseidImpinjLlrp


def _klsblelcr():
    from .klsblelcr import SenseidKlSbleLcr
    return SenseidKlSbleLcr


def _nurapy():
    from .nurapy import SenseidNurapy
    return SenseidNurapy


def _redrcp():
    from .redrcp import SenseidReaderRedRcp
    return SenseidReaderRedRcp


def _thingmagic_llrp():
    from .thingmagic_llrp import SenseidThingMagicLlrp
    return SenseidThingMagicLlrp


def _zebra_llrp():
    from .zebra_llrp import SenseidZebraLlrp
    return SenseidZebraLlrp


# driver -> (loader of its class, pip extra that installs its dependencies). The loaders import on first use (a
# driver's dependencies are only needed if it is used) with plain import statements, so that PyInstaller and other
# freezers find every driver.
_DRIVERS = {
    SupportedSenseidReader.ACR1552: (_acr1552, 'nfc'),
    SupportedSenseidReader.IMPINJ_IOT: (_impinj_iot, 'impinj'),
    SupportedSenseidReader.IMPINJ_LLRP: (_impinj_llrp, 'impinj'),
    SupportedSenseidReader.KLSBLELCR: (_klsblelcr, 'sble'),
    SupportedSenseidReader.NURAPY: (_nurapy, 'nur'),
    SupportedSenseidReader.REDRCP: (_redrcp, 'redrcp'),
    SupportedSenseidReader.THINGMAGIC_LLRP: (_thingmagic_llrp, 'thingmagic'),
    SupportedSenseidReader.ZEBRA_LLRP: (_zebra_llrp, 'zebra'),
}


def get_supported_readers():
    return [reader.value for reader in SupportedSenseidReader]


def create_SenseidReader(reader_info: Union[SenseidReaderConnectionInfo, SupportedSenseidReader, str],
                         notification_callback=None) -> SenseidReader:
    """Create the reader object for a driver (not connected yet).

    reader_info: a SenseidReaderConnectionInfo, or just the driver (enum or its name). notification_callback is
    accepted for compatibility and ignored: pass it to start_inventory_async()."""
    username: Optional[str] = None
    password: Optional[str] = None
    if isinstance(reader_info, SenseidReaderConnectionInfo):
        driver = reader_info.driver
        username, password = reader_info.username, reader_info.password
    else:
        driver = reader_info
    driver = SupportedSenseidReader(driver)
    load, extra = _DRIVERS[driver]
    try:
        cls = load()
    except ImportError as e:
        raise ImportError(f'{driver.value} needs extra dependencies: pip install "senseid[{extra}]" ({e})') from e
    if driver == SupportedSenseidReader.IMPINJ_IOT:
        return cls(username=username, password=password)
    return cls()
