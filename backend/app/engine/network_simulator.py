"""
Motor de Simulación de Conectividad (Ping) para NetTutorIA.

Reproduce el reenvío real de un paquete en lugar de asumir que el camino de cables funciona:
  - Capa 3: cada equipo decide el siguiente salto con sus redes conectadas, rutas estáticas
    (prefijo más largo) o Default Gateway.
  - Capa 2: la trama se inunda por los switches respetando VLAN de acceso, troncales 802.1Q,
    VLAN nativa y VLANs permitidas.
  - Capa 1: cables e interfaces apagadas.
El ping solo es exitoso si el Echo Request llega Y el Echo Reply logra regresar.

No se simulan: enrutamiento dinámico (OSPF/EIGRP/RIP), ACLs, NAT ni STP.
"""

import ipaddress
import re
from collections import deque
from dataclasses import dataclass, field
from typing import Dict, List, NamedTuple, Optional, Tuple, Union

from pydantic import BaseModel

from app.core.models import Device, DeviceType, Interface, InterfaceStatus, Link, SwitchportMode, Topology


class SimulationHop(BaseModel):
    step: int
    device_id: str
    device_name: str
    device_type: str
    in_interface: Optional[str] = None
    out_interface: Optional[str] = None
    status: str # "forwarded", "dropped", "reached"
    message: str


class PingSimulationResult(BaseModel):
    success: bool
    source_device: str
    target_device: str
    source_ip: str
    target_ip: str
    hops: List[SimulationHop]
    failure_reason: Optional[str] = None
    failure_layer: Optional[str] = None
    path_links: List[str] = [] # IDs de los enlaces recorridos para animación


class _Arrival(NamedTuple):
    """Llegada de una trama a un equipo a través de un enlace."""
    device: Device
    port: str
    link_id: str


@dataclass
class _Failure:
    layer: str
    reason: str
    device: Device
    interface: Optional[str] = None
    link_id: Optional[str] = None
    path: List[_Arrival] = field(default_factory=list)


class _Route(NamedTuple):
    interface: Interface
    next_hop: ipaddress.IPv4Address
    any_router: bool # Ruta por interfaz de salida: responde cualquier router (proxy ARP)


class _Port(NamedTuple):
    """Extremo local de un enlace, junto con el equipo y puerto del otro lado."""
    name: str
    link: Link
    peer: Device
    peer_port: str


_IF_PREFIXES = (
    ("gi", "gigabitethernet"), ("fa", "fastethernet"), ("te", "tengigabitethernet"),
    ("lo", "loopback"), ("se", "serial"), ("s", "serial"), ("vl", "vlan"), ("e", "ethernet"),
)
_DYNAMIC_ROUTING_RE = re.compile(r"^\s*router\s+(ospf|eigrp|rip|bgp)\b", re.IGNORECASE | re.MULTILINE)
_IP_ROUTING_RE = re.compile(r"^\s*ip routing\s*$", re.IGNORECASE | re.MULTILINE)


def _norm(name: str) -> str:
    """Normaliza nombres de interfaz: 'Fa0/1', 'fa 0/1' y 'FastEthernet0/1' son equivalentes."""
    match = re.match(r"([a-z\-]+)(.*)", name.lower().replace(" ", ""))
    if not match:
        return name.lower()
    letters, rest = match.groups()
    for short, full in _IF_PREFIXES:
        if letters.startswith(short) and full.startswith(letters):
            return full + rest
    return letters + rest


def _base(name: str) -> str:
    return _norm(name).split(".")[0]


class _Network:
    """Vista de la topología con las operaciones de reenvío de Capa 2 y Capa 3."""

    def __init__(self, topology: Topology):
        self.devices = {d.id: d for d in topology.devices}
        self.ports: Dict[str, List[_Port]] = {d.id: [] for d in topology.devices}
        for link in topology.links:
            a, b = self.devices.get(link.source_device), self.devices.get(link.target_device)
            if a and b:
                self.ports[a.id].append(_Port(link.source_interface, link, b, link.target_interface))
                self.ports[b.id].append(_Port(link.target_interface, link, a, link.source_interface))

    # ---------- Consultas sobre equipos e interfaces ----------

    @staticmethod
    def is_host(dev: Device) -> bool:
        return dev.type in (DeviceType.PC, DeviceType.SERVER)

    @staticmethod
    def is_router(dev: Device) -> bool:
        """Router, o switch multicapa con 'ip routing' habilitado."""
        return dev.type == DeviceType.ROUTER or (
            dev.type == DeviceType.SWITCH and bool(_IP_ROUTING_RE.search(dev.raw_config or ""))
        )

    @staticmethod
    def find_interface(dev: Device, name: str) -> Optional[Interface]:
        return next((i for i in dev.interfaces if _norm(i.name) == _norm(name)), None)

    def is_up(self, dev: Device, iface: Interface) -> bool:
        parent = self.find_interface(dev, _base(iface.name)) if "." in iface.name else None
        return iface.status == InterfaceStatus.UP and (parent is None or parent.status == InterfaceStatus.UP)

    def port_is_up(self, dev: Device, port: str) -> bool:
        iface = self.find_interface(dev, port)
        return iface is None or self.is_up(dev, iface)

    def is_switchport(self, dev: Device, port: str) -> bool:
        if dev.type != DeviceType.SWITCH:
            return False
        iface = self.find_interface(dev, port)
        return iface is None or not iface.ip_address # Con IP es un puerto enrutado ('no switchport')

    @staticmethod
    def addresses(dev: Device) -> List[Tuple[Interface, ipaddress.IPv4Interface]]:
        result = []
        for iface in dev.interfaces:
            if iface.ip_address and iface.subnet_mask:
                try:
                    result.append((iface, ipaddress.IPv4Interface(f"{iface.ip_address}/{iface.subnet_mask}")))
                except ValueError:
                    pass
        return result

    def trunk_settings(self, dev: Device, port: _Port) -> Tuple[bool, int, Optional[List[int]], int]:
        """(es_troncal, vlan_nativa, vlans_permitidas, vlan_de_acceso) del puerto de un switch."""
        iface = self.find_interface(dev, port.name) or Interface(name=port.name)
        trunk = iface.switchport_mode == SwitchportMode.TRUNK
        if iface.switchport_mode in (SwitchportMode.NONE, SwitchportMode.DYNAMIC) and port.peer.type == DeviceType.SWITCH:
            # DTP: un puerto sin modo explícito forma troncal si el switch vecino está en trunk
            peer_if = self.find_interface(port.peer, port.peer_port)
            trunk = peer_if is not None and peer_if.switchport_mode == SwitchportMode.TRUNK
        return trunk, iface.native_vlan or 1, iface.trunk_allowed_vlans, iface.access_vlan or 1

    # ---------- Capa 3 ----------

    def route(self, dev: Device, dst: ipaddress.IPv4Address) -> Union[_Route, _Failure]:
        configured = self.addresses(dev)
        connected = [(i, a) for i, a in configured if self.is_up(dev, i)]
        if configured and not connected:
            name = configured[0][0].name
            return _Failure("L1", f"La interfaz {name} de {dev.name} está apagada.", dev, name)

        if self.is_router(dev):
            found = self._lookup(dev, dst, connected)
            if found:
                return found
            dynamic = _DYNAMIC_ROUTING_RE.search(dev.raw_config or "")
            if dynamic:
                return _Failure(
                    "L3",
                    f"Resultado no concluyente: {dev.name} usa {dynamic.group(1).upper()} y el simulador aún no "
                    f"calcula rutas dinámicas hacia {dst}. Compruébalo en Packet Tracer.",
                    dev,
                )
            return _Failure("L3", f"{dev.name} no tiene ninguna ruta hacia {dst}.", dev)

        for iface, addr in connected:
            if dst in addr.network:
                return _Route(iface, dst, False)

        if not dev.default_gateway:
            return _Failure("L3", f"{dev.name} no tiene Default Gateway y {dst} está fuera de su subred.", dev)
        try:
            gateway = ipaddress.IPv4Address(dev.default_gateway)
        except ValueError:
            return _Failure("L3", f"El Default Gateway '{dev.default_gateway}' de {dev.name} no es una IP válida.", dev)
        for iface, addr in connected:
            if gateway in addr.network:
                return _Route(iface, gateway, False)
        return _Failure("L3", f"El Default Gateway {gateway} de {dev.name} está fuera de su propia subred.", dev)

    def _lookup(self, dev: Device, dst: ipaddress.IPv4Address, connected, depth: int = 0) -> Optional[_Route]:
        """Ruta de prefijo más largo. Las estáticas con siguiente salto inalcanzable no se instalan."""
        options = [(addr.network.prefixlen, 0, iface, None) for iface, addr in connected if dst in addr.network]
        for static in dev.static_routes or []:
            try:
                net = ipaddress.IPv4Network(f"{static.get('network')}/{static.get('mask')}", strict=False)
            except ValueError:
                continue
            # Un siguiente salto no se resuelve a través de la ruta por defecto
            if dst in net and not (depth and net.prefixlen == 0):
                options.append((net.prefixlen, 1, None, static.get("next_hop") or ""))

        for _, _, iface, next_hop in sorted(options, key=lambda o: (-o[0], o[1])):
            if iface:
                return _Route(iface, dst, False)
            try:
                hop_ip = ipaddress.IPv4Address(next_hop)
            except ValueError:
                exit_if = self.find_interface(dev, next_hop)
                if exit_if and self.is_up(dev, exit_if):
                    return _Route(exit_if, dst, True)
                continue
            if any(addr.ip == hop_ip for _, addr in connected) or depth >= 4:
                continue
            resolved = self._lookup(dev, hop_ip, connected, depth + 1)
            if resolved:
                return resolved
        return None

    # ---------- Capa 2 ----------

    def deliver(self, dev: Device, route: _Route) -> Union[List[_Arrival], _Failure]:
        """Lleva la trama desde `dev` hasta el equipo que posee la IP del siguiente salto."""
        target = route.next_hop
        drops: List[_Failure] = []
        queue: deque = deque()
        visited = set()

        def answers(peer: Device, iface: Interface) -> bool:
            if not self.is_up(peer, iface):
                return False
            if route.any_router and self.is_router(peer):
                return True
            return any(i is iface and a.ip == target for i, a in self.addresses(peer))

        def enter_switch(switch: Device, vlan: int, in_link: Optional[str], path: List[_Arrival]):
            if (switch.id, vlan) not in visited:
                visited.add((switch.id, vlan))
                queue.append((switch, vlan, in_link, path))

        def send(origin: Device, port: _Port, tag: Optional[int], path: List[_Arrival]) -> Optional[List[_Arrival]]:
            """Transmite por un cable. Devuelve el camino si el otro extremo es el destino."""
            peer, link_id = port.peer, port.link.id
            arrived = path + [_Arrival(peer, port.peer_port, link_id)]

            def drop(layer: str, reason: str, at: Device, iface: str, trail: List[_Arrival]):
                drops.append(_Failure(layer, reason, at, iface, link_id, trail))

            if not self.port_is_up(origin, port.name):
                return drop("L1", f"La interfaz {port.name} de {origin.name} está apagada.", origin, port.name, path)
            if not self.port_is_up(peer, port.peer_port):
                return drop("L1", f"La interfaz {port.peer_port} de {peer.name} está apagada.", peer, port.peer_port, path)
            if port.link.status == "down":
                return drop("L1", f"El cable entre {origin.name} y {peer.name} no está operativo.", origin, port.name, path)

            if self.is_switchport(peer, port.peer_port):
                back = _Port(port.peer_port, port.link, origin, port.name)
                trunk, native, allowed, access = self.trunk_settings(peer, back)
                if not trunk and tag is not None:
                    return drop(
                        "L2", f"{peer.name}:{port.peer_port} está en modo acceso y descarta tramas etiquetadas "
                        f"(VLAN {tag}); se requiere un puerto troncal.", peer, port.peer_port, arrived)
                vlan = (tag if tag is not None else native) if trunk else access
                if trunk and allowed is not None and vlan not in allowed:
                    return drop(
                        "L2", f"El troncal {peer.name}:{port.peer_port} no permite la VLAN {vlan}.",
                        peer, port.peer_port, arrived)
                enter_switch(peer, vlan, link_id, arrived)
                return None

            if self.is_host(peer):
                if tag is not None:
                    return drop("L2", f"{peer.name} recibió una trama etiquetada (VLAN {tag}) y la descartó.",
                                peer, port.peer_port, arrived)
                listening = peer.interfaces
            else:
                listening = [
                    i for i in peer.interfaces
                    if _base(i.name) == _norm(port.peer_port) and (
                        (tag is None and ("." not in i.name or i.dot1q_native))
                        or (tag is not None and "." in i.name and i.encapsulation_dot1q == tag and not i.dot1q_native)
                    )
                ]
                if tag is not None and not listening:
                    return drop("L2", f"{peer.name} no tiene una subinterfaz 802.1Q para la VLAN {tag} en {port.peer_port}.",
                                peer, port.peer_port, arrived)
            if any(answers(peer, i) for i in listening):
                return arrived
            return drop("L3", f"{peer.name} recibió la trama por {port.peer_port}, pero ahí no atiende la IP {target}.",
                        peer, port.peer_port, arrived)

        # Salida desde el equipo de origen
        out = route.interface
        if dev.type == DeviceType.SWITCH and _norm(out.name).startswith("vlan"):
            enter_switch(dev, int(re.sub(r"\D", "", out.name) or 1), None, [])
        else:
            tag = None
            if "." in out.name:
                if out.encapsulation_dot1q is None:
                    return _Failure("L2", f"La subinterfaz {out.name} de {dev.name} no tiene 'encapsulation dot1Q'.", dev, out.name)
                tag = None if out.dot1q_native else out.encapsulation_dot1q
            ports = [p for p in self.ports[dev.id] if _norm(p.name) == _base(out.name)]
            if not ports and self.is_host(dev):
                ports = self.ports[dev.id]
            if not ports:
                return _Failure("L1", f"La interfaz {out.name} de {dev.name} no tiene ningún cable conectado.", dev, out.name)
            for port in ports:
                path = send(dev, port, tag, [])
                if path:
                    return path

        # Inundación por los switches
        while queue:
            switch, vlan, in_link, path = queue.popleft()
            for iface in switch.interfaces:
                if _norm(iface.name) == f"vlan{vlan}" and switch is not dev and answers(switch, iface):
                    return path
            for port in self.ports[switch.id]:
                if port.link.id == in_link or not self.is_switchport(switch, port.name):
                    continue
                trunk, native, allowed, access = self.trunk_settings(switch, port)
                reason = None
                if trunk and allowed is not None and vlan not in allowed:
                    reason = f"El troncal {switch.name}:{port.name} no permite la VLAN {vlan}."
                elif not trunk and access != vlan:
                    reason = (f"Aislamiento de VLAN: el tráfico viaja en la VLAN {vlan}, pero {switch.name}:{port.name} "
                              f"es un puerto de acceso de la VLAN {access}.")
                if reason:
                    drops.append(_Failure("L2", reason, switch, port.name, port.link.id, path))
                    continue
                found = send(switch, port, vlan if trunk and vlan != native else None, path)
                if found:
                    return found

        return self._explain(dev, out, target, drops)

    def _explain(self, dev: Device, out: Interface, target: ipaddress.IPv4Address, drops: List[_Failure]) -> _Failure:
        """Elige, de todos los descartes, el que ocurrió en el camino físico hacia el destino."""
        owners = {d.id for d in self.devices.values() if d is not dev and any(a.ip == target for _, a in self.addresses(d))}
        if not owners:
            return _Failure("L3", f"Ningún equipo de la topología tiene la IP {target}; {dev.name} no obtiene respuesta ARP.", dev, out.name)

        queue, seen = deque([(dev, [])]), {dev.id}
        while queue:
            current, links = queue.popleft()
            if current.id in owners:
                for link_id in links:
                    match = next((d for d in drops if d.link_id == link_id), None)
                    if match:
                        return match
                return _Failure("L2", f"Las tramas de {dev.name} no llegan al equipo con la IP {target}: revisa VLANs e interfaces.", dev, out.name)
            for port in self.ports[current.id]:
                if port.peer.id not in seen:
                    seen.add(port.peer.id)
                    queue.append((port.peer, links + [port.link.id]))
        return _Failure("L1", f"No hay una ruta de cables entre {dev.name} y el equipo con la IP {target}.", dev, out.name)

    # ---------- Extremo a extremo ----------

    def forward(self, src: Device, dst: ipaddress.IPv4Address) -> Tuple[List[_Arrival], Optional[_Failure]]:
        """Reenvía un paquete salto a salto. Devuelve lo recorrido y la falla, si la hubo."""
        travelled: List[_Arrival] = []
        dev, visited = src, set()
        while True:
            owned = next((i for i, a in self.addresses(dev) if a.ip == dst), None)
            if owned:
                if self.is_up(dev, owned):
                    return travelled, None
                return travelled, _Failure("L1", f"La interfaz {owned.name} de {dev.name} ({dst}) está apagada.", dev, owned.name)
            if dev is not src and not self.is_router(dev):
                return travelled, _Failure("L3", f"{dev.name} recibió el paquete, pero no es un equipo que enrute.", dev)
            if dev.id in visited:
                return travelled, _Failure("L3", f"Bucle de enrutamiento: el paquete hacia {dst} volvió a {dev.name}.", dev)
            visited.add(dev.id)

            route = self.route(dev, dst)
            if isinstance(route, _Failure):
                return travelled, route
            result = self.deliver(dev, route)
            if isinstance(result, _Failure):
                return travelled + result.path, result
            travelled += result
            dev = result[-1].device


class NetworkSimulator:

    @classmethod
    def simulate_ping(
        cls, topology: Topology, source_id: str, target_id: str, target_address: Optional[str] = None
    ) -> PingSimulationResult:
        """`target_address` elige una IP concreta del destino; por defecto se usa la primera."""
        net = _Network(topology)
        src, tgt = net.devices.get(source_id), net.devices.get(target_id)
        if not src or not tgt:
            return PingSimulationResult(
                success=False, source_device=source_id, target_device=target_id, source_ip="", target_ip="", hops=[],
                failure_reason="Dispositivo de origen o destino no encontrado en la topología.", failure_layer="L1",
            )

        src_addrs, tgt_addrs = net.addresses(src), net.addresses(tgt)
        src_ip = src_addrs[0][1].ip if src_addrs else None
        tgt_ip = next((a.ip for _, a in tgt_addrs if str(a.ip) == target_address), tgt_addrs[0][1].ip if tgt_addrs else None)
        hops: List[SimulationHop] = []
        path_links: List[str] = []

        def add_hop(dev: Device, status: str, message: str, in_if: Optional[str] = None, out_if: Optional[str] = None):
            hops.append(SimulationHop(
                step=len(hops) + 1, device_id=dev.id, device_name=dev.name, device_type=dev.type.value,
                in_interface=in_if, out_interface=out_if, status=status, message=message,
            ))

        def result(reason: Optional[str] = None, layer: Optional[str] = None) -> PingSimulationResult:
            return PingSimulationResult(
                success=reason is None, source_device=src.name, target_device=tgt.name,
                source_ip=str(src_ip or ""), target_ip=str(tgt_ip or ""), hops=hops, path_links=path_links,
                failure_reason=reason, failure_layer=layer,
            )

        for dev, ip in ((src, src_ip), (tgt, tgt_ip)):
            if ip is None:
                return result(f"{dev.name} no tiene dirección IP configurada.", "L3")

        if src is tgt:
            add_hop(src, "reached", f"Loopback local exitoso en {src.name} ({tgt_ip}).")
            return result()

        # Un equipo con varias IPs origina el ping con la de su interfaz de salida
        first_route = net.route(src, tgt_ip)
        out_if = None
        if isinstance(first_route, _Route):
            out_if = first_route.interface.name
            src_ip = next((a.ip for i, a in src_addrs if i is first_route.interface), src_ip)

        add_hop(src, "forwarded", f"Generando ICMP Echo Request desde {src.name} ({src_ip}) hacia {tgt_ip}.", out_if=out_if)

        for origin, destination, label in ((src, tgt_ip, "Echo Request"), (tgt, src_ip, "Echo Reply")):
            travelled, failure = net.forward(origin, destination)
            is_reply = origin is tgt
            if not is_reply or failure:
                if is_reply:
                    add_hop(tgt, "forwarded", f"{tgt.name} recibió el Echo Request y envía el Echo Reply hacia {src_ip}.")
                for step in travelled:
                    add_hop(step.device, "forwarded", f"{label} recibido en {step.device.name} por {step.port}.", in_if=step.port)
                    path_links.append(step.link_id)
            if failure:
                reason = f"El ping llega a {tgt.name}, pero la respuesta no regresa. {failure.reason}" if is_reply else failure.reason
                add_hop(failure.device, "dropped", f"Falla Capa {failure.layer[1]}: {failure.reason}", out_if=failure.interface)
                return result(reason, failure.layer)

        add_hop(tgt, "reached", f"¡Éxito! {src.name} recibió el Echo Reply de {tgt.name} ({tgt_ip}).")
        return result()
