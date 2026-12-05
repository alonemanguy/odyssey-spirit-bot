FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    ODYSSEY_STATE_FILE=/data/odyssey_state.json \
    RUN_BUDGET_MINUTES=0

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Profiles live here, not inside the image, so a restart or redeploy keeps
# coins, levels, pets and streaks.
VOLUME ["/data"]

CMD ["python", "odyssey_bot.py"]
