"""Pruebas del simulador de ping. Ejecutar con: python -m pytest backend/tests"""

import pytest

from app.core.config import settings
from app.core.models import Device, Interface, InterfaceStatus, Link, Topology
from app.engine.cisco_ios_emulator import CiscoIOSEmulator, CommandExecutionRequest
from app.engine.network_simulator import NetworkSimulator
from app.parser.cisco_ios_parser import CiscoIOSParser
from app.parser.pkt_parser import PktParser
from app.sample_labs.sample_data import get_sample_intervlan_lab

M24 = "255.255.255.0"


def pc(name, ip, gw=None, mask=M24):
    return Device(id=name, name=name, type="pc", default_gateway=gw,
                  interfaces=[Interface(name="FastEthernet0", ip_address=ip, subnet_mask=mask)])


def access(name, vlan=1):
    return Interface(name=name, switchport_mode="access", access_vlan=vlan)


def trunk(name, **kw):
    return Interface(name=name, switchport_mode="trunk", **kw)


def switch(name, *ifaces, **kw):
    return Device(id=name, name=name, type="switch", interfaces=list(ifaces), **kw)


def router(name, ifaces, routes=(), raw_config=None):
    return Device(
        id=name, name=name, type="router", raw_config=raw_config,
        interfaces=[Interface(name=n, ip_address=ip, subnet_mask=M24) for n, ip in ifaces.items()],
        static_routes=[{"network": n, "mask": m, "next_hop": h} for n, m, h in routes],
    )


def topo(devices, *cables):
    links = []
    for i, (a, b) in enumerate(cables):
        (da, ia), (db, ib) = a.split(":"), b.split(":")
        links.append(Link(id=f"l{i}", source_device=da, source_interface=ia, target_device=db, target_interface=ib))
    return Topology(devices=devices, links=links)


def ping(t, a, b):
    return NetworkSimulator.simulate_ping(t, a, b)


def assert_fails(result, layer, text):
    assert not result.success
    assert result.failure_layer == layer, result.failure_reason
    assert text in result.failure_reason
    assert result.hops[-1].status == "dropped"


# ---------- VLANs ----------

def one_switch(vlan_a, vlan_b):
    return topo([pc("A", "10.0.1.10"), switch("S1", access("Fa0/1", vlan_a), access("Fa0/2", vlan_b)), pc("B", "10.0.1.11")],
                ("A:FastEthernet0", "S1:Fa0/1"), ("S1:Fa0/2", "B:FastEthernet0"))


@pytest.mark.parametrize("vlan", [1, 10])
def test_same_vlan_works(vlan):
    result = ping(one_switch(vlan, vlan), "A", "B")
    assert result.success, result.failure_reason
    assert result.path_links == ["l0", "l1"]


@pytest.mark.parametrize("vlans", [(1, 20), (20, 1), (10, 20)])
def test_different_vlans_are_isolated(vlans):
    assert_fails(ping(one_switch(*vlans), "A", "B"), "L2", "Aislamiento de VLAN")


def two_switches(if1, if2):
    return topo([pc("A", "10.0.1.10"), switch("S1", access("Fa0/1", 10), if1),
                 switch("S2", if2, access("Fa0/1", 10)), pc("B", "10.0.1.11")],
                ("A:FastEthernet0", "S1:Fa0/1"), ("S1:Gi0/1", "S2:Gi0/1"), ("S2:Fa0/1", "B:FastEthernet0"))


@pytest.mark.parametrize("if1,if2", [
    (trunk("Gi0/1"), trunk("Gi0/1")),
    (trunk("Gi0/1", native_vlan=10), trunk("Gi0/1", native_vlan=10)),
    (trunk("Gi0/1"), Interface(name="Gi0/1")), # DTP negocia el troncal
    (access("Gi0/1", 10), access("Gi0/1", 10)),
])
def test_vlan_crosses_between_switches(if1, if2):
    result = ping(two_switches(if1, if2), "A", "B")
    assert result.success, result.failure_reason


@pytest.mark.parametrize("if1,if2,text", [
    (trunk("Gi0/1", trunk_allowed_vlans=[1, 20]), trunk("Gi0/1"), "no permite la VLAN 10"),
    (trunk("Gi0/1"), trunk("Gi0/1", trunk_allowed_vlans=[1, 20]), "no permite la VLAN 10"),
    (trunk("Gi0/1"), access("Gi0/1", 10), "modo acceso"),
    (trunk("Gi0/1", native_vlan=10), trunk("Gi0/1"), "Aislamiento de VLAN"), # VLAN nativa distinta
])
def test_misconfigured_trunk_fails(if1, if2, text):
    assert_fails(ping(two_switches(if1, if2), "A", "B"), "L2", text)


def test_switch_loop_terminates():
    ring = [switch(n, trunk("Gi0/1"), trunk("Gi0/2"), access("Fa0/1")) for n in ("S1", "S2", "S3")]
    t = topo([pc("A", "10.0.1.10"), pc("B", "10.0.1.11"), *ring],
             ("A:FastEthernet0", "S1:Fa0/1"), ("B:FastEthernet0", "S2:Fa0/1"),
             ("S1:Gi0/1", "S2:Gi0/2"), ("S2:Gi0/1", "S3:Gi0/2"), ("S3:Gi0/1", "S1:Gi0/2"))
    assert ping(t, "A", "B").success
    assert_fails(ping(topo([*t.devices, pc("C", "10.0.1.99")]), "A", "C"), "L1", "ningún cable")


# ---------- Enrutamiento ----------

TO_2 = ("10.0.2.0", M24, "10.0.9.2")
TO_1 = ("10.0.1.0", M24, "10.0.9.1")


def two_routers(r1_routes=(TO_2,), r2_routes=(TO_1,), gw="10.0.1.1", **kw):
    return topo([
        pc("A", "10.0.1.10", gw), switch("S1", access("Fa0/1"), access("Fa0/2")),
        router("R1", {"Gi0/0": "10.0.1.1", "Gi0/1": "10.0.9.1"}, r1_routes, **kw),
        router("R2", {"Gi0/0": "10.0.2.1", "Gi0/1": "10.0.9.2"}, r2_routes),
        pc("B", "10.0.2.10", "10.0.2.1"),
    ], ("A:FastEthernet0", "S1:Fa0/1"), ("S1:Fa0/2", "R1:Gi0/0"), ("R1:Gi0/1", "R2:Gi0/1"), ("R2:Gi0/0", "B:FastEthernet0"))


@pytest.mark.parametrize("route", [
    TO_2,
    ("0.0.0.0", "0.0.0.0", "10.0.9.2"),
    ("10.0.2.0", M24, "GigabitEthernet0/1"), # por interfaz de salida
])
def test_static_routes_work_through_access_port(route):
    t = two_routers(r1_routes=[route])
    for a, b in (("A", "B"), ("B", "A"), ("A", "R2"), ("R1", "B")):
        result = ping(t, a, b)
        assert result.success, (a, b, result.failure_reason)


def test_missing_route_fails():
    assert_fails(ping(two_routers(r1_routes=[]), "A", "B"), "L3", "R1 no tiene ninguna ruta")


def test_missing_return_route_fails():
    result = ping(two_routers(r2_routes=[]), "A", "B")
    assert_fails(result, "L3", "la respuesta no regresa")
    assert "R2 no tiene ninguna ruta" in result.failure_reason


def test_longest_prefix_wins():
    routes = [("0.0.0.0", "0.0.0.0", "10.0.9.2"), ("10.0.2.0", M24, "10.0.9.77")]
    assert_fails(ping(two_routers(r1_routes=routes), "A", "B"), "L3", "10.0.9.77")


def test_unreachable_next_hop_is_not_installed():
    assert_fails(ping(two_routers(r1_routes=[("10.0.2.0", M24, "172.16.0.1")]), "A", "B"), "L3", "ninguna ruta")


def test_routing_loop_is_detected():
    t = two_routers(r1_routes=[("10.0.5.0", M24, "10.0.9.2")], r2_routes=[TO_1, ("10.0.5.0", M24, "10.0.9.1")])
    t.devices.append(pc("C", "10.0.5.10", "10.0.5.1"))
    assert_fails(ping(t, "A", "C"), "L3", "Bucle")


def test_dynamic_routing_is_reported_as_inconclusive():
    t = two_routers(r1_routes=[], raw_config="router ospf 1\n network 10.0.0.0 0.0.255.255 area 0")
    assert_fails(ping(t, "A", "B"), "L3", "no concluyente")


@pytest.mark.parametrize("gw,text", [
    (None, "no tiene Default Gateway"),
    ("99.9.9.9", "fuera de su propia subred"),
    ("10.0.1.254", "Ningún equipo"),
])
def test_bad_gateway_fails(gw, text):
    assert_fails(ping(two_routers(gw=gw), "A", "B"), "L3", text)


def test_bad_gateway_on_target_blocks_the_reply():
    t = two_routers()
    t.devices[-1].default_gateway = None
    assert_fails(ping(t, "A", "B"), "L3", "la respuesta no regresa")


@pytest.mark.parametrize("dev,iface", [("S1", "Fa0/2"), ("R1", "Gi0/0"), ("A", "FastEthernet0")])
def test_shutdown_interface_fails(dev, iface):
    t = two_routers()
    device = next(d for d in t.devices if d.id == dev)
    next(i for i in device.interfaces if i.name == iface).status = InterfaceStatus.ADMIN_DOWN
    assert_fails(ping(t, "A", "B"), "L1", "apagada")


def test_multilayer_switch_routes_between_vlans():
    svis = [Interface(name=f"Vlan{v}", ip_address=f"10.0.{v}.1", subnet_mask=M24) for v in (10, 20)]
    sw = switch("S1", access("Fa0/1", 10), access("Fa0/2", 20), *svis, raw_config="hostname S1\nip routing\n")
    t = topo([pc("A", "10.0.10.5", "10.0.10.1"), sw, pc("B", "10.0.20.5", "10.0.20.1")],
             ("A:FastEthernet0", "S1:Fa0/1"), ("S1:Fa0/2", "B:FastEthernet0"))
    assert ping(t, "A", "B").success
    sw.raw_config = ""
    assert_fails(ping(t, "A", "B"), "L3", "no es un equipo que enrute")


# ---------- Laboratorio demo, resuelto desde la terminal como lo haría el alumno ----------

def run_cli(device, *commands):
    mode, iface = "user", None
    for command in ("enable", "conf t", *commands):
        resp = CiscoIOSEmulator.execute(device, CommandExecutionRequest(
            device_id=device.id, command=command, current_mode=mode, current_interface=iface))
        assert not resp.output.startswith("% "), (command, resp.output)
        mode, iface = resp.new_mode, resp.current_interface


def test_demo_lab_fails_then_works_when_solved():
    lab = get_sample_intervlan_lab()
    devices = {d.id: d for d in lab.devices}
    assert_fails(ping(lab, "PC1", "PC2"), "L2", "Aislamiento de VLAN")

    run_cli(devices["S1"], "interface fa0/1", "switchport mode trunk")
    assert_fails(ping(lab, "PC1", "PC2"), "L3", "la respuesta no regresa")

    devices["PC2"].default_gateway = "192.168.20.1"
    result = ping(lab, "PC1", "PC2")
    assert result.success, result.failure_reason
    assert ping(lab, "PC2", "PC1").success

    del devices["R1"].interfaces[2]
    assert not ping(lab, "PC1", "PC2").success
    run_cli(devices["R1"], "interface fa0/0.20", "encapsulation dot1Q 20", "ip address 192.168.20.1 255.255.255.0")
    assert ping(lab, "PC1", "PC2").success


def test_native_subinterface():
    config = ("hostname R1\ninterface FastEthernet0/0\n no shutdown\n!\ninterface FastEthernet0/0.10\n"
              " encapsulation dot1Q 10{}\n ip address 10.0.1.1 255.255.255.0\n!\n")
    def lab(suffix):
        r1 = CiscoIOSParser.parse_config(config.format(suffix), default_device_id="R1")
        return topo([pc("A", "10.0.1.10"), switch("S1", access("Fa0/1", 10), trunk("Fa0/2", native_vlan=10)), r1],
                    ("A:FastEthernet0", "S1:Fa0/1"), ("S1:Fa0/2", "R1:FastEthernet0/0"))
    assert ping(lab(" native"), "A", "R1").success
    assert not ping(lab(""), "A", "R1").success


# ---------- Prácticas reales de Packet Tracer ----------

def load(name):
    path = settings.PRACTICES_DIR / name
    if not path.exists():
        pytest.skip(f"{name} no está en el banco de prácticas")
    return PktParser.parse_file(path)


def test_real_lab_sep_11():
    t = load("Tp Sep 11.pkt")
    for a, b in (("PC1", "PC4"), ("PC1", "PC7"), ("PC2", "PC8"), ("PC3", "PC9"), ("S2", "S3")):
        assert ping(t, a, b).success, (a, b, ping(t, a, b).failure_reason)
    # S3 solo permite las VLAN 1, 10 y 99 en su troncal
    assert_fails(ping(t, "PC2", "PC5"), "L2", "no permite la VLAN 20")
    assert_fails(ping(t, "PC3", "PC6"), "L2", "no permite la VLAN 30")
    assert_fails(ping(t, "PC1", "PC2"), "L3", "Ningún equipo")


def test_real_labs_sep_04_and_25():
    t = load("Tp Sep 04.pkt")
    assert ping(t, "PC0", "PC1").success
    assert_fails(ping(t, "PC0", "PC23"), "L2", "Aislamiento de VLAN")
    assert ping(load("Tp Sep 25.pkt"), "PC1", "PC2").success
