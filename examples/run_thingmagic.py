"""ThingMagic Mercury6 (M6) over LLRP: connect, show the details, inventory for a few seconds in SENSEID and in
SENSEREAD mode and print what each tag gives.
   python examples/run_thingmagic.py <ip> [seconds] [antenna ports, e.g. 1 or 1,2]
Only enable ports that have an antenna: the driver turns the M6 antenna detection off while connected."""
import collections
import logging
import sys
import time

from src.senseid.parsers import SenseidTag
from src.senseid.readers import SenseidReaderConnectionInfo, SenseidReaderMode, SupportedSenseidReader, \
    create_SenseidReader

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s: %(message)s')

ip = sys.argv[1] if len(sys.argv) > 1 else '192.168.17.192'
seconds = float(sys.argv[2]) if len(sys.argv) > 2 else 5
ports = [int(p) for p in sys.argv[3].split(',')] if len(sys.argv) > 3 else [1]

info = SenseidReaderConnectionInfo(driver=SupportedSenseidReader.THINGMAGIC_LLRP, connection_string=ip)
reader = create_SenseidReader(info)
if not reader.connect(info.connection_string):
    sys.exit('connect failed')
print('details:', reader.get_details())
print('tx power:', reader.get_tx_power(), 'dBm')
reader.set_antenna_config([p in ports for p in range(1, 5)])
print('antennas:', reader.get_antenna_config())

counts = collections.Counter()
last = {}


def on_tag(tag: SenseidTag):
    counts[tag.id] += 1
    last[tag.id] = tag


try:
    for mode in (SenseidReaderMode.SENSEID, SenseidReaderMode.SENSEREAD):
        counts.clear()
        last.clear()
        reader.set_mode(mode)
        reader.start_inventory_async(notification_callback=on_tag)
        time.sleep(seconds)
        reader.stop_inventory_async()
        print(f'--- {mode.value}: {sum(counts.values())} reads in {seconds} s')
        for epc, n in counts.most_common():
            t = last[epc]
            data = ', '.join(f'{d.magnitude_short}={d.value:.3f}{d.unit_short}' for d in t.data) if t.data else '-'
            print(f'  {epc}  {n:5d}  {n / seconds:6.1f}/s  {t.name}  {data}')
finally:
    reader.disconnect()
