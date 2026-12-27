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

# ================= CONFIGURACION GENERAL =================
TZ_MADRID = ZoneInfo("Europe/Madrid")

# Duraciones fijas objetivo (milisegundos)
OBJETIVO_CORTO_MS = 105 * 1000   # 1 min 45 seg
OBJETIVO_LARGO_MS = 360 * 1000   # 6 min 00 seg

# Voz formal de boletin informativo en castellano de Espana
VOZ_TTS = "es-ES-AlvaroNeural"
RITMO_TTS = "-3%"  # Ligera pausa editorial para sonar mas elegante y natural

# Busqueda flexible de sintonias (soporta .mp4, .mp3, .m4a, .wav)
CANDIDATOS_INICIO = [
    "sintonia_inicio.mp4", "sintonia_inicio.mp3", "sintonia_inicio.m4a", "sintonia_inicio.wav",
    "cabecera.mp4", "cabecera.mp3", "inicio.mp4", "inicio.mp3"
]
CANDIDATOS_FINAL = [
    "sintonia_final.mp4", "sintonia_final.mp3", "sintonia_final.m4a", "sintonia_final.wav",
    "cierre.mp4", "cierre.mp3", "final.mp4", "final.mp3", "sintonia.mp4", "sintonia.mp3"
]

MP3_CORTO = "elche-corto.mp3"
MP3_LARGO = "meteo-detallado.mp3"

API_URLS = {
    "elche": "https://api.el-tiempo.net/json/v3/provincias/03/municipios/03065",
    "general": "https://api.el-tiempo.net/json/v3/general",
    "provincia": "https://api.el-tiempo.net/json/v3/provincias/03",
    "playas": "https://api.el-tiempo.net/json/v3/provincias/03/playas",
}

AEMET_URLS = {
    "avisos_cv": "https://www.aemet.es/documentos_d/eltiempo/prediccion/avisos/rss/CAP_AFAC77_RSS.xml",
    "elche_diario": "https://www.aemet.es/xml/municipios/localidad_03065.xml",
    "elche_horario": "https://www.aemet.es/xml/municipios_h/localidad_h_03065.xml",
    "playa_arenales": "https://www.aemet.es/xml/playas/play_v2_0306502.xml",
    "playa_santapola": "https://www.aemet.es/xml/playas/play_v2_0312103.xml",
    "playa_postiguet": "https://www.aemet.es/xml/playas/play_v2_0301408.xml",
}

HTTP_HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; BoletinMeteoRadio/3.0)"
}

DIAS_SEMANA = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
MESES = [
    "", "enero", "febrero", "marzo", "abril", "mayo", "junio",
    "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre"
]

DIRECCIONES_VIENTO = {
    "N": "de componente norte",
    "S": "de componente sur",
    "E": "de componente este, levante",
    "O": "de componente oeste, poniente",
    "W": "de componente oeste, poniente",
    "NE": "del noreste, gregal",
    "NO": "del noroeste",
    "NW": "del noroeste",
    "SE": "del sureste",
    "SO": "del suroeste, lebeche",
    "SW": "del suroeste, lebeche",
    "C": "en calma",
}


# ================= UTILIDADES DE FECHA Y HORA EXACTAS =================
def obtener_reloj_boletin() -> datetime.datetime:
    """Obtiene la hora local de Espana y ajusta al boletin horario correspondiente."""
    ahora = datetime.datetime.now(TZ_MADRID)
    # Si el cron de las :00 arranca a las 09:59 o 10:03, fijamos la hora en punto mas cercana
    if ahora.minute >= 55:
        ahora = (ahora + datetime.timedelta(hours=1)).replace(minute=0, second=0, microsecond=0)
    return ahora


def etiqueta_fecha_completa(fecha: datetime.date, incluir_mes: bool = True) -> str:
    """Devuelve por ejemplo: 'lunes 28 de diciembre' o 'martes 29'."""
    nombre_dia = DIAS_SEMANA[fecha.weekday()]
    dia_txt = "uno" if fecha.day == 1 else str(fecha.day)
    if incluir_mes:
        return f"{nombre_dia} {dia_txt} de {MESES[fecha.month]}"
    return f"{nombre_dia} {dia_txt}"


def locucion_hora_en_punto(hora_24: int) -> str:
    """Convierte 0-23 en expresion radiofonica natural."""
    h = hora_24 % 24
    nombres = {
        0: "las doce de la medianoche",
        1: "la una de la madrugada",
        2: "las dos de la madrugada",
        3: "las tres de la madrugada",
        4: "las cuatro de la madrugada",
        5: "las cinco de la madrugada",
        6: "las seis de la mañana",
        7: "las siete de la mañana",
        8: "las ocho de la mañana",
        9: "las nueve de la mañana",
        10: "las diez de la mañana",
        11: "las once de la mañana",
        12: "las doce del mediodía",
        13: "la una de la tarde",
        14: "las dos de la tarde",
        15: "las tres de la tarde",
        16: "las cuatro de la tarde",
        17: "las cinco de la tarde",
        18: "las seis de la tarde",
        19: "las siete de la tarde",
        20: "las ocho de la tarde",
        21: "las nueve de la noche",
        22: "las diez de la noche",
        23: "las once de la noche",
    }
    return nombres.get(h, f"las {h} horas")


def saludo_formal(hora_24: int) -> str:
    if 6 <= hora_24 < 13:
        return "Muy buenos días"
    if 13 <= hora_24 < 21:
        return "Muy buenas tardes"
    return "Muy buenas noches"


# ================= DESCARGA Y LIMPIEZA FONETICA =================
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
            return ET.fromstring(r.content)
    except Exception as exc:
        print(f"[AVISO] Fallo XML en {url}: {exc}")
    return None


def pulir_locucion(texto: str) -> str:
    if not texto:
        return ""
    t = str(texto)
    t = re.sub(r"<[^>]+>", " ", t)
    t = t.replace("ºC", " grados").replace("°C", " grados").replace("º", " grados ")
    t = t.replace("%", " por ciento")
    t = re.sub(r"\bkm/h\b", "kilómetros por hora", t, flags=re.IGNORECASE)
    t = re.sub(r"\bm/s\b", "metros por segundo", t, flags=re.IGNORECASE)
    t = re.sub(r"\bAEMET\b", "la Agencia Estatal de Meteorología", t)
    t = re.sub(r"\bC\.\s*Valenciana\b", "la Comunitat Valenciana", t)
    t = re.sub(r"-(\d+)\s*grados", r"\1 grados bajo cero", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t


# ================= EXTRACCION RIGUROSA POR FECHA CALENDARIO =================
def obtener_avisos_alicante() -> list[str]:
    root = fetch_xml(AEMET_URLS["avisos_cv"])
    avisos = []
    if root is None:
        return avisos

    vistos = set()
    for item in root.findall(".//item"):
        titulo = (item.findtext("title") or "").strip()
        desc = (item.findtext("description") or "").strip()
        low = f"{titulo} {desc}".lower()

        if "no hay avisos" in low or "estado completo" in low:
            continue

        claves = ["alicante", "alacant", "litoral sur", "litoral norte", "interior de alicante"]
        if any(k in low for k in claves):
            limpio = pulir_locucion(titulo)
            if limpio and limpio not in vistos:
                vistos.add(limpio)
                avisos.append(limpio)
    return avisos


def extraer_datos_elche(json_elche: dict, xml_diario, xml_horario, ahora: datetime.datetime) -> dict:
    fecha_hoy = ahora.date()
    fecha_manana = fecha_hoy + datetime.timedelta(days=1)
    hoy_iso = fecha_hoy.strftime("%Y-%m-%d")
    manana_iso = fecha_manana.strftime("%Y-%m-%d")

    info = {
        "temp_actual": None,
        "cielo_actual": "",
        "tmax_hoy": None,
        "tmin_hoy": None,
        "humedad": None,
        "viento_vel": None,
        "viento_dir": "",
        "prob_lluvia_hoy": 0,
        "uv_max": None,
        "sens_max": None,
        "sens_min": None,
        "tramos_horas": [],
        "manana": None,
        "siguientes_dias": [],
    }

    # 1. API JSON Elche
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
        lluvia_raw = str(json_elche.get("lluvia") or "0")
        if lluvia_raw.isdigit():
            info["prob_lluvia_hoy"] = int(lluvia_raw)

    # 2. XML Horario AEMET (comparando fecha exacta YYYY-MM-DD y hora real)
    if xml_horario is not None:
        tramos = []
        for dia_node in xml_horario.findall(".//dia"):
            f_str = dia_node.attrib.get("fecha", "")
            if f_str not in (hoy_iso, manana_iso):
                continue

            f_date = datetime.date.fromisoformat(f_str)
            temps_h = {n.attrib.get("periodo"): n.text for n in dia_node.findall("temperatura") if n.text}
            cielos_h = {n.attrib.get("periodo"): n.attrib.get("descripcion", "") for n in dia_node.findall("estado_cielo")}
            hum_h = {n.attrib.get("periodo"): n.text for n in dia_node.findall("humedad_relativa") if n.text}
            prec_h = {n.attrib.get("periodo"): n.text for n in dia_node.findall("precipitacion") if n.text}
            viento_h = {}
            for vn in dia_node.findall("vientoAndRachaMax"):
                per = vn.attrib.get("periodo")
                d_txt = vn.findtext("direccion")
                v_txt = vn.findtext("velocidad")
                if per and (d_txt or v_txt):
                    viento_h[per] = (d_txt or "", v_txt or "")

            for per_str in sorted(temps_h.keys()):
                if not per_str or not per_str.isdigit():
                    continue
                h_int = int(per_str)
                dt_tramo = datetime.datetime(
                    f_date.year, f_date.month, f_date.day, h_int, 0, tzinfo=TZ_MADRID
                )

                # Respaldo de dato actual exacto de esta hora
                if f_str == hoy_iso and h_int == ahora.hour:
                    if not info["temp_actual"]:
                        info["temp_actual"] = temps_h.get(per_str)
                    if not info["cielo_actual"]:
                        info["cielo_actual"] = cielos_h.get(per_str, "")
                    if not info["humedad"]:
                        info["humedad"] = hum_h.get(per_str)
                    if per_str in viento_h and not info["viento_vel"]:
                        d_cod, v_val = viento_h[per_str]
                        info["viento_dir"] = DIRECCIONES_VIENTO.get(d_cod, "")
                        info["viento_vel"] = v_val

                # Solo guardamos horas futuras respecto al reloj actual
                if dt_tramo > ahora and len(tramos) < 14:
                    d_cod, v_val = viento_h.get(per_str, ("", ""))
                    es_manana = (f_date == fecha_manana)
                    ref_dia = (
                        f"de mañana {etiqueta_fecha_completa(f_date, incluir_mes=False)}"
                        if es_manana
                        else "de hoy"
                    )
                    tramos.append({
                        "hora_int": h_int,
                        "hora_voz": locucion_hora_en_punto(h_int),
                        "ref_dia": ref_dia,
                        "temp": temps_h.get(per_str, ""),
                        "cielo": cielos_h.get(per_str, ""),
                        "prec": prec_h.get(per_str, "0"),
                        "viento_dir": DIRECCIONES_VIENTO.get(d_cod, ""),
                        "viento_vel": v_val,
                    })
        info["tramos_horas"] = tramos

    # 3. XML Diario 7 dias AEMET (indexado estrictamente por fecha YYYY-MM-DD, nunca por posicion ciega)
    if xml_diario is not None:
        for dnode in xml_diario.findall(".//prediccion/dia"):
            f_attr = dnode.attrib.get("fecha", "")
            try:
                f_nodo = datetime.date.fromisoformat(f_attr)
            except ValueError:
                continue

            # Ignoramos cualquier dia pasado (ej. ayer si el XML aun lo arrastra)
            if f_nodo < fecha_hoy:
                continue

            tmax = dnode.findtext("temperatura/maxima")
            tmin = dnode.findtext("temperatura/minima")
            smax = dnode.findtext("sens_termica/maxima")
            smin = dnode.findtext("sens_termica/minima")
            uv = dnode.findtext("uv_max")

            probs = [int(p.text) for p in dnode.findall("prob_precipitacion") if p.text and p.text.isdigit()]
            prob_max = max(probs) if probs else 0

            cielos = [c.attrib.get("descripcion") for c in dnode.findall("estado_cielo") if c.attrib.get("descripcion")]
            cielo_rep = cielos[0] if cielos else "cielos poco nubosos"

            v_dir, v_vel = "", ""
            for vn in dnode.findall("viento"):
                vd = vn.findtext("direccion")
                vv = vn.findtext("velocidad")
                if vd and vv and vv != "0":
                    v_dir = DIRECCIONES_VIENTO.get(vd, "")
                    v_vel = vv
                    break

            ficha_dia = {
                "fecha": f_nodo,
                "etiqueta_larga": etiqueta_fecha_completa(f_nodo, incluir_mes=True),
                "etiqueta_corta": etiqueta_fecha_completa(f_nodo, incluir_mes=False),
                "tmax": tmax,
                "tmin": tmin,
                "prob_lluvia": prob_max,
                "cielo": cielo_rep,
                "viento_dir": v_dir,
                "viento_vel": v_vel,
            }

            if f_nodo == fecha_hoy:
                info["tmax_hoy"] = info["tmax_hoy"] or tmax
                info["tmin_hoy"] = info["tmin_hoy"] or tmin
                info["sens_max"] = smax
                info["sens_min"] = smin
                info["uv_max"] = uv
                info["prob_lluvia_hoy"] = max(info["prob_lluvia_hoy"], prob_max)
                if not info["cielo_actual"]:
                    info["cielo_actual"] = cielo_rep
                if not info["viento_dir"] and v_dir:
                    info["viento_dir"] = v_dir
                if not info["viento_vel"] and v_vel:
                    info["viento_vel"] = v_vel
            elif f_nodo == fecha_manana:
                info["manana"] = ficha_dia
            elif f_nodo > fecha_manana and len(info["siguientes_dias"]) < 4:
                info["siguientes_dias"].append(ficha_dia)

    return info


def extraer_narrativa_oficial(json_obj: dict) -> tuple[str, str]:
    hoy_txt, man_txt = "", ""
    if not json_obj:
        return hoy_txt, man_txt

    for clave, destino in (("today", "hoy"), ("tomorrow", "man")):
        nodo = json_obj.get(clave)
        texto = ""
        if isinstance(nodo, dict):
            p = nodo.get("p")
            texto = " ".join(p) if isinstance(p, list) else str(p or "")
        elif isinstance(nodo, str):
            texto = nodo
        if destino == "hoy":
            hoy_txt = pulir_locucion(texto)
        else:
            man_txt = pulir_locucion(texto)

    return hoy_txt, man_txt


def extraer_estado_playas() -> list[str]:
    playas = [
        ("En el litoral ilicitano, a la altura de Arenales del Sol", AEMET_URLS["playa_arenales"]),
        ("En la costa vecina de Santa Pola", AEMET_URLS["playa_santapola"]),
        ("Y en la bahía de Alicante, con referencia en la playa del Postiguet", AEMET_URLS["playa_postiguet"]),
    ]
    partes_mar = []

    for intro, url in playas:
        root = fetch_xml(url)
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

        d_cielo = cielo.attrib.get("descripcion1", "").lower() if cielo is not None else ""
        d_viento = viento.attrib.get("descripcion1", "").lower() if viento is not None else ""
        d_oleaje = oleaje.attrib.get("descripcion1", "").lower() if oleaje is not None else ""
        v_agua = t_agua.attrib.get("valor1", "") if t_agua is not None else ""
        v_tmax = t_max.attrib.get("valor1", "") if t_max is not None else ""

        detalles = []
        if d_cielo:
            detalles.append(f"se presenta {d_cielo}")
        if d_oleaje:
            detalles.append(f"con {d_oleaje}")
        if d_viento:
            detalles.append(f"régimen de viento {d_viento}")
        if v_agua:
            detalles.append(f"temperatura superficial del agua en {v_agua} grados")
        if v_tmax:
            detalles.append(f"y máxima prevista junto al mar de {v_tmax} grados")

        if detalles:
            partes_mar.append(pulir_locucion(f"{intro}, {', '.join(detalles)}."))

    return partes_mar


# ================= GUIONES ELEGANTES DE BOLETIN METEOROLOGICO =================
def redactar_boletin_corto(ahora: datetime.datetime, avisos: list[str], elche: dict, prov_hoy: str) -> str:
    fecha_hoy_voz = etiqueta_fecha_completa(ahora.date(), incluir_mes=True)
    hora_voz = locucion_hora_en_punto(ahora.hour)
    saludo = saludo_formal(ahora.hour)

    guion = [
        f"{saludo}. Boletín meteorológico correspondiente a {hora_voz} "
        f"de hoy, {fecha_hoy_voz}, con la previsión actualizada para Elche y su comarca."
    ]

    if avisos:
        guion.append(
            f"Destacamos en portada la activación de avisos oficiales por parte de la Agencia Estatal "
            f"de Meteorología en la provincia de Alicante: {' '.join(avisos[:2])}."
        )
    else:
        guion.append(
            "La jornada transcurre con estabilidad en lo relativo a vigilancia meteorológica, "
            "sin avisos adversos activos en el término municipal de Elche ni en el litoral sur alicantino."
        )

    # Observacion actual en Elche
    t_act = elche.get("temp_actual") or elche.get("tmax_hoy")
    cielo = (elche.get("cielo_actual") or "cielos poco nubosos").lower()
    tmax = elche.get("tmax_hoy")
    tmin = elche.get("tmin_hoy")
    hum = elche.get("humedad")
    v_vel = elche.get("viento_vel")
    v_dir = elche.get("viento_dir")

    bloque_actual = f"En la observación actual sobre Elche se registran {t_act} grados bajo {cielo}."
    if tmax and tmin:
        bloque_actual += (
            f" Durante el día de hoy, las temperaturas oscilarán en la ciudad entre "
            f"una mínima de {tmin} grados y una máxima de {tmax} grados."
        )
    if hum:
        bloque_actual += f" La humedad relativa del aire se sitúa en el {hum} por ciento"
        if v_vel and str(v_vel) != "0":
            bloque_actual += f", con viento {v_dir} en torno a los {v_vel} kilómetros por hora."
        else:
            bloque_actual += ", con vientos flojos variables."
    guion.append(pulir_locucion(bloque_actual))

    # Evolucion proximas horas
    tramos = elche.get("tramos_horas", [])
    if len(tramos) >= 3:
        t1 = tramos[1]
        t2 = tramos[min(4, len(tramos) - 1)]
        guion.append(
            f"En cuanto a la evolución inmediata, de cara a {t1['hora_voz']} {t1['ref_dia']} "
            f"se esperan {t1['temp']} grados con {(t1['cielo'] or 'ambiente estable').lower()}, "
            f"situándose el termómetro alrededor de los {t2['temp']} grados hacia {t2['hora_voz']} {t2['ref_dia']}."
        )

    # Avance de manana con dia y numero exacto
    man = elche.get("manana")
    if man:
        txt_lluvia = (
            f"y una probabilidad de precipitaciones del {man['prob_lluvia']} por ciento"
            if man["prob_lluvia"] >= 20
            else "sin probabilidad significativa de precipitaciones"
        )
        guion.append(
            f"Por lo que respecta a mañana, {man['etiqueta_larga']}, se prevé en Elche una jornada de "
            f"{man['cielo'].lower()}, con valores térmicos comprendidos entre los {man['tmin']} grados "
            f"de mínima y los {man['tmax']} grados de máxima, {txt_lluvia}."
        )
    elif prov_hoy:
        resumen_prov = prov_hoy.split(".")[0].strip()
        if resumen_prov:
            guion.append(f"En el ámbito provincial alicantino, {resumen_prov.lower()}.")

    guion.append(
        "Concluimos aquí este avance meteorológico para Elche, que actualizamos puntualmente cada hora. "
        "Gracias por su atención."
    )
    return " ".join(guion)


def redactar_boletin_detallado(
    ahora: datetime.datetime,
    avisos: list[str],
    elche: dict,
    prov_hoy: str,
    prov_man: str,
    gen_hoy: str,
    gen_man: str,
    playas_info: list[str],
) -> str:
    fecha_hoy_voz = f"{etiqueta_fecha_completa(ahora.date(), incluir_mes=True)} de {ahora.year}"
    fecha_manana = ahora.date() + datetime.timedelta(days=1)
    etiqueta_manana = etiqueta_fecha_completa(fecha_manana, incluir_mes=True)
    hora_voz = locucion_hora_en_punto(ahora.hour)
    saludo = saludo_formal(ahora.hour)

    guion = [
        f"{saludo}. Iniciamos la edición extensa del boletín meteorológico correspondiente a {hora_voz} "
        f"de hoy, {fecha_hoy_voz}. En los próximos minutos analizamos al detalle el estado de la atmósfera "
        f"en Elche y sus pedanías, el pronóstico marítimo para las playas de Alicante, la previsión "
        f"por comarcas y la tendencia sinóptica general."
    ]

    # 1. Capitulo de avisos oficiales
    if avisos:
        guion.append(
            f"Abrimos este informe con el apartado de vigilancia meteorológica. La Agencia Estatal de "
            f"Meteorología mantiene activos los siguientes avisos oficiales en la provincia de Alicante: "
            f"{' Asimismo, '.join(avisos[:4])}. Se recomienda prestar especial atención a la evolución "
            f"en las próximas horas."
        )
    else:
        guion.append(
            "En el capítulo de vigilancia meteorológica, el mapa oficial de avisos de la Agencia Estatal "
            "de Meteorología permanece despejado de alertas en toda la provincia de Alicante, tanto en el "
            "Baix Vinalopó y el litoral sur como en las comarcas de montaña y el litoral norte."
        )

    # 2. Radiografia completa de Elche hoy
    t_act = elche.get("temp_actual") or elche.get("tmax_hoy") or "suaves"
    cielo = (elche.get("cielo_actual") or "cielos poco nubosos").lower()
    tmax = elche.get("tmax_hoy") or "--"
    tmin = elche.get("tmin_hoy") or "--"
    smax = elche.get("sens_max") or tmax
    smin = elche.get("sens_min") or tmin
    hum = elche.get("humedad") or "moderada"
    v_vel = elche.get("viento_vel") or "flojo"
    v_dir = elche.get("viento_dir") or "de dirección variable"
    prob_lluvia = elche.get("prob_lluvia_hoy", 0)
    uv = elche.get("uv_max")

    frase_uv = f" El índice máximo de radiación ultravioleta se sitúa en nivel {uv}." if uv else ""
    frase_lluvia = (
        f"una probabilidad de precipitación estimada en el {prob_lluvia} por ciento"
        if prob_lluvia >= 15
        else "ausencia de precipitaciones significativas"
    )

    guion.append(
        pulir_locucion(
            f"Nos detenemos en primer lugar en el término municipal de Elche, abarcando el núcleo urbano, "
            f"el Camp d'Elx y las pedanías costeras de El Altet, Los Arenales del Sol y La Marina. "
            f"A esta hora la temperatura se sitúa en torno a los {t_act} grados, predominando {cielo}. "
            f"Los valores extremos previstos para este {etiqueta_fecha_completa(ahora.date(), incluir_mes=False)} "
            f"quedan fijados entre una mínima de {tmin} grados y una máxima de {tmax} grados, con una sensación "
            f"térmica comprendida entre los {smin} y los {smax} grados. Completan el cuadro local una humedad "
            f"relativa del {hum} por ciento, {frase_lluvia}, y viento {v_dir} con rachas medias cercanas "
            f"a los {v_vel} kilómetros por hora.{frase_uv}"
        )
    )

    # 3. Desglose horario en Elche con referencias temporales exactas
    tramos = elche.get("tramos_horas", [])
    if tramos:
        lineas_h = [
            "Si detallamos la evolución horaria prevista sobre Elche para las próximas franjas del día:"
        ]
        for idx in (0, 2, 4, 6, 8, 10):
            if idx < len(tramos):
                tr = tramos[idx]
                matiz_viento = (
                    f", acompañado de viento {tr['viento_dir']} a {tr['viento_vel']} kilómetros por hora"
                    if tr.get("viento_vel") and tr["viento_vel"] != "0"
                    else ""
                )
                matiz_lluvia = (
                    f" y registros débiles de lluvia en torno a {tr['prec']} milímetros"
                    if tr.get("prec") not in (None, "", "0", "0.0", "Ip")
                    else ""
                )
                lineas_h.append(
                    f"Hacia {tr['hora_voz']} {tr['ref_dia']}, se prevén {tr['temp']} grados "
                    f"con {(tr['cielo'] or 'cielo estable').lower()}{matiz_viento}{matiz_lluvia}."
                )
        guion.append(pulir_locucion(" ".join(lineas_h)))

    # 4. Pronostico costero y playas de Alicante
    if playas_info:
        guion.append(
            "Revisamos a continuación el estado de la mar y la previsión específica para las playas "
            "alicantinas. " + " ".join(playas_info)
        )
    else:
        guion.append(
            "En la franja marítima de la provincia de Alicante predomina el régimen habitual de brisas "
            "costeras, con mar rizada a marejadilla y condiciones apacibles en las playas del litoral sur."
        )

    # 5. Prevision provincial de Alicante (hoy y manana con fecha exacta)
    if prov_hoy:
        guion.append(
            f"Extendemos la mirada al conjunto de las comarcas de la provincia de Alicante, desde la Vega Baja "
            f"y los valles del Vinalopó hasta l'Alacantí, la montaña alicantina y las comarcas de la Marina. "
            f"Para el día de hoy, la predicción provincial señala lo siguiente: {prov_hoy}"
        )
    if prov_man:
        guion.append(
            f"De cara a mañana, {etiqueta_manana}, la previsión oficial para la provincia de Alicante "
            f"anticipa el siguiente escenario: {prov_man}"
        )

    # 6. Tendencia por dias con nombre y numero de calendario exactos
    man = elche.get("manana")
    siguientes = elche.get("siguientes_dias", [])
    agenda_dias = ([man] if man else []) + siguientes

    if agenda_dias:
        frases_agenda = [
            "En la proyección a medio plazo para Elche, así se dibuja el calendario meteorológico "
            "de las próximas jornadas:"
        ]
        for idx_d, d in enumerate(agenda_dias[:4]):
            prefijo_fecha = (
                f"Mañana, {d['etiqueta_larga']}"
                if idx_d == 0 and man is not None
                else f"El {d['etiqueta_larga']}"
            )
            txt_p = (
                f"con una probabilidad de lluvia del {d['prob_lluvia']} por ciento"
                if d["prob_lluvia"] >= 15
                else "con baja probabilidad de precipitaciones"
            )
            txt_v = (
                f" y viento {d['viento_dir']} de {d['viento_vel']} kilómetros por hora"
                if d.get("viento_vel")
                else ""
            )
            frases_agenda.append(
                f"{prefijo_fecha}, se espera predominio de {(d['cielo'] or 'cielos variables').lower()}, "
                f"temperaturas entre {d['tmin']} grados de mínima y {d['tmax']} grados de máxima, {txt_p}{txt_v}."
            )
        guion.append(pulir_locucion(" ".join(frases_agenda)))

    # 7. Panorama sinoptico nacional calibrado para mantener el bloque entre 5 y 6 minutos
    if gen_hoy:
        nac_hoy = gen_hoy[:900].rsplit(".", 1)[0] + "." if len(gen_hoy) > 900 else gen_hoy
        guion.append(
            f"Completamos este boletín con un vistazo al panorama sinóptico general en el conjunto "
            f"de España: {nac_hoy}"
        )
    if gen_man and len(gen_hoy) < 520:
        nac_man = gen_man[:480].rsplit(".", 1)[0] + "." if len(gen_man) > 480 else gen_man
        guion.append(
            f"Y para mañana, {etiqueta_manana}, en el ámbito nacional: {nac_man}"
        )

    guion.append(
        "Ponemos así punto final a nuestro boletín meteorológico detallado, cuyos datos se actualizan "
        "automáticamente cada hora a partir de los registros oficiales. Gracias por su compañía."
    )

    texto_final = " ".join(guion)
    palabras = texto_final.split()
    if len(palabras) > 800:
        recorte = " ".join(palabras[:785]).rsplit(".", 1)[0] + ". "
        texto_final = (
            recorte
            + "Con esta referencia cerramos nuestro boletín meteorológico horario. Gracias por su compañía."
        )
    return texto_final


# ================= SINTESIS Y MONTAJE CON SOPORTE MP4/MP3 =================
async def sintetizar_voz(texto: str, archivo_destino: str):
    comunicador = edge_tts.Communicate(text=texto, voice=VOZ_TTS, rate=RITMO_TTS)
    await comunicador.save(archivo_destino)


def localizar_y_cargar_sintonia(candidatos: list[str], es_inicio: bool) -> AudioSegment:
    """Detecta automaticamente archivos .mp4, .mp3, .m4a o .wav y extrae su pista de audio con FFmpeg."""
    for nombre in candidatos:
        if os.path.exists(nombre):
            try:
                print(f"[AUDIO] Cargando sintonia detectada: {nombre}")
                pista = AudioSegment.from_file(nombre)
                return pista.set_frame_rate(44100).set_channels(2)
            except Exception as exc:
                print(f"[AVISO] Error al decodificar {nombre}: {exc}")

    # Busqueda adicional insensible a mayusculas en el directorio actual
    archivos_raiz = os.listdir(".")
    clave = "inicio" if es_inicio else "final"
    for f in archivos_raiz:
        low = f.lower()
        if clave in low and low.endswith((".mp4", ".mp3", ".m4a", ".wav", ".aac", ".ogg")):
            try:
                print(f"[AUDIO] Cargando sintonia por coincidencia: {f}")
                pista = AudioSegment.from_file(f)
                return pista.set_frame_rate(44100).set_channels(2)
            except Exception as exc:
                print(f"[AVISO] Error al decodificar {f}: {exc}")

    # Cortinilla de respaldo solo si no hay ningun fichero subido
    print(f"[AVISO] No se encontro archivo de sintonia ({clave}); usando cortinilla de respaldo.")
    if es_inicio:
        t1 = Sine(523.25).to_audio_segment(duration=1100).apply_gain(-16).fade_in(100).fade_out(350)
        t2 = Sine(659.25).to_audio_segment(duration=1300).apply_gain(-16).fade_in(100).fade_out(450)
        t3 = Sine(783.99).to_audio_segment(duration=2000).apply_gain(-15).fade_in(100).fade_out(1100)
        return (t1 + t2 + t3).set_frame_rate(44100).set_channels(2)

    base_a = Sine(261.63).to_audio_segment(duration=8000).apply_gain(-22)
    base_b = Sine(329.63).to_audio_segment(duration=8000).apply_gain(-24)
    return base_a.overlay(base_b).fade_in(1500).fade_out(1500).set_frame_rate(44100).set_channels(2)


def ensamblar_programa_radio(ruta_voz_temp: str, ruta_salida_mp3: str, objetivo_ms: int) -> dict:
    sintonia_in = localizar_y_cargar_sintonia(CANDIDATOS_INICIO, es_inicio=True)
    sintonia_out = localizar_y_cargar_sintonia(CANDIDATOS_FINAL, es_inicio=False)
    voz = AudioSegment.from_file(ruta_voz_temp).set_frame_rate(44100).set_channels(2)

    if voz.dBFS > -60:
        ganancia = max(-6.0, min(8.0, -16.0 - voz.dBFS))
        voz = voz.apply_gain(ganancia)

    pausa = AudioSegment.silent(duration=450, frame_rate=44100).set_channels(2)
    cabecera = sintonia_in.fade_out(min(800, max(100, len(sintonia_in) // 3)))
    programa = cabecera + pausa + voz

    faltante_ms = objetivo_ms - len(programa)
    lleva_cierre = False

    if faltante_ms > 1500:
        lleva_cierre = True
        pausa_cierre = AudioSegment.silent(duration=500, frame_rate=44100).set_channels(2)
        tiempo_musica = faltante_ms - 500

        colchon = AudioSegment.empty()
        while len(colchon) < tiempo_musica + 2000:
            if len(colchon) == 0:
                colchon = sintonia_out
            else:
                cruce = min(1500, len(sintonia_out) // 4, len(colchon) // 4)
                colchon = colchon.append(sintonia_out, crossfade=max(0, cruce))

        tramo_final = colchon[:tiempo_musica]
        tramo_final = tramo_final.fade_in(min(1200, max(100, tiempo_musica // 3)))
        tramo_final = tramo_final.fade_out(min(2500, max(100, tiempo_musica // 2)))
        programa = programa + pausa_cierre + tramo_final
    elif 0 < faltante_ms <= 1500:
        programa = programa + AudioSegment.silent(duration=faltante_ms, frame_rate=44100).set_channels(2)

    programa.export(
        ruta_salida_mp3,
        format="mp3",
        bitrate="128k",
        parameters=["-ar", "44100", "-ac", "2"],
    )

    return {
        "duracion_total_s": round(len(programa) / 1000.0, 1),
        "duracion_voz_s": round(len(voz) / 1000.0, 1),
        "sintonia_final_aplicada": lleva_cierre,
    }


# ================= PAGINA GITHUB PAGES =================
def generar_index_html(ahora: datetime.datetime, stats_corto: dict, stats_largo: dict, avisos: list[str]):
    fecha_str = f"{etiqueta_fecha_completa(ahora.date())} de {ahora.year} · {ahora.strftime('%H:%M')} h"
    min_c = f"{int(stats_corto['duracion_total_s'] // 60):02d}:{int(stats_corto['duracion_total_s'] % 60):02d}"
    min_l = f"{int(stats_largo['duracion_total_s'] // 60):02d}:{int(stats_largo['duracion_total_s'] % 60):02d}"

    estado_avisos = (
        f"<div class='alerta activa'><strong>Avisos oficiales AEMET activos en Alicante:</strong><br>{'<br>'.join(avisos)}</div>"
        if avisos
        else "<div class='alerta ok'>Sin avisos meteorológicos adversos activos en Elche ni en la provincia de Alicante.</div>"
    )

    html = f"""<!DOCTYPE html>
<html lang="es">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Boletines Meteorológicos - Elche y Alicante</title>
  <style>
    body {{ font-family: system-ui, -apple-system, sans-serif; background: #0f172a; color: #f8fafc; max-width: 820px; margin: 0 auto; padding: 2rem 1rem; }}
    h1 {{ font-size: 1.6rem; margin-bottom: 0.3rem; color: #38bdf8; }}
    .meta {{ color: #94a3b8; font-size: 0.94rem; margin-bottom: 1.5rem; }}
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
  <h1>Servicio Automatizado de Información Meteorológica</h1>
  <div class="meta">Boletín actualizado: <strong>{fecha_str}</strong> · Datos oficiales AEMET</div>

  {estado_avisos}

  <div class="card">
    <h2>1. Boletín Elche (Edición Breve) <span class="badge">{min_c}</span></h2>
    <p>Observación actual en Elche, evolución horaria inmediata y previsión exacta del día siguiente.</p>
    <audio controls preload="none" src="./{MP3_CORTO}?t={int(ahora.timestamp())}"></audio>
    <strong>Enlace MP3 directo para continuidad:</strong>
    <code id="url-corto">./{MP3_CORTO}</code>
  </div>

  <div class="card">
    <h2>2. Boletín Especial Detallado (Elche, Playas, Alicante y Nacional) <span class="badge">{min_l}</span></h2>
    <p>Informe completo por franjas horarias, estado de las playas, comarcas alicantinas, calendario de días y sinóptico nacional.</p>
    <audio controls preload="none" src="./{MP3_LARGO}?t={int(ahora.timestamp())}"></audio>
    <strong>Enlace MP3 directo para continuidad:</strong>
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


# ================= FLUJO PRINCIPAL =================
async def main():
    ahora = obtener_reloj_boletin()
    print(f"Generando boletines para: {ahora.isoformat()}")

    json_elche = fetch_json(API_URLS["elche"])
    json_prov = fetch_json(API_URLS["provincia"])
    json_gen = fetch_json(API_URLS["general"])

    xml_elche_diario = fetch_xml(AEMET_URLS["elche_diario"])
    xml_elche_horario = fetch_xml(AEMET_URLS["elche_horario"])

    avisos = obtener_avisos_alicante()
    datos_elche = extraer_datos_elche(json_elche, xml_elche_diario, xml_elche_horario, ahora)
    prov_hoy, prov_man = extraer_narrativa_oficial(json_prov)
    gen_hoy, gen_man = extraer_narrativa_oficial(json_gen)
    playas_info = extraer_estado_playas()

    guion_corto = redactar_boletin_corto(ahora, avisos, datos_elche, prov_hoy)
    guion_largo = redactar_boletin_detallado(
        ahora, avisos, datos_elche, prov_hoy, prov_man, gen_hoy, gen_man, playas_info
    )

    tmp_corta = "_tmp_voz_corta.mp3"
    tmp_larga = "_tmp_voz_larga.mp3"
    await sintetizar_voz(guion_corto, tmp_corta)
    await sintetizar_voz(guion_largo, tmp_larga)

    stats_corto = ensamblar_programa_radio(tmp_corta, MP3_CORTO, OBJETIVO_CORTO_MS)
    stats_largo = ensamblar_programa_radio(tmp_larga, MP3_LARGO, OBJETIVO_LARGO_MS)

    for tmp in (tmp_corta, tmp_larga):
        if os.path.exists(tmp):
            os.remove(tmp)

    generar_index_html(ahora, stats_corto, stats_largo, avisos)
    print("Boletin corto:", stats_corto)
    print("Boletin detallado:", stats_largo)


if __name__ == "__main__":
    asyncio.run(main())
