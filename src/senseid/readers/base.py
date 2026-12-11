"""Base class of every reader: lifecycle, settings and delivery of tags to the app.

A driver implements only what talks to its reader (the `_hooks` below) and hands tags over with `_deliver()` /
`_deliver_rain()` from whatever thread it receives them on. The base class:

- keeps the state (disconnected / connected / running / error) and makes start, stop and disconnect safe to call
  twice;
- runs one command at a time (a re-entrant lock with a timeout: a command that waits longer raises BUSY);
- **calls the app's callbacks from its own thread** (`senseid-<Reader>-delivery`), through a bounded queue. A slow
  app never blocks the thread that talks to the reader, so stop and disconnect can always get the reader's answer;
- never calls the tag callback after `stop_inventory_async()` or `disconnect()` has returned (tags still queued are
  dropped; a callback already running is waited for, up to `STOP_WAIT` s);
- reports errors to the error callback from that same thread (`_report_error()`);
- validates tx power (clamped to the reader's range) and antennas (on a copy of the list, at least one active);
- applies power, antennas and mode right away: drivers whose reader takes them only at start
  (`restart_to_apply = True`, the LLRP ones) are restarted when running.

Subclasses written before this base class (they override the public methods themselves and never call
`super().__init__()`) keep working: nothing here is abstract.
"""
import collections
import logging
import threading
import time
from contextlib import contextmanager
from typing import Callable, List, Optional, Union

from ..parsers import SenseidTag, SenseidTechnologies
from .model import ReaderState, SenseidReaderDetails, SenseidReaderError, SenseidReaderMode

logger = logging.getLogger(__name__)

TagCallback = Callable[[SenseidTag], None]
ErrorCallback = Callable[[SenseidReaderError], None]


class _Delivery:
    """Hands tags and errors to the app from one thread of its own."""

    MAX_QUEUE = 10000
    DROP_LOG_PERIOD = 10.0

    def __init__(self, name: str):
        self._name = name
        self._cv = threading.Condition()
        self._queue = collections.deque()
        self._thread: Optional[threading.Thread] = None
        self._accepting = False
        self._closed = False
        self._busy = False
        self._on_tag: Optional[TagCallback] = None
        self._on_error: Optional[ErrorCallback] = None
        self._dropped = 0
        self._last_drop_log = 0.0

    def open(self, on_tag: Optional[TagCallback], on_error: Optional[ErrorCallback]):
        with self._cv:
            self._on_tag = on_tag
            self._on_error = on_error
            self._accepting = True
            self._closed = False
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._loop, name=self._name, daemon=True)
                self._thread.start()

    def set_callbacks(self, on_tag: Optional[TagCallback], on_error: Optional[ErrorCallback]):
        with self._cv:
            self._on_tag = on_tag
            self._on_error = on_error

    def put_tag(self, tag: SenseidTag):
        with self._cv:
            if not self._accepting:
                return
            if len(self._queue) >= self.MAX_QUEUE:
                self._dropped += 1
                now = time.monotonic()
                if now - self._last_drop_log > self.DROP_LOG_PERIOD:
                    logger.warning('%s: the app is not keeping up, %d tags dropped', self._name, self._dropped)
                    self._last_drop_log = now
                    self._dropped = 0
                return
            self._queue.append(('tag', tag))
            self._cv.notify()

    def put_error(self, error: SenseidReaderError):
        with self._cv:
            if self._closed or self._thread is None:
                return
            self._queue.append(('error', error))
            self._cv.notify()

    def pause(self, wait: float):
        """Stop handing tags over: drop the queued ones and wait (bounded) for a callback that is running."""
        with self._cv:
            self._accepting = False
            self._queue = collections.deque(item for item in self._queue if item[0] == 'error')
            if threading.current_thread() is self._thread:
                return  # stop called from inside a callback: it cannot wait for itself
            deadline = time.monotonic() + wait
            while self._busy:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    logger.warning('%s: a callback is still running after %.1f s', self._name, wait)
                    return
                self._cv.wait(remaining)

    def close(self, wait: float):
        self.pause(wait)
        with self._cv:
            self._closed = True
            self._queue.clear()
            self._cv.notify_all()
            thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=0.5)

    def _loop(self):
        while True:
            with self._cv:
                while not self._queue and not self._closed:
                    self._cv.wait()
                if self._closed:
                    return
                kind, item = self._queue.popleft()
                callback = self._on_tag if kind == 'tag' else self._on_error
                self._busy = True
            try:
                if callback is not None:
                    callback(item)
            except Exception:  # noqa: BLE001
                logger.exception('%s: %s callback raised', self._name, kind)
            finally:
                with self._cv:
                    self._busy = False
                    self._cv.notify_all()


class SenseidReader:
    """Base class of the SenseID readers. See the module docstring."""

    technology: SenseidTechnologies = SenseidTechnologies.RAIN
    supported_modes: tuple = (SenseidReaderMode.SENSEID,)
    restart_to_apply: bool = False
    COMMAND_TIMEOUT = 20.0
    RESUME_ERROR_TYPE = SenseidReaderError.CONNECTION_LOST   # what a failed resume reports
    STOP_WAIT = 2.0

    def __init__(self):
        self.details: Optional[SenseidReaderDetails] = None
        self.last_error: Optional[str] = None
        self.notification_callback: Optional[TagCallback] = None
        self.error_callback: Optional[ErrorCallback] = None
        self._init_base_fields()

    def _init_base_fields(self):
        """Fields of the base class. Also run lazily for subclasses that do not call super().__init__()."""
        defaults = {
            'details': None,
            'last_error': None,
            'notification_callback': None,
            'error_callback': None,
            '_state': ReaderState.DISCONNECTED,
            '_mode': self.supported_modes[0],
            '_connection_string': None,
            '_command_lock': threading.RLock(),
            '_delivery': _Delivery(f'senseid-{type(self).__name__}-delivery'),
        }
        for name, value in defaults.items():
            if name not in self.__dict__:
                self.__dict__[name] = value

    def __getattr__(self, name):
        # Only reached when the attribute is missing: a subclass that skipped super().__init__().
        if name in ('_state', '_mode', '_connection_string', '_command_lock', '_delivery', 'details',
                    'last_error', 'notification_callback', 'error_callback'):
            self._init_base_fields()
            return self.__dict__[name]
        raise AttributeError(f'{type(self).__name__!r} object has no attribute {name!r}')

    # ── State ────────────────────────────────────────────────

    @property
    def state(self) -> ReaderState:
        return self._state

    def is_connected(self) -> bool:
        return self._state != ReaderState.DISCONNECTED

    def is_running(self) -> bool:
        return self._state == ReaderState.RUNNING

    @contextmanager
    def _command(self, what: str):
        if not self._command_lock.acquire(timeout=self.COMMAND_TIMEOUT):
            raise SenseidReaderError(SenseidReaderError.BUSY, f'{what}: the reader is busy with another command')
        try:
            yield
        finally:
            self._command_lock.release()

    def _require_connected(self, what: str):
        if self._state == ReaderState.DISCONNECTED:
            raise SenseidReaderError(SenseidReaderError.NOT_CONNECTED, f'{what}: not connected')

    # ── Lifecycle ────────────────────────────────────────────

    def connect(self, connection_string: str) -> bool:
        """Connect and read the reader's details. False on failure, with the reason in `last_error`."""
        with self._command('connect'):
            if self._state != ReaderState.DISCONNECTED:
                self._disconnect_locked()
            self.last_error = None
            self._connection_string = connection_string
            try:
                self._connect(connection_string)
                self.details = self._read_details()
                if self.details is not None and self.details.technology is None:
                    self.details.technology = self.technology
                self._apply_mode(self._mode)
            except Exception as e:  # noqa: BLE001
                self.last_error = str(e) or type(e).__name__
                logger.error('%s: connect to %s failed: %s', type(self).__name__, connection_string, self.last_error)
                try:
                    self._disconnect()
                except Exception:  # noqa: BLE001
                    logger.debug('cleanup after a failed connect', exc_info=True)
                self._state = ReaderState.DISCONNECTED
                return False
            self._state = ReaderState.CONNECTED
            logger.info('%s: connected to %s', type(self).__name__, connection_string)
            return True

    def disconnect(self):
        """Stop the inventory if needed and close the connection. Safe to call when not connected."""
        with self._command('disconnect'):
            self._disconnect_locked()

    def _disconnect_locked(self):
        if self._state == ReaderState.DISCONNECTED:
            return
        self._delivery.pause(self.STOP_WAIT)
        if self._state in (ReaderState.RUNNING, ReaderState.ERROR):
            try:
                self._stop()
            except Exception as e:  # noqa: BLE001
                logger.warning('%s: stop before disconnect failed: %s', type(self).__name__, e)
        try:
            self._disconnect()
        except Exception as e:  # noqa: BLE001
            logger.warning('%s: disconnect failed: %s', type(self).__name__, e)
        self._delivery.close(self.STOP_WAIT)
        self._state = ReaderState.DISCONNECTED
        self.details = None
        logger.info('%s: disconnected', type(self).__name__)

    def start_inventory_async(self, notification_callback: TagCallback,
                              error_callback: Optional[ErrorCallback] = None) -> bool:
        """Start inventorying; tags go to notification_callback, from the SDK's delivery thread.

        If it is already running, only the callbacks change. False if the reader refused to start (`last_error`)."""
        with self._command('start'):
            self._require_connected('start')
            self.notification_callback = notification_callback
            self.error_callback = error_callback
            if self._state == ReaderState.RUNNING:
                self._delivery.set_callbacks(notification_callback, error_callback)
                return True
            self._delivery.open(notification_callback, error_callback)
            try:
                self._start()
            except Exception as e:  # noqa: BLE001
                self.last_error = str(e) or type(e).__name__
                logger.error('%s: start failed: %s', type(self).__name__, self.last_error)
                self._delivery.pause(self.STOP_WAIT)
                return False
            self.last_error = None
            self._state = ReaderState.RUNNING
            return True

    def stop_inventory_async(self) -> bool:
        """Stop inventorying. When it returns, the tag callback will not be called again. Safe when not running."""
        with self._command('stop'):
            if self._state not in (ReaderState.RUNNING, ReaderState.ERROR):
                return True
            self._delivery.pause(self.STOP_WAIT)
            ok = True
            try:
                self._stop()
            except Exception as e:  # noqa: BLE001
                ok = False
                self.last_error = str(e) or type(e).__name__
                logger.error('%s: stop failed: %s', type(self).__name__, self.last_error)
            self._delivery.pause(self.STOP_WAIT)
            if self._state == ReaderState.RUNNING:
                self._state = ReaderState.CONNECTED
            return ok

    def resume_from_error(self) -> bool:
        """After a fatal error: reconnect and start the inventory again. If that fails too, the error is reported
        again to the error_callback (so the app can keep offering to resume) and this returns False."""
        with self._command('resume'):
            if self._state != ReaderState.ERROR:
                return self._state == ReaderState.RUNNING
            try:
                self._resume()
                return True
            except Exception as e:  # noqa: BLE001
                logger.warning('%s: resume failed: %s', type(self).__name__, e)
                try:
                    self._disconnect()
                except Exception:  # noqa: BLE001
                    logger.debug('disconnect after a failed resume', exc_info=True)
                self._report_error(SenseidReaderError(self.RESUME_ERROR_TYPE, f'Resume failed: {e}'))
                return False

    def _resume(self):
        """Default resume: reconnect with the same settings and restart the inventory."""
        self._delivery.pause(self.STOP_WAIT)
        saved = {}
        for name in ('_get_tx_power', '_get_antenna_config'):
            try:
                saved[name] = getattr(self, name)()
            except Exception:  # noqa: BLE001
                logger.debug('%s before resume', name, exc_info=True)
        try:
            self._disconnect()
        except Exception:  # noqa: BLE001
            logger.debug('disconnect before resume', exc_info=True)
        self._connect(self._connection_string)
        if saved.get('_get_tx_power') is not None:
            self._set_tx_power(saved['_get_tx_power'])
        if saved.get('_get_antenna_config'):
            self._set_antenna_config(list(saved['_get_antenna_config']))
        self._apply_mode(self._mode)
        self._delivery.open(self.notification_callback, self.error_callback)
        self._start()
        self._state = ReaderState.RUNNING
        self.last_error = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.disconnect()
        return False

    # ── Details and settings ─────────────────────────────────

    def get_details(self) -> Optional[SenseidReaderDetails]:
        if self.details is None and self._state != ReaderState.DISCONNECTED:
            with self._command('get_details'):
                self.details = self._read_details()
                if self.details is not None and self.details.technology is None:
                    self.details.technology = self.technology
        return self.details

    def get_tx_power(self) -> float:
        with self._command('get_tx_power'):
            self._require_connected('get_tx_power')
            return self._get_tx_power()

    def set_tx_power(self, dbm: float):
        """Set the tx power in dBm, clamped to the reader's range."""
        dbm = float(dbm)
        with self._command('set_tx_power'):
            self._require_connected('set_tx_power')
            d = self.details
            if d is not None and d.max_tx_power is not None and dbm > d.max_tx_power:
                logger.warning('%.1f dBm above the maximum: using %.1f dBm', dbm, d.max_tx_power)
                dbm = d.max_tx_power
            if d is not None and d.min_tx_power is not None and dbm < d.min_tx_power:
                logger.warning('%.1f dBm below the minimum: using %.1f dBm', dbm, d.min_tx_power)
                dbm = d.min_tx_power
            self._apply(lambda: self._set_tx_power(dbm))

    def get_antenna_config(self) -> List[bool]:
        with self._command('get_antenna_config'):
            self._require_connected('get_antenna_config')
            return list(self._get_antenna_config())

    def set_antenna_config(self, antenna_config_array: List[bool]):
        """Enable the antennas marked True (index 0 = port 1). At least one stays enabled (port 1 if none)."""
        config = [bool(a) for a in antenna_config_array]
        with self._command('set_antenna_config'):
            self._require_connected('set_antenna_config')
            count = self.details.antenna_count if self.details and self.details.antenna_count else None
            if count is not None:
                config = (config + [False] * count)[:count]
            if not any(config):
                if not config:
                    config = [False] * (count or 1)
                config[0] = True
                logger.warning('At least one antenna needs to be active: enabling port 1')
            self._apply(lambda: self._set_antenna_config(config))

    def get_supported_modes(self) -> List[SenseidReaderMode]:
        return list(self.supported_modes)

    def get_mode(self) -> SenseidReaderMode:
        return self._mode

    def set_mode(self, mode: Union[SenseidReaderMode, str]):
        mode = SenseidReaderMode(mode)
        if mode not in self.get_supported_modes():
            raise ValueError(f'Mode {mode} not supported. Supported: {self.get_supported_modes()}')
        with self._command('set_mode'):
            if mode == self._mode:
                return
            self._mode = mode
            if self._state != ReaderState.DISCONNECTED:
                self._apply(lambda: self._apply_mode(mode), restart=True)
            logger.info('%s: mode %s', type(self).__name__, mode.value)

    def _apply(self, fn, restart: Optional[bool] = None):
        """Apply a setting; restart the inventory around it if the reader only takes it at start."""
        restart = self.restart_to_apply if restart is None else restart
        if restart and self._state == ReaderState.RUNNING:
            self._stop()
            fn()
            self._start()
        else:
            fn()

    # ── For drivers ──────────────────────────────────────────

    def _deliver(self, tag: Optional[SenseidTag]):
        """Hand a tag to the app (from any thread; never blocks)."""
        if tag is not None:
            self._delivery.put_tag(tag)

    def _deliver_rain(self, epc: Union[str, bytes, bytearray], user_mem: Union[str, bytes, bytearray, None] = None):
        """Classify a RAIN read (Farsens, SenseRead or SenseID) and hand it to the app."""
        from ..parsers.uhf import parse_rain
        self._deliver(parse_rain(epc, user_mem))

    def _report_error(self, error: Union[SenseidReaderError, str], fatal: bool = True):
        """Report an error from any thread. fatal: the inventory stopped (state ERROR until resume or disconnect)."""
        if not isinstance(error, SenseidReaderError):
            error = SenseidReaderError(SenseidReaderError.CONNECTION_LOST, str(error))
        if fatal:
            self._state = ReaderState.ERROR
            self.last_error = f'{error.error_type}: {error.message}' if error.message else error.error_type
            logger.error('%s: %s', type(self).__name__, self.last_error)
        self._delivery.put_error(error)

    # ── Hooks: what a driver implements ──────────────────────

    def _connect(self, connection_string: str):
        """Open the connection; raise on failure."""
        raise NotImplementedError

    def _disconnect(self):
        raise NotImplementedError

    def _read_details(self) -> Optional[SenseidReaderDetails]:
        raise NotImplementedError

    def _get_tx_power(self) -> float:
        raise NotImplementedError

    def _set_tx_power(self, dbm: float):
        raise NotImplementedError

    def _get_antenna_config(self) -> List[bool]:
        raise NotImplementedError

    def _set_antenna_config(self, config: List[bool]):
        raise NotImplementedError

    def _apply_mode(self, mode: SenseidReaderMode):
        """Prepare the reader for a mode (called after connect and on every mode change)."""

    def _start(self):
        raise NotImplementedError

    def _stop(self):
        raise NotImplementedError
