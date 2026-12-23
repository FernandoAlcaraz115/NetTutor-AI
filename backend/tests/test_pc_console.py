"""La consola de PC usa el mismo simulador de ping."""

from app.engine.cisco_ios_emulator import CommandExecutionRequest
from app.engine.pc_cmd_emulator import PCCmdEmulator
from test_network_simulator import ping, two_routers


def cmd(t, device_id, command):
    device = next(d for d in t.devices if d.id == device_id)
    return PCCmdEmulator.execute(t, device, CommandExecutionRequest(device_id=device_id, command=command)).output


def test_ping_and_tracert_match_the_simulator():
    t = two_routers()
    assert "0% loss" in cmd(t, "A", "ping 10.0.2.10") and "Reply from 10.0.2.10" in cmd(t, "A", "ping B")
    assert "Trace complete." in cmd(t, "A", "tracert B")

    broken = two_routers(r2_routes=[])
    assert "100% loss" in cmd(broken, "A", "ping B")
    assert "la respuesta no regresa" in cmd(broken, "A", "ping B")
    assert "Trace interrupted (L3)" in cmd(broken, "A", "tracert B")


def test_ping_targets_the_exact_address():
    t = two_routers()
    assert "Reply from 10.0.9.2" in cmd(t, "A", "ping 10.0.9.2") # segunda IP de R2
    assert "Reply from 10.0.2.1" in cmd(t, "A", "ping 10.0.2.1")


def test_ping_to_itself():
    result = ping(two_routers(), "A", "A")
    assert result.success and result.path_links == [] and len(result.hops) == 1


def test_static_ip_from_console_is_used():
    t = two_routers()
    cmd(t, "A", "ipconfig 10.0.1.20 255.255.255.0 10.0.1.254")
    assert "Ningún equipo" in cmd(t, "A", "ping B")
    cmd(t, "A", "ipconfig 10.0.1.20 255.255.255.0 10.0.1.1")
    assert "Reply from 10.0.2.10" in cmd(t, "A", "ping B")
