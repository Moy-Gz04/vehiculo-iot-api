"""Catálogo público y pruebas temporales de Invitado sobre unidades de EXHIBICIÓN.

- Reserva EXCLUSIVA por unidad (fila bloqueada con FOR UPDATE: dos invitados no la obtienen a la vez).
- Tiempo máximo MINUTOS_PRUEBA; solo comandos aptos para invitado; nunca unidades vendidas.
- Cierre seguro: al vencer, al finalizar o si el navegador deja de dar señales SIN_SENAL_S segundos,
  se cancela la DEMO en curso, se envía «soltar» (detener) al vehículo, se revoca el token y se cierran sus WSS.
"""
import asyncio
import logging
import secrets
import time
from typing import Optional

from app.errores import Conflicto, NoEncontrado, Prohibido
from app.repositorios.comercial import RepositorioComercial
from app.seguridad.permisos import Permisos, Pilotos
from app.seguridad.sesiones import Actor, LimiteIntentos, ServicioSesiones, hash_token, DemasiadosIntentos

log = logging.getLogger("invitados")

MINUTOS_PRUEBA = 5
SIN_SENAL_S = 45


class ServicioInvitados:
    def __init__(self, repo: RepositorioComercial, permisos: Permisos, pilotos: Pilotos,
                 sesiones: ServicioSesiones, auditoria, ws, ejecutor, comandos) -> None:
        self.repo, self.permisos, self.pilotos, self.sesiones = repo, permisos, pilotos, sesiones
        self.aud, self.ws, self.ejecutor, self.comandos = auditoria, ws, ejecutor, comandos
        self.limite = LimiteIntentos(4, 600)            # 4 pruebas por IP cada 10 min
        self._senal: dict[int, float] = {}              # id_sesion -> última señal (monotonic)

    # ---------------- Catálogo ----------------
    def catalogo(self) -> list[dict]:
        salida = []
        exhib = self.repo.unidades_exhibicion()
        for m in self.repo.listar_modelos(solo_publicos=True):
            caps = self.repo.capacidades(m["id_modelo"])
            propias = [u for u in exhib if u["id_modelo"] == m["id_modelo"]]
            salida.append({
                "id_modelo": m["id_modelo"], "nombre": m["nombre"], "descripcion": m["descripcion"],
                "imagen_url": m["imagen_url"],
                "capacidades": [c["nombre_comando"] for c in caps],
                "comandos_invitado": [c["nombre_comando"] for c in caps if c["apto_invitado"]],
                "unidades_exhibicion": len(propias),
                "disponibles_para_prueba": sum(1 for u in propias if not u["ocupada"]),
                "minutos_prueba": MINUTOS_PRUEBA,
            })
        return salida

    # ---------------- Sesión de prueba ----------------
    def iniciar(self, id_modelo: int, ip: str) -> dict:
        if not self.limite.registrar(ip):
            raise DemasiadosIntentos("Ya solicitaste varias pruebas. Espera unos minutos.")
        m = self.repo.modelo(id_modelo)
        if not m or not m["publico"] or not m["activo"]:
            raise NoEncontrado("Ese modelo no está en el catálogo público")
        libres = [u for u in self.repo.unidades_exhibicion(id_modelo) if not u["ocupada"]]
        if not libres:
            raise Conflicto("Todas las unidades de exhibición de este modelo están ocupadas. Intenta en unos minutos.")
        token = secrets.token_urlsafe(32)
        for u in libres:
            r = self.repo.crear_reserva(u["id_vehiculo"], hash_token(token), MINUTOS_PRUEBA)
            if r:
                id_sesion, id_reserva = r
                self._senal[id_sesion] = time.monotonic()
                self.aud.registrar(Actor(rol="INVITADO", id_sesion=id_sesion), "INVITADO_INICIO",
                                   f"unidad:{u['id_vehiculo']}", detalle=f"reserva {id_reserva} · {MINUTOS_PRUEBA} min")
                return {"token": token, "id_vehiculo": u["id_vehiculo"], "vehiculo": u["nombre"], "modelo": m["nombre"],
                        "expira_en_s": MINUTOS_PRUEBA * 60, "comandos": self.comandos_invitado(id_modelo)}
        raise Conflicto("La unidad acaba de ser reservada por otra persona. Intenta de nuevo.")

    def comandos_invitado(self, id_modelo: int) -> list[str]:
        return ["DETENER"] + [c["nombre_comando"] for c in self.repo.capacidades(id_modelo)
                              if c["apto_invitado"] and c["nombre_comando"] != "DETENER"]

    def estado(self, actor: Actor) -> dict:
        if actor.rol != "INVITADO":
            raise Prohibido("Solo para sesiones de invitado")
        r = self.repo.reserva_activa_sesion(actor.id_sesion)
        if not r:
            return {"activa": False, "restantes_s": 0}
        self.senal(actor)
        u = self.permisos.unidad(r["id_vehiculo"])
        return {"activa": True, "id_vehiculo": r["id_vehiculo"], "restantes_s": max(0, int(r["restantes_s"])),
                "comandos": self.comandos_invitado(u["id_modelo"]) if u else ["DETENER"]}

    def senal(self, actor: Optional[Actor]) -> None:
        if actor and actor.rol == "INVITADO":
            self._senal[actor.id_sesion] = time.monotonic()

    async def finalizar(self, id_reserva: int, id_vehiculo: int, id_sesion: int, motivo: str) -> None:
        """Cierre seguro e idempotente de una prueba."""
        cerrada = await asyncio.to_thread(self.repo.cerrar_reserva, id_reserva, motivo)
        if not cerrada:
            return
        if self.ejecutor.en_curso(id_vehiculo):
            try:
                await self.ejecutor.cancelar(id_vehiculo)
            except Exception:  # noqa: BLE001
                pass
        await self.ws.publicar(id_vehiculo, self.ws.evento("soltar", id_vehiculo))      # detener el vehículo
        await self.ws.publicar(id_vehiculo, self.ws.evento("prueba_finalizada", id_vehiculo, motivo=motivo))
        self.pilotos.liberar(id_vehiculo)
        await asyncio.to_thread(self.repo.revocar_sesion, id_sesion)
        self.sesiones.olvidar(id_sesion=id_sesion)
        self._senal.pop(id_sesion, None)
        await self.ws.expulsar(lambda v, a: getattr(a, "id_sesion", None) == id_sesion, f"Prueba finalizada ({motivo})")
        await asyncio.to_thread(self.aud.registrar, Actor(rol="INVITADO", id_sesion=id_sesion), "INVITADO_FIN",
                                f"unidad:{id_vehiculo}", "OK", motivo)

    async def finalizar_de(self, actor: Actor, motivo: str = "FINALIZADA") -> None:
        r = await asyncio.to_thread(self.repo.reserva_activa_sesion, actor.id_sesion)
        if not r:
            raise NoEncontrado("No tienes una prueba activa")
        await self.finalizar(r["id_reserva"], r["id_vehiculo"], actor.id_sesion, motivo)

    async def finalizar_vehiculo(self, id_vehiculo: int, motivo: str) -> None:
        r = await asyncio.to_thread(self.repo.reserva_activa_vehiculo, id_vehiculo)
        if r:
            await self.finalizar(r["id_reserva"], id_vehiculo, r["id_sesion"], motivo)

    async def vigilar(self) -> None:
        """Tarea de fondo: cada 2 s cierra pruebas vencidas o sin señal del navegador."""
        while True:
            await asyncio.sleep(2)
            try:
                for r in await asyncio.to_thread(self.repo.reservas_vencidas):
                    await self.finalizar(r["id_reserva"], r["id_vehiculo"], r["id_sesion"], "EXPIRADA")
                ahora = time.monotonic()
                callados = [s for s, t in self._senal.items() if ahora - t > SIN_SENAL_S]
                if callados:
                    for r in await asyncio.to_thread(self.repo.reservas_abiertas):
                        if r["id_sesion"] in callados:
                            await self.finalizar(r["id_reserva"], r["id_vehiculo"], r["id_sesion"], "SIN_CONEXION")
            except Exception:  # noqa: BLE001 — RDS caído: se reintenta en el siguiente ciclo
                log.exception("Vigilancia de pruebas de invitado")
