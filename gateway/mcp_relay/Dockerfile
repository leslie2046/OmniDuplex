FROM python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir fastapi==0.115.12 uvicorn==0.34.3 httpx==0.28.1
COPY server.py /app/server.py
USER 65534:65534
CMD ["uvicorn","server:app","--host","0.0.0.0","--port","8095","--no-access-log"]
