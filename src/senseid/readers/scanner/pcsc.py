"""PC/SC readers: the ACR1552 (its PICC interface, the one that talks to NFC tags)."""
import importlib
import logging
from typing import Dict

from ..model import SenseidReaderConnectionInfo, SupportedSenseidReader
from .source import DiscoverySource

logger = logging.getLogger(__name__)


class PcscScanner(DiscoverySource):
    NAME = 'pcsc'
    INSTALL_HINT = 'pip install "senseid[nfc]" (pyscard)'

    def _open(self):
        importlib.import_module('smartcard.System')      # ImportError: the source is off

    @staticmethod
    def _no_service_errors() -> tuple:
        """The pyscard exceptions that mean "no PC/SC service" (their names change between pyscard versions)."""
        import smartcard.Exceptions as e1
        import smartcard.pcsc.PCSCExceptions as e2
        names = ('CardServiceStoppedException', 'CardServiceNotFoundException', 'EstablishContextException')
        return tuple(getattr(m, n) for n in names for m in (e1, e2) if hasattr(m, n))

    def _scan(self) -> Dict[str, SenseidReaderConnectionInfo]:
        from smartcard.System import readers
        try:
            names = [str(r) for r in readers()]
        except self._no_service_errors() as e:
            # Windows stops the smart card service when the last reader is unplugged: no service, no readers.
            logger.debug('PC/SC: %s', e)
            names = []
        return {name: SenseidReaderConnectionInfo(driver=SupportedSenseidReader.ACR1552, connection_string=name)
                for name in names if 'ACR1552' in name and 'PICC' in name}
