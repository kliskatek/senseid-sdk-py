"""SenseidReader base class, with a fake reader shaped like an LLRP one: its protocol thread both receives the tags and
answers STOP, so a callback called from that thread would block the stop (the OSIRIS hang)."""
import queue
import threading
import time

import pytest

from senseid.parsers.uhf import parse_rain
from senseid.readers import ReaderState, SenseidReader, SenseidReaderDetails, SenseidReaderError, SenseidReaderMode

EPC = '000000F1D3010100A1B2D204'


class FakeReader(SenseidReader):
    supported_modes = (SenseidReaderMode.SENSEID, SenseidReaderMode.SENSEREAD)

    def __init__(self, fail_connect=False, restart_to_apply=False):
        super().__init__()
        self.restart_to_apply = restart_to_apply
        self.fail_connect = fail_connect
        self.calls = []
        self.power = 20.0
        self.antennas = [True, False, False, False]
        self._requests = queue.Queue()
        self._thread = None
        self._inventory = False

    def _protocol(self):
        while True:
            try:
                req = self._requests.get(timeout=0.005)
            except queue.Empty:
                req = None
            if req == 'quit':
                return
            if isinstance(req, threading.Event):   # STOP: answered by this thread only
                self._inventory = False
                req.set()
            if self._inventory:
                self._deliver(parse_rain(EPC))

    def _connect(self, connection_string):
        self.calls.append('connect')
        if self.fail_connect:
            raise ConnectionError('no route to host')
        self._thread = threading.Thread(target=self._protocol, name='fake-protocol', daemon=True)
        self._thread.start()

    def _disconnect(self):
        self.calls.append('disconnect')
        if self._thread:
            self._requests.put('quit')
            self._thread.join(2)

    def _read_details(self):
        return SenseidReaderDetails(model_name='FAKE', antenna_count=4, min_tx_power=10.0, max_tx_power=30.0)

    def _get_tx_power(self):
        return self.power

    def _set_tx_power(self, dbm):
        self.calls.append(('power', dbm))
        self.power = dbm

    def _get_antenna_config(self):
        return self.antennas

    def _set_antenna_config(self, config):
        self.calls.append(('antennas', config))
        self.antennas = config

    def _apply_mode(self, mode):
        self.calls.append(('mode', mode))

    def _start(self):
        self.calls.append('start')
        self._inventory = True

    def _stop(self):
        self.calls.append('stop')
        done = threading.Event()
        self._requests.put(done)
        if not done.wait(5):
            raise TimeoutError('STOP not answered')


class Sink:
    def __init__(self, delay=0.0):
        self.tags = []
        self.errors = []
        self.threads = set()
        self.delay = delay
        self.closed_at = None
        self.after_close = 0

    def on_tag(self, tag):
        if self.closed_at is not None:
            self.after_close += 1
        self.tags.append(tag)
        self.threads.add(threading.current_thread().name)
        if self.delay:
            time.sleep(self.delay)

    def on_error(self, error):
        self.errors.append(error)
        self.threads.add(threading.current_thread().name)


@pytest.fixture
def reader():
    r = FakeReader()
    assert r.connect('fake')
    yield r
    r.disconnect()


def test_lifecycle(reader):
    assert reader.state == ReaderState.CONNECTED
    assert reader.get_details().technology is not None
    sink = Sink()
    assert reader.start_inventory_async(sink.on_tag, sink.on_error)
    assert reader.state == ReaderState.RUNNING
    time.sleep(0.2)
    assert reader.stop_inventory_async()
    assert reader.state == ReaderState.CONNECTED
    assert sink.tags and sink.tags[0].name == 'EVAL-SID-AT'
    assert sink.threads == {'senseid-FakeReader-delivery'}
    reader.disconnect()
    assert reader.state == ReaderState.DISCONNECTED


def test_calls_are_idempotent(reader):
    sink = Sink()
    assert reader.stop_inventory_async()            # not running
    assert reader.start_inventory_async(sink.on_tag)
    assert reader.start_inventory_async(sink.on_tag)  # already running: no second start
    assert reader.calls.count('start') == 1
    assert reader.stop_inventory_async()
    assert reader.stop_inventory_async()
    assert reader.calls.count('stop') == 1
    reader.disconnect()
    reader.disconnect()
    assert reader.calls.count('disconnect') == 1


def test_slow_callback_does_not_block_stop_and_nothing_arrives_after(reader):
    sink = Sink(delay=0.5)
    reader.start_inventory_async(sink.on_tag)
    time.sleep(0.3)
    t0 = time.monotonic()
    assert reader.stop_inventory_async()
    assert time.monotonic() - t0 < 1.5            # at most the callback already running, not the queue
    sink.closed_at = time.monotonic()
    time.sleep(0.8)
    assert sink.after_close == 0


def test_callback_exception_does_not_stop_delivery(reader):
    seen = []

    def bad(tag):
        seen.append(tag)
        raise RuntimeError('app bug')

    reader.start_inventory_async(bad)
    time.sleep(0.2)
    reader.stop_inventory_async()
    assert len(seen) > 1


def test_stop_from_inside_the_callback(reader):
    done = threading.Event()

    def stop_now(tag):
        reader.stop_inventory_async()
        done.set()

    reader.start_inventory_async(stop_now)
    assert done.wait(3)
    assert reader.state == ReaderState.CONNECTED


def test_disconnect_while_running(reader):
    sink = Sink(delay=0.2)
    reader.start_inventory_async(sink.on_tag)
    time.sleep(0.3)
    t0 = time.monotonic()
    reader.disconnect()
    assert time.monotonic() - t0 < 2.0
    sink.closed_at = time.monotonic()
    time.sleep(0.5)
    assert sink.after_close == 0
    assert reader.calls[-2:] == ['stop', 'disconnect']
    assert not [t for t in threading.enumerate() if t.name.startswith('senseid-FakeReader')]


def test_connect_failure_cleans_up():
    r = FakeReader(fail_connect=True)
    assert r.connect('fake') is False
    assert 'no route' in r.last_error
    assert r.state == ReaderState.DISCONNECTED
    assert r.calls == ['connect', 'disconnect']
    with pytest.raises(SenseidReaderError) as e:
        r.start_inventory_async(print)
    assert e.value.error_type == SenseidReaderError.NOT_CONNECTED


def test_error_is_reported_from_the_delivery_thread_and_resume(reader):
    sink = Sink()
    reader.start_inventory_async(sink.on_tag, sink.on_error)
    reader._report_error('socket closed')
    time.sleep(0.1)
    assert reader.state == ReaderState.ERROR
    assert sink.errors and sink.errors[0].error_type == SenseidReaderError.CONNECTION_LOST
    assert sink.threads == {'senseid-FakeReader-delivery'}
    reader.resume_from_error()
    assert reader.state == ReaderState.RUNNING
    n = len(sink.tags)
    time.sleep(0.2)
    assert len(sink.tags) > n


def test_power_is_clamped(reader):
    reader.set_tx_power(40)
    assert reader.get_tx_power() == 30.0
    reader.set_tx_power(0)
    assert reader.get_tx_power() == 10.0


def test_antennas_copy_pad_and_keep_one(reader):
    wanted = [False, True]
    reader.set_antenna_config(wanted)
    assert wanted == [False, True]
    assert reader.get_antenna_config() == [False, True, False, False]
    reader.set_antenna_config([])
    assert reader.get_antenna_config() == [True, False, False, False]


def test_settings_restart_the_inventory_only_when_needed():
    r = FakeReader(restart_to_apply=True)
    r.connect('fake')
    r.start_inventory_async(Sink().on_tag)
    r.set_tx_power(25)
    assert r.calls[-3:] == ['stop', ('power', 25.0), 'start']
    r.set_mode(SenseidReaderMode.SENSEREAD)
    assert r.calls[-3:] == ['stop', ('mode', SenseidReaderMode.SENSEREAD), 'start']
    r.set_mode('SENSEREAD')            # same mode: nothing
    assert r.calls[-1] == 'start'
    with pytest.raises(ValueError):
        r.set_mode(SenseidReaderMode.NDEF)
    r.disconnect()


def test_busy_command_times_out(reader):
    reader.COMMAND_TIMEOUT = 0.2
    held = threading.Event()
    release = threading.Event()

    def hold():
        with reader._command('hold'):
            held.set()
            release.wait(2)

    threading.Thread(target=hold, daemon=True).start()
    held.wait(1)
    with pytest.raises(SenseidReaderError) as e:
        reader.set_tx_power(20)
    release.set()
    assert e.value.error_type == SenseidReaderError.BUSY


def test_full_queue_drops_instead_of_blocking(reader):
    reader._delivery.MAX_QUEUE = 5
    gate = threading.Event()
    reader.start_inventory_async(lambda tag: gate.wait(2))
    t0 = time.monotonic()
    for _ in range(100):
        reader._deliver(parse_rain(EPC))
    assert time.monotonic() - t0 < 0.5
    gate.set()
    reader.stop_inventory_async()


def test_old_style_subclass_still_works():
    class Old(SenseidReader):
        def __init__(self):            # no super().__init__(), like readers written for senseid 1.x
            self.notification_callback = 'kept'

        def get_details(self):
            return None

    r = Old()
    assert r.get_mode() == SenseidReaderMode.SENSEID
    r.set_mode(SenseidReaderMode.SENSEID)
    assert r.notification_callback == 'kept'
    r.resume_from_error()
