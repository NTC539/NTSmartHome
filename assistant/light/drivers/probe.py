import asyncio
from bleak import BleakClient, BleakScanner

NAME = "ELK-BLED"          # лучше искать по "ELK-BLEDOB", но подстрока тоже сработает
UUID_FFF3 = "0000fff3-0000-1000-8000-00805f9b34fb"  # характеристика для записи

async def main():
    devs = await BleakScanner.discover(timeout=6)
    t = next((d for d in devs if NAME.lower() in (d.name or "").lower()), None)
    if not t:
        print("Устройство не найдено"); return

    async with BleakClient(t.address, timeout=15) as c:
        # Уведомления (FFF4) для управления не обязательны, но можно оставить
        # await c.start_notify("0000fff4-...", lambda s, d: print("<<", d.hex()))
        # await asyncio.sleep(0.3)

        async def send(frame_hex: str):
            frame = bytes.fromhex(frame_hex)
            # Все команды ELK-BLEDOB пишутся БЕЗ ответа (response=False)
            await c.write_gatt_char(UUID_FFF3, frame, response=False)
            await asyncio.sleep(0.05)   # небольшая пауза между кадрами

        print("Включаем…")
        await send("7E0404F00001FF00EF")   # ON
        await asyncio.sleep(1)

        print("Зелёный…")
        await send("7E07050300FF0010EF")   # R=00, G=FF, B=00

        await asyncio.sleep(2)

        print("Красный…")
        await send("7E070503FF000010EF")   # R=FF, G=00, B=00

        await asyncio.sleep(2)

        print("Выключаем…")
        await send("7E0404000000FF00EF")   # OFF

asyncio.run(main())