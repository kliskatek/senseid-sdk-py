"""Bench test of one reader through the public SDK API.

What it checks, each step guarded by a watchdog so a hang is reported instead of freezing the run:
  1. connect, details, supported modes, optional mode;
  2. tx power and antennas (set and read back);
  3. N start/stop cycles: start/stop time, tags and tags with data, tags that still arrive after stop returned;
  4. stop while the app's callback is slow (sleeps on every tag): how long stop takes;
  5. disconnect while inventorying (no stop first);
  6. threads left alive after disconnect.
Prints one JSON summary at the end.

Example (Zebra on port 1, SenseRead mode):
    python tools/bench_reader.py --driver ZEBRA_LLRP --conn 192.168.17.136 --mode SENSEREAD --antennas 1
ThingMagic M6: one LLRP client at a time and only port 1 (--antennas 1).
"""
import argparse
import json
import logging
import os
import sys
import threading
import time

from senseid.readers import (SenseidReaderConnectionInfo, SenseidReaderMode, SupportedSenseidReader,
                             create_SenseidReader)

HANG_S = 30.0


class Hang(Exception):
    pass


def guarded(what, fn, timeout=HANG_S):
    """Run fn in a thread; return (result, seconds). Raise Hang if it does not finish within timeout."""
    box = {}

    def run():
        try:
            box['result'] = fn()
        except BaseException as e:  # noqa: BLE001
            box['error'] = e

    t0 = time.monotonic()
    th = threading.Thread(target=run, name=f'bench-{what}', daemon=True)
    th.start()
    th.join(timeout)
    dt = round(time.monotonic() - t0, 3)
    if th.is_alive():
        raise Hang(f'{what} did not return within {timeout:.0f} s')
    if 'error' in box:
        raise box['error']
    return box.get('result'), dt


class Counter:
    def __init__(self, slow_s=0.0):
        self.lock = threading.Lock()
        self.tags = 0
        self.with_data = 0
        self.after_stop = 0
        self.stopped = False
        self.slow_s = slow_s
        self.names = set()
        self.threads = set()
        self.errors = []

    def on_tag(self, tag):
        with self.lock:
            self.tags += 1
            if tag.data:
                self.with_data += 1
            if self.stopped:
                self.after_stop += 1
            self.names.add(tag.name)
            self.threads.add(threading.current_thread().name)
        if self.slow_s:
            time.sleep(self.slow_s)

    def on_error(self, error):
        self.errors.append(str(error))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--driver', required=True, choices=[d.value for d in SupportedSenseidReader])
    ap.add_argument('--conn', required=True, help='IP or serial port')
    ap.add_argument('--user')
    ap.add_argument('--password')
    ap.add_argument('--mode', choices=[m.value for m in SenseidReaderMode])
    ap.add_argument('--power', type=float, help='dBm (default: leave as is)')
    ap.add_argument('--antennas', default='1', help='comma-separated ports, e.g. 1 or 1,2 (default 1)')
    ap.add_argument('--cycles', type=int, default=5)
    ap.add_argument('--run', type=float, default=2.0, help='seconds of inventory per cycle')
    ap.add_argument('--slow', type=float, default=1.0, help='callback delay per tag in the slow-stop step (0: skip)')
    ap.add_argument('--log', default='WARNING')
    args = ap.parse_args()
    logging.basicConfig(level=args.log, format='%(asctime)s %(threadName)s %(name)s %(levelname)s %(message)s')

    report = {'driver': args.driver, 'conn': args.conn, 'mode': args.mode, 'steps': {}}
    steps = report['steps']
    threads_before = {t.name for t in threading.enumerate()}
    reader = None

    def finish(code=0):
        alive = [t.name for t in threading.enumerate() if t.name not in threads_before and t.is_alive()
                 and not t.name.startswith('bench-')]
        report['threads_left'] = sorted(alive)
        print(json.dumps(report, indent=1, default=str))
        sys.stdout.flush()
        os._exit(code)

    try:
        info = SenseidReaderConnectionInfo(driver=SupportedSenseidReader(args.driver), connection_string=args.conn,
                                           username=args.user, password=args.password)
        reader = create_SenseidReader(info)
        ok, dt = guarded('connect', lambda: reader.connect(args.conn))
        steps['connect'] = {'result': ok, 's': dt}
        if ok is False:
            finish(1)
        details, _ = guarded('details', reader.get_details)
        steps['details'] = None if details is None else {
            'model': details.model_name, 'fw': details.firmware_version, 'region': details.region,
            'antennas': details.antenna_count, 'power': [details.min_tx_power, details.max_tx_power],
            'technology': None if details.technology is None else details.technology.value}
        modes, _ = guarded('modes', reader.get_supported_modes)
        steps['modes'] = {'supported': [m.value for m in modes], 'current': reader.get_mode().value}
        if args.mode:
            _, dt = guarded('set_mode', lambda: reader.set_mode(SenseidReaderMode(args.mode)))
            steps['modes'].update(set=args.mode, s=dt, now=reader.get_mode().value)

        power = {'before': guarded('get_tx_power', reader.get_tx_power)[0]}
        if args.power is not None:
            power['set_s'] = guarded('set_tx_power', lambda: reader.set_tx_power(args.power))[1]
            power['after'] = guarded('get_tx_power', reader.get_tx_power)[0]
        steps['power'] = power
        n = (details.antenna_count if details and details.antenna_count else 1)
        ports = {int(p) for p in args.antennas.split(',')}
        wanted = [p in ports for p in range(1, n + 1)]
        ant = {'before': guarded('get_antenna_config', reader.get_antenna_config)[0]}
        ant['set_s'] = guarded('set_antenna_config', lambda: reader.set_antenna_config(list(wanted)))[1]
        ant['after'] = guarded('get_antenna_config', reader.get_antenna_config)[0]
        ant['ok'] = list(ant['after'] or []) == wanted
        steps['antennas'] = ant

        cycles = []
        for i in range(args.cycles):
            c = Counter()
            _, t_start = guarded('start', lambda: reader.start_inventory_async(c.on_tag, c.on_error))
            time.sleep(args.run)
            _, t_stop = guarded('stop', reader.stop_inventory_async)
            c.stopped = True
            time.sleep(1.0)
            cycles.append({'start_s': t_start, 'stop_s': t_stop, 'tags': c.tags, 'with_data': c.with_data,
                           'after_stop': c.after_stop, 'names': sorted(n for n in c.names if n),
                           'callback_threads': sorted(c.threads), 'errors': c.errors})
        steps['cycles'] = {
            'n': len(cycles),
            'max_start_s': max((c['start_s'] for c in cycles), default=None),
            'max_stop_s': max((c['stop_s'] for c in cycles), default=None),
            'tags': [c['tags'] for c in cycles],
            'with_data': [c['with_data'] for c in cycles],
            'after_stop': [c['after_stop'] for c in cycles],
            'names': sorted({n for c in cycles for n in c['names']}),
            'callback_threads': sorted({t for c in cycles for t in c['callback_threads']}),
            'errors': [e for c in cycles for e in c['errors']],
        }

        if args.slow:
            c = Counter(slow_s=args.slow)
            guarded('start', lambda: reader.start_inventory_async(c.on_tag, c.on_error))
            time.sleep(max(args.run, 2.0))
            try:
                _, t_stop = guarded('stop', reader.stop_inventory_async)
                steps['slow_callback_stop'] = {'callback_s': args.slow, 'stop_s': t_stop, 'tags': c.tags}
            except Hang as e:
                steps['slow_callback_stop'] = {'callback_s': args.slow, 'hang': str(e), 'tags': c.tags}
                finish(2)
            c.stopped = True
            time.sleep(args.slow + 1.0)
            steps['slow_callback_stop']['after_stop'] = c.after_stop

        c = Counter()
        guarded('start', lambda: reader.start_inventory_async(c.on_tag, c.on_error))
        time.sleep(1.0)
        _, t_disc = guarded('disconnect', reader.disconnect)
        c.stopped = True
        time.sleep(1.0)
        steps['disconnect_while_running'] = {'s': t_disc, 'tags_after': c.after_stop}
        reader = None
        time.sleep(1.0)
        finish(0)
    except Hang as e:
        report['hang'] = str(e)
        finish(2)
    except Exception as e:  # noqa: BLE001
        report['error'] = f'{type(e).__name__}: {e}'
        if reader is not None:
            try:
                guarded('disconnect', reader.disconnect, timeout=10)
            except BaseException:  # noqa: BLE001
                pass
        finish(1)


if __name__ == '__main__':
    main()
