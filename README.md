# TREV-CHARGE

Raspberry Pi controller for the Terps Racing EV charger: physical SOC/current
inputs, OLED, HVC CAN monitoring, and TC HK-LF-540-14 standard protocol 1000.

## Charging behavior

| HVC SOC | Requested voltage | Termination |
| --- | --- | --- |
| Fresh (less than 1 second old) | 4.20 V × series count; 453.6 V at 108S | SOC >= target requests STOP; completion stays latched until a new session |
| Missing/stale, lookup >= 350 V | RS50 lookup voltage; 426.60 V at 80%, sent as 426.6 V | Rectifier handles CV taper and termination |
| Missing/stale, lookup < 350 V | 350 V command; lookup retained as a separate stop threshold | Fresh charger voltage >= lookup threshold latches STOP |

Requested current is bounded by the operator limit (14 A), charger rating, and
any received HVC current limit. Voltage is bounded by both charger and pack.
HK-LF-540-14 limits are 350–680 V / 14 A. Commands outside these limits fault. For a low-SOC fallback lookup below 350 V,
the controller explicitly requests 350 V and monitors charger-reported voltage
against the lower lookup threshold. For example, 10% means a 350 V CAN command
and STOP at reported voltage >= 340.2 V. The OLED shows `Stop at:340.2V`.
If already at/above the threshold, START is inhibited. Completion stays latched
through voltage relaxation or HVC recovery until an operator OFF/ON cycle.
Missing/stale charger feedback still inhibits charging/faults as before.


## Running

Use the project virtual environment with dependencies from `requirements.txt`.

```bash
# Offline summary: no GPIO, CAN, or OLED opened.
.venv/bin/python main.py

# Tests, including virtual-CAN STOP traffic; no physical equipment needed.
.venv/bin/python -m unittest discover -s tests -v

# Bench mode: opens CAN, sends only STOP, receives feedback; no GPIO required.
.venv/bin/python main.py --stop-only

# Physical controls and OLED; requires real Pi hardware and configured CAN.
.venv/bin/python main.py --hardware
```

`--hardware` is not an enable bypass. Startup sends STOP. The rocker must be
observed OFF, then switched ON with fresh fault-free charger feedback and valid
limits before START is sent. Booting with the rocker ON cannot start charging.
After completion or a fault, clear the fault cause and deliberately cycle OFF/ON.
Healthy feedback returning alone cannot restart charging. Panic has no documented
clear message, so it remains inhibited until process restart after inspection.
GPIO/OLED initialization or loop errors request STOP and close the application.

## Fail-safe behavior implemented

- Extended command ID `0x1806E5F4`, feedback ID `0x18FF50E5`, 8-byte frames.
- Big-endian voltage/current fields in 0.1-unit increments; round downward.
- Periodic commands every 1 second, plus immediate changes and STOP requests.
- Feedback timeout at 3 seconds; command scheduling gap at 2 seconds faults.
- Bounded nonblocking receive loops and a 50 ms CAN send timeout.
- All documented charger fault bits inhibit charging. Reserved bits are retained.
- HVC IO summary (SDC/IMD/BMS OK), BMS error/state, panic, and protection-line
  fault messages are decoded from `dbc/hvc.dbc`. Each reported fault remains
  recorded until its own healthy message arrives; controller faults also require
  operator re-arm. SOC loss does not erase a previously reported fault.
- HVC current-limit direction is unconfirmed. Use the smaller of the two reported
  magnitudes conservatively; retain it through loss until a new limit arrives.
- Missing HVC bus is retried every 5 seconds; missing charger transport cannot start.
- CAN errors, invalid targets, operator OFF and orderly shutdown request STOP;
  faults latch. STOP uses control byte `01` **and** zero current.

No automatic enable is inferred from a CAN connection. STOP is best-effort and
is not proof of HV isolation. The TC's reported 5-second command watchdog is an
additional device behavior, not a substitute for the analog shutdown circuit.
No timing/compliance claim is made for hardwired shutdown or process/power loss.

## CAN setup and bench verification

Defaults in `config/settings.py`: **can0 = HVC at 500 kbit/s**, **can1 = charger
at 250 kbit/s**. The interface names are configurable and must be different.
Confirm the exact Waveshare HAT variant, oscillator, interrupt pins and device-tree
overlays; this repository does not install or guess them.

On the Pi, after the HAT is correctly configured:

```bash
sudo apt-get install can-utils
ip -details link show
sudo ip link set can0 up type can bitrate 500000
sudo ip link set can1 up type can bitrate 250000
ip -details -statistics link show can1
candump can1
```

Verify CAN H/L wiring, power/reference/isolation and termination. The charger has
no built-in termination according to the brief; provide the required 120-ohm
termination at each bus end. Confirm interface assignment experimentally.
First observe feedback `18FF50E5` with receive-only `candump`, then use the
STOP-only application in the intended disconnected bench setup. No traffic can
also indicate a missing wake/enable condition rather than a broken CAN interface.

## Remaining hardware/vendor verification

- Model confirmed by Lynn: **HK-LF-540-14**. Protocol 1000 at 250 kbit/s is
  implemented from the provided brief; confirm the unit is not vendor-customized.
- Feedback current sign location remains ambiguous: raw bytes and `current_raw_u16`
  are retained; `current_amps` is `None` and OLED current is unknown.
- Confirm HVC current-limit direction, SOC period (one-second timeout is provisional),
  and IO/state/protection-line semantics against the running HVC firmware.
- Verify analog SDC actually removes charge permission independently, including
  missing Pi power/process, disconnected CAN and cell/temperature faults.
- Verify model-specific wake/enable wiring, connector pinout, contactors/HVIL,
  AC/thermal derating and rectifier taper/termination behavior.


Implementation reuses existing `controller/charger.py`, `controller/bms.py`,
`hardware/can_bus.py`, `controller/state.py`, `config/settings.py` and `main.py`.
Only one new test file was needed for this TC integration: `tests/test_charger.py`.
The automated suite uses mocked transports and a virtual CAN bus; it does not
verify physical charger operation or certify electrical/rules compliance.

## Raspberry Pi 3B hardware diagnostics

Stop `main.py` and any charger service before these checks. Run from the repository
root in the Pi's virtual environment (`python3 -m venv .venv` and
`.venv/bin/python -m pip install -r requirements.txt` if not already installed).
Enable I2C and SPI using the Pi configuration tools. The exact CAN HAT overlays
and pin assignments still need verifying for your board. Check that HAT IRQ pins
do not overlap the configured GPIO inputs. Use the existing GPIO backend setup;
if permissions fail, correct access to the GPIO/I2C devices rather than running
multiple competing hardware processes.

One script provides separate checks; none sends charger START:

```bash
# OLED: all-on/off, borders/diagonals, then application text; asks for visual confirmation.
.venv/bin/python hardware_test.py screen
# Optional alternate I2C address:
.venv/bin/python hardware_test.py screen --address 0x3D

# Rocker plus both encoder directions; finishes when all transitions were observed.
.venv/bin/python hardware_test.py inputs --seconds 60

# Continuous OLED monitor: rocker, encoder 1 (SOC), encoder 2 (current), and a cat.
# Counts start at zero; prints every observed change. Ctrl+C clears the OLED and exits.
# No CAN required. Supports --address and --i2c-port; --seconds does not limit this mode.
.venv/bin/python hardware_test.py inputs-live

# Receive-only device checks using the configured interfaces.
.venv/bin/python hardware_test.py can0 --seconds 30
.venv/bin/python hardware_test.py can1 --seconds 30

# Explicit charger STOP-only transmission plus feedback reception.
.venv/bin/python hardware_test.py can1 --stop-tx --seconds 30
```

Input wiring uses BCM numbering: rocker **16**, SOC encoder **17/27**, current
encoder **22/24**, I2C **2/3**. The rocker uses a pull-up and is active when pulled
low. Encoder pushbuttons have no configured pins and are not tested. Input PASS
means both rocker states and both movement signs on each encoder were seen;
confirm clockwise increases the intended setting and inspect output for bouncing.
OLED PASS requires your visual confirmation; a successful I2C write alone cannot
verify visible pixels. The display is cleared when the test exits.

`can0` checks recognized HVC messages at the configured HVC interface; `can1`
checks TC feedback at the configured charger interface. `--channel canX` overrides
the selected physical port. Bring the interfaces up first using the CAN setup
commands above. The script prints interface/error counters before and after,
raw frames and decoded device data. A recognized device frame is required for
PASS. No frames is inconclusive about hardware: the remote device may be off or
need wake/enable. Device faults are printed separately from communication success.
Receive-only means no application transmissions; the CAN controller can still ACK.
A successful STOP send only proves acceptance by the local CAN stack, not that
the rectifier acted on it. Verify on a second analyzer when testing transmission.

For a physical **TX and RX test of both CAN ports**, isolate both ports from
charger/HVC/vehicle wiring. Connect CAN H to CAN H and CAN L to CAN L, with the
reference wiring required by your transceivers and correct bus-end termination.
Both ports must use the SAME bitrate for this test:

```bash
# Isolated bench only: temporarily set both ports to 250 kbit/s.
sudo ip link set can0 down
sudo ip link set can1 down
sudo ip link set can0 up type can bitrate 250000
sudo ip link set can1 up type can bitrate 250000
.venv/bin/python hardware_test.py crosslink --isolated-bench --seconds 5

# Restore HVC bitrate BEFORE reconnecting the vehicle.
sudo ip link set can0 down
sudo ip link set can0 up type can bitrate 500000
```

Crosslink sends a randomized standard-ID `0x123` diagnostic payload in each
direction and requires an exact match on the other physical port. It does not
use local echo as proof of transmission. Do not run it on an attached vehicle
bus. It proves port-to-port communication, not the charger protocol or SDC.
Exit codes: **0** pass, **1** failed/incomplete, **130** interrupted. These tests
must be run on the Pi to establish real hardware functionality; development-host
syntax/unit checks do not establish that.
