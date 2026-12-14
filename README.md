# Monitor de deptos nuevos en alquiler: CABA (zona noroeste)

Revisa Mercado Libre, Roomix (que agrupa los avisos de Zonaprop, Argenprop e inmobiliarias), Zonaprop, Argenprop,
Liderprop (red de inmobiliarias de barrio) y Lincoln Propiedades cada 15 minutos
(de lunes a sábado, de 9 a 20 hs de Argentina) y te manda una **notificación push al celular** (app ntfy,
sin cuenta ni contraseña) por cada uno de los departamentos nuevos (a estrenar o de hasta 10 años) en Villa del Parque, Villa Devoto,
Villa Pueyrredón, Saavedra, Villa Urquiza, Coghlan, Versalles, Villa Real y Monte Castro.

```
.
├── .github/workflows/monitor.yml   # GitHub Actions: cron + auto-commit de vistos.json
├── config.py                       # barrios, URLs, Roomix, URLS_INMOBILIARIAS, límites
├── filtros.py                      # antigüedad, cochera, barrio, venta/temporario
├── scrapers.py                     # un scraper por portal + parser genérico
├── notifier.py                     # push por ntfy (+ email por Gmail opcional)
├── main.py                         # orquestación, deduplicación y siembra
├── requirements.txt
└── vistos.json                     # historial de IDs y links ya vistos
```

## Probar en tu PC

```powershell
pip install -r requirements.txt
python main.py --dry-run
```

`--dry-run` no notifica ni toca `vistos.json`: muestra por consola qué encontró cada portal.
Si un barrio da "0 avisos", abrí esa URL en el navegador, poné los filtros a mano y pegá la URL
resultante en el diccionario correspondiente de `config.py` (`ARGENPROP_URLS`, `ZONAPROP_URLS`, …).

**Primera corrida:** cada portal se "siembra": los avisos que ya existían quedan marcados como
vistos sin mandarte nada, y recibís una notificación corta de confirmación. Desde la segunda corrida
solo llegan los nuevos.

---

## Recibir las alertas en el celular (1 minuto)

1. Instalá **ntfy** (gratis) desde Play Store o App Store.
2. Tocá **+** y suscribite al canal que guardaste en el secret `NTFY_TOPIC` (servidor por defecto, `ntfy.sh`).
3. Listo. Cada depto nuevo llega como notificación con barrio, precio, expensas, cochera,
   antigüedad y un botón "Ver aviso".

> El nombre del canal se guarda en el secret `NTFY_TOPIC` de GitHub (no en el código), porque
> cualquiera que lo conozca puede leer las notificaciones. Para probar en tu PC:
> `$env:NTFY_TOPIC="nombre-del-canal"; python main.py`

## Dejarlo corriendo en GitHub

1. Creá un repositorio en GitHub y subí todos estos archivos, incluida la carpeta `.github`.
   Si el repo es **público**, los minutos de Actions son ilimitados. Si es privado, tenés
   2.000 min/mes gratis y el cron hace unas 1.150 corridas por mes.
2. En *Settings → Actions → General → Workflow permissions* elegí **Read and write permissions**
   (así puede guardar `vistos.json`).
3. Opcional: en *Settings → Secrets and variables → Actions* cargá `ML_CLIENT_ID` y `ML_CLIENT_SECRET`
   (API oficial de Mercado Libre, ver abajo) o `NTFY_TOPIC`.
4. En *Actions → Monitor deptos CABA → Run workflow* lanzá la primera corrida. Cada portal informa
   en el log cuántos avisos leyó. Desde ahí corre solo cada 15 minutos.
5. **Email opcional:** si además querés un mail agrupado por corrida, cargá `GMAIL_USER`,
   `GMAIL_APP_PASSWORD` (contraseña de aplicación de <https://myaccount.google.com/apppasswords>) y
   `DESTINATARIO_EMAIL`.

> GitHub puede atrasar unos minutos los cron en horas pico, y pausa los workflows programados
> si el repo no tiene actividad en 60 días. Si pasa eso, aparece un botón "Enable workflow" en Actions.

---

## Cómo sacar la URL exacta de Roomix o de una inmobiliaria (Chrome → F12 → Network)

1. Abrí la web (por ejemplo roomix.ai o la de la inmobiliaria) y buscá **alquiler + departamentos +
   el barrio**. Si la URL de la barra ya trae los filtros y el listado aparece al ver el código
   fuente (`Ctrl+U`, buscá un precio), **pegá esa URL directamente** en `URLS_INMOBILIARIAS`.
2. Si el listado se carga por JavaScript (en `Ctrl+U` no aparecen los precios), apretá **F12 →
   pestaña Network → filtro "Fetch/XHR"** y recargá la página (`F5`).
3. Buscá el request cuya respuesta (pestaña *Preview*) tenga la lista de propiedades: un JSON con
   `price`/`precio`, `title`/`address` e `id`. En sitios Tokko suele llamarse `search`,
   `properties` o `get_search_results`. En Xintel, algo como `buscar` o `listado`.
4. Clic derecho sobre el request → **Copy → Copy URL** y pegala en `config.py`:
   ```python
   URLS_INMOBILIARIAS = [
       {"nombre": "Bonillo", "url": "https://...la-url-copiada..."},
   ]
   ROOMIX_URLS = ["https://...endpoint-de-roomix..."]
   ```
   Si en *Headers → Request Headers* ves un `Authorization: Bearer ...`, guardá ese valor en el
   secret `ROOMIX_AUTH` (o en `"headers": {...}` para una inmobiliaria). Ojo: esos tokens suelen vencer.
5. Probá con `python main.py --dry-run` y revisá que esa fuente diga "N avisos" en el log.
   El parser genérico entiende JSON, `__NEXT_DATA__`, JSON-LD y tarjetas HTML con links tipo
   `/p/123…`, `/propiedad…`, `/ficha…`.

## Reglas de filtrado

- **Antigüedad:** las URLs ya filtran por "hasta 10 años". Además se lee el texto y se descarta
  cualquier aviso que diga reciclado, edificio antiguo o de época, estilo francés, "década del 70",
  una antigüedad mayor a 10 años o un año de construcción viejo. Si el aviso no informa antigüedad,
  igual se alerta con la leyenda "verificar" (`ACEPTAR_ANTIGUEDAD_DESCONOCIDA` en `config.py`).
- **Cochera (no excluyente):** busca cochera, garage, guardacoche, estacionamiento y parking en el
  título, la descripción y la ficha. Entiende "sin cochera" y "cocheras: 0" como negativos, y
  "cochera opcional" como opcional. Etiquetas: `🚗 CON COCHERA` / `🏢 Sin cochera / Consultar`.
- **Deduplicación:** `vistos.json` guarda `portal:id` y el link normalizado (sin parámetros de
  tracking). Un aviso que ya se alertó o se descartó no vuelve a aparecer.

## Fuentes y cobertura (probado el 14/12/2026)

| Fuente | Qué trae | Desde GitHub |
|---|---|---|
| Roomix | Avisos de **Zonaprop + Argenprop + inmobiliarias**, ordenados por más recientes; la ficha trae antigüedad y cochera | se verifica en cada corrida |
| Mercado Libre | Listado web por barrio | ✅ 349 avisos |
| Liderprop | Red de inmobiliarias de barrio, una búsqueda por barrio | se verifica en cada corrida |
| Lincoln Propiedades | Web propia (Tokko), todos sus alquileres | se verifica en cada corrida |
| Zonaprop / Argenprop directo | Bloquean IPs de datacenter (403 / 405) | ❌ cubiertos vía Roomix |

## Limitaciones a tener en cuenta

- **Zonaprop:** funciona. Con `curl_cffi` devolvió 30 avisos por barrio, y la URL filtrada quedó confirmada
  ("Departamentos más recientes hasta 10 años en alquiler en Coghlan"). Desde las IPs de GitHub
  Actions puede haber corridas bloqueadas por Cloudflare; el resto de los portales sigue igual.
- **Mercado Libre:** el listado web funciona de forma **intermitente**. En una prueba trajo 355 avisos y en
  otra redirigió a un captcha. Además, la API sin token responde 403. La vía oficial es crear una app gratis en <https://developers.mercadolibre.com.ar>
  ("Mis aplicaciones") y cargar `ML_CLIENT_ID` y `ML_CLIENT_SECRET` como secrets: el monitor pide el token
  solo y usa la API. Sin esos secrets, Mercado Libre queda como "bloqueado" en el log y no corta nada.
- **Argenprop:** responde con un **desafío anti-bot de AWS WAF** (HTTP 202). El monitor no intenta
  resolver captchas ni desafíos JS: lo registra como bloqueo y sigue con lo demás. Alternativa:
  crear una alerta por email desde la propia web de Argenprop con los mismos filtros.
- Los portales cambian su HTML: si un portal empieza a dar 0 avisos, hay que ajustar los
  selectores en `scrapers.py` o la URL en `config.py`.
- Los portales cambian su HTML: si un portal empieza a dar 0 avisos, hay que ajustar los
  selectores en `scrapers.py` o la URL en `config.py`.
