FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7

RUN apt-get update && apt-get install -y --no-install-recommends \
    snmpd \
 && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir asyncssh

WORKDIR /app
COPY server.py show_version.txt ./
COPY snmpd.conf /etc/snmp/snmpd.conf
COPY entrypoint.sh /entrypoint.sh

RUN mkdir -p /configs /etc/ssh && chmod +x /entrypoint.sh

EXPOSE 22 161/udp

ENTRYPOINT ["/entrypoint.sh"]
