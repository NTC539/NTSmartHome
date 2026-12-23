
import json
import pathlib
import threading


class DriverMissing(RuntimeError):
    """Драйвер BLE-устройства не установлен или не дописан."""


class LightBackend:
    name = "base"

    def available(self) -> bool:
        return False

    def set_state(self, on=None, rgb=None, brightness=None,
                  effect=None, filter=None, address=None):
        raise NotImplementedError


# --------------------------------------------------------------------- OpenRGB
class OpenRGBBackend(LightBackend):
    name = "openrgb"

    def __init__(self, cfg, base=None):
        self.cfg = cfg or {}
        self.base = base
        self.presets_path = (base or pathlib.Path.cwd()) / self.cfg.get(
            "presets_file", "light_presets.json")

    def _connect(self):
        if self._client:
            return self._client
        from openrgb import OpenRGBClient
        try:
            self._client = OpenRGBClient(self.cfg.get("host", "localhost"),
                                         int(self.cfg.get("port", 6742)))
        except TypeError:
            self._client = OpenRGBClient()
        return self._client

    def available(self):
        try:
            self._connect()
            return True
        except Exception:
            return False

    def _devices(self, filt):
        client = self._connect()
        try:
            client.update_devices()
        except Exception:
            pass
        devs = list(client.devices)
        if filt:
            devs = [d for d in devs
                    if any(f.lower() in (d.name or "").lower() for f in filt)]
        return devs

    @staticmethod
    def _set_mode(dev, name):
        try:
            dev.set_mode(name)
            return
        except Exception:
            pass
        for i, m in enumerate(getattr(dev, "modes", []) or []):
            if (getattr(m, "name", "") or "").lower() == name.lower():
                dev.set_mode(i)
                return
        raise RuntimeError(f"режим '{name}' не найден на {dev.name}")

    def set_state(self, on=None, rgb=None, brightness=None,
                  effect=None, filter=None, address=None):
        from openrgb.utils import RGBColor
        with self._lock:
            try:
                devs = self._devices(filter or self.cfg.get("devices"))
            except Exception as e:
                return False, f"OpenRGB: сервер недоступен ({e})"
            if not devs:
                return False, "OpenRGB: устройства не найдены"
            done = 0
            for d in devs:
                try:
                    if effect:
                        self._set_mode(d, effect)
                    elif on is False:
                        self._set_mode(d, "Static")
                        d.set_color(RGBColor(0, 0, 0))
                    elif rgb:
                        self._set_mode(d, "Static")
                        r, g, b = rgb
                        if brightness is not None:
                            k = max(0, min(100, int(brightness))) / 100.0
                            r, g, b = int(r * k), int(g * k), int(b * k)
                        d.set_color(RGBColor(r, g, b))
                    done += 1
                except Exception as e:
                    return False, f"OpenRGB {d.name}: {e}"
            return True, f"применено к {done} устр."


# --------------------------------------------------------------------- BLE-слоты
class _BleSlotBackend(LightBackend):
    module = None

    def __init__(self, cfg):
        self.cfg = cfg
        self._drv = None

    def _driver(self):
        if self._drv:
            return self._drv
        import importlib
        try:
            mod = importlib.import_module(f"assistant.light.drivers.{self.module}")
        except ImportError:
            raise DriverMissing(
                f"модуль assistant.light.drivers.{self.module} не найден")
        if not callable(getattr(mod, "set_state", None)):
            raise DriverMissing(
                f"assistant/light/drivers/{self.module}.py — заглушка")
        self._drv = mod
        return mod

    def available(self):
        try:
            self._driver()
            return True
        except DriverMissing:
            return False

    def set_state(self, on=None, rgb=None, brightness=None,
                  effect=None, filter=None, address=None):
        drv = self._driver()
        addresses = [address] if address else (self.cfg.get("addresses") or None)
        return drv.set_state(
            name_contains=self.cfg.get("name_contains", ""),
            addresses=addresses,
            on=on, rgb=rgb, brightness=brightness, effect=effect)


class BleDuoCoBackend(_BleSlotBackend):
    name = "ble_duoco"
    module = "duoco"


class BleIstripBackend(_BleSlotBackend):
    name = "ble_istrip"
    module = "istrip"


# --------------------------------------------------------------------- менеджер
class LightManager:
    def __init__(self, cfg, base=None):
        self.cfg = cfg or {}
        self.base = base
        self.presets_path = (base or pathlib.Path.cwd()) / self.cfg.get(
            "presets_file", "light_presets.json")
        self.backends = {}
        spec = self.cfg.get("backends", {})
        if spec.get("openrgb", {}).get("enabled"):
            self.backends["openrgb"] = OpenRGBBackend(spec["openrgb"])
        if spec.get("ble_duoco", {}).get("enabled"):
            self.backends["ble_duoco"] = BleDuoCoBackend(spec["ble_duoco"])
        if spec.get("ble_istrip", {}).get("enabled"):
            self.backends["ble_istrip"] = BleIstripBackend(spec["ble_istrip"])
        self._last = {}
        self._aliases = {self._norm(k): v
                         for k, v in self.cfg.get("aliases", {}).items()}
        self.presets = self._load_presets()


    # --- справочники ---
    @staticmethod
    def _norm(s):
        return (s or "").strip().lower().replace("ё", "е")

    def _load_presets(self):
        p = dict(self.cfg.get("presets", {}))
        if self.presets_path.exists():
            try:
                p.update(json.loads(self.presets_path.read_text(encoding="utf-8-sig")))
            except Exception:
                pass
        return {self._norm(k): v for k, v in p.items()}

    def resolve_color(self, raw):
        if not raw:
            return None
        key = self._norm(raw)
        colors = self.cfg.get("colors", {})
        if key in colors:
            return colors[key]
        for name, rgb in colors.items():
            n = self._norm(name)
            if key.startswith(n[:-2]) or n.startswith(key[:-2]):
                return rgb
        return None

    def devices_of(self, target):
        t = self._norm(target)
        t = self._aliases.get(t, t)
        devices = self.cfg.get("devices", {})
        if t in devices:
            return [t]
        g = self.cfg.get("groups", {}).get(t)
        if g == "*":
            return list(devices)
        if isinstance(g, list):
            return [d for d in g if d in devices]
        return []

    # --- основное действие ---
    def set(self, target, on=None, color=None, rgb=None,
            brightness=None, effect=None, effect_given=False):
        names = self.devices_of(target)
        if not names:
            return f"Не знаю устройство/группу '{target}'"
        if color:
            rgb = self.resolve_color(color) or rgb

        msgs, ok_all = [], True
        for dn in names:
            spec = self.cfg["devices"][dn]
            be = self.backends.get(spec.get("backend"))
            if be is None:
                msgs.append(f"{dn}: бэкенд выключен")
                ok_all = False
                continue

            last = self._last.setdefault(
                dn, {"on": True, "rgb": [255, 255, 255],
                     "brightness": None, "effect": None})
            if rgb:
                last["rgb"] = list(rgb)
                last["effect"] = None          # цвет сбрасывает эффект
            if brightness is not None:
                last["brightness"] = int(brightness)
            if effect_given:
                last["effect"] = effect
            if on is not None:
                last["on"] = bool(on)

            send_rgb = last["rgb"] if last["on"] else None
            try:
                ok, msg = be.set_state(
                    on=None if last["on"] else False,
                    rgb=send_rgb,
                    brightness=last["brightness"],
                    effect=last["effect"],
                    filter=spec.get("filter"),
                    address=spec.get("address") or None)
            except DriverMissing as e:
                ok, msg = False, str(e)
            except Exception as e:
                ok, msg = False, f"{e}"
            ok_all = ok_all and ok
            msgs.append(f"{dn}: {msg}")
        return "; ".join(msgs)

    # --- пресеты ---
    def preset(self, name):
        p = self.presets.get(self._norm(name))
        if not p:
            avail = ", ".join(self.presets) or "пусто"
            return f"Пресет '{name}' не найден. Есть: {avail}"
        out = []
        for target, params in p.items():
            params = params or {}
            out.append(self.set(
                target,
                on=params.get("on"),
                color=params.get("color"),
                rgb=params.get("rgb"),
                brightness=params.get("brightness"),
                effect=params.get("effect"),
                effect_given="effect" in params))
        return f"Пресет '{name}': " + "; ".join(out)

    def presets_list(self):
        return "Пресеты: " + (", ".join(self.presets) or "пусто")

    def devices_list(self):
        lines = []
        for dn, spec in self.cfg.get("devices", {}).items():
            last = self._last.get(dn)
            st = f"on={last['on']}, rgb={last['rgb']}, br={last['brightness']}, fx={last['effect']}" \
                 if last else "состояние неизвестно"
            lines.append(f"{dn} [{spec.get('backend')}] — {st}")
        return "Устройства:\n" + "\n".join(lines)

    def discover(self):
        from assistant.light.drivers import bleak_tools
        lines = []
        for bn, be in self.backends.items():
            if not bn.startswith("ble"):
                continue
            nc = self.cfg.get("backends", {}).get(bn, {}).get("name_contains", "")
            try:
                for d in bleak_tools.scan(name_contains=nc):
                    lines.append(f"{bn}: {d.name} | {d.address}")
            except Exception as e:
                lines.append(f"{bn}: ошибка {e}")
        return "\n".join(lines) or "BLE-устройств не найдено"

    def status(self):
        lines = [f"{n}: {'доступен' if b.available() else 'НЕДОСТУПЕН'}"
                 for n, b in self.backends.items()]
        return "Бэкенды — " + ", ".join(lines)

    def reload_presets(self):
        """Перечитать presets.json без пересоздания менеджера (веб-редактор)."""
        self.presets = self._load_presets()


def register_light_actions(registry, manager: LightManager):
    def _b(v, default=None):
        if v is None:
            return default
        return str(v).strip().lower() in ("1", "true", "да", "on", "yes")

    def _i(v):
        try:
            return int(str(v).strip())
        except (TypeError, ValueError):
            return None

    def set(target="все", color=None, brightness=None, on=None, effect=None):
        return manager.set(target, on=_b(on), color=color,
                           brightness=_i(brightness), effect=effect,
                           effect_given=effect is not None)

    def on(target="все"):
        return manager.set(target, on=True)

    def off(target="все"):
        return manager.set(target, on=False)

    registry.register("lights.set", set, schema={
        "target": {"type": "str", "default": "все"},
        "color":  {"type": "str"},
        "brightness": {"type": "int"},
        "on":     {"type": "bool"},
        "effect": {"type": "str"},
    })
    registry.register("lights.on",  on,  schema={"target": {"type": "str", "default": "все"}})
    registry.register("lights.off", off, schema={"target": {"type": "str", "default": "все"}})
    registry.register("lights.preset", manager.preset,
                      schema={"name": {"type": "str", "default": ""}})
    registry.register("lights.presets_list", manager.presets_list)
    registry.register("lights.devices_list", manager.devices_list)
    registry.register("lights.discover", manager.discover)
    registry.register("lights.status", manager.status)