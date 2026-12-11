from __future__ import annotations

import asyncio

from textual.widgets import Static

from src.app import UNSAFE_SUBTITLE, ClusterDetailScreen, DocDBApp, ElasticClusterDetailScreen
from src.ui.dialogs import ConfirmDialog, MessageDialog
from tests.test_cluster_actions import Recorder
from tests.test_cluster_views import _patch_aws


def run_app(test):
    async def runner() -> None:
        app = DocDBApp(session=None)
        async with app.run_test() as pilot:
            await pilot.pause()
            await test(app, pilot)
    asyncio.run(runner())


def footer_labels(app) -> list[str]:
    return [b.binding.description for b in app.screen.active_bindings.values()
            if b.binding.show and b.enabled]


def assert_unsafe_ui(app, on: bool) -> None:
    assert app.unsafe_mode is on
    assert app.has_class("-unsafe") is on
    assert app.sub_title == (UNSAFE_SUBTITLE if on else "")
    labels = footer_labels(app)
    assert ("Unsafe: on" in labels) is on and ("Unsafe: off" in labels) is not on


def test_unsafe_mode_starts_off_and_capital_s_still_asks(monkeypatch):
    _patch_aws(monkeypatch)
    rec = Recorder(monkeypatch, {"alpha": "stopped"})

    async def test(app, pilot):
        assert_unsafe_ui(app, on=False)
        await pilot.press("S")
        await pilot.pause()
        assert isinstance(app.screen, ConfirmDialog)
        assert app.focused.id == "no"
        await pilot.press("enter")
        await pilot.pause()
        assert rec.calls == [("status", "alpha")]

    run_app(test)


def test_u_toggles_indicator_and_header_turns_red(monkeypatch):
    _patch_aws(monkeypatch)

    async def test(app, pilot):
        await pilot.press("u")
        await pilot.pause()
        assert_unsafe_ui(app, on=True)
        header = app.screen.query_one("Header")
        assert header.styles.background.hex.upper() == "#8B0000"
        assert any("Unsafe mode on" in n.message and n.severity == "warning"
                   for n in app._notifications)
        await pilot.press("u")
        await pilot.pause()
        assert_unsafe_ui(app, on=False)
        assert app.screen.query_one("Header").styles.background.hex.upper() != "#8B0000"

    run_app(test)


def test_capital_s_in_unsafe_mode_skips_only_the_question(monkeypatch):
    _patch_aws(monkeypatch)
    rec = Recorder(monkeypatch, {"alpha": "stopped", "Zeta": "available"})

    async def test(app, pilot):
        await pilot.press("u", "S")
        await pilot.pause()
        assert not isinstance(app.screen, (ConfirmDialog, MessageDialog))
        assert rec.calls == [("status", "alpha"), ("start", "alpha")]  # live status first
        assert any(n.message == "Starting cluster alpha (unsafe mode, no confirmation)"
                   and n.severity == "warning" for n in app._notifications)

        # lowercase "s" still asks, even in unsafe mode
        await pilot.press("down", "down", "s")
        await pilot.pause()
        assert isinstance(app.screen, ConfirmDialog)
        await pilot.press("enter")  # No
        await pilot.pause()
        assert ("stop", "Zeta") not in rec.calls

    run_app(test)


def test_capital_s_in_unsafe_mode_still_explains_blocked_status(monkeypatch):
    _patch_aws(monkeypatch)
    rec = Recorder(monkeypatch, {"alpha": "modifying"})

    async def test(app, pilot):
        await pilot.press("u", "S")
        await pilot.pause()
        assert isinstance(app.screen, MessageDialog)
        assert "'modifying'" in str(app.screen.query_one(".dialog-message", Static).content)
        assert rec.calls == [("status", "alpha")]

    run_app(test)


def test_unsafe_mode_is_app_wide_and_works_on_detail_screens(monkeypatch):
    _patch_aws(monkeypatch)
    rec = Recorder(monkeypatch, {"alpha": "available", "beta-elastic": "stopped"})

    async def test(app, pilot):
        await pilot.press("enter")  # alpha detail
        await pilot.pause()
        assert isinstance(app.screen, ClusterDetailScreen)
        await pilot.press("S")  # unsafe mode off: asks
        await pilot.pause()
        assert isinstance(app.screen, ConfirmDialog)
        await pilot.press("enter")
        await pilot.pause()

        await pilot.press("u")  # turned on from a detail screen...
        await pilot.pause()
        assert_unsafe_ui(app, on=True)
        await pilot.press("S")
        await pilot.pause()
        assert ("stop", "alpha") in rec.calls

        await pilot.press("escape", "down", "enter")  # ...and still on elsewhere
        await pilot.pause()
        assert isinstance(app.screen, ElasticClusterDetailScreen)
        assert_unsafe_ui(app, on=True)
        await pilot.press("S")
        await pilot.pause()
        assert not isinstance(app.screen, ConfirmDialog)
        assert ("start", "beta-elastic") in rec.calls

    run_app(test)


def test_each_launch_starts_safe(monkeypatch):
    _patch_aws(monkeypatch)

    async def turn_on(app, pilot):
        await pilot.press("u")
        await pilot.pause()
        assert app.unsafe_mode

    async def check_off(app, pilot):
        assert_unsafe_ui(app, on=False)

    run_app(turn_on)
    run_app(check_off)
