"""Network readers that announce themselves by mDNS (`_http._tcp.local.`): Impinj Speedway and R700, ThingMagic M6.

Readers are kept by mDNS service name, so a removal is found even when the address record has already expired,
and an update (new IP, or an R700 that changes between IoT and LLRP mode) replaces the reader. The service
callbacks only queue the change: resolving the address and probing the R700 run on the source's own thread.
"""
import importlib
import logging
import queue
import ssl
import urllib.error
import urllib.request
from typing import Optional

from ..model import SenseidReaderConnectionInfo, SupportedSenseidReader
from .source import DiscoverySource

logger = logging.getLogger(__name__)

SERVICE_TYPES = ['_http._tcp.local.']

# The R700 has a self-signed certificate.
_no_verify_ctx = ssl.create_default_context()
_no_verify_ctx.check_hostname = False
_no_verify_ctx.verify_mode = ssl.CERT_NONE


def _is_iot_mode(ip: str, timeout: float = 2.0) -> bool:
    """Whether an Impinj R700 is in IoT mode: its REST API answers (2xx, or an HTTP error such as 401).
    No answer: LLRP mode. Not checked yet on the bench whether an R700 in LLRP mode answers HTTPS."""
    try:
        urllib.request.urlopen(urllib.request.Request(f'https://{ip}/api/v1/system', method='GET'),
                               timeout=timeout, context=_no_verify_ctx)
        return True
    except urllib.error.HTTPError:
        return True
    except Exception:  # noqa: BLE001
        return False


def reader_kind(name: str) -> Optional[str]:
    """Which reader an mDNS service name announces, or None."""
    if 'SpeedwayR' in name:
        return 'speedway'           # Impinj R120/R220/R420: always LLRP
    if name.startswith('impinj-'):
        return 'r700'               # Impinj R700: IoT or LLRP
    if 'ThingMagic Mercury' in name:
        return 'mercury'            # ThingMagic M6 ('ThingMagic Mercury 6 (m6-xxxxxx)'): LLRP, own driver
    return None


class MulticastDnsServiceDiscoveryScanner(DiscoverySource):
    NAME = 'mdns'
    INSTALL_HINT = 'pip install "senseid[discovery]" (zeroconf)'
    RETRY_S = 10.0              # without a network, try to open zeroconf again after this
    RESOLVE_TIMEOUT_MS = 3000

    def __init__(self, notification_callback=None, removal_callback=None, autostart: bool = False):
        self._queue: "queue.Queue" = queue.Queue()
        self._zeroconf = None
        self._browser = None
        self._ips = {}              # service name -> IP it had
        super().__init__(notification_callback, removal_callback, autostart)

    def _open(self):
        importlib.import_module('zeroconf')      # ImportError: the source is off
        self._queue = queue.Queue()

    def _wake(self):
        self._queue.put(None)

    def _on_service_state_change(self, zeroconf, service_type: str, name: str, state_change):
        if reader_kind(name) is not None:
            self._queue.put((service_type, name, state_change))

    def _open_zeroconf(self) -> bool:
        from zeroconf import IPVersion, ServiceBrowser, Zeroconf
        try:
            self._zeroconf = Zeroconf(ip_version=IPVersion.V4Only)
            self._browser = ServiceBrowser(self._zeroconf, SERVICE_TYPES, handlers=[self._on_service_state_change])
            self._error_logged = None
            return True
        except Exception as e:  # noqa: BLE001
            self._log_error(e)
            self._close()
            return False

    def _close(self):
        browser, zc = self._browser, self._zeroconf
        self._browser = self._zeroconf = None
        if browser is not None:
            browser.cancel()
        if zc is not None:
            zc.close()

    def _run(self):
        while not self._open_zeroconf():
            if self._stop_event.wait(self.RETRY_S):
                return
        while not self._stop_event.is_set():
            item = self._queue.get()
            if item is None or self._stop_event.is_set():
                continue
            try:
                self._handle(*item)
            except Exception as e:  # noqa: BLE001
                self._log_error(e)

    def _resolve_ip(self, service_type: str, name: str) -> Optional[str]:
        from zeroconf import IPVersion
        info = self._zeroconf.get_service_info(service_type, name, timeout=self.RESOLVE_TIMEOUT_MS)
        if info is None:
            return None
        addresses = info.parsed_addresses(IPVersion.V4Only)
        return addresses[0] if addresses else None

    def _handle(self, service_type: str, name: str, state_change):
        from zeroconf import ServiceStateChange
        if state_change is ServiceStateChange.Removed:
            self._ips.pop(name, None)
            self._drop(name)
            return
        ip = self._resolve_ip(service_type, name)
        if ip is None:
            return
        if state_change is ServiceStateChange.Updated and self._ips.get(name) == ip and name in self._known:
            return              # nothing that matters changed (a TXT record refresh)
        kind = reader_kind(name)
        if kind == 'speedway':
            driver = SupportedSenseidReader.IMPINJ_LLRP
        elif kind == 'mercury':
            driver = SupportedSenseidReader.THINGMAGIC_LLRP
        else:
            driver = SupportedSenseidReader.IMPINJ_IOT if _is_iot_mode(ip) else SupportedSenseidReader.IMPINJ_LLRP
        self._ips[name] = ip
        self._put(name, SenseidReaderConnectionInfo(driver=driver, connection_string=ip))
