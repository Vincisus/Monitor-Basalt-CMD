#!/bin/sh
# Monitor Basalt CMD - macOS: doppio clic (Linux: ./avvia-monitor-basalt.sh)
# Trova da solo Basalt su questo computer. Opzioni: --port 8090, --url http://ALTRO-PC:8080, --key CHIAVE
cd "$(dirname "$0")" || exit 1
for py in python3 python; do
    if command -v "$py" >/dev/null 2>&1 && "$py" -c 'import sys; sys.exit(sys.version_info[0] != 3)' 2>/dev/null; then
        exec "$py" basalt-tui.py "$@"
    fi
done
echo
echo "  Python 3 non e' installato."
echo "  macOS: scaricalo da https://www.python.org/downloads/ (oppure: brew install python)"
echo "  Linux: sudo apt install python3  (o il gestore pacchetti della tua distribuzione)"
echo
printf "  Premi Invio per chiudere... "; read _
exit 1
