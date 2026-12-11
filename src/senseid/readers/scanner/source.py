"""What every discovery source shares: its thread, start/stop, the readers it sees and the add/remove callbacks.

A source keeps the readers it sees by a key of its own (port, PC/SC name, mDNS service name, IP) and calls
`notification_callback(info)` when a reader (driver + connection string) appears and `removal_callback(info)` when
it goes. A reader seen under two keys (a device announcing two mDNS services) is reported once. A reader that
changes (an R700 that changes IP or mode) is reported as the removal of the old one and the addition of the new one.

Callbacks run on the source's thread; an exception in one is logged and does not stop the source. The sources keep
their 1.x names and constructors (`WsDiscoveryScanner(notification_callback=...)`), so they can be used alone.
"""
import logging
import threading
from typing import Callable, Dict, Hashable, Optional, Tuple

from ..model import SenseidReaderConnectionInfo

logger = logging.getLogger(__name__)

Callback = Callable[[SenseidReaderConnectionInfo], None]
Identity = Tuple[str, str]


def identity(info: SenseidReaderConnectionInfo) -> Identity:
    return info.driver.value, info.connection_string


class DiscoverySource:
    """Base of the discovery sources. Subclasses implement `_scan()` (polling) or override `_run()`."""
    NAME = 'source'
    PERIOD_S = 1.0          # polling period
    STOP_TIMEOUT_S = 3.0    # how long stop() waits for the thread
    INSTALL_HINT = ''       # what to install when the dependency is missing

    def __init__(self, notification_callback: Optional[Callback] = None, removal_callback: Optional[Callback] = None,
                 autostart: bool = False):
        self.notification_callback = notification_callback
        self.removal_callback = removal_callback
        self._lock = threading.RLock()
        self._known: Dict[Hashable, SenseidReaderConnectionInfo] = {}
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._error_logged: Optional[str] = None
        self._missing_logged = False
        self.available = True       # False when the dependency of the source is not installed
        if autostart:
            self.start()

    # ── Life cycle ──

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self, reset: bool = False) -> bool:
        """Start the source; False if its dependency is missing. reset: forget what was seen (reported again)."""
        if reset:
            self.stop()
            with self._lock:
                self._known.clear()
        with self._lock:
            if self.running and not self._stop_event.is_set():
                return True
        if self.running:            # still stopping: let that thread end first
            self.join(self.STOP_TIMEOUT_S)
            if self.running:
                return False
        with self._lock:
            if self.running:
                return True
            try:
                self._open()
            except ImportError as e:
                self.available = False
                if not self._missing_logged:
                    self._missing_logged = True
                    logger.info('%s discovery is off: %s (%s)', self.NAME, self.INSTALL_HINT, e)
                return False
            self.available = True
            self._stop_event.clear()
            self._thread = threading.Thread(target=self._thread_main, name=f'senseid-scanner-{self.NAME}',
                                            daemon=True)
            self._thread.start()
            return True

    def request_stop(self):
        """Ask the source to stop, without waiting (the scanner stops all the sources at once)."""
        self._stop_event.set()
        self._wake()

    def join(self, timeout: Optional[float] = None):
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout)
            if thread.is_alive():
                logger.warning('%s discovery did not stop in %.1f s', self.NAME, timeout or 0)

    def stop(self):
        self.request_stop()
        self.join(self.STOP_TIMEOUT_S)

    def _thread_main(self):
        try:
            self._run()
        except Exception:  # noqa: BLE001
            logger.exception('%s discovery stopped by an error', self.NAME)
        finally:
            try:
                self._close()
            except Exception as e:  # noqa: BLE001
                logger.debug('%s discovery: error while closing: %s', self.NAME, e)

    # ── Hooks ──

    def _open(self):
        """Import the dependency and open what the thread needs. ImportError: the source is not available."""

    def _close(self):
        """Release what _open opened; runs on the source's thread when it ends."""

    def _wake(self):
        """Wake the thread if it blocks on something other than the stop event."""

    def _scan(self) -> Dict[Hashable, SenseidReaderConnectionInfo]:
        """One polling round: every reader seen now, by key."""
        return {}

    def _run(self):
        while not self._stop_event.is_set():
            try:
                snapshot = self._scan()
            except Exception as e:  # noqa: BLE001
                self._log_error(e)
            else:
                self._error_logged = None
                if not self._stop_event.is_set():
                    self._sync(snapshot)
            self._stop_event.wait(self.PERIOD_S)

    def _log_error(self, error: Exception):
        """Log a scan error once (warning), then at debug level while it repeats."""
        text = f'{type(error).__name__}: {error}'
        if text != self._error_logged:
            self._error_logged = text
            logger.warning('%s discovery: %s (keeps trying)', self.NAME, text)
        else:
            logger.debug('%s discovery: %s', self.NAME, text)

    # ── What the source sees ──

    def readers(self):
        with self._lock:
            return list({identity(i): i for i in self._known.values()}.values())

    def _identities(self) -> Dict[Identity, SenseidReaderConnectionInfo]:
        return {identity(i): i for i in self._known.values()}

    def _change(self, update: Callable[[Dict], None]):
        with self._lock:
            before = self._identities()
            update(self._known)
            after = self._identities()
        for ident in before.keys() - after.keys():
            self._notify(self.removal_callback, before[ident], 'removed')
        for ident in after.keys() - before.keys():
            self._notify(self.notification_callback, after[ident], 'found')

    def _sync(self, snapshot: Dict[Hashable, SenseidReaderConnectionInfo]):
        """Make the known readers what this polling round saw."""
        def update(known):
            known.clear()
            known.update(snapshot)
        self._change(update)

    def _put(self, key: Hashable, info: SenseidReaderConnectionInfo):
        self._change(lambda known: known.__setitem__(key, info))

    def _drop(self, key: Hashable):
        self._change(lambda known: known.pop(key, None))

    def _notify(self, callback: Optional[Callback], info: SenseidReaderConnectionInfo, what: str):
        logger.info('Reader %s (%s): %s %s', what, self.NAME, info.driver.value, info.connection_string)
        if callback is None:
            return
        try:
            callback(info)
        except Exception:  # noqa: BLE001
            logger.exception('%s discovery: the callback failed', self.NAME)
