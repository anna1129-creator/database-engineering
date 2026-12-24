FROM mysql:8.4.13-oraclelinux9

ARG TARGETARCH
ARG ORCHESTRATOR_VERSION=4.32.1

RUN microdnf install -y python3 python3-pip python3-cryptography iproute iproute-tc tar gzip \
 && microdnf clean all \
 && pip3 install --no-cache-dir PyMySQL==1.1.1

RUN curl -fsSL "https://github.com/ProxySQL/orchestrator/releases/download/v${ORCHESTRATOR_VERSION}/orchestrator-${ORCHESTRATOR_VERSION}-linux-${TARGETARCH:-amd64}.tar.gz" \
    | tar xz -C / ./usr/local/orchestrator \
 && rm -rf /usr/local/orchestrator/resources/pseudo-gtid

ENTRYPOINT []
CMD ["bash"]
