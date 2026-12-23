"""Лента duoCo Strip / ELK-BLEDOM.

Сегодня работает: scan/inspect:
    python -m assistant.drivers.duoco            # список устройств в эфире
    python -m assistant.drivers.duoco inspect    # дамп услуг/характеристик

Чтобы set_state() заработал:  pip install pybledom
Драйвер сам подберёт API библиотеки. Если подбор не совпадёт с вашим
контроллером — пришлите duoco_dump.json и имя из скана, допишу прямой протокол.
"""
import inspect as _insp
import pathlib

from assistant.light.drivers import bleak_tools
from assistant.light.lights import DriverMissing

DUMP = pathlib.Path(__file__).with_name("duoco_dump.json")


def scan(name_contains=""):
    return bleak_tools.scan(name_contains=name_contains or "ELK-BLEDOM")


def _find_class(mod):
    for n in dir(mod):
        obj = getattr(mod, n)
        if _insp.isclass(obj) and any(
                k in n.lower() for k in ("bledom", "strip", "light", "device")):
            return obj
    return None


async def _call(dev, names, *a, **k):
    for n in names:
        f = getattr(dev, n, None)
        if callable(f):
            r = f(*a, **k)
            if _insp.iscoroutine(r):
                await r
            return n
    return None


def set_state(name_contains="", addresses=None, on=None, rgb=None,
              brightness=None, effect=None):
    try:
        import pybledom
    except ImportError:
        raise DriverMissing(
            "pip install pybledom  (или пришлите duoco_dump.json — "
            "напишу прямой пакетный протокол)")

    devs = scan(name_contains)
    addr = (addresses or [None])[0] or (devs[0].address if devs else None)
    if not addr:
        return False, "лента не найдена в эфире (включите её)"

    cls = _find_class(pybledom)
    if cls is None:
        raise DriverMissing("pybledom: не найден класс: " + ", ".join(dir(pybledom)))

    import asyncio

    async def _run():
        dev, err = None, []
        for ctor in (lambda: cls(addr), lambda: cls(mac=addr),
                     lambda: cls(address=addr)):
            try:
                dev = ctor()
                break
            except Exception as e:
                err.append(str(e))
        if dev is None:
            raise DriverMissing("pybledom ctor: " + "; ".join(err))
        await _call(dev, ["connect", "async_connect"])
        if on is False:
            await _call(dev, ["turn_off", "power_off", "off", "set_off"])
            return
        if rgb:
            r, g, b = rgb
            if brightness is not None:
                k = max(0, min(100, int(brightness))) / 100.0
                r, g, b = int(r * k), int(g * k), int(b * k)
            got = await _call(dev, ["set_color", "set_rgb"], r, g, b) \
                or await _call(dev, ["set_color", "set_rgb"], (r, g, b)) \
                or await _call(dev, ["set_color", "set_rgb"], [r, g, b])
            if not got:
                raise DriverMissing("pybledom: нет метода цвета: "
                                    + ", ".join(dir(dev)))
        elif brightness is not None:
            await _call(dev, ["set_brightness", "brightness"], int(brightness))
        if on:
            await _call(dev, ["turn_on", "power_on", "on", "set_on"])

    asyncio.run(_run())
    return True, "лента: применено"


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "inspect":
        print(bleak_tools.inspect(name_contains="ELK-BLEDOM", dump=DUMP))
    else:
        for d in scan():
            print(d.address, "|", d.name)