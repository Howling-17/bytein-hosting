#!/bin/bash
set -e

export TZ="${TZ:-UTC}"
export INTERNAL_IP="$(ip route get 1 2>/dev/null | awk '{print $(NF-2); exit}')"
cd /home/container

if [ -z "${STARTUP:-}" ]; then
  echo "STARTUP is not set; configure the server Egg before starting this image."
  exit 1
fi

PARSED=$(printf '%s' "$STARTUP" | sed -e 's/{{/${/g' -e 's/}}/}/g' | eval echo "$(cat -)")
printf '\033[1;33mcontainer@bytein~ \033[0m%s\n' "$PARSED"
# Pterodactyl Egg startup commands intentionally expand into shell arguments.
# shellcheck disable=SC2086
exec env ${PARSED}
