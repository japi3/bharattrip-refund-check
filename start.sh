#!/usr/bin/env bash
# Start the local model, then the app. Used by the Docker image (Hugging Face Space).
set -e
MODEL="${REFUND_MODEL:-qwen3:4b}"

ollama serve > /tmp/ollama.log 2>&1 &
for i in $(seq 1 60); do
  curl -sf http://127.0.0.1:11434/api/version > /dev/null && break
  sleep 1
done

# Load the model into memory in the background, so the first visitor waits less
curl -s http://127.0.0.1:11434/api/generate \
  -d "{\"model\": \"$MODEL\", \"prompt\": \"hi\", \"stream\": false, \"options\": {\"num_predict\": 1}}" \
  > /dev/null 2>&1 &

# XSRF protection off: behind the Spaces proxy it otherwise blocks file uploads
exec streamlit run app.py \
  --server.port 8501 --server.address 0.0.0.0 --server.headless true \
  --server.enableXsrfProtection false \
  --browser.gatherUsageStats false --client.toolbarMode minimal
