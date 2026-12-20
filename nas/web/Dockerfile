# 周報 NAS 網頁版（只給 Freddy 看）。程式和資料都從掛進來的 repo 複本（/repo）讀，容器裡會自己 git 拉新版。
FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates curl \
    && rm -rf /var/lib/apt/lists/*
COPY requirements.txt /opt/requirements.baked.txt
RUN pip install --no-cache-dir -r /opt/requirements.baked.txt
ENV PYTHONUNBUFFERED=1 TZ=Asia/Taipei DI_REPO_DIR=/repo DI_STATE_DIR=/state \
    WEB_HOST=0.0.0.0 WEB_PORT=8792 WEB_GIT_SYNC=1
EXPOSE 8792
HEALTHCHECK --interval=60s --timeout=5s --start-period=60s CMD curl -fsS http://127.0.0.1:8792/healthz || exit 1
ENTRYPOINT ["sh", "/repo/nas/web/entry.sh"]
