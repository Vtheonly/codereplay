FROM node:22-bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends \
    python3 python3-venv python3-pip git gcc g++ clangd default-jdk-headless \
    cmake make shellcheck ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && python3 -m venv /opt/codereplay
ENV PATH="/opt/codereplay/bin:${PATH}"
WORKDIR /app
COPY pyproject.toml ./
COPY native ./native
RUN pip install --no-cache-dir . \
    && groupadd --gid 10001 codereplay \
    && useradd --uid 10001 --gid 10001 --create-home codereplay \
    && mkdir /work && chown codereplay:codereplay /work
USER 10001:10001
WORKDIR /work
ENTRYPOINT ["codereplay-native"]
