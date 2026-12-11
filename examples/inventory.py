"""Inventory with any supported reader and print what each tag gives.

    pip install "senseid[zebra]"          # or [impinj], [thingmagic], [nur], [redrcp], [sble], [nfc]; [all]
    python examples/inventory.py ZEBRA_LLRP                           # found with the scanner
    python examples/inventory.py NURAPY COM6 --mode SENSEREAD --seconds 10
    python examples/inventory.py THINGMAGIC_LLRP 192.168.1.50 --antennas 1
    python examples/inventory.py IMPINJ_IOT 192.168.1.60 --power 25
    python examples/inventory.py ACR1552                              # NFC, NDEF mode

Without a connection string the scanner looks for one (needs senseid[discovery]; [nfc] for the ACR1552).
Enable only the antenna ports that have an antenna.
"""
import argparse
import collections
import logging
import sys
import time

from senseid.parsers import SenseidTag
from senseid.readers import (SenseidReaderConnectionInfo, SenseidReaderError, SupportedSenseidReader,
                             create_SenseidReader)
from senseid.readers.scanner import SenseidReaderScanner


def optional(getter):
    """A setting the reader may not have (an NFC reader has no tx power)."""
    try:
        return getter()
    except NotImplementedError:
        return None


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('driver', choices=[d.value for d in SupportedSenseidReader])
    p.add_argument('connection_string', nargs='?', help='serial port, IP or PC/SC reader name (default: scan)')
    p.add_argument('--mode', help='SENSEID (default), SENSEREAD, or NDEF / BULK for NFC')
    p.add_argument('--seconds', type=float, default=10.0)
    p.add_argument('--power', type=float, help='tx power in dBm (clamped to the reader range)')
    p.add_argument('--antennas', help='ports to enable, e.g. 1 or 1,2')
    p.add_argument('--username', help='Impinj R700 (IMPINJ_IOT) user, if not the default')
    p.add_argument('--password', help='Impinj R700 (IMPINJ_IOT) password, if not the default')
    p.add_argument('-v', '--verbose', action='store_true', help='SDK log at DEBUG')
    args = p.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format='%(asctime)s %(levelname)s %(name)s: %(message)s')

    driver = SupportedSenseidReader(args.driver)
    connection_string = args.connection_string
    if connection_string is None:
        print(f'Looking for a {driver.value} reader...')
        with SenseidReaderScanner() as scanner:
            found = scanner.wait_for_reader_of_type(driver, timeout_s=10)
        if found is None:
            sys.exit(f'No {driver.value} reader found: pass its connection string')
        connection_string = found.connection_string
    info = SenseidReaderConnectionInfo(driver=driver, connection_string=connection_string,
                                       username=args.username, password=args.password)

    counts = collections.Counter()
    last = {}

    def on_tag(tag: SenseidTag):
        # Called from the SDK's delivery thread, never after stop_inventory_async() has returned.
        counts[tag.id] += 1
        last[tag.id] = tag

    def on_error(error: SenseidReaderError):
        # CONNECTION_LOST and the like. reader.resume_from_error() reconnects and starts again.
        print(f'Reader error: {error.error_type}: {error.message}')

    with create_SenseidReader(info) as reader:           # disconnects at the end, also on Ctrl+C
        if not reader.connect(info.connection_string):
            sys.exit(f'Could not connect to {info.connection_string}: {reader.last_error}')
        print('Reader:', reader.get_details())
        if args.mode:
            reader.set_mode(args.mode.upper())
        if args.power is not None:
            reader.set_tx_power(args.power)
        if args.antennas:
            ports = {int(x) for x in args.antennas.split(',')}
            count = (reader.get_details().antenna_count or 0) if reader.get_details() else 0
            reader.set_antenna_config([port in ports for port in range(1, max(count, max(ports)) + 1)])
        print(f'Mode {reader.get_mode().value}, tx power {optional(reader.get_tx_power)} dBm, '
              f'antennas {optional(reader.get_antenna_config)}')

        if not reader.start_inventory_async(on_tag, on_error):
            sys.exit(f'Could not start: {reader.last_error}')
        print(f'Inventory for {args.seconds:g} s (Ctrl+C to stop)...')
        try:
            time.sleep(args.seconds)
        except KeyboardInterrupt:
            pass
        reader.stop_inventory_async()

    print(f'{sum(counts.values())} reads of {len(counts)} tags')
    for tag_id, n in counts.most_common():
        tag = last[tag_id]
        data = ', '.join(f'{d.magnitude_short}={d.value:.2f}{d.unit_short}' for d in tag.data) if tag.data else '-'
        print(f'  {tag_id}  {n:5d}  {n / args.seconds:6.1f}/s  {tag.name}  {tag.status}  {data}')


if __name__ == '__main__':
    main()
