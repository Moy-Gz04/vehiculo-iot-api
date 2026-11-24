"""Inicio y cierre de sesión (4.3)."""
import asyncio

from fastapi import APIRouter, Depends, Request

from app.dependencias import app_ctx, ip_cliente, requiere_actor
from app.errores import ErrorNegocio
from app.modelos import admin as a
from app.modelos import esquemas as e
from app.seguridad.sesiones import Actor

auth = APIRouter(prefix="/auth", tags=["Autenticación"])


@auth.post("/login", response_model=a.SesionIniciada,
           responses={401: {"description": "Correo o contraseña incorrectos"}, 429: {"description": "Demasiados intentos"}},
           summary="Iniciar sesión (Administrador o Usuario)",
           description=("Devuelve un token opaco que dura 8 h. Úsalo como `Authorization: Bearer <token>` y en el "
                        "WebSocket como `?token=`. El rol lo decide el servidor, nunca el navegador. 5 intentos fallidos "
                        "por correo e IP bloquean 5 min."))
def login(datos: a.Login, request: Request):
    ip = ip_cliente(request)
    try:
        r = app_ctx.sesiones.login(datos.correo, datos.password, ip)
    except ErrorNegocio as err:
        app_ctx.auditoria.registrar(None, "LOGIN", f"correo:{datos.correo[:40]}", "RECHAZADO", f"{err.codigo_http} desde {ip}")
        raise
    actor = Actor(rol=r["usuario"]["rol"], id_usuario=r["usuario"]["id_usuario"])
    app_ctx.auditoria.registrar(actor, "LOGIN", f"usuario:{actor.id_usuario}", detalle=f"desde {ip}")
    return {"token": r["token"], "expira_en_s": r["expira_en_s"], "usuario": r["usuario"]}


@auth.post("/logout", response_model=e.Mensaje, responses={401: {"description": "Sin sesión"}},
           summary="Cerrar sesión", description="Revoca el token al instante y cierra los WebSocket abiertos con él.")
async def logout(actor: Actor = Depends(requiere_actor)):
    if actor.rol == "INVITADO":
        await app_ctx.invitados.finalizar_de(actor, "CERRADA")
        return {"mensaje": "Prueba finalizada"}
    await asyncio.to_thread(app_ctx.sesiones.logout, actor)
    await app_ctx.ws.expulsar(lambda v, x: getattr(x, "id_sesion", None) == actor.id_sesion, "Sesión cerrada")
    await asyncio.to_thread(app_ctx.auditoria.registrar, actor, "LOGOUT", f"usuario:{actor.id_usuario}")
    return {"mensaje": "Sesión cerrada"}


@auth.get("/yo", response_model=a.UsuarioSesion, responses={401: {"description": "Sin sesión o vencida"}},
          summary="¿Quién soy? (valida el token guardado en el navegador)")
def yo(actor: Actor = Depends(requiere_actor)):
    correo = None
    if actor.id_usuario:
        u = app_ctx.comercial_repo.usuario(actor.id_usuario)
        correo = u and u["correo"]
    return {"id_usuario": actor.id_usuario, "nombre": actor.nombre or actor.rol, "correo": correo, "rol": actor.rol}
