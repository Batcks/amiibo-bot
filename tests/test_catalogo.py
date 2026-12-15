import asyncio
import copy
import io
import json
import sys
import tempfile
import types
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

ROOT_DIR = Path(__file__).resolve().parent.parent
FIXTURE_PATH = Path(__file__).resolve().parent / "fixture_resolve_path.json"

if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))


def _instalar_stubs_si_faltan():
    """Permite ejecutar los tests de parseo en local aunque no estén
    instaladas discord.py, aiohttp o Flask (por ejemplo en Windows fuera de Render)."""
    try:
        import discord  # noqa: F401
    except ModuleNotFoundError:
        discord_mod = types.ModuleType("discord")
        discord_mod.Interaction = object

        class _Intents:
            @staticmethod
            def default():
                return _Intents()

        class _Color:
            @staticmethod
            def blue():
                return 0x3498DB

            @staticmethod
            def green():
                return 0x2ECC71

            @staticmethod
            def gold():
                return 0xF1C40F

        class _Embed:
            def __init__(self, title="", description="", color=None):
                self.title = title
                self.description = description
                self.color = color

        discord_mod.Intents = _Intents
        discord_mod.Color = _Color
        discord_mod.Embed = _Embed

        app_commands_mod = types.ModuleType("discord.app_commands")
        app_commands_mod.AppCommandError = Exception

        class _CommandOnCooldown(Exception):
            retry_after = 0

        app_commands_mod.CommandOnCooldown = _CommandOnCooldown
        app_commands_mod.checks = types.SimpleNamespace(
            cooldown=lambda *a, **kw: (lambda fn: fn)
        )

        class _Tree:
            def command(self, *args, **kwargs):
                def _decorador(fn):
                    fn.error = lambda err_fn: err_fn
                    return fn
                return _decorador

        class _Bot:
            def __init__(self, *args, **kwargs):
                self.tree = _Tree()

            def event(self, fn):
                return fn

        class _LoopWrapper:
            def __init__(self, fn):
                self.fn = fn

            def before_loop(self, before_fn):
                return before_fn

            def is_running(self):
                return False

            def start(self):
                pass

        ext_mod = types.ModuleType("discord.ext")
        commands_mod = types.ModuleType("discord.ext.commands")
        commands_mod.Bot = _Bot
        tasks_mod = types.ModuleType("discord.ext.tasks")
        tasks_mod.loop = lambda *a, **kw: (lambda fn: _LoopWrapper(fn))

        discord_mod.app_commands = app_commands_mod
        ext_mod.commands = commands_mod
        ext_mod.tasks = tasks_mod

        sys.modules["discord"] = discord_mod
        sys.modules["discord.app_commands"] = app_commands_mod
        sys.modules["discord.ext"] = ext_mod
        sys.modules["discord.ext.commands"] = commands_mod
        sys.modules["discord.ext.tasks"] = tasks_mod

    try:
        import aiohttp  # noqa: F401
    except ModuleNotFoundError:
        aiohttp_mod = types.ModuleType("aiohttp")

        class _ClientError(Exception):
            pass

        class _ClientTimeout:
            def __init__(self, total=None):
                self.total = total

        class _ClientSession:
            closed = False

            def __init__(self, *args, **kwargs):
                pass

            async def close(self):
                self.closed = True

        aiohttp_mod.ClientError = _ClientError
        aiohttp_mod.ClientTimeout = _ClientTimeout
        aiohttp_mod.ClientSession = _ClientSession
        sys.modules["aiohttp"] = aiohttp_mod

    try:
        import flask  # noqa: F401
    except ModuleNotFoundError:
        flask_mod = types.ModuleType("flask")

        class _Flask:
            def __init__(self, *args, **kwargs):
                pass

            def route(self, *args, **kwargs):
                return lambda fn: fn

        flask_mod.Flask = _Flask
        sys.modules["flask"] = flask_mod


_instalar_stubs_si_faltan()
import main  # noqa: E402


class _FakeResponse:
    def __init__(self, status, payload):
        self.status = status
        self._payload = payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def json(self, content_type=None):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


class _FakeSession:
    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = []
        self.closed = False

    def get(self, url, headers=None, params=None):
        self.calls.append({"url": url, "headers": headers, "params": dict(params or {})})
        return self._responses.pop(0)

    async def close(self):
        self.closed = True


class TestCatalogoGame(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))

    def setUp(self):
        main._sesion_http = None

    def test_normalizar_pagina_api_fixture_real(self):
        productos, total = main.normalizar_pagina_api(self.fixture)
        self.assertEqual(total, 41)
        self.assertEqual(len(productos), 41)

        reacondicionados = [p for p in productos if p["reacondicionado"]]
        self.assertEqual(len(reacondicionados), 2)
        for p in productos:
            self.assertTrue(p["nombre"])
            self.assertTrue(p["link"].startswith("https://www.game.es/"))
            self.assertFalse(p["link"].startswith("https://www.game.es//"))
            self.assertGreater(p["precio"], 0)

    def test_normalizar_filtra_no_disponibles_y_precios_invalidos(self):
        copia = copy.deepcopy(self.fixture)
        copia["data"]["items"] = [
            {
                "sku": "1",
                "title": "Figura amiibo Smash Wolf",
                "url": "/figura-amiibo-smash-wolf/156699",
                "price": None,
                "availability": "available",
                "tags": {},
            },
            {
                "sku": "2",
                "title": "Figura amiibo Agotado Fake",
                "url": "/agotado/2",
                "price": 5.0,
                "availability": "unavailable",
                "tags": {},
            },
            {
                "sku": "3",
                "title": "Figura amiibo Refurbished Tag",
                "url": "/ref/3",
                "price": 0,
                "availability": "available",
                "tags": {"refurbished": True},
            },
        ]
        productos, total = main.normalizar_pagina_api(copia)
        self.assertEqual(total, 41)
        self.assertEqual(len(productos), 2)
        self.assertEqual(productos[0]["precio"], main.PRECIO_POR_DEFECTO)
        self.assertEqual(productos[1]["precio"], main.PRECIO_POR_DEFECTO)
        self.assertTrue(productos[1]["reacondicionado"])

    def test_normalizar_rechaza_estructura_invalida(self):
        with self.assertRaises(ValueError):
            main.normalizar_pagina_api({"success": False, "message": "Error"})
        with self.assertRaises(ValueError):
            main.normalizar_pagina_api({"data": {}})
        with self.assertRaises(ValueError):
            main.normalizar_pagina_api("no es json dict")

    def test_procesar_catalogo_clasificacion_y_formato_discord(self):
        productos, _ = main.normalizar_pagina_api(self.fixture)
        with patch.object(main, "ARCHIVO_COLECCION", str(ROOT_DIR / "mi_coleccion.json")):
            resultado = main.procesar_catalogo(productos)

        self.assertEqual(set(resultado.keys()), {"resumen", "categorias", "catalogo_actual"})
        cats = resultado["categorias"]

        self.assertEqual(len(cats["smash"]["normal"]), 18)
        self.assertEqual(len(cats["smash"]["reacondicionado"]), 0)
        self.assertEqual(len(cats["mario"]["normal"]), 8)
        self.assertEqual(len(cats["mario"]["reacondicionado"]), 2)
        self.assertEqual(len(cats["otros"]["normal"]), 13)
        self.assertEqual(len(cats["otros"]["reacondicionado"]), 0)

        # Solo productos no reacondicionados entran en catalogo_actual (18 + 8 + 13 = 39)
        self.assertEqual(len(resultado["catalogo_actual"]), 39)

        self.assertIn("📊 Smash: 18 (♻️ 0) | ✅ 14 | ❌ 4", resultado["resumen"])
        self.assertIn("📊 Super Mario: 8 (♻️ 2)", resultado["resumen"])
        self.assertIn("📊 Otros: 13 (♻️ 0)", resultado["resumen"])

        # Smash en colección -> tachado sin enlace
        self.assertIn("**~~Figura amiibo Smash Wolf~~** — 12,99€", cats["smash"]["normal"])
        # Smash fuera de colección y < 14,99€ -> 🚨 + enlace
        self.assertIn(
            "Figura amiibo Smash Lucina — 9,99€ 🚨 ([Ver web](https://www.game.es/figura-amiibo-smash-lucina/112533))",
            cats["smash"]["normal"],
        )
        # Smash fuera de colección y >= 14,99€ -> enlace sin 🚨
        self.assertIn(
            "Figura amiibo Smash Dark Pit — 14,99€ ([Ver web](https://www.game.es/figura-amiibo-smash-dark-pit/114149))",
            cats["smash"]["normal"],
        )

    def test_obtener_catalogo_api_una_pagina_sin_tocar_web(self):
        fake_session = _FakeSession([_FakeResponse(200, self.fixture)])

        async def _fake_get_session():
            return fake_session

        buf = io.StringIO()
        with (
            patch.object(main, "ARCHIVO_COLECCION", str(ROOT_DIR / "mi_coleccion.json")),
            patch.object(main, "obtener_sesion_http", side_effect=_fake_get_session),
            redirect_stdout(buf),
        ):
            resultado = asyncio.run(main.obtener_catalogo_api())

        self.assertEqual(len(fake_session.calls), 1)
        params = fake_session.calls[0]["params"]
        self.assertEqual(params["path"], main.RUTA_CATALOGO)
        self.assertEqual(params["page"], 1)
        self.assertEqual(params["STOCKAVAILABILITY"], "Disponible")
        self.assertEqual(len(resultado["catalogo_actual"]), 39)
        self.assertIn("[catalogo] productos disponibles obtenidos: 41", buf.getvalue())

    def test_obtener_catalogo_api_paginacion_y_deduplicacion(self):
        pag1 = copy.deepcopy(self.fixture)
        pag2 = copy.deepcopy(self.fixture)
        pag1["data"]["items"] = self.fixture["data"]["items"][:24]
        pag2["data"]["items"] = self.fixture["data"]["items"][23:]  # solapamiento intencionado para probar dedup
        pag2["data"]["pagination"]["page"] = 2

        fake_session = _FakeSession([_FakeResponse(200, pag1), _FakeResponse(200, pag2)])

        async def _fake_get_session():
            return fake_session

        with (
            patch.object(main, "ARCHIVO_COLECCION", str(ROOT_DIR / "mi_coleccion.json")),
            patch.object(main, "obtener_sesion_http", side_effect=_fake_get_session),
            patch.object(main.asyncio, "sleep", return_value=None),
        ):
            resultado = asyncio.run(main.obtener_catalogo_api())

        self.assertEqual(len(fake_session.calls), 2)
        self.assertEqual(fake_session.calls[0]["params"]["page"], 1)
        self.assertEqual(fake_session.calls[1]["params"]["page"], 2)
        self.assertEqual(len(resultado["catalogo_actual"]), 39)

    def test_obtener_catalogo_api_error_primera_pagina_resetea_sesion_y_falla_seguro(self):
        fake_session = _FakeSession([_FakeResponse(503, {"message": "Blocked"})])
        main._sesion_http = fake_session

        async def _fake_get_session():
            return fake_session

        buf = io.StringIO()
        with (
            patch.object(main, "obtener_sesion_http", side_effect=_fake_get_session),
            redirect_stdout(buf),
        ):
            with self.assertRaises(RuntimeError):
                asyncio.run(main.obtener_catalogo_api())

        self.assertTrue(fake_session.closed)
        self.assertIn("[catalogo] error en página 1: status 503", buf.getvalue())

    def test_obtener_catalogo_api_error_segunda_pagina_devuelve_parcial(self):
        pag1 = copy.deepcopy(self.fixture)
        pag1["data"]["items"] = self.fixture["data"]["items"][:24]
        fake_session = _FakeSession([_FakeResponse(200, pag1), _FakeResponse(500, {"message": "Err"})])
        main._sesion_http = fake_session

        async def _fake_get_session():
            return fake_session

        buf = io.StringIO()
        with (
            patch.object(main, "ARCHIVO_COLECCION", str(ROOT_DIR / "mi_coleccion.json")),
            patch.object(main, "obtener_sesion_http", side_effect=_fake_get_session),
            patch.object(main.asyncio, "sleep", return_value=None),
            redirect_stdout(buf),
        ):
            resultado = asyncio.run(main.obtener_catalogo_api())

        self.assertTrue(fake_session.closed)
        self.assertIn("[catalogo] error en página 2: status 500", buf.getvalue())
        self.assertEqual(len(resultado["catalogo_actual"]), 24)

    def test_detectar_cambios_en_directorio_temporal(self):
        productos, _ = main.normalizar_pagina_api(self.fixture)
        with (
            tempfile.TemporaryDirectory() as tmpdir,
            patch.object(main, "ARCHIVO_COLECCION", str(ROOT_DIR / "mi_coleccion.json")),
            patch.object(main, "ARCHIVO_ULTIMO_CATALOGO", str(Path(tmpdir) / "ultimo.json")),
        ):
            resultado = main.procesar_catalogo(productos)
            nuevos, desaparecidos = main.detectar_cambios(resultado["catalogo_actual"])
            self.assertEqual(len(nuevos), 39)
            self.assertEqual(len(desaparecidos), 0)

            nuevos2, desaparecidos2 = main.detectar_cambios(resultado["catalogo_actual"])
            self.assertEqual(nuevos2, [])
            self.assertEqual(desaparecidos2, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
