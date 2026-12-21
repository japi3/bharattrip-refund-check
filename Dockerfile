# Hugging Face Docker Space: the Streamlit app plus a free local model served by Ollama.
FROM python:3.12-slim

# curl + zstd are needed by the Ollama installer
RUN apt-get update \
 && apt-get install -y --no-install-recommends curl ca-certificates zstd \
 && rm -rf /var/lib/apt/lists/*
RUN curl -fsSL https://ollama.com/install.sh | sh

# Spaces run the container as user 1000
RUN useradd -m -u 1000 user
USER user
ENV HOME=/home/user \
    PATH=/home/user/.local/bin:$PATH \
    OLLAMA_MODELS=/home/user/.ollama/models \
    OLLAMA_HOST=127.0.0.1:11434 \
    OLLAMA_KEEP_ALIVE=24h \
    REFUND_MODEL=qwen3:4b \
    REFUND_AI_TIMEOUT=300 \
    REFUND_LOG_DIR=/home/user/app/logs \
    REFUND_HOSTED=1
WORKDIR /home/user/app

COPY --chown=user requirements.txt .
RUN pip install --no-cache-dir --user -r requirements.txt

# Download the model into the image, so visitors never wait for it
RUN ollama serve > /tmp/ollama-build.log 2>&1 & \
    for i in $(seq 1 60); do curl -sf http://127.0.0.1:11434/api/version > /dev/null && break; sleep 1; done; \
    ollama pull "$REFUND_MODEL"

COPY --chown=user . .
EXPOSE 8501
CMD ["bash", "start.sh"]
