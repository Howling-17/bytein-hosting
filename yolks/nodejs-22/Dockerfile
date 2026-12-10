FROM node:22-bookworm-slim

ENV USER=container \
    HOME=/home/container \
    LANG=C.UTF-8

RUN apt-get update \
    && apt-get install -y --no-install-recommends bash ca-certificates curl git iproute2 build-essential python3 \
    && rm -rf /var/lib/apt/lists/* \
    && groupmod --new-name container node \
    && usermod --login container --home /home/container --move-home node

WORKDIR /home/container
COPY entrypoint.sh /entrypoint.sh
RUN sed -i 's/\r$//' /entrypoint.sh && chmod 0555 /entrypoint.sh && chown container:container /home/container
USER container
ENTRYPOINT ["/bin/bash", "/entrypoint.sh"]
