"""
Scrapers: Mercado Libre, Argenprop, Zonaprop, Roomix e inmobiliarias de barrio
(Tokko Broker / Xintel / webs propias) con parser genérico.

Cada portal corre aislado: si uno falla o bloquea, los demás siguen.
"""
from __future__ import annotations

import json
import logging
import os
import random
import re
import time
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlunparse

import requests
from bs4 import BeautifulSoup

import config
from filtros import detectar_barrio

try:
    from curl_cffi import requests as cffi_requests
except ImportError:  # pragma: no cover
    cffi_requests = None

try:
    import cloudscraper
except ImportError:  # pragma: no cover
    cloudscraper = None

log = logging.getLogger("scrapers")

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36 Edg/130.0.0.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Safari/605.1.15",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/129.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:133.0) Gecko/20100101 Firefox/133.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14.6; rv:132.0) Gecko/20100101 Firefox/132.0",
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_6 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.6 Mobile/15E148 Safari/604.1",
]
IMPERSONATE_TARGETS = ["chrome", "chrome124", "chrome131", "edge101", "safari17_0"]

MONEDA = r"(?:U\$S|US\$|U\$D|USD|ARS|\$)"
PRECIO_RE = re.compile(rf"{MONEDA}\s?\d{{1,3}}(?:[.,]\d{{3}})+|{MONEDA}\s?\d{{3,}}", re.I)
EXPENSAS_RES = [
    re.compile(rf"expensas?\s*:?\s*(?:de\s*)?({MONEDA}?\s?\d{{1,3}}(?:[.,]\d{{3}})+|{MONEDA}?\s?\d{{4,}})", re.I),
    re.compile(rf"({MONEDA}\s?\d{{1,3}}(?:[.,]\d{{3}})+)\s*(?:de\s+)?expensas", re.I),
]
ML_ID_RE = re.compile(r"MLA-?(\d{6,})")
IMG_RE = re.compile(r"\.(?:jpe?g|png|webp|gif|svg|pdf|mp4)(?:$|\?)", re.I)
LINK_PROP_RE = re.compile(
    r"(/p/\d+|/propiedad|/propiedades/[^/?#]+|/ficha|/inmueble|/detalle|/property/|"
    r"/departamentos?-[^/?#]*\d|[?&](?:id|prop|propiedad|codigo|cod)=\d+|/alquiler/[^?#]*\d{4,})",
    re.I,
)
QUERY_KEEP = {"id", "prop", "propiedad", "codigo", "cod", "p", "ref", "propid", "property_id"}


class BloqueoError(Exception):
    """El portal respondió con bloqueo/captcha o error HTTP."""


# ---------------------------------------------------------------------------
# Modelo
# ---------------------------------------------------------------------------
@dataclass
class Listing:
    portal: str
    id: str
    url: str
    titulo: str = ""
    barrio: str = ""
    precio: str = ""
    expensas: str = ""
    direccion: str = ""
    descripcion: str = ""
    antiguedad_hint: str = ""
    filtro_antiguedad_portal: bool = False  # la URL ya filtraba "hasta 10 años"
    prefiltrado_portal: bool = False        # la URL ya filtraba alquiler + departamento
    url_propia: bool = True                 # False si el link es la página de búsqueda (sin ficha)
    modo_http: str = "auto"
    referer: str = ""
    fuente: str = ""

    @property
    def key(self) -> str:
        if self.id:
            return f"{self.portal.lower()}:{self.id}"
        return f"url:{normalizar_url(self.url)}"

    @property
    def url_key(self) -> str:
        return f"url:{normalizar_url(self.url)}"


def normalizar_url(url: str) -> str:
    try:
        p = urlparse(url.strip())
    except ValueError:
        return url
    query = sorted((k, v) for k, v in parse_qsl(p.query) if k.lower() in QUERY_KEEP)
    netloc = p.netloc.lower()
    if netloc.startswith("www."):
        netloc = netloc[4:]
    path = p.path.rstrip("/") or "/"
    return urlunparse(((p.scheme or "https").lower(), netloc, path, "", urlencode(query), ""))


# ---------------------------------------------------------------------------
# Cliente HTTP con rotación de UA, delays y modo "stealth"
# ---------------------------------------------------------------------------
def _parece_bloqueo(texto: str, url_final: str = "") -> bool:
    t = (texto or "")[:6000].lower()
    senales = (
        "<title>just a moment", "<title>attention required", "<title>access denied",
        "<title>un momento", "cf-browser-verification", "px-captcha", "/gz/account-verification",
        "awswaf", "web-risk-verification",
    )
    url_final = (url_final or "").lower()
    return (
        any(s in t for s in senales)
        or "account-verification" in url_final
        or "captcha/wall" in url_final
    )


class HttpClient:
    def __init__(self):
        self.session = requests.Session()
        self._cffi = None
        self._cloud = None
        self._ultimo = 0.0

    def _pausa(self):
        espera = random.uniform(config.DELAY_MIN, config.DELAY_MAX)
        transcurrido = time.monotonic() - self._ultimo
        if transcurrido < espera:
            time.sleep(espera - transcurrido)
        self._ultimo = time.monotonic()

    @staticmethod
    def _headers(extra=None, referer=None, json_=False, con_ua=True):
        h = {
            "Accept-Language": "es-AR,es;q=0.9,en;q=0.6",
            "Accept": "application/json, text/plain, */*" if json_
            else "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Cache-Control": "no-cache",
            "Pragma": "no-cache",
        }
        if con_ua:
            h["User-Agent"] = random.choice(USER_AGENTS)
        if referer:
            h["Referer"] = referer
        if extra:
            h.update(extra)
        return h

    def _get_requests(self, url, headers, referer, json_):
        r = self.session.get(url, headers=self._headers(headers, referer, json_), timeout=config.TIMEOUT)
        return r.status_code, r.text, str(r.url)

    def _get_cffi(self, url, headers, referer, json_):
        if cffi_requests is None:
            return None
        if self._cffi is None:
            self._cffi = cffi_requests.Session()
        # Con impersonate no pisamos el User-Agent: el fingerprint TLS y el UA deben coincidir.
        h = self._headers(headers, referer, json_, con_ua=False)
        target = random.choice(IMPERSONATE_TARGETS)
        try:
            r = self._cffi.get(url, impersonate=target, headers=h, timeout=config.TIMEOUT + 5)
        except Exception:
            if target == "chrome":
                raise
            r = self._cffi.get(url, impersonate="chrome", headers=h, timeout=config.TIMEOUT + 5)
        return r.status_code, r.text, str(r.url)

    def _get_cloud(self, url, headers, referer, json_):
        if cloudscraper is None:
            return None
        if self._cloud is None:
            self._cloud = cloudscraper.create_scraper(
                browser={"browser": "chrome", "platform": "windows", "desktop": True}
            )
        h = self._headers(headers, referer, json_, con_ua=False)
        r = self._cloud.get(url, headers=h, timeout=config.TIMEOUT + 5)
        return r.status_code, r.text, str(r.url)

    def get(self, url, *, modo="auto", headers=None, referer=None, json_=False) -> str:
        """
        modo = "requests": solo requests con UA rotativo.
        modo = "stealth":  curl_cffi (impersonate) -> cloudscraper.
        modo = "auto":     requests y, si bloquea, stealth.
        """
        orden = {
            "requests": ["requests"],
            "stealth": ["cffi", "cloud"],
            "auto": ["requests", "cffi", "cloud"],
        }.get(modo, ["requests", "cffi", "cloud"])
        errores = []
        for metodo in orden:
            try:
                self._pausa()
                resp = getattr(self, f"_get_{metodo}")(url, headers, referer, json_)
                if resp is None:
                    errores.append(f"{metodo}: librería no instalada")
                    continue
                status, texto, url_final = resp
                if status == 200 and not _parece_bloqueo(texto, url_final):
                    return texto
                errores.append(f"{metodo}: HTTP {status}{' (bloqueo)' if status == 200 else ''}")
            except Exception as e:  # noqa: BLE001
                errores.append(f"{metodo}: {type(e).__name__}: {str(e)[:120]}")
        raise BloqueoError(f"{url} -> {' | '.join(errores)}")

    def get_json(self, url, **kw):
        return json.loads(self.get(url, json_=True, **kw))


# ---------------------------------------------------------------------------
# Helpers de extracción
# ---------------------------------------------------------------------------
def _texto(el) -> str:
    if el is None:
        return ""
    return re.sub(r"\s+", " ", el.get_text(" ", strip=True)).strip()


def primer_precio(texto: str) -> str:
    m = PRECIO_RE.search(texto or "")
    return re.sub(r"\s+", " ", m.group(0)).strip() if m else ""


def extraer_expensas(texto: str) -> str:
    for patron in EXPENSAS_RES:
        m = patron.search(texto or "")
        if m:
            valor = re.sub(r"\s+", " ", m.group(1)).strip()
            if not re.match(MONEDA, valor, re.I):
                valor = "$ " + valor
            return valor
    return ""


def _fmt_num(n) -> str:
    try:
        return f"{int(float(n)):,}".replace(",", ".")
    except (TypeError, ValueError):
        return str(n or "")


def _dominio(url: str) -> str:
    d = urlparse(url).netloc.lower()
    return d[4:] if d.startswith("www.") else d


def _dedupe(listings):
    vistos, out = set(), []
    for item in listings:
        if item.key in vistos:
            continue
        vistos.add(item.key)
        out.append(item)
    return out


def _por_barrio(portal, urls, fn, reintento_pausa=0):
    """reintento_pausa > 0: los barrios bloqueados se reintentan una vez al final, tras esa pausa (seg)."""
    resultados, errores, consecutivos, fallidos = [], [], 0, {}
    for barrio, url in urls.items():
        try:
            items = fn(barrio, url)
            consecutivos = 0
            if items:
                log.info("%s | %s: %d avisos", portal, barrio, len(items))
            else:
                log.warning("%s | %s: 0 avisos. Revisá la URL/selectores: %s", portal, barrio, url)
            resultados.extend(items)
        except Exception as e:  # noqa: BLE001
            errores.append(f"{barrio}: {e}")
            fallidos[barrio] = url
            consecutivos += 1
            log.warning("%s | %s falló: %s", portal, barrio, e)
            if consecutivos >= config.MAX_FALLOS_CONSECUTIVOS and not resultados:
                raise RuntimeError(
                    f"{portal}: {consecutivos} bloqueos seguidos, se abandona esta corrida ({errores[-1]})"
                ) from e
    if fallidos and reintento_pausa and resultados:
        log.info("%s: reintento %d barrios bloqueados en %ds", portal, len(fallidos), reintento_pausa)
        time.sleep(reintento_pausa)
        for barrio, url in fallidos.items():
            try:
                items = fn(barrio, url)
                log.info("%s | %s (reintento): %d avisos", portal, barrio, len(items))
                resultados.extend(items)
            except Exception as e:  # noqa: BLE001
                log.warning("%s | %s (reintento) falló: %s", portal, barrio, e)
                time.sleep(reintento_pausa / 2)
    if errores and len(errores) == len(urls) and not resultados:
        raise RuntimeError(f"{portal}: fallaron todas las búsquedas ({errores[0]})")
    return resultados


# ---------------------------------------------------------------------------
# 1) Mercado Libre
# ---------------------------------------------------------------------------
def _ml_token() -> str:
    """ML_ACCESS_TOKEN directo, o token de aplicación con ML_CLIENT_ID + ML_CLIENT_SECRET."""
    token = os.getenv("ML_ACCESS_TOKEN", "").strip()
    if token:
        return token
    client_id = os.getenv("ML_CLIENT_ID", "").strip()
    client_secret = os.getenv("ML_CLIENT_SECRET", "").strip()
    if not (client_id and client_secret):
        return ""
    try:
        r = requests.post(
            "https://api.mercadolibre.com/oauth/token",
            data={"grant_type": "client_credentials", "client_id": client_id, "client_secret": client_secret},
            headers={"Accept": "application/json"},
            timeout=config.TIMEOUT,
        )
        r.raise_for_status()
        return r.json().get("access_token", "")
    except Exception as e:  # noqa: BLE001
        log.warning("No se pudo obtener token de Mercado Libre: %s", e)
        return ""


def scrape_mercadolibre(http: HttpClient):
    token = _ml_token()
    if not token:
        log.info("Mercado Libre: sin token de API; el listado web suele pedir captcha a bots (ver README)")
    if token:
        try:
            return _por_barrio(
                "Mercado Libre (API)",
                {b: b for b in config.BARRIOS},
                lambda b, _u: _ml_api(http, b, token),
            )
        except Exception as e:  # noqa: BLE001
            log.warning("API de Mercado Libre falló (%s); sigo con scraping web", e)
    return _por_barrio("Mercado Libre", config.MERCADOLIBRE_URLS, lambda b, u: _ml_html(http, b, u))


def _ml_api(http, barrio, token):
    params = {
        "category": config.ML_CATEGORIA,
        "state": config.ML_STATE_CABA,
        "q": f"departamento alquiler {barrio}",
        "limit": 50,
    }
    url = "https://api.mercadolibre.com/sites/MLA/search?" + urlencode(params)
    data = http.get_json(url, modo="requests", headers={"Authorization": f"Bearer {token}"})
    res = []
    for it in data.get("results", []):
        loc = it.get("location") or {}
        texto_loc = " ".join(
            filter(None, [
                loc.get("address_line", ""),
                (loc.get("neighborhood") or {}).get("name", ""),
                (loc.get("city") or {}).get("name", ""),
            ])
        )
        if (detectar_barrio(f"{texto_loc} {it.get('title', '')}") or "") != barrio:
            continue  # q es búsqueda libre: confirmamos el barrio
        attrs = it.get("attributes") or []
        attrs_txt = " · ".join(f"{a.get('name')}: {a.get('value_name')}" for a in attrs if a.get("value_name"))
        expensas = next((a.get("value_name") for a in attrs if a.get("id") == "MAINTENANCE_FEE"), "") or ""
        moneda = "US$" if it.get("currency_id") == "USD" else "$"
        res.append(Listing(
            portal="Mercado Libre", id=str(it.get("id", "")), url=it.get("permalink", ""),
            titulo=it.get("title", ""), barrio=barrio, precio=f"{moneda} {_fmt_num(it.get('price'))}",
            expensas=expensas, direccion=texto_loc, descripcion=attrs_txt, prefiltrado_portal=True,
        ))
    return res


def _ml_precio(card) -> str:
    amt = card.select_one(".andes-money-amount")
    if amt:
        simbolo = _texto(amt.select_one(".andes-money-amount__currency-symbol"))
        fraccion = _texto(amt.select_one(".andes-money-amount__fraction"))
        if fraccion:
            return f"{simbolo} {fraccion}".strip()
    return primer_precio(_texto(card))


def _ml_html(http, barrio, url):
    html = http.get(url, modo="auto", referer="https://www.mercadolibre.com.ar/")
    soup = BeautifulSoup(html, "lxml")
    res, vistos = [], set()
    for a in soup.find_all("a", href=True):
        m = ML_ID_RE.search(a["href"])
        if not m:
            continue
        mla = "MLA" + m.group(1)
        if mla in vistos:
            continue
        card = a.find_parent("li") or a.find_parent("div", class_=re.compile("poly-card|ui-search-result"))
        if card is None:
            continue
        vistos.add(mla)
        href = a["href"].split("#")[0]
        if "click" in _dominio(href) or "mercadolibre" not in _dominio(href):
            href = f"https://articulo.mercadolibre.com.ar/MLA-{m.group(1)}"
        titulo = (
            _texto(card.select_one(".poly-component__title, .ui-search-item__title, h2, h3"))
            or a.get_text(" ", strip=True)
        )
        ubic = _texto(card.select_one(
            ".poly-component__location, .ui-search-item__location, .ui-search-item__group__element--location"
        ))
        attrs = " · ".join(
            _texto(li) for li in card.select(
                ".poly-attributes_list__item, .poly-attributes-list__item, "
                ".ui-search-card-attributes__attribute, .poly-component__attributes-list li"
            )
        )
        res.append(Listing(
            portal="Mercado Libre", id=mla, url=href, titulo=titulo, barrio=barrio,
            precio=_ml_precio(card), direccion=ubic, descripcion=attrs, prefiltrado_portal=True,
        ))
    return res


# ---------------------------------------------------------------------------
# 2) Argenprop
# ---------------------------------------------------------------------------
def scrape_argenprop(http: HttpClient):
    return _por_barrio("Argenprop", config.ARGENPROP_URLS, lambda b, u: _argenprop_barrio(http, b, u))


def _argenprop_barrio(http, barrio, url):
    html = http.get(url, modo="auto", referer="https://www.argenprop.com/")
    soup = BeautifulSoup(html, "lxml")
    cards = soup.select("div.listing__item") or soup.select("[data-item-card]")
    res, vistos = [], set()
    for c in cards:
        a = c if (c.name == "a" and c.get("href")) else c.select_one("a[href]")
        if not a:
            continue
        href = urljoin("https://www.argenprop.com", a["href"])
        pid = c.get("data-item-card") or a.get("data-item-card") or ""
        if not pid:
            m = re.search(r"--(\d{5,})", href)
            pid = m.group(1) if m else ""
        clave = pid or normalizar_url(href)
        if clave in vistos:
            continue
        vistos.add(clave)
        precio_txt = _texto(c.select_one(".card__price"))
        exp_txt = _texto(c.select_one(".card__expenses"))
        titulo = (
            _texto(c.select_one(".card__title--primary"))
            or _texto(c.select_one(".card__title"))
            or _texto(c.select_one("h2, h3"))
        )
        desc = " · ".join(filter(None, [
            _texto(c.select_one(".card__title")),
            _texto(c.select_one(".card__info")),
            _texto(c.select_one(".card__main-features")),
            _texto(c.select_one(".card__common-data")),
        ]))
        res.append(Listing(
            portal="Argenprop", id=pid, url=href, titulo=titulo, barrio=barrio,
            precio=primer_precio(precio_txt) or precio_txt,
            expensas=extraer_expensas(exp_txt) or extraer_expensas(precio_txt) or exp_txt,
            direccion=_texto(c.select_one(".card__address")), descripcion=desc,
            filtro_antiguedad_portal=True, prefiltrado_portal=True,
            referer=url,
        ))
    return res


# ---------------------------------------------------------------------------
# 3) Zonaprop (curl_cffi impersonate -> cloudscraper)
# ---------------------------------------------------------------------------
def scrape_zonaprop(http: HttpClient):
    return _por_barrio("Zonaprop", config.ZONAPROP_URLS, lambda b, u: _zonaprop_barrio(http, b, u))


def _zonaprop_barrio(http, barrio, url):
    html = http.get(url, modo="stealth", referer="https://www.zonaprop.com.ar/")
    soup = BeautifulSoup(html, "lxml")
    cards = (
        soup.select('[data-qa="posting PROPERTY"]')
        or soup.select("div[data-id][data-to-posting]")
        or soup.select("[data-posting-type]")
    )
    res, vistos = [], set()
    for c in cards:
        href = c.get("data-to-posting") or ""
        if not href:
            a = c.select_one("a[href*='/propiedades/']") or c.select_one("a[href]")
            href = a["href"] if a else ""
        if not href:
            continue
        href = urljoin("https://www.zonaprop.com.ar", href)
        pid = c.get("data-id") or ""
        if not pid:
            m = re.search(r"-(\d{6,})\.html", href)
            pid = m.group(1) if m else ""
        clave = pid or normalizar_url(href)
        if clave in vistos:
            continue
        vistos.add(clave)
        desc_el = c.select_one('[data-qa="POSTING_CARD_DESCRIPTION"]')
        titulo = _texto(desc_el.select_one("h2, h3, a") if desc_el else None) or _texto(c.select_one("h2, h3"))
        precio_txt = _texto(c.select_one('[data-qa="POSTING_CARD_PRICE"]'))
        exp_txt = _texto(c.select_one('[data-qa="expensas"], [data-qa="POSTING_CARD_EXPENSES"]'))
        direccion = " ".join(filter(None, [
            _texto(c.select_one('[class*="location-address"], .postingAddress')),
            _texto(c.select_one('[data-qa="POSTING_CARD_LOCATION"]')),
        ]))
        desc = " · ".join(filter(None, [
            _texto(c.select_one('[data-qa="POSTING_CARD_FEATURES"]')),
            _texto(desc_el),
        ]))
        res.append(Listing(
            portal="Zonaprop", id=pid, url=href, titulo=titulo or direccion, barrio=barrio,
            precio=primer_precio(precio_txt) or precio_txt,
            expensas=extraer_expensas(exp_txt) or exp_txt,
            direccion=direccion, descripcion=desc,
            filtro_antiguedad_portal=True, prefiltrado_portal=True,
            modo_http="stealth", referer=url,
        ))
    return res


# ---------------------------------------------------------------------------
# Parser genérico (Roomix + inmobiliarias): JSON, __NEXT_DATA__, JSON-LD y tarjetas HTML
# ---------------------------------------------------------------------------
ID_KEYS = ("id", "property_id", "propertyid", "listing_id", "posting_id", "postingid",
           "code", "codigo", "reference_code", "ref", "sku")
URL_KEYS = ("url", "link", "permalink", "public_url", "publicurl", "web_url", "href",
            "detail_url", "slug", "path")
TITLE_KEYS = ("title", "titulo", "publication_title", "name", "nombre", "headline")
PRICE_KEYS = ("price", "precio", "prices", "operations", "amount", "rent", "valor",
              "offers", "price_amount", "monto")
DESC_KEYS = ("description", "descripcion", "rich_description", "features", "tags",
             "amenities", "caracteristicas")
EXP_KEYS = ("expenses", "expensas", "maintenance_fee", "expensas_valor", "common_expenses")
LOC_KEYS = ("location", "barrio", "neighborhood", "neighbourhood", "zona", "address",
            "fake_address", "direccion", "full_location", "ubicacion")
AGE_KEYS = ("age", "antiguedad", "building_age", "property_age", "antiquity")
OP_KEYS = ("operation_type", "operacion", "operation", "operations")


def _buscar(d: dict, keys):
    low = {str(k).lower(): v for k, v in d.items()}
    for k in keys:
        v = low.get(k)
        if v not in (None, "", [], {}):
            return v
    return None


def _plano(v, profundidad=0) -> str:
    if v is None or profundidad > 4:
        return ""
    if isinstance(v, (str, int, float)):
        return str(v)
    if isinstance(v, dict):
        preferidas = [v[k] for k in ("full_location", "name", "nombre", "value", "text", "operation_type")
                      if k in v and isinstance(v[k], (str, int, float))]
        if preferidas:
            return " ".join(str(p) for p in preferidas)
        return " ".join(_plano(x, profundidad + 1) for x in v.values() if isinstance(x, (str, int, float, dict)))
    if isinstance(v, list):
        return " ".join(_plano(x, profundidad + 1) for x in v[:40])
    return ""


def _precio_json(v, profundidad=0) -> str:
    if v is None or profundidad > 4:
        return ""
    if isinstance(v, bool):
        return ""
    if isinstance(v, (int, float)):
        return f"$ {_fmt_num(v)}" if v > 0 else ""
    if isinstance(v, str):
        return v.strip()
    if isinstance(v, dict):
        monto = _buscar(v, ("price", "amount", "value", "valor", "monto", "prices"))
        moneda = _buscar(v, ("currency", "currency_id", "moneda", "pricecurrency"))
        if isinstance(monto, (dict, list)):
            return _precio_json(monto, profundidad + 1)
        if monto is None:
            return ""
        try:
            numero = _fmt_num(monto) if float(monto) > 0 else ""
        except (TypeError, ValueError):
            numero = str(monto)
        if not numero:
            return ""
        return f"{moneda or '$'} {numero}".strip()
    if isinstance(v, list):
        for x in v:
            p = _precio_json(x, profundidad + 1)
            if p:
                return p
    return ""


def _dict_a_listing(d, base_url, portal, barrio_forzado):
    precio_raw = _buscar(d, PRICE_KEYS)
    if precio_raw is None:
        return None
    pid = _buscar(d, ID_KEYS)
    url = _buscar(d, URL_KEYS)
    titulo = _buscar(d, TITLE_KEYS)
    if isinstance(url, (dict, list)):
        url = None
    if isinstance(pid, (dict, list)):
        pid = None
    if not (pid or url):
        return None
    url_abs = urljoin(base_url, str(url)) if url else base_url
    if IMG_RE.search(url_abs):
        return None
    precio = _precio_json(precio_raw)
    if not precio or not re.search(r"\d", precio):
        return None
    desc = _plano(_buscar(d, DESC_KEYS))[:3000]
    loc = _plano(_buscar(d, LOC_KEYS))[:300]
    exp_raw = _buscar(d, EXP_KEYS)
    expensas = _precio_json(exp_raw) if exp_raw is not None else ""
    edad = _buscar(d, AGE_KEYS)
    hint = ""
    try:
        if edad is not None and int(float(edad)) >= 0:
            hint = f"antiguedad: {int(float(edad))} anos"
    except (TypeError, ValueError):
        hint = f"antiguedad: {edad}"
    operacion = _plano(_buscar(d, OP_KEYS))[:200]
    titulo_txt = (_plano(titulo) if titulo else loc)[:200]
    return Listing(
        portal=portal, id=str(pid) if pid else "", url=url_abs, titulo=titulo_txt,
        barrio=barrio_forzado or detectar_barrio(f"{titulo_txt} {loc} {desc}"),
        precio=precio, expensas=expensas, direccion=loc,
        descripcion=f"{operacion} {desc}".strip(), antiguedad_hint=hint,
        url_propia=bool(url),
    )


def extraer_de_json(data, base_url, portal, barrio_forzado=""):
    res = []

    def walk(o, profundidad=0):
        if profundidad > 14:
            return
        if isinstance(o, dict):
            item = _dict_a_listing(o, base_url, portal, barrio_forzado)
            if item:
                res.append(item)
                return
            for v in o.values():
                walk(v, profundidad + 1)
        elif isinstance(o, list):
            for v in o:
                walk(v, profundidad + 1)

    walk(data)
    return res


def _contenedor_tarjeta(a):
    nodo = a
    for _ in range(7):
        txt = nodo.get_text(" ", strip=True)
        n_precios = len(PRECIO_RE.findall(txt))
        if n_precios >= 1:
            if n_precios <= 3 and len(txt) <= 2000:
                return nodo
            return None  # subimos de más: abarca varias tarjetas
        if nodo.parent is None or nodo.parent.name in ("body", "html", "[document]"):
            break
        nodo = nodo.parent
    return None


def _primer_titulo(card) -> str:
    for sel in ("h1", "h2", "h3", "h4", "h5", "[class*=title]", "[class*=titulo]"):
        t = _texto(card.select_one(sel))
        if len(t) > 3:
            return t[:200]
    return ""


def _id_desde_url(url: str) -> str:
    p = urlparse(url)
    dom = _dominio(url)
    for k, v in parse_qsl(p.query):
        if k.lower() in QUERY_KEEP and v:
            return f"{dom}-{v}"
    nums = re.findall(r"\d{4,}", p.path)
    return f"{dom}-{max(nums, key=len)}" if nums else ""


def _tarjetas_html(soup, base_url, portal, barrio_forzado):
    res, vistos = [], set()
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if href.startswith(("javascript:", "mailto:", "tel:", "#", "whatsapp:")) or "wa.me" in href:
            continue
        abs_url = urljoin(base_url, href)
        if IMG_RE.search(abs_url) or not LINK_PROP_RE.search(abs_url):
            continue
        nurl = normalizar_url(abs_url)
        if nurl in vistos or nurl == normalizar_url(base_url):
            continue
        card = _contenedor_tarjeta(a)
        if card is None:
            continue
        vistos.add(nurl)
        texto_card = _texto(card)
        titulo = _primer_titulo(card) or a.get("title") or _texto(a)[:150]
        res.append(Listing(
            portal=portal, id=_id_desde_url(abs_url), url=abs_url, titulo=titulo,
            barrio=barrio_forzado or "", precio=primer_precio(texto_card),
            expensas=extraer_expensas(texto_card), descripcion=texto_card[:1500],
        ))
    return res


def _normalizar_entrada(entrada):
    if isinstance(entrada, str):
        entrada = {"url": entrada}
    url = entrada["url"].strip()
    nombre = entrada.get("nombre") or _dominio(url).split(".")[0].replace("-", " ").title()
    barrio = entrada.get("barrio", "")
    if barrio and barrio not in config.BARRIOS:
        log.warning("Barrio '%s' de %s no está en config.BARRIOS; se ignora", barrio, url)
        barrio = ""
    return {
        "url": url, "nombre": nombre, "barrio": barrio,
        "headers": dict(entrada.get("headers") or {}), "modo": entrada.get("modo", "auto"),
    }


def scrape_fuente_generica(http, cfg, portal):
    texto = http.get(cfg["url"], modo=cfg["modo"], headers=cfg["headers"])
    crudo = texto.lstrip()
    if crudo[:1] in ("{", "["):
        try:
            return _dedupe(extraer_de_json(json.loads(crudo), cfg["url"], portal, cfg["barrio"]))
        except ValueError:
            pass
    soup = BeautifulSoup(texto, "lxml")
    res = []
    for sc in soup.find_all("script"):
        tipo = (sc.get("type") or "").lower()
        if tipo in ("application/json", "application/ld+json") or sc.get("id") == "__NEXT_DATA__":
            try:
                data = json.loads(sc.string or sc.get_text() or "")
            except ValueError:
                continue
            res.extend(extraer_de_json(data, cfg["url"], portal, cfg["barrio"]))
    res.extend(_tarjetas_html(soup, cfg["url"], portal, cfg["barrio"]))
    for item in res:
        item.modo_http = cfg["modo"]
        item.referer = cfg["url"]
    return _dedupe(res)


def _scrape_lista(http, entradas, etiqueta, prefijo_portal, headers_extra=None):
    if not entradas:
        log.info("%s: sin URLs configuradas (ver README)", etiqueta)
        return []
    res, errores = [], []
    for entrada in entradas:
        cfg = _normalizar_entrada(entrada)
        if headers_extra:
            cfg["headers"] = {**headers_extra, **cfg["headers"]}
        portal = prefijo_portal or f"Inmobiliaria {cfg['nombre']}"
        try:
            items = scrape_fuente_generica(http, cfg, portal)
            log.info("%s | %s: %d avisos", etiqueta, cfg["nombre"], len(items))
            if not items:
                log.warning("%s | %s: 0 avisos. Si la web carga por JS, usá el endpoint de F12 -> Network",
                            etiqueta, cfg["url"])
            res.extend(items)
        except Exception as e:  # noqa: BLE001
            errores.append(f"{cfg['nombre']}: {e}")
            log.warning("%s | %s falló: %s", etiqueta, cfg["nombre"], e)
    if errores and len(errores) == len(entradas):
        raise RuntimeError(f"{etiqueta}: fallaron todas las URLs ({errores[0]})")
    return res


# ---------------------------------------------------------------------------
# 4) Roomix
# ---------------------------------------------------------------------------
# Roomix agrega avisos de Zonaprop, Argenprop e inmobiliarias. Sus páginas de búsqueda
# (/buscar/, permitidas en su robots.txt) traen los resultados como JSON ("initialResults")
# dentro del streaming de Next.js, ordenados por publicación más reciente.
NEXT_PUSH_RE = re.compile(r'self\.__next_f\.push\(\[1,"((?:[^"\\]|\\.)*)"\]\)')


def _roomix_resultados(html: str):
    partes = []
    for m in NEXT_PUSH_RE.finditer(html):
        try:
            partes.append(json.loads(f'"{m.group(1)}"'))
        except ValueError:
            continue
    blob = "".join(partes)
    marca = '"initialResults":'
    i = blob.find(marca)
    if i < 0:
        return []
    datos, _ = json.JSONDecoder().raw_decode(blob, i + len(marca))
    return datos if isinstance(datos, list) else []


def _roomix_barrio(http, barrio, url):
    html = http.get(url, modo="stealth", referer="https://roomix.ai/")
    res = []
    for it in _roomix_resultados(html):
        if (it.get("operation_type") or "alquiler") != "alquiler":
            continue
        ubicacion = f"{it.get('location_city') or ''} {it.get('location_address') or ''}"
        # la búsqueda por barrio incluye barrios vecinos (ej. Belgrano en Coghlan): solo los objetivo
        barrio_real = detectar_barrio(it.get("location_city") or "") or detectar_barrio(ubicacion)
        if not barrio_real:
            continue
        moneda = "US$" if (it.get("currency") or "").upper() == "USD" else "$"
        expensas = it.get("expenses")
        slug = it.get("slug") or ""
        if not slug:
            continue
        detalles = " · ".join(filter(None, [
            f"{it.get('rooms')} ambientes" if it.get("rooms") else "",
            f"{it.get('total_area_m2')} m2" if it.get("total_area_m2") else "",
            it.get("property_type") or "",
        ]))
        res.append(Listing(
            portal="Roomix", id=str(it.get("id") or slug), url=f"https://roomix.ai/propiedad/{slug}",
            titulo=it.get("title") or "", barrio=barrio_real,
            precio=f"{moneda} {_fmt_num(it.get('price'))}" if it.get("price") else "",
            expensas=f"$ {_fmt_num(expensas)}" if expensas else "",
            direccion=it.get("location_address") or "", descripcion=detalles,
            prefiltrado_portal=True, filtro_antiguedad_portal="hasta-10-anos" in url,
            modo_http="stealth", referer=url,
        ))
    return res


def scrape_roomix(http: HttpClient):
    res = []
    if config.ROOMIX_BARRIO_URLS:
        res.extend(_por_barrio("Roomix", config.ROOMIX_BARRIO_URLS, lambda b, u: _roomix_barrio(http, b, u),
                               reintento_pausa=20))
    if config.ROOMIX_URLS:
        headers = {}
        auth = os.getenv("ROOMIX_AUTH", "").strip()
        if auth:
            headers["Authorization"] = auth
        res.extend(_scrape_lista(http, config.ROOMIX_URLS, "Roomix (extra)", "Roomix", headers))
    return _dedupe(res)


def _texto_ficha_roomix(soup) -> str:
    """En la ficha de Roomix: desde 'Características principales' hasta antes de las secciones de otras propiedades."""
    texto = _texto(soup.find("main") or soup.body or soup)
    inicio = texto.find("Características principales")
    if inicio < 0:
        return ""
    texto = texto[inicio:inicio + 6000]
    for fin in ("Propiedades similares", "Otras propiedades", "También te puede interesar",
                "Preguntas frecuentes", "Ver más propiedades", "Propiedades cercanas"):
        j = texto.find(fin)
        if j > 0:
            texto = texto[:j]
    return texto


# ---------------------------------------------------------------------------
# 5) Inmobiliarias de barrio
# ---------------------------------------------------------------------------
def scrape_inmobiliarias(http: HttpClient):
    return _scrape_lista(http, config.URLS_INMOBILIARIAS, "Inmobiliarias", None)


# ---------------------------------------------------------------------------
# Enriquecimiento: abre la ficha para leer descripción completa
# ---------------------------------------------------------------------------
DESC_CLASS_KW = ("descrip", "description", "caracteristic", "features", "ficha", "specs",
                 "attributes", "amenities", "icon-feature", "andes-table", "ui-pdp-specs",
                 "section-description", "longdescription")
EXCLUIR_CLASS_KW = ("similar", "related", "relacionad", "recomend", "nav", "menu", "footer",
                    "header", "cookie", "breadcrumb", "carousel", "otras-prop", "more-prop")


def _valores_clave(data, clave, profundidad=0):
    if profundidad > 10:
        return
    if isinstance(data, dict):
        for k, v in data.items():
            if str(k).lower() == clave and isinstance(v, str):
                yield v
            else:
                yield from _valores_clave(v, clave, profundidad + 1)
    elif isinstance(data, list):
        for v in data:
            yield from _valores_clave(v, clave, profundidad + 1)


def enriquecer_detalle(http: HttpClient, item: Listing) -> None:
    if not item.url_propia:
        return
    html = http.get(item.url, modo=item.modo_http, referer=item.referer or None)
    soup = BeautifulSoup(html, "lxml")
    if "roomix.ai" in item.url:
        texto = _texto_ficha_roomix(soup)
        if texto:
            item.descripcion = f"{item.descripcion} | {texto}".strip(" |")[:10000]
            if not item.expensas:
                item.expensas = extraer_expensas(texto)
            return
    partes = []
    for sc in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(sc.string or "")
        except ValueError:
            continue
        partes.extend(_valores_clave(data, "description"))
    for attr, valor in (("property", "og:description"), ("name", "description")):
        meta = soup.find("meta", attrs={attr: valor})
        if meta and meta.get("content"):
            partes.append(meta["content"])
    for icono in soup.select('[class*="antiguedad"], [class*="antiquity"]'):
        cont = icono.parent if icono.name in ("i", "span", "svg", "img") and icono.parent else icono
        partes.append("antiguedad: " + _texto(cont))
    for el in soup.find_all(True):
        marca = (" ".join(el.get("class") or []) + " " + (el.get("id") or "")).lower()
        if not marca.strip() or any(k in marca for k in EXCLUIR_CLASS_KW):
            continue
        if not any(k in marca for k in DESC_CLASS_KW):
            continue
        txt = _texto(el)
        if 15 <= len(txt) <= 6000:
            partes.append(txt)
    unicos = []
    for p in sorted({re.sub(r"\s+", " ", x).strip() for x in partes if x}, key=len, reverse=True):
        if not any(p in u for u in unicos):
            unicos.append(p)
    texto = " | ".join(unicos)[:10000]
    if texto:
        item.descripcion = f"{item.descripcion} | {texto}".strip(" |")
    if not item.expensas:
        item.expensas = extraer_expensas(texto)
    if not item.precio:
        item.precio = primer_precio(texto)


# Registro de fuentes: (nombre, función)
FUENTES = [
    ("Mercado Libre", scrape_mercadolibre),
    ("Argenprop", scrape_argenprop),
    ("Zonaprop", scrape_zonaprop),
    ("Roomix", scrape_roomix),
    ("Inmobiliarias", scrape_inmobiliarias),
]
