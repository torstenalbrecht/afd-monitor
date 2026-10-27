"""Koordinaten deutscher Staedte (Name -> (lat, lon, Bundesland-Code)).

Dient dem Geocoding ohne externe Dienste. Unbekannte Staedte koennen im
Admin mit manuellen Koordinaten angelegt werden.
"""
CITIES = {
    "berlin": (52.520, 13.405, "BE"), "hamburg": (53.551, 9.994, "HH"),
    "münchen": (48.137, 11.575, "BY"), "köln": (50.938, 6.960, "NW"),
    "frankfurt am main": (50.110, 8.682, "HE"), "frankfurt": (50.110, 8.682, "HE"),
    "stuttgart": (48.776, 9.183, "BW"), "düsseldorf": (51.228, 6.774, "NW"),
    "leipzig": (51.340, 12.375, "SN"), "dortmund": (51.514, 7.468, "NW"),
    "essen": (51.456, 7.012, "NW"), "bremen": (53.079, 8.802, "HB"),
    "dresden": (51.051, 13.738, "SN"), "hannover": (52.375, 9.732, "NI"),
    "nürnberg": (49.452, 11.077, "BY"), "duisburg": (51.435, 6.763, "NW"),
    "bochum": (51.482, 7.216, "NW"), "wuppertal": (51.256, 7.150, "NW"),
    "bielefeld": (52.021, 8.533, "NW"), "bonn": (50.737, 7.098, "NW"),
    "münster": (51.961, 7.626, "NW"), "karlsruhe": (49.007, 8.404, "BW"),
    "mannheim": (49.489, 8.467, "BW"), "augsburg": (48.371, 10.898, "BY"),
    "wiesbaden": (50.082, 8.240, "HE"), "mönchengladbach": (51.195, 6.442, "NW"),
    "gelsenkirchen": (51.517, 7.086, "NW"), "braunschweig": (52.269, 10.521, "NI"),
    "kiel": (54.323, 10.123, "SH"), "chemnitz": (50.833, 12.919, "SN"),
    "aachen": (50.776, 6.084, "NW"), "halle": (51.483, 11.970, "ST"),
    "halle (saale)": (51.483, 11.970, "ST"), "magdeburg": (52.121, 11.628, "ST"),
    "freiburg": (47.999, 7.842, "BW"), "krefeld": (51.339, 6.585, "NW"),
    "lübeck": (53.866, 10.686, "SH"), "mainz": (50.000, 8.271, "RP"),
    "erfurt": (50.978, 11.029, "TH"), "rostock": (54.092, 12.099, "MV"),
    "kassel": (51.312, 9.480, "HE"), "hagen": (51.361, 7.474, "NW"),
    "potsdam": (52.391, 13.065, "BB"), "saarbrücken": (49.240, 6.997, "SL"),
    "ludwigshafen": (49.478, 8.445, "RP"), "oldenburg": (53.143, 8.214, "NI"),
    "osnabrück": (52.279, 8.047, "NI"), "leverkusen": (51.030, 6.984, "NW"),
    "heidelberg": (49.399, 8.672, "BW"), "darmstadt": (49.873, 8.651, "HE"),
    "regensburg": (49.013, 12.102, "BY"), "würzburg": (49.792, 9.953, "BY"),
    "ingolstadt": (48.766, 11.425, "BY"), "ulm": (48.399, 9.994, "BW"),
    "göttingen": (51.534, 9.935, "NI"), "wolfsburg": (52.423, 10.787, "NI"),
    "jena": (50.927, 11.589, "TH"), "gera": (50.877, 12.083, "TH"),
    "weimar": (50.980, 11.329, "TH"), "cottbus": (51.757, 14.329, "BB"),
    "zwickau": (50.719, 12.492, "SN"), "görlitz": (51.153, 14.988, "SN"),
    "bautzen": (51.181, 14.424, "SN"), "plauen": (50.497, 12.138, "SN"),
    "dessau-roßlau": (51.836, 12.230, "ST"), "schwerin": (53.629, 11.401, "MV"),
    "greifswald": (54.093, 13.381, "MV"), "stralsund": (54.309, 13.081, "MV"),
    "neubrandenburg": (53.557, 13.261, "MV"), "flensburg": (54.783, 9.437, "SH"),
    "trier": (49.750, 6.637, "RP"), "koblenz": (50.360, 7.589, "RP"),
    "konstanz": (47.660, 9.175, "BW"), "tübingen": (48.520, 9.055, "BW"),
    "bremerhaven": (53.540, 8.581, "HB"), "hildesheim": (52.150, 9.951, "NI"),
    "paderborn": (51.719, 8.754, "NW"), "siegen": (50.875, 8.024, "NW"),
    "fulda": (50.552, 9.675, "HE"), "gießen": (50.584, 8.678, "HE"),
    "bamberg": (49.892, 10.887, "BY"), "bayreuth": (49.945, 11.578, "BY"),
    "passau": (48.575, 13.464, "BY"), "erlangen": (49.590, 11.005, "BY"),
    "pirna": (50.959, 13.937, "SN"), "freital": (51.013, 13.649, "SN"),
    "meißen": (51.164, 13.474, "SN"), "eisenach": (50.975, 10.320, "TH"),
    "suhl": (50.610, 10.693, "TH"), "nordhausen": (51.503, 10.795, "TH"),
    "brandenburg an der havel": (52.412, 12.532, "BB"),
    "frankfurt (oder)": (52.347, 14.550, "BB"),
    "wittenberg": (51.866, 12.648, "ST"), "stendal": (52.606, 11.858, "ST"),
}


def lookup_city(name: str):
    """Gibt (lat, lon, bundesland) oder None zurueck."""
    return CITIES.get((name or "").strip().lower())


BUNDESLAENDER = {
    "Baden-Württemberg": "BW", "Bayern": "BY", "Berlin": "BE", "Brandenburg": "BB",
    "Bremen": "HB", "Hamburg": "HH", "Hessen": "HE", "Mecklenburg-Vorpommern": "MV",
    "Niedersachsen": "NI", "Nordrhein-Westfalen": "NW", "Rheinland-Pfalz": "RP",
    "Saarland": "SL", "Sachsen": "SN", "Sachsen-Anhalt": "ST",
    "Schleswig-Holstein": "SH", "Thüringen": "TH",
}
