"""Decode SenseID data without a reader: RAIN (data in the EPC), SenseRead (data in USER memory), BLE and NFC.

    pip install senseid
    python examples/parse_tags.py

The parse_* functions never raise on odd input: they give the tag with `data=None` and the reason in `tag.status`.
"""
from senseid.parsers import TagStatus, parse_ble, parse_nfc, parse_rain, senseread_read_plan


def show(title, tag):
    print(f'{title}:')
    if tag is None:
        print('  not a tag (not hex)')
        return
    print(f'  {tag.technology.value} {tag.name} id={tag.id} sn={tag.sn} fw={tag.fw_version} status={tag.status}')
    for d in tag.data or []:
        print(f'    {d.magnitude} = {d.value:.2f} {d.unit_short}')


# SenseID: the reading is in the EPC, an inventory is enough. str or bytes.
show('SenseID RAIN (EVAL-SID-RHAT)', parse_rain('000000F1D3050100A1B29411D204'))

# SenseRead: the reading is in USER memory. A reader in SENSEREAD mode reads it with the inventory; this is what
# it reads, and the parser takes the bytes it needs.
print('SenseRead read plan:', senseread_read_plan())
show('SenseRead RAIN (EVAL-SREAD-RHAT)', parse_rain('000000F1D305FF0000000001', user_mem='019411D204000000'))

# A SenseRead read without a fresh sample comes back as zeros by design: no data, and the status says why.
stale = parse_rain('000000F1D305FF0000000001', user_mem='0011111111111111')
show('SenseRead without a fresh sample', stale)
assert stale.status == TagStatus.STALE and stale.data is None

# Any other EPC is still a tag, with the reason.
show('Another RAIN tag', parse_rain('E28011606000020C2A3B4C5D'))

# SenseBLE beacon as the KL-SBLE-LCR hands it over: MAC (6 bytes) + advertising data.
show('SenseBLE (EVAL-SBLE-RHAT)', parse_ble('F44C9252C6FD03094B4C09FFFFFF050275307530'))

# SenseNFC: the NDEF message read from the tag, and its UID.
ndef = bytes.fromhex('E140000003' '25D1012155006B6C69736B6174656B2E636F6D2F742F312E68746D6C23323334352C34353030' 'FE')
show('SenseNFC (EVAL-SNFC-RHAT)', parse_nfc(ndef, uid='04AABBCCDD'))

# Tags convert to dict and JSON (and back with SenseidTag.from_dict / from_json).
print(parse_rain('000000F1D3050100A1B29411D204').to_json(indent=2))
