# senseid documentation

The [README](../README.md) has the installation, the extras and a first example of each part. Here are the details:

- [Readers](readers.md): lifecycle, callbacks and threads, errors, settings, SENSEID and SENSEREAD modes, notes per
  reader, and how a driver is written.
- [Parsers](parsers.md): the parse functions, `SenseidTag`, `TagStatus` and the YAML definitions schema.
- [Scanner](scanner.md): sources, events, and how to add a USB reader.
- [CHANGELOG](../CHANGELOG.md).

Internal notes (in Spanish):

- [`rework-2026-12.md`](rework-2026-12.md): the plan and the record of the 2.0.0 rework.
- [`klsblelcr-pendiente.md`](klsblelcr-pendiente.md): what is left in the KL-SBLE-LCR driver.

Tests: `python -m pytest tests` (no hardware needed). On a bench, `tools/bench_reader.py` exercises a real reader.
