# Frage-Schnittstelle als Cloudron-App.
#
# WHY Cloudron: auf siller.io kapselt Cloudron jede App. Gemessen am 08.08.2026
# erreicht der Convex-Container weder den Host (Timeout) noch einen anderen
# Container. Ein Host-Dienst wäre also unerreichbar — die Schnittstelle braucht
# eine eigene App mit eigener Adresse, TLS kommt von Cloudron.
FROM cloudron/base:6.0.2
# Basis 6 (Ubuntu 26.04, Python 3.14) bringt kein pip mehr mit. apt-get upgrade holt die
# Sicherheitsupdates seit dem Basis-Release. gosu und yq (aus der Basis, nicht per Paket)
# nutzt diese App nicht; sie bringen nur Go-Laufzeit-Lücken mit und fliegen raus.
RUN apt-get purge -y 'php*' 'apache2*' && apt-get autoremove -y \
 && apt-get update && apt-get -y upgrade \
 && apt-get install -y --no-install-recommends python3-pip \
 && rm -f /usr/local/bin/gosu /usr/bin/yq \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app/code

COPY requirements.txt ./
RUN pip3 install --no-cache-dir --break-system-packages -r requirements.txt

COPY falken_kb/ ./falken_kb/
COPY deploy/start-cloudron.sh ./

RUN chmod +x start-cloudron.sh

# Cloudron erwartet den Dienst auf 8000 und prüft /gesundheit.
EXPOSE 8000

CMD ["/app/code/start-cloudron.sh"]
