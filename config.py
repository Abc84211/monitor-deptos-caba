"""
Configuración del monitor de departamentos.

Todo lo que normalmente vas a querer tocar está acá:
- Barrios y sus slugs/alias.
- URLs de búsqueda de cada portal (si un portal cambia su formato de URL,
  aplicá los filtros a mano en la web, copiá la URL y pegala en el diccionario).
- URLs de Roomix y de inmobiliarias de barrio.
- Límites y reglas de filtrado.
"""

# ---------------------------------------------------------------------------
# Barrios objetivo
# slug   -> como aparece el barrio en las URLs de los portales
# aliases -> cómo se detecta el barrio en texto libre (sin tildes, minúsculas)
# ---------------------------------------------------------------------------
BARRIOS = {
    "Villa del Parque": {"slug": "villa-del-parque", "aliases": ["villa del parque"]},
    "Villa Devoto": {"slug": "villa-devoto", "aliases": ["villa devoto", "devoto"]},
    "Villa Pueyrredón": {"slug": "villa-pueyrredon", "aliases": ["villa pueyrredon"]},
    "Saavedra": {"slug": "saavedra", "aliases": ["saavedra"]},
    "Villa Urquiza": {"slug": "villa-urquiza", "aliases": ["villa urquiza"]},
    "Coghlan": {"slug": "coghlan", "aliases": ["coghlan"]},
    "Versalles": {"slug": "versalles", "aliases": ["versalles"]},
    "Villa Real": {"slug": "villa-real", "aliases": ["villa real"]},
    "Monte Castro": {"slug": "monte-castro", "aliases": ["monte castro"]},
}

# ---------------------------------------------------------------------------
# Portales activos (poné False para apagar uno sin tocar código)
# ---------------------------------------------------------------------------
PORTALES_ACTIVOS = {
    "Mercado Libre": True,
    "Argenprop": True,
    "Zonaprop": True,
    "Roomix": True,
    "Inmobiliarias": True,
}

# ---------------------------------------------------------------------------
# Mercado Libre
# Con los secrets ML_CLIENT_ID + ML_CLIENT_SECRET (o ML_ACCESS_TOKEN) se usa la API
# oficial (api.mercadolibre.com exige token). Sin token se intenta el listado web,
# que suele pedir captcha a clientes automáticos.
# ---------------------------------------------------------------------------
ML_CATEGORIA = "MLA1473"            # Inmuebles > Departamentos > Alquiler
ML_STATE_CABA = "TUxBUENBUGw3M2E1"  # Capital Federal
ML_URL_TEMPLATE = (
    "https://inmuebles.mercadolibre.com.ar/departamentos/alquiler/"
    "capital-federal/{slug}/_NoIndex_True"
)

# ---------------------------------------------------------------------------
# Argenprop: hasta 10 años, ordenado por más nuevos
# ---------------------------------------------------------------------------
ARGENPROP_URL_TEMPLATE = (
    "https://www.argenprop.com/departamentos/alquiler/{slug}?hasta-10-anos&orden-masnuevos"
)

# ---------------------------------------------------------------------------
# Zonaprop: hasta 10 años, ordenado por fecha de publicación descendente
# ---------------------------------------------------------------------------
ZONAPROP_URL_TEMPLATE = (
    "https://www.zonaprop.com.ar/departamentos-alquiler-{slug}"
    "-hasta-10-anos-orden-publicado-descendente.html"
)

# Diccionarios {barrio: url}. Podés reemplazar cualquier URL a mano
# (por ejemplo, la que copies de la barra del navegador con los filtros puestos).
MERCADOLIBRE_URLS = {b: ML_URL_TEMPLATE.format(slug=d["slug"]) for b, d in BARRIOS.items()}
ARGENPROP_URLS = {b: ARGENPROP_URL_TEMPLATE.format(slug=d["slug"]) for b, d in BARRIOS.items()}
ZONAPROP_URLS = {b: ZONAPROP_URL_TEMPLATE.format(slug=d["slug"]) for b, d in BARRIOS.items()}

# ---------------------------------------------------------------------------
# Roomix (roomix.ai)
# Pegá acá la URL del feed/endpoint que veas en F12 -> Network (ver README).
# Acepta un string o un dict con: url, nombre, barrio, headers, modo.
# Si el endpoint pide token, guardalo en el secret ROOMIX_AUTH
# (se manda como header Authorization).
# ---------------------------------------------------------------------------
# Búsquedas por barrio (Roomix agrega Zonaprop + Argenprop + inmobiliarias):
ROOMIX_URL_TEMPLATE = "https://roomix.ai/buscar/alquilar/departamentos/en-{slug}"
ROOMIX_BARRIO_URLS = {b: ROOMIX_URL_TEMPLATE.format(slug=d["slug"]) for b, d in BARRIOS.items()}

# URLs extra de Roomix con el parser genérico (opcional):
ROOMIX_URLS = [
    # "https://roomix.ai/buscar/alquilar/departamentos/en-villa-urquiza/2-ambientes",
]

# ---------------------------------------------------------------------------
# Inmobiliarias de barrio (Tokko Broker, Xintel, webs propias)
# Pegá la URL de búsqueda YA FILTRADA (alquiler + departamentos + barrio)
# o el endpoint JSON que veas en F12 -> Network.
#
# Formato simple:   "https://www.inmobiliaria.com.ar/Buscar?operacion=alquiler&barrio=..."
# Formato completo: {"nombre": "Bonillo", "url": "https://...",
#                    "barrio": "Villa Urquiza",   # opcional: fuerza el barrio
#                    "headers": {},               # opcional: headers extra
#                    "modo": "auto"}              # auto | requests | stealth
# ---------------------------------------------------------------------------
LIDERPROP_URL_TEMPLATE = (
    "https://liderprop.com/es-ar/propiedades/alquiler/argentina--capital-federal--{slug}/?page=1"
)
URLS_INMOBILIARIAS = [
    # Lincoln Negocios Inmobiliarios (web propia, Tokko). Trae todos sus alquileres: el filtro deja solo los barrios objetivo.
    {"nombre": "Lincoln", "url": "https://www.lincolnpropiedades.com.ar/Alquiler"},
    # Liderprop: red de inmobiliarias de barrio, una búsqueda por barrio.
    *[
        {"nombre": "Liderprop", "url": LIDERPROP_URL_TEMPLATE.format(slug=d["slug"]), "barrio": b}
        for b, d in BARRIOS.items()
    ],
    # Para sumar otra inmobiliaria: {"nombre": "Nombre", "url": "https://...búsqueda de alquileres..."},
]

# ---------------------------------------------------------------------------
# Reglas de filtrado
# ---------------------------------------------------------------------------
ANTIGUEDAD_MAX = 10                 # años
ACEPTAR_ANTIGUEDAD_DESCONOCIDA = True  # si el aviso no dice antigüedad, igual alertar (con aviso de "verificar")
EXCLUIR_TEMPORARIOS = True          # descarta alquileres temporarios / por día
# Tipos que se descartan si el TÍTULO empieza así (solo para Roomix/inmobiliarias,
# los portales ya vienen filtrados por departamento).
TIPOS_EXCLUIDOS_EN_TITULO = [
    "cochera", "local", "oficina", "galpon", "deposito", "terreno", "lote",
    "fondo de comercio", "casa", "ph", "quinta", "campo", "consultorio",
]

# ---------------------------------------------------------------------------
# Comportamiento de red / corrida
# ---------------------------------------------------------------------------
DELAY_MIN = 1.2          # segundos entre requests al mismo portal
DELAY_MAX = 3.5
TIMEOUT = 25
MAX_FALLOS_CONSECUTIVOS = 3     # si un portal bloquea N barrios seguidos, se abandona en esta corrida
MAX_DETALLES_POR_CORRIDA = 40   # fichas que se abren para leer descripción completa
MAX_ALERTAS_POR_CORRIDA = 30    # el resto queda para la próxima corrida (no se pierde)
NOTIFICAR_ERRORES = False       # True: manda a Telegram un resumen cuando falla un portal

# ---------------------------------------------------------------------------
# Notificaciones push (ntfy): instalá la app "ntfy" y suscribite a este canal.
# Cualquiera que conozca el nombre puede leer las notificaciones: mantenelo raro.
# El nombre real va en el secret NTFY_TOPIC de GitHub.
# ---------------------------------------------------------------------------
NTFY_SERVER = "https://ntfy.sh"
NTFY_TOPIC = ""  # se carga desde el secret NTFY_TOPIC (no lo pongas acá si el repo es público)
