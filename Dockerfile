ARG BASE_IMAGE=ubuntu:24.04
FROM ${BASE_IMAGE}
ARG CUDA=OFF
ARG LLAMA_REV=a0292428f74eb01d5b2c8a79ef032afdbd43a4e0
ENV DEBIAN_FRONTEND=noninteractive PYTHONUNBUFFERED=1 LLAMA_SERVER_BIN=/opt/llama.cpp/build/bin/llama-server QWEN_HOST=0.0.0.0
RUN apt-get update && apt-get install -y --no-install-recommends python3 python3-venv git cmake build-essential ca-certificates openssh-client zsh && rm -rf /var/lib/apt/lists/*
RUN git clone --depth=1 --branch b13030 https://github.com/ggml-org/llama.cpp.git /opt/llama.cpp && test "$(git -C /opt/llama.cpp rev-parse HEAD)" = "$LLAMA_REV" && cmake -S /opt/llama.cpp -B /opt/llama.cpp/build -DCMAKE_BUILD_TYPE=Release -DGGML_NATIVE=OFF -DGGML_CUDA=${CUDA} -DLLAMA_CURL=OFF && cmake --build /opt/llama.cpp/build --target llama-server -j 4
WORKDIR /app
COPY qwen_workbench/requirements.lock /tmp/requirements.lock
RUN python3 -m venv /opt/venv && /opt/venv/bin/pip install --no-cache-dir -r /tmp/requirements.lock && /opt/venv/bin/python -m playwright install --with-deps chromium
COPY qwen_workbench/ /app/qwen_workbench/
COPY scripts/ /app/scripts/
COPY deploy/ /app/deploy/
COPY memory/ /app/memory/
RUN chmod +x deploy/entrypoint.sh
EXPOSE 18100
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s CMD /opt/venv/bin/python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:18100/api/state', timeout=4)"
ENTRYPOINT ["/app/deploy/entrypoint.sh"]
