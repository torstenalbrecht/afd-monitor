import logging as _logging

# httpx/httpcore schreiben auf INFO jede Anfrage MIT vollstaendiger URL ins Log. Bei der Meta-API und dem
# Telegram-Bot steckt das Zugangs-Token in der URL -> nur Warnungen und Fehler dieser Bibliotheken loggen.
for _name in ("httpx", "httpcore"):
    _logging.getLogger(_name).setLevel(_logging.WARNING)
