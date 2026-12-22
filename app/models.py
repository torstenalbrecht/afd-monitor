import hashlib
import uuid
from datetime import date, datetime
from typing import List, Optional

from sqlalchemy import (
    Boolean, Date, DateTime, ForeignKey, Index,
    Integer, String, Text, UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base


class Post(Base):
    __tablename__ = "posts"
    __table_args__ = (
        UniqueConstraint("content_hash", name="uq_posts_content_hash"),
        Index("ix_posts_source_published", "source", "published_at"),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    source: Mapped[str] = mapped_column(String(32))
    source_id: Mapped[str] = mapped_column(String(256))
    channel_or_account: Mapped[str] = mapped_column(String(256))
    bundesland: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    author_display_name: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    text: Mapped[str] = mapped_column(Text)
    url: Mapped[Optional[str]] = mapped_column(String(1024), nullable=True)
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    collected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)
    content_hash: Mapped[str] = mapped_column(String(64))
    matched_keywords: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    is_filtered_out: Mapped[bool] = mapped_column(Boolean, default=False)
    agent_reviewed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    agent_relevant: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    agent_note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    agent_steps_taken: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # NULL = normaler Eintrag (Partei/Amt); "umfeld" = Umfeld-Medium (kein Parteikanal), siehe app/umfeld.py
    category: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)

    @staticmethod
    def make_content_hash(source: str, channel: str, text: str) -> str:
        raw = f"{source}:{channel}:{text.strip().lower()}"
        return hashlib.sha256(raw.encode()).hexdigest()


class DailySummary(Base):
    __tablename__ = "daily_summaries"
    __table_args__ = (UniqueConstraint("summary_date", "bundesland", name="uq_summary_date_bundesland"),)
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    summary_date: Mapped[date] = mapped_column(Date)
    bundesland: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    post_count: Mapped[int] = mapped_column(default=0)          # Beitraege, die die KI im Wortlaut gesehen hat
    total_count: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)   # alle Beitraege des Zeitraums
    summary_text: Mapped[str] = mapped_column(Text)
    generated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)
    # Redaktion (app/redaktion.py): neue Presseschauen sind Entwuerfe, oeffentlich erst nach Freigabe
    entwurf: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    ki_hinweis: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")   # Altbestand: ungeprueft veroeffentlicht
    veroeffentlicht_am: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    bearbeitet_am: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    items: Mapped[List["SummaryItem"]] = relationship(back_populates="summary")


class SummaryItem(Base):
    __tablename__ = "summary_items"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    summary_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("daily_summaries.id"))
    post_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("posts.id"))
    summary: Mapped[DailySummary] = relationship(back_populates="items")


class LinkedResource(Base):
    __tablename__ = "linked_resources"
    __table_args__ = (UniqueConstraint("post_id", "url", name="uq_linked_resource"),)
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    post_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("posts.id"))
    url: Mapped[str] = mapped_column(String(2048))
    domain: Mapped[str] = mapped_column(String(256))
    status: Mapped[str] = mapped_column(String(16))
    error_message: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    title: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    extracted_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    llm_note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)
    post: Mapped["Post"] = relationship()


class ProgramDocument(Base):
    __tablename__ = "program_documents"
    __table_args__ = (UniqueConstraint("url", name="uq_program_document_url"),)
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    level: Mapped[str] = mapped_column(String(32))
    title: Mapped[str] = mapped_column(String(512))
    url: Mapped[str] = mapped_column(String(2048))
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)
    versions: Mapped[List["ProgramVersion"]] = relationship(
        back_populates="document", order_by="ProgramVersion.fetched_at"
    )


class ProgramVersion(Base):
    __tablename__ = "program_versions"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("program_documents.id"))
    content_hash: Mapped[str] = mapped_column(String(64))
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)
    full_text: Mapped[str] = mapped_column(Text)
    diff_from_previous: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    change_summary: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    document: Mapped[ProgramDocument] = relationship(back_populates="versions")


class CandidateSource(Base):
    __tablename__ = "candidate_sources"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    url: Mapped[str] = mapped_column(String(2048))
    kind: Mapped[str] = mapped_column(String(32))
    reason: Mapped[str] = mapped_column(Text)
    discovered_from_post_id: Mapped[Optional[uuid.UUID]] = mapped_column(ForeignKey("posts.id"), nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="pending")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)
    reviewed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class MonitoredChannel(Base):
    """Aktiv beobachtete Kanaele -- wird aus dem Dashboard befuellt."""
    __tablename__ = "monitored_channels"
    __table_args__ = (UniqueConstraint("kind", "handle", name="uq_monitored_channel"),)
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    kind: Mapped[str] = mapped_column(String(32))
    handle: Mapped[str] = mapped_column(String(512))
    bundesland: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    added_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)
    added_from_candidate_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        ForeignKey("candidate_sources.id"), nullable=True
    )
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # "partei" (Standard: Partei, Gliederungen, Amtstraeger) | "umfeld" (Umfeld-Medium)
    category: Mapped[str] = mapped_column(String(16), default="partei", server_default="partei")


class ChannelStat(Base):
    """Abonnentenzahl eines Kanals zu einem Zeitpunkt."""
    __tablename__ = "channel_stats"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    channel_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("monitored_channels.id"))
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)
    subscriber_count: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    channel: Mapped["MonitoredChannel"] = relationship()


class PostReaction(Base):
    """Aggregierte Reaktionskennzahlen + Stimmungsmessung fuer einen Post."""
    __tablename__ = "post_reactions"
    __table_args__ = (UniqueConstraint("post_id", name="uq_post_reactions_post_id"),)
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    post_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("posts.id"))
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)
    retweet_count: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    like_count: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    reply_count: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    quote_count: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    sentiment: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    sentiment_note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    is_viral_alert: Mapped[bool] = mapped_column(Boolean, default=False)
    alert_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    alert_notified_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    post: Mapped["Post"] = relationship()


class PostReactionSnapshot(Base):
    """Zeitreihe der Engagement-Zahlen -- 1h, 6h, 24h, 7d nach Veroeffentlichung."""
    __tablename__ = "post_reaction_snapshots"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    post_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("posts.id"))
    snapshot_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)
    hours_after_publish: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    retweet_count: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    like_count: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    reply_count: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    quote_count: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    post: Mapped["Post"] = relationship()


class PostReplyAnalysis(Base):
    """Geschaetzte Anteile problematischer Antworten unter einem Post. NUR Zaehler: weder Antworttexte noch Konten werden gespeichert."""
    __tablename__ = "post_reply_analyses"
    __table_args__ = (UniqueConstraint("post_id", name="uq_post_reply_analyses_post_id"),)
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    post_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("posts.id"))
    analyzed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)
    sample_size: Mapped[int] = mapped_column(Integer)
    n_fremdenfeindlich: Mapped[int] = mapped_column(Integer, default=0)
    n_extrem: Mapped[int] = mapped_column(Integer, default=0)
    n_sonstige: Mapped[int] = mapped_column(Integer, default=0)
    n_unklar: Mapped[int] = mapped_column(Integer, default=0)
    reply_count_at_analysis: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    method: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    post: Mapped["Post"] = relationship()


class Person(Base):
    """AfD-Politiker oder relevante Person mit allen Quellen-Verknüpfungen."""
    __tablename__ = "persons"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(256))
    slug: Mapped[str] = mapped_column(String(128), unique=True)
    role: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    bundesland: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    party_level: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    telegram_handle: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    twitter_handle: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    tiktok_handle: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    youtube_channel_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    wikipedia_url: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    bundestag_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    bio_summary: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    added_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)
    youtube_channels: Mapped[List["YoutubeChannel"]] = relationship(back_populates="person")
    youtube_videos: Mapped[List["YoutubeVideo"]] = relationship(back_populates="person")


class YoutubeChannel(Base):
    """Beobachteter YouTube-Kanal."""
    __tablename__ = "youtube_channels"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    channel_id: Mapped[str] = mapped_column(String(64), unique=True)
    channel_name: Mapped[str] = mapped_column(String(256))
    person_id: Mapped[Optional[uuid.UUID]] = mapped_column(ForeignKey("persons.id"), nullable=True)
    bundesland: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    added_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    person: Mapped[Optional["Person"]] = relationship(back_populates="youtube_channels")
    # videos: via channel_id String-Match, kein ORM-Relationship


class YoutubeVideo(Base):
    """Gesammeltes YouTube-Video."""
    __tablename__ = "youtube_videos"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    video_id: Mapped[str] = mapped_column(String(32), unique=True)
    channel_id: Mapped[str] = mapped_column(String(64))
    channel_name: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    person_id: Mapped[Optional[uuid.UUID]] = mapped_column(ForeignKey("persons.id"), nullable=True)
    title: Mapped[str] = mapped_column(String(512))
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    published_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    view_count: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    like_count: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    comment_count: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    duration_seconds: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    thumbnail_url: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    llm_summary: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    collected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)
    # channel: via channel_id String-Match, kein ORM-Relationship
    person: Mapped[Optional["Person"]] = relationship(back_populates="youtube_videos")


class CoordinationCluster(Base):
    """Gruppe von Posts mit gleichem/aehnlichem Inhalt -- Koordinations-Indikator."""
    __tablename__ = "coordination_clusters"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    content_hash: Mapped[str] = mapped_column(String(64))
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    post_count: Mapped[int] = mapped_column(Integer, default=1)
    source_count: Mapped[int] = mapped_column(Integer, default=1)
    sample_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    is_alert: Mapped[bool] = mapped_column(Boolean, default=False)
    alert_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)


class ChangelogEntry(Base):
    """Changelog-Eintrag fuer die oeffentliche Changelog-Seite."""
    __tablename__ = "changelog_entries"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    version: Mapped[str] = mapped_column(String(32))
    release_date: Mapped[date] = mapped_column(Date)
    title: Mapped[str] = mapped_column(String(256))
    description: Mapped[str] = mapped_column(Text)
    category: Mapped[str] = mapped_column(String(32))  # neu|verbesserung|fix
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)


class Demonstration(Base):
    """Demonstration/Kundgebung gegen die AfD (Widerstand-Karte)."""
    __tablename__ = "demonstrations"
    __table_args__ = (Index("ix_demos_status_starts", "status", "starts_at"),)
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    title: Mapped[str] = mapped_column(String(200))
    city: Mapped[str] = mapped_column(String(100))
    bundesland: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)  # Code, z.B. "SN"
    lat: Mapped[Optional[float]] = mapped_column(nullable=True)
    lon: Mapped[Optional[float]] = mapped_column(nullable=True)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    meeting_point: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    organizer: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    url: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="pending")  # pending|approved|rejected
    submitted_by_public: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)


class AppState(Base):
    """Kleiner Schluessel/Wert-Speicher fuer Betriebszustand (z. B. zuletzt gemeldete Probleme)."""
    __tablename__ = "app_state"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)


class PageviewDaily(Base):
    """Eigene, datenschutzfreundliche Reichweitenmessung: nur Tageszaehler, keine Personen-/Geraetedaten.

    path '*' = Gesamtwerte der Seite. channel: web | onion | bot.
    """
    __tablename__ = "pageview_daily"
    __table_args__ = (UniqueConstraint("day", "path", "channel", name="uq_pageview_daily"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    day: Mapped[date] = mapped_column(Date, index=True)
    path: Mapped[str] = mapped_column(String(160))
    channel: Mapped[str] = mapped_column(String(8))
    views: Mapped[int] = mapped_column(Integer, default=0)
    visitors: Mapped[int] = mapped_column(Integer, default=0)


class ReferrerDaily(Base):
    """Tageszaehler je Herkunfts-Domain (nur Domain, nie die volle URL)."""
    __tablename__ = "referrer_daily"
    __table_args__ = (UniqueConstraint("day", "domain", name="uq_referrer_daily"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    day: Mapped[date] = mapped_column(Date, index=True)
    domain: Mapped[str] = mapped_column(String(100))
    views: Mapped[int] = mapped_column(Integer, default=0)


# ── abgeordnetenwatch.de (CC0): Mandate, Abstimmungen, Nebeneinkuenfte der AfD ──────────────

class AwMandate(Base):
    """Laufendes Mandat eines AfD-Politikers (abgeordnetenwatch candidacies-mandates)."""
    __tablename__ = "aw_mandates"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)              # abgeordnetenwatch-ID
    politician_id: Mapped[int] = mapped_column(Integer, index=True)
    name: Mapped[str] = mapped_column(String(256))
    parliament: Mapped[str] = mapped_column(String(128))                    # z. B. "Bundestag", "Sachsen"
    period_id: Mapped[int] = mapped_column(Integer, index=True)
    period_label: Mapped[str] = mapped_column(String(256))
    fraction_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    fraction_label: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    aw_url: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)


class AwPoll(Base):
    """Namentliche Abstimmung, an der AfD-Abgeordnete teilgenommen haben."""
    __tablename__ = "aw_polls"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    period_id: Mapped[int] = mapped_column(Integer, index=True)
    parliament: Mapped[str] = mapped_column(String(128))
    title: Mapped[str] = mapped_column(String(1024))
    poll_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True, index=True)
    accepted: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    intro: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    aw_url: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    collected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)


class AwVote(Base):
    __tablename__ = "aw_votes"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    poll_id: Mapped[int] = mapped_column(Integer, ForeignKey("aw_polls.id"), index=True)
    mandate_id: Mapped[int] = mapped_column(Integer, index=True)
    name: Mapped[str] = mapped_column(String(256))
    vote: Mapped[str] = mapped_column(String(16))                           # yes | no | abstain | no_show


class AwSidejob(Base):
    """Nebentaetigkeit/Nebeneinkunft (nur Bundestag, Angaben der Bundestagsverwaltung)."""
    __tablename__ = "aw_sidejobs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    mandate_id: Mapped[int] = mapped_column(Integer, index=True)
    name: Mapped[str] = mapped_column(String(256))
    label: Mapped[str] = mapped_column(String(1024))
    organization: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    category: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    income_level: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    interval: Mapped[Optional[str]] = mapped_column(String(8), nullable=True)
    data_change_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)


# ── Meta-Werbebibliothek: politische Anzeigen von AfD-Seiten ──────────────────────────────────

class MetaAd(Base):
    __tablename__ = "meta_ads"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)           # Library-ID
    page_id: Mapped[str] = mapped_column(String(32), index=True)
    page_name: Mapped[str] = mapped_column(String(256))
    bylines: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    body: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    link_title: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    start_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    stop_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    currency: Mapped[Optional[str]] = mapped_column(String(8), nullable=True)
    spend_min: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    spend_max: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    impressions_min: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    impressions_max: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    platforms: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    regions: Mapped[Optional[str]] = mapped_column(Text, nullable=True)        # JSON: [[Region, Anteil], ...]
    demographics: Mapped[Optional[str]] = mapped_column(Text, nullable=True)   # JSON wie von Meta geliefert
    first_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)


# ── OParl: Antraege/Anfragen von AfD-Fraktionen in Kommunalparlamenten ───────────────────────

class CouncilPaper(Base):
    __tablename__ = "council_papers"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)           # sha256 der OParl-URL
    oparl_url: Mapped[str] = mapped_column(String(1024))
    body_name: Mapped[str] = mapped_column(String(256), index=True)
    bundesland: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    name: Mapped[str] = mapped_column(String(1024))
    reference: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    paper_type: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    paper_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True, index=True)
    originator: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    matched_by: Mapped[str] = mapped_column(String(16))                     # organization | text
    web_url: Mapped[Optional[str]] = mapped_column(String(1024), nullable=True)
    file_url: Mapped[Optional[str]] = mapped_column(String(1024), nullable=True)
    first_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)


class BlogPost(Base):
    """Beitraege des Blogs unter /blog (Tagesberichte, Satire, eigene Texte)."""
    __tablename__ = "blog_posts"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    slug: Mapped[str] = mapped_column(String(160), unique=True, index=True)
    kind: Mapped[str] = mapped_column(String(32), default="tagesbericht")       # tagesbericht | satire | beitrag
    title: Mapped[str] = mapped_column(String(300))
    excerpt: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    body_md: Mapped[str] = mapped_column(Text)
    day: Mapped[date] = mapped_column(Date, index=True)
    tags: Mapped[str] = mapped_column(String(300), default="")                 # kommagetrennt
    status: Mapped[str] = mapped_column(String(16), default="draft", index=True)  # draft | published
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)
    updated_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    published_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class PodcastEpisode(Base):
    """Folgen des Podcasts zum Wochenbericht. Eingesprochen von Hand; Audio liegt in PODCAST_DIR, nicht in der DB.
    Oeffentlich (Seite /podcast, Feed) sind nur Folgen mit status = "published" und Audiodatei."""
    __tablename__ = "podcast_episodes"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    slug: Mapped[str] = mapped_column(String(80), unique=True, index=True)          # kw47-2026
    week: Mapped[date] = mapped_column(Date, unique=True, index=True)               # Montag der Woche
    title: Mapped[str] = mapped_column(String(300))
    description: Mapped[str] = mapped_column(Text, default="")                       # Shownotes (kurz)
    script: Mapped[str] = mapped_column(Text, default="")                            # Sprechfassung = Transkript
    audio_file: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)    # Dateiname in PODCAST_DIR
    audio_type: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)     # audio/mpeg | audio/mp4
    audio_bytes: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    duration_s: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="draft", index=True)     # draft | published
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)
    updated_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    published_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class NewsletterSubscriber(Base):
    """Newsletter-Abonnent:innen. Gespeichert wird nur, was fuer Versand und Nachweis der Einwilligung noetig ist:
    E-Mail-Adresse, Zeitpunkte von Anmeldung, Bestaetigung und Abmeldung, ein zufaelliges Token. Keine IP-Adresse."""
    __tablename__ = "newsletter_subscribers"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(String(254), unique=True, index=True)
    token: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)
    confirm_sent_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    confirmed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    unsubscribed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    daily: Mapped[bool] = mapped_column(Boolean, default=False)      # Tagesbericht jeden Morgen
    weekly: Mapped[bool] = mapped_column(Boolean, default=True)      # Wochenbericht montags


class NewsletterIssue(Base):
    """Verschickte Ausgaben -- verhindert doppelten Versand."""
    __tablename__ = "newsletter_issues"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    slug: Mapped[str] = mapped_column(String(160), unique=True)
    subject: Mapped[str] = mapped_column(String(300))
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)
    recipients: Mapped[int] = mapped_column(Integer, default=0)
    failed: Mapped[int] = mapped_column(Integer, default=0)


# ── Presseschau-Entwuerfe sind oeffentlich unsichtbar ────────────────────────
# Jede ORM-Abfrage auf DailySummary sieht nur freigegebene Presseschauen (entwurf = false).
# Wer Entwuerfe braucht (Redaktion, Generator, Reparatur, Blog-Agent), setzt execution_options(entwuerfe=True).
from sqlalchemy import event as _event                      # noqa: E402
from sqlalchemy.orm import Session as _Session, with_loader_criteria as _with_loader_criteria  # noqa: E402


@_event.listens_for(_Session, "do_orm_execute")
def _nur_freigegebene_presseschau(state):
    if (state.is_select and not state.is_column_load and not state.is_relationship_load
            and not state.execution_options.get("entwuerfe", False)):
        state.statement = state.statement.options(
            _with_loader_criteria(DailySummary, DailySummary.entwurf.is_(False), include_aliases=True))
