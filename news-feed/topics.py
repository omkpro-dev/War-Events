"""Is a headline geopolitical? Shared by the Wire ticker (fetch_rss_feeds.py) and the Feed
(news-feed/fetch_latest_reports.py) so both drop local crime, courts, accidents, sport and
celebrity stories.

A headline is kept when it mentions war / security / diplomacy terms (GEO) and is not a
domestic story (LOCAL) -- unless it also has a strong international signal (STRONG), e.g.
"Russia charges Swedish man with sabotage" stays, "Man charged after house fire" goes.
Standard library only.
"""
import re

# Plurals and -ed/-ing forms count too ("drones", "attacks", "sanctioned").
GEO = re.compile(
    r"\b(war|military|army|troop|missile|drone|strike|attack|sanction|diplomat|minister|president|"
    r"summit|treaty|talk|border|election|coup|protest|ceasefire|truce|nato|security|defen[cs]e|navy|naval|nuclear|"
    r"tariff|alliance|rebel|conflict|envoy|kill|force|invasion|invade|hostage|airstrike|shelling|bomb|"
    r"refiner(?:y|ies)|airspace|incursion|militant|insurgent|kremlin|pentagon|hamas|hezbollah|houthi|gaza|"
    r"sovereignty|annex|occupation|blockade|embargo|frigate|warship|fighter jet|interceptor|weapon|arms|"
    r"spy|espionage|sabotage|un security council|united nations|genocide|refugee|famine|junta|regime|oil|gas pipeline)"
    r"(?:s|es|ed|ing|ic)?\b", re.I)

# Domestic / non-geopolitical: crime, courts, accidents, weather, sport, entertainment.
LOCAL = re.compile(
    r"\b(charged|sentenced|jailed|convicted|acquitted|pleads?|guilty|trial|court|murder(?:ed|er)?|manslaughter|"
    r"stabb(?:ed|ing)|shooting|shooter|gunman|assault(?:ed)?|robbery|burglary|arson|criminal damage|house fire|"
    r"blaze|fire at|car crash|road crash|collision|drown(?:ed|ing)?|missing (?:man|woman|teen|girl|boy|child)|"
    r"police (?:say|said|hunt|seek|appeal)|inquest|coroner|execution|death row|"
    r"football|soccer|cricket|tennis|golf|olympic|world cup|premier league|nba|nfl|match|"
    r"celebrity|actor|actress|singer|album|film|movie|festival|royal baby|wedding|"
    r"weather|heatwave|storm|flood(?:s|ing)?|earthquake|recipe|lottery|school|playground|parents|teachers|nurses|junior doctors|strike action)\b", re.I)

# International signals that keep a story even if it trips LOCAL (spy trials, war-crimes courts...).
STRONG = re.compile(
    r"\b(spy|espionage|sabotage|treason|war crime|icc|international court|icj|terror(?:ism|ist)?|"
    r"russia|ukraine|china|taiwan|iran|israel|gaza|north korea|nato|kremlin|pentagon|hamas|hezbollah|houthi|"
    r"sanction|missile|drone|military|troops|army|navy)", re.I)


def is_geopolitical(title, trusted=False):
    """trusted=True for defence/security-only outlets: only the LOCAL check applies."""
    t = title or ""
    if LOCAL.search(t) and not STRONG.search(t):
        return False
    return trusted or bool(GEO.search(t))


# ---- Science and Tech sections: topic filter chips -------------------------------------------------------
# Fixed lists (the app shows exactly these). guess_topic is the keyword fallback used when Claude gives no topic.
SCIENCE_TOPICS = ["Space", "Health", "Climate", "Physics", "Biology", "Earth", "Other"]
TECH_TOPICS = ["AI", "Chips", "Phones", "Security", "Space", "Companies", "Other"]

# Ordered: the first topic with a hit wins, so the more specific topics come first.
_KEYWORDS = {
    "science": [
        ("Space", ["nasa", "esa", "spacex", "artemis", "moon", "lunar", "mars rover", "mars mission", "mars lander", "mars sample", "red planet", "asteroid", "comet", "planet",
                   "exoplanet", "galaxy", "telescope", "webb", "hubble", "astronaut", "rocket", "orbit",
                   "black hole", "solar system", "cosmic", "cosmos", "astronomer", "supernova", "satellite"]),
        ("Health", ["vaccine", "cancer", "disease", "virus", "malaria", "patient", "clinical trial", "drug",
                    "therapy", "medicine", "medical", "health", "hospital", "alzheimer", "dementia", "diabetes",
                    "obesity", "antibiotic", "pandemic", "surgery", "gene therapy", "mental health", "brain"]),
        ("Climate", ["climate", "global warming", "warming", "carbon", "emissions", "greenhouse", "glacier",
                     "ice sheet", "sea level", "net zero", "renewable", "fossil fuel", "heat record", "coral"]),
        ("Physics", ["physics", "quantum", "particle", "cern", "collider", "boson", "neutrino", "laser", "photon",
                     "superconductor", "fusion", "dark matter", "gravitational", "relativity", "atom", "atomic",
                     "electron", "magnet", "magnetic"]),
        ("Biology", ["biology", "species", "dna", "rna", "genome", "genetic", "gene", "evolution", "fossil",
                     "dinosaur", "cell", "protein", "bacteria", "microbe", "animal", "plant", "extinct",
                     "extinction", "wildlife", "crispr", "fungus"]),
        ("Earth", ["earthquake", "volcano", "volcanic", "ocean", "geology", "geologist", "tectonic", "tsunami",
                   "rock", "mineral", "erosion", "ecosystem", "forest", "river", "desert", "atmosphere",
                   "ice age", "permafrost"]),
    ],
    "tech": [
        ("Security", ["ransomware", "hack", "hacker", "hackers", "hacked", "breach", "cyberattack", "cyber",
                      "malware", "vulnerability", "zero-day", "phishing", "spyware", "exploit", "encryption",
                      "data leak", "cybersecurity", "ddos"]),
        ("AI", ["ai", "a.i", "artificial intelligence", "openai", "chatgpt", "gpt", "anthropic", "claude", "gemini",
                "llm", "chatbot", "machine learning", "deepmind", "copilot", "generative", "neural network",
                "deepfake", "language model", "ai model", "robot", "robotics"]),
        ("Chips", ["chip", "chips", "semiconductor", "tsmc", "nvidia", "intel", "amd", "gpu", "cpu", "foundry",
                   "wafer", "qualcomm", "arm holdings", "processor", "silicon", "micron", "asml"]),
        ("Phones", ["iphone", "android", "smartphone", "phone", "pixel", "galaxy", "samsung", "ios", "ipad",
                    "wearable", "smartwatch", "apple watch", "foldable", "handset", "5g"]),
        ("Space", ["spacex", "starlink", "starship", "nasa", "rocket", "satellite", "orbit", "blue origin",
                   "moon", "lunar", "mars rover", "mars mission", "red planet", "astronaut", "launch pad", "space station"]),
        ("Companies", ["acquisition", "acquire", "acquires", "merger", "ipo", "earnings", "layoffs", "antitrust",
                       "ceo", "startup", "funding", "valuation", "lawsuit", "regulator",
                       "revenue", "microsoft", "google", "apple", "amazon", "meta", "tesla"]),
    ],
}


def _compile(words):
    # whole words (and simple plurals / -ed / -ing), never fragments inside other words
    return re.compile(r"\b(?:" + "|".join(re.escape(w) for w in words) + r")(?:s|es|ed|ing)?\b", re.I)


_PATTERNS = {sec: [(name, _compile(ws)) for name, ws in groups] for sec, groups in _KEYWORDS.items()}


def guess_topic(section, title, desc=""):
    """Keyword fallback: one of the section's topics ('science' or 'tech'), 'Other' when nothing matches."""
    text = f"{title or ''} {desc or ''}"
    for name, pat in _PATTERNS.get((section or "").lower(), []):
        if pat.search(text):
            return name
    return "Other"
