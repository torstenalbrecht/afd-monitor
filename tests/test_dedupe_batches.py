from datetime import datetime, timezone
from types import SimpleNamespace


class FakeDB:
    """Zaehlt INSERT-Anweisungen und Zeilen je Anweisung, ohne echte Datenbank."""

    def __init__(self):
        self.batches, self.commits = [], 0

    def execute(self, stmt):
        n = len(stmt._multi_values[0])
        self.batches.append(n)
        return SimpleNamespace(fetchall=lambda: [object()] * n)

    def commit(self):
        self.commits += 1

    def rollback(self):
        pass


def test_persist_items_writes_in_batches(monkeypatch):
    from app.pipeline import dedupe
    from app import umfeld
    monkeypatch.setattr(umfeld, "category_lookup", lambda db: {})
    now = datetime.now(timezone.utc)
    items = [SimpleNamespace(source="telegram", source_id=str(i), channel_or_account="kanal", bundesland=None,
                             author_display_name=None, text=f"AfD Beitrag {i}", url=None, published_at=now)
             for i in range(1234)]
    db = FakeDB()
    assert dedupe.persist_items(db, items) == 1234
    assert db.batches == [500, 500, 234] and db.commits == 3
