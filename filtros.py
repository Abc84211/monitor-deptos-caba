"""
Filtros inteligentes: barrio, antigüedad, cochera, operación y tipo.
Trabaja sobre texto normalizado (minúsculas, sin tildes, ñ -> n).
"""
from __future__ import annotations

import datetime
import re
import unicodedata
from dataclasses import dataclass

import config


def normalizar_texto(texto: str) -> str:
    texto = unicodedata.normalize("NFKD", texto or "")
    texto = "".join(c for c in texto if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", texto.lower()).strip()


# ---------------------------------------------------------------------------
# Barrio
# ---------------------------------------------------------------------------
_ALIAS_RE = [
    (barrio, re.compile(rf"\b{re.escape(normalizar_texto(alias))}\b"))
    for barrio, datos in config.BARRIOS.items()
    for alias in datos["aliases"]
]


def detectar_barrio(texto: str) -> str:
    n = normalizar_texto(texto)
    for barrio, patron in _ALIAS_RE:
        if patron.search(n):
            return barrio
    return ""


# ---------------------------------------------------------------------------
# Cochera (no excluyente: solo etiqueta)
# ---------------------------------------------------------------------------
_PALABRAS_COCHERA = r"(?:cocheras?|garages?|garajes?|guarda\s*coches?|estacionamientos?|parking)"
COCHERA_NEGATIVA = [
    re.compile(rf"\bsin\s+{_PALABRAS_COCHERA}"),
    re.compile(rf"\bno\s+(?:tiene|posee|incluye|cuenta\s+con|dispone\s+de)\s+{_PALABRAS_COCHERA}"),
    re.compile(r"\bcocheras?\s*:?\s*(?:0|no)\b"),
    re.compile(r"\bgarages?\s*:?\s*(?:0|no)\b"),
]
COCHERA_OPCIONAL = re.compile(
    rf"\b{_PALABRAS_COCHERA}\s+(?:opcional|aparte|a\s+cotizar|a\s+convenir|con\s+costo|"
    r"adicional|se\s+alquila\s+aparte|por\s+separado|no\s+incluida)"
)
COCHERA_POSITIVA = re.compile(rf"\b{_PALABRAS_COCHERA}\b")

ETIQUETA_CON_COCHERA = "🚗 CON COCHERA"
ETIQUETA_COCHERA_OPCIONAL = "🚗 CON COCHERA (opcional / se cotiza aparte)"
ETIQUETA_SIN_COCHERA = "🏢 Sin cochera / Consultar"


def etiqueta_cochera(texto_norm: str) -> str:
    limpio = texto_norm
    for patron in COCHERA_NEGATIVA:
        limpio = patron.sub(" ", limpio)
    if COCHERA_OPCIONAL.search(limpio):
        return ETIQUETA_COCHERA_OPCIONAL
    if COCHERA_POSITIVA.search(limpio):
        return ETIQUETA_CON_COCHERA
    return ETIQUETA_SIN_COCHERA


# ---------------------------------------------------------------------------
# Antigüedad
# ---------------------------------------------------------------------------
ESTRENAR_RE = re.compile(
    r"\b(?:a\s+estrenar|estrenar|en\s+pozo|primer\s+uso|1er\.?\s+uso|edificio\s+nuevo|"
    r"construccion\s+nueva|obra\s+nueva|recien\s+terminad[oa]|recien\s+construid[oa])\b"
)
VIEJO_RE = [
    re.compile(r"\breciclad[oa]s?\b"),
    re.compile(r"\brecicla(?:je|miento)\b"),
    re.compile(r"\bedificio\s+(?:antiguo|de\s+epoca|clasico|historico)\b"),
    re.compile(r"\bestilo\s+frances\b"),
    re.compile(r"\bpetit\s+hotel\b"),
    re.compile(r"\bantiguedad\s*:?\s*(?:mas\s+de|\+)\s*\d+"),
    re.compile(r"\bdecada\s+del?\s*(?:19)?[2-9]0\b"),
    re.compile(r"\bde\s+los\s+anos\s+(?:19)?[2-9]0\b"),
]
ANIOS_RE = [
    re.compile(r"\bantiguedad\s*:?\s*(\d{1,3})\s*anos?\b"),
    re.compile(r"\b(\d{1,3})\s*anos?\s+de\s+antiguedad\b"),
    re.compile(r"\b(\d{1,3})\s*anos?\s+de\s+construid[oa]\b"),
    re.compile(
        r"\b(?:construid[oa]|edificad[oa]|edificio|terminad[oa]|inaugurad[oa])\s+"
        r"(?:\w+\s+){0,3}hace\s+(\d{1,3})\s*anos?\b"
    ),
]
ANIO_CONSTRUCCION_RE = [
    re.compile(r"\b(?:construid[oa]|construccion|terminad[oa]|inaugurad[oa])\D{0,25}\b(19\d{2}|20\d{2})\b"),
    re.compile(r"\bantiguedad\s*:?\s*(19\d{2}|20\d{2})\b"),
]


def analizar_antiguedad(texto_norm: str):
    """Devuelve (ok, etiqueta | None, motivo). etiqueta None = no informada."""
    for patron in VIEJO_RE:
        m = patron.search(texto_norm)
        if m:
            return False, None, f"edificio antiguo / reciclado ('{m.group(0)}')"

    anio_actual = datetime.date.today().year
    edades = []
    for patron in ANIOS_RE:
        for m in patron.finditer(texto_norm):
            valor = int(m.group(1))
            if 0 <= valor <= 150:
                edades.append(valor)
    for patron in ANIO_CONSTRUCCION_RE:
        for m in patron.finditer(texto_norm):
            anio = int(m.group(1))
            if 1850 <= anio <= anio_actual + 5:
                edades.append(max(0, anio_actual - anio))

    if edades:
        edad = max(edades)
        if edad > config.ANTIGUEDAD_MAX:
            return False, None, f"{edad} años de antigüedad"
        if edad == 0:
            return True, "A estrenar ✨", ""
        return True, f"{edad} años", ""

    if ESTRENAR_RE.search(texto_norm):
        return True, "A estrenar ✨", ""
    return True, None, ""


# ---------------------------------------------------------------------------
# Operación / tipo (solo para fuentes no prefiltradas)
# ---------------------------------------------------------------------------
VENTA_RE = re.compile(r"\b(?:venta|vendo|se\s+vende|sale)\b")
ALQUILER_RE = re.compile(r"\b(?:alquiler|alquila|alquilo|se\s+alquila|renta|rent|arriendo)\b")
TEMPORARIO_RE = re.compile(r"\b(?:temporari[oa]s?|por\s+dia|por\s+noche|airbnb)\b")
DEPTO_RE = re.compile(r"\b(?:depto|dpto|departamento|monoambiente|ambientes?|amb)\b")


def es_venta(texto_norm: str) -> bool:
    return bool(VENTA_RE.search(texto_norm)) and not ALQUILER_RE.search(texto_norm)


def tipo_excluido(titulo_norm: str) -> str:
    """titulo_norm puede incluir el slug de la URL (ej. 'local en alquiler en villa devoto')."""
    if DEPTO_RE.search(titulo_norm):
        return ""
    for tipo in config.TIPOS_EXCLUIDOS_EN_TITULO:
        if re.search(rf"\b{re.escape(tipo)}\b", titulo_norm):
            return tipo
    return ""


def _slug_url(url: str) -> str:
    """'https://x.com/p/123-Local-en-Alquiler-en-...' -> 'p 123 local en alquiler en ...'"""
    from urllib.parse import urlparse
    try:
        path = urlparse(url).path
    except ValueError:
        return ""
    return normalizar_texto(re.sub(r"[-_/.]+", " ", path))


# ---------------------------------------------------------------------------
# Evaluación completa
# ---------------------------------------------------------------------------
@dataclass
class Resultado:
    ok: bool
    codigo: str          # ok | tipo | operacion | temporario | antiguedad | barrio
    motivo: str = ""
    barrio: str = ""
    cochera: str = ""
    antiguedad: str = ""


def evaluar(listing) -> Resultado:
    texto = normalizar_texto(
        " ".join([listing.titulo, listing.direccion, listing.descripcion, listing.antiguedad_hint])
    )
    titulo = normalizar_texto(listing.titulo)

    if not listing.prefiltrado_portal:
        tipo = tipo_excluido(f"{titulo} {_slug_url(listing.url)}")
        if tipo:
            return Resultado(False, "tipo", f"no es departamento ({tipo})")
        if es_venta(texto):
            return Resultado(False, "operacion", "es venta, no alquiler")

    if config.EXCLUIR_TEMPORARIOS and TEMPORARIO_RE.search(texto):
        return Resultado(False, "temporario", "alquiler temporario")

    ok, etiqueta, motivo = analizar_antiguedad(texto)
    if not ok:
        return Resultado(False, "antiguedad", motivo)

    barrio = listing.barrio or detectar_barrio(texto)
    if not barrio:
        return Resultado(False, "barrio", "no se detectó un barrio objetivo")

    if etiqueta is None:
        if listing.filtro_antiguedad_portal:
            etiqueta = f"Hasta {config.ANTIGUEDAD_MAX} años (filtro del portal)"
        elif config.ACEPTAR_ANTIGUEDAD_DESCONOCIDA:
            etiqueta = "No informada — verificar en el aviso"
        else:
            return Resultado(False, "antiguedad", "antigüedad no informada")

    return Resultado(True, "ok", "", barrio, etiqueta_cochera(texto), etiqueta)
