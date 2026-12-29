FROM python:3.13-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY bot_control ./bot_control
COPY settings.toml .
ENV BOT_CONTROL_STATE=/data/state.json PYTHONUNBUFFERED=1
RUN useradd --create-home app && mkdir /data && chown app /data
USER app
VOLUME /data
EXPOSE 8765
CMD ["python", "-m", "bot_control.server", "--http"]
