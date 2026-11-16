FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends libxml2 libxslt1.1 curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .
RUN mkdir -p /app/data/uploads && useradd --create-home app && chown -R app /app
USER app

EXPOSE 8000
# One image, several roles: api | worker | scheduler | migrate (see docker-compose.yml)
ENTRYPOINT ["python", "-m", "sonar"]
CMD ["api"]
