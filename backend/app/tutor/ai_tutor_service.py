import json
import urllib.error
import urllib.request
from typing import List, Dict, Optional

from app.core.config import settings
from app.core.models import (
    Topology, DiagnosticReport, TutorChatRequest, TutorChatResponse, DiagnosticFinding
)
from app.tutor.prompt_templates import SYSTEM_SOCRATIC_TUTOR_PROMPT, build_tutor_user_prompt


class GeminiError(RuntimeError):
    """Fallo al consultar Gemini, con un mensaje apto para mostrar al estudiante."""


class AITutorService:
    # Timeout estricto por intento REST para evitar que el chat se quede colgado
    REQUEST_TIMEOUT_SECONDS = 18
    FALLBACK_MODELS = ("gemini-3-flash-preview", "gemini-3.1-flash-lite")

    def __init__(self):
        self.api_key = (settings.GEMINI_API_KEY or "").strip()
        self.model_name = (settings.GEMINI_MODEL or "gemini-3-flash-preview").strip()
        self.has_gemini = len(self.api_key) > 10
        if self.has_gemini:
            print(f"[AITutorService] Gemini IA (REST) activo con modelo '{self.model_name}'.")
        else:
            print("[AITutorService] Sin GEMINI_API_KEY válida: usando modo heurístico offline.")

    def _call_gemini_rest(self, prompt: str, chat_history: Optional[List[Dict[str, str]]] = None, current_user_msg: str = "") -> str:
        """
        Llama a Google Gemini vía HTTP REST directo (sin gRPC legacy) con timeout estricto,
        historial conversacional nativo multi-turno y fallback automático de modelo.
        """
        candidate_models: List[str] = [self.model_name]
        for fm in self.FALLBACK_MODELS:
            if fm not in candidate_models:
                candidate_models.append(fm)

        # Construir turnos nativos de conversación para que Gemini recuerde exactamente
        # sus preguntas anteriores sin truncar el final de los mensajes
        contents: List[Dict] = []
        if chat_history:
            history_slice = list(chat_history[-10:])
            # Evitar duplicar el último mensaje del usuario si el frontend ya lo agregó al historial
            if (
                history_slice
                and history_slice[-1].get("role") == "user"
                and (history_slice[-1].get("content") or "").strip() == (current_user_msg or "").strip()
            ):
                history_slice.pop()

            for msg in history_slice:
                text = (msg.get("content") or "").strip()
                if not text:
                    continue
                role = "user" if msg.get("role") == "user" else "model"
                # Mantener los últimos 2500 caracteres (priorizando el final donde van las preguntas)
                if len(text) > 2500:
                    text = "... " + text[-2500:]
                # Combinar mensajes consecutivos del mismo rol (requisito de la API Gemini)
                if contents and contents[-1]["role"] == role:
                    contents[-1]["parts"][0]["text"] += "\n\n" + text
                else:
                    contents.append({"role": role, "parts": [{"text": text}]})

        # El último turno siempre es el mensaje actual con el contexto actualizado de topología/hallazgos
        if contents and contents[-1]["role"] == "user":
            contents[-1]["parts"][0]["text"] += "\n\n" + prompt
        else:
            contents.append({"role": "user", "parts": [{"text": prompt}]})

        payload_bytes = json.dumps(
            {
                "system_instruction": {"parts": [{"text": SYSTEM_SOCRATIC_TUTOR_PROMPT}]},
                "contents": contents,
                "generationConfig": {
                    "temperature": 0.4,
                    "maxOutputTokens": 1800,
                },
            }
        ).encode("utf-8")

        last_error: Optional[Exception] = None
        for model in candidate_models:
            url = (
                f"https://generativelanguage.googleapis.com/v1beta/models/"
                f"{model}:generateContent?key={self.api_key}"
            )
            req = urllib.request.Request(
                url,
                data=payload_bytes,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=self.REQUEST_TIMEOUT_SECONDS) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                candidates = data.get("candidates") or []
                if not candidates:
                    raise RuntimeError(f"Respuesta vacía del modelo '{model}'.")
                parts = candidates[0].get("content", {}).get("parts") or []
                text = "".join(p.get("text", "") for p in parts).strip()
                if text:
                    self.model_name = model
                    return text
            except urllib.error.HTTPError as exc:
                err_body = exc.read().decode("utf-8", errors="replace")
                print(f"[AITutorService] Modelo '{model}' devolvió HTTP {exc.code}: {err_body[:200]}")
                last_error = exc
                if exc.code in (401, 403) or "api key" in err_body.lower():
                    # Con una clave rechazada, los demás modelos fallarían igual
                    raise GeminiError("Gemini rechazó la clave: revisa GEMINI_API_KEY en .env.") from exc
            except Exception as exc:
                print(f"[AITutorService] Modelo '{model}' falló: {exc}")
                last_error = exc

        code = getattr(last_error, "code", None)
        if code == 429:
            raise GeminiError("Se alcanzó el límite de uso de Gemini.") from last_error
        if code == 404:
            raise GeminiError("El modelo de Gemini no está disponible: revisa GEMINI_MODEL en .env.") from last_error
        raise GeminiError("No se pudo obtener respuesta de Gemini.") from last_error

    def generate_response(
        self,
        request: TutorChatRequest,
        topology: Topology,
        report: DiagnosticReport
    ) -> TutorChatResponse:
        hint_level = request.hint_level or 1

        # Si el usuario seleccionó un hallazgo específico
        selected_finding: Optional[DiagnosticFinding] = None
        if request.selected_finding_id:
            selected_finding = next(
                (f for f in report.findings if f.id == request.selected_finding_id), None
            )

        # Si no hay clave de Gemini o falla la llamada, usar tutor heurístico determinista
        if not self.has_gemini:
            return self._generate_heuristic_response(request, selected_finding, report, hint_level)

        # Usar Gemini REST con contexto enriquecido
        try:
            topo_summary = self._summarize_topology(topology, include_config=hint_level > 1)
            findings_summary = self._summarize_findings(report, selected_finding, hint_level)
            prompt = build_tutor_user_prompt(
                user_message=request.user_message,
                topology_summary=topo_summary,
                findings_summary=findings_summary,
                hint_level=hint_level,
            )
            reply_text = self._call_gemini_rest(
                prompt,
                chat_history=request.chat_history,
                current_user_msg=request.user_message,
            )

            highlight_devs = [selected_finding.device_id] if selected_finding else [f.device_id for f in report.findings[:2]]
            highlight_ifs = [selected_finding.interface_name] if selected_finding and selected_finding.interface_name else []

            return TutorChatResponse(
                tutor_reply=reply_text,
                hint_level_provided=hint_level,
                recommended_next_action="Aplica la pista y vuelve a analizar la práctica.",
                highlight_devices=highlight_devs,
                highlight_interfaces=highlight_ifs
            )
        except Exception as e:
            print(f"[AITutorService] Error al llamar a Gemini: {e}")
            offline = self._generate_heuristic_response(request, selected_finding, report, hint_level)
            reason = str(e) if isinstance(e, GeminiError) else "No se pudo obtener respuesta de Gemini."
            offline.notice = f"{reason} Respondiendo en modo offline."
            return offline

    def _generate_heuristic_response(
        self,
        request: TutorChatRequest,
        finding: Optional[DiagnosticFinding],
        report: DiagnosticReport,
        hint_level: int
    ) -> TutorChatResponse:
        """
        Respuesta pedagógica estructurada sin requerir llamadas externas a API.
        """
        if not finding and report.findings:
            # Tomar el primer hallazgo crítico
            finding = report.findings[0]

        if not finding:
            return TutorChatResponse(
                tutor_reply="🎉 **¡Excelente trabajo!** No he detectado problemas evidentes en la topología analizada. Todos los enlaces y configuraciones clave parecen coherentes.",
                hint_level_provided=hint_level,
                recommended_next_action="Verifica la conectividad extremo a extremo con pings de prueba."
            )

        highlight_devs = [finding.device_id]
        if finding.related_device_id:
            highlight_devs.append(finding.related_device_id)

        highlight_ifs = [finding.interface_name] if finding.interface_name else []

        if hint_level == 1:
            reply = (
                f"⚠️ **Hay un problema de Capa {finding.layer.lstrip('L')} en {finding.device_name}.**\n\n"
                f"💡 **Pista conceptual (Nivel 1)**:\n{finding.hint_level1}\n\n"
                f"*¿Te gustaría que te indique qué interfaz o equipo revisar (Pista Nivel 2) o prefieres analizarlo primero?*"
            )
            action = "Reflexiona sobre la pregunta y revisa los conceptos teóricos."
        elif hint_level == 2:
            reply = (
                f"🔍 **Pista de Componente (Nivel 2)**:\n"
                f"{finding.hint_level2}\n\n"
                f"*Si necesitas la solución detallada y los comandos IOS exactos, solicita el Nivel 3.*"
            )
            action = f"Inspecciona la configuración en {finding.device_name}."
        else: # Nivel 3
            reply = (
                f"🛠️ **Diagnóstico Técnico y Solución (Nivel 3)**:\n\n"
                f"**Problema:** {finding.description}\n\n"
                f"**Solución recomendada:**\n```cisco\n{finding.technical_solution}\n```"
            )
            action = "Aplica los comandos en Packet Tracer y presiona 'Re-analizar Red'."

        return TutorChatResponse(
            tutor_reply=reply,
            hint_level_provided=hint_level,
            recommended_next_action=action,
            highlight_devices=highlight_devs,
            highlight_interfaces=highlight_ifs
        )

    def _summarize_topology(self, topology: Topology, include_config: bool = True) -> str:
        """Sin `include_config` (nivel 1) solo describe equipos y cables, para que Gemini no pueda revelar la causa."""
        dev_blocks = []
        for d in topology.devices:
            header = f"- {d.name} ({d.type.value})"
            if not include_config:
                dev_blocks.append(header)
                continue
            meta = []
            if d.default_gateway:
                meta.append(f"GW={d.default_gateway}")
            if d.vlans:
                vlans_str = ", ".join(f"{vid}:{vname}" for vid, vname in sorted(d.vlans.items()))
                meta.append(f"VLANs=[{vlans_str}]")
            if d.static_routes:
                routes_str = "; ".join(
                    f"{r.get('network')}/{r.get('mask')}->{r.get('next_hop')}" for r in d.static_routes
                )
                meta.append(f"Rutas=[{routes_str}]")
            if meta:
                header += " | " + " | ".join(meta)

            if_lines = []
            for iface in d.interfaces:
                parts = [iface.name]
                if iface.ip_address and iface.ip_address != "unassigned":
                    parts.append(f"{iface.ip_address}/{iface.subnet_mask or ''}")
                else:
                    parts.append("sin-IP")
                if iface.dhcp_enabled:
                    parts.append("modo=DHCP")
                elif d.type.value in ("pc", "server"):
                    parts.append("modo=Static")
                if iface.encapsulation_dot1q:
                    parts.append(f"dot1Q={iface.encapsulation_dot1q}")
                if iface.switchport_mode.value == "trunk":
                    t_info = f"trunk(native={iface.native_vlan or 1}"
                    if iface.trunk_allowed_vlans:
                        t_info += f",allowed={iface.trunk_allowed_vlans}"
                    t_info += ")"
                    parts.append(t_info)
                elif iface.switchport_mode.value == "access":
                    parts.append(f"access(vlan={iface.access_vlan or 1})")
                parts.append(f"estado={iface.status.value}")
                if_lines.append("    * " + " ".join(parts))

            # Extraer líneas clave de OSPF / DHCP / helper-address del raw_config si existen
            extra_cfg = []
            if d.raw_config:
                for raw_line in d.raw_config.splitlines():
                    s = raw_line.strip()
                    sl = s.lower()
                    if any(
                        sl.startswith(prefix)
                        for prefix in (
                            "router ospf",
                            "router rip",
                            "router eigrp",
                            "network ",
                            "ip dhcp ",
                            "default-router ",
                            "dns-server ",
                            "ip helper-address ",
                            "ip nat ",
                        )
                    ):
                        extra_cfg.append("    # " + s)

            block = header
            if if_lines:
                block += "\n" + "\n".join(if_lines)
            if extra_cfg:
                block += "\n" + "\n".join(extra_cfg[:25])
            dev_blocks.append(block)

        links = [
            f"- {l.source_device}:{l.source_interface} <--> {l.target_device}:{l.target_interface} ({l.link_type}, {l.status})"
            if include_config else f"- {l.source_device} <--> {l.target_device}"
            for l in topology.links
        ]
        summary = ("Dispositivos y configuración actual:\n" if include_config else "Dispositivos:\n") + "\n".join(dev_blocks) + "\n\nEnlaces:\n" + "\n".join(links)

        if topology.activity_instructions:
            instr_text = "\n\n".join(
                f"[{p.get('title', 'Instrucciones')}]\n{p.get('text', '')}"
                for p in topology.activity_instructions
                if p.get("text")
            ).strip()
            if instr_text:
                summary += f"\n\n[INSTRUCCIONES DE LA ACTIVIDAD (.PKA)]\n{instr_text[:5000]}"
        return summary

    def _summarize_findings(self, report: DiagnosticReport, selected: Optional[DiagnosticFinding], hint_level: int = 3) -> str:
        """En los niveles 1 y 2 Gemini solo recibe las pistas de ese nivel, no la causa ni la solución."""
        lines = []
        if hint_level < 3 and report.findings:
            findings = [selected] if selected else report.findings[:10]
            for f in findings:
                line = f"- Capa {f.layer.lstrip('L')}, {f.device_name}. Pregunta guía: {f.hint_level1}"
                if hint_level == 2:
                    line += f" Dónde mirar: {f.hint_level2}"
                lines.append(line)
            return "\n".join(lines)
        if selected:
            lines.append(
                f"HALLAZGO ENFOCADO: [{selected.severity.value.upper()}] {selected.device_name} "
                f"({selected.interface_name or 'global'}): {selected.title}\n"
                f"Detalle: {selected.description}\n"
                f"Referencia técnica del motor: {selected.technical_solution}"
            )
            other = [f for f in report.findings if f.id != selected.id]
            if other:
                lines.append("\nOtros hallazgos detectados en la topología:")
                for f in other[:10]:
                    lines.append(f"- [{f.severity.value.upper()}] {f.device_name} ({f.interface_name or 'global'}): {f.title}")
        else:
            for f in report.findings:
                lines.append(
                    f"- [{f.severity.value.upper()}] {f.device_name} ({f.interface_name or 'global'}): "
                    f"{f.title} -> {f.description}"
                )
        return "\n".join(lines) if lines else "No se detectaron hallazgos críticos por reglas deterministas."

ai_tutor_service = AITutorService()
