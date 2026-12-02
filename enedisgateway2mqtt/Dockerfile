# Add-on MyElectricalData construit depuis le fork rjullien/myelectricaldata_import
# (adaptation Conso API V2 — l'API Enedis V5 utilisée par l'upstream est morte).
# Base : image upstream figée 0.13.4 (projet upstream abandonné en janvier 2026).

FROM m4dm4rtig4n/myelectricaldata:0.13.4

##################
# Fork overlay   #
##################

# Commit épinglé du fork — mettre à jour à chaque release du fork.
ARG FORK_COMMIT="28e0e410cb9008e483518b9c240701f55dbe3043"

# La base est Debian (pas apk) ; python3 est garanti présent dans l'image.
RUN python3 -c "import urllib.request; urllib.request.urlretrieve('https://codeload.github.com/rjullien/myelectricaldata_import/tar.gz/${FORK_COMMIT}', '/tmp/fork.tar.gz')" \
    && mkdir -p /tmp/fork \
    && tar -xzf /tmp/fork.tar.gz -C /tmp/fork --strip-components=1 \
    && (cd /tmp/fork/src && tar cf - .) | tar xf - -C /app \
    && ls /app/models/conso_adapter.py \
    && rm -rf /tmp/fork /tmp/fork.tar.gz

##################
# 2 Modify Image #
##################

ENV S6_CMD_WAIT_FOR_SERVICES=1 \
    S6_CMD_WAIT_FOR_SERVICES_MAXTIME=0 \
    S6_SERVICES_GRACETIME=0

##################
# 3 Install apps #
##################

COPY rootfs/ /
RUN find /etc/services.d /etc/cont-init.d /etc/cont-finish.d -type f \( -name "*.sh" -o -name "run" -o -name "finish" \) -print -exec chmod +x {} \; 2>/dev/null || true

# hadolint ignore=DL4005
RUN if [ ! -f /bin/sh ] && [ -f /usr/bin/sh ]; then ln -s /usr/bin/sh /bin/sh; fi && \
    if [ ! -f /bin/bash ] && [ -f /usr/bin/bash ]; then ln -s /usr/bin/bash /bin/bash; fi

# Modules (01-custom_script.sh volontairement exclu : neutralisé upstream)
ARG MODULES="00-banner.sh 00-global_var.sh"

COPY ha_automodules.sh /ha_automodules.sh
RUN chmod 744 /ha_automodules.sh && /ha_automodules.sh "$MODULES" && rm /ha_automodules.sh

ENV PACKAGES="nginx yamllint"

COPY ha_autoapps.sh /ha_autoapps.sh
RUN chmod 744 /ha_autoapps.sh && /ha_autoapps.sh "$PACKAGES" && rm /ha_autoapps.sh

################
# 4 Entrypoint #
################

ENV S6_STAGE2_HOOK=/ha_entrypoint.sh
COPY ha_entrypoint.sh /ha_entrypoint.sh
RUN chmod 777 /ha_entrypoint.sh

COPY bashio-standalone.sh /usr/local/lib/bashio-standalone.sh
RUN chmod 0755 /usr/local/lib/bashio-standalone.sh

ENTRYPOINT [ "/usr/bin/env" ]
CMD ["/ha_entrypoint.sh"]
VOLUME [ "/data" ]
