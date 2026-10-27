"""Baut die Blog-Seite aus dem Checkout neu (BLOG_REPO_DIR) und tauscht site/ aus.
Aufruf im App-Container:  python -m app.blog.rebuild
Wird von deploy/blog/update.sh nach einem `git reset` benutzt, damit Beitraege vom MacBook auf dem Server erscheinen."""
from app.blog.publishers import _build_site
from app.config import get_settings

if __name__ == "__main__":
    s = get_settings()
    _build_site(__import__("pathlib").Path(s.blog_repo_dir), s.blog_site_dir)
    print(f"Seite neu gebaut: {s.blog_repo_dir}/{s.blog_site_dir}")
