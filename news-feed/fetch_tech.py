#!/usr/bin/env python3
"""War Events: automatic Tech feed (a separate copy of fetch_economy.py, without studies; keep them in step).

Pulls technology headlines from the tech desks of established newsrooms, the leading specialist tech outlets,
Google News site searches and GDELT. Keeps stories about AI, chips, phones, cybersecurity, space companies and
the big technology companies; a cheap yes/no check by Claude Haiku confirms each NEW headline (cached; without
ANTHROPIC_API_KEY the keyword filter decides alone). Pins each article to a place where it can, keeps placeless
ones (enrich_stories.py keeps them too: much tech news has no place), merges the same story across outlets,
keeps only stories reported by at least 3 different outlets with one of them top tier (sourcing.passes_tech_rule),
guesses each story's topic chip (topics.guess_topic; enrich_stories.py replaces it with Claude's pick) and writes
tech_developments.json in the same shape as key_developments.json. Only the headline and a link to the source
are published.

Also writes tech_upcoming.json, the "Coming up" card: the hand-kept list of big tech events in
news-feed/tech_events.json (only dates confirmed by the organisers), merged with big-tech earnings dates when a
reliable free keyless source exists (none does yet: see EARNINGS_URL). When a source fails the last good file is
kept as it is.
Standard library only.
"""
import hashlib, html, json, os, re, sys, urllib.parse, urllib.request
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from gazetteer import PLACES, article_place, country_of, institution_place, locate  # noqa: E402
import outlets as ranking  # noqa: E402  (outlet tiers + per-outlet caps; TECH_TIER1 is this section's top tier)
from sourcing import passes_tech_rule  # noqa: E402  (3 different outlets, one of them top tier; sister brands merged)
import topics  # noqa: E402  (TECH_TOPICS and the keyword guess_topic fallback)
import story_merge  # noqa: E402  (Claude's same-story check: joins groups of one story worded differently)
import usage  # noqa: E402  (prints this run's Claude token use and cost to the log)

ROOT = os.path.dirname(HERE)
OUTPUT = os.environ.get("OUTPUT_PATH") or os.path.join(ROOT, "tech_developments.json")
UPCOMING = os.path.join(ROOT, "tech_upcoming.json")        # the "Coming up" card's file
EVENTS = os.path.join(HERE, "tech_events.json")            # hand-kept big tech events (confirmed dates only)
STORE = os.path.join(HERE, "tech_seen.json")
RELEVANCE = os.path.join(HERE, "tech_relevance.json")      # Haiku's cached yes/no per headline key
MERGE = os.path.join(HERE, "tech_merge.json")          # Claude's same-story answers (story_merge.py), kept between runs
REMOVE = os.path.join(HERE, "remove.txt")

# ---- tuning ----
ROLL_HOURS = 12      # a cluster spanning more than this is shown by its newest 12 hours
MAX_AGE_HOURS = 48     # stories older than this drop off the list
STORE_HOURS = 72       # how long fetched articles are remembered
MAX_STORIES = 30       # auto stories written to the feed
NEW_HOURS = 3          # "NEW" pill for stories younger than this
FRESH_HALF_LIFE = 18   # hours: how fast an older story gives up its place to newer ones
MIN_SCORE = 6          # outlet credit (tier 1 = 4, tier 2 = 3, tier 3 = 1.5 each), +2 if a top-tier outlet, +topic strength (max 4); the outlet rule (sourcing.passes_tech_rule) is applied as well
USE_COVERS = os.environ.get("USE_COVERS", "0") == "1"   # outlets' photos are off: only our own art is shown
ANTHROPIC_KEY = os.environ.get("ANTHROPIC_API_KEY", "").strip()
MODEL = os.environ.get("CLAUDE_MODEL", "claude-haiku-5-5")
UA = "WarEventsNewsBot/1.0 (+https://www.warevents.com)"

# Google News search limited to one site, tech terms, last 24 hours. Titles end in " - Reuters" etc.
# (trimmed when read); links go via news.google.com.
TECH_TERMS = ('AI OR "artificial intelligence" OR chip OR semiconductor OR smartphone OR iPhone OR cyberattack '
              'OR hackers OR Nvidia OR OpenAI OR Apple OR Google OR Microsoft OR SpaceX')
GN = ("https://news.google.com/rss/search?q=site:{}+(" + urllib.parse.quote_plus(TECH_TERMS)
      + ")+when:1d&hl=en-US&gl=US&ceid=US:en")
# Feed URLs written from the outlets' published feed lists; check them in the offline replay before relying on
# a new one (Economy's list was tuned that way).
RSS_FEEDS = [
    # the top tier (outlets.TECH_TIER1): international newsrooms' tech desks ...
    ("BBC News", "https://feeds.bbci.co.uk/news/technology/rss.xml"),
    ("The Guardian", "https://www.theguardian.com/uk/technology/rss"),
    ("The New York Times", "https://rss.nytimes.com/services/xml/rss/nyt/Technology.xml"),
    ("Bloomberg", "https://feeds.bloomberg.com/technology/news.rss"),
    ("Financial Times", "https://www.ft.com/technology?format=rss"),
    ("The Wall Street Journal", "https://feeds.content.dowjones.io/public/rss/RSSWSJD"),
    ("CNBC", "https://www.cnbc.com/id/19854910/device/rss/rss.html"),     # technology
    # ... and the leading specialist tech newsrooms
    ("The Verge", "https://www.theverge.com/rss/index.xml"),
    ("Wired", "https://www.wired.com/feed/rss"),
    ("Ars Technica", "https://feeds.arstechnica.com/arstechnica/index"),
    ("TechCrunch", "https://techcrunch.com/feed/"),
    # other established newsrooms' tech pages
    ("The Washington Post", "https://feeds.washingtonpost.com/rss/business/technology"),
    ("NPR", "https://feeds.npr.org/1019/rss.xml"),
    ("SCMP", "https://www.scmp.com/rss/36/feed"),
    ("MIT Technology Review", "https://www.technologyreview.com/feed/"),
    ("Rest of World", "https://restofworld.org/feed/latest"),
    # specialist outlets (not top tier: they count towards the 3 outlets, a top-tier one is still needed)
    ("Engadget", "https://www.engadget.com/rss.xml"),
    ("9to5Mac", "https://9to5mac.com/feed/"),
    ("9to5Google", "https://9to5google.com/feed/"),
    ("ZDNET", "https://www.zdnet.com/news/rss.xml"),
    ("CNET", "https://www.cnet.com/rss/news/"),
    ("The Register", "https://www.theregister.com/headlines.atom"),
    ("Tom's Hardware", "https://www.tomshardware.com/feeds/all"),
    ("BleepingComputer", "https://www.bleepingcomputer.com/feed/"),     # security
    ("The Record", "https://therecord.media/feed"),                     # security
    ("SpaceNews", "https://spacenews.com/feed/"),                       # space companies
    ("DigiTimes Asia", "https://www.digitimes.com/rss/daily.xml"),      # Taiwan's chip and electronics trade paper
    # Reuters and AP have no public RSS; Nikkei Asia's own feed carries no dates. All three via Google News.
    ("Reuters", GN.format("reuters.com")),
    ("AP", GN.format("apnews.com")),
    ("Nikkei Asia", GN.format("asia.nikkei.com")),
    # the other top-tier newsrooms, searched the same way (catches tech stories outside their tech feeds)
    ("BBC News", GN.format("bbc.com")),
    ("The Guardian", GN.format("theguardian.com")),
    ("Financial Times", GN.format("ft.com")),
    ("Bloomberg", GN.format("bloomberg.com")),
    ("CNBC", GN.format("cnbc.com")),
    # Asia's tech newsrooms in English: Japan, South Korea, Taiwan
    ("Japan Times", GN.format("japantimes.co.jp")),
    ("The Korea Herald", GN.format("koreaherald.com")),
    ("Focus Taiwan", GN.format("focustaiwan.tw")),
    ("Taipei Times", GN.format("taipeitimes.com")),
    # more newsrooms' tech coverage, and the outlets whose own feeds block or rate-limit bots, via Google News
    ("Axios", GN.format("axios.com")),
    ("Business Insider", GN.format("businessinsider.com")),
    ("Fortune", GN.format("fortune.com")),
    ("CNN", GN.format("cnn.com")),
    ("NBC News", GN.format("nbcnews.com")),
    ("CBS News", GN.format("cbsnews.com")),
    ("The Independent", GN.format("independent.co.uk")),
    ("Al Jazeera", GN.format("aljazeera.com")),
    ("Euronews", GN.format("euronews.com")),
    ("Semafor", GN.format("semafor.com")),
    ("Forbes", GN.format("forbes.com")),
    ("MacRumors", GN.format("macrumors.com")),
    ("Android Authority", GN.format("androidauthority.com")),
    ("SiliconANGLE", GN.format("siliconangle.com")),
    ("TechRadar", GN.format("techradar.com")),
    ("The New York Times", GN.format("nytimes.com")),
    ("The Wall Street Journal", GN.format("wsj.com")),
    ("The Washington Post", GN.format("washingtonpost.com")),
    ("The Verge", GN.format("theverge.com")),
    ("Wired", GN.format("wired.com")),
    ("TechCrunch", GN.format("techcrunch.com")),
    ("VentureBeat", GN.format("venturebeat.com")),
    ("Gizmodo", GN.format("gizmodo.com")),
    ("DW", GN.format("dw.com")),
    ("The Telegraph", GN.format("telegraph.co.uk")),
]
GDELT_DOMAINS = ["reuters.com", "apnews.com", "ft.com", "bloomberg.com", "bbc.com", "bbc.co.uk", "theverge.com",
                 "wired.com", "arstechnica.com", "techcrunch.com"]
GDELT_TERMS = ["\"artificial intelligence\"", "semiconductor", "chipmaker", "smartphone", "iPhone", "cyberattack",
               "ransomware", "hackers", "Nvidia", "OpenAI", "SpaceX", "Starlink", "\"big tech\""]

OUTLETS = {
    "reuters.com": "Reuters", "apnews.com": "AP", "bbc.co.uk": "BBC News", "bbc.com": "BBC News",
    "theguardian.com": "The Guardian", "ft.com": "Financial Times", "bloomberg.com": "Bloomberg",
    "wsj.com": "The Wall Street Journal", "nytimes.com": "The New York Times", "cnbc.com": "CNBC",
    "theverge.com": "The Verge", "wired.com": "Wired", "arstechnica.com": "Ars Technica", "techcrunch.com": "TechCrunch",
    "washingtonpost.com": "The Washington Post", "npr.org": "NPR", "scmp.com": "South China Morning Post",
    "technologyreview.com": "MIT Technology Review", "restofworld.org": "Rest of World",
    "engadget.com": "Engadget", "gizmodo.com": "Gizmodo", "9to5mac.com": "9to5Mac", "9to5google.com": "9to5Google",
    "zdnet.com": "ZDNET", "cnet.com": "CNET", "theregister.com": "The Register", "tomshardware.com": "Tom's Hardware",
    "venturebeat.com": "VentureBeat", "bleepingcomputer.com": "BleepingComputer", "therecord.media": "The Record",
    "spacenews.com": "SpaceNews", "digitimes.com": "DigiTimes Asia", "asia.nikkei.com": "Nikkei Asia",
    "japantimes.co.jp": "Japan Times", "koreaherald.com": "The Korea Herald", "focustaiwan.tw": "Focus Taiwan",
    "taipeitimes.com": "Taipei Times", "economist.com": "The Economist", "axios.com": "Axios", "cnn.com": "CNN",
    "aljazeera.com": "Al Jazeera", "dw.com": "DW", "france24.com": "France 24", "news.sky.com": "Sky News",
    "politico.com": "Politico", "politico.eu": "Politico Europe", "fortune.com": "Fortune", "forbes.com": "Forbes",
    "businessinsider.com": "Business Insider", "yna.co.kr": "Yonhap", "channelnewsasia.com": "CNA",
    "euronews.com": "Euronews", "theinformation.com": "The Information", "semafor.com": "Semafor",
    "news.cn": "Xinhua", "xinhuanet.com": "Xinhua", "english.news.cn": "Xinhua", "chinadaily.com.cn": "China Daily",
    "cgtn.com": "CGTN", "globaltimes.cn": "Global Times", "tass.com": "TASS", "rt.com": "RT",
    "nbcnews.com": "NBC News",
    "cbsnews.com": "CBS News",
    "independent.co.uk": "The Independent",
    "macrumors.com": "MacRumors",
    "androidauthority.com": "Android Authority",
    "siliconangle.com": "SiliconANGLE",
    "techradar.com": "TechRadar",
    "telegraph.co.uk": "The Telegraph",
}
# Lead article order within a tier (the outlet named on a story is the one its Source link opens).
PRIORITY = ["Reuters", "AP", "Bloomberg", "Financial Times", "The Wall Street Journal", "The New York Times",
            "BBC News", "The Guardian", "The Verge", "Ars Technica", "Wired", "TechCrunch", "CNBC",
            "The Washington Post", "Nikkei Asia", "NPR", "MIT Technology Review"]

# Keyword topics: the pre-filter (a headline needs one) and part of a story's score. Not the app's topic chips:
# those are topics.TECH_TOPICS, guessed per story by topics.guess_topic.
TOPICS = {
    "ai": ["ai", "a.i", "artificial intelligence", "openai", "chatgpt", "anthropic", "gemini", "llm", "chatbot",
           "machine learning", "deepmind", "copilot", "generative", "deepfake", "language model", "robot",
           "robotics", "humanoid", "agi", "superintelligence", "xai", "grok", "mistral", "deepseek"],
    "chips": ["chip", "chipmaker", "semiconductor", "tsmc", "nvidia", "intel", "amd", "gpu", "cpu", "processor",
              "foundry", "asml", "qualcomm", "arm holdings", "micron", "sk hynix", "memory chip", "data center",
              "data centre", "supercomputer", "export controls", "smic"],
    "phones": ["iphone", "android", "smartphone", "ipad", "pixel phone", "samsung galaxy", "handset", "smartwatch",
               "wearable", "foldable", "apple watch", "vision pro", "headset", "huawei", "xiaomi"],
    "security": ["cyberattack", "cyber attack", "cyber", "hack", "hacker", "hacked", "ransomware", "malware",
                 "data breach", "breach", "vulnerability", "zero-day", "spyware", "phishing", "cybersecurity",
                 "ddos", "encryption", "outage"],
    "space": ["spacex", "starlink", "starship", "blue origin", "kuiper", "satellite", "rocket launch",
              "space station", "rocket lab"],
    "companies": ["apple", "microsoft", "alphabet", "google", "amazon", "meta", "tesla", "netflix", "samsung",
                  "tiktok", "bytedance", "alibaba", "tencent", "baidu", "oracle", "ibm", "salesforce", "uber",
                  "elon musk", "zuckerberg", "big tech", "tech giant", "tech company", "tech firm", "tech companies",
                  "startup", "silicon valley", "antitrust", "app store"],
    "platforms": ["software", "app", "social media", "internet", "online safety", "cloud", "browser",
                  "search engine", "operating system", "windows", "ios", "quantum computer", "quantum computing",
                  "self-driving", "autonomous vehicle", "robotaxi", "broadband", "5g", "tech", "technology",
                  "digital", "platform", "algorithm", "streaming service"],
}
TOPIC_RX = {k: re.compile(r"\b(?:" + "|".join(re.escape(w) for w in v) + r")(?:s|es|ies|y)?\b", re.I)
            for k, v in TOPICS.items()}
# Tech additions to the exclude list: reviews, buying advice, how-tos and puzzle hints, which tech sites publish
# in bulk (product launches themselves stay; the summary step's tech score sorts big ones from small ones).
TECH_EXCLUDE = [
    r"review(?=:)",          # "Pixel 11 review: ..." (a regulator's review of a deal stays)
    r"(?:full|quick|early|long-term) review",
    r"how to",
    r"tips and tricks",
    r"best (?:\w+ ){0,3}(?:phones?|laptops?|tablets?|headphones|earbuds|tvs?|vpns?|apps?|chromebooks?|smartwatch(?:es)?|gifts?)",
    r"(?:phones?|laptops?|tablets?|tvs?) to buy",
    r"prime day",
    r"wordle",
    r"connections hints?",
    r"hints? and answers?",
    r"today's (?:hints?|answers?)",
    r"what to watch",
    r"streaming guide",
    r"horoscopes?",
]
EXCLUDE_RX = re.compile(r"\b(?:" + "|".join(TECH_EXCLUDE + [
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
    r"life under",
    r"life in",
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
    r"years on",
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
    # Economy's "gadget", "video game" and "gaming" are left out here: the business of games and devices is tech news.
    r"dinosaur",
    r"fossil",
    r"archaeolog\w*",
    r"asteroid",
    r"comet",
    r"weather forecast",
    r"heatwave",
    r"flood warning",
    r"hay fever",
    r"covid jab",
    r"flu jab",
    r"vaccine rollout",
    r"dementia",
    r"obesity",
    r"vaping",
    r"smoking ban",
    # Economy's additions, kept here: stock tips and price targets, product deals and reviews, more sport, celebrity, local crime
    r"price targets?",
    r"stocks? to buy",
    r"shares? to buy",
    r"should you buy",
    r"time to buy",
    r"buy (?:the|this) dip",
    r"best stocks?",
    r"top stocks?",
    r"stock picks?",
    r"penny stocks?",
    r"dividend stocks?",
    r"growth stocks?",
    r"retire early",
    r"motley fool",
    r"zacks",
    r"buy rating",
    r"(?:analyst|analysts) (?:upgrades?|downgrades?)",
    r"best deals?",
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
    r"fed up",
    r"shot dead",
    r"mass shooting",
    r"fatal shooting",
    r"homicide",
    r"carjacking",
    r"profile and biography"   # Bloomberg's people pages, which its Google News search returns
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
ID_SALT = "tech:"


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


def is_tech(title, desc):
    """The keyword pre-filter: a tech topic word, and nothing from the exclude list in the headline."""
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
    place = article_place(title, desc, institutions=True)   # may be None: enrich_stories.py places it later or drops it
    place_from = "" if not place else "title" if locate(title) else "inst" if institution_place(title) else "desc"
    cover = a.get("cover") if USE_COVERS else None
    if cover and not cover.startswith("https://"):
        cover = None
    return {"key": url_key(url), "url": url, "title": title, "outlet": a.get("outlet") or outlet_for(url),
            "time": iso(t), "cover": cover, "place": place["label"] if place else "", "placeFrom": place_from, "topics": topics}


TOPIC_DEFINITION = (
    "international technology news: artificial intelligence, chips and semiconductors, phones and other devices "
    "from the leading makers, cybersecurity (attacks, breaches, security flaws), space companies, and big news "
    "about the leading technology companies (launches, deals, fines, lawsuits, failures, rules aimed at them). "
    "Big international news only. NOT: product reviews, buying guides, deals and discounts, how-to guides, rumours "
    "and leaks, opinion, minor app updates, games and gaming deals, stock tips or price targets, science or health "
    "news with no technology angle, sport, celebrity, or politics without a clear technology angle.")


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
    """Ask Claude Haiku (no web search) which NEW headlines are really tech news; cached answers are reused.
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
        log(f"  AI check (tech): {sum(1 for a in new if cache.get(relevance_key(a['title'])))} of {len(new)} new headlines kept")
    elif new:
        log(f"  no ANTHROPIC_API_KEY: keyword filter only for {len(new)} new headlines")
    return [a for a in arts if cache.get(relevance_key(a["title"]), True)]


import sys as _sys
_sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))) if os.path.basename(os.path.dirname(os.path.abspath(__file__))) == "news-feed" else os.path.dirname(os.path.abspath(__file__)), "news-feed"))
from dedupe import dedupe, same_story, tokens as story_tokens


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
    kw = Counter()   # keyword topics (TOPICS), not the app's topic chips
    for a in arts:
        kw.update(a["topics"])
    # Big, established newsrooms count for more; a story only a small outlet carries rarely makes the cut.
    score = round(sum(weight(o) for o in outlets) + min(4, sum(kw.values()))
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
        "topics": [k for k, _ in kw.most_common()],
        # the app's topic chip; enrich_stories.py replaces it with Claude's pick when it has one
        "topic": topics.guess_topic("tech", rep["title"]),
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
    """The story filter: score, the tech outlet rule (3+ different outlets, sister brands merged, one of them in
    outlets.TECH_TIER1) and remove.txt."""
    return [s for s in stories if s["score"] >= MIN_SCORE and passes_tech_rule(s["outlets"])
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


# ---------------- outlet tiers (Tech) ----------------
# outlets.py ranks for War and Economy, where The Verge or TechCrunch are tier 3 (low credit, at most 2 stories
# each). Here the section's own top tier (outlets.TECH_TIER1) counts as tier 1; everyone else keeps their tier.
def tier(outlet):
    return 1 if outlet in ranking.TECH_TIER1 else ranking.tier(outlet)


def weight(outlet):
    return ranking.WEIGHT[tier(outlet)]


def apply_caps(stories):
    """Keep stories in order, dropping any beyond their lead outlet's per-list cap (tier 2: 5, tier 3: 2)."""
    seen, out = {}, []
    for s in stories:
        o = s["outlets"][0] if s.get("outlets") else ""
        c = ranking.CAP[tier(o)]
        if c is not None and seen.get(o, 0) >= c:
            continue
        seen[o] = seen.get(o, 0) + 1
        out.append(s)
    return out


# ---------------- coming up: big tech events and earnings ----------------
MAX_UPCOMING = 8
# The companies whose earnings dates belong on the card.
TECH_COMPANIES = ["Apple", "Microsoft", "Alphabet", "Amazon", "Meta", "Nvidia", "TSMC", "Samsung", "Intel", "AMD",
                  "Tesla", "Netflix"]
# No reliable free keyless earnings calendar exists (December 2026): the free calendars need a key (Finnhub,
# Financial Modeling Prep, Alpha Vantage, EODHD), and Nasdaq's keyless JSON is undocumented, one call per day and
# blocks plain clients (a request without browser headers timed out). So the card shows the events list alone.
# Set a URL here (and teach parse_earnings its shape) when a reliable source turns up.
EARNINGS_URL = ""


def _future_item(e, kind, now):
    """One card item from a dict, or None when it is malformed or its time has passed."""
    if not isinstance(e, dict):
        return None
    name, when = e.get("name"), e.get("time")
    if not isinstance(name, str) or not name.strip() or not isinstance(when, str):
        return None
    t = parse_time(when)
    if t is None:
        return None
    # A multi-day event (CES runs four days) stays until the end of its last day; "time" stays its start, which
    # the app shows. Without a readable end, the start is the cut-off.
    end = parse_time(e.get("end")) if isinstance(e.get("end"), str) else None
    if end is not None and end <= t:
        end = None
    if (end or t) <= now:
        return None
    place, url = e.get("place"), e.get("url")
    item = {"kind": kind, "name": name.strip(), "time": iso(t),
            "place": place.strip() if isinstance(place, str) else "",
            "url": url.strip() if isinstance(url, str) and url.strip().startswith(("https://", "http://")) else ""}
    if end is not None:
        item["end"] = iso(end)
    return item


def load_events_list(items, now):
    """The hand-kept events still ahead, soonest first; malformed entries are skipped."""
    if not isinstance(items, list):
        return []
    out = [i for i in (_future_item(e, "event", now) for e in items) if i]
    return sorted(out, key=lambda i: i["time"])


def load_events(path, now):
    """tech_events.json read and checked; None when the file is missing, unreadable or not a list."""
    try:
        with open(path, encoding="utf-8") as f:
            items = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(items, list):
        return None
    return load_events_list(items, now)


def parse_earnings(data, now):
    """Earnings items from the earnings source's reply; None when the reply is not JSON (an error page, an empty
    body). With no reliable source configured (EARNINGS_URL) there is no shape to read, so a readable reply gives
    no items."""
    try:
        json.loads((data or b"").decode("utf-8"))
    except (ValueError, UnicodeDecodeError, AttributeError):
        return None
    return []


def upcoming(events, earnings, now):
    """Events and earnings merged: future (or still running) only, duplicates once, soonest first, at most MAX_UPCOMING."""
    seen, out = set(), []
    for i in sorted(list(events or []) + list(earnings or []), key=lambda i: i.get("time") or ""):
        t = parse_time(i.get("end")) or parse_time(i.get("time"))   # an event under way stays until it ends
        key = (i.get("kind"), i.get("name"), i.get("time"))
        if t is None or t <= now or key in seen:
            continue
        seen.add(key)
        out.append(i)
    return out[:MAX_UPCOMING]


def write_upcoming(items, path, now):
    """Write {"updated", "items"}. None (a source failed) leaves the file untouched; unchanged items keep the old
    "updated", so a quiet run changes nothing. Returns True when the file was written."""
    if items is None:
        return False
    old = load_json(path, None)
    if isinstance(old, dict) and old.get("items") == items and isinstance(old.get("updated"), str):
        return False
    return write_if_changed(path, {"updated": iso(now), "items": items})


def update_upcoming(now, path=UPCOMING, events_path=EVENTS, fetch=None):
    """Rebuild tech_upcoming.json. Any source failing keeps the last good file as it is."""
    events = load_events(events_path, now)
    if events is None:
        log("  coming up: tech_events.json unreadable; keeping the last file")
        return False
    earnings = []
    if EARNINGS_URL:
        try:
            earnings = parse_earnings((fetch or http_get)(EARNINGS_URL), now)
        except Exception as e:
            log(f"  coming up: earnings FAILED ({str(e)[:60]}); keeping the last file")
            return False
        if earnings is None:
            log("  coming up: earnings reply unreadable; keeping the last file")
            return False
    items = upcoming(events, earnings, now)
    changed = write_upcoming(items, path, now)
    log(f"  coming up: {len(items)} items. File {'updated' if changed else 'unchanged'}.")
    return changed


# ---------------- main ----------------
# Outlets taken off the list: their saved articles are dropped too, so they leave stories at once.
DROPPED_OUTLETS = {"Mint", "Moneycontrol", "The Economic Times", "Business Standard", "The Hindu BusinessLine",
                   "The Hindu", "Dawn", "NDTV", "Hindustan Times", "The Express Tribune", "Business Recorder", "Geo News"}
# No Indian or Pakistani outlets (as in Economy): any .in or .pk site a search turns up is left out as well.
DROPPED_TLDS = (".in", ".pk")


def main():
    now = now_utc()
    try:   # the coming-up card never blocks the news, and the news never blocks it
        update_upcoming(now)
    except Exception as e:
        log(f"  coming up: FAILED ({e})")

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
        groups = story_merge.merge_groups(groups, merges, story_merge.claude_ask(ANTHROPIC_KEY, MODEL, "technology", usage.record, log), log)
    else:   # no key: remembered merges still apply, nothing new is asked
        groups = story_merge.merge_groups(groups, merges, lambda lines: None)
    write_if_changed(MERGE, merges)
    stories = [build_story(g, now) for g in groups]
    carry_ids(stories, load_json(OUTPUT, []))
    stories = keep(stories, rules)
    # Rank by importance AND freshness: a story's score halves every FRESH_HALF_LIFE hours.
    def fresh_rank(s):
        age_h = max(0.0, (now - (parse_time(s["time"]) or now)).total_seconds() / 3600)
        return s["score"] * 0.5 ** (age_h / FRESH_HALF_LIFE)
    stories.sort(key=fresh_rank, reverse=True)
    # Outlets outside the top tiers lead at most a few stories each.
    stories = apply_caps(stories)
    stories = stories[:MAX_STORIES]
    for s in stories:
        del s["_keys"]

    existing = load_json(OUTPUT, [])
    manual = [p for p in existing if isinstance(p, dict) and not p.get("auto")] if isinstance(existing, list) else []
    final = manual + stories
    final.sort(key=lambda p: parse_time(p.get("time")) or now, reverse=True)
    changed = write_if_changed(OUTPUT, final)
    log(f"{added} new articles, {len(recent)} recent, {len(stories)} auto stories, "
        f"{len(manual)} hand-made kept. Feed {'updated' if changed else 'unchanged'}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
