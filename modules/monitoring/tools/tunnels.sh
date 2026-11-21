#!/usr/bin/env bash
# Relays local tunnels (e.g. `tsh proxy db --tunnel --port=<port>`, which listen only on 127.0.0.1)
# to the Docker bridge, so pgwatch reaches them as host.docker.internal:<port>.
#
# Usage: modules/monitoring/tools/tunnels.sh start|stop|status [port ...]
# Without ports, uses TUNNEL_PORTS from the .env at the repository root (e.g. TUNNEL_PORTS="15547 15540").
# Temporary workaround: the final machine should reach the databases directly.
set -euo pipefail
cd "$(dirname "$0")/../../.."

cmd=${1:-status}
shift || true
ports=("$@")
if [ ${#ports[@]} -eq 0 ] && [ -f .env ]; then
  read -ra ports <<< "$(sed -n 's/^TUNNEL_PORTS=//p' .env | tr -d '"'"'")"
fi

# host.docker.internal (host-gateway) resolves to the docker0 address
bind=$(ip -4 -o addr show docker0 2>/dev/null | awk '{print $4}' | cut -d/ -f1)
[ -n "$bind" ] || { echo "docker0 not found: is Docker running?" >&2; exit 1; }
command -v socat >/dev/null || { echo "socat not installed" >&2; exit 1; }

relay_pid() { pgrep -f "^socat TCP-LISTEN:$1,bind=$bind," || true; }
tunnel_up() { ss -ltnH "sport = :$1" | grep -q "127.0.0.1:$1"; }

case $cmd in
  start)
    [ ${#ports[@]} -gt 0 ] || { echo "no ports: pass them or set TUNNEL_PORTS in .env" >&2; exit 1; }
    for p in "${ports[@]}"; do
      if [ -n "$(relay_pid "$p")" ]; then echo "$p: already relayed"; continue; fi
      setsid socat "TCP-LISTEN:$p,bind=$bind,fork,reuseaddr" "TCP:127.0.0.1:$p" </dev/null >/dev/null 2>&1 &
      sleep 0.2
      if [ -n "$(relay_pid "$p")" ]; then echo "$p: relayed on $bind"; else echo "$p: socat failed to start" >&2; fi
      tunnel_up "$p" || echo "$p: warning, nothing listening on 127.0.0.1:$p (tunnel down?)"
    done
    ;;
  stop)
    if [ ${#ports[@]} -eq 0 ]; then
      pkill -f "^socat TCP-LISTEN:[0-9]+,bind=$bind," && echo "all relays stopped" || echo "no relays running"
    else
      for p in "${ports[@]}"; do
        pkill -f "^socat TCP-LISTEN:$p,bind=$bind," && echo "$p: stopped" || echo "$p: not running"
      done
    fi
    ;;
  status)
    [ ${#ports[@]} -gt 0 ] || mapfile -t ports < <(pgrep -af "^socat TCP-LISTEN:[0-9]+,bind=$bind," | sed -E 's/.*TCP-LISTEN:([0-9]+),.*/\1/')
    [ ${#ports[@]} -gt 0 ] || { echo "no relays running"; exit 0; }
    printf '%-7s %-8s %s\n' PORT RELAY TUNNEL
    for p in "${ports[@]}"; do
      printf '%-7s %-8s %s\n' "$p" "$([ -n "$(relay_pid "$p")" ] && echo up || echo down)" "$(tunnel_up "$p" && echo up || echo down)"
    done
    ;;
  *)
    echo "usage: $0 start|stop|status [port ...]" >&2; exit 1
    ;;
esac
