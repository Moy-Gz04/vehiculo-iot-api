"""Pruebas reproducibles de la práctica 4.3 (autorización, aislamiento, demos, invitados y WSS).

Uso:  python pruebas/pruebas_43.py <URL_API> <correo_admin> <password_admin>
      p. ej. python pruebas/pruebas_43.py https://32-194-96-99.sslip.io admin@excavadora.iot XXXXX

Crea datos con prefijo PRUEBA-<hora> (modelo, dos unidades, dos compradores, una DEMO privada) y deja la
unidad de exhibición libre al terminar. No borra registros: las unidades de prueba quedan en baja lógica.
Imprime una fila por caso: CORRECTO / INCORRECTO con el código HTTP obtenido.
"""
import asyncio
import json
import ssl
import sys
import time
import urllib.error
import urllib.request

import websockets

BASE = sys.argv[1].rstrip("/") if len(sys.argv) > 1 else "http://localhost:8001"
ADMIN = (sys.argv[2], sys.argv[3]) if len(sys.argv) > 3 else None
try:
    import certifi
    CTX = ssl.create_default_context(cafile=certifi.where())
except ImportError:
    CTX = ssl.create_default_context()
resultados = []


def http(metodo, ruta, cuerpo=None, token=None):
    req = urllib.request.Request(BASE + ruta, method=metodo,
                                 data=None if cuerpo is None else json.dumps(cuerpo).encode())
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, context=CTX if BASE.startswith("https") else None, timeout=15) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"null")
        except ValueError:
            return e.code, None


def caso(clave, descripcion, ok, detalle=""):
    resultados.append((clave, descripcion, ok, detalle))
    print(f"{clave:4} {'CORRECTO  ' if ok else 'INCORRECTO'} {descripcion} {detalle}")


async def ws_eventos(id_v, token, segundos=1.5):
    url = BASE.replace("http", "ws", 1) + f"/ws/vehiculos/{id_v}" + (f"?token={token}" if token else "")
    eventos, codigo = [], None
    try:
        async with websockets.connect(url, ssl=CTX if url.startswith("wss") else None) as w:
            fin = time.monotonic() + segundos
            while time.monotonic() < fin:
                try:
                    eventos.append(json.loads(await asyncio.wait_for(w.recv(), fin - time.monotonic())))
                except asyncio.TimeoutError:
                    break
    except websockets.ConnectionClosed as e:
        codigo = e.rcvd.code if e.rcvd else None
    except Exception as e:  # noqa: BLE001
        codigo = getattr(getattr(e, "rcvd", None), "code", None)
    return eventos, codigo


def main():
    sufijo = time.strftime("%H%M%S")
    # P01 login admin
    s, r = http("POST", "/auth/login", {"correo": ADMIN[0], "password": ADMIN[1]})
    caso("P01", "Login Administrador", s == 200 and r["usuario"]["rol"] == "ADMIN", f"HTTP {s}")
    adm = r["token"]
    s, _ = http("POST", "/auth/login", {"correo": ADMIN[0], "password": "mala"})
    caso("P01b", "Login con contraseña incorrecta -> 401", s == 401, f"HTTP {s}")
    s, _ = http("GET", "/vehiculos")
    caso("P01c", "GET /vehiculos sin sesión -> 401", s == 401, f"HTTP {s}")

    # Modelo + alta de unidades
    s, r = http("POST", "/admin/modelos", {"nombre": f"PRUEBA-{sufijo}", "descripcion": "modelo de prueba", "publico": False,
                                           "capacidades": [{"nombre_comando": "AVANZAR", "codigo": 1, "apto_invitado": True, "duracion_max_ms": 3000},
                                                           {"nombre_comando": "DETENER", "codigo": 9, "apto_invitado": True}]}, adm)
    id_modelo = r["id"]
    s, r = http("POST", "/admin/unidades", {"id_modelo": id_modelo, "numero_serie": f"PRB-{sufijo}-A", "nombre": f"Unidad A {sufijo}"}, adm)
    caso("P02", "Alta de unidad (vehículo + comandos + inventario)", s == 201, f"HTTP {s}")
    ua = r["id"]
    s, _ = http("POST", "/admin/unidades", {"id_modelo": id_modelo, "numero_serie": f"PRB-{sufijo}-A", "nombre": "dup"}, adm)
    caso("P02b", "Número de serie repetido -> 409", s == 409, f"HTTP {s}")
    s, r = http("POST", "/admin/unidades", {"id_modelo": id_modelo, "numero_serie": f"PRB-{sufijo}-B", "nombre": f"Unidad B {sufijo}"}, adm)
    ub = r["id"]

    # P03 clientes
    s, r = http("POST", "/admin/clientes", {"correo": f"a{sufijo}@prueba.iot", "nombre": "Comprador A"}, adm)
    caso("P03", "Alta de cliente (contraseña temporal)", s == 201 and r["password_temporal"], f"HTTP {s}")
    ca, pa = r["id"], r["password_temporal"]
    s, r = http("POST", "/admin/clientes", {"correo": f"b{sufijo}@prueba.iot", "nombre": "Comprador B"}, adm)
    cb, pb = r["id"], r["password_temporal"]

    # P04 asignación
    s, _ = http("PUT", f"/admin/unidades/{ua}/asignacion", {"id_usuario": ca}, adm)
    caso("P04", "Asignar unidad A al comprador A", s == 200, f"HTTP {s}")
    http("PUT", f"/admin/unidades/{ub}/asignacion", {"id_usuario": cb}, adm)
    ta = http("POST", "/auth/login", {"correo": f"a{sufijo}@prueba.iot", "password": pa})[1]["token"]
    tb = http("POST", "/auth/login", {"correo": f"b{sufijo}@prueba.iot", "password": pb})[1]["token"]

    # P05 aislamiento
    s, r = http("GET", "/vehiculos", token=ta)
    caso("P05", "Comprador A ve SOLO su unidad", s == 200 and [v["id_vehiculo"] for v in r] == [ua], f"ve {[v['id_vehiculo'] for v in r]}")
    s, _ = http("GET", f"/vehiculos/{ub}/estado", token=ta)
    caso("P13", "A consulta estado de la unidad de B -> 403", s == 403, f"HTTP {s}")
    s, _ = http("GET", f"/vehiculos/{ub}/historial", token=ta)
    caso("P13b", "A consulta historial de B -> 403", s == 403, f"HTTP {s}")
    s, _ = http("GET", f"/vehiculos/{ua}/estado", token=adm)
    caso("P13c", "Admin sin soporte NO consulta unidad vendida -> 403", s == 403, f"HTTP {s}")
    s, _ = http("GET", "/admin/resumen", token=ta)
    caso("P13d", "Comprador entra a Administración -> 403", s == 403, f"HTTP {s}")

    # P06 control
    cmds = {c["nombre"]: c["id_comando"] for c in http("GET", f"/vehiculos/{ua}/comandos", token=ta)[1]}
    s, r = http("POST", f"/vehiculos/{ua}/movimientos", {"id_comando": cmds["AVANZAR"], "origen": "PRUEBA-43"}, ta)
    caso("P06", "Comprador A mueve su unidad", s == 200, f"HTTP {s}")
    cmds_b = {c["nombre"]: c["id_comando"] for c in http("GET", f"/vehiculos/{ub}/comandos", token=tb)[1]}
    s, _ = http("POST", f"/vehiculos/{ub}/movimientos", {"id_comando": cmds_b["AVANZAR"]}, ta)
    caso("P13e", "A intenta mover la unidad de B -> 403", s == 403, f"HTTP {s}")

    # P07 WSS
    ev, cod = asyncio.run(ws_eventos(ua, ta))
    caso("P07", "WSS con token propio recibe estado_actual", any(e.get("evento") == "estado_actual" for e in ev), f"cierre={cod}")
    ev, cod = asyncio.run(ws_eventos(ub, ta))
    caso("P07b", "WSS a unidad ajena se rechaza (4403)", cod == 4403 or any(e.get("codigo") == 4403 for e in ev), f"cierre={cod}")

    # P08 historial
    s, r = http("GET", f"/vehiculos/{ua}/historial", token=ta)
    caso("P08", "Historial máximo 10 y contiene el movimiento", s == 200 and r["total_devueltos"] <= 10 and r["total_devueltos"] >= 1, f"{r and r.get('total_devueltos')}")

    # P09 demo persistente
    s, r = http("POST", f"/vehiculos/{ua}/demos", {"nombre": "Mi demo", "descripcion": "privada"}, ta)
    id_demo = r["id"]
    s, r = http("PUT", f"/vehiculos/{ua}/demos/{id_demo}/pasos",
                {"pasos": [{"id_comando": cmds["AVANZAR"], "duracion_ms": 2500, "pausa_ms": 500}, {"id_comando": cmds["AVANZAR"], "duracion_ms": 2500},
                           {"id_comando": cmds["DETENER"], "duracion_ms": 300}]}, ta)
    s2, pasos = http("GET", f"/vehiculos/{ua}/demos/{id_demo}/movimientos", token=ta)
    caso("P09", "DEMO privada guardada con 3 pasos ordenados", s == 200 and [p["orden"] for p in pasos] == [1, 2, 3], f"HTTP {s}")
    s, _ = http("PUT", f"/vehiculos/{ua}/demos/{id_demo}/pasos",
                {"pasos": [{"id_comando": cmds["AVANZAR"], "duracion_ms": 9000}]}, ta)
    caso("P09b", "Paso más largo que el límite del modelo -> 400", s == 400, f"HTTP {s}")
    s, _ = http("PUT", f"/vehiculos/{ua}/demos/{id_demo}/pasos",
                {"pasos": [{"id_comando": cmds_b["AVANZAR"], "duracion_ms": 500}]}, ta)
    caso("P09c", "Paso con comando de OTRO vehículo -> 404", s == 404, f"HTTP {s}")
    s, _ = http("GET", f"/vehiculos/{ua}/demos/{id_demo}/movimientos", token=tb)
    caso("P09d", "B no ve la DEMO privada de A -> 403", s == 403, f"HTTP {s}")

    # P10 ejecución/cancelación + exclusividad
    s, _ = http("POST", f"/vehiculos/{ua}/demos/{id_demo}/iniciar", token=ta)
    caso("P10", "Iniciar DEMO -> 202", s == 202, f"HTTP {s}")
    s, _ = http("POST", f"/vehiculos/{ua}/movimientos", {"id_comando": cmds["AVANZAR"]}, ta)
    caso("P10b", "Mover durante la DEMO -> 409", s == 409, f"HTTP {s}")
    s, _ = http("POST", f"/vehiculos/{ua}/movimientos", {"id_comando": cmds["DETENER"]}, ta)
    caso("P10c", "DETENER corta la DEMO (prioridad)", s == 200, f"HTTP {s}")

    # Soporte consentido
    http("PUT", f"/mis/vehiculos/{ua}/soporte", {"horas": 1}, ta)
    time.sleep(3.2)
    s, _ = http("GET", f"/vehiculos/{ua}/estado", token=adm)
    caso("P13f", "Con soporte autorizado el Admin sí consulta", s == 200, f"HTTP {s}")
    s, _ = http("POST", f"/vehiculos/{ua}/movimientos", {"id_comando": cmds["AVANZAR"]}, adm)
    caso("P14", "Exclusividad: Admin no mueve mientras A tiene el turno -> 409", s == 409, f"HTTP {s}")
    http("PUT", f"/mis/vehiculos/{ua}/soporte", {"horas": 0}, ta)

    # P04b reasignación revoca
    http("PUT", f"/admin/unidades/{ua}/asignacion", {"id_usuario": cb}, adm)
    time.sleep(3.2)
    s, _ = http("GET", f"/vehiculos/{ua}/estado", token=ta)
    caso("P04b", "Tras reasignar, el titular anterior pierde acceso -> 403", s == 403, f"HTTP {s}")

    # P11/P12 invitado
    cat = http("GET", "/publico/catalogo")[1]
    con_exhib = [m for m in cat if m["disponibles_para_prueba"]]
    if con_exhib:
        s, r = http("POST", "/publico/prueba", {"id_modelo": con_exhib[0]["id_modelo"]})
        caso("P11", "Invitado obtiene prueba temporal", s == 201, f"HTTP {s} unidad {r and r.get('id_vehiculo')}")
        tg, uv = r["token"], r["id_vehiculo"]
        s, _ = http("GET", "/admin/resumen", token=tg)
        caso("P12", "Invitado entra a Administración -> 403", s == 403, f"HTTP {s}")
        s, _ = http("GET", f"/vehiculos/{ua}/estado", token=tg)
        caso("P12b", "Invitado consulta unidad vendida -> 403", s == 403, f"HTTP {s}")
        s, _ = http("POST", "/publico/prueba", {"id_modelo": con_exhib[0]["id_modelo"]})
        caso("P14b", "Segundo invitado sobre la misma (única) unidad -> 409", s == 409 or con_exhib[0]["disponibles_para_prueba"] > 1, f"HTTP {s}")
        gc = {c["nombre"]: c["id_comando"] for c in http("GET", f"/vehiculos/{uv}/comandos", token=tg)[1]}
        caso("P11b", "Invitado no recibe RESET_WIFI", "RESET_WIFI" not in gc, f"{sorted(gc)}")
        s, _ = http("DELETE", "/publico/prueba", token=tg)
        s2, _ = http("GET", f"/vehiculos/{uv}/estado", token=tg)
        caso("P11c", "Terminar prueba revoca el token -> 401", s == 200 and s2 == 401, f"HTTP {s}/{s2}")
    else:
        caso("P11", "Invitado (no hay unidad de exhibición libre)", False, "configura una unidad EXHIBICION")

    # P17 auditoría
    s, r = http("GET", "/admin/auditoria?limite=50", token=adm)
    acciones = {x["accion"] for x in r["registros"]}
    caso("P17", "Auditoría registra alta, asignación, DEMO y login",
         {"UNIDAD_ALTA", "ASIGNACION", "DEMO_PASOS", "LOGIN"} <= acciones, f"{sorted(acciones)[:8]}")

    # Limpieza lógica
    for u in (ua, ub):
        http("DELETE", f"/admin/unidades/{u}/asignacion", token=adm)
        http("DELETE", f"/admin/unidades/{u}", token=adm)
    for c in (ca, cb):
        http("PUT", f"/admin/clientes/{c}", {"correo": f"{'a' if c == ca else 'b'}{sufijo}@prueba.iot", "nombre": "baja", "activo": False}, adm)
    s, _ = http("GET", "/vehiculos", token=tb)
    caso("P05b", "Cliente dado de baja: su token deja de servir -> 401", s == 401, f"HTTP {s}")
    s, _ = http("POST", "/auth/logout", token=adm)
    s2, _ = http("GET", "/auth/yo", token=adm)
    caso("P01d", "Logout invalida el token -> 401", s == 200 and s2 == 401, f"HTTP {s}/{s2}")

    ok = sum(1 for r in resultados if r[2])
    print(f"\n{ok}/{len(resultados)} casos correctos")


if __name__ == "__main__":
    if not ADMIN:
        sys.exit(__doc__)
    main()
