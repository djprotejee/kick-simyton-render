#!/bin/bash
set -euo pipefail

if [[ -z ${KICK_CLIENT_ID:-} || -z ${KICK_CLIENT_SECRET:-} ]]; then
    printf '%s\n' 'Заповни KICK_CLIENT_ID і KICK_CLIENT_SECRET у Render.' >&2
    exit 1
fi

if [[ -z ${DESKTOP_PASSWORD:-} || ${#DESKTOP_PASSWORD} -lt 16 ]]; then
    printf '%s\n' 'Задай DESKTOP_PASSWORD довжиною щонайменше 16 символів.' >&2
    exit 1
fi

without_kick_credentials=(env -u KICK_CLIENT_ID -u KICK_CLIENT_SECRET)
DESKTOP_PASSWORD_HASH="$(printf '%s\n' "$DESKTOP_PASSWORD" |
    "${without_kick_credentials[@]}" -u DESKTOP_PASSWORD caddy hash-password)"
unset DESKTOP_PASSWORD

DESKTOP_PASSWORD_HASH="$DESKTOP_PASSWORD_HASH" \
    "${without_kick_credentials[@]}" caddy run --config /app/Caddyfile --adapter caddyfile &
unset DESKTOP_PASSWORD_HASH

"${without_kick_credentials[@]}" fluxbox &
"${without_kick_credentials[@]}" x11vnc -localhost -rfbport 5900 -nopw -forever -wait 120 &
"${without_kick_credentials[@]}" websockify 127.0.0.1:6080 127.0.0.1:5900 &
python3 /app/watch.py &

wait -n
