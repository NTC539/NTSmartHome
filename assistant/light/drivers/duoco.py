"""Лента ELK-BLEDOB / duoCo Strip. Подтверждённый протокол:

    ON      7E 04 04 F0 00 01 FF 00 EF
    OFF     7E 04 04 00 00 00 FF 00 EF
    COLOR   7E 07 05 03 RR GG BB 10 EF   (RR/GG/BB = 0..255)

Все кадры пишутся в FFF3 БЕЗ ответа (response=False), пауза ~50 мс.
Яркость реализуем масштабированием RGB (надёжно); отдельный кадр яркости
(7E 04 01 XX 01 FF FF 00 EF) оставлен как опция для будущих экспериментов.
"""
import asyncio
import pathlib

from bleak import BleakClient, BleakScanner

DUMP = pathlib.Path(__file__).with_name("duoco_dump.json")
NAME_DEFAULT = "ELK-BLED"
UUID_FFF3 = "0000fff3-0000-1000-8000-00805f9b34fb"

ON = bytes.fromhex("7E0404F00001FF00EF")
OFF = bytes.fromhex("7E0404000000FF00EF")


def color_frame(r, g, b):
    return bytes([0x7E, 0x07, 0x05, 0x03,
                  r & 0xFF, g & 0xFF, b & 0xFF, 0x10, 0xEF])


def brightness_frame(level):           # опционально, 0..255
    return bytes([0x7E, 0x04, 0x01, level & 0xFF, 0x01, 0xFF, 0xFF, 0x00, 0xEF])


def scan(name_contains=""):
    async def _s():
        return await BleakScanner.discover(timeout=6)
    devs = asyncio.run(_s())
    want = (name_contains or NAME_DEFAULT).lower()
    hit = [d for d in devs if want in (d.name or "").lower()]
    return hit or devs


def _resolve_addr(addresses, name_contains):
    if addresses:
        return addresses[0]
    devs = scan(name_contains)
    return devs[0].address if devs else None


async def _send(addr, frames):
    async with BleakClient(addr, timeout=15) as c:
        for f in frames:
            await c.write_gatt_char(UUID_FFF3, f, response=False)
            await asyncio.sleep(0.05)


def set_state(name_contains="", addresses=None, on=None, rgb=None,
              brightness=None, effect=None):
    addr = _resolve_addr(addresses, name_contains)
    if not addr:
        return False, "лента не найдена в эфире (включите её)"

    frames = []
    if on is False:
        frames.append(OFF)
    else:
        if on is True or rgb:
            frames.append(ON)
        if rgb:
            r, g, b = list(rgb)
            if brightness is not None:
                k = max(0, min(100, int(brightness))) / 100.0
                r, g, b = int(r * k), int(g * k), int(b * k)
            frames.append(color_frame(r, g, b))
        if not frames:
            frames.append(ON)

    try:
        asyncio.run(_send(addr, frames))
    except Exception as e:
        return False, f"лента: {e}"
    return True, f"лента: отправлено {len(frames)} кадров"


if __name__ == "__main__":
    import sys
    import time
    args = sys.argv[1:]
    if not args:
        for d in scan():
            print(d.address, "|", d.name)
    elif args[0] == "probe":
        addr = _resolve_addr(None, NAME_DEFAULT)
        if not addr:
            raise SystemExit("устройство не найдено")
        async def _p():
            async with BleakClient(addr, timeout=15) as c:
                for name, f in [("ON", ON), ("GREEN", color_frame(0, 255, 0)),
                                ("RED", color_frame(255, 0, 0)), ("OFF", OFF)]:
                    print("->", name, f.hex())
                    await c.write_gatt_char(UUID_FFF3, f, response=False)
                    await asyncio.sleep(2)
        asyncio.run(_p())
    elif args[0] == "inspect":
        from assistant.light.drivers import bleak_tools
        print(bleak_tools.inspect(name_contains=NAME_DEFAULT, dump=DUMP))