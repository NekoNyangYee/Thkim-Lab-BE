FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY chat ./chat
COPY main.py storage.py .
RUN install -d -m 0700 -o 65534 -g 65534 /data
USER 65534
CMD ["uvicorn", "chat.main:app", "--host", "127.0.0.1", "--port", "18100", "--ws-max-size", "65536", "--ws-ping-interval", "20", "--ws-ping-timeout", "20"]
