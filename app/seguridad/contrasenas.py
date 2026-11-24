"""Hash de contraseñas con PBKDF2-SHA256 (biblioteca estándar; sin dependencias nuevas).

Formato guardado: pbkdf2_sha256$<iteraciones>$<sal_hex>$<hash_hex>. Nunca se guarda la contraseña.
"""
import hashlib
import hmac
import secrets

ITERACIONES = 310_000


def generar_hash(password: str) -> str:
    sal = secrets.token_bytes(16)
    h = hashlib.pbkdf2_hmac("sha256", password.encode(), sal, ITERACIONES)
    return f"pbkdf2_sha256${ITERACIONES}${sal.hex()}${h.hex()}"


def verificar(password: str, guardado: str) -> bool:
    try:
        algoritmo, iteraciones, sal, h = guardado.split("$")
        if algoritmo != "pbkdf2_sha256":
            return False
        calc = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(sal), int(iteraciones))
        return hmac.compare_digest(calc.hex(), h)
    except (ValueError, AttributeError):
        return False


# Hash de referencia para comparar cuando el correo no existe (mismo tiempo de respuesta: no revela cuentas)
HASH_SENUELO = generar_hash(secrets.token_urlsafe(12))
