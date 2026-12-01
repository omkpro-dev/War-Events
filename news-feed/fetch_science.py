#!/usr/bin/env python3
"""War Events: automatic Science feed (a separate copy of fetch_economy.py; keep the two in step).

Pulls science headlines from the science desks of big newsrooms, the specialist science outlets, Google News site
searches and GDELT. Keeps stories about space, health and medicine, climate, physics, biology and the Earth; a cheap
yes/no check by Claude Haiku confirms each NEW headline (cached; without ANTHROPIC_API_KEY the keyword filter
decides alone). Pins an article to a place where it can, keeps placeless ones (Science has no globe), merges the
same story across outlets, keeps only stories reported by at least 3 different outlets with one from the science top
tier (sourcing.passes_science_rule), adds a keyword topic guess (enrich_stories.py replaces it with Claude's), and
writes science_developments.json in the same shape as economy_developments.json. Research papers from the big
journals come in as "Study". The next rocket launches (Launch Library 2) go to science_upcoming.json.
Only the headline and a link to the source are published. Standard library only.
"""
import hashlib, html, json, os, re, sys, urllib.parse, urllib.request
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from gazetteer import PLACES, article_place, country_of, institution_place, locate, place_for_iso2  # noqa: E402
import outlets as ranking  # noqa: E402  (outlet tiers + per-outlet caps)
from sourcing import passes_science_rule  # noqa: E402  (3 different outlets, one of them science top tier; sister brands merged)
from topics import guess_topic  # noqa: E402  (keyword topic until enrich_stories.py writes Claude's)
from dedupe import same_story, tokens as story_tokens  # noqa: E402
import story_merge  # noqa: E402  (Claude's same-story check: joins groups of one story worded differently)
import usage  # noqa: E402  (prints this run's Claude token use and cost to the log)

ROOT = os.path.dirname(HERE)
OUTPUT = os.environ.get("OUTPUT_PATH") or os.path.join(ROOT, "science_developments.json")
UPCOMING = os.path.join(ROOT, "science_upcoming.json")      # the next rocket launches
STORE = os.path.join(HERE, "science_seen.json")
RELEVANCE = os.path.join(HERE, "science_relevance.json")   # Haiku's cached yes/no per headline key
MERGE = os.path.join(HERE, "science_merge.json")          # Claude's same-story answers (story_merge.py), kept between runs
STUDY_STORE = os.path.join(HERE, "science_studies.json")    # study items seen in the last STUDY_DAYS
STUDY_CHECK = os.path.join(HERE, "science_study_check.json")   # Haiku's cached "is this a study?" per title
REMOVE = os.path.join(HERE, "remove.txt")

# ---- tuning ----
ROLL_HOURS = 12      # a cluster spanning more than this is shown by its newest 12 hours
MAX_AGE_HOURS = 48     # stories older than this drop off the list
STORE_HOURS = 72       # how long fetched articles are remembered
MAX_STORIES = 30       # auto stories written to the feed
NEW_HOURS = 3          # "NEW" pill for stories younger than this
FRESH_HALF_LIFE = 18   # hours: how fast an older story gives up its place to newer ones
MIN_SCORE = 6          # outlet credit (top tier = 4, tier 2 = 3, tier 3 = 1.5 each), +2 if a top-tier outlet, +topic strength (max 4); the outlet rule (sourcing.passes_science_rule) is applied as well
USE_COVERS = os.environ.get("USE_COVERS", "0") == "1"   # outlets' photos are off
ANTHROPIC_KEY = os.environ.get("ANTHROPIC_API_KEY", "").strip()
MODEL = os.environ.get("CLAUDE_MODEL", "claude-haiku-5-5")
UA = "WarEventsNewsBot/1.0 (+https://www.warevents.com)"
LAUNCHES_URL = "https://ll.thespacedevs.com/2.3.0/launches/upcoming/?limit=10&mode=normal"   # free, keyless; one call per run; normal mode carries the page links
MAX_LAUNCHES = 5

# Google News search limited to one site, science terms, last 24 hours. Titles end in " - Reuters" etc.
# (trimmed when read); links go via news.google.com.
SCI_TERMS = ('scientists OR researchers OR study OR NASA OR astronomers OR climate OR vaccine OR species '
             'OR physicists OR telescope OR fossil')
GN = ("https://news.google.com/rss/search?q=site:{}+(" + urllib.parse.quote_plus(SCI_TERMS)
      + ")+when:1d&hl=en-US&gl=US&ceid=US:en")
RSS_FEEDS = [
    # the science top tier (outlets.SCIENCE_TIER1): science desks of big newsrooms and the main science titles
    ("BBC News", "https://feeds.bbci.co.uk/news/science_and_environment/rss.xml"),
    ("The Guardian", "https://www.theguardian.com/science/rss"),
    ("The New York Times", "https://rss.nytimes.com/services/xml/rss/nyt/Science.xml"),
    ("The New York Times", "https://rss.nytimes.com/services/xml/rss/nyt/Space.xml"),
    ("NPR", "https://feeds.npr.org/1007/rss.xml"),
    ("The Economist", "https://www.economist.com/science-and-technology/rss.xml"),
    ("Nature", "https://www.nature.com/nature.rss"),
    ("Science", "https://www.science.org/rss/news_current.xml"),
    ("New Scientist", "https://www.newscientist.com/feed/home/"),
    ("Quanta", "https://www.quantamagazine.org/feed/"),
    ("STAT", "https://www.statnews.com/feed/"),
    # specialist science and space outlets (not top tier: they make up the 3 outlets, they can't carry a story alone)
    ("Ars Technica", "https://feeds.arstechnica.com/arstechnica/science"),
    ("Phys.org", "https://phys.org/rss-feed/"),
    ("ScienceAlert", "https://www.sciencealert.com/feed"),
    ("Space.com", "https://www.space.com/feeds/all"),
    ("Live Science", "https://www.livescience.com/feeds/all"),
    ("Science News", "https://www.sciencenews.org/feed"),
    ("SpaceNews", "https://spacenews.com/feed/"),
    ("Sky News", "https://feeds.skynews.com/feeds/rss/technology.xml"),
    # Reuters and AP have no public RSS: via Google News, as are the top-tier titles whose own feeds are unreliable
    ("Reuters", GN.format("reuters.com")),
    ("AP", GN.format("apnews.com")),
    ("Scientific American", GN.format("scientificamerican.com")),
    ("The Washington Post", GN.format("washingtonpost.com")),
    ("BBC News", GN.format("bbc.com")),
    ("The Guardian", GN.format("theguardian.com")),
    ("Nature", GN.format("nature.com")),
    ("CNN", GN.format("cnn.com")),
    ("National Geographic", GN.format("nationalgeographic.com")),
    ("Smithsonian", GN.format("smithsonianmag.com")),
    ("CBC News", GN.format("cbc.ca")),
    ("ABC News (Australia)", GN.format("abc.net.au")),
    # more newsrooms' science coverage and top-tier titles again via Google News, so one story reaches 3 outlets more often (tuned in a free replay: 1 story a day became 6 before the same-story check)
    ("The Independent", GN.format("independent.co.uk")),
    ("The Telegraph", GN.format("telegraph.co.uk")),
    ("NBC News", GN.format("nbcnews.com")),
    ("CBS News", GN.format("cbsnews.com")),
    ("USA Today", GN.format("usatoday.com")),
    ("Los Angeles Times", GN.format("latimes.com")),
    ("Axios", GN.format("axios.com")),
    ("The Conversation", GN.format("theconversation.com")),
    ("Al Jazeera", GN.format("aljazeera.com")),
    ("France 24", GN.format("france24.com")),
    ("Euronews", GN.format("euronews.com")),
    ("DW", GN.format("dw.com")),
    ("Newsweek", GN.format("newsweek.com")),
    ("Time", GN.format("time.com")),
    ("Popular Science", GN.format("popsci.com")),
    ("Universe Today", GN.format("universetoday.com")),
    ("South China Morning Post", GN.format("scmp.com")),
    ("The Times", GN.format("thetimes.com")),
    ("Sky News", GN.format("news.sky.com")),
    ("New Scientist", GN.format("newscientist.com")),
    ("The New York Times", GN.format("nytimes.com")),
    ("NPR", GN.format("npr.org")),
    ("Science", GN.format("science.org")),
    ("STAT", GN.format("statnews.com")),
    ("Inside Climate News", GN.format("insideclimatenews.org")),
    ("Carbon Brief", GN.format("carbonbrief.org")),
    ("Bloomberg", GN.format("bloomberg.com")),
    ("Financial Times", GN.format("ft.com")),
    ("The Wall Street Journal", GN.format("wsj.com")),
    ("Fox News", GN.format("foxnews.com")),
]
GDELT_DOMAINS = ["reuters.com", "apnews.com", "bbc.com", "bbc.co.uk", "theguardian.com", "nytimes.com",
                 "nature.com", "science.org", "newscientist.com"]
GDELT_TERMS = ["scientists", "researchers", "astronomers", "NASA", "\"climate change\"", "vaccine", "species",
               "telescope", "physicists", "\"clinical trial\"", "fossil", "genome"]

OUTLETS = {
    "nature.com": "Nature", "science.org": "Science", "newscientist.com": "New Scientist",
    "scientificamerican.com": "Scientific American", "quantamagazine.org": "Quanta", "statnews.com": "STAT",
    "reuters.com": "Reuters", "apnews.com": "AP", "bbc.co.uk": "BBC News", "bbc.com": "BBC News",
    "theguardian.com": "The Guardian", "nytimes.com": "The New York Times", "npr.org": "NPR",
    "washingtonpost.com": "The Washington Post", "economist.com": "The Economist",
    "arstechnica.com": "Ars Technica", "phys.org": "Phys.org", "sciencealert.com": "ScienceAlert",
    "space.com": "Space.com", "livescience.com": "Live Science", "sciencenews.org": "Science News",
    "spacenews.com": "SpaceNews", "sciencedaily.com": "ScienceDaily", "dw.com": "DW", "news.sky.com": "Sky News",
    "cnn.com": "CNN", "nationalgeographic.com": "National Geographic", "smithsonianmag.com": "Smithsonian",
    "cbc.ca": "CBC News", "abc.net.au": "ABC News (Australia)", "aljazeera.com": "Al Jazeera",
    "ft.com": "Financial Times", "bloomberg.com": "Bloomberg", "wsj.com": "The Wall Street Journal",
    "theconversation.com": "The Conversation", "independent.co.uk": "The Independent",
    "telegraph.co.uk": "The Telegraph", "france24.com": "France 24", "euronews.com": "Euronews",
    "cell.com": "Cell", "thelancet.com": "The Lancet", "nejm.org": "NEJM", "pnas.org": "PNAS", "arxiv.org": "arXiv",
    "japantimes.co.jp": "Japan Times", "scmp.com": "South China Morning Post", "channelnewsasia.com": "CNA",
    # state media of one government count once (sourcing.STATE_MEDIA)
    "news.cn": "Xinhua", "xinhuanet.com": "Xinhua", "english.news.cn": "Xinhua", "chinadaily.com.cn": "China Daily",
    "cgtn.com": "CGTN", "globaltimes.cn": "Global Times", "tass.com": "TASS",
    "nbcnews.com": "NBC News",
    "cbsnews.com": "CBS News",
    "usatoday.com": "USA Today",
    "latimes.com": "Los Angeles Times",
    "axios.com": "Axios",
    "newsweek.com": "Newsweek",
    "time.com": "Time",
    "popsci.com": "Popular Science",
    "universetoday.com": "Universe Today",
    "thetimes.com": "The Times",
    "insideclimatenews.org": "Inside Climate News",
    "carbonbrief.org": "Carbon Brief",
    "foxnews.com": "Fox News",
}
PRIORITY = ["Nature", "Science", "Reuters", "AP", "New Scientist", "Scientific American", "Quanta", "STAT",
            "The New York Times", "BBC News", "The Guardian", "The Washington Post", "The Economist", "NPR",
            "Ars Technica", "Science News", "SpaceNews", "Space.com", "Live Science", "Phys.org", "ScienceAlert"]


def tier(outlet):
    """Science's own top tier first (Nature, Quanta, STAT ... count as top tier here), else the shared ranking."""
    return 1 if outlet in ranking.SCIENCE_TIER1 else ranking.tier(outlet)


def weight(outlet):
    return ranking.WEIGHT[tier(outlet)]


def apply_caps(stories):
    """outlets.apply_caps with Science's tiers: an outlet below the top tier leads only a few stories."""
    seen, out = {}, []
    for st in stories:
        o = st["outlets"][0] if st.get("outlets") else ""
        c = ranking.CAP[tier(o)]
        if c is not None and seen.get(o, 0) >= c:
            continue
        seen[o] = seen.get(o, 0) + 1
        out.append(st)
    return out


TOPICS = {   # the keyword pre-filter and the score's topic strength (the app's topic list is topics.SCIENCE_TOPICS)
    "research": ["scientist", "scientists", "researcher", "researchers", "study finds", "new study", "peer-reviewed",
                 "journal", "discovery", "discovered", "experiment", "breakthrough", "laboratory", "lab"],
    "space": ["nasa", "esa", "spacex", "artemis", "moon", "lunar", "mars", "asteroid", "comet", "planet", "exoplanet",
              "galaxy", "galaxies", "telescope", "webb", "hubble", "astronaut", "rocket", "orbit", "black hole",
              "solar system", "cosmic", "cosmos", "astronomer", "astronomers", "supernova", "spacecraft", "space station",
              "meteor", "jupiter", "saturn", "venus", "mercury", "the sun", "solar flare", "starship"],
    "health": ["vaccine", "cancer", "disease", "virus", "malaria", "clinical trial", "drug trial", "therapy",
               "medicine", "medical", "alzheimer", "dementia", "diabetes", "obesity", "antibiotic", "antibiotics",
               "pandemic", "gene therapy", "mental health", "brain", "neuroscience", "immune", "infection", "outbreak",
               "mrna", "stem cell", "transplant", "world health organization"],
    "climate": ["climate", "climate change", "global warming", "carbon dioxide", "emissions", "greenhouse", "glacier",
                "ice sheet", "sea level", "sea ice", "heat record", "hottest", "coral", "el nino", "la nina", "ipcc"],
    "physics": ["physics", "physicist", "physicists", "quantum", "particle", "cern", "collider", "boson", "neutrino",
                "photon", "superconductor", "fusion", "dark matter", "dark energy", "gravitational wave", "relativity",
                "atomic", "electron", "mathematician", "mathematicians", "proof"],
    "biology": ["biology", "species", "dna", "genome", "genetic", "gene", "genes", "evolution", "fossil", "fossils",
                "dinosaur", "dinosaurs", "protein", "bacteria", "microbe", "microbes", "extinct", "extinction",
                "wildlife", "crispr", "fungus", "fungi", "ancient", "archaeologist", "archaeologists", "neanderthal",
                "human ancestor", "primate", "whale", "whales", "insect", "insects"],
    "earth": ["earthquake", "volcano", "volcanic", "eruption", "ocean", "oceans", "geology", "geologist", "tectonic",
              "tsunami", "mineral", "ecosystem", "rainforest", "deforestation", "atmosphere", "ice age", "permafrost",
              "antarctic", "antarctica", "arctic", "ozone", "drought"],
}
TOPIC_RX = {k: re.compile(r"\b(?:" + "|".join(re.escape(w) for w in v) + r")(?:s|es|ies|y)?\b", re.I)
            for k, v in TOPICS.items()}
EXCLUDE_RX = re.compile(r"\b(?:" + "|".join([
    r"the couples?",
    r"couples",
    r"families kept",
    r"kept apart",
    r"love stor(?:y|ies)",
    r"in love",
    r"fell in love",
    r"wedding",
    r"weddings",
    r"newlyweds",
    r"meet the",
    r"my life",
    r"my family",
    r"my son",
    r"my daughter",
    r"my husband",
    r"my wife",
    r"i was",
    r"i survived",
    r"we were",
    r"diary",
    r"letters? from",
    r"voices from",
    r"daily life",
    r"what it(?:'|’)s like",
    r"how it feels",
    r"a day in",
    r"portrait of",
    r"the woman who",
    r"the man who",
    r"the boy who",
    r"the girl who",
    r"the family who",
    r"the people who",
    r"the doctor who",
    r"the teacher who",
    r"stories of",
    r"human stories",
    r"heartbreak",
    r"grief",
    r"reunited",
    r"reunion",
    r"the artist",
    r"artists",
    r"poets?",
    r"poetry",
    r"musicians?",
    r"chefs?",
    r"bakery",
    r"football team",
    r"orphans? who",
    r"children who",
    r"five things",
    r"quiz",
    r"anniversary",
    r"remembering",
    r"in memoriam",
    r"tribute",
    r"football",
    r"soccer",
    r"cricket",
    r"tennis",
    r"golf",
    r"rugby",
    r"boxing",
    r"ufc",
    r"formula 1",
    r"f1",
    r"grand prix",
    r"olympics?",
    r"paralympics?",
    r"world cup",
    r"euro 20\d\d",
    r"premier league",
    r"champions league",
    r"la liga",
    r"nba",
    r"nfl",
    r"mlb",
    r"nhl",
    r"wimbledon",
    r"marathon",
    r"transfer window",
    r"manager sacked",
    r"fixtures?",
    r"semi-final",
    r"quarter-final",
    r"final score",
    r"celebrity",
    r"celebrities",
    r"oscars?",
    r"baftas?",
    r"emmys?",
    r"grammys?",
    r"eurovision",
    r"film",
    r"movie",
    r"box office",
    r"album",
    r"singer",
    r"rapper",
    r"tv show",
    r"series finale",
    r"reality tv",
    r"royal baby",
    r"prince harry",
    r"meghan",
    r"influencers?",
    r"tiktok star",
    r"recipe",
    r"cooking",
    r"fashion",
    r"beauty",
    r"wellness",
    r"diet",
    r"fitness",
    r"horoscope",
    r"quiz",
    r"crossword",
    r"puzzle",
    r"travel guide",
    r"holiday deals?",
    r"dating",
    r"wedding",
    r"obituary",
    r"dies aged",
    r"died aged",
    r"in pictures",
    r"photos of the",
    r"photo essay",
    r"week in pictures",
    r"long read",
    r"podcast",
    r"live blog",
    r"as it happened",
    r"junior doctors",
    r"flight delays",
    r"nhs",
    r"hospital waiting",
    r"gp appointments",
    r"exam results",
    r"bin collections?",
    r"potholes",
    r"planning permission",
    r"local elections?",
    r"by-election",
    r"murder",
    r"murdered",
    r"stabbing",
    r"stabbed",
    r"manslaughter",
    r"burglary",
    r"robbery",
    r"court hears",
    r"trial hears",
    r"inquest",
    r"police appeal",
    r"missing person",
    r"missing woman",
    r"missing man",
    r"car crash",
    r"road crash",
    r"house fire",
    r"sexual assault",
    r"abuse scandal",
    r"gadget",
    r"video game",
    r"gaming",
    r"weather forecast",
    r"flood warning",
    r"hay fever",
    r"covid jab",
    r"flu jab",
    r"smoking ban",
    # deals and reviews (space and science sites run many), more sport, celebrity, local crime
    r"best deals?",
    r"(?:telescope|binocular|camera|lego) deals?",
    r"astrology",
    r"star signs?",
    r"deals? of the day",
    r"black friday deals?",
    r"cyber monday",
    r"discount codes?",
    r"promo codes?",
    r"coupons?",
    r"gift guide",
    r"buying guide",
    r"hands-on",
    r"unboxing",
    r"striker",
    r"goalkeeper",
    r"cup final",
    r"super bowl",
    r"playoffs?",
    r"touchdown",
    r"transfer fee",
    r"season tickets?",
    r"kardashians?",
    r"taylor swift",
    r"lottery",
    r"jackpot",
    r"powerball",
    r"shot dead",
    r"mass shooting",
    r"fatal shooting",
    r"homicide",
    r"carjacking",
]) + r")\b", re.I)
SUFFIX_RX = re.compile(r"\s+[-|–—]\s+(Reuters|AP News|AP|Associated Press|BBC News|BBC|Al Jazeera|The Guardian|"
                       r"Financial Times|Bloomberg|DW|France 24|NPR|POLITICO|Politico)\s*$", re.I)
TAG_RX = re.compile(r"<[^>]+>")
STOP = set("the of in on at to for and or as by with from over after amid says say said new is are be will "
           "its it his her their than into out has have who what why how not but more".split())


def log(*a):
    print(*a, flush=True)


def now_utc():
    return datetime.now(timezone.utc)


def iso(d):
    return d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def http_get(url, timeout=25):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def parse_time(s):
    s = (s or "").strip()
    if not s:
        return None
    for fn in (parsedate_to_datetime,
               lambda x: datetime.fromisoformat(x.replace("Z", "+00:00")),
               lambda x: datetime.strptime(x, "%Y%m%dT%H%M%SZ")):
        try:
            d = fn(s)
        except Exception:
            continue
        if d is None:
            continue
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        return d.astimezone(timezone.utc)
    return None


def clean(s):
    s = html.unescape(TAG_RX.sub(" ", s or ""))
    return re.sub(r"\s+", " ", s).strip()


# Story and study ids are salted with the section ("auto-"/"study-" prefixes kept: remove.txt matches "auto-").
ID_SALT = "science:"


def url_key(u):
    p = urllib.parse.urlsplit(u.strip())
    q = [(k, v) for k, v in urllib.parse.parse_qsl(p.query)
         if not k.lower().startswith(("utm_", "at_", "cmp", "ocid", "ref"))]
    host = p.netloc.lower()
    host = host[4:] if host.startswith("www.") else host
    return host + p.path.rstrip("/") + ("?" + urllib.parse.urlencode(q) if q else "")


def outlet_for(url):
    host = urllib.parse.urlsplit(url or "").netloc.lower()
    host = host[4:] if host.startswith("www.") else host
    for dom, name in OUTLETS.items():
        if host == dom or host.endswith("." + dom):
            return name
    return host


# ---------------- sources ----------------
def _local(tag):
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _image(el):
    best = (-1, None)
    for c in el.iter():
        url = c.get("url")
        if _local(c.tag) in ("content", "thumbnail", "enclosure") and url:
            kind = (c.get("medium") or c.get("type") or "image").lower()
            if "image" not in kind:
                continue
            try:
                w = int(c.get("width") or 0)
            except ValueError:
                w = 0
            if w > best[0]:
                best = (w, url)
    return best[1]


def from_rss(name, url):
    import time as _t, random as _r
    _t.sleep(_r.uniform(1.5, 4))   # polite spacing between sites
    body = http_get(url)
    end = max(body.rfind(b"</rss>"), body.rfind(b"</feed>"), body.rfind(b"</rdf:RDF>"))
    root = ET.fromstring(body[:body.index(b">", end) + 1] if end > 0 else body)   # drop anything a CDN tacks on after the feed
    out = []
    for el in root.iter():
        if _local(el.tag) not in ("item", "entry"):
            continue
        a = {"outlet": name}
        for c in el:
            n, t = _local(c.tag), (c.text or "").strip()
            if n == "title":
                a["title"] = t
            elif n == "link":
                href = c.get("href")
                if href:
                    if c.get("rel", "alternate") == "alternate":
                        a.setdefault("url", href)
                elif t:
                    a.setdefault("url", t)
            elif n == "guid" and t.startswith("http"):
                a["guid"] = t
            elif n in ("description", "summary"):
                a.setdefault("desc", t)
            elif n in ("pubDate", "published", "updated", "date") and not a.get("time"):
                a["time"] = parse_time(t)
        if not a.get("url"):
            a["url"] = a.get("guid")
        if "news.google.com" in url and a.get("title"):   # "Headline - Reuters" -> "Headline"
            a["title"] = re.sub(r"\s+-\s+[^-]{2,30}$", "", a["title"])
            a["title"] = re.sub(r"^Farsnews\s*\|\s*", "", a["title"])
        if not a.get("time"):   # undated feeds (Press TV): take the day from links like /2026/10/21/
            m = re.search(r"/(20\d\d)/(\d\d)/(\d\d)/", a.get("url") or "")
            if m:
                a["time"] = parse_time(f"{m.group(1)}-{m.group(2)}-{m.group(3)}T12:00:00Z")
        a["cover"] = _image(el)
        out.append(a)
    return out


def from_gdelt():
    q = "(" + " OR ".join(GDELT_TERMS) + ") sourcelang:english (" + " OR ".join("domain:" + d for d in GDELT_DOMAINS) + ")"
    url = "https://api.gdeltproject.org/api/v2/doc/doc?" + urllib.parse.urlencode(
        {"query": q, "mode": "artlist", "format": "json", "maxrecords": "200", "timespan": "6h", "sort": "datedesc"})
    data = json.loads(http_get(url).decode("utf-8", "replace") or "{}")
    return [{"title": x.get("title"), "url": x.get("url"), "time": parse_time(x.get("seendate")),
             "cover": x.get("socialimage") or None, "outlet": outlet_for(x.get("url"))}
            for x in data.get("articles", [])]


# ---------------- filtering / grouping ----------------
def topic_hits(title, desc):
    hits = {}
    for name, rx in TOPIC_RX.items():
        n = 2 * len(rx.findall(title)) + len(rx.findall(desc))
        if n:
            hits[name] = n
    return hits


def is_science(title, desc):
    """The keyword pre-filter: a science topic word, and nothing from the exclude list in the headline."""
    return not EXCLUDE_RX.search(title or "") and bool(topic_hits(title or "", desc or ""))


def qualify(a, now):
    title = SUFFIX_RX.sub("", clean(a.get("title")))
    url = (a.get("url") or "").strip()
    if len(title) < 15 or not url.startswith("http") or EXCLUDE_RX.search(title):
        return None
    host = urllib.parse.urlparse(url).hostname or ""
    outlet = a.get("outlet") or outlet_for(url)
    if outlet in DROPPED_OUTLETS or host.endswith(DROPPED_TLDS) or any(d in host for d in ("indiatimes.", "livemint.", "moneycontrol.", "dawn.com", "thehindu", "business-standard.", "tribune.com.pk")):
        return None
    t = a.get("time") or now
    if (t.hour, t.minute, t.second) == (0, 0, 0) and now - t < timedelta(hours=24):
        t = now   # date-only feed time (e.g. Al Jazeera live blogs): use when we first saw it, not midnight
    if t > now + timedelta(minutes=10):
        t = now
    if now - t > timedelta(hours=STORE_HOURS):
        return None
    desc = clean(a.get("desc"))[:600]
    topics = topic_hits(title, desc)
    if not topics:
        return None
    place = article_place(title, desc, institutions=True)   # may be None: Science keeps placeless stories (enrich_stories.py may add a country)
    place_from = "" if not place else "title" if locate(title) else "inst" if institution_place(title) else "desc"
    cover = a.get("cover") if USE_COVERS else None
    if cover and not cover.startswith("https://"):
        cover = None
    return {"key": url_key(url), "url": url, "title": title, "outlet": a.get("outlet") or outlet_for(url),
            "time": iso(t), "cover": cover, "place": place["label"] if place else "", "placeFrom": place_from, "topics": topics}


TOPIC_DEFINITION = (
    "science news: discoveries and peer-reviewed studies, space missions and astronomy, health and medical research "
    "(new treatments, vaccines, clinical trial results, outbreaks), climate and Earth science, physics, chemistry and "
    "mathematics, biology, evolution, fossils and archaeology. "
    "Big international news only. NOT: health, diet or fitness tips, wellness and lifestyle pieces, product reviews, "
    "deals or buying guides, opinion, horoscopes, local or personal stories, weather forecasts, sport, celebrity, or "
    "politics, business and tech news with no science finding.")


def relevance_key(title):
    return re.sub(r"[^a-z0-9]", "", (title or "").lower())[:90]


KEEP_SCHEMA = {"type": "object", "properties": {"keep": {"type": "array", "items": {"type": "integer"}}},
               "required": ["keep"], "additionalProperties": False}


def picked_numbers(txt):
    """The numbers Claude picked: {"keep": [...]} (the structured reply), else a bare JSON array; a reply cut off
    mid-list ("[0, 2, 5") still counts; None when the reply holds no list at all."""
    try:
        got = json.loads(txt or "")
        if isinstance(got, dict) and isinstance(got.get("keep"), list):
            return {n for n in got["keep"] if isinstance(n, int) and not isinstance(n, bool)}
    except ValueError:
        pass
    m = re.search(r"\[([\d,\s]*)(\]|$)", txt or "")
    return {int(n) for n in re.findall(r"\d+", m.group(1))} if m else None


def ai_relevant(arts, cache):
    """Ask Claude Haiku (no web search) which NEW headlines are really science news; cached answers are reused.
    Same pattern as fetch_topic_news.ai_keep. Without ANTHROPIC_API_KEY no request is made at all and the
    keyword filter decides alone."""
    new, seen = [], set()
    for a in arts:
        k = relevance_key(a["title"])
        if k not in cache and k not in seen:
            seen.add(k)
            new.append(a)
    if new and ANTHROPIC_KEY:
        for start in range(0, len(new), 60):
            batch = new[start:start + 60]
            lst = "\n".join(f"{n}. {a['title']} ({a['outlet']})" for n, a in enumerate(batch))
            prompt = (f"A news site has a page only about {TOPIC_DEFINITION}\n\nWhich of these headlines belong on that page?\n{lst}\n\n"
                      "Answer with the numbers of the headlines that belong in \"keep\" (an empty list if none).")
            try:
                body = json.dumps({"model": MODEL, "max_tokens": 1000,
                                   # simple yes/no task: no thinking and low effort keeps it cheap + fast. The JSON schema makes
                                   # the reply exactly {"keep": [numbers]}: without it Haiku explains each headline first and
                                   # runs out of room before the list (seen in the first live runs).
                                   "thinking": {"type": "disabled"},
                                   "output_config": {"effort": "low", "format": {"type": "json_schema", "schema": KEEP_SCHEMA}},
                                   "messages": [{"role": "user", "content": prompt}]}).encode()
                req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=body, headers={
                    "x-api-key": ANTHROPIC_KEY, "anthropic-version": "2023-06-01", "content-type": "application/json"})
                with urllib.request.urlopen(req, timeout=90) as r:
                    out = json.loads(r.read())
                    usage.record(out)
                txt = "".join(b.get("text", "") for b in out.get("content", []) if b.get("type") == "text")
                ok = picked_numbers(txt)
                if ok is None:
                    log(f"  AI check reply unreadable ({out.get('stop_reason')}): {txt[:120]!r}; keyword filter decides for now")
            except Exception as ex:
                log(f"  AI check failed ({str(ex)[:60]}); keyword filter decides for now")
                ok = None
            if ok is None:
                continue
            for n, a in enumerate(batch):
                cache[relevance_key(a["title"])] = n in ok
        log(f"  AI check (science): {sum(1 for a in new if cache.get(relevance_key(a['title'])))} of {len(new)} new headlines kept")
    elif new:
        log(f"  no ANTHROPIC_API_KEY: keyword filter only for {len(new)} new headlines")
    return [a for a in arts if cache.get(relevance_key(a["title"]), True)]


def tokens(t):
    return {w for w in re.findall(r"[a-z0-9']+", t.lower()) if len(w) > 2 and w not in STOP}


def jaccard(a, b):
    return len(a & b) / len(a | b) if a and b else 0.0


def cluster(arts):
    groups = []
    for a in sorted(arts, key=lambda x: x["time"]):
        tk = story_tokens(a["title"])
        best, best_j = None, 0.0
        for g in groups:
            same_place = bool(a["place"]) and country_of(a["place"]) in g["places"]   # same country (both placed), so a sharper pin never splits a story
            if not any(same_story(tk, m, same_place) for m in g["tokens"]):
                continue
            j = max(jaccard(tk, m) for m in g["tokens"]) + (0.2 if same_place else 0)
            if j > best_j:
                best, best_j = g, j
        if best:
            best["arts"].append(a); best["tokens"].append(tk)
            if a["place"]:
                best["places"].add(country_of(a["place"]))
        else:
            groups.append({"arts": [a], "tokens": [tk], "places": {country_of(a["place"])} if a["place"] else set()})
    return groups


def rank(a):
    # best-ranked outlet first: tier, then the PRIORITY order within it
    return (tier(a["outlet"]), PRIORITY.index(a["outlet"]) if a["outlet"] in PRIORITY else len(PRIORITY))


def place_from(a):
    """Where an article's place was found: "title", "inst" (an institution in the headline) or "desc".
    Articles stored before placeFrom existed are judged from their headline."""
    if a.get("placeFrom"):
        return a["placeFrom"]
    t = a.get("title") or ""
    return "title" if locate(t) else "inst" if institution_place(t) else "desc"


def story_place(arts):
    """The story's pin. Countries vote first, a place found in a headline (or a headline institution) counting
    twice as much as one found only in a description, so a country a few descriptions mention in passing can't
    take the pin. Inside the winning country, a city or region wins when 2+ articles agree on it (and it has at
    least half the top label's count) or every article there names it; otherwise the country itself.
    No article placed: an empty pin, which enrich_stories.py fills from the AI's country (or drops the story)."""
    arts = [a for a in arts if a.get("place") in PLACES]
    if not arts:
        return {"label": "", "cat": "", "lat": None, "lon": None}
    countries = Counter()
    for a in arts:
        countries[country_of(PLACES[a["place"]]["label"])] += 2 if place_from(a) in ("title", "inst") else 1
    country = countries.most_common(1)[0][0]
    inside = [a for a in arts if country_of(PLACES[a["place"]]["label"]) == country]
    votes = Counter(PLACES[a["place"]]["label"] for a in inside)
    top_label, top_n = votes.most_common(1)[0]
    sharp = sorted(((n, -i, l) for i, (l, n) in enumerate(votes.items()) if PLACES[l]["spec"] >= 2), reverse=True)
    if sharp:
        n, _, label = sharp[0]
        if (n >= 2 and n * 2 >= top_n) or n == len(inside):
            return PLACES[label]
    return PLACES[country] if country in PLACES else PLACES[top_label]


def build_story(g, now):
    arts = g["arts"]
    first = min(arts, key=lambda a: a["time"])
    newest = max(arts, key=lambda a: a["time"])
    # A story still developing a day later (new reports keep joining the cluster) is ranked and
    # shown by its latest reporting, not frozen at the first article, or it sinks off the page.
    rolled = (parse_time(newest["time"]) - parse_time(first["time"])) > timedelta(hours=ROLL_HOURS)
    pool = [a for a in arts if parse_time(newest["time"]) - parse_time(a["time"]) <= timedelta(hours=ROLL_HOURS)] if rolled else arts
    # The lead article (headline, Source link, "Read original") must be about the story's main event. Articles
    # that match few others in the group were only pulled in loosely (a related angle, a reaction), so the lead
    # comes from the ones most alike, and a written article beats a video page.
    toks = [story_tokens(a["title"]) for a in pool]
    alike = [sum(1 for j in range(len(pool)) if j != i and same_story(toks[i], toks[j], bool(pool[i]["place"] and pool[j]["place"]) and country_of(pool[i]["place"]) == country_of(pool[j]["place"])))
             for i in range(len(pool))]
    best = max(alike) if alike else 0
    core = [a for a, n in zip(pool, alike) if n >= best * 0.5] if best else pool
    written = [a for a in core if "/video/" not in (a.get("url") or "")] or core
    rep = min(written, key=lambda a: (rank(a), a["time"]))
    if rolled:
        first = min(pool, key=lambda a: a["time"])
    outlets = []
    # the outlet named on the story is always the one its Source link opens, so rep goes first
    for a in [rep] + sorted(arts, key=rank):
        if a["outlet"] not in outlets:
            outlets.append(a["outlet"])
    topics = Counter()
    for a in arts:
        topics.update(a["topics"])
    # Big, established newsrooms count for more; a story only a small outlet carries rarely makes the cut.
    score = round(sum(weight(o) for o in outlets) + min(4, sum(topics.values()))
                  + (2 if any(tier(o) == 1 for o in outlets) else 0), 1)
    place = story_place(arts)
    t = parse_time(first["time"])
    body = "<b>Reported by:</b> " + html.escape(rep["outlet"])
    others = [o for o in outlets if o != rep["outlet"]]
    if others:
        body += ". Also covered by " + html.escape(", ".join(others[:4])) + "."
    s = {
        # salted with the section, so an article Economy (or the other section) also clusters gets its own id here
        "id": "auto-" + hashlib.sha1((ID_SALT + first["key"]).encode()).hexdigest()[:12],
        "auto": True,
        "headline": html.escape(rep["title"], quote=False),
        "body": body,
        "place": place["label"], "cat": place["cat"],
        "lat": place["lat"], "lon": place["lon"],
        "time": iso(t),
        "isNew": now - t < timedelta(hours=NEW_HOURS),
        "sourceUrl": rep["url"], "sourceLabel": "Source",
        # pages enrich_stories.py can read the article from (Google News links for Reuters/AP can't be read)
        "textUrls": [a["url"] for a in [rep] + sorted(arts, key=rank) if a.get("url") and "news.google.com" not in a["url"]][:3],
        "outlets": outlets,
        # every article in the cluster (outlet, time, headline), oldest first: feeds the Coverage & Bias tab
        "coverage": [dict({"o": a["outlet"], "t": a["time"], "h": a["title"]}, **({"u": a["url"]} if a.get("url") and "news.google.com" not in a["url"] else {})) for a in sorted(arts, key=lambda x: x["time"])][:24],
        "topics": [k for k, _ in topics.most_common()],
        # keyword guess so the feed has topics before enrich_stories.py runs (it writes Claude's pick over this)
        "topic": guess_topic("science", rep["title"], rep.get("desc") or ""),
        "score": score,
        "_keys": [a["key"] for a in arts],
    }
    cover = rep.get("cover") or next((a["cover"] for a in arts if a.get("cover")), None)
    if cover:
        s["cover"] = cover
    return s


def carry_ids(stories, previous):
    """Keep each story's id from one run to the next. A story is named after its first article, and as a long
    story rolls on (or its first articles age out) that article changes, so the id would too: the app then
    re-alerts the same story, links to it stop working, and the summaries cache keyed by id is redone. A new
    story that shares articles (outlet and headline) with a story in the previous feed keeps that story's id."""
    owners = {}
    for p in previous if isinstance(previous, list) else []:
        if isinstance(p, dict) and p.get("auto") and p.get("id"):
            for c in p.get("coverage") or []:
                owners.setdefault((c.get("o"), c.get("h")), p["id"])
    taken = set()
    # Strongest first, so when two new stories both share articles with one old story, the bigger keeps its id.
    for s in sorted(stories, key=lambda s: s["score"], reverse=True):
        votes = Counter(owners[k] for k in ((c.get("o"), c.get("h")) for c in s["coverage"]) if k in owners)
        for pid, n in votes.most_common():
            # at least half of this story's articles must come from the old one, or it is a different story that
            # only shares an article or two, and taking the id would also take the old story's summary
            if pid not in taken and n * 2 >= len(s["coverage"]):
                s["id"] = pid
                break
        if s["id"] in taken:   # its own id was already handed to another story: never two stories with one id
            base, k = s["id"], 2
            while f"{base}-{k}" in taken:
                k += 1
            s["id"] = f"{base}-{k}"
        taken.add(s["id"])


def load_remove():
    rules = {"keys": set(), "ids": set(), "phrases": []}
    try:
        with open(REMOVE, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if line.startswith("http"):
                    rules["keys"].add(url_key(line))
                elif line.startswith("auto-"):
                    rules["ids"].add(line)
                else:
                    rules["phrases"].append(line.lower())
    except FileNotFoundError:
        pass
    return rules


def removed(s, rules):
    if s["id"] in rules["ids"] or rules["keys"] & set(s.get("_keys") or []):
        return True
    head = html.unescape(s["headline"]).lower()
    return any(p in head for p in rules["phrases"])


def keep(stories, rules):
    """The story filter: score, the strict outlet rule (3+ different outlets, sister brands merged) and remove.txt."""
    return [s for s in stories if s["score"] >= MIN_SCORE and passes_science_rule(s["outlets"])
            and not (rules and removed(s, rules))]


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return default


def write_if_changed(path, data):
    text = json.dumps(data, ensure_ascii=False, indent=1) + "\n"
    try:
        with open(path, encoding="utf-8") as f:
            if f.read() == text:
                return False
    except FileNotFoundError:
        pass
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return True


# ---------------- main ----------------
# Outlets taken off the list: their saved articles are dropped too, so they leave stories at once.
DROPPED_OUTLETS = {"Mint", "Moneycontrol", "The Economic Times", "Business Standard", "The Hindu BusinessLine",
                   "The Hindu", "Dawn", "NDTV", "Hindustan Times", "The Express Tribune", "Business Recorder", "Geo News",
                   "Times of India", "India Today", "Down To Earth"}
# No Indian or Pakistani outlets (as in Economy): any .in or .pk site a search turns up is left out as well.
DROPPED_TLDS = (".in", ".pk")


# ---------------- studies ----------------
# Research papers straight from the big journals (and arXiv preprints), shown in Science marked "Study". Each is one
# publication, so studies skip the 3-outlet rule; instead an AI check keeps only real research papers with findings,
# and the summary step's 0-10 science score (enrich_stories.py) still applies.
STUDY_DAYS = 7          # a study stays this long
MAX_STUDIES = 15        # study candidates passed on (peer-reviewed journals first); the summary step shows the newest 5 that pass its score
STUDY_GN = ("https://news.google.com/rss/search?q=site:{}+(study+OR+research+OR+paper+OR+findings+OR+trial"
            "+OR+discovery)+when:7d&hl=en-US&gl=US&ceid=US:en")
STUDY_SOURCES = [   # (name, feed, home country); Google News site searches: free, dated, one pattern for all
    ("Nature", STUDY_GN.format("nature.com"), "GB"),
    ("Science", STUDY_GN.format("science.org"), "US"),
    ("Cell", STUDY_GN.format("cell.com"), "US"),
    ("The Lancet", STUDY_GN.format("thelancet.com"), "GB"),
    ("NEJM", STUDY_GN.format("nejm.org"), "US"),
    ("PNAS", STUDY_GN.format("pnas.org"), "US"),
    ("arXiv", STUDY_GN.format("arxiv.org"), "US"),
]
STUDY_HOME = {n: h for n, _, h in STUDY_SOURCES}
# Picked first: the peer-reviewed journals. arXiv preprints are not yet reviewed, so they only fill remaining places.
MAJOR_JOURNALS = {"Nature", "Science", "Cell", "The Lancet", "NEJM", "PNAS"}
STUDY_DEFINITION = (
    "a research paper (peer-reviewed, or a preprint) reporting new findings: a discovery, an experiment, an "
    "observation, a clinical trial result or a new analysis, in any field of science, medicine or mathematics. "
    "NOT: news articles, editorials, comments or opinion, correspondence, corrections or retraction notices, book "
    "reviews, career pieces, job adverts, podcasts, conference or event announcements, or tables of contents.")


def qualify_study(a, now):
    title = SUFFIX_RX.sub("", clean(a.get("title")))
    url = (a.get("url") or "").strip()
    if len(title) < 15 or not url.startswith("http") or EXCLUDE_RX.search(title):
        return None
    t = a.get("time") or now   # an undated item: when first seen
    if t > now + timedelta(minutes=10):
        t = now
    if now - t > timedelta(days=STUDY_DAYS):
        return None
    return {"key": url_key(url), "url": url, "title": title, "outlet": a.get("outlet") or outlet_for(url),
            "time": iso(t), "desc": clean(a.get("desc"))[:600]}


def build_study(q, now):
    # The headline decides the pin; an abstract lists countries in passing, so it is not used.
    place = locate(q["title"]) or place_for_iso2(STUDY_HOME.get(q["outlet"], "US"))
    t = parse_time(q["time"]) or now
    readable = "news.google.com" not in q["url"]
    return {
        "id": "study-" + hashlib.sha1((ID_SALT + q["key"]).encode()).hexdigest()[:12],
        "auto": True, "kind": "study",
        "headline": html.escape(q["title"], quote=False),
        "body": "<b>Reported by:</b> " + html.escape(q["outlet"]) + ".",   # the app credits it as a study
        "place": place["label"], "cat": place["cat"], "lat": place["lat"], "lon": place["lon"],
        "time": iso(t), "isNew": now - t < timedelta(hours=NEW_HOURS),
        "sourceUrl": q["url"], "sourceLabel": "Source",
        "textUrls": [q["url"]] if readable else [],
        "outlets": [q["outlet"]],
        "coverage": [dict({"o": q["outlet"], "t": q["time"], "h": q["title"]}, **({"u": q["url"]} if readable else {}))],
        "topics": ["study"], "score": 0,
        "topic": guess_topic("science", q["title"], q.get("desc") or ""),
    }


def study_source_kept(q):
    """A saved study whose source was taken off the list is dropped."""
    return q.get("outlet") in STUDY_HOME


def pick_studies(studies):
    newest = sorted(studies, key=lambda s: s["time"], reverse=True)
    major = [s for s in newest if s["outlets"][0] in MAJOR_JOURNALS]
    rest = [s for s in newest if s["outlets"][0] not in MAJOR_JOURNALS]
    return sorted((major + rest)[:MAX_STUDIES], key=lambda s: s["time"], reverse=True)


def ai_is_study(items, cache):
    """Haiku yes/no, cached per title: is this a real research paper with findings? Without a key nothing is asked
    and nothing is shown (an unchecked item could be a news piece or an editorial)."""
    new = [q for q in items if relevance_key(q["title"]) not in cache]
    if new and ANTHROPIC_KEY:
        for start in range(0, len(new), 60):
            batch = new[start:start + 60]
            lst = "\n".join(f"{n}. {q['title']} ({q['outlet']})" for n, q in enumerate(batch))
            prompt = (f"A science page lists studies: {STUDY_DEFINITION}\n\nWhich of these items are such studies?\n{lst}\n\n"
                      "Return ONLY a JSON array of the numbers that are, e.g. [0, 3]. Return [] if none.")
            try:
                body = json.dumps({"model": MODEL, "max_tokens": 400,
                                   "thinking": {"type": "disabled"}, "output_config": {"effort": "low"},
                                   "messages": [{"role": "user", "content": prompt}]}).encode()
                req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=body, headers={
                    "x-api-key": ANTHROPIC_KEY, "anthropic-version": "2023-06-01", "content-type": "application/json"})
                with urllib.request.urlopen(req, timeout=90) as r:
                    out = json.loads(r.read())
                    usage.record(out)
                txt = "".join(b.get("text", "") for b in out.get("content", []) if b.get("type") == "text")
                m = re.search(r"\[[\d,\s]*\]", txt)
                ok = set(json.loads(m.group(0))) if m else None
            except Exception as ex:
                log(f"  study check failed ({str(ex)[:60]}); asked again next run")
                ok = None
            if ok is None:
                continue
            for n, q in enumerate(batch):
                cache[relevance_key(q["title"])] = n in ok
        log(f"  study check: {sum(1 for q in new if cache.get(relevance_key(q['title'])))} of {len(new)} new items are studies")
    return [q for q in items if cache.get(relevance_key(q["title"])) is True]


def collect_studies(now):
    store = {q["key"]: q for q in load_json(STUDY_STORE, []) if isinstance(q, dict) and "key" in q and study_source_kept(q)}
    for name, url, _ in STUDY_SOURCES:
        try:
            items = from_rss(name, url)
        except Exception as e:
            log(f"  {name} (studies): FAILED ({e})")
            continue
        for a in items:
            a["outlet"] = name
            q = qualify_study(a, now)
            if q and q["key"] not in store:
                store[q["key"]] = q
    after = now - timedelta(days=STUDY_DAYS)
    kept = sorted((q for q in store.values() if (parse_time(q["time"]) or now) >= after), key=lambda q: q["time"], reverse=True)
    write_if_changed(STUDY_STORE, kept)
    cache = load_json(STUDY_CHECK, {})
    if not isinstance(cache, dict):
        cache = {}
    studies = ai_is_study(kept, cache)
    if len(cache) > 3000:
        cache = dict(list(cache.items())[-2000:])
    write_if_changed(STUDY_CHECK, cache)
    return pick_studies([build_study(q, now) for q in studies])


# ---------------- launches ----------------
def _name(v):
    """A Launch Library field that is an object with a name, or a plain string."""
    if isinstance(v, dict):
        return (v.get("name") or "").strip()
    return v.strip() if isinstance(v, str) else ""


_FINE_PRECISION = {"second", "sec", "minute", "min", "hour", "hr", "day"}   # anything coarser has no real clock time


def _launch(r):
    if not isinstance(r, dict):
        return None
    when = parse_time(r.get("net") or "")
    name = (r.get("name") or "").strip()
    if not when or not name:
        return None
    # Launch Library gives a placeholder hour when only the month/quarter/year is known: never count down to it
    prec = r.get("net_precision")
    if isinstance(prec, dict):
        names = {str(prec.get(k) or "").strip().lower() for k in ("abbrev", "name")} - {""}
        if names and not names & _FINE_PRECISION:
            return None
    elif isinstance(prec, str) and prec.strip().lower() not in _FINE_PRECISION:
        return None
    left, _, right = name.partition(" | ")   # "Falcon 9 Block 5 | Starlink Group 12-7"
    rocket = r.get("rocket") if isinstance(r.get("rocket"), dict) else {}
    pad = r.get("pad") if isinstance(r.get("pad"), dict) else {}
    site = _name(pad.get("location")) or _name(r.get("location")) or _name(r.get("pad"))
    # a page people can read (the agency's or the webcast), from the launch or its mission. The API's own "url" is
    # JSON, so it is never used: no readable page gives "" and the app shows no link.
    mission = r.get("mission") if isinstance(r.get("mission"), dict) else {}
    links = [x.get("url") if isinstance(x, dict) else x for src in (r, mission)
             for k in ("infoURLs", "vidURLs") for x in (src.get(k) or [])]
    url = next((u for u in links if isinstance(u, str) and u.startswith("https://")
                and "thespacedevs.com" not in u), "")
    return {"name": name, "rocket": _name(rocket.get("configuration")) or left.strip(),
            "mission": _name(r.get("mission")) or right.strip() or name, "site": site, "time": iso(when), "url": url}


def parse_launches(data, now):
    """Launch Library 2 upcoming launches -> the next MAX_LAUNCHES still to come, soonest first. None when the body
    is not the API's JSON (an HTML error page, a throttle message), so the caller keeps the last good file."""
    try:
        doc = json.loads((data or b"").decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(doc, dict) or not isinstance(doc.get("results"), list):
        return None
    out = [l for l in (_launch(r) for r in doc["results"]) if l and l["time"] > iso(now)]
    return sorted(out, key=lambda l: l["time"])[:MAX_LAUNCHES]


def write_upcoming(launches, path):
    """Write the upcoming file; None (the API failed) leaves the existing file exactly as it was."""
    if launches is None:
        return False
    return write_if_changed(path, {"updated": iso(now_utc()), "launches": launches})


def update_launches(now):
    """One call to Launch Library 2 per run. Any failure is logged and the last good file kept: never fatal."""
    try:
        launches = parse_launches(http_get(LAUNCHES_URL), now)
        if launches is None:
            log("  launches: not the API's JSON; keeping the last good file")
        else:
            write_upcoming(launches, UPCOMING)
            log(f"  launches: {len(launches)} upcoming")
    except Exception as e:
        log(f"  launches: FAILED ({e}); keeping the last good file")


def main():
    now = now_utc()
    raw, reached = [], 0
    sources = [(n, (lambda n=n, u=u: from_rss(n, u))) for n, u in RSS_FEEDS]
    sources.append(("GDELT", from_gdelt))
    for name, fn in sources:
        try:
            items = fn()
            raw += items
            reached += 1
            log(f"  {name}: {len(items)} items")
        except Exception as e:
            log(f"  {name}: FAILED ({e})")
    if not reached:
        log("No source reachable; leaving files untouched.")
        return 1

    store = {a["key"]: a for a in load_json(STORE, []) if isinstance(a, dict) and "key" in a}
    fresh = {}
    # An outlet read twice (its own feed and a Google News search) gives the same article two links:
    # keep the first (the feeds come first in RSS_FEEDS, so the direct link wins).
    same = {(a.get("outlet"), a.get("title")) for a in store.values()}
    for a in raw:
        q = qualify(a, now)
        if q and q["key"] not in store and (q["outlet"], q["title"]) not in same:
            same.add((q["outlet"], q["title"]))
            fresh[q["key"]] = q
    relevance = load_json(RELEVANCE, {})
    if not isinstance(relevance, dict):
        relevance = {}
    fresh = ai_relevant(list(fresh.values()), relevance)
    if len(relevance) > 4000:   # keep the cache small
        relevance = dict(list(relevance.items())[-3000:])
    write_if_changed(RELEVANCE, relevance)
    added = 0
    for q in fresh:
        store[q["key"]] = q
        added += 1
    keep_after = now - timedelta(hours=STORE_HOURS)
    for a in store.values():   # a place renamed in the gazetteer (accents added) keeps its stored articles
        if a.get("place") in PLACES:
            a["place"] = PLACES[a["place"]]["label"]
    kept = [a for a in store.values() if a.get("outlet") not in DROPPED_OUTLETS
            and (a.get("place") == "" or a.get("place") in PLACES) and (parse_time(a.get("time")) or now) >= keep_after]
    kept.sort(key=lambda a: a["time"], reverse=True)
    write_if_changed(STORE, kept)

    show_after = now - timedelta(hours=MAX_AGE_HOURS)
    recent = [a for a in kept if parse_time(a["time"]) >= show_after]
    rules = load_remove()
    groups = cluster(recent)
    merges = load_json(MERGE, {})
    if not isinstance(merges, dict):
        merges = {}
    if ANTHROPIC_KEY:
        groups = story_merge.merge_groups(groups, merges, story_merge.claude_ask(ANTHROPIC_KEY, MODEL, "science", usage.record, log), log)
    else:   # no key: remembered merges still apply, nothing new is asked
        groups = story_merge.merge_groups(groups, merges, lambda lines: None)
    write_if_changed(MERGE, merges)
    stories = [build_story(g, now) for g in groups]
    carry_ids(stories, load_json(OUTPUT, []))
    stories = keep(stories, rules)
    # Rank by importance AND freshness: a story's score halves every FRESH_HALF_LIFE hours, so a
    # big story from yesterday morning no longer blocks today's news, but still beats a minor new one.
    def fresh_rank(s):
        age_h = max(0.0, (now - (parse_time(s["time"]) or now)).total_seconds() / 3600)
        return s["score"] * 0.5 ** (age_h / FRESH_HALF_LIFE)
    stories.sort(key=fresh_rank, reverse=True)
    # Outlets below the science top tier lead only a few stories each.
    stories = apply_caps(stories)
    stories = stories[:MAX_STORIES]
    for s in stories:
        del s["_keys"]
    try:   # studies never block the news: any failure just leaves them out this run
        studies = collect_studies(now)
        log(f"  studies shown: {len(studies)}")
        stories += studies
    except Exception as e:
        log(f"  studies: FAILED ({e})")

    existing = load_json(OUTPUT, [])
    manual = [p for p in existing if isinstance(p, dict) and not p.get("auto")] if isinstance(existing, list) else []
    final = manual + stories
    final.sort(key=lambda p: parse_time(p.get("time")) or now, reverse=True)
    changed = write_if_changed(OUTPUT, final)
    log(f"{added} new articles, {len(recent)} recent, {len(stories)} auto stories, "
        f"{len(manual)} hand-made kept. Feed {'updated' if changed else 'unchanged'}.")
    update_launches(now)   # the coming-up card; never blocks or fails the news
    return 0


if __name__ == "__main__":
    sys.exit(main())
