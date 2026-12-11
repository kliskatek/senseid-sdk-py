# KL-SBLE-LCR en el SDK: lo que falla y cómo rehacerlo

Nota para la sesión que trabaja en el lector KL-SBLE-LCR (11-dic-2026).

El rework del SDK (`documentation/rework-2026-12.md`) **no toca** `src/senseid/readers/klsblelcr.py` ni el paquete
`driver-sble-py-klsblelcf`, porque el lector no está terminado. Esta nota resume lo que encontró la revisión, para
arreglarlo junto con el lector.

El parser BLE (`SenseidBleTag`) sí lo arregla el rework, en el paso 3. Hasta entonces, un beacon malo puede lanzar una
excepción (ver el fallo 4).

## Envoltorio del SDK (`src/senseid/readers/klsblelcr.py`)

1. **`connect()` devuelve siempre True** (líneas 24-27). Ignora lo que devuelve `driver.connect()`, así que OSIRIS
   se cree conectado aunque el puerto no abra. Además, el callback se pone después de conectar.
2. **`disconnect()` no para el inventario** (34-35): solo cierra el transporte. Falta ver en el banco si la portadora
   se queda encendida después.
3. **`error_callback` se ignora** (67-70). Si se desenchufa el USB, nadie avisa: OSIRIS sigue en "running" sin
   beacons.
4. **Un beacon que el parser no entiende mata la entrega.** `_sble_notification_callback` (29-32) llama a
   `SenseidBleTag(beacon)` sin `try/except`. Si el parser lanza (un CTN sin sonda, 4095, o un beacon "KL" corto), la
   excepción sube al `CallbackThread` del driver, que tampoco la captura (`host_handler.py:28-33`). El hilo muere y no
   llegan más beacons hasta reconectar.
5. **Los detalles están escritos a mano** (37-48): firmware `1.0.0`, región `EU` y potencia de 10 a 31 dBm.
   `technology` sale vacío, y OSIRIS lo parchea. Deberían salir del lector, por ejemplo con un comando de versión de
   firmware, si lo hay.
6. **`set_tx_power` no comprueba el rango** (57-58) y devuelve lo que diga el driver.
7. **Dependencia sin versión mínima.** `set_rf_channel`, `start_cw`, `start_test_signal` y `get_temperature` necesitan
   `driver-sble-py-klsblelcf` 1.3.0, que no está en PyPI. El SDK pide el paquete sin versión, y con la 1.2.1
   (la del venv de OSIRIS) esas llamadas dan AttributeError.
8. **Restos**: `self.tx_power` no se usa (22), y `_sble_notification_callback` tiene un `pass` sobrante (32).

## Driver (`driver-sble-py-klsblelcf`)

1. **Cada `KlSbleLcr()` arranca un hilo que no termina nunca.** El `CallbackThread` se crea en el constructor de
   `HostHandler` (`protocols/host/host_handler.py:21`). OSIRIS crea un lector nuevo en cada conexión, así que van
   quedando hilos.
2. **Esperas activas cada 1 ms**:
   - el `CallbackThread` (`host_handler.py:28-33`);
   - la espera de respuesta (`:133-134`);
   - el `RxThread` del puerto serie (`transports/serial.py:79-80`).

   Con tres `sleep(0.001)`, el driver gasta CPU aunque el lector esté parado. Con `queue.get(timeout=...)` y una
   lectura serie con timeout, los hilos se quedan dormidos de verdad.
3. **`disconnect()` hace `join()` sin límite** (`transports/serial.py:51`): si el hilo de recepción se atasca,
   desconectar se cuelga.
4. **Los callbacks no tienen `try/except`** (fallo 4 del envoltorio).
5. **La 1.3.0 está solo en el repo local, no en PyPI.**

## Cómo encajarlo en el SDK nuevo

En el paso 1 del rework, todos los lectores pasan a una clase base común. Ella se encarga de:
- los estados;
- que start y stop se puedan llamar dos veces;
- entregar los tags desde un hilo propio del SDK, de modo que una app lenta no bloquee al lector;
- avisar de los errores;
- comprobar la potencia y las antenas.

La clase base está en `src/senseid/readers/base.py` (commit `67d131a` y siguientes). El KL-SBLE-LCR solo tiene que
implementar lo suyo, con estos métodos:

| Método | Qué hace |
|---|---|
| `technology = SenseidTechnologies.BLE` y `supported_modes = (SenseidReaderMode.SENSEID,)` | Atributos de clase |
| `__init__` | Llamar a `super().__init__()` y crear el driver |
| `_connect(connection_string)` | Abrir el puerto. Si falla o el lector no contesta, lanzar una excepción, no devolver True |
| `_disconnect()` | Cerrar el puerto y terminar los hilos del driver |
| `_read_details()` | Devolver `SenseidReaderDetails` con los datos reales del lector (modelo, firmware, potencia mínima y máxima). La base rellena `technology` |
| `_get_tx_power()` y `_set_tx_power(dbm)` | La base ya recorta la potencia a los límites de los detalles |
| `_get_antenna_config()` y `_set_antenna_config(config)` | Con una antena, `[True]` y no hacer nada |
| `_start()` y `_stop()` | Arrancar y parar la recepción de beacons. Si falla, lanzar una excepción |
| `self._deliver(tag)` | Desde el callback del driver, para cada beacon. `parse_ble` debe devolver None ante un beacon raro en lugar de lanzar una excepción (paso 3); mientras tanto, atrapar la excepción en el callback |
| `self._report_error(SenseidReaderError(SenseidReaderError.CONNECTION_LOST, '...'))` | Cuando se pierda el puerto serie. La app recibe el error y puede llamar a `resume_from_error()`, que reconecta con `_disconnect` + `_connect` y vuelve a arrancar |

Los demás métodos públicos (`connect`, `start_inventory_async`, `set_tx_power`...) no se redefinen: vienen de la base.
Para ver cómo queda un driver serie con un hilo que vigila el puerto, el modelo es `src/senseid/readers/redrcp.py`.
En `tests/test_drivers.py` hay tests de cada envoltorio sobre un driver falso; conviene añadir uno igual para este.

Las funciones de certificación (canal fijo, CW, señal de prueba, temperatura) se quedan como métodos propios del
KL-SBLE-LCR.

Mientras el KL-SBLE-LCR siga con el envoltorio de ahora, la clase base nueva lo admite tal cual: los métodos públicos
de siempre siguen funcionando si una subclase los redefine.
