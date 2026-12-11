FROM python:3.12-slim
WORKDIR /app
ARG MCP_PIP_INDEX_URL=https://mirrors.cloud.tencent.com/pypi/simple
ARG MCP_PIP_TIMEOUT=120
ARG MCP_PIP_RETRIES=10
RUN pip install --index-url "$MCP_PIP_INDEX_URL" --timeout "$MCP_PIP_TIMEOUT" --retries "$MCP_PIP_RETRIES" --no-cache-dir fastapi==0.115.12 uvicorn==0.34.3 httpx==0.28.1
COPY server.py /app/server.py
USER 65534:65534
CMD ["uvicorn","server:app","--host","0.0.0.0","--port","8095","--no-access-log"]
