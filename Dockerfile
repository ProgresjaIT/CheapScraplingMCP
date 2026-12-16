# CheapScraplingMCP: Scrapling + stealth Chromium. mcp_loader builds this file and adds its mcp-proxy on top.
FROM python:3.12-slim

# Browsers go to a fixed path readable by any user: mcp_loader runs the container as uid 10010 with HOME=/tmp.
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright \
    SCRAPING_DIR=/shared/scraping \
    SCRAPING_HOST_DIR=/home/ubuntu/shared/scraping

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt \
 && scrapling install \
 && chmod -R a+rX /opt/ms-playwright \
 && rm -rf /var/lib/apt/lists/*

COPY app.py ./
COPY cheap_scrapling ./cheap_scrapling

CMD ["python", "/app/app.py"]
