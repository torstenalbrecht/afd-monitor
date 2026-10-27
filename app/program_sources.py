"""Offizielle Programm-Dokumente der AfD -- Bund und Laender.

Alle URLs wurden verifiziert. Da PDF-URLs sich bei Seitenrelaunch aendern
koennen, empfiehlt es sich, zusaetzlich die Programm-Seiten (nicht nur die
direkten PDF-Links) zu beobachten -- der Tracker erkennt Aenderungen auch
dann wenn eine neue PDF-Version hochgeladen wird.

Tipp: bei toten Links die URL durch die jeweilige Programm-Seite ersetzen
(z.B. afd.de/programm statt des direkten PDF-Links) -- trafilatura extrahiert
den Text auch aus HTML-Seiten.
"""
from dataclasses import dataclass


@dataclass
class ProgramSource:
    level: str   # "Bund" oder Bundesland-Code
    title: str
    url: str


PROGRAM_SOURCES: list = [

    # === Bundesebene ===
    ProgramSource(
        level="Bund",
        title="Bundestagswahlprogramm 2025 'Zeit fuer Deutschland'",
        url="https://www.afd.de/wp-content/uploads/2025/02/AfD_Bundestagswahlprogramm2025_web.pdf",
    ),
    ProgramSource(
        level="Bund",
        title="Grundsatzprogramm der AfD",
        url="https://www.afd.de/grundsatzprogramm/",
    ),

    # === Landesverbaende / Fraktionen ===
    ProgramSource(
        level="SN",
        title="AfD Sachsen -- Wahlprogramm Landtagswahl 2024",
        url="https://afdsachsen.de/wp-content/uploads/afd-wahlprogramm-landtagswahl-sachsen-2024.pdf",
    ),
    ProgramSource(
        level="TH",
        title="AfD Thueringen -- Wahlprogramm Landtagswahl 2024",
        url="https://afd-thueringen.de/wp-content/uploads/2025/01/wahlprogramm_2024_web-min.pdf",
    ),
    ProgramSource(
        level="BB",
        title="AfD Brandenburg -- Regierungsprogramm Landtagswahl 2024",
        url="https://afd-brandenburg.de/wp-content/uploads/2025/01/LTW24_RP.pdf",
    ),
    ProgramSource(
        level="BW",
        title="AfD Baden-Wuerttemberg -- Grundsatzprogramm",
        url="https://afd-bw.de/partei/programm",
    ),

    # === Noch zu vervollstaendigen ===
    # Die folgenden Landes-URLs konnten nicht verifiziert werden --
    # bitte jeweils die aktuelle Programm-Seite des Landesverbands aufrufen
    # und die korrekte PDF-URL eintragen:
    #
    # ProgramSource(level="BY", title="AfD Bayern -- Wahlprogramm LTW 2023",
    #     url="https://www.afd-bayern.de/..."),
    # ProgramSource(level="NW", title="AfD NRW -- Wahlprogramm LTW 2022",
    #     url="https://www.afd-nrw.de/..."),
    # ProgramSource(level="NI", title="AfD Niedersachsen -- Wahlprogramm LTW 2022",
    #     url="https://www.afd-niedersachsen.de/..."),
    # ProgramSource(level="HE", title="AfD Hessen -- Wahlprogramm LTW 2023",
    #     url="https://afd-hessen.de/..."),
    # ProgramSource(level="ST", title="AfD Sachsen-Anhalt -- Wahlprogramm LTW 2021",
    #     url="https://www.afd-lsa.de/..."),
    # ProgramSource(level="MV", title="AfD MV -- Wahlprogramm LTW 2021",
    #     url="https://www.afd-mv.de/..."),
    # ProgramSource(level="SH", title="AfD Schleswig-Holstein -- Wahlprogramm LTW 2022",
    #     url="https://www.afd-sh.de/..."),
    # ProgramSource(level="RP", title="AfD Rheinland-Pfalz -- Wahlprogramm LTW 2021",
    #     url="https://www.afd-rlp.de/..."),
    # ProgramSource(level="SL", title="AfD Saarland -- Wahlprogramm LTW 2022",
    #     url="https://www.afd-saarland.de/..."),
    # ProgramSource(level="HH", title="AfD Hamburg -- Wahlprogramm Buergerschaft 2025",
    #     url="https://www.afd-hamburg.de/..."),
    # ProgramSource(level="BE", title="AfD Berlin -- Wahlprogramm AH 2023",
    #     url="https://afd-berlin.de/..."),
    # ProgramSource(level="HB", title="AfD Bremen -- Wahlprogramm Buergerschaft 2023",
    #     url="https://www.afd-bremen.de/..."),
]
