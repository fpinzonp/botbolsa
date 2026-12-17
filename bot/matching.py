"""Comprueba que una noticia hable de verdad de la empresa del símbolo que le asigna el feed.

El feed de noticias a veces etiqueta mal: una noticia de Roche llegó con ROP (Roper
Technologies) y una de Airbus con AIR (AAR Corp). Antes de analizar una noticia se exige
que el titular o el resumen mencionen a la empresa: por su nombre (tomado del activo en
Alpaca), por un nombre conocido (ALIASES) o por el símbolo escrito tal cual (p. ej. "AMD").
"""
import re
import unicodedata

# Lo que Alpaca agrega al nombre después de la empresa ("... Common Stock", "... American
# Depositary Shares each representing ...").
_SHARE_CLASS = re.compile(
    r"\b(common stock|common shares?|ordinary shares?|american depositary|depositary shares?|"
    r"class [a-z]\b|series [a-z]\b|units?\b|warrants?\b|rights?\b|each representing|"
    r"sponsored adr|\badrs?\b|\bads\b|subordinate voting|shares? of beneficial)",
    re.IGNORECASE,
)

# Palabras que no identifican a una empresa por sí solas.
GENERIC = {
    "inc", "incorporated", "corp", "corporation", "co", "company", "companies", "ltd", "limited",
    "plc", "nv", "sa", "ag", "se", "spa", "as", "asa", "ab", "oyj", "bv", "lp", "llc", "lc",
    "de", "cv", "sab", "the", "and", "of", "holdings", "holding", "group", "trust", "fund",
    "technologies", "technology", "systems", "international", "industries", "industrial",
    "pharmaceuticals", "pharmaceutical", "pharma", "therapeutics", "biosciences", "bioscience",
    "sciences", "science", "medical", "health", "healthcare", "energy", "financial", "finance",
    "global", "american", "america", "national", "united", "general", "first", "new",
    "resources", "solutions", "communications", "capital", "partners", "services", "brands",
    "entertainment", "networks", "labs", "laboratories", "bancorp", "bank", "realty", "royalties",
    "enterprises", "enterprise", "products", "investment", "investments", "acquisition",
    "electric", "power", "oil", "gas", "gold", "mining", "minerals", "motors", "devices",
    "software", "data", "digital", "media", "air", "airlines", "aerospace", "defense", "us",
    "usa", "north", "south", "east", "west", "china", "etf", "shares", "trust", "index",
    "advanced", "micro", "materials", "semiconductor", "semiconductors", "worldwide", "dollar",
}

# Siglas que aparecen en mayúsculas en cualquier titular: no sirven como prueba del símbolo.
COMMON_CAPS = {"AI", "IT", "US", "USA", "UK", "EU", "CEO", "CFO", "FDA", "SEC", "IPO", "ETF",
               "EPS", "GDP", "ESG", "NYSE", "API", "EV", "ON", "OR", "AN", "AS", "AT", "BY", "GO"}

# Nombres con los que la prensa llama a empresas cuyo nombre legal no aparece en el titular.
ALIASES = {
    "GOOGL": ["Google", "YouTube", "Waymo"], "GOOG": ["Google", "YouTube", "Waymo"],
    "META": ["Facebook", "Instagram", "WhatsApp"], "LLY": ["Lilly"], "BRK.B": ["Berkshire"],
    "AMZN": ["AWS"], "MSFT": ["Azure", "LinkedIn"], "JNJ": ["J&J"], "PG": ["P&G"],
    "BTCUSD": ["Bitcoin", "BTC"], "ETHUSD": ["Ethereum", "Ether", "ETH"],
}


def _fold(text: str) -> str:
    """Minúsculas y sin tildes ("Oréal" -> "oreal")."""
    text = unicodedata.normalize("NFKD", text)
    return "".join(c for c in text if not unicodedata.combining(c)).lower()


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9&]+", _fold(text))


def company_name(asset: dict | None) -> str:
    """Nombre de la empresa sin la clase de acción: "AAR Corp. Common Stock" -> "AAR Corp."."""
    name = (asset or {}).get("name") or ""
    name = name.split("/")[0] if (asset or {}).get("class") == "crypto" else name
    return _SHARE_CLASS.split(name, maxsplit=1)[0].strip(" ,.-")


def name_keys(name: str) -> list[str]:
    """Palabras del nombre que identifican a la empresa ("Roper Technologies" -> ["roper"])."""
    words = [w for w in _words(name) if w not in GENERIC]
    return [w for w in words if len(w) >= 3 or (w.isalnum() and len(w) >= 2 and w == words[0])]


def mentions_company(symbol: str, asset: dict | None, text: str) -> bool:
    """True si el texto de la noticia nombra a la empresa del símbolo."""
    if not text:
        return False
    # El símbolo escrito tal cual, en mayúsculas ("AMD", "(NYSE: AIR)"). "Air" o "air" no cuenta.
    ticker = symbol.upper()
    if len(ticker) >= 2 and ticker not in COMMON_CAPS and re.search(rf"(?<![A-Za-z0-9]){re.escape(ticker)}(?![A-Za-z0-9])", text):
        return True
    folded = " " + " ".join(_words(text)) + " "
    name = company_name(asset)
    full = " ".join(_words(name))
    if full and f" {full} " in folded:
        return True
    keys = name_keys(name) + [" ".join(_words(a)) for a in ALIASES.get(ticker, [])]
    return any(f" {k} " in folded for k in keys if k)
