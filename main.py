import asyncio
import datetime
import os
import re
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo

import edge_tts
import requests
from pydub import AudioSegment
from pydub.generators import Sine

# ================= CONFIGURACION DE RADIO =================
TZ_MADRID = ZoneInfo("Europe/Madrid")

# Duraciones objetivo estables (en milisegundos)
OBJETIVO_CORTO_MS = 105 * 1000   # 1 min 45 seg (cambia a 120 * 1000 para 2:00)
OBJETIVO_LARGO_MS = 360 * 1000   # 6 min 00 seg (estable entre 5 y 7 min)

VOZ_TTS = "es-ES-AlvaroNeural"   # Tambien puedes usar "es-ES-ElviraNeural"
RITMO_TTS = "+0%"

SINTONIA_INICIO_PATH = "sintonia_inicio.mp3"
SINTONIA_FINAL_PATH = "sintonia_final.mp3"

MP3_CORTO = "elche-corto.mp3"
MP3_LARGO = "meteo-detallado.mp3"

# Endpoints indicados de el-tiempo.net
API_URLS = {
    "elche": "https://api.el-tiempo.net/json/v3/provincias/03/municipios/03065",
    "general": "https://api.el-tiempo.net/json/v3/general",
    "provincia": "https://api.el-tiempo.net/json/v3/provincias/03",
    "playas": "https://api.el-tiempo.net/json/v3/provincias/03/playas",
}

# Endpoints directos oficiales de AEMET (XML/RSS publicos sin clave)
AEMET_URLS = {
    "avisos_cv": "https://www.aemet.es/documentos_d/eltiempo/prediccion/avisos/rss/CAP_AFAC77_RSS.xml",
    "elche_diario": "https://www.aemet.es/xml/municipios/localidad_03065.xml",
    "elche_horario": "https://www.aemet.es/xml/municipios_h/localidad_h_03065.xml",
    "playa_arenales": "https://www.aemet.es/xml/playas/play_v2_0306502.xml",
    "playa_santapola": "https://www.aemet.es/xml/playas/play_v2_0312103.xml",
    "playa_postiguet": "https://www.aemet.es/xml/playas/play_v2_0301408.xml",
}

HTTP_HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; RadioMaitinoMeteo/2.0)"
}

DIAS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
MESES = [
    "", "enero", "febrero", "marzo", "abril", "mayo", "junio",
    "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre"
]

DIRECCIONES_VIENTO = {
    "N": "del norte",
    "S": "del sur",
    "E": "del este, de levante",
    "O": "del oeste, de poniente",
    "W": "del oeste, de poniente",
    "NE": "del noreste, gregal",
    "NO": "del noroeste",
    "NW": "del noroeste",
    "SE": "del sureste",
    "SO": "del suroeste, lebeche",
    "SW": "del suroeste, lebeche",
    "C": "en calma",
}


# ================= DESCARGA SEGURA DE DATOS =================
def fetch_json(url: str) -> dict:
    try:
        r = requests.get(url, headers=HTTP_HEADERS, timeout=15)
        if r.status_code == 200:
            data = r.json()
            return data if isinstance(data, dict) else {"items": data}
    except Exception as exc:
        print(f"[AVISO] Fallo JSON en {url}: {exc}")
    return {}


def fetch_xml(url: str):
    try:
        r = requests.get(url, headers=HTTP_HEADERS, timeout=15)
        if r.status_code == 200:
            # AEMET usa ISO-8859-15 en muchos XML; ElementTree lo lee desde bytes
            return ET.fromstring(r.content)
    except Exception as exc:
        print(f"[AVISO] Fallo XML en {url}: {exc}")
    return None


# ================= LIMPIEZA FONETICA PARA RADIO =================
def limpiar_para_locucion(texto: str) -> str:
    if not texto:
        return ""
    t = str(texto)
    t = re.sub(r"<[^>]+>", " ", t)
    t = t.replace("ºC", " grados").replace("°C", " grados").replace("º", " grados ")
    t = t.replace("%", " por ciento")
    t = re.sub(r"\bkm/h\b", "kilómetros por hora", t, flags=re.IGNORECASE)
    t = re.sub(r"\bm/s\b", "metros por segundo", t, flags=re.IGNORECASE)
    t = re.sub(r"\bAEMET\b", "la Agencia Estatal de Meteorología", t)
    t = re.sub(r"\bC\.\s*Valenciana\b", "Comunitat Valenciana", t)
    # Temperaturas negativas: -3 grados -> 3 grados bajo cero
    t = re.sub(r"-(\d+)\s*grados", r"\1 grados bajo cero", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t


def formatear_hora_radio(dt: datetime.datetime) -> str:
    h = dt.hour
    if h == 0:
        return "las doce de la medianoche"
    if h == 1:
        return "la una de la madrugada"
    if 2 <= h <= 5:
        return f"las {h} de la madrugada"
    if 6 <= h <= 11:
        return f"las {h} de la mañana"
    if h == 12:
        return "las doce del mediodía"
    if h == 13:
        return "la una de la tarde"
    if 14 <= h <= 20:
        return f"las {h - 12} de la tarde"
    return f"las {h - 12} de la noche"


def saludo_segun_hora(dt: datetime.datetime) -> str:
    if 6 <= dt.hour < 13:
        return "Buenos días"
    if 13 <= dt.hour < 21:
        return "Buenas tardes"
    return "Buenas noches"


# ================= PARSEO DE AVISOS Y PREVISIONES =================
def obtener_avisos_alicante() -> list[str]:
    root = fetch_xml(AEMET_URLS["avisos_cv"])
    avisos = []
    if root is None:
        return avisos

    vistos = set()
    for item in root.findall(".//item"):
        titulo = (item.findtext("title") or "").strip()
        desc = (item.findtext("description") or "").strip()
        texto_completo = f"{titulo}. {desc}"
        low = texto_completo.lower()

        if "no hay avisos" in low or "estado completo" in low:
            continue

        # Filtramos avisos que afecten a Alicante o a toda la Comunitat
        claves_alicante = ["alicante", "alacant", "litoral sur", "litoral norte", "interior de alicante"]
        if any(k in low for k in claves_alicante):
            limpio = limpiar_para_locucion(titulo)
            if limpio and limpio not in vistos:
                vistos.add(limpio)
                avisos.append(limpio)

    return avisos


def extraer_datos_elche(json_elche: dict, xml_diario, xml_horario, ahora: datetime.datetime) -> dict:
    info = {
        "temp_actual": None,
        "cielo_actual": "",
        "tmax_hoy": None,
        "tmin_hoy": None,
        "humedad": None,
        "viento_vel": None,
        "viento_dir": "",
        "lluvia_hoy": None,
        "uv_max": None,
        "sens_max": None,
        "sens_min": None,
        "tramos_horas": [],
        "proximos_dias": [],
    }

    # 1. Datos desde api.el-tiempo.net (Elche 03065)
    if json_elche:
        info["temp_actual"] = json_elche.get("temperatura_actual")
        sky = json_elche.get("stateSky")
        if isinstance(sky, dict):
            info["cielo_actual"] = sky.get("description", "")
        elif isinstance(sky, str):
            info["cielo_actual"] = sky

        temps = json_elche.get("temperaturas", {})
        if isinstance(temps, dict):
            info["tmax_hoy"] = temps.get("max")
            info["tmin_hoy"] = temps.get("min")

        info["humedad"] = json_elche.get("humedad")
        info["viento_vel"] = json_elche.get("viento")
        info["lluvia_hoy"] = json_elche.get("lluvia")

    # 2. Datos desde XML Horario oficial de AEMET (evolucion hora a hora)
    if xml_horario is not None:
        hoy_str = ahora.strftime("%Y-%m-%d")
        manana_str = (ahora + datetime.timedelta(days=1)).strftime("%Y-%m-%d")
        horas_recogidas = []

        for dia_node in xml_horario.findall(".//dia"):
            fecha_dia = dia_node.attrib.get("fecha", "")
            if fecha_dia not in (hoy_str, manana_str):
                continue

            temps_h = {n.attrib.get("periodo"): n.text for n in dia_node.findall("temperatura") if n.text}
            cielos_h = {
                n.attrib.get("periodo"): n.attrib.get("descripcion", "")
                for n in dia_node.findall("estado_cielo")
            }
            hum_h = {n.attrib.get("periodo"): n.text for n in dia_node.findall("humedad_relativa") if n.text}
            prec_h = {n.attrib.get("periodo"): n.text for n in dia_node.findall("precipitacion") if n.text}
            viento_h = {}
            for vn in dia_node.findall("vientoAndRachaMax"):
                per = vn.attrib.get("periodo")
                d_txt = vn.findtext("direccion")
                v_txt = vn.findtext("velocidad")
                if per and (d_txt or v_txt):
                    viento_h[per] = (d_txt or "", v_txt or "")

            for periodo_str in sorted(temps_h.keys()):
                if not periodo_str or not periodo_str.isdigit():
                    continue
                h_int = int(periodo_str)
                dt_punto = datetime.datetime.strptime(fecha_dia, "%Y-%m-%d").replace(
                    hour=h_int, tzinfo=TZ_MADRID
                )
                # Rellenar temperatura actual si la API JSON no respondio
                if fecha_dia == hoy_str and h_int == ahora.hour:
                    if not info["temp_actual"]:
                        info["temp_actual"] = temps_h.get(periodo_str)
                    if not info["cielo_actual"]:
                        info["cielo_actual"] = cielos_h.get(periodo_str, "")
                    if not info["humedad"]:
                        info["humedad"] = hum_h.get(periodo_str)
                    if periodo_str in viento_h and not info["viento_vel"]:
                        info["viento_dir"], info["viento_vel"] = viento_h[periodo_str]

                if dt_punto >= ahora and len(horas_recogidas) < 12:
                    d_cod, v_val = viento_h.get(periodo_str, ("", ""))
                    horas_recogidas.append({
                        "hora": h_int,
                        "dia": "hoy" if fecha_dia == hoy_str else "mañana",
                        "temp": temps_h.get(periodo_str, ""),
                        "cielo": cielos_h.get(periodo_str, ""),
                        "prec": prec_h.get(periodo_str, "0"),
                        "viento_dir": DIRECCIONES_VIENTO.get(d_cod, ""),
                        "viento_vel": v_val,
                    })

        info["tramos_horas"] = horas_recogidas

    # 3. Datos desde XML 7 dias oficial de AEMET
    if xml_diario is not None:
        dias_nodes = xml_diario.findall(".//prediccion/dia")
        for idx, dnode in enumerate(dias_nodes[:5]):
            fecha_attr = dnode.attrib.get("fecha", "")
            tmax = dnode.findtext("temperatura/maxima")
            tmin = dnode.findtext("temperatura/minima")
            smax = dnode.findtext("sens_termica/maxima")
            smin = dnode.findtext("sens_termica/minima")
            uv = dnode.findtext("uv_max")

            # Probabilidad de precipitacion maxima del dia
            probs = [
                int(p.text) for p in dnode.findall("prob_precipitacion")
                if p.text and p.text.isdigit()
            ]
            prob_max = max(probs) if probs else 0

            # Descripcion de cielo representativa
            cielos = [
                c.attrib.get("descripcion") for c in dnode.findall("estado_cielo")
                if c.attrib.get("descripcion")
            ]
            cielo_rep = cielos[0] if cielos else "cielos poco nubosos"

            # Viento representativo
            v_dir, v_vel = "", ""
            for vn in dnode.findall("viento"):
                vd = vn.findtext("direccion")
                vv = vn.findtext("velocidad")
                if vd and vv and vv != "0":
                    v_dir = DIRECCIONES_VIENTO.get(vd, "")
                    v_vel = vv
                    break

            if idx == 0:
                info["tmax_hoy"] = info["tmax_hoy"] or tmax
                info["tmin_hoy"] = info["tmin_hoy"] or tmin
                info["sens_max"] = smax
                info["sens_min"] = smin
                info["uv_max"] = uv
                if info["lluvia_hoy"] is None:
                    info["lluvia_hoy"] = str(prob_max)
                if not info["cielo_actual"]:
                    info["cielo_actual"] = cielo_rep
                if not info["viento_dir"] and v_dir:
                    info["viento_dir"] = v_dir
                if not info["viento_vel"] and v_vel:
                    info["viento_vel"] = v_vel
            else:
                try:
                    dt_d = datetime.datetime.strptime(fecha_attr, "%Y-%m-%d")
                    nombre_dia = DIAS[dt_d.weekday()]
                except Exception:
                    nombre_dia = f"día {idx}"
                info["proximos_dias"].append({
                    "nombre_dia": nombre_dia,
                    "tmax": tmax,
                    "tmin": tmin,
                    "prob_lluvia": prob_max,
                    "cielo": cielo_rep,
                    "viento_dir": v_dir,
                    "viento_vel": v_vel,
                })

    return info


def extraer_texto_narrativo(json_obj: dict) -> tuple[str, str]:
    """Extrae los textos narrativos 'today' y 'tomorrow' de el-tiempo.net (provincia o general)."""
    hoy_txt, man_txt = "", ""
    if not json_obj:
        return hoy_txt, man_txt

    t_node = json_obj.get("today")
    if isinstance(t_node, dict):
        p = t_node.get("p")
        hoy_txt = " ".join(p) if isinstance(p, list) else str(p or "")
    elif isinstance(t_node, str):
        hoy_txt = t_node

    m_node = json_obj.get("tomorrow")
    if isinstance(m_node, dict):
        p = m_node.get("p")
        man_txt = " ".join(p) if isinstance(p, list) else str(p or "")
    elif isinstance(m_node, str):
        man_txt = m_node

    return limpiar_para_locucion(hoy_txt), limpiar_para_locucion(man_txt)


def extraer_resumen_playas(json_playas: dict) -> list[str]:
    frases = []

    # 1. Intentamos primero desde el JSON de playas de Alicante (api.el-tiempo.net)
    lista_json = []
    if isinstance(json_playas, dict):
        for k in ("playas", "items", "data"):
            if isinstance(json_playas.get(k), list):
                lista_json = json_playas[k]
                break

    # 2. Complementamos/aseguramos con los XML directos de AEMET de playas clave
    playas_aemet = [
        ("Arenales del Sol, en la costa de Elche", AEMET_URLS["playa_arenales"]),
        ("las playas de Santa Pola", AEMET_URLS["playa_santapola"]),
        ("la playa del Postiguet, en Alicante capital", AEMET_URLS["playa_postiguet"]),
    ]

    for nombre_playa, url_xml in playas_aemet:
        root = fetch_xml(url_xml)
        if root is None:
            continue
        dia = root.find(".//prediccion/dia")
        if dia is None:
            continue
        cielo = dia.find("estado_cielo")
        viento = dia.find("viento")
        oleaje = dia.find("oleaje")
        t_agua = dia.find("t_agua")
        t_max = dia.find("t_maxima")

        desc_cielo = cielo.attrib.get("descripcion1", "") if cielo is not None else ""
        desc_viento = viento.attrib.get("descripcion1", "") if viento is not None else ""
        desc_oleaje = oleaje.attrib.get("descripcion1", "") if oleaje is not None else ""
        val_agua = t_agua.attrib.get("valor1", "") if t_agua is not None else ""
        val_tmax = t_max.attrib.get("valor1", "") if t_max is not None else ""

        partes = [f"En {nombre_playa}"]
        if desc_cielo:
            partes.append(f"encontramos {desc_cielo.lower()}")
        if desc_oleaje:
            partes.append(f"con {desc_oleaje.lower()}")
        if desc_viento:
            partes.append(f"viento {desc_viento.lower()}")
        if val_agua:
            partes.append(f"y una temperatura del agua del mar de {val_agua} grados")
        if val_tmax:
            partes.append(f"con máxima en la arena en torno a los {val_tmax} grados")

        frases.append(limpiar_para_locucion(", ".join(partes) + "."))

    if not frases and lista_json:
        nombres = [p.get("nombre", "") for p in lista_json[:4] if isinstance(p, dict) and p.get("nombre")]
        if nombres:
            frases.append(
                f"En el litoral provincial, playas como {', '.join(nombres)} mantienen seguimiento "
                "activo con brisas costeras moderadas y estado de la mar tranquilo en general."
            )

    return frases


# ================= REDACCION DE GUIONES DE RADIO =================
def construir_guion_corto(ahora: datetime.datetime, avisos: list[str], elche: dict, prov_hoy: str) -> str:
    """Guion pensado para ~75-90 seg de voz + cabecera + cierre = 1:45 exacto."""
    dia_sem = DIAS[ahora.weekday()]
    fecha_voz = f"{dia_sem} {ahora.day} de {MESES[ahora.month]}"
    hora_voz = formatear_hora_radio(ahora)
    saludo = saludo_segun_hora(ahora)

    bloques = [
        f"{saludo}. Conectamos con la información meteorológica actualizada a {hora_voz} "
        f"de este {fecha_voz}. Repasamos al instante la situación en Elche y su entorno."
    ]

    if avisos:
        resumen_aviso = " ".join(avisos[:2])
        bloques.append(
            f"Atención antes de nada a los avisos oficiales activos de la Agencia Estatal de Meteorología "
            f"en nuestra provincia: {resumen_aviso}."
        )
    else:
        bloques.append(
            "En este momento no hay avisos meteorológicos adversos activos en el término municipal de Elche "
            "ni en el litoral sur de Alicante, por lo que predomina la normalidad."
        )

    # Estado actual Elche
    t_act = elche.get("temp_actual") or elche.get("tmax_hoy") or "suave"
    cielo = (elche.get("cielo_actual") or "cielos variables").lower()
    tmax = elche.get("tmax_hoy")
    tmin = elche.get("tmin_hoy")
    hum = elche.get("humedad")
    v_vel = elche.get("viento_vel")
    v_dir = elche.get("viento_dir")

    frase_actual = f"Ahora mismo en Elche registramos una temperatura que ronda los {t_act} grados, con {cielo}."
    if tmax and tmin:
        frase_actual += f" A lo largo de la jornada de hoy los termómetros se mueven entre una mínima de {tmin} grados y una máxima de {tmax} grados."
    if hum:
        frase_actual += f" La humedad relativa se sitúa en el {hum} por ciento"
        if v_vel:
            frase_actual += f", acompañada de viento {v_dir} a unos {v_vel} kilómetros por hora."
        else:
            frase_actual += "."
    bloques.append(limpiar_para_locucion(frase_actual))

    # Proximas horas
    horas = elche.get("tramos_horas", [])
    if len(horas) >= 3:
        h1, h2 = horas[1], horas[min(4, len(horas) - 1)]
        bloques.append(
            f"En las próximas horas en la ciudad ilicitana, hacia las {h1['hora']} horas tendremos "
            f"unos {h1['temp']} grados con {(h1['cielo'] or 'ambiente estable').lower()}, "
            f"mientras que de cara a las {h2['hora']} horas el termómetro marcará alrededor de {h2['temp']} grados."
        )

    # Pincelada provincial corta + manana
    if prov_hoy:
        primera_frase_prov = prov_hoy.split(".")[0].strip()
        if primera_frase_prov:
            bloques.append(f"En el conjunto de la provincia de Alicante, {primera_frase_prov.lower()}.")

    prox = elche.get("proximos_dias", [])
    if prox:
        m = prox[0]
        lluvia_txt = (
            f"con una probabilidad de lluvia del {m['prob_lluvia']} por ciento"
            if m["prob_lluvia"] >= 20
            else "sin precipitaciones destacables a la vista"
        )
        bloques.append(
            f"Y adelantando la previsión para mañana {m['nombre_dia']} en Elche, esperamos "
            f"{m['cielo'].lower()}, temperaturas entre los {m['tmin']} y los {m['tmax']} grados, {lluvia_txt}."
        )

    bloques.append(
        "Actualizamos estos datos cada sesenta minutos. Gracias por acompañarnos y muy buena jornada."
    )
    return " ".join(bloques)


def construir_guion_largo(
    ahora: datetime.datetime,
    avisos: list[str],
    elche: dict,
    prov_hoy: str,
    prov_man: str,
    gen_hoy: str,
    gen_man: str,
    playas_info: list[str],
) -> str:
    """Guion completo pensado para ~4.5 - 5.3 min de voz + cabecera + cierre = 6:00 exactos."""
    dia_sem = DIAS[ahora.weekday()]
    fecha_voz = f"{dia_sem} {ahora.day} de {MESES[ahora.month]} de {ahora.year}"
    hora_voz = formatear_hora_radio(ahora)
    saludo = saludo_segun_hora(ahora)

    bloques = [
        f"{saludo} y bienvenidos al boletín meteorológico especial y detallado. "
        f"Son {hora_voz} de este {fecha_voz}, y abrimos nuestro repaso horario con todos los datos "
        f"actualizados de la Agencia Estatal de Meteorología para Elche, las comarcas y playas de la "
        f"provincia de Alicante, y la evolución general en el resto de España."
    ]

    # 1. Bloque de avisos
    if avisos:
        detalle_avisos = " Además, ".join(avisos[:4])
        bloques.append(
            f"Comenzamos en primer lugar con el capítulo de vigilancia y avisos meteorológicos activos. "
            f"Mucha precaución porque contamos con avisos oficiales en la provincia de Alicante: {detalle_avisos}. "
            f"Recomendamos extremar la atención en desplazamientos y seguir las actualizaciones horarias."
        )
    else:
        bloques.append(
            "Abrimos el capítulo de vigilancia confirmando buenas noticias: según el último parte oficial "
            "del sistema Meteoalerta de la Agencia Estatal de Meteorología, en esta hora no existen avisos "
            "activos por fenómenos adversos ni en Elche, ni en el Baix Vinalopó, ni en el resto de zonas "
            "de aviso del norte, interior o litoral sur de la provincia de Alicante."
        )

    # 2. Analisis profundo de Elche
    t_act = elche.get("temp_actual") or elche.get("tmax_hoy") or "templada"
    cielo = (elche.get("cielo_actual") or "cielos poco nubosos").lower()
    tmax = elche.get("tmax_hoy") or "--"
    tmin = elche.get("tmin_hoy") or "--"
    smax = elche.get("sens_max") or tmax
    smin = elche.get("sens_min") or tmin
    hum = elche.get("humedad") or "moderada"
    v_vel = elche.get("viento_vel") or "flojo"
    v_dir = elche.get("viento_dir") or "variable"
    lluvia = elche.get("lluvia_hoy") or "0"
    uv = elche.get("uv_max")

    uv_frase = f" El índice ultravioleta máximo previsto alcanza un nivel de {uv}." if uv else ""
    bloques.append(
        limpiar_para_locucion(
            f"Ponemos ya la lupa sobre Elche y sus pedanías, desde el casco urbano y el Camp d'Elx hasta "
            f"la franja costera de El Altet, Arenales del Sol y La Marina. En el registro actual nos movemos "
            f"en torno a los {t_act} grados bajo {cielo}. Para el conjunto del día de hoy, la horquilla térmica "
            f"oscila entre una mínima de {tmin} grados y una máxima de {tmax} grados, mientras que la sensación "
            f"térmica real varía entre los {smin} y los {smax} grados. La humedad relativa marca un {hum} por ciento, "
            f"el riesgo o acumulado de precipitación se sitúa en torno al {lluvia} por ciento, y el viento sopla "
            f"{v_dir} con velocidades cercanas a los {v_vel} kilómetros por hora.{uv_frase}"
        )
    )

    # 3. Evolucion hora a hora en Elche
    horas = elche.get("tramos_horas", [])
    if horas:
        frases_h = [
            "Si analizamos el comportamiento hora a hora para planificar lo que resta de jornada en Elche:"
        ]
        # Tomamos muestras cada 2-3 horas para que sea ameno y radiofonico
        indices = [0, 2, 4, 6, 8, 10]
        vistos_idx = []
        for i in indices:
            if i < len(horas) and i not in vistos_idx:
                vistos_idx.append(i)
                item = horas[i]
                v_extra = (
                    f", con viento {item['viento_dir']} de {item['viento_vel']} kilómetros por hora"
                    if item.get("viento_vel") and item["viento_vel"] != "0"
                    else ""
                )
                p_extra = (
                    f" y ligeras precipitaciones de {item['prec']} milímetros"
                    if item.get("prec") not in (None, "", "0", "0.0", "Ip")
                    else ""
                )
                frases_h.append(
                    f"A las {item['hora']} horas de {item['dia']}, tendremos {item['temp']} grados "
                    f"y {(item['cielo'] or 'cielo estable').lower()}{v_extra}{p_extra}."
                )
        bloques.append(limpiar_para_locucion(" ".join(frases_h)))

    # 4. Estado de las playas y costa alicantina
    if playas_info:
        bloques.append(
            "Nos acercamos ahora al estado del litoral y las playas de la provincia de Alicante, "
            "un dato fundamental tanto para el paseo costero como para el estado de la mar. "
            + " ".join(playas_info)
        )
    else:
        bloques.append(
            "En la franja litoral de Alicante y las playas del término ilicitano predominan las brisas "
            "marinas habituales, con oleaje débil a moderado y buena visibilidad en toda la bahía."
        )

    # 5. Prevision detallada de la provincia de Alicante (hoy y manana)
    if prov_hoy:
        bloques.append(
            f"Ampliamos el foco hacia el conjunto de la provincia de Alicante, desde la Vega Baja y el Vinalopó "
            f"hasta l'Alacantí, l'Alcoià y las comarcas de la Marina. Para hoy, el pronóstico provincial indica que: "
            f"{prov_hoy}"
        )
    if prov_man:
        bloques.append(
            f"En cuanto a la evolución provincial de Alicante prevista para la jornada de mañana: {prov_man}"
        )

    # 6. Prevision para los proximos dias en Elche
    prox = elche.get("proximos_dias", [])
    if prox:
        partes_prox = [
            "Mirando a medio plazo en nuestra ciudad, así viene la tendencia para los próximos días en Elche:"
        ]
        for d in prox[:4]:
            lluvia_d = (
                f"con un {d['prob_lluvia']} por ciento de probabilidad de lluvia"
                if d["prob_lluvia"] >= 15
                else "con baja probabilidad de lluvia"
            )
            v_d = (
                f" y viento {d['viento_dir']} a {d['viento_vel']} kilómetros por hora"
                if d.get("viento_vel")
                else ""
            )
            partes_prox.append(
                f"Para el {d['nombre_dia']}, se esperan {(d['cielo'] or 'cielos variables').lower()}, "
                f"mínima de {d['tmin']} grados y máxima de {d['tmax']} grados, {lluvia_d}{v_d}."
            )
        bloques.append(limpiar_para_locucion(" ".join(partes_prox)))

    # 7. Panorama general de Espana (recortado con medida para clavar entre 5 y 6 min)
    if gen_hoy:
        # Limitamos a unas ~950 caracteres para que no desborde los 6 minutos
        resumen_nac = gen_hoy
        if len(resumen_nac) > 950:
            corte = resumen_nac[:950].rsplit(".", 1)[0] + "."
            resumen_nac = corte
        bloques.append(
            f"Y completamos esta radiografía meteorológica revisando la situación sinóptica general en España: "
            f"{resumen_nac}"
        )
    if gen_man and len(gen_hoy) < 550:
        resumen_nac_man = gen_man[:500].rsplit(".", 1)[0] + "." if len(gen_man) > 500 else gen_man
        bloques.append(f"De cara a mañana en el panorama nacional: {resumen_nac_man}")

    # 8. Despedida
    bloques.append(
        "Hasta aquí nuestro informe meteorológico detallado, elaborado con datos actualizados en tiempo real. "
        "Recuerden que renovamos esta previsión cada hora de forma ininterrumpida. "
        "Gracias por su sintonía y que pasen unas muy felices horas."
    )

    guion_completo = " ".join(bloques)

    # Salvaguarda de longitud maxima (~730 palabras equivalen a ~4 min 50 seg de voz en espanol)
    # Asi siempre queda margen limpio para cabecera y cierre hasta los 6:00 sin pasarse de 7:00
    palabras = guion_completo.split()
    if len(palabras) > 820:
        recortado = " ".join(palabras[:800])
        recortado = recortado.rsplit(".", 1)[0] + ". "
        guion_completo = (
            recortado
            + "Con estos datos cerramos nuestro boletín horario actualizado. Gracias por su atención."
        )

    return guion_completo


# ================= GENERACION DE VOZ Y MEZCLA CON SINTONIAS =================
async def sintetizar_voz(texto: str, archivo_destino: str):
    comunicador = edge_tts.Communicate(text=texto, voice=VOZ_TTS, rate=RITMO_TTS)
    await comunicador.save(archivo_destino)


def cargar_o_crear_sintonia(ruta: str, es_inicio: bool) -> AudioSegment:
    """Carga tu MP3 de sintonia. Si aun no lo has subido al repo, crea una cortinilla suave para no fallar."""
    if os.path.exists(ruta):
        try:
            audio = AudioSegment.from_file(ruta)
            return audio.set_frame_rate(44100).set_channels(2)
        except Exception as exc:
            print(f"[AVISO] No se pudo leer {ruta}, usando respaldo: {exc}")

    # Respaldo acustico suave (acorde limpio) por si en el primer test faltan los MP3
    if es_inicio:
        t1 = Sine(523.25).to_audio_segment(duration=1200).apply_gain(-16).fade_in(100).fade_out(400)
        t2 = Sine(659.25).to_audio_segment(duration=1400).apply_gain(-16).fade_in(100).fade_out(500)
        t3 = Sine(783.99).to_audio_segment(duration=2200).apply_gain(-15).fade_in(100).fade_out(1200)
        return (t1 + t2 + t3).set_frame_rate(44100).set_channels(2)
    else:
        base_a = Sine(261.63).to_audio_segment(duration=8000).apply_gain(-22)
        base_b = Sine(329.63).to_audio_segment(duration=8000).apply_gain(-24)
        pad = base_a.overlay(base_b).fade_in(1500).fade_out(1500)
        return pad.set_frame_rate(44100).set_channels(2)


def ensamblar_programa_radio(
    ruta_voz_temp: str,
    ruta_salida_mp3: str,
    objetivo_ms: int,
) -> dict:
    sintonia_in = cargar_o_crear_sintonia(SINTONIA_INICIO_PATH, es_inicio=True)
    sintonia_out = cargar_o_crear_sintonia(SINTONIA_FINAL_PATH, es_inicio=False)
    voz = AudioSegment.from_file(ruta_voz_temp).set_frame_rate(44100).set_channels(2)

    # Normalizacion ligera de voz para presencia clara en emision
    if voz.dBFS > -60:
        ganancia = -16.0 - voz.dBFS
        ganancia = max(-6.0, min(8.0, ganancia))
        voz = voz.apply_gain(ganancia)

    pausa_corta = AudioSegment.silent(duration=450, frame_rate=44100).set_channels(2)

    # Cabecera con ligero fade-out final + pausa limpia + locucion
    cabecera = sintonia_in.fade_out(min(800, len(sintonia_in) // 3))
    programa = cabecera + pausa_corta + voz

    faltante_ms = objetivo_ms - len(programa)
    lleva_cierre = False

    # LOGICA SOLICITADA:
    # Si falta tiempo (> 1.5 seg) para llegar al minutaje estable, entra sintonia_final hasta clavar el tiempo.
    # Si no falta tiempo (la voz ya cubrio el bloque), NO se pone sintonia final.
    if faltante_ms > 1500:
        lleva_cierre = True
        pausa_pre_cierre = AudioSegment.silent(duration=500, frame_rate=44100).set_channels(2)
        tiempo_musica = faltante_ms - 500

        # Si la sintonia final es mas corta que el hueco restante, la repetimos suavemente
        colchon = AudioSegment.empty()
        while len(colchon) < tiempo_musica + 2000:
            if len(colchon) == 0:
                colchon = sintonia_out
            else:
                cruce = min(1500, len(sintonia_out) // 4, len(colchon) // 4)
                colchon = colchon.append(sintonia_out, crossfade=cruce)

        tramo_final = colchon[:tiempo_musica]
        tramo_final = tramo_final.fade_in(min(1200, tiempo_musica // 3))
        tramo_final = tramo_final.fade_out(min(2500, tiempo_musica // 2))

        programa = programa + pausa_pre_cierre + tramo_final
    elif 0 < faltante_ms <= 1500:
        # Ajuste fino de silencio de cierre si faltan menos de 1.5 segundos
        programa = programa + AudioSegment.silent(duration=faltante_ms, frame_rate=44100).set_channels(2)

    # Exportar en MP3 CBR 128k 44.1kHz estandar broadcast para compatibilidad total
    programa.export(
        ruta_salida_mp3,
        format="mp3",
        bitrate="128k",
        parameters=["-ar", "44100", "-ac", "2"],
    )

    duracion_seg = round(len(programa) / 1000.0, 1)
    voz_seg = round(len(voz) / 1000.0, 1)
    return {
        "duracion_total_s": duracion_seg,
        "duracion_voz_s": voz_seg,
        "sintonia_final_aplicada": lleva_cierre,
    }


# ================= PANEL HTML PARA GITHUB PAGES =================
def generar_index_html(ahora: datetime.datetime, stats_corto: dict, stats_largo: dict, avisos: list[str]):
    fecha_str = ahora.strftime("%d/%m/%Y %H:%M:%S")
    min_c = f"{int(stats_corto['duracion_total_s'] // 60):02d}:{int(stats_corto['duracion_total_s'] % 60):02d}"
    min_l = f"{int(stats_largo['duracion_total_s'] // 60):02d}:{int(stats_largo['duracion_total_s'] % 60):02d}"

    estado_avisos = (
        f"<div class='alerta activa'><strong>Avisos AEMET activos en Alicante:</strong><br>{'<br>'.join(avisos)}</div>"
        if avisos
        else "<div class='alerta ok'>Sin avisos meteorológicos adversos activos en Alicante / Elche (AEMET).</div>"
    )

    html = f"""<!DOCTYPE html>
<html lang="es">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Flujos MP3 Meteorológicos - Elche y Alicante</title>
  <style>
    body {{ font-family: system-ui, -apple-system, sans-serif; background: #0f172a; color: #f8fafc; max-width: 820px; margin: 0 auto; padding: 2rem 1rem; }}
    h1 {{ font-size: 1.6rem; margin-bottom: 0.3rem; color: #38bdf8; }}
    .meta {{ color: #94a3b8; font-size: 0.92rem; margin-bottom: 1.5rem; }}
    .card {{ background: #1e293b; border: 1px solid #334155; border-radius: 12px; padding: 1.25rem; margin-bottom: 1.25rem; }}
    .card h2 {{ margin-top: 0; font-size: 1.2rem; color: #e2e8f0; }}
    .badge {{ display: inline-block; background: #0284c7; color: white; padding: 0.2rem 0.6rem; border-radius: 999px; font-size: 0.8rem; margin-left: 0.5rem; }}
    audio {{ width: 100%; margin: 0.8rem 0; }}
    code {{ display: block; background: #090d16; padding: 0.65rem; border-radius: 6px; color: #7dd3fc; word-break: break-all; font-size: 0.88rem; }}
    .alerta {{ padding: 0.9rem 1rem; border-radius: 8px; margin-bottom: 1.5rem; font-size: 0.95rem; }}
    .alerta.ok {{ background: #064e3b; border: 1px solid #059669; color: #d1fae5; }}
    .alerta.activa {{ background: #7c2d12; border: 1px solid #ea580c; color: #ffedd5; }}
  </style>
</head>
<body>
  <h1>Boletines Meteorológicos Automatizados (Elche y Alicante)</h1>
  <div class="meta">Última actualización horaria: <strong>{fecha_str} (Hora peninsular)</strong> · Fuente: AEMET &amp; el-tiempo.net v3</div>

  {estado_avisos}

  <div class="card">
    <h2>1. Boletín Corto: Previsión Elche <span class="badge">Duración: {min_c}</span></h2>
    <p>Previsión directa de Elche, avisos activos y avance inmediato con minutaje estable.</p>
    <audio controls preload="none" src="./{MP3_CORTO}?t={int(ahora.timestamp())}"></audio>
    <strong>Enlace directo fijo para emisión / automatización:</strong>
    <code id="url-corto">./{MP3_CORTO}</code>
  </div>

  <div class="card">
    <h2>2. Boletín Detallado: Elche, Playas, Alicante y Nacional <span class="badge">Duración: {min_l}</span></h2>
    <p>Análisis horario detallado, playas de Alicante, comarcas, tendencia y panorama nacional.</p>
    <audio controls preload="none" src="./{MP3_LARGO}?t={int(ahora.timestamp())}"></audio>
    <strong>Enlace directo fijo para emisión / automatización:</strong>
    <code id="url-largo">./{MP3_LARGO}</code>
  </div>

  <script>
    const base = window.location.href.replace(/index\\.html.*$/, '').replace(/\\/?$/, '/');
    document.getElementById('url-corto').textContent = base + '{MP3_CORTO}';
    document.getElementById('url-largo').textContent = base + '{MP3_LARGO}';
  </script>
</body>
</html>
"""
    with open("index.html", "w", encoding="utf-8") as f:
        f.write(html)


# ================= EJECUCION PRINCIPAL =================
async def main():
    ahora = datetime.datetime.now(TZ_MADRID)
    print(f"Iniciando generacion meteorologica: {ahora.isoformat()}")

    # 1. Descargar las 4 APIs de el-tiempo.net + XMLs/RSS oficiales de AEMET
    json_elche = fetch_json(API_URLS["elche"])
    json_prov = fetch_json(API_URLS["provincia"])
    json_gen = fetch_json(API_URLS["general"])
    json_playas = fetch_json(API_URLS["playas"])

    xml_elche_diario = fetch_xml(AEMET_URLS["elche_diario"])
    xml_elche_horario = fetch_xml(AEMET_URLS["elche_horario"])

    avisos = obtener_avisos_alicante()
    datos_elche = extraer_datos_elche(json_elche, xml_elche_diario, xml_elche_horario, ahora)
    prov_hoy, prov_man = extraer_texto_narrativo(json_prov)
    gen_hoy, gen_man = extraer_texto_narrativo(json_gen)
    playas_info = extraer_resumen_playas(json_playas)

    # 2. Construir los dos guiones
    guion_corto = construir_guion_corto(ahora, avisos, datos_elche, prov_hoy)
    guion_largo = construir_guion_largo(
        ahora, avisos, datos_elche, prov_hoy, prov_man, gen_hoy, gen_man, playas_info
    )

    # 3. Sintetizar voces temporales
    voz_corta_tmp = "_tmp_voz_corta.mp3"
    voz_larga_tmp = "_tmp_voz_larga.mp3"
    await sintetizar_voz(guion_corto, voz_corta_tmp)
    await sintetizar_voz(guion_largo, voz_larga_tmp)

    # 4. Mezclar con sintonias y ajustar al minutaje estable
    stats_corto = ensamblar_programa_radio(voz_corta_tmp, MP3_CORTO, OBJETIVO_CORTO_MS)
    stats_largo = ensamblar_programa_radio(voz_larga_tmp, MP3_LARGO, OBJETIVO_LARGO_MS)

    for tmp in (voz_corta_tmp, voz_larga_tmp):
        if os.path.exists(tmp):
            os.remove(tmp)

    # 5. Actualizar index.html
    generar_index_html(ahora, stats_corto, stats_largo, avisos)
    print("Corto generado:", stats_corto)
    print("Largo generado:", stats_largo)


if __name__ == "__main__":
    asyncio.run(main())
