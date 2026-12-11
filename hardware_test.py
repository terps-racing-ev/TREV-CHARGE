"""Interactive Pi diagnostics. Run separately from main.py; no START commands."""
from __future__ import annotations

import argparse
from contextlib import ExitStack
import secrets
import subprocess
import time

from config import pins
from config.settings import settings


def link_status(channel):
    try:
        subprocess.run(['ip', '-details', '-statistics', 'link', 'show', channel], check=True)
    except FileNotFoundError:
        print('ip command unavailable; cannot show interface counters.')


def open_bus(stack, channel):
    from hardware.can_bus import CANInterface
    bus = CANInterface(channel)
    stack.callback(bus.close)
    bus.connect()
    return bus


def screen(args):
    from PIL import Image, ImageDraw
    from hardware.display import OLEDDisplay
    from ui.screens import ScreenData, draw_main_screen
    display = OLEDDisplay(address=args.address, port=args.i2c_port)
    try:
        for label, fill in [('All pixels ON', 1), ('All pixels OFF', 0)]:
            print(label)
            display.show(Image.new('1', (128, 64), fill))
            time.sleep(2)
        image = Image.new('1', (128, 64))
        draw = ImageDraw.Draw(image)
        draw.rectangle((0, 0, 127, 63), outline=1)
        draw.line((0, 0, 127, 63), fill=1)
        draw.line((0, 63, 127, 0), fill=1)
        print('Border and diagonals: verify all four edges are visible.')
        display.show(image)
        time.sleep(3)
        display.show(draw_main_screen(ScreenData(
            target_voltage=426.6, target_current=8, actual_voltage=400,
            status='TEST', error='NONE')))
        print('Application screen: verify readable text and correct orientation.')
        answer = input('Did all patterns and the application screen look correct? [y/N] ')
        return 0 if answer.strip().lower() == 'y' else 1
    finally:
        display.clear()


def inputs(args):
    from hardware.encoders import Encoders
    from hardware.switches import Switches
    print(f'BCM pins: rocker={pins.ROCKER_SWITCH}; SOC={pins.SOC_ENCODER_A}/{pins.SOC_ENCODER_B}; '
          f'current={pins.CURRENT_ENCODER_A}/{pins.CURRENT_ENCODER_B}')
    print('Toggle the rocker OFF and ON. Turn EACH encoder in BOTH directions.')
    print('Encoder pushbuttons are not configured and are not tested.')
    with ExitStack() as stack:
        encoders = Encoders()
        stack.callback(encoders.close)
        switches = Switches()
        stack.callback(switches.close)
        seen_switch = set()
        seen_directions = [set(), set()]
        totals = [0, 0]
        deadline = time.monotonic() + args.seconds
        while time.monotonic() < deadline:
            enabled = switches.enabled
            if enabled not in seen_switch:
                print('Rocker:', 'ON' if enabled else 'OFF', flush=True)
            seen_switch.add(enabled)
            for index, delta in enumerate(encoders.read_deltas()):
                if delta:
                    totals[index] += delta
                    seen_directions[index].add(1 if delta > 0 else -1)
                    print(f'{("SOC", "Current")[index]}: delta={delta:+d}, total={totals[index]}', flush=True)
            if len(seen_switch) == 2 and all(len(d) == 2 for d in seen_directions):
                print('All input transitions detected. Verify clockwise gives the intended positive direction.')
                return 0
            time.sleep(0.01)
        print(f'Timeout: rocker states={seen_switch}, encoder directions={seen_directions}')
        return 1


def draw_live_inputs(enabled, totals):
    """Render the live controls and a small cat on the 128x64 OLED."""
    from PIL import Image, ImageDraw, ImageFont
    image = Image.new('1', (128, 64))
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=10)
    draw.text((0, 0), 'LIVE INPUTS', font=font, fill=1)
    draw.text((0, 20), f'Rocker: {"ON" if enabled else "OFF"}', font=font, fill=1)
    for index, total in enumerate(totals):
        draw.text((0, 34 + index * 14), f'Encoder {index + 1}: {total:+d}', font=font, fill=1)
    # Pointed ears, eyes, nose, and whiskers in the upper-right corner.
    draw.polygon([(103, 15), (103, 2), (109, 6), (119, 6),
                  (125, 2), (125, 15), (120, 18), (108, 18)], outline=1)
    draw.point([(109, 10), (119, 10), (114, 13)], fill=1)
    draw.line((100, 12, 107, 13), fill=1)
    draw.line((100, 16, 107, 15), fill=1)
    draw.line((121, 13, 127, 12), fill=1)
    draw.line((121, 15, 127, 16), fill=1)
    return image


def inputs_live(args):
    from hardware.display import OLEDDisplay
    from hardware.encoders import Encoders
    from hardware.switches import Switches
    print('Live OLED inputs: encoder 1 = SOC; encoder 2 = current.')
    print('Counts start at zero. No timeout; press Ctrl+C to stop. No CAN is opened.')
    with ExitStack() as stack:
        display = OLEDDisplay(address=args.address, port=args.i2c_port)
        stack.callback(display.clear)
        encoders = Encoders()
        stack.callback(encoders.close)
        switches = Switches()
        stack.callback(switches.close)
        totals = [0, 0]
        previous = None
        while True:
            enabled = switches.enabled
            for index, delta in enumerate(encoders.read_deltas()):
                totals[index] += delta
            state = (enabled, *totals)
            if state != previous:
                display.show(draw_live_inputs(enabled, totals))
                print(f'Rocker: {"ON" if enabled else "OFF"}; '
                      f'Encoder 1: {totals[0]:+d}; Encoder 2: {totals[1]:+d}', flush=True)
                previous = state
            time.sleep(0.05)


def listen(args):
    from controller.bms import HVCMonitor, SOC_FRAME_ID
    from controller.charger import COMMAND_ID, encode_command, is_charger_feedback, decode_feedback
    channel = args.channel or (settings.can_bms_interface if args.test == 'can0'
                               else settings.can_charger_interface)
    if args.stop_tx and args.test != 'can1':
        raise ValueError('--stop-tx is only for the charger test (can1)')
    print(f'{channel}: ' + ('TC STOP transmission + receive' if args.stop_tx else 'receive only (no application frames sent)'))
    print('SocketCAN may still ACK frames; this is not controller hardware listen-only mode.')
    link_status(channel)
    count = expected = errors = sent = 0
    monitor = HVCMonitor()
    end = time.monotonic() + args.seconds
    next_send = 0.0
    with ExitStack() as stack:
        bus = open_bus(stack, channel)
        while time.monotonic() < end:
            now = time.monotonic()
            if args.stop_tx and now >= next_send:
                bus.send(COMMAND_ID, encode_command(settings.charger_min_voltage, 0), extended=True)
                next_send = now + 1
                sent += 1
            msg = bus.receive(timeout=0.05)
            if msg is None:
                continue
            count += 1
            print(f'{msg.arbitration_id:08X} {"EXT" if msg.is_extended_id else "STD"} '
                  f'DLC={msg.dlc} {bytes(msg.data).hex(" ")}', flush=True)
            if msg.is_error_frame:
                errors += 1
            if args.test == 'can1' and is_charger_feedback(msg):
                expected += 1
                feedback = decode_feedback(msg.data)
                print(f'  TC: {feedback.voltage:.1f} V; current raw=0x{feedback.current_raw_u16:04X}; '
                      f'faults={feedback.fault_names}; status=0x{feedback.status:02X}')
            elif args.test == 'can0' and monitor.receive(msg):
                expected += 1
                print(f'  HVC: {monitor.snapshot()}')
                if msg.arbitration_id == SOC_FRAME_ID:
                    print('  Valid HVC SOC frame received')
    link_status(channel)
    print(f'Frames={count}; recognized={expected}; error frames={errors}; STOP frames queued={sent}')
    print('A communication PASS does not mean charger/HVC faults are clear or TX was verified remotely.')
    if not expected:
        print('No expected device frames. Check power/wake, bitrate, wiring and interface assignment.')
    return 0 if expected and not errors else 1


def crosslink(args):
    """Requires two physically wired, isolated CAN ports at the SAME bitrate."""
    if not args.isolated_bench:
        raise ValueError('crosslink requires --isolated-bench (both ports disconnected from charger/HVC)')
    if args.first == args.second:
        raise ValueError('Crosslink requires two different interfaces')
    link_status(args.first)
    link_status(args.second)
    with ExitStack() as stack:
        first = open_bus(stack, args.first)
        second = open_bus(stack, args.second)
        for sender, receiver in ((first, second), (second, first)):
            payload = b'TREV' + secrets.token_bytes(4)
            sender.send(0x123, payload)
            end = time.monotonic() + args.seconds
            matched = False
            while time.monotonic() < end:
                msg = receiver.receive(timeout=0.05)
                if (msg is not None and msg.arbitration_id == 0x123
                        and not msg.is_extended_id and not msg.is_remote_frame
                        and not msg.is_error_frame and msg.dlc == 8 and bytes(msg.data) == payload):
                    matched = True
                    break
            print(f'{sender.channel} -> {receiver.channel}: {"PASS" if matched else "FAIL"}')
            if not matched:
                return 1
    link_status(args.first)
    link_status(args.second)
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('test', choices=['screen', 'inputs', 'inputs-live', 'can0', 'can1', 'crosslink'])
    parser.add_argument('--seconds', type=int, default=30, help='Input/CAN timeout; crosslink timeout per direction')
    parser.add_argument('--channel', help='Override selected CAN interface for can0/can1 device test')
    parser.add_argument('--stop-tx', action='store_true', help='can1 only: send TC STOP/zero-current frames once a second')
    parser.add_argument('--i2c-port', type=int, default=1)
    parser.add_argument('--address', type=lambda value: int(value, 0), default=0x3C)
    parser.add_argument('--first', default='can0', help='First isolated crosslink port')
    parser.add_argument('--second', default='can1', help='Second isolated crosslink port')
    parser.add_argument('--isolated-bench', action='store_true', help='Confirm crosslink ports are isolated from vehicle devices')
    args = parser.parse_args()
    if args.seconds <= 0:
        parser.error('--seconds must be positive')
    if args.stop_tx and args.test != 'can1':
        parser.error('--stop-tx is only valid with can1')
    print('Run with main.py/charger service stopped so only this process owns the hardware.')
    try:
        result = {'screen': screen, 'inputs': inputs, 'inputs-live': inputs_live, 'can0': listen,
                  'can1': listen, 'crosslink': crosslink}[args.test](args)
        print('PASS' if result == 0 else 'FAIL / incomplete verification')
        return result
    except KeyboardInterrupt:
        if args.test == 'inputs-live':
            print('\nLive input monitor stopped.')
            return 0
        print('\nInterrupted; test incomplete.')
        return 130
    except Exception as exc:
        print(f'FAIL: {type(exc).__name__}: {exc}')
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
