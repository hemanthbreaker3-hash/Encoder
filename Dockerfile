FROM python:3.10-slim-bookworm

ENV DEBIAN_FRONTEND=noninteractive \
    TZ="Asia/Kolkata" \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DEFAULT_TIMEOUT=120 \
    CBGRAM_RUST_CORE=1 \
    CBGRAM_UVLOOP=1 \
    CARGO_HOME=/root/.cargo \
    RUSTUP_HOME=/root/.rustup \
    PATH="/root/.cargo/bin:${PATH}"

WORKDIR /app

# Install system packages + C/Rust build toolchain for cbcrypto & cbgram
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates ffmpeg git wget curl aria2 pv jq python3-dev \
    build-essential pkg-config libssl-dev \
    mediainfo libsm6 libxext6 libglib2.0-0 libgl1 \
    libfontconfig1 fontconfig fonts-dejavu-core libxrender1 \
    p7zip-full mkvtoolnix \
 && curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --profile minimal \
 && rm -rf /var/lib/apt/lists/*

# Install Python dependencies first for fast Docker layer caching
# Pin setuptools<81 so pkg_resources (required by lk21) remains available
COPY requirements.txt .
RUN python3 -m pip install --upgrade pip "setuptools>=68,<81" wheel maturin packaging && \
    pip3 install --no-cache-dir -r requirements.txt

COPY . .
RUN chmod +x extract run.sh deploy.vps 2>/dev/null || true \
 && mkdir -p /usr/share/fonts/truetype/alonekingstar \
 && cp -f VideoEncoder/utils/extras/font.ttf /usr/share/fonts/truetype/alonekingstar/ 2>/dev/null || true \
 && fc-cache -f 2>/dev/null || true

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python3 -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.getenv(\"PORT\", \"8080\")}/', timeout=3)" || exit 1

CMD ["python3", "-m", "VideoEncoder"]
