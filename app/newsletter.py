"""Newsletter mit Double-Opt-in, Versand ueber den eigenen Mailserver (SMTP).

Zwei Ausgaben, frei kombinierbar: Tagesbericht und Wochenbericht. Beide werden unter /admin/redaktion erzeugt,
geprueft, freigegeben und von dort verschickt (kein automatischer Versand mehr). Satire wird nie verschickt.

Ablauf:
  1. Anmeldung auf /newsletter -> Bestaetigungsmail mit Link (Token). Ohne Klick kein Versand.
  2. Jede Ausgabe enthaelt einen persoenlichen Abmeldelink und die Header List-Unsubscribe
     (inkl. One-Click nach RFC 8058), damit Mailprogramme einen Abmelde-Knopf zeigen.
  3. Unbestaetigte Anmeldungen werden nach 7 Tagen geloescht, Abmeldungen nach 30 Tagen (Adresse weg).

Datensparsam: gespeichert werden E-Mail, Token und Zeitpunkte -- keine IP, kein Tracking, keine Oeffnungsraten.

    python -m app.newsletter send [--kind tagesbericht|wochenbericht] [--slug <blog-slug>] [--test adresse@example.org] [--dry-run]
    python -m app.newsletter cleanup
    python -m app.newsletter stats
"""
import argparse
import logging
import re
import secrets
import smtplib
import time
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import formataddr, make_msgid, parseaddr
from typing import Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings

logger = logging.getLogger(__name__)

EMAIL_RE = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
                      r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$")
CONFIRM_RESEND_AFTER = timedelta(minutes=10)
UNCONFIRMED_TTL = timedelta(days=7)
UNSUBSCRIBED_TTL = timedelta(days=30)
DAILY_MAX_AGE_DAYS = 2      # aelterer Tagesbericht geht nicht mehr automatisch raus (z. B. nach Ausfall)
AUDIENCE = {"tagesbericht": "daily", "wochenbericht": "weekly", "beitrag": "all"}   # satire: nie
SEND_PAUSE = 0.3             # Sekunden zwischen zwei Mails (schont den eigenen Mailserver und die Reputation)


def enabled() -> bool:
    s = get_settings()
    return bool(s.smtp_host and s.newsletter_from)


def clean_email(value: str) -> Optional[str]:
    e = (value or "").strip().lower()
    return e if len(e) <= 254 and EMAIL_RE.match(e) else None


def _site() -> str:
    return get_settings().site_url.rstrip("/")


# ── Versand ──────────────────────────────────────────────────────────────────

class Mailer:
    """Eine SMTP-Verbindung fuer viele Mails."""

    def __init__(self):
        self.s = get_settings()
        self.conn = None

    def __enter__(self):
        s = self.s
        if s.smtp_ssl:
            self.conn = smtplib.SMTP_SSL(s.smtp_host, s.smtp_port, timeout=30)
        else:
            self.conn = smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=30)
            if s.smtp_starttls:
                self.conn.starttls()
        if s.smtp_user:
            self.conn.login(s.smtp_user, s.smtp_password)
        return self

    def __exit__(self, *exc):
        try:
            self.conn.quit()
        except Exception:
            pass

    def send(self, msg: EmailMessage) -> None:
        self.conn.send_message(msg)


def _message(to: str, subject: str, text: str, html: Optional[str] = None,
             unsubscribe_url: Optional[str] = None) -> EmailMessage:
    s = get_settings()
    msg = EmailMessage()
    msg["From"] = s.newsletter_from
    msg["To"] = to
    msg["Subject"] = subject
    if s.newsletter_reply_to:
        msg["Reply-To"] = s.newsletter_reply_to
    domain = parseaddr(s.newsletter_from)[1].split("@")[-1] or None
    msg["Message-ID"] = make_msgid(domain=domain)
    if unsubscribe_url:
        msg["List-Unsubscribe"] = f"<{unsubscribe_url}>"
        msg["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
        msg["List-Id"] = formataddr(("AfD-Monitor Newsletter", f"newsletter.{domain or 'afd-monitor.de'}"))
    msg.set_content(text)
    if html:
        msg.add_alternative(html, subtype="html")
    return msg


# ── Anmeldung, Bestaetigung, Abmeldung ───────────────────────────────────────

def subscribe(db: Session, email: str, daily: bool = False, weekly: bool = True) -> str:
    """Gibt immer dieselbe Art Antwort zurueck (kein Rueckschluss, ob eine Adresse schon eingetragen ist).
    Rueckgabe: 'sent' | 'invalid' | 'off'. Fehler beim Mailversand werden geloggt, nicht angezeigt."""
    from app.models import NewsletterSubscriber
    if not enabled():
        return "off"
    e = clean_email(email)
    if not e:
        return "invalid"
    if not (daily or weekly):
        return "nochoice"
    now = datetime.now(timezone.utc)
    row = db.scalars(select(NewsletterSubscriber).where(NewsletterSubscriber.email == e)).first()
    if row and row.confirmed_at and not row.unsubscribed_at:
        return "sent"                                   # schon aktiv: nichts aendern (das geht nur ueber den Link in der Mail)
    if row is None:
        row = NewsletterSubscriber(email=e, token=secrets.token_urlsafe(32), created_at=now)
        db.add(row)
    elif row.unsubscribed_at:                           # erneute Anmeldung nach Abmeldung: neue Einwilligung noetig
        row.unsubscribed_at, row.confirmed_at, row.token = None, None, secrets.token_urlsafe(32)
    row.daily, row.weekly = bool(daily), bool(weekly)
    last = row.confirm_sent_at
    if last and last.tzinfo is None:
        last = last.replace(tzinfo=timezone.utc)
    if last and now - last < CONFIRM_RESEND_AFTER:
        db.commit()
        return "sent"                                   # nicht mit Bestaetigungsmails zuschuetten
    row.confirm_sent_at = now
    db.commit()
    link = f"{_site()}/newsletter/bestaetigen/{row.token}"
    what = " und ".join(x for x, on in (("den täglichen Tagesbericht", row.daily), ("den Wochenbericht (montags)", row.weekly)) if on)
    text = ("Hallo,\n\njemand (hoffentlich du) hat diese Adresse für den Newsletter des AfD-Monitors eingetragen: "
            f"{what}.\n\n"
            f"Bitte bestätige die Anmeldung mit diesem Link:\n{link}\n\n"
            "Wenn du das nicht warst, ignoriere diese Mail einfach. Ohne Bestätigung schicken wir dir nichts, "
            "und die Adresse wird nach 7 Tagen gelöscht.\n\n"
            f"AfD-Monitor · {_site()}\nDatenschutz: {_site()}/datenschutz#newsletter\n")
    try:
        with Mailer() as m:
            m.send(_message(row.email, "Bitte bestätigen: Newsletter des AfD-Monitors", text))
    except Exception as exc:
        logger.error("Newsletter: Bestaetigungsmail nicht versendet: %s", type(exc).__name__)
    return "sent"


def confirm(db: Session, token: str) -> bool:
    from app.models import NewsletterSubscriber
    row = db.scalars(select(NewsletterSubscriber).where(NewsletterSubscriber.token == token)).first()
    if not row or row.unsubscribed_at:
        return False
    if not row.confirmed_at:
        row.confirmed_at = datetime.now(timezone.utc)
        db.commit()
    return True


def by_token(db: Session, token: str):
    from app.models import NewsletterSubscriber
    return db.scalars(select(NewsletterSubscriber).where(NewsletterSubscriber.token == token)).first()


def set_prefs(db: Session, token: str, daily: bool, weekly: bool) -> str:
    """Auswahl aendern ueber den persoenlichen Link. Nichts gewaehlt = abmelden."""
    row = by_token(db, token)
    if not row:
        return "badtoken"
    if not (daily or weekly):
        return "unsubscribed" if unsubscribe(db, token) else "badtoken"
    row.daily, row.weekly = bool(daily), bool(weekly)
    if row.unsubscribed_at:                     # Wiederanmeldung ueber den eigenen Link: Adresse ist bestaetigt
        row.unsubscribed_at = None
        row.confirmed_at = row.confirmed_at or datetime.now(timezone.utc)
    db.commit()
    return "saved"


def unsubscribe(db: Session, token: str) -> bool:
    from app.models import NewsletterSubscriber
    row = db.scalars(select(NewsletterSubscriber).where(NewsletterSubscriber.token == token)).first()
    if not row:
        return False
    if not row.unsubscribed_at:
        row.unsubscribed_at = datetime.now(timezone.utc)
        db.commit()
    return True


def cleanup(db: Session) -> dict:
    """Unbestaetigte nach 7 Tagen, Abgemeldete nach 30 Tagen loeschen."""
    from sqlalchemy import delete
    from app.models import NewsletterSubscriber as N
    now = datetime.now(timezone.utc)
    a = db.execute(delete(N).where(N.confirmed_at.is_(None), N.created_at < now - UNCONFIRMED_TTL)).rowcount or 0
    b = db.execute(delete(N).where(N.unsubscribed_at.is_not(None), N.unsubscribed_at < now - UNSUBSCRIBED_TTL)).rowcount or 0
    db.commit()
    return {"unbestaetigt": a, "abgemeldet": b}


def stats(db: Session) -> dict:
    from app.models import NewsletterIssue, NewsletterSubscriber as N
    active = db.scalar(select(func.count(N.id)).where(N.confirmed_at.is_not(None), N.unsubscribed_at.is_(None))) or 0
    act = (N.confirmed_at.is_not(None), N.unsubscribed_at.is_(None))
    daily = db.scalar(select(func.count(N.id)).where(*act, N.daily.is_(True))) or 0
    weekly = db.scalar(select(func.count(N.id)).where(*act, N.weekly.is_(True))) or 0
    pending = db.scalar(select(func.count(N.id)).where(N.confirmed_at.is_(None))) or 0
    week = db.scalar(select(func.count(N.id)).where(N.confirmed_at >= datetime.now(timezone.utc) - timedelta(days=7))) or 0
    issues = list(db.scalars(select(NewsletterIssue).order_by(NewsletterIssue.sent_at.desc()).limit(10)))
    return {"active": active, "pending": pending, "new_week": week, "issues": issues, "enabled": enabled(),
            "daily": daily, "weekly": weekly}


# ── Ausgabe verschicken ──────────────────────────────────────────────────────

def _with_unsubscribe(html: str, text: str, url: str) -> tuple:
    foot_html = (f'<p style="font-size:12px;color:#666;margin-top:16px;">Du bekommst diese Mail, weil du den Newsletter '
                 f'des AfD-Monitors bestellt hast. <a href="{url}" style="color:#666;">Abmelden oder Auswahl ändern</a> '
                 f'(täglich / wöchentlich).</p>')
    html = html.replace("</div></body></html>", foot_html + "</div></body></html>")
    text = text + f"\n--\nAbmelden oder Auswahl ändern: {url}\n"
    return html, text


def send_issue(db: Session, slug: Optional[str] = None, test_to: Optional[str] = None,
               dry_run: bool = False, force: bool = False, kind: str = "wochenbericht") -> dict:
    """Verschickt einen Blogbeitrag. Ohne slug: neuester veroeffentlichter Beitrag der Art `kind`.
    Empfaenger je nach Art: Tagesbericht -> wer taeglich will, Wochenbericht -> wer woechentlich will,
    sonstiger Beitrag -> alle. Satire wird nicht verschickt."""
    from app.blog import store
    from app.blog.weekly import newsletter_html, newsletter_text
    from app.models import BlogPost, NewsletterIssue, NewsletterSubscriber as N
    if not enabled() and not dry_run:
        return {"status": "aus", "hinweis": "SMTP_HOST und NEWSLETTER_FROM setzen"}
    if slug:
        post = store.by_slug(db, slug)
    else:
        post = db.scalars(select(BlogPost).where(BlogPost.status == "published", BlogPost.kind == kind)
                          .order_by(BlogPost.day.desc())).first()
        if post and kind == "tagesbericht" and post.day < (datetime.now(timezone.utc).date()
                                                           - timedelta(days=DAILY_MAX_AGE_DAYS)):
            return {"status": "uebersprungen", "hinweis": f"kein aktueller Tagesbericht veroeffentlicht (zuletzt {post.day})"}
    if not post:
        return {"status": "fehler", "hinweis": "kein veroeffentlichter Beitrag gefunden"}
    if post.status != "published" and not test_to:
        return {"status": "fehler", "hinweis": "Beitrag ist noch nicht veroeffentlicht"}
    audience = AUDIENCE.get(post.kind)
    if not audience:
        return {"status": "fehler", "hinweis": "Satire wird nicht per Mail verschickt"}
    if not test_to and not force and db.scalars(select(NewsletterIssue).where(NewsletterIssue.slug == post.slug)).first():
        return {"status": "uebersprungen", "hinweis": f"{post.slug} wurde schon verschickt"}

    url = f"{_site()}/"     # Berichte sind nicht oeffentlich (kein Blog mehr): Link auf die Startseite
    html, text = newsletter_html(post.title, post.body_md, url), newsletter_text(post.title, post.body_md, url)
    if test_to:
        recipients = [(clean_email(test_to), "test")]
        if not recipients[0][0]:
            return {"status": "fehler", "hinweis": "ungueltige Testadresse"}
    else:
        q = select(N.email, N.token).where(N.confirmed_at.is_not(None), N.unsubscribed_at.is_(None))
        if audience == "daily":
            q = q.where(N.daily.is_(True))
        elif audience == "weekly":
            q = q.where(N.weekly.is_(True))
        recipients = list(db.execute(q).all())
    if dry_run:
        return {"status": "trockenlauf", "titel": post.title, "empfaenger": len(recipients)}

    sent = failed = 0
    with Mailer() as m:
        for email, token in recipients:
            unsub = f"{_site()}/newsletter/abmelden/{token}"
            h, t = _with_unsubscribe(html, text, unsub)
            try:
                m.send(_message(email, post.title, t, h, unsubscribe_url=unsub))
                sent += 1
            except smtplib.SMTPRecipientsRefused:
                failed += 1
            except Exception as exc:
                failed += 1
                logger.warning("Newsletter: Versand an eine Adresse fehlgeschlagen: %s", type(exc).__name__)
            time.sleep(SEND_PAUSE)
    if not test_to:
        row = db.scalars(select(NewsletterIssue).where(NewsletterIssue.slug == post.slug)).first()
        if row:
            row.sent_at, row.recipients, row.failed = datetime.now(timezone.utc), sent, failed
        else:
            db.add(NewsletterIssue(slug=post.slug, subject=post.title[:300], recipients=sent, failed=failed))
        db.commit()
    logger.info("Newsletter: %s an %d verschickt, %d fehlgeschlagen", post.slug, sent, failed)
    return {"status": "verschickt", "titel": post.title, "empfaenger": sent, "fehler": failed}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Newsletter des AfD-Monitors")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("send", help="Ausgabe verschicken (Standard: neuester Wochenbericht)")
    sp.add_argument("--kind", default="wochenbericht", choices=["tagesbericht", "wochenbericht"])
    sp.add_argument("--slug")
    sp.add_argument("--test", help="nur an diese Adresse (zum Pruefen)")
    sp.add_argument("--dry-run", action="store_true")
    sp.add_argument("--force", action="store_true", help="auch wenn schon verschickt")
    sp.add_argument("--auto", action="store_true", help="nur wenn NEWSLETTER_AUTO_SEND=true (fuer den Timer)")
    sub.add_parser("cleanup")
    sub.add_parser("stats")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    from app.db import SessionLocal
    with SessionLocal() as db:
        if a.cmd == "send":
            if a.auto and not get_settings().newsletter_auto_send:
                print("NEWSLETTER_AUTO_SEND ist aus -- nichts verschickt.")
                return 0
            cleanup(db)
            print(send_issue(db, a.slug, a.test, a.dry_run, a.force, kind=a.kind))
        elif a.cmd == "cleanup":
            print(cleanup(db))
        else:
            st = stats(db)
            print(f"aktiv {st['active']} (taeglich {st['daily']}, woechentlich {st['weekly']}) · "
                  f"unbestaetigt {st['pending']} · neu (7 Tage) {st['new_week']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
