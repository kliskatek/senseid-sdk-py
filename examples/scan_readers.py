"""Show the readers the scanner finds and loses (plug and unplug a USB reader, power a network reader on and off).

    pip install "senseid[discovery,nfc]"
    python examples/scan_readers.py

Sources whose dependency is not installed are left off, and the log says what to install.
"""
import logging

from senseid.readers.scanner import ScannerEvent, SenseidReaderScanner

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(name)s: %(message)s')


def changed(event: ScannerEvent, info):
    # Called from the scanner's own thread, one event at a time.
    sign = '+' if event is ScannerEvent.ADDED else '-'
    print(f'{sign} {info.driver.value:16s} {info.connection_string}')


with SenseidReaderScanner(event_callback=changed) as scanner:
    input('Looking for readers. Press Enter to stop.\n')
    print('Readers now:', [(r.driver.value, r.connection_string) for r in scanner.get_readers()])
