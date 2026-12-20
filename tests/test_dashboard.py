"""The "Bills" dashboard strategy: registration and agreement with the Python side."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.octopus_energy_it import dashboard
import custom_components.octopus_energy_it.__init__ as init_mod
from custom_components.octopus_energy_it.bills import LAST_12_MONTHS, YEAR_TO_DATE
from custom_components.octopus_energy_it.const import DOMAIN
from custom_components.octopus_energy_it.statistics import _NAMES, statistic_id

REPO = Path(__file__).parent.parent
SOURCE = dashboard.STRATEGY_FILE.read_text(encoding="utf-8")


def _hass():
    hass = MagicMock()
    hass.async_add_executor_job = AsyncMock(side_effect=lambda func, *args: func(*args))
    hass.http.async_register_static_paths = AsyncMock()
    return hass


class TestRegistration:
    async def test_serves_the_module_and_loads_it_in_the_frontend(self):
        hass = _hass()
        with patch.object(dashboard, "add_extra_js_url") as add_js:
            await dashboard.async_register_dashboard(hass)

        (paths,) = hass.http.async_register_static_paths.await_args.args
        assert len(paths) == 1
        assert paths[0].url_path == (
            "/octopus_energy_it/frontend/octopus-energy-it-bills.js"
        )
        assert Path(paths[0].path) == dashboard.STRATEGY_FILE
        assert dashboard.STRATEGY_FILE.is_file()

        (_, url), _ = add_js.call_args
        assert re.fullmatch(
            r"/octopus_energy_it/frontend/octopus-energy-it-bills\.js\?v=[0-9a-f]{12}",
            url,
        )

    async def test_url_changes_with_the_content(self):
        urls = []
        for content in (b"one", b"two"):
            with (
                patch.object(dashboard, "add_extra_js_url") as add_js,
                patch.object(type(dashboard.STRATEGY_FILE), "read_bytes") as read,
            ):
                read.return_value = content
                await dashboard.async_register_dashboard(_hass())
            urls.append(add_js.call_args.args[1])
        assert urls[0] != urls[1]

    async def test_setup_registers_the_dashboard(self):
        hass = _hass()
        with (
            patch.object(init_mod, "async_register_dashboard") as register,
            patch.object(init_mod, "async_setup_services"),
        ):
            assert await init_mod.async_setup(hass, {}) is True
        register.assert_awaited_once_with(hass)

    def test_frontend_is_a_dependency(self):
        manifest = json.loads(
            (dashboard.STRATEGY_FILE.parent.parent / "manifest.json").read_text()
        )
        assert {"frontend", "http"} <= set(manifest["dependencies"])


class TestAgreement:
    """The module names entities and statistics the Python side creates."""

    def test_domain_and_periods(self):
        assert f'DOMAIN = "{DOMAIN}"' in SOURCE
        assert f'PERIODS = ["{YEAR_TO_DATE}", "{LAST_12_MONTHS}"]' in SOURCE

    def test_translation_keys_exist(self):
        strings = json.loads(
            (dashboard.STRATEGY_FILE.parent.parent / "strings.json").read_text()
        )
        sensors = strings["entity"]["sensor"]
        for commodity in ("electricity", "gas"):
            assert f'key: "{commodity}"' in SOURCE
            for role in (
                "last_bill",
                "amount_to_pay",
                f"cost_{YEAR_TO_DATE}",
                f"cost_{LAST_12_MONTHS}",
            ):
                assert f"{commodity}_{role}" in sensors

    def test_statistics_exist(self):
        for commodity in ("electricity", "gas"):
            for kind in ("billed_cost", "billed_consumption"):
                assert f'"{kind}"' in SOURCE
                assert f"{commodity}_{kind}" in _NAMES
                assert f"{commodity}_{kind}_previous_year" in _NAMES
        assert statistic_id("A-1B2C3D4E", "gas_billed_cost") == (
            "octopus_energy_it:a_1b2c3d4e_gas_billed_cost"
        )

    def test_every_language_has_the_same_texts(self):
        def keys(language):
            block = SOURCE.split(f"  {language}: {{", 1)[1].split("\n  },", 1)[0]
            return set(re.findall(r"^    (\w+):", block, re.MULTILINE))

        assert keys("it") == keys("en") == keys("de")
        assert len(keys("it")) > 40


def test_strategy_javascript_tests():
    node = shutil.which("node")
    if node is None:
        # A machine without node skips them; CI must not, or nothing tests
        # the module.
        assert not os.environ.get("CI"), "node is needed to test the dashboard"
        pytest.skip("node is not installed")
    result = subprocess.run(
        [node, "--test", "tests/js/bills-strategy.test.mjs"],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
