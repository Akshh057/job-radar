FROM python:3.11-slim

WORKDIR /app

# Install system dependencies required for lxml and network tools
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    libxml2-dev \
    libxslt1-dev \
    curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Ensure data directory exists for SQLite storage
RUN mkdir -p /app/data

EXPOSE 5050

# Runs both the web server and background scraper daemon in parallel
CMD ["python3", "run.py", "--all"]
