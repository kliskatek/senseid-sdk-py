"""Find readers: USB serial, PC/SC, mDNS and WS-Discovery at once.

    def changed(event, info):                   # ScannerEvent.ADDED or REMOVED
        print(event.value, info.driver.value, info.connection_string)

    with SenseidReaderScanner(event_callback=changed) as scanner:
        info = scanner.wait_for_reader_of_type(SupportedSenseidReader.NURAPY, timeout_s=5)

| Source | Finds | Needs |
|---|---|---|
| `serial` | NUR (by USB ids), KL-SBLE-LCR (CP210x with serial number `KL-SBLE-LCR...`) | pyserial |
| `pcsc` | ACR1552 | pyscard (`senseid[nfc]`) |
| `mdns` | Impinj Speedway and R700 (IoT or LLRP), ThingMagic M6 | zeroconf (`senseid[discovery]`) |
| `wsd` | Zebra FX9600 / FX7500 | nothing |

A source whose dependency is missing is left off (logged once). REDRCP is not detected: connect it by its port.

Events come from one thread of the scanner (`senseid-scanner-events`), in order, never from a source's thread; a
slow callback delays the next events but not the discovery. A reader that changes (new IP, an R700 that changes
mode) comes as REMOVED of the old one and ADDED of the new one. `notification_callback(info)` (1.x) is called on
every event too, without saying which: apps that use it reread `get_readers()`.
"""
import logging
import queue
import threading
import time
from enum import Enum
from typing import Callable, Dict, Iterable, List, Optional, Tuple

from ..model import SenseidReaderConnectionInfo, SupportedSenseidReader
from .multicast_dns_service_discovery import MulticastDnsServiceDiscoveryScanner
from .pcsc import PcscScanner
from .serialport import SERIAL_RULES, SerialPortScanner, SerialRule
from .source import DiscoverySource, Identity, identity
from .ws_discovery import WsDiscoveryScanner

logger = logging.getLogger(__name__)

__all__ = ['SenseidReaderScanner', 'ScannerEvent', 'SerialRule', 'SERIAL_RULES', 'SerialPortScanner', 'PcscScanner',
           'MulticastDnsServiceDiscoveryScanner', 'WsDiscoveryScanner']

SOURCES = ('serial', 'pcsc', 'mdns', 'wsd')


class ScannerEvent(Enum):
    ADDED = 'added'
    REMOVED = 'removed'


class SenseidReaderScanner:
    STOP_TIMEOUT_S = 3.0        # for all the sources together
    CALLBACK_WAIT_S = 2.0       # stop() waits this long for a callback that is running

    def __init__(self, notification_callback: Optional[Callable[[SenseidReaderConnectionInfo], None]] = None,
                 autostart: bool = False,
                 event_callback: Optional[Callable[[ScannerEvent, SenseidReaderConnectionInfo], None]] = None,
                 serial_rules: Optional[Iterable[SerialRule]] = None, sources: Iterable[str] = SOURCES):
        """sources: the ones to use, of 'serial', 'pcsc', 'mdns' and 'wsd'. serial_rules: more USB readers to
        find (added to SERIAL_RULES)."""
        self.notification_callback = notification_callback
        self.event_callback = event_callback
        self._lock = threading.RLock()
        self._changed = threading.Condition(self._lock)
        self._entries: Dict[Tuple[str, Identity], SenseidReaderConnectionInfo] = {}
        self._events: "queue.Queue" = queue.Queue()
        self._dispatcher: Optional[threading.Thread] = None
        self._delivering = threading.Lock()     # held while a callback runs
        self._started = False

        unknown = set(sources) - set(SOURCES)
        if unknown:
            raise ValueError(f'unknown sources {sorted(unknown)}; use {SOURCES}')
        factories = {
            'serial': lambda add, remove: SerialPortScanner(add, remove,
                                                            rules=SERIAL_RULES + tuple(serial_rules or ())),
            'pcsc': PcscScanner,
            'mdns': MulticastDnsServiceDiscoveryScanner,
            'wsd': WsDiscoveryScanner,
        }
        self._sources: Dict[str, DiscoverySource] = {}
        for name in SOURCES:
            if name in sources:
                self._attach(name, factories[name](None, None))
        # 1.x attribute names
        self.serial_port_scanner = self._sources.get('serial')
        self.pcsc_scanner = self._sources.get('pcsc')
        self.multicast_dns_service_discovery_scanner = self._sources.get('mdns')
        self.ws_discovery_scanner = self._sources.get('wsd')
        if autostart:
            self.start()

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *exc):
        self.stop()

    # ── Start and stop ──

    def start(self, reset: bool = False,
              notification_callback: Optional[Callable[[SenseidReaderConnectionInfo], None]] = None):
        """Start every source (again, if stopped). reset: forget the readers seen, so that all are reported again."""
        if notification_callback is not None:
            self.notification_callback = notification_callback
        if reset:
            self.stop()
            with self._lock:
                self._entries.clear()
                self._changed.notify_all()
        with self._lock:
            self._started = True
            if self._dispatcher is None or not self._dispatcher.is_alive():
                self._events = queue.Queue()
                self._dispatcher = threading.Thread(target=self._dispatch, args=(self._events,),
                                                    name='senseid-scanner-events', daemon=True)
                self._dispatcher.start()
        for source in self._sources.values():
            source.start(reset=reset)

    def stop(self):
        """Stop every source at once. No event arrives after stop() returns (unless called from a callback)."""
        t0 = time.monotonic()
        for source in self._sources.values():
            source.request_stop()
        for source in self._sources.values():
            source.join(max(0.1, self.STOP_TIMEOUT_S - (time.monotonic() - t0)))
        with self._lock:
            self._started = False
            dispatcher, events = self._dispatcher, self._events
            self._dispatcher = None
        if dispatcher is not None:
            _drain(events)
            events.put(None)
            if dispatcher is not threading.current_thread():
                if self._delivering.acquire(timeout=self.CALLBACK_WAIT_S):
                    self._delivering.release()
                dispatcher.join(self.CALLBACK_WAIT_S)
        logger.debug('Scanner stopped in %.2f s', time.monotonic() - t0)

    # ── Readers ──

    def get_readers(self) -> List[SenseidReaderConnectionInfo]:
        with self._lock:
            return list({identity(i): i for i in self._entries.values()}.values())

    @property
    def readers(self) -> List[SenseidReaderConnectionInfo]:
        return self.get_readers()

    def _get_first_reader_connection_info_of_type(self, reader_type: SupportedSenseidReader):
        for info in self.get_readers():
            if info.driver == reader_type:
                return info
        return None

    def wait_for_reader_of_type(self, reader_type: SupportedSenseidReader,
                                timeout_s: float = -1) -> Optional[SenseidReaderConnectionInfo]:
        """The first reader of that driver, waiting for one if none is known yet. timeout_s <= 0: no limit.
        None on timeout."""
        deadline = time.monotonic() + timeout_s if timeout_s > 0 else None
        with self._changed:
            while True:
                info = self._get_first_reader_connection_info_of_type(reader_type)
                if info is not None:
                    return info
                remaining = None if deadline is None else deadline - time.monotonic()
                if remaining is not None and remaining <= 0:
                    return None
                self._changed.wait(remaining if remaining is not None else 1.0)

    # ── From the sources ──

    def _attach(self, name: str, source: DiscoverySource):
        """Use a source (the tests attach fake ones)."""
        source.notification_callback = self._adder(name)
        source.removal_callback = self._remover(name)
        self._sources[name] = source

    def _adder(self, source: str):
        return lambda info: self._update(source, info, present=True)

    def _remover(self, source: str):
        return lambda info: self._update(source, info, present=False)

    def _update(self, source: str, info: SenseidReaderConnectionInfo, present: bool):
        ident = identity(info)
        with self._lock:
            before = any(i == ident for _, i in self._entries)
            if present:
                self._entries[(source, ident)] = info
            else:
                self._entries.pop((source, ident), None)
            after = any(i == ident for _, i in self._entries)
            self._changed.notify_all()
            if before != after and self._started:
                self._events.put((ScannerEvent.ADDED if after else ScannerEvent.REMOVED, info))

    def _dispatch(self, events: "queue.Queue"):
        while True:
            item = events.get()
            if item is None:
                return
            event, info = item
            with self._delivering:
                for callback, args in ((self.event_callback, (event, info)), (self.notification_callback, (info,))):
                    if callback is None:
                        continue
                    try:
                        callback(*args)
                    except Exception:  # noqa: BLE001
                        logger.exception('Scanner callback failed')


def _drain(q: "queue.Queue"):
    try:
        while True:
            q.get_nowait()
    except queue.Empty:
        pass
