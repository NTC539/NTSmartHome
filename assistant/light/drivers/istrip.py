"""Торшеры iStrip Pro (2 шт).

Сегодня работает: scan/inspect:
    python -m assistant.drivers.istrip
    python -m assistant.drivers.istrip inspect

Чтобы set_state() заработал, положите рядом файл протокола из открытой
Home-Assistant-интеграции iStrip+ (там AES-пакеты, самим не угадать):
    curl -o assistant/drivers/istrip_proto.py https://raw.githubusercontent.com/vakintosh/istrip_plus_HA/main/custom_components/istrip/payload_generator.py
    pip install pycryptodome
Драйвер сам найдёт в нём функции on/off/color и разошлёт пакеты на оба торшера.
"""
import pathlib

from assistant.light.drivers import bleak_tools
from assistant.light.lights import DriverMissing

DUMP = pathlib.Path(__file__).with_name("istrip_dump.json")

_NAMES = {
    "on": ["turn_on", "power_on", "on"],
    "off": ["turn_off", "power_off", "off"],
    "color": ["color", "rgb", "colour"],
    "brightness": ["brightness", "dim"],
}


def scan(name_contains=""):
    return bleak_tools.scan(name_contains=name_contains or "SSL-")


def _find(proto, kind):
    for key in _NAMES[kind]:
        for n in dir(proto):
            if n.startswith("_") or not callable(getattr(proto, n)):
                continue
            low = n.lower()
            if low == key or (key in low and not low.startswith("get")):
                return getattr(proto, n)
    return None


def _color_payload(f, rgb, brightness):
    r, g, b = rgb or (255, 255, 255)
    tries = [
        lambda: f(r, g, b),
        lambda: f((r, g, b)),
        lambda: f([r, g, b]),
        lambda: f(r, g, b, brightness if brightness is not None else 100),
        lambda: f(rgb=(r, g, b), brightness=brightness if brightness is not None else 100),
        lambda: f(color=(r, g, b)),
    ]
    for t in tries:
        try:
            v = t()
            if isinstance(v, (bytes, bytearray)):
                return v
        except TypeError:
            continue
    return None


def set_state(name_contains="", addresses=None, on=None, rgb=None,
              brightness=None, effect=None):
    try:
        from assistant.drivers import istrip_proto as proto
    except ImportError:
        raise DriverMissing(
            "нет assistant/drivers/istrip_proto.py — выполните curl-команду "
            "из шапки файла istrip.py")

    payloads = []
    if on is False:
        f = _find(proto, "off")
        if f:
            v = f()
            if isinstance(v, (bytes, bytearray)):
                payloads.append(v)
    else:
        if rgb or brightness is not None:
            f = _find(proto, "color")
            if f:
                v = _color_payload(f, rgb, brightness)
                if v:
                    payloads.append(v)
        if on:
            f = _find(proto, "on")
            if f:
                v = f()
                if isinstance(v, (bytes, bytearray)):
                    payloads.append(v)
    if not payloads:
        raise DriverMissing("istrip_proto: не распознал API: "
                            + ", ".join(n for n in dir(proto) if not n.startswith("_")))

    devs = scan(name_contains)
    addrs = list(addresses) or [d.address for d in devs]
    if not addrs:
        return False, "торшеры не найдены в эфире (включите их)"
    ok = bleak_tools.write_payloads(addrs, payloads)
    if not ok:
        return False, "торшеры: не удалось записать пакеты"
    return True, f"торшеры: применено к {ok} из {len(addrs)}"


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "inspect":
        print(bleak_tools.inspect(name_contains="SSL-", dump=DUMP))
    else:
        for d in scan():
            print(d.address, "|", d.name)