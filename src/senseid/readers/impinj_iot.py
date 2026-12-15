import base64
import json
import logging
import ssl
import urllib.error
import urllib.request
import threading
from typing import List, Optional

from impinj_iot import DEFAULT_PASS, DEFAULT_USER, ImpinjIot, ImpinjIotTagReport, RfMode

from ..parsers.senseread.yaml import SENSEID_SENSEREAD_DEF
from ..parsers.uhf import senseread_read_plan
from .base import SenseidReader
from .model import SenseidReaderDetails, SenseidReaderError, SenseidReaderMode

logger = logging.getLogger(__name__)

_NO_VERIFY_CTX = ssl.create_default_context()
_NO_VERIFY_CTX.check_hostname = False
_NO_VERIFY_CTX.verify_mode = ssl.CERT_NONE


def _find_schema_node(obj, key):
    """Depth-first search for the first dict found under `key` anywhere in a
    (possibly deeply nested) JSON-schema structure. Used to pull device
    limits out of the inventory preset schema."""
    if isinstance(obj, dict):
        node = obj.get(key)
        if isinstance(node, dict):
            return node
        for value in obj.values():
            found = _find_schema_node(value, key)
            if found is not None:
                return found
    elif isinstance(obj, list):
        for value in obj:
            found = _find_schema_node(value, key)
            if found is not None:
                return found
    return None


class SenseidImpinjIot(SenseidReader):
    """Impinj R700 through its IoT Device Interface (REST and an NDJSON stream; package `impinj-iot`).

    The reader takes power, antennas, RF mode, the read and the filter only when an inventory starts, so the base
    class restarts the inventory to apply them while running. impinj-iot hands the tags over from a thread of its own;
    when the stream drops, that thread ends without telling anyone, so a watcher reports it. In SENSEREAD the USER read
    goes as one-shot tag accesses (impinj-iot >= 0.6.0), not embedded in the inventory."""

    supported_modes = (SenseidReaderMode.SENSEID, SenseidReaderMode.SENSEREAD)
    restart_to_apply = True
    WATCH_PERIOD_S = 0.5

    @staticmethod
    def probe_auth(connection_string: str, timeout: float = 2.0) -> dict:
        """Probe the R700 IoT REST API to learn whether it requires HTTP
        authentication, without connecting. Issues an unauthenticated
        GET /api/v1/system:
          - 200 -> {'auth_required': False, 'auth_scheme': 'none'}
          - 401 -> reads the WWW-Authenticate header to report 'basic'/'digest'
          - unreachable (LLRP mode, offline) -> 'unreachable'
        """
        req = urllib.request.Request(f"https://{connection_string}/api/v1/system", method='GET')
        try:
            urllib.request.urlopen(req, timeout=timeout, context=_NO_VERIFY_CTX)
            return {'auth_required': False, 'auth_scheme': 'none'}
        except urllib.error.HTTPError as e:
            if e.code == 401:
                challenge = (e.headers.get('WWW-Authenticate', '') or '').strip().lower()
                scheme = 'digest' if challenge.startswith('digest') else 'basic'
                return {'auth_required': True, 'auth_scheme': scheme}
            # Any other HTTP status means the REST API answered without
            # demanding auth (e.g. 403/404) -> treat as no auth required.
            return {'auth_required': False, 'auth_scheme': 'none'}
        except Exception:
            return {'auth_required': False, 'auth_scheme': 'unreachable'}

    def __init__(self, username: Optional[str] = None, password: Optional[str] = None):
        super().__init__()
        self.driver = ImpinjIot()
        self._username = username or DEFAULT_USER
        self._password = password or DEFAULT_PASS
        self._ip: Optional[str] = None
        self._fetched: Optional[SenseidReaderDetails] = None
        self._watcher: Optional[threading.Thread] = None
        self._watch_stop = threading.Event()

    def _api_get(self, path: str, timeout: float = 4.0) -> Optional[dict]:
        """Authenticated GET against the reader's REST API, returning parsed JSON or None on any failure. Used for
        fields the low-level driver doesn't expose."""
        if not self._ip:
            return None
        req = urllib.request.Request(f"https://{self._ip}{path}", method='GET')
        token = base64.b64encode(f"{self._username}:{self._password}".encode()).decode()
        req.add_header('Authorization', f'Basic {token}')
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=_NO_VERIFY_CTX) as resp:
                return json.loads(resp.read().decode())
        except Exception:  # noqa: BLE001
            return None

    # ── connection ──────────────────────────────────────

    def _connect(self, connection_string: str):
        self._ip = connection_string
        self._fetched = None
        if not self.driver.connect(ip=connection_string, user=self._username, password=self._password):
            raise ConnectionError(f'The IoT interface of {connection_string} does not answer (address, user and '
                                  f'password, or is the reader in LLRP mode?)')
        details = self._fetch_details()
        self.driver.set_notification_callback(self._on_report)
        self.driver.set_tx_power(details.max_tx_power)
        count = details.antenna_count or 1
        self.driver.set_antenna_config([True] + [False] * (count - 1))
        # SenseID-compatible RF mode: static 246 = M4, BLF 320 kHz, Tari 15.6 us, DR 64/3. LLRP DENSE_READER_M4 would
        # map similar in ETSI, but the tag-side behaviour can differ slightly: pin the static mode.
        self.driver.set_rf_mode(RfMode.STATIC_246)

    def _disconnect(self):
        self._stop_watcher()
        self.driver.set_notification_callback(None)
        self.driver.disconnect()
        self._fetched = None

    def _read_details(self) -> SenseidReaderDetails:
        return self._fetched or self._fetch_details()

    def _fetch_details(self) -> SenseidReaderDetails:
        info = self.driver.get_reader_info()
        if info is None:
            raise ConnectionError(f'{self._ip} did not report its details')
        # The driver reads the firmware from /api/v1/system, which on Octane 10.3 has no firmware field, so it falls
        # back to the REST API spec version (1.x). The real Octane firmware is in /api/v1/system/image ->
        # primaryFirmware ("10.3.0+git...build").
        firmware = info.firmware_version
        image = self._api_get('/api/v1/system/image')
        if image and image.get('primaryFirmware'):
            firmware = image['primaryFirmware'].split('+')[0]
        # /api/v1/caps is gone on Octane 10.3, so the driver returns hardcoded antenna count and power limits. The
        # real ones are in the inventory preset schema: antennaPort.maximum is the antenna count, and
        # transmitPowerCdbm min/max the power limits (in cdBm).
        antenna_count = info.antenna_count
        min_cdbm = info.min_tx_power_cdbm
        max_cdbm = info.max_tx_power_cdbm
        schema = self._api_get('/api/v1/profiles/inventory/presets-schema')
        if schema:
            ap = _find_schema_node(schema, 'antennaPort')
            tp = _find_schema_node(schema, 'transmitPowerCdbm')
            if ap and isinstance(ap.get('maximum'), int):
                antenna_count = ap['maximum']
            if tp:
                if isinstance(tp.get('minimum'), int):
                    min_cdbm = tp['minimum']
                if isinstance(tp.get('maximum'), int):
                    max_cdbm = tp['maximum']
        self._fetched = SenseidReaderDetails(
            model_name=info.model,
            region=info.region,
            firmware_version=firmware,
            antenna_count=antenna_count,
            min_tx_power=min_cdbm / 100.0,
            max_tx_power=max_cdbm / 100.0,
            serial_number=info.serial_number,
        )
        return self._fetched

    # ── settings (all applied at the next start) ────────

    def _get_tx_power(self) -> float:
        return self.driver.get_tx_power()

    def _set_tx_power(self, dbm: float):
        self.driver.set_tx_power(dbm=dbm)

    def _get_antenna_config(self) -> List[bool]:
        return self.driver.get_antenna_config()

    def _set_antenna_config(self, config: List[bool]):
        self.driver.set_antenna_config(config)

    def _apply_mode(self, mode: SenseidReaderMode):
        if mode == SenseidReaderMode.SENSEREAD:
            # One read serves the senseRead tags and the Farsens family, so it asks for the widest word_count of the
            # two yamls (6 words), as the other drivers do; each parser takes only its own bytes. Reading past a
            # tag's datagram is fine on the R700: an EVAL-SREAD-RHAT (3-word datagram) read with 3, 4 and 6 words
            # gave no failed reads and the same valid datagrams per second (fw 10.3.0, 10-dic-2026).
            plan = senseread_read_plan()
            read = {'memoryBank': plan['memory_bank'], 'wordOffset': plan['word_offset'],
                    'wordCount': plan['word_count']}
            family = f'{SENSEID_SENSEREAD_DEF.pen_header[0]:02X}'
            # The read goes as one-shot tag accesses, one per singulation, which impinj-iot keeps queued while the
            # inventory runs, not embedded in the inventory (tagMemoryReads). With the embedded read the R700 (fw
            # 10.3.0) stops reading each senseRead tag for good 2-10 s after the start: it still inventories the tag
            # and gives the read with an empty tagDataHex until the inventory restarts. One-shot accesses kept
            # answering, with 1-2 % lone failures (15-dic-2026).
            set_access_reads = getattr(self.driver, 'set_tag_access_reads', None)
            if callable(set_access_reads):
                self.driver.set_tag_memory_reads(None)
                set_access_reads([read], tag_selectors=[{'action': 'include', 'tagMemoryBank': 'epc', 'bitOffset': 32,
                                                         'mask': family, 'maskLength': 8}])
            else:
                logger.warning('impinj-iot < 0.6.0: SENSEREAD with the embedded read, which the R700 stops answering '
                               'on each tag a few seconds after the start. Update impinj-iot.')
                self.driver.set_tag_memory_reads([read])
            # Only the SenseID family (first EPC byte 0x00), so commercial tags (0xE2...) don't share the carrier.
            # Without it the R700 hops between tags, the senseRead tag loses power between rounds and its Rocky100
            # SPI datagram (USER 0x100) is almost never refreshed when read (data ~0); with the carrier held on the
            # SenseID tags the read hits ~98%. An 8-bit Select on the first EPC byte (offset 32 = after the 16-bit
            # CRC and the 16-bit PC) is enough.
            self.driver.set_tag_filter({'selectFilters': [{
                'mask': {'memoryBank': 'epc', 'offset': 32, 'maskHex': family, 'length': 8},
                'matchingAction': 'include',
                'notMatchingAction': 'exclude',
            }]})
        else:
            if callable(getattr(self.driver, 'set_tag_access_reads', None)):
                self.driver.set_tag_access_reads(None)
            self.driver.set_tag_memory_reads(None)
            self.driver.set_tag_filter(None)

    # ── inventory ───────────────────────────────────────

    def _start(self):
        if not self.driver.start():
            raise RuntimeError('The reader did not start the inventory')
        self._watch_stop.clear()
        self._watcher = threading.Thread(target=self._watch, daemon=True, name='senseid-SenseidImpinjIot-watch')
        self._watcher.start()

    def _stop(self):
        self._stop_watcher()
        if not self.driver.stop():
            raise RuntimeError('The reader did not stop the inventory')

    def _stop_watcher(self):
        self._watch_stop.set()
        watcher, self._watcher = self._watcher, None
        if watcher is not None and watcher is not threading.current_thread():
            watcher.join(timeout=2)

    def _watch(self):
        while not self._watch_stop.wait(self.WATCH_PERIOD_S):
            if not getattr(self.driver, '_stream_running', True):   # impinj-iot ends the stream thread on its own
                self._report_error(SenseidReaderError(SenseidReaderError.CONNECTION_LOST,
                                                      f'The data stream of {self._ip} dropped'))
                return

    def _on_report(self, report: ImpinjIotTagReport):
        self._deliver_rain(report.epc, report.user_mem)
