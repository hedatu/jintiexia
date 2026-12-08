# 剪贴侠 引擎镜像（NAS / 服务器用，不含 GUI）
FROM python:3.11-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
      ffmpeg curl ca-certificates tesseract-ocr tesseract-ocr-chi-sim \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# 先装依赖，利用层缓存
RUN pip install --no-cache-dir \
      faster-whisper trafilatura html2text requests

# 代码（bin/ 里的 ocr 是 macOS 二进制，Linux 用 tesseract 兜底，见 fetchers._ocr）
COPY engine/ /app/engine/
COPY bin/ /app/bin/

ENV PYTHONUNBUFFERED=1 \
    OCR_BIN=/app/bin/ocr \
    VAULT_DIR=/vault \
    WHISPER_MODEL=small \
    HTTP_PORT=8765

# Obsidian 库挂这里
VOLUME ["/vault", "/root/.cache"]

EXPOSE 8765

# 预下载 whisper 模型（首次构建约 500MB，之后启动秒开）
RUN python -c "from faster_whisper import WhisperModel; WhisperModel('small', device='cpu', compute_type='int8')" || true

CMD ["python", "/app/engine/jintiexia.py", "--serve", "8765"]
