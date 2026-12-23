import asyncio
import json
import pathlib


def scan(timeout=6.0, name_contains=""):
    from bleak import BleakScanner

    async def _s():
        return await BleakScanner.discover(timeout=timeout)

    devs = asyncio.run(_s())
    want = (name_contains or "").lower()
    if want:
        hit = [d for d in devs if want in (d.name or "").lower()]
        if hit:
            return hit
    return devs


def inspect(name_contains="", address=None, dump: pathlib.Path = None):
    from bleak import BleakClient
    devs = scan(name_contains=name_contains)
    target = address or (devs[0].address if devs else None)
    if not target:
        return {"error": "устройство не найдено в эфире (включите его)"}

    async def _i():
        out = {"address": target,
               "name": (devs[0].name if devs else None),
               "services": []}
        async with BleakClient(target, timeout=15) as c:
            for s in c.services:
                out["services"].append({
                    "uuid": s.uuid,
                    "chars": [{"uuid": ch.uuid, "props": sorted(ch.properties)}
                              for ch in s.characteristics],
                })
        return out

    data = asyncio.run(_i())
    if dump:
        dump.write_text(json.dumps(data, indent=1, ensure_ascii=False),
                          encoding="utf-8")
    return data


def write_payloads(addresses, payloads, timeout=15):
    """Шлёт пакеты в первую writable-характеристику каждого адреса."""
    from bleak import BleakClient

    async def _w(addr):
        async with BleakClient(addr, timeout=timeout) as c:
            char = None
            for s in c.services:
                for ch in s.characteristics:
                    if "write" in ch.properties:
                        char = ch
                        break
                if char:
                    break
            if char is None:
                for s in c.services:
                    for ch in s.characteristics:
                        if "write-without-response" in ch.properties:
                            char = ch
                            break
                    if char:
                        break
            if not char:
                return False
            for p in payloads:
                try:
                    await c.write_gatt_char(char.uuid, p, response=False)
                except Exception:
                    await c.write_gatt_char(char.uuid, p, response=True)
            return True

    ok = 0
    for a in addresses:
        try:
            if asyncio.run(_w(a)):
                ok += 1
        except Exception:
            pass
    return ok