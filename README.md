# CloudLedger (MVP)

CloudLedger is a дипломный MVP “облачного кабинета” финансового учёта для малого бизнеса: импорт выписки → авто-предложение проводок → подтверждение → журнал операций (двойная запись) → отчёты (Баланс и ОФР) → экспорт (PDF/CSV) → аудит действий.

## Local run (dev)

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env
export FLASK_APP=app.py

flask db upgrade
flask seed-demo
flask run
```

Open: http://127.0.0.1:5000

Demo users:
- admin@demo.local / admin123
- accountant@demo.local / account123
- viewer@demo.local / viewer123

## Docker Compose (cloud-like)

```bash
cp .env.example .env
docker compose up --build
```

Then (one time, inside container):
```bash
docker compose exec app flask seed-demo
```

Open: http://localhost:5000

## Deploy to VPS (for screenshots)

Assume Ubuntu 22.04+ and a domain. Use nginx as reverse proxy (TLS via Let’s Encrypt).

1) Install Docker:
```bash
curl -fsSL https://get.docker.com | sh
sudo usermod -aG docker $USER
newgrp docker
```

2) Copy project to VPS:
```bash
git clone <your-repo> cloudledger
cd cloudledger
cp .env.example .env
```

3) Start:
```bash
docker compose up -d --build
docker compose exec app flask seed-demo
```

4) Reverse proxy (nginx) routes `https://your-domain` to `http://127.0.0.1:5000`.

This creates convincing “cloud deployment” screenshots: Status page shows Region/Provider/Version/DB connected, and Org switching simulates multi-account.
