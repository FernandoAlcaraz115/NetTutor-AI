# ⚡ NetTutorIA - Laboratorio Inteligente de Redes y Tutor Socrático

**NetTutorIA** es un asistente y tutor pedagógico inteligente diseñado para prácticas de redes (Cisco Packet Tracer). 

A diferencia de los evaluadores convencionales como el *Activity Wizard* de Packet Tracer —que únicamente devuelven un porcentaje o un frío *"Configuración incorrecta"*—, **NetTutorIA** comprende la topología, identifica la causa raíz de las fallas de red y guía al estudiante con **pistas adaptativas por niveles socráticos**.

---

## 🎯 Ejemplo de Retroalimentación

| Evaluador Estándar | NetTutorIA |
| :--- | :--- |
| ❌ *Configuración de enlace 0%* | ⚠️ **Problema en S1**: El puerto `Fa0/1` está configurado como modo acceso, pero se conecta al router `R1` que posee subinterfaces 802.1Q.<br><br>💡 **Pista Nivel 1 (Conceptual):** *"¿Qué tipo de enlace de switch necesitas cuando un mismo cable debe transportar el tráfico de múltiples VLANs hacia un router?"*<br><br>🔍 **Pista Nivel 2 (Componente):** *"Revisa la interfaz Fa0/1 de S1 y la configuración de subinterfaces en R1."*<br><br>🛠️ **Pista Nivel 3 (Solución técnica):** `switchport mode trunk` |

---

## 🏗️ Arquitectura del Sistema

```
NetTutorIA/
├── backend/
│   ├── app/
│   │   ├── api/                     # Endpoints REST (FastAPI)
│   │   │   ├── routes_diagnostics.py # Ejecución de reglas y reportes
│   │   │   ├── routes_tutor.py       # Chat socrático y pistas adaptativas
│   │   │   ├── routes_topology.py    # Gestión e importación de topologías
│   │   │   └── routes_packet_tracer.py # Conexión IPC con Packet Tracer
│   │   ├── core/                    # Modelos Pydantic y configuraciones
│   │   ├── engine/                  # Motor de consistencia y reglas de red
│   │   │   ├── rules/               # Reglas deterministas L1, L2 y L3
│   │   │   │   ├── vlan_trunk_rules.py
│   │   │   │   ├── ip_subnet_rules.py
│   │   │   │   ├── gateway_rules.py
│   │   │   │   └── interface_status_rules.py
│   │   │   └── rule_engine.py       # Orquestador del análisis de red
│   │   ├── parser/                  # Decodificador .pkt (Twofish-EAX) y Parser Cisco IOS
│   │   │   ├── pkt_decoder.py       # Desencriptador binario .pkt/.pka (XOR + Twofish-EAX + zlib)
│   │   │   ├── pkt_parser.py        # Extractor de topología XML de Packet Tracer
│   │   │   └── cisco_ios_parser.py  # Parser de running-config Cisco IOS
│   │   ├── tutor/                   # Servicio de IA con Gemini + fallback heurístico
│   │   ├── sample_labs/             # Laboratorios piloto predefinidos
│   │   └── main.py                  # Entrypoint de FastAPI y montaje estático
│   ├── requirements.txt
│   └── run.py                       # Script de ejecución del servidor
├── frontend/
│   ├── index.html                   # Dashboard interactivo principal
│   ├── css/
│   │   └── style.css                # Estilo moderno oscuro con glassmorphism
│   └── js/
│       ├── app.js                   # Controlador central de la aplicación
│       ├── api.js                   # Cliente HTTP
│       ├── topology_viewer.js       # Renderizado interactivo SVG de topología
│       ├── tutor_chat.js            # Chat socrático con niveles de pista
│       └── diagnostics_panel.js     # Lista de hallazgos técnicos
├── .env.example
└── README.md
```

---

## 🚀 Puesta en Marcha

### 1. Requisitos Previos
* **Python 3.10+** (Probado en Python 3.11)

### 2. Instalación de dependencias
```bash
pip install -r backend/requirements.txt
```

### 3. Configuración de Variables de Entorno (Opcional)
Copia `.env.example` a `.env`:
```bash
cp .env.example .env
```
* Si agregas tu `GEMINI_API_KEY`, NetTutor utilizará el modelo de lenguaje de Google para conversar fluidamente y contextualizar las explicaciones.
* Si **no** agregas clave de API, NetTutor funciona en **modo offline/heurístico**, entregando todas las pistas socráticas y diagnósticos técnicos con las reglas preprogramadas.

* Si Gemini falla, el chat explica el motivo y responde en modo offline.

### 4. Iniciar la Aplicación Web
```bash
python backend/run.py
```
Abre tu navegador en:
👉 **http://localhost:8000**

Documentación interactiva de la API:
👉 **http://localhost:8000/docs**

### 5. Ejecutar las pruebas
```bash
pip install pytest
python -m pytest backend/tests
```

---

## 🔌 Integración con Cisco Packet Tracer

1. **Carga directa de archivos `.pkt` (Ingeniería Inversa Twofish-EAX):**
   - Coloca tus archivos `.pkt` en la carpeta `BANCO DE PRACTICAS/` para que aparezcan automáticamente en el selector superior, o usa el botón **"📂 Subir .PKT"** desde el navegador.
   - NetTutorIA desencripta el archivo binario `.pkt` en memoria (Desofuscación XOR + Twofish-128 EAX con llave `0x89*16` + `zlib`) y reconstruye la topología, enlaces, IPs, VLANs y `running-config`.
2. **Vía IPC en vivo:** En Packet Tracer, activa el servicio en `Extensions > IPC` (puerto por defecto `39000`). NetTutorIA detectará el servicio automáticamente.
3. **Vía `show running-config`:** Haz clic en el botón **"📋 Importar Config"** en la barra superior para pegar la configuración de cualquier switch o router. NetTutorIA parseará las interfaces, subredes, VLANs y enlaces al instante.
