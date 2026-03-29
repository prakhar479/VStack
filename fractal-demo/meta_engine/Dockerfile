FROM python:3.12-slim

WORKDIR /app
COPY meta_engine/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

COPY meta_engine /app/meta_engine
ENV PYTHONUNBUFFERED=1
WORKDIR /app
CMD ["python", "-m", "meta_engine.main"]
