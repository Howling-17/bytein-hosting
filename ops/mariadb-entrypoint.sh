#!/bin/bash
# Puerta de higiene para el arranque de MariaDB (F1): en produccion no se
# permite que el contenedor arranque con contrasenas por defecto conocidas
# o demasiado cortas, aunque el volumen ya este inicializado. Solo se
# comprueban las variables del entorno (o su *_FILE); nunca se afirma nada
# sobre la contrasena almacenada en la base de datos ni se imprimen valores.
# En desarrollo explicito solo se avisa. Sin bypass: el unico modo laxo es
# BYTEIN_RUNTIME_ENV=development, igual que en el portal.
set -u

official="${BYTEIN_OFFICIAL_ENTRYPOINT:-/usr/local/bin/docker-entrypoint.sh}"

# Resuelve el valor efectivo con la precedencia exacta del oficial
# (_mariadb_file_env): MARIADB_* directo, luego MARIADB_*_FILE, despues
# MYSQL_* directo y por ultimo MYSQL_*_FILE. Nunca se imprime.
resolve() {
    local maria="$1" mysql="$2" filevar val=""
    filevar="${maria}_FILE"
    if [ -n "${!maria:-}" ]; then
        val="${!maria}"
    elif [ -n "${!filevar:-}" ]; then
        val="$(cat "${!filevar}" 2>/dev/null || true)"
    elif [ -n "${!mysql:-}" ]; then
        val="${!mysql}"
    else
        filevar="${mysql}_FILE"
        if [ -n "${!filevar:-}" ]; then
            val="$(cat "${!filevar}" 2>/dev/null || true)"
        fi
    fi
    printf '%s' "$val" | tr -d '\r'
}

# Gate de comando, espejo del oficial: solo arranques de servidor de verdad
# (mariadbd/mysqld, o una opcion como primer argumento) y sin flags de ayuda.
is_server=0
case "${1:-}" in
    mariadbd|mysqld) is_server=1 ;;
    -*) is_server=1 ;;
esac
for arg in "$@"; do
    case "$arg" in
        --help|-?|--print-defaults|-V|--version) is_server=0 ;;
    esac
done
if [ "$is_server" != "1" ]; then
    exec bash "$official" "$@"
fi

# Mismo criterio que _runtime_env() del portal: production por defecto
# (tambien ante valores invalidos, con aviso); development solo si es
# explicito. Se recortan espacios exteriores igual que el portal.
raw_mode="$(printf '%s' "${BYTEIN_RUNTIME_ENV:-}" | sed 's/^[[:space:]]*//; s/[[:space:]]*$//' | tr '[:upper:]' '[:lower:]')"
if [ "$raw_mode" = "development" ]; then
    modo="development"
elif [ "$raw_mode" = "production" ] || [ -z "$raw_mode" ]; then
    modo="production"
else
    modo="production"
    printf '%s\n' "BYTEIN-MARIADB-PREFLIGHT: WARN BYTEIN_RUNTIME_ENV no valido; se aplica production (fail-closed)" >&2
fi

app_password="$(resolve MARIADB_PASSWORD MYSQL_PASSWORD)"
root_password="$(resolve MARIADB_ROOT_PASSWORD MYSQL_ROOT_PASSWORD)"

problemas=""
check() {
    local nombre="$1" valor="$2"
    case "$valor" in
        "")
            problemas="$problemas $nombre(sin-valor)"
            ;;
        local-only-change-this-db-password|local-only-change-this-root-password|local-only-change-this-portal-db-password|local-only-change-this-admin-password)
            problemas="$problemas $nombre(defecto-conocido)"
            ;;
        *)
            if [ "${#valor}" -lt 16 ]; then
                problemas="$problemas $nombre(demasiado-corta)"
            fi
            ;;
    esac
}

check MARIADB_PASSWORD "$app_password"
# La raiz admite el modo aleatorio del entrypoint oficial; el vacio permitido
# no es aceptable en produccion.
if [ -z "$root_password" ] && [ "${MARIADB_RANDOM_ROOT_PASSWORD:-}" = "1" ]; then
    :
else
    check MARIADB_ROOT_PASSWORD "$root_password"
fi

if [ -n "$problemas" ]; then
    if [ "$modo" = "development" ]; then
        for nombre in $problemas; do
            printf '%s\n' "BYTEIN-MARIADB-PREFLIGHT: WARN $nombre (solo desarrollo; en produccion se bloquearia)" >&2
        done
    else
        for nombre in $problemas; do
            printf '%s\n' "BYTEIN-MARIADB-PREFLIGHT: $nombre usa un valor no aceptable en produccion" >&2
        done
        printf '%s\n' "BYTEIN-MARIADB-PREFLIGHT: arranque abortado antes de delegar en el entrypoint oficial" >&2
        exit 1
    fi
fi

exec bash "$official" "$@"
