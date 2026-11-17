"""Detection helpers for the external LunaTranslator process.

These tests never start Luna, never open a socket and never look at the real
process table: the Win32/proc scan and the TCP connect are monkeypatched. The
point is to keep the GUI's advice truthful when Luna and its websocket server
fail independently.
"""

from __future__ import annotations

import pytest

from novatts import luna_probe


def test_parse_endpoint_from_websocket_url():
    host, port = luna_probe.parse_ws_endpoint("ws://127.0.0.1:2333/api/ws/text/origin")
    assert (host, port) == ("127.0.0.1", 2333)


def test_parse_endpoint_accepts_host_port_without_scheme():
    assert luna_probe.parse_ws_endpoint("192.168.1.5:4000/api") == ("192.168.1.5", 4000)


def test_parse_endpoint_defaults_to_loopback_and_2333():
    assert luna_probe.parse_ws_endpoint("") == ("127.0.0.1", 2333)
    assert luna_probe.parse_ws_endpoint("   ") == ("127.0.0.1", 2333)
    assert luna_probe.parse_ws_endpoint("ws://localhost") == ("localhost", 2333)


def test_parse_endpoint_rejects_an_impossible_port():
    assert luna_probe.parse_ws_endpoint("ws://127.0.0.1:99999/") == ("127.0.0.1", 2333)


@pytest.mark.parametrize("name", ["LunaTranslator.exe", "lunahost.exe", "LunaHostCLI64.exe"])
def test_luna_executables_are_recognised(name: str):
    assert luna_probe.is_luna_process(name)


@pytest.mark.parametrize("name", ["notepad.exe", "LunarClient.exe", "", "lunatranslator"])
def test_other_processes_are_not_luna(name: str):
    assert not luna_probe.is_luna_process(name)


def test_find_luna_processes_filters_and_sorts(monkeypatch):
    monkeypatch.setattr(
        luna_probe,
        "list_processes",
        lambda: ["notepad.exe", "LunaTranslator.exe", "LunaHost.exe", "LunaTranslator.exe"],
    )
    assert luna_probe.find_luna_processes() == ["LunaHost.exe", "LunaTranslator.exe"]


def test_probe_reports_process_and_server_separately(monkeypatch):
    monkeypatch.setattr(luna_probe, "list_processes", lambda: ["LunaTranslator.exe"])
    monkeypatch.setattr(
        luna_probe, "port_open", lambda host, port, timeout=0.4: (host, port) == ("127.0.0.1", 2333)
    )

    probe = luna_probe.probe_luna("ws://127.0.0.1:2333/api/ws/text/origin")

    assert probe["process_running"] is True
    assert probe["server_up"] is True
    assert probe["processes"] == ["LunaTranslator.exe"]
    assert (probe["host"], probe["port"]) == ("127.0.0.1", 2333)


def test_probe_without_luna_reports_nothing_running(monkeypatch):
    monkeypatch.setattr(luna_probe, "list_processes", lambda: ["notepad.exe"])
    monkeypatch.setattr(luna_probe, "port_open", lambda host, port, timeout=0.4: False)

    probe = luna_probe.probe_luna("")

    assert probe["process_running"] is False
    assert probe["server_up"] is False
    assert probe["processes"] == []
    assert probe["url"] == luna_probe.DEFAULT_WS_URL


@pytest.mark.parametrize(
    ("mode", "adapter_running", "connected", "server_up", "process_running", "expected"),
    [
        ("clipboard", True, False, True, True, "Clipboard only"),
        ("both", True, True, True, True, "Luna connected"),
        ("both", False, False, True, True, "adapter is stopped"),
        ("both", True, False, False, True, "nothing answers on"),
        ("both", True, False, True, False, "Another program may own that port"),
        ("luna", True, False, False, False, "LunaTranslator is not running"),
    ],
)
def test_advice_names_the_next_action(
    mode: str,
    adapter_running: bool,
    connected: bool,
    server_up: bool,
    process_running: bool,
    expected: str,
):
    hint = luna_probe.describe_state(
        mode=mode,
        adapter_running=adapter_running,
        connected=connected,
        server_up=server_up,
        process_running=process_running,
        host="127.0.0.1",
        port=2333,
    )
    assert expected in hint
