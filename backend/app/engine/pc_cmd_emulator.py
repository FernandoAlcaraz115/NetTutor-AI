"""
Emulador de Command Prompt (CMD) estilo Cisco Packet Tracer para PCs y Servidores.
Soporta:
- help / ?
- ipconfig / ipconfig /all
- ipconfig /release
- ipconfig /renew (activa DHCP e intenta obtener IP desde un pool DHCP de un router de la topología)
- ipconfig <ip> <mask> [gateway]  (configura IP estática y Default Gateway en vivo)
- ping <ip_o_nombre>              (ejecuta NetworkSimulator hop-a-hop)
- tracert <ip_o_nombre>           (muestra los saltos L1/L2/L3)
- arp -a
- hostname
"""

import ipaddress
import re
from typing import Optional, Tuple
from app.core.models import Topology, Device, DeviceType, Interface, InterfaceStatus
from app.engine.cisco_ios_emulator import CommandExecutionRequest, CommandExecutionResponse
from app.engine.network_simulator import NetworkSimulator


def _is_valid_ipv4(val: str) -> bool:
    try:
        ipaddress.IPv4Address(val)
        return True
    except ValueError:
        return False


class PCCmdEmulator:

    @classmethod
    def execute(cls, topology: Topology, device: Device, req: CommandExecutionRequest) -> CommandExecutionResponse:
        cmd = req.command.strip()
        prompt = f"{device.name}:\\>"

        if not cmd:
            return CommandExecutionResponse(
                output="",
                new_mode="cmd",
                prompt=prompt,
                current_interface=None,
                configuration_changed=False,
            )

        parts = cmd.split()
        cmd_lower = parts[0].lower()
        full_lower = re.sub(r"\s+", " ", cmd.lower())
        changed = False
        output = ""

        # Asegurar que la PC tenga al menos una interfaz NIC
        if not device.interfaces:
            device.interfaces.append(Interface(name="FastEthernet0", status=InterfaceStatus.UP))
        main_if = device.interfaces[0]

        if cmd_lower in ("help", "?"):
            output = (
                "Cisco Packet Tracer PC Command Prompt — Comandos disponibles:\n"
                "  ipconfig                      Muestra IP, máscara y gateway actuales\n"
                "  ipconfig /all                 Muestra detalle completo (incluye estado DHCP)\n"
                "  ipconfig /renew               Activa modo DHCP y solicita dirección IP\n"
                "  ipconfig /release             Libera la dirección IP actual\n"
                "  ipconfig <ip> <mask> [gw]     Asigna IP estática, máscara y gateway\n"
                "  ping <ip | nombre>            Prueba conectividad ICMP real en la topología\n"
                "  tracert <ip | nombre>         Traza los saltos hacia el destino\n"
                "  arp -a                        Muestra vecinos conocidos en la subred\n"
                "  hostname                      Muestra el nombre del equipo\n"
                "  cls / clear                   Limpia la consola"
            )

        elif cmd_lower == "hostname":
            output = device.name

        elif full_lower in ("ipconfig", "ipconfig /all"):
            show_all = "/all" in full_lower
            output = cls._render_ipconfig(device, main_if, show_all=show_all)

        elif full_lower == "ipconfig /release":
            main_if.ip_address = None
            main_if.subnet_mask = None
            device.default_gateway = None
            changed = True
            output = (
                f"Dirección IP liberada en {device.name} ({main_if.name}).\n"
                + cls._render_ipconfig(device, main_if, show_all=False)
            )

        elif full_lower == "ipconfig /renew":
            main_if.dhcp_enabled = True
            changed = True
            lease = cls._request_dhcp_lease(topology, device)
            if lease:
                assigned_ip, assigned_mask, assigned_gw = lease
                main_if.ip_address = assigned_ip
                main_if.subnet_mask = assigned_mask
                if assigned_gw:
                    device.default_gateway = assigned_gw
                output = (
                    "DHCP request successful.\n\n"
                    + cls._render_ipconfig(device, main_if, show_all=True)
                )
            else:
                output = (
                    "Modo DHCP activado en el adaptador, pero no se encontró un pool DHCP activo "
                    "en los routers de la topología.\n"
                    "(Si el servidor DHCP está configurado aparte o en otra red, verifica el pool o 'ip helper-address'.)\n\n"
                    + cls._render_ipconfig(device, main_if, show_all=True)
                )

        elif cmd_lower == "ipconfig" and len(parts) >= 3:
            new_ip = parts[1]
            new_mask = parts[2]
            new_gw = parts[3] if len(parts) >= 4 else device.default_gateway
            if not _is_valid_ipv4(new_ip) or not _is_valid_ipv4(new_mask):
                output = "Error: Dirección IP o máscara de subred inválida. Uso: ipconfig <ip> <mask> [gateway]"
            elif new_gw and not _is_valid_ipv4(new_gw):
                output = f"Error: Default Gateway inválido ({new_gw})."
            else:
                main_if.ip_address = new_ip
                main_if.subnet_mask = new_mask
                main_if.dhcp_enabled = False
                if len(parts) >= 4:
                    device.default_gateway = new_gw
                changed = True
                output = (
                    f"Configuración IP estática aplicada en {device.name}.\n\n"
                    + cls._render_ipconfig(device, main_if, show_all=False)
                )

        elif cmd_lower == "ping":
            if len(parts) < 2:
                output = "Uso: ping <dirección_ip | nombre_equipo>"
            else:
                target_query = parts[1]
                target_dev = cls._find_target_device(topology, target_query)
                if not target_dev:
                    output = f"Ping request could not find host '{target_query}'. Verifica la IP o el nombre del equipo."
                else:
                    sim = NetworkSimulator.simulate_ping(topology, device.id, target_dev.id, target_query)
                    if sim.success:
                        output = (
                            f"Pinging {sim.target_ip} ({target_dev.name}) with 32 bytes of data:\n\n"
                            f"Reply from {sim.target_ip}: bytes=32 time=1ms TTL=128\n"
                            f"Reply from {sim.target_ip}: bytes=32 time=1ms TTL=128\n"
                            f"Reply from {sim.target_ip}: bytes=32 time=1ms TTL=128\n"
                            f"Reply from {sim.target_ip}: bytes=32 time=1ms TTL=128\n\n"
                            f"Ping statistics for {sim.target_ip}:\n"
                            f"    Packets: Sent = 4, Received = 4, Lost = 0 (0% loss)"
                        )
                    else:
                        output = (
                            f"Pinging {sim.target_ip or target_query} ({target_dev.name}) with 32 bytes of data:\n\n"
                            f"Request timed out.\n"
                            f"Request timed out.\n"
                            f"Request timed out.\n"
                            f"Request timed out.\n\n"
                            f"Ping statistics for {sim.target_ip or target_query}:\n"
                            f"    Packets: Sent = 4, Received = 0, Lost = 4 (100% loss)\n"
                            f"[Diagnóstico {sim.failure_layer or 'RED'}]: {sim.failure_reason or 'Destino inalcanzable.'}"
                        )

        elif cmd_lower in ("tracert", "traceroute"):
            if len(parts) < 2:
                output = "Uso: tracert <dirección_ip | nombre_equipo>"
            else:
                target_query = parts[1]
                target_dev = cls._find_target_device(topology, target_query)
                if not target_dev:
                    output = f"Unable to resolve target system '{target_query}'."
                else:
                    sim = NetworkSimulator.simulate_ping(topology, device.id, target_dev.id, target_query)
                    lines = [f"Tracing route to {target_dev.name} [{sim.target_ip or target_query}]:\n"]
                    for h in sim.hops:
                        marker = "OK" if h.status != "dropped" else "*"
                        lines.append(f"  {h.step:<3} {marker:<3} {h.device_name:<12} {h.message}")
                    if sim.success:
                        lines.append("\nTrace complete.")
                    else:
                        lines.append(f"\nTrace interrupted ({sim.failure_layer}): {sim.failure_reason}")
                    output = "\n".join(lines)

        elif full_lower == "arp -a":
            output = cls._render_arp_table(topology, device, main_if)

        else:
            output = f"'{parts[0]}' no se reconoce como un comando interno o externo. Escribe 'help' para ver los comandos."

        return CommandExecutionResponse(
            output=output,
            new_mode="cmd",
            prompt=prompt,
            current_interface=None,
            configuration_changed=changed,
        )

    @staticmethod
    def _render_ipconfig(device: Device, iface: Interface, show_all: bool = False) -> str:
        ip_str = iface.ip_address or "0.0.0.0"
        mask_str = iface.subnet_mask or "0.0.0.0"
        gw_str = device.default_gateway or "0.0.0.0"
        lines = [f"{iface.name} Connection:"]
        if show_all:
            lines.append(f"   Host Name . . . . . . . . . . : {device.name}")
            lines.append(f"   DHCP Enabled. . . . . . . . . : {'Yes' if iface.dhcp_enabled else 'No'}")
            lines.append(f"   Link Status . . . . . . . . . : {iface.status.value}")
        lines.extend(
            [
                f"   IPv4 Address. . . . . . . . . : {ip_str}",
                f"   Subnet Mask . . . . . . . . . : {mask_str}",
                f"   Default Gateway . . . . . . . : {gw_str}",
            ]
        )
        return "\n".join(lines)

    @staticmethod
    def _find_target_device(topology: Topology, query: str) -> Optional[Device]:
        q = query.strip().lower()
        # Buscar por IP en interfaces
        for d in topology.devices:
            for iface in d.interfaces:
                if iface.ip_address and iface.ip_address.lower() == q:
                    return d
        # Buscar por nombre o ID
        for d in topology.devices:
            if d.name.lower() == q or d.id.lower() == q:
                return d
        return None

    @staticmethod
    def _request_dhcp_lease(topology: Topology, host: Device) -> Optional[Tuple[str, str, Optional[str]]]:
        """Busca un pool DHCP en los routers de la topología y asigna la primera IP libre."""
        used_ips = {
            iface.ip_address
            for d in topology.devices
            for iface in d.interfaces
            if iface.ip_address and iface.ip_address != "unassigned"
        }

        for dev in topology.devices:
            if dev.type != DeviceType.ROUTER or not dev.raw_config:
                continue
            lines = [l.strip() for l in dev.raw_config.splitlines()]
            in_pool = False
            pool_net, pool_mask, pool_dr = None, None, None
            for line in lines:
                if re.match(r"^ip\s+dhcp\s+pool\s+", line, re.IGNORECASE):
                    in_pool = True
                    pool_net, pool_mask, pool_dr = None, None, None
                    continue
                if in_pool:
                    m_net = re.match(r"^network\s+([0-9\.]+)\s+([0-9\.]+)", line, re.IGNORECASE)
                    if m_net:
                        pool_net, pool_mask = m_net.group(1), m_net.group(2)
                    m_dr = re.match(r"^default-router\s+([0-9\.]+)", line, re.IGNORECASE)
                    if m_dr:
                        pool_dr = m_dr.group(1)
                    if line.startswith("!") or line.startswith("interface"):
                        if pool_net and pool_mask:
                            lease = PCCmdEmulator._pick_free_ip(pool_net, pool_mask, pool_dr, used_ips)
                            if lease:
                                return lease
                        in_pool = False
            if in_pool and pool_net and pool_mask:
                lease = PCCmdEmulator._pick_free_ip(pool_net, pool_mask, pool_dr, used_ips)
                if lease:
                    return lease
        return None

    @staticmethod
    def _pick_free_ip(net_str: str, mask_str: str, dr: Optional[str], used_ips: set) -> Optional[Tuple[str, str, Optional[str]]]:
        try:
            net = ipaddress.IPv4Network(f"{net_str}/{mask_str}", strict=False)
            for candidate in net.hosts():
                cand_str = str(candidate)
                if cand_str != dr and cand_str not in used_ips:
                    return cand_str, mask_str, dr
        except ValueError:
            pass
        return None

    @staticmethod
    def _render_arp_table(topology: Topology, host: Device, main_if: Interface) -> str:
        if not main_if.ip_address or not main_if.subnet_mask:
            return "No ARP Entries Found (la interfaz no tiene dirección IP)."
        try:
            host_net = ipaddress.IPv4Network(f"{main_if.ip_address}/{main_if.subnet_mask}", strict=False)
        except ValueError:
            return "No ARP Entries Found."

        rows = [f"Interface: {main_if.ip_address} --- 0x1", f"  {'Internet Address':<18} {'Device':<16} {'Type'}"]
        found = 0
        for d in topology.devices:
            if d.id == host.id:
                continue
            for iface in d.interfaces:
                if iface.ip_address:
                    try:
                        if ipaddress.IPv4Address(iface.ip_address) in host_net:
                            rows.append(f"  {iface.ip_address:<18} {d.name:<16} dynamic")
                            found += 1
                    except ValueError:
                        pass
        if found == 0:
            return "No ARP Entries Found."
        return "\n".join(rows)
