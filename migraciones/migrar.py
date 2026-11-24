"""Migración SEGURA de RDS para la práctica 4.3 (se ejecuta en el EC2, que es quien llega a RDS).

Uso (desde C:\\vehiculo_iot_api):
    .\\.venv\\Scripts\\python.exe migraciones\\migrar.py            # respaldo -> prueba en copia -> RDS real
    .\\.venv\\Scripts\\python.exe migraciones\\migrar.py --solo-respaldo
    .\\.venv\\Scripts\\python.exe migraciones\\migrar.py --verificar

Pasos:
 1. RESPALDO lógico verificable: DDL de tablas y SP + todas las filas -> respaldos\\vehiculo_iot_<fecha>.sql
    (se relee el archivo y se comparan los conteos de INSERT con los de la base).
 2. PRUEBA en una COPIA aislada (<base>_prueba43): copia tablas y datos, aplica V001+V002, verifica y la borra.
    Si el usuario de RDS no tiene permiso CREATE DATABASE, se avisa y se sigue (queda documentado).
 3. APLICA en la base real solo las versiones pendientes (tabla schema_migraciones).
 4. Compara conteos ANTES/DESPUÉS de las 6 tablas originales (deben ser idénticos) y corre verificar.sql.
 5. Si no existe ningún Administrador, crea las cuentas de demostración y muestra sus contraseñas UNA vez.

El DDL de MySQL hace COMMIT implícito: no hay ROLLBACK posible. Por eso hay respaldo previo, scripts
idempotentes (IF NOT EXISTS / INSERT IGNORE) y una reversión manual: V001_V002__down.sql.
"""
import argparse
import datetime as dt
import os
import re
import secrets
import sys
from pathlib import Path

import pymysql
from dotenv import load_dotenv

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))
load_dotenv(RAIZ / ".env")
from app.seguridad.contrasenas import generar_hash  # noqa: E402

AQUI = Path(__file__).resolve().parent
ORIGINALES = ["vehiculos", "comandos", "estado_vehiculo", "historial_comandos", "demos", "demo_movimientos"]
MIGRACIONES = [("V001", "Tablas de administración comercial", "V001__administracion_up.sql"),
               ("V002", "Migración de datos existentes a modelos/unidades/demos", "V002__datos_iniciales_up.sql")]
BASE = os.getenv("DB_NAME", "vehiculo_iot")


def conectar(base=BASE):
    return pymysql.connect(host=os.environ["DB_HOST"], port=int(os.getenv("DB_PORT", "3306")),
                           user=os.environ["DB_USER"], password=os.environ["DB_PASSWORD"],
                           database=base, charset="utf8mb4", autocommit=True, connect_timeout=10)


def q(con, sql, *args):
    with con.cursor() as c:
        c.execute(sql, args)
        return c.fetchall()


def tablas(con):
    return [r[0] for r in q(con, "SELECT TABLE_NAME FROM information_schema.TABLES WHERE TABLE_SCHEMA = DATABASE() "
                                 "AND TABLE_TYPE = 'BASE TABLE' ORDER BY TABLE_NAME")]


def conteos(con, nombres):
    return {t: q(con, f"SELECT COUNT(*) FROM `{t}`")[0][0] for t in nombres}


# ---------------------------------------------------------------- 1. Respaldo
def respaldar(con) -> Path:
    destino = RAIZ / "respaldos"
    destino.mkdir(exist_ok=True)
    archivo = destino / f"{BASE}_{dt.datetime.now():%Y%m%d_%H%M%S}.sql"
    ts = tablas(con)
    esperado = conteos(con, ts)
    with archivo.open("w", encoding="utf-8") as f:
        f.write(f"-- Respaldo lógico de {BASE} · {dt.datetime.now():%Y-%m-%d %H:%M:%S}\n")
        f.write(f"-- Conteos: {esperado}\nSET FOREIGN_KEY_CHECKS=0;\n\n")
        for t in ts:
            f.write(f"DROP TABLE IF EXISTS `{t}`;\n{q(con, f'SHOW CREATE TABLE `{t}`')[0][1]};\n")
            with con.cursor() as c:
                c.execute(f"SELECT * FROM `{t}`")
                for fila in c:
                    f.write(f"INSERT INTO `{t}` VALUES ({', '.join(con.escape(v) for v in fila)});\n")
            f.write("\n")
        f.write("SET FOREIGN_KEY_CHECKS=1;\n\nDELIMITER $$\n")
        for (sp,) in q(con, "SELECT ROUTINE_NAME FROM information_schema.ROUTINES WHERE ROUTINE_SCHEMA = DATABASE() "
                            "AND ROUTINE_TYPE = 'PROCEDURE' ORDER BY ROUTINE_NAME"):
            ddl = q(con, f"SHOW CREATE PROCEDURE `{sp}`")[0][2]
            if ddl:
                ddl = re.sub(r"DEFINER=`[^`]+`@`[^`]+`\s*", "", ddl)
                f.write(f"DROP PROCEDURE IF EXISTS `{sp}`$$\n{ddl}$$\n\n")
            else:
                f.write(f"-- {sp}: el usuario no tiene permiso para leer su cuerpo\n")
        f.write("DELIMITER ;\n")
    # Verificación: el archivo contiene exactamente las filas que había en la base
    texto = archivo.read_text(encoding="utf-8")
    for t, n in esperado.items():
        en_archivo = texto.count(f"INSERT INTO `{t}` VALUES")
        if en_archivo != n:
            raise SystemExit(f"RESPALDO INCOMPLETO en {t}: base={n} archivo={en_archivo}. No se migra nada.")
    print(f"  Respaldo verificado: {archivo}  ({archivo.stat().st_size / 1024:.0f} KB, {sum(esperado.values())} filas)")
    return archivo


# ---------------------------------------------------------------- 2/3. Aplicar
def tipo_columna(con, tabla, columna):
    r = q(con, "SELECT COLUMN_TYPE FROM information_schema.COLUMNS WHERE TABLE_SCHEMA = DATABASE() "
               "AND TABLE_NAME = %s AND COLUMN_NAME = %s", tabla, columna)
    if not r:
        raise SystemExit(f"No existe {tabla}.{columna}: el esquema no es el esperado, se detiene.")
    return r[0][0]


def sentencias(archivo, con):
    sql = (AQUI / archivo).read_text(encoding="utf-8")
    sql = sql.replace("{TIPO_ID_VEHICULO}", tipo_columna(con, "vehiculos", "id_vehiculo"))
    sql = sql.replace("{TIPO_ID_DEMO}", tipo_columna(con, "demos", "id_demo"))
    sql = "\n".join(l for l in sql.splitlines() if not l.strip().startswith("--"))
    return [s.strip() for s in sql.split(";") if s.strip()]


def aplicadas(con):
    if "schema_migraciones" not in tablas(con):
        return set()
    return {r[0] for r in q(con, "SELECT version FROM schema_migraciones WHERE resultado = 'OK'")}


def aplicar(con, etiqueta):
    hechas = aplicadas(con)
    for version, desc, archivo in MIGRACIONES:
        if version in hechas:
            print(f"  [{etiqueta}] {version} ya aplicada")
            continue
        for s in sentencias(archivo, con):
            q(con, s)
        q(con, "INSERT INTO schema_migraciones (version, descripcion, resultado) VALUES (%s, %s, 'OK') "
               "ON DUPLICATE KEY UPDATE resultado = 'OK', aplicada_en = NOW()", version, desc)
        print(f"  [{etiqueta}] {version} aplicada: {desc}")


def verificar(con, etiqueta):
    malas = 0
    for s in sentencias("verificar.sql", con):
        for prueba, n in q(con, s):
            print(f"  [{etiqueta}] {'OK ' if n == 0 else 'MAL'} {prueba}: {n}")
            malas += n
    return malas


def prueba_en_copia(con):
    copia = f"{BASE}_prueba43"
    try:
        q(con, f"DROP DATABASE IF EXISTS `{copia}`")
        q(con, f"CREATE DATABASE `{copia}` CHARACTER SET utf8mb4")
    except pymysql.MySQLError as e:
        print(f"  AVISO: no se pudo crear la copia de prueba ({e.args[1] if len(e.args) > 1 else e}). "
              "Se continúa con el respaldo como red de seguridad.")
        return
    try:
        for t in ORIGINALES:
            q(con, f"CREATE TABLE `{copia}`.`{t}` LIKE `{BASE}`.`{t}`")
            q(con, f"INSERT INTO `{copia}`.`{t}` SELECT * FROM `{BASE}`.`{t}`")
        c2 = conectar(copia)
        antes = conteos(c2, ORIGINALES)
        aplicar(c2, "copia")
        despues = conteos(c2, ORIGINALES)
        if antes != despues or verificar(c2, "copia"):
            raise SystemExit("La prueba en la copia FALLÓ: no se toca la base real.")
        print(f"  [copia] conteos idénticos antes/después: {despues}")
        c2.close()
    finally:
        q(con, f"DROP DATABASE IF EXISTS `{copia}`")


# ---------------------------------------------------------------- 5. Cuentas
def cuentas_demo(con):
    if q(con, "SELECT 1 FROM usuarios WHERE rol = 'ADMIN' AND activo = 1 LIMIT 1"):
        print("  Ya existe un Administrador: no se crean cuentas.")
        return
    print("\n  CUENTAS DE DEMOSTRACIÓN (anota las contraseñas: no se vuelven a mostrar)")
    for correo, nombre, rol in (("admin@excavadora.iot", "Administrador Excavadora IoT", "ADMIN"),
                                ("comprador@excavadora.iot", "Comprador de prueba", "USUARIO")):
        pw = secrets.token_urlsafe(9)
        q(con, "INSERT INTO usuarios (correo, nombre, rol, hash_password) VALUES (%s, %s, %s, %s)",
          correo, nombre, rol, generar_hash(pw))
        print(f"    {rol:8} {correo:28} contraseña: {pw}")
    q(con, "INSERT INTO auditoria (rol, accion, recurso, resultado, detalle) VALUES "
           "('SISTEMA', 'CUENTAS_DEMO', 'usuarios', 'OK', 'Cuentas iniciales creadas por migrar.py')")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--solo-respaldo", action="store_true")
    ap.add_argument("--verificar", action="store_true")
    a = ap.parse_args()
    con = conectar()
    print(f"Base {BASE} · MySQL {q(con, 'SELECT VERSION()')[0][0]}")
    if a.verificar:
        verificar(con, "real")
        return
    print("1) Respaldo"); respaldar(con)
    if a.solo_respaldo:
        return
    antes = conteos(con, ORIGINALES)
    print(f"   Conteos ANTES: {antes}")
    print("2) Prueba en copia aislada"); prueba_en_copia(con)
    print("3) Aplicando en RDS"); aplicar(con, "real")
    despues = conteos(con, ORIGINALES)
    print(f"4) Conteos DESPUÉS: {despues}")
    if antes != despues:
        print("   ATENCIÓN: cambió el número de filas de las tablas originales (¿hubo movimientos durante la migración?)")
    else:
        print("   Tablas originales intactas.")
    if verificar(con, "real"):
        print("   Hay problemas de integridad: revisa arriba antes de usar la plataforma.")
    print("5) Cuentas"); cuentas_demo(con)
    print("\nMIGRACIÓN TERMINADA. Reinicia la API: Stop-ScheduledTask 'API Vehiculo IoT'; Start-ScheduledTask 'API Vehiculo IoT'")


if __name__ == "__main__":
    main()
