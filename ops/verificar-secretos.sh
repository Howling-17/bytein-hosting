#!/bin/sh
# Preflight de credenciales de MariaDB (panel de Pterodactyl) y del portal.
#
# Comprueba PTERODACTYL_DB_PASSWORD, PTERODACTYL_DB_ROOT_PASSWORD,
# BYTEIN_PORTAL_DB_PASSWORD y BYTEIN_BOOTSTRAP_ADMIN_PASSWORD sin
# imprimir, registrar ni transmitir sus valores: solo el nombre de cada
# variable y un estado (OK / REVISAR). Pensado para ejecutarse en el
# servidor antes de desplegar, con el .env real (nunca commiteado).
# Tambien informa del BYTEIN_RUNTIME_ENV efectivo (production por defecto
# si falta o es invalido; development solo aviso en local).
#
# Uso: ops/verificar-secretos.sh [ruta-al-.env]
# Sale con codigo 1 si alguna variable esta ausente, vacia, usa un valor
# por defecto conocido del repo o es demasiado corta (< 16 caracteres).
set -eu

ENV_FILE="${1:-$(dirname "$0")/../.env}"

if [ ! -f "$ENV_FILE" ]; then
    echo "ERROR: no se encontro el archivo .env ($ENV_FILE)" >&2
    exit 2
fi

fallos=0

comprobar() {
    nombre="$1"
    # Ultima definicion manda (como dotenv/compose); se quita el \r de CRLF.
    valor=$(grep -E "^${nombre}=" "$ENV_FILE" | tail -n 1 | cut -d= -f2- || true)
    valor=$(printf '%s' "$valor" | tr -d '\r')

    # Quitar comillas envolventes simples o dobles si las hubiera; en valores
    # sin comillas, quitar ademas el comentario final y espacios de cierre.
    case "$valor" in
        \"*\") valor=$(printf '%s' "$valor" | sed 's/^"//; s/"$//') ;;
        \'*\') valor=$(printf '%s' "$valor" | sed "s/^'//; s/'\$//") ;;
        *) valor=$(printf '%s' "$valor" | sed 's/[[:space:]][[:space:]]*#.*$//; s/[[:space:]]*$//') ;;
    esac

    if [ -z "$valor" ]; then
        echo "$nombre: REVISAR (ausente o vacia)"
        fallos=1
        return
    fi

    case "$valor" in
        local-only-change-this-db-password|local-only-change-this-root-password|local-only-change-this-portal-db-password|local-only-change-this-admin-password)
            echo "$nombre: REVISAR (valor por defecto conocido)"
            fallos=1
            return
            ;;
    esac

    if [ "${#valor}" -lt 16 ]; then
        echo "$nombre: REVISAR (demasiado corta, minimo 16 caracteres)"
        fallos=1
        return
    fi

    echo "$nombre: OK"
}

comprobar PTERODACTYL_DB_PASSWORD
comprobar PTERODACTYL_DB_ROOT_PASSWORD
comprobar BYTEIN_PORTAL_DB_PASSWORD
comprobar BYTEIN_BOOTSTRAP_ADMIN_PASSWORD

# Modo de ejecucion efectivo (production es el defecto tambien si falta o
# es invalido, igual que en el portal y en el wrapper de MariaDB).
modo=$(grep -E "^BYTEIN_RUNTIME_ENV=" "$ENV_FILE" | tail -n 1 | cut -d= -f2- | tr -d '\r' | sed 's/[[:space:]][[:space:]]*#.*$//; s/[[:space:]]*$//' | tr '[:upper:]' '[:lower:]' || true)
case "$modo" in
    production)
        echo "BYTEIN_RUNTIME_ENV: production"
        ;;
    development)
        echo "BYTEIN_RUNTIME_ENV: development (solo local; en produccion debe ser production)"
        ;;
    "")
        echo "BYTEIN_RUNTIME_ENV: ausente (se asume production)"
        ;;
    *)
        echo "BYTEIN_RUNTIME_ENV: REVISAR (valor no valido; la aplicacion asume production)"
        fallos=1
        ;;
esac

exit "$fallos"
