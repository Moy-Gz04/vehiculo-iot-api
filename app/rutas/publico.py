"""Catálogo público, prueba temporal de Invitado y consentimiento de soporte del comprador (4.3)."""
import asyncio

from fastapi import APIRouter, Depends, Path, Request

from app.dependencias import app_ctx, ip_cliente, requiere_actor, requiere_usuario
from app.modelos import admin as a
from app.modelos import esquemas as e
from app.seguridad.sesiones import Actor

publico = APIRouter(prefix="/publico", tags=["Catálogo e Invitado"])
mis = APIRouter(prefix="/mis", tags=["Mis vehículos"])


@publico.get("/catalogo", summary="Catálogo público de modelos (sin datos de compradores ni inventario privado)",
             description="Solo modelos públicos y activos, sus capacidades y cuántas unidades de exhibición están libres.")
def catalogo():
    return app_ctx.invitados.catalogo()


@publico.post("/prueba", status_code=201, response_model=a.PruebaIniciada,
              responses={404: {"description": "Modelo no público"}, 409: {"description": "Todas las unidades ocupadas"},
                         429: {"description": "Demasiadas pruebas desde esta IP"}},
              summary="Solicitar prueba temporal (Invitado)",
              description=("Reserva EXCLUSIVA de una unidad de EXHIBICIÓN por 5 minutos con comandos reducidos. "
                           "Devuelve un token temporal (Bearer / ?token=). Se cierra sola al vencer o si el navegador "
                           "deja de dar señal 45 s; al cerrar se detiene el vehículo."))
def iniciar_prueba(datos: a.SolicitudPrueba, request: Request):
    return app_ctx.invitados.iniciar(datos.id_modelo, ip_cliente(request))


@publico.get("/prueba", response_model=a.EstadoPrueba, responses={401: {"description": "Sin sesión"}},
             summary="Tiempo restante y comandos de la prueba")
def estado_prueba(actor: Actor = Depends(requiere_actor)):
    return app_ctx.invitados.estado(actor)


@publico.delete("/prueba", response_model=e.Mensaje, responses={401: {"description": "Sin sesión"}},
                summary="Terminar la prueba (libera la unidad y la detiene)")
async def terminar_prueba(actor: Actor = Depends(requiere_actor)):
    await app_ctx.invitados.finalizar_de(actor, "FINALIZADA")
    return {"mensaje": "Prueba finalizada: la unidad quedó libre y detenida"}


@mis.put("/vehiculos/{id_vehiculo}/soporte", response_model=e.Mensaje,
         responses={401: {"description": "Sin sesión"}, 403: {"description": "No eres comprador"},
                    404: {"description": "No es tu unidad"}},
         summary="Autorizar (o retirar) soporte operativo de la empresa sobre MI unidad",
         description="Sin este consentimiento el Administrador NO puede consultar ni controlar una unidad vendida.")
async def soporte(datos: a.Soporte, id_vehiculo: int = Path(gt=0), actor: Actor = Depends(requiere_usuario)):
    await asyncio.to_thread(app_ctx.comercial.autorizar_soporte, actor, id_vehiculo, datos.horas)
    if datos.horas == 0:
        await app_ctx.ws.expulsar(lambda v, x: v == id_vehiculo and x.rol == "ADMIN", "El comprador retiró el soporte")
    return {"mensaje": f"Soporte autorizado por {datos.horas} h" if datos.horas else "Soporte retirado"}
