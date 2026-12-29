FROM debian:trixie-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates caddy firefox-esr fluxbox fonts-dejavu-core libavcodec61 \
        novnc python3 tini websockify x11vnc xauth xvfb \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home viewer

WORKDIR /app
COPY Caddyfile render-start.sh watch.py player.html ./

USER viewer
ENV HOME=/home/viewer
EXPOSE 10000
ENTRYPOINT ["/usr/bin/tini", "-g", "--"]
CMD ["/usr/bin/xvfb-run", "-a", "-s", "-screen 0 640x480x24 -nolisten tcp", "/bin/bash", "/app/render-start.sh"]
