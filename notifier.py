"""
Notificaciones.

1) ntfy (por defecto, sin cuentas ni contraseñas): una notificación push por depto
   al celular, con botón "Ver aviso". Canal: config.NTFY_TOPIC (o env NTFY_TOPIC).

2) Email por Gmail SMTP (opcional): si definís GMAIL_USER + GMAIL_APP_PASSWORD,
   además llega UN solo correo por corrida con todos los deptos agrupados.
       GMAIL_USER          cuenta de Gmail que envía
       GMAIL_APP_PASSWORD  contraseña de aplicación de 16 caracteres (NO la normal)
       DESTINATARIO_EMAIL  a quién llega (si falta, se usa GMAIL_USER)
"""
from __future__ import annotations

import html
import logging
import os
import smtplib
import ssl
import time
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formataddr, make_msgid

import requests

import config

log = logging.getLogger("notifier")

SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 465
TZ_AR = timezone(timedelta(hours=-3))

COLOR_PORTAL = {
    "Mercado Libre": "#f5c400",
    "Argenprop": "#e4002b",
    "Zonaprop": "#ff6000",
    "Roomix": "#6c5ce7",
}


def _e(texto) -> str:
    return html.escape(str(texto or ""), quote=True)


class EmailNotifier:
    def __init__(self):
        self.usuario = os.getenv("GMAIL_USER", "").strip()
        self.password = os.getenv("GMAIL_APP_PASSWORD", "").replace(" ", "").strip()
        self.destinatario = os.getenv("DESTINATARIO_EMAIL", "").strip() or self.usuario
        self.activo = bool(self.usuario and self.password and self.destinatario)
        if not self.activo:
            log.warning("Faltan GMAIL_USER / GMAIL_APP_PASSWORD: los avisos se imprimen por consola")

    # ------------------------------------------------------------------ envío
    def _enviar(self, asunto: str, cuerpo_html: str, cuerpo_texto: str) -> bool:
        if not self.activo:
            print("\n" + "=" * 70 + f"\nASUNTO: {asunto}\n" + "=" * 70 + "\n" + cuerpo_texto)
            return True

        msg = MIMEMultipart("alternative")
        msg["Subject"] = asunto
        msg["From"] = formataddr(("Monitor Deptos CABA", self.usuario))
        msg["To"] = self.destinatario
        msg["Message-ID"] = make_msgid(domain="monitor-deptos.local")
        msg.attach(MIMEText(cuerpo_texto, "plain", "utf-8"))
        msg.attach(MIMEText(cuerpo_html, "html", "utf-8"))

        contexto = ssl.create_default_context()
        for intento in range(1, 4):
            try:
                with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, context=contexto, timeout=30) as smtp:
                    smtp.login(self.usuario, self.password)
                    smtp.sendmail(self.usuario, [self.destinatario], msg.as_string())
                log.info("Email enviado: %s", asunto)
                return True
            except smtplib.SMTPAuthenticationError as e:
                log.error("Gmail rechazó el login (¿contraseña de aplicación correcta?): %s", e)
                return False
            except (smtplib.SMTPException, OSError) as e:
                log.warning("Fallo SMTP (intento %d/3): %s", intento, e)
                time.sleep(5 * intento)
        return False

    # -------------------------------------------------------- avisos nuevos
    def enviar_resumen(self, avisos) -> bool:
        """avisos: lista de (Listing, Resultado). Un solo email para todos."""
        if not avisos:
            return True
        ahora = datetime.now(TZ_AR)
        barrios = list(OrderedDict.fromkeys(r.barrio for _, r in avisos))
        n = len(avisos)
        asunto = (
            f"🏠 {n} depto{'s' if n != 1 else ''} nuevo{'s' if n != 1 else ''} en alquiler · "
            f"{', '.join(barrios[:4])}{'…' if len(barrios) > 4 else ''} · {ahora:%d/%m %H:%M}"
        )
        return self._enviar(asunto, self._html(avisos, ahora), self._texto(avisos, ahora))

    def enviar_mensaje(self, asunto: str, texto: str) -> bool:
        cuerpo = (
            '<div style="font-family:Arial,Helvetica,sans-serif;font-size:14px;color:#222;'
            'max-width:640px;margin:auto;padding:16px">'
            + "".join(f"<p style='margin:0 0 8px'>{_e(linea)}</p>" for linea in texto.splitlines() if linea.strip())
            + "</div>"
        )
        return self._enviar(asunto, cuerpo, texto)

    # ---------------------------------------------------------------- HTML
    @staticmethod
    def _ordenar(avisos):
        # agrupados por barrio, y dentro de cada barrio los con cochera primero
        return sorted(avisos, key=lambda x: (x[1].barrio, not x[1].cochera.startswith("🚗")))

    def _html(self, avisos, ahora) -> str:
        tarjetas = []
        barrio_actual = None
        for item, res in self._ordenar(avisos):
            if res.barrio != barrio_actual:
                barrio_actual = res.barrio
                tarjetas.append(
                    f'<tr><td style="padding:18px 0 6px;font-size:13px;font-weight:bold;'
                    f'letter-spacing:.5px;text-transform:uppercase;color:#555">📍 {_e(barrio_actual)}</td></tr>'
                )
            color = COLOR_PORTAL.get(item.portal, "#2d3436")
            con_cochera = res.cochera.startswith("🚗")
            badge_cochera = (
                f'<span style="display:inline-block;padding:3px 8px;border-radius:10px;font-size:12px;'
                f'background:{"#e3f7e8" if con_cochera else "#f1f2f6"};'
                f'color:{"#1e7e34" if con_cochera else "#555"}">{_e(res.cochera)}</span>'
            )
            direccion = (
                f'<div style="color:#666;font-size:13px;margin-top:2px">{_e(item.direccion)}</div>'
                if item.direccion else ""
            )
            tarjetas.append(f"""
<tr><td style="padding:6px 0">
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0"
         style="border:1px solid #e5e5e5;border-left:5px solid {color};border-radius:8px;background:#fff">
    <tr><td style="padding:14px 16px">
      <div style="font-size:12px;color:{color};font-weight:bold">{_e(item.portal)}</div>
      <div style="font-size:16px;font-weight:bold;color:#222;margin-top:4px">{_e(item.titulo[:160] or "Departamento en alquiler")}</div>
      {direccion}
      <table role="presentation" cellpadding="0" cellspacing="0" style="margin-top:10px;font-size:14px;color:#333">
        <tr><td style="padding:2px 12px 2px 0;color:#777">💰 Precio</td><td style="font-weight:bold">{_e(item.precio or "Consultar")}</td></tr>
        <tr><td style="padding:2px 12px 2px 0;color:#777">🧾 Expensas</td><td>{_e(item.expensas or "No informadas")}</td></tr>
        <tr><td style="padding:2px 12px 2px 0;color:#777">🏗️ Antigüedad</td><td>{_e(res.antiguedad)}</td></tr>
        <tr><td style="padding:2px 12px 2px 0;color:#777">📍 Barrio</td><td>{_e(res.barrio)}</td></tr>
      </table>
      <div style="margin-top:10px">{badge_cochera}</div>
      <div style="margin-top:14px">
        <a href="{_e(item.url)}" target="_blank"
           style="display:inline-block;background:{color};color:#fff;text-decoration:none;
                  padding:9px 16px;border-radius:6px;font-weight:bold;font-size:14px">Ver aviso →</a>
      </div>
    </td></tr>
  </table>
</td></tr>""")

        n = len(avisos)
        return f"""<!DOCTYPE html>
<html lang="es"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width"></head>
<body style="margin:0;padding:0;background:#f4f5f7">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#f4f5f7">
<tr><td align="center" style="padding:20px 10px">
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0"
         style="max-width:640px;font-family:Arial,Helvetica,sans-serif">
    <tr><td style="background:#1f2a44;color:#fff;padding:18px 20px;border-radius:8px">
      <div style="font-size:20px;font-weight:bold">🏠 {n} departamento{'s' if n != 1 else ''} nuevo{'s' if n != 1 else ''}</div>
      <div style="font-size:13px;opacity:.8;margin-top:4px">Alquiler · a estrenar o hasta 10 años · {ahora:%d/%m/%Y %H:%M} hs</div>
    </td></tr>
    {''.join(tarjetas)}
    <tr><td style="padding:18px 4px;font-size:11px;color:#999;text-align:center">
      Monitor automático · Mercado Libre, Argenprop, Zonaprop, Roomix e inmobiliarias de barrio.<br>
      Verificá siempre antigüedad y cochera en el aviso original.
    </td></tr>
  </table>
</td></tr></table>
</body></html>"""

    def _texto(self, avisos, ahora) -> str:
        lineas = [f"{len(avisos)} departamento(s) nuevo(s) — {ahora:%d/%m/%Y %H:%M}", ""]
        for item, res in self._ordenar(avisos):
            lineas += [
                f"[{item.portal}] {item.titulo[:160]}",
                f"  Barrio: {res.barrio}" + (f" — {item.direccion}" if item.direccion else ""),
                f"  Precio: {item.precio or 'Consultar'} | Expensas: {item.expensas or 'No informadas'}",
                f"  {res.cochera} | Antigüedad: {res.antiguedad}",
                f"  {item.url}",
                "",
            ]
        return "\n".join(lineas)


# ---------------------------------------------------------------------------
# ntfy: notificaciones push gratis, sin cuenta (https://ntfy.sh)
# ---------------------------------------------------------------------------
class NtfyNotifier:
    def __init__(self):
        self.servidor = os.getenv("NTFY_SERVER", "").strip() or config.NTFY_SERVER
        self.topic = os.getenv("NTFY_TOPIC", "").strip() or config.NTFY_TOPIC
        self.activo = bool(self.topic)

    def _post(self, payload: dict) -> bool:
        payload = {"topic": self.topic, **payload}
        for intento in range(1, 4):
            try:
                r = requests.post(self.servidor, json=payload, timeout=20)
                if r.status_code == 429:
                    time.sleep(10 * intento)
                    continue
                r.raise_for_status()
                return True
            except requests.RequestException as e:
                log.warning("Fallo ntfy (intento %d/3): %s", intento, e)
                time.sleep(3 * intento)
        return False

    def enviar_aviso(self, item, res) -> bool:
        con_cochera = res.cochera.startswith("🚗")
        lineas = [
            f"📍 {res.barrio}" + (f" · {item.direccion}" if item.direccion else ""),
            f"💰 {item.precio or 'Consultar'}  |  🧾 Expensas: {item.expensas or 'No informadas'}",
            res.cochera,
            f"🏗️ Antigüedad: {res.antiguedad}",
            f"🔎 {item.portal}",
        ]
        payload = {
            "title": f"🏠 {res.barrio}: {(item.titulo or 'Depto en alquiler')[:90]}",
            "message": "\n".join(lineas),
            "tags": ["house", "red_car"] if con_cochera else ["house"],
            "priority": 4,
        }
        if item.url.startswith("http"):
            payload["click"] = item.url
            payload["actions"] = [{"action": "view", "label": "Ver aviso", "url": item.url, "clear": True}]
        ok = self._post(payload)
        time.sleep(1)  # ntfy.sh limita ráfagas: vamos de a una
        return ok

    def enviar_mensaje(self, titulo: str, texto: str) -> bool:
        return self._post({"title": titulo, "message": texto[:3500], "priority": 3})


# ---------------------------------------------------------------------------
# Notificador combinado: ntfy siempre (si hay canal) + email si está configurado
# ---------------------------------------------------------------------------
class Notificador:
    def __init__(self):
        self.ntfy = NtfyNotifier()
        self.email = EmailNotifier() if os.getenv("GMAIL_USER") else None
        if self.ntfy.activo:
            log.info("Notificaciones push por ntfy al canal '%s'", self.ntfy.topic)
        if not self.ntfy.activo and not (self.email and self.email.activo):
            log.warning("Sin canal de notificación configurado: los avisos se imprimen por consola")

    def enviar_resumen(self, avisos):
        """Devuelve la lista de Listing efectivamente notificados."""
        if not avisos:
            return []
        if self.ntfy.activo:
            enviados = [item for item, res in avisos if self.ntfy.enviar_aviso(item, res)]
            if self.email and self.email.activo:
                self.email.enviar_resumen(avisos)
            return enviados
        destino = self.email or EmailNotifier()
        return [item for item, _ in avisos] if destino.enviar_resumen(avisos) else []

    def enviar_mensaje(self, titulo: str, texto: str) -> bool:
        ok = True
        if self.ntfy.activo:
            ok = self.ntfy.enviar_mensaje(titulo, texto)
        if self.email and self.email.activo:
            ok = self.email.enviar_mensaje(titulo, texto) and ok
        if not self.ntfy.activo and not (self.email and self.email.activo):
            print(f"\n{titulo}\n{texto}")
        return ok

    def _texto(self, avisos, ahora) -> str:
        return EmailNotifier._texto(EmailNotifier.__new__(EmailNotifier), avisos, ahora)
