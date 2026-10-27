import os

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
# Tests rufen /admin-Seiten ohne Anmeldung auf; im Betrieb ist /admin ohne ADMIN_SECRET/Cloudflare Access gesperrt.
os.environ.setdefault("ADMIN_ALLOW_OPEN", "1")
