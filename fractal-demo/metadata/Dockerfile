FROM python:3.12-slim

WORKDIR /app
COPY metadata/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

COPY metadata /app/metadata
ENV PYTHONUNBUFFERED=1
WORKDIR /app
CMD ["uvicorn", "metadata.main:app", "--host", "0.0.0.0", "--port", "8000"]
