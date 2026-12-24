FROM python:3.12-slim

# Install uv for faster dependency management
COPY --from=ghcr.io/astral-sh/uv:0.12.17 /uv /uvx /bin/

WORKDIR /app

# Install the exact versions the app was tested with
COPY requirements.lock .
RUN uv pip install --system --no-cache -r requirements.lock

# Copy source code
COPY . .

# Ensure static directory exists
RUN mkdir -p static/cards

EXPOSE 8080

# Cloud Run sets PORT; default to 8080 elsewhere. main.py reads the proxy headers itself.
CMD ["sh", "-c", "exec uvicorn main:app --host 0.0.0.0 --port ${PORT:-8080} --no-proxy-headers"]
