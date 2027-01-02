# 周報 NAS 網頁版（只給 Freddy 看）。程式和資料都從掛進來的 repo 複本（/repo）讀，容器裡會自己 git 拉新版；
# Python 套件照 /repo/requirements.txt 裝在 /state/pydeps（requirements 改了會自己重裝，不用重 build）。
# 容器用非 root 使用者 diweb（UID/GID 10001）執行；setup.sh 會把 repo/ 和 web-state/ 的擁有者改成 10001。
FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates curl \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 diweb && useradd --uid 10001 --gid 10001 --no-create-home --home-dir /tmp diweb
ENV PYTHONUNBUFFERED=1 TZ=Asia/Taipei DI_REPO_DIR=/repo DI_STATE_DIR=/state HOME=/tmp \
    WEB_HOST=0.0.0.0 WEB_PORT=8792 WEB_GIT_SYNC=1 DI_BUILD_DIR=/opt/di-build
# DI-069：記下這個映像是用哪一版 Dockerfile／compose 建的；repo 裡的改了，狀態頁會提醒要重 build
# NAS 上這兩個檔可能是 600／640，COPY 會保留權限；容器用 UID 10001 讀不到就會誤判成「要重 build」
COPY Dockerfile docker-compose.yml /opt/di-build/
RUN chmod 0644 /opt/di-build/Dockerfile /opt/di-build/docker-compose.yml
EXPOSE 8792
HEALTHCHECK --interval=60s --timeout=5s --start-period=180s CMD curl -fsS http://127.0.0.1:8792/healthz || exit 1
USER 10001:10001
ENTRYPOINT ["sh", "/repo/nas/web/entry.sh"]
