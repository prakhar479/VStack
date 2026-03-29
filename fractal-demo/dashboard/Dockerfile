FROM python:3.12-slim

WORKDIR /app

RUN apt-get update \
	&& apt-get install -y --no-install-recommends ffmpeg \
	&& rm -rf /var/lib/apt/lists/*

COPY requirements.txt /tmp/requirements.base.txt
COPY dashboard/requirements.txt /tmp/requirements.dashboard.txt
RUN pip install --no-cache-dir -r /tmp/requirements.base.txt \
	&& pip install --no-cache-dir -r /tmp/requirements.dashboard.txt

COPY . /app
ENV PYTHONUNBUFFERED=1 \
	PYTHONPATH=/app
CMD ["uvicorn", "dashboard.main:app", "--host", "0.0.0.0", "--port", "9000"]
