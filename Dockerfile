# Python stdlib + SQLite only: no pip packages, no Nginx, no separate DB.
ARG PYTHON_BASE=python:3.12-alpine
FROM ${PYTHON_BASE}
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 DATA_DIR=/data BIND=0.0.0.0 PORT=8080
WORKDIR /app
COPY --chmod=644 app.py ems_list.py destination_lists.py feed_exports.py unified_lists.py /app/
COPY --chmod=644 assets/ems-logo.svg /app/assets/ems-logo.svg
COPY --chmod=755 ems-list /usr/local/bin/ems-list
RUN chmod 755 /usr/local/bin/ems-list
RUN addgroup -S -g 10001 routepanel && adduser -S -D -H -u 10001 -G routepanel routepanel \
    && mkdir -p /data && chown -R routepanel:routepanel /data
USER 10001:10001
VOLUME ["/data"]
EXPOSE 8080
CMD ["python","-u","/app/app.py"]
