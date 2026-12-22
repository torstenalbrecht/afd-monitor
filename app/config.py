import re
from functools import lru_cache
from typing import Optional

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str
    redis_url: str

    telegram_api_id: Optional[int] = None
    telegram_api_hash: Optional[str] = None
    telegram_session_name: str = "data/telegram-session/afd_monitor"
    telegram_channels: str = ""

    rss_feeds: str = ""

    dip_api_key: Optional[str] = None
    dip_lookback_days: int = 2

    tiktok_client_key: Optional[str] = None
    tiktok_client_secret: Optional[str] = None

    anthropic_api_key: Optional[str] = None

    llm_provider: str = "anthropic"
    llm_provider_triage: Optional[str] = None
    # Was die lokale Vorpruefung im Zeitbudget nicht schafft, an Anthropic geben ("" = aus, "anthropic")
    triage_overflow: str = ""
    triage_overflow_max_batches_per_day: int = 300     # Kostendeckel: je Paket bis zu 8 Posts
    ollama_base_url: str = "http://localhost:11434"
    ollama_model_default: str = "llama3.1:8b"
    ollama_model_triage: str = "llama3.2:3b"
    ollama_concurrency: int = 2
    ollama_timeout_seconds: int = 300

    filter_keywords: str = "afd,alternative fuer deutschland"

    # Mastodon
    mastodon_api_base_url: Optional[str] = None
    mastodon_access_token: Optional[str] = None

    # Bluesky
    bluesky_handle: Optional[str] = None
    bluesky_app_password: Optional[str] = None

    dashboard_public_url: str = "http://localhost:8000"

    # Nitter-Instanzen (kommagetrennt, Round-Robin)
    nitter_base_url: str = ""
    # Hostnamen, die Nitter in Feed-Links verwendet (nitter.conf: hostname), falls abweichend von NITTER_BASE_URL.
    # Beispiel: Monitor ruft http://nitter:8080 auf, Links zeigen auf xitter.example.com
    nitter_link_hosts: str = ""

    # YouTube Data API v3
    youtube_api_key: str = ""

    # Oeffentliche Social-Profile (Footer-Links mit rel="me", Autorenschaft-Meta fuer Mastodon)
    mastodon_profile_url: str = "https://mastodon.social/@afdmonitor"
    fediverse_creator: str = "@afdmonitor@mastodon.social"
    instagram_profile_url: str = ""     # z. B. https://www.instagram.com/afdmonitor/
    x_profile_url: str = ""             # z. B. https://x.com/afdmonitor
    # Bluesky-Domain-Verifizierung: DID aus bsky.app -> Einstellungen -> Handle -> "Ich habe meine eigene Domain"
    bluesky_did: str = ""

    # PGP: oeffentlicher Schluessel (ASCII-armor) und Fingerabdruck fuer /kontakt und /pgp.asc
    pgp_key_file: str = "app/static/pgp-public.asc"
    pgp_fingerprint: str = ""

    # Oeffentlicher Kontakt (Seite /kontakt). Signal-Link: Einstellungen -> Profil -> Benutzername
    # -> Link teilen, z.B. https://signal.me/#eu/XXXX  (verraet die Rufnummer nicht)
    signal_url: str = ""
    signal_username: str = ""
    contact_email: str = "kontakt@afd-monitor.de"
    # Newsletter (Versand ueber den eigenen Mailserver per SMTP). Leer = Anmeldung ausgeblendet.
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_starttls: bool = True          # Port 587 mit STARTTLS; bei Port 465 auf false und smtp_ssl true
    smtp_ssl: bool = False
    newsletter_from: str = ""           # z. B. "AfD-Monitor <newsletter@afd-monitor.de>"
    newsletter_reply_to: str = ""
    newsletter_auto_send: bool = False  # true = Wochenbericht montags automatisch verschicken (Job newsletter_send)
    # Podcast zum Wochenbericht (app/podcast.py): selbst eingesprochen, Upload und Freigabe unter /admin/redaktion
    podcast_enabled: bool = False       # true = Menuepunkt "Podcast" und Hinweise anzeigen (Seite und Feed gibt es immer)
    podcast_dir: str = "data/podcast"   # Audiodateien; im Container als Volume ./data/podcast eingehaengt
    podcast_title: str = "AfD-Monitor – Der Wochenbericht"
    podcast_author: str = "AfD-Monitor"
    podcast_owner_email: str = ""       # steht OEFFENTLICH im Feed (Apple/Spotify pruefen damit die Inhaberschaft): eigene Alias-Adresse nehmen
    podcast_max_mb: int = 95            # Upload-Grenze; Cloudflare (Free) laesst bis 100 MB pro Anfrage durch
    podcast_apple_url: str = ""         # nach der Einreichung: Link zur Sendung bei Apple Podcasts
    podcast_spotify_url: str = ""       # nach der Einreichung: Link zur Sendung bei Spotify
    # GlobaLeaks: anonymer Hinweisgeber-Briefkasten (eigene Instanz). Leer = nirgends angezeigt.
    # Oeffentliches Quellcode-Repo (Methodik-Seite, Footer). Leer = kein Link.
    source_repo_url: str = ""
    globaleaks_url: str = ""            # https://hinweise.afd-monitor.de
    globaleaks_onion: str = ""          # http://<56 Zeichen>.onion (Onion-Adresse der GlobaLeaks-Instanz)

    # RSS-Bridge URL fuer TikTok/Facebook-Feeds
    # z.B. http://10.0.0.2:3007
    rssbridge_url: str = ""

    # Blog-Agent (app/blog/daily_blog.py): taeglicher Beitrag fuer den statischen Blog (build.py, GitLab)
    blog_publisher: str = ""            # "" (aus) | monitor (afd-monitor.de/blog) | local | file | gitlab, kombinierbar: "monitor,file"
    blog_auto_publish: bool = False     # False = nur Entwurf (file: _drafts/, gitlab: Merge Request); True = direkt veroeffentlichen, wenn alle Pruefungen bestanden
    blog_output_dir: str = "data/blog/posts"   # publisher=file: Ordner posts/ des Blog-Repos
    blog_repo_dir: str = "/blog"        # publisher=local: Blog-Checkout (posts/, templates/, build.py), in den App-Container eingehaengt
    blog_site_dir: str = "site"         # publisher=local: Unterordner mit der gebauten Seite, den der Blog-Container ausliefert
    blog_url: str = ""                  # oeffentliche Adresse des Blogs, z. B. https://blog.torstenalbrecht.com (nur fuer den Link im Ergebnis)
    blog_gitlab_url: str = "https://gitlab.com"
    blog_gitlab_project: str = ""       # Projekt-ID (Zahl) oder Pfad "gruppe/blog"
    blog_gitlab_token: str = ""         # Project Access Token mit Rolle Developer/Maintainer, Scope api
    blog_gitlab_branch: str = "main"
    blog_gitlab_via_mr: bool = False    # True: auch veroeffentlichte Beitraege nur als Merge Request spiegeln (Token braucht dann keine Rechte auf main)
    blog_posts_path: str = "posts"      # Ordner der Markdown-Dateien im Repo
    blog_tone: str = "bissig"           # "bissig" (Fakten + gekennzeichneter Kommentar) | "sachlich"
    blog_weekly_auto_publish: bool = True    # Wochenbericht enthaelt nur Zahlen aus der Datenbank, keinen KI-Text
    blog_satire: bool = False           # zusaetzlich taeglich eine gekennzeichnete Satire zum Tag (Job blog_satire)
    blog_satire_auto_publish: bool = False   # False = Satire immer nur als Entwurf, auch wenn BLOG_AUTO_PUBLISH=true
    blog_tags: str = "afd-monitor"      # kommagetrennt; "afd-monitor" ist der Pflicht-Tag
    site_url: str = "https://afd-monitor.de"

    # abgeordnetenwatch.de (CC0, max. 30 Anfragen/Minute): Mandate, Abstimmungen, Nebeneinkuenfte
    aw_enabled: bool = True
    aw_party_label: str = "AfD"
    aw_poll_lookback_days: int = 365        # erster Lauf: Abstimmungen dieses Zeitraums nachholen
    aw_max_polls_per_run: int = 120         # Obergrenze je Lauf (Rate-Limit), der Rest folgt am naechsten Tag

    # Meta-Werbebibliothek (Ad Library API): Token aus einer Meta-Entwickler-App nach Identitaetspruefung
    meta_ad_library_token: str = ""
    meta_graph_version: str = "v26.0"
    meta_ad_page_ids: str = ""              # kommagetrennt: Seiten-IDs, die immer abgefragt werden
    meta_ad_search_terms: str = "AfD,Alternative für Deutschland"
    meta_ad_lookback_days: int = 90

    # OParl (Ratsinformationssysteme): System-URLs in app/refdata/oparl_endpoints.txt
    oparl_lookback_days: int = 180          # erster Lauf je Kommune

    @property
    def signal_link(self) -> str:
        """Nur echte Signal-Links zulassen (https://signal.me/... bzw. https://signal.group/...)."""
        u = (self.signal_url or "").strip()
        return u if re.match(r"^https://signal\.(me|group)/#?[\w/.:=+%~-]+$", u) else ""

    @property
    def globaleaks_link(self) -> str:
        """Nur https-Adressen ohne Sonderzeichen, die aus dem href-Attribut ausbrechen koennten."""
        u = (self.globaleaks_url or "").strip()
        return u if re.match(r"^https://[a-z0-9.-]+(:\d+)?(/[\w/.#?=&%~-]*)?$", u, re.I) else ""

    @property
    def globaleaks_onion_link(self) -> str:
        u = (self.globaleaks_onion or "").strip().lower()
        return u if re.match(r"^http://[a-z2-7]{56}\.onion(/[\w/.#?=&%~-]*)?$", u) else ""

    @property
    def pgp_fingerprint_ok(self) -> str:
        f = re.sub(r"\s+", "", self.pgp_fingerprint or "").upper()
        return f if re.match(r"^[0-9A-F]{40}$", f) else ""

    @property
    def mastodon_link(self) -> str:
        u = (self.mastodon_profile_url or "").strip()
        return u if re.match(r"^https://[\w.-]+/@[\w.-]+$", u) else ""

    @property
    def fediverse_creator_ok(self) -> str:
        c = (self.fediverse_creator or "").strip()
        return c if re.match(r"^@[\w.-]+@[\w.-]+\.[a-z]{2,}$", c, re.I) else ""

    @property
    def bluesky_link(self) -> str:
        h = (self.bluesky_handle or "").strip().lstrip("@")
        return f"https://bsky.app/profile/{h}" if re.match(r"^[\w.-]+\.[a-z]{2,}$", h, re.I) else ""

    @property
    def instagram_link(self) -> str:
        u = (self.instagram_profile_url or "").strip()
        return u if re.match(r"^https://(www\.)?instagram\.com/[\w.]+/?$", u) else ""

    @property
    def x_link(self) -> str:
        u = (self.x_profile_url or "").strip()
        return u if re.match(r"^https://(www\.)?(x|twitter)\.com/\w{1,15}/?$", u) else ""

    @property
    def bluesky_did_ok(self) -> str:
        d = (self.bluesky_did or "").strip()
        return d if re.match(r"^did:(plc|web):[\w.:%-]+$", d) else ""

    @property
    def nitter_link_host_list(self) -> list:
        return [h.strip().lower() for h in self.nitter_link_hosts.split(",")
                if re.match(r"^[A-Za-z0-9.-]+(:\d+)?$", h.strip())]

    @property
    def nitter_instance_list(self) -> list:
        return [u.strip() for u in self.nitter_base_url.split(",") if u.strip()]

    @property
    def telegram_channel_list(self) -> list:
        return [c.strip() for c in self.telegram_channels.split(",") if c.strip()]

    @property
    def rss_feed_list(self) -> list:
        return [f.strip() for f in self.rss_feeds.split(",") if f.strip()]

    @property
    def filter_keyword_list(self) -> list:
        return [k.strip().lower() for k in self.filter_keywords.split(",") if k.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
