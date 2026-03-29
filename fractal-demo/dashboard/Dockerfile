FROM python:3.12-slim

WORKDIR /app
COPY dashboard/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

COPY dashboard /app/dashboard
ENV PYTHONUNBUFFERED=1
WORKDIR /app
CMD ["uvicorn", "dashboard.main:app", "--host", "0.0.0.0", "--port", "9000"]
