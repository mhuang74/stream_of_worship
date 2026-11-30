# Use Python 3.11 slim as base
FROM python:3.11-slim

# Development mode flag - set to "true" for dev mode with volume mount
ARG DEV_MODE=false

WORKDIR /workspace

# Install system dependencies
RUN apt-get update && apt-get install -y \
    ffmpeg \
    libsndfile1 \
    && rm -rf /var/lib/apt/lists/*

# Install uv
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv
ENV UV_SYSTEM_PYTHON=1
ENV UV_COMPILE_BYTECODE=1

# Copy and install service dependencies
# All ML (Whisper, forced alignment, stem separation, full analysis) runs on Modal
# (modal_apps/*.py); this container is librosa-only (fast-analyze, component
# features, LRC tail-fill clipping).
# `src/` must be present before the editable install: [tool.setuptools.packages.find]
# where = ["src"] makes setuptools use src as the egg base, and egg_info errors when
# that directory is missing.
# In dev mode this installs an editable pointer to /workspace/src; the compose volume
# mount overrides the baked-in code at runtime.
COPY pyproject.toml .
COPY src/ ./src/
RUN uv pip install --no-cache -e ".[service]"

# Create cache directory (ML models run on Modal, not in this container)
RUN mkdir -p /cache

# Expose port
EXPOSE 8000

# Run the service with optional reload for development
# In dev mode, mount your local code to /workspace and use DEV_MODE=true
CMD if [ "$DEV_MODE" = "true" ]; then \
        uvicorn sow_analysis.main:app --host 0.0.0.0 --port 8000 --reload --reload-dir /workspace/src; \
    else \
        uvicorn sow_analysis.main:app --host 0.0.0.0 --port 8000; \
    fi