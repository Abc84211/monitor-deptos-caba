"""
Monitor de departamentos en alquiler nuevos (a estrenar / hasta 10 años) en CABA.

Uso:
    python main.py              # corrida normal
    python main.py --dry-run    # no manda email ni guarda vistos.json
    python main.py --sin-siembra  # alerta todo aunque el portal se vea por primera vez

Flujo:
  1. Corre todos los portales en paralelo (cada uno aislado con try/except).
  2. Deduplica contra vistos.json (IDs + links normalizados).
  3. La primera vez que un portal devuelve avisos se "siembra": se marcan como vistos
     sin alertar, para no recibir cientos de avisos viejos.
  4. Para los nuevos: filtro rápido -> abre la ficha -> filtro completo.
  5. Notifica (push por ntfy y, si está configurado, un email agrupado) y recién ahí
     marca como vistos (si falla el envío, se reintentan en la próxima corrida).
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import config
from filtros import evaluar
from notifier import Notificador
from scrapers import FUENTES, HttpClient, enriquecer_detalle

ARCHIVO_VISTOS = Path(__file__).with_name("vistos.json")
TZ_AR = timezone(timedelta(hours=-3))
log = logging.getLogger("main")


class Historial:
    def __init__(self, path: Path):
        self.path = path
        self.vistos: dict[str, str] = {}
        self.sembrados: set[str] = set()
        self.cambios = False
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            self.vistos = dict(data.get("vistos") or {})
            self.sembrados = set(data.get("sembrados") or [])
        except FileNotFoundError:
            log.info("vistos.json no existe: se crea uno nuevo")
        except (ValueError, OSError) as e:
            log.error("vistos.json ilegible (%s): se arranca vacío", e)

    def visto(self, item) -> bool:
        if item.key in self.vistos:
            return True
        return item.url_propia and item.url_key in self.vistos

    def marcar(self, item):
        ts = datetime.now(TZ_AR).isoformat(timespec="seconds")
        self.vistos[item.key] = ts
        if item.url_propia:
            self.vistos[item.url_key] = ts
        self.cambios = True

    def guardar(self):
        if not self.cambios:
            log.info("vistos.json sin cambios")
            return
        data = {
            "version": 1,
            "actualizado": datetime.now(TZ_AR).isoformat(timespec="seconds"),
            "sembrados": sorted(self.sembrados),
            "vistos": dict(sorted(self.vistos.items())),
        }
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, self.path)
        log.info("vistos.json guardado (%d claves)", len(self.vistos))


def correr_fuente(nombre, funcion):
    http = HttpClient()
    try:
        items = funcion(http)
        for item in items:
            item.fuente = nombre
        log.info("✔ %s: %d avisos en total", nombre, len(items))
        return nombre, http, items, None
    except Exception as e:  # noqa: BLE001 — un portal caído no frena al resto
        log.error("✖ %s falló: %s", nombre, e)
        return nombre, http, [], str(e)


def main() -> int:
    parser = argparse.ArgumentParser(description="Monitor de deptos nuevos en CABA")
    parser.add_argument("--dry-run", action="store_true", help="no notifica ni guarda vistos.json")
    parser.add_argument("--sin-siembra", action="store_true", help="no silenciar la primera corrida de cada portal")
    args = parser.parse_args()

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
                        datefmt="%H:%M:%S")

    historial = Historial(ARCHIVO_VISTOS)
    notifier = Notificador()
    sembrar = not args.sin_siembra and os.getenv("SEMBRAR", "true").lower() != "false"

    # 1) Scraping en paralelo (un cliente HTTP por portal => delays independientes)
    fuentes = [(n, f) for n, f in FUENTES if config.PORTALES_ACTIVOS.get(n, True)]
    clientes, errores, todos = {}, {}, []
    with ThreadPoolExecutor(max_workers=max(1, len(fuentes))) as pool:
        for nombre, http, items, error in pool.map(lambda nf: correr_fuente(*nf), fuentes):
            clientes[nombre] = http
            todos.extend(items)
            if error:
                errores[nombre] = error

    # 2) Dedupe dentro de la corrida
    unicos, claves = [], set()
    for item in todos:
        if item.key not in claves:
            claves.add(item.key)
            unicos.append(item)

    # 3) Siembra por portal (primera vez que se ve)
    sembrados_ahora = {}
    if sembrar:
        for item in unicos:
            grupo = f"{item.portal} | {item.barrio}" if item.barrio else item.portal
            if grupo not in historial.sembrados:
                sembrados_ahora.setdefault(grupo, []).append(item)
        for portal, items in sembrados_ahora.items():
            for item in items:
                historial.marcar(item)
            historial.sembrados.add(portal)
            log.info("Siembra %s: %d avisos existentes marcados como vistos sin alertar", portal, len(items))

    nuevos = [i for i in unicos if not historial.visto(i)]
    log.info("Avisos únicos: %d | nuevos: %d", len(unicos), len(nuevos))

    # 4) Filtrado + enriquecimiento
    aprobados, descartados, pendientes, detalles = [], 0, 0, 0
    for item in nuevos:
        if len(aprobados) >= config.MAX_ALERTAS_POR_CORRIDA:
            pendientes += 1
            continue
        res = evaluar(item)
        if not res.ok and res.codigo != "barrio":
            log.info("Descartado (%s) %s", res.motivo, item.url)
            historial.marcar(item)
            descartados += 1
            continue
        if detalles < config.MAX_DETALLES_POR_CORRIDA and item.url_propia:
            try:
                enriquecer_detalle(clientes.get(item.fuente) or HttpClient(), item)
                detalles += 1
            except Exception as e:  # noqa: BLE001
                log.info("No se pudo abrir la ficha %s: %s", item.url, e)
            res = evaluar(item)
        if not res.ok:
            log.info("Descartado (%s) %s", res.motivo, item.url)
            historial.marcar(item)
            descartados += 1
            continue
        aprobados.append((item, res))

    # 5) Un solo email por corrida
    if aprobados:
        if args.dry_run:
            print(notifier._texto(aprobados, datetime.now(TZ_AR)))
        else:
            enviados = notifier.enviar_resumen(aprobados)
            for item in enviados:
                historial.marcar(item)
            if len(enviados) < len(aprobados):
                log.error("No se pudieron notificar %d avisos: se reintentan en la próxima corrida",
                          len(aprobados) - len(enviados))

    if sembrados_ahora and not args.dry_run:
        detalle = "\n".join(f"• {p}: {len(i)} avisos existentes" for p, i in sembrados_ahora.items())
        notifier.enviar_mensaje(
            "✅ Monitor de deptos: portales inicializados",
            "Estos portales se vieron por primera vez. Sus avisos actuales quedaron como vistos "
            "y desde ahora solo vas a recibir los nuevos:\n" + detalle,
        )

    if errores and config.NOTIFICAR_ERRORES and not args.dry_run:
        notifier.enviar_mensaje(
            "⚠️ Monitor de deptos: portales con error",
            "\n".join(f"• {n}: {e[:300]}" for n, e in errores.items()),
        )

    if not args.dry_run:
        historial.guardar()

    log.info(
        "Resumen: %d alertados | %d descartados | %d pendientes | %d fichas abiertas | errores: %s",
        len(aprobados), descartados, pendientes, detalles, ", ".join(errores) or "ninguno",
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
