"""Claude's same-story check for Science and Tech.

The keyword grouping (dedupe.same_story) needs headlines that share words. Science and tech outlets word one
story very differently ("we left a stadium-size crater" / "NASA's DART reshaped asteroid Dimorphos"), so one
story often sits in several small groups and never reaches 3 outlets. Once per run Claude Haiku reads the
recent headlines and says which groups report the SAME specific event, finding or announcement; those groups
are joined. It only ever joins groups (never splits one), the 3-outlet rule still decides what is shown, and
past answers are cached so a run without Claude keeps the merges already made.

Standard library only. War and Economy don't use this.
"""
import json
import re
import urllib.request

MAX_LINES = 220          # newest groups offered per ask (about 6k tokens in)
MAX_JOIN = 5             # a "story" of more groups than this is a topic, not a story: refused
CACHE_V = 2              # bump to forget every remembered merge (v1 joined unrelated stories: Haiku wrote prose first)
CACHE_PAIRS = 3000       # remembered merges (oldest dropped)

INSTRUCTIONS = (
    "Below are recent {what} news headlines, one per line, each with its outlet. Some lines report the SAME "
    "story in different words. Group the lines that report the same specific event, discovery, study, launch, "
    "announcement or incident. Only group lines you are sure are the same story: the same topic, company or "
    "field is NOT enough (two different AI model launches, two different studies on cancer, or two different "
    "earthquakes are different stories).\n\n{lines}\n\n"
    "Answer in \"groups\": each group is the line numbers of one story with 2 or more lines. Lines with no match "
    "are left out; an empty list if none.")

SCHEMA = {"type": "object", "additionalProperties": False, "required": ["groups"],
          "properties": {"groups": {"type": "array", "items": {"type": "array", "items": {"type": "integer"}}}}}


def parse_groups(txt):
    """[[int, ...], ...] from Claude's reply ({"groups": ...}, or a bare list of lists); None when there is none."""
    try:
        got = json.loads(txt or "")
        if isinstance(got, dict) and isinstance(got.get("groups"), list):
            return [g for g in got["groups"] if isinstance(g, list)]
    except ValueError:
        pass
    m = re.search(r"\[\s*(\[[\d,\s]*\]\s*,?\s*)*\]", txt or "")
    if not m:
        return None
    try:
        out = json.loads(m.group(0).rstrip(",").replace(",]", "]"))
    except ValueError:
        return None
    return [g for g in out if isinstance(g, list)] if isinstance(out, list) else None


def claude_ask(key, model, what, record=None, log=print):
    """An ask(lines) for merge_groups that calls the Messages API; returns None on any failure."""
    def ask(lines):
        prompt = INSTRUCTIONS.format(what=what, lines="\n".join(lines))
        # Thinking on (adaptive, the default) at medium effort: telling one story from a same-topic neighbour needs
        # care, and the schema makes the reply exactly {"groups": [...]}.
        body = json.dumps({"model": model, "max_tokens": 8000,
                           "output_config": {"effort": "medium", "format": {"type": "json_schema", "schema": SCHEMA}},
                           "messages": [{"role": "user", "content": prompt}]}).encode()
        req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=body, headers={
            "x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                out = json.loads(r.read())
            if record:
                record(out)
        except Exception as ex:
            log(f"  same-story check failed ({str(ex)[:60]}); keyword groups stand")
            return None
        txt = "".join(b.get("text", "") for b in out.get("content", []) if b.get("type") == "text")
        got = parse_groups(txt)
        if got is None:
            log(f"  same-story reply unreadable ({out.get('stop_reason')}): {txt[:120]!r}")
        return got
    return ask


def _join(groups):
    """A new group holding all of them (the inputs are left as they were)."""
    return {"arts": [a for x in groups for a in x["arts"]], "tokens": [t for x in groups for t in x["tokens"]],
            "places": set().union(*(x["places"] for x in groups))}


def _apply_pairs(groups, pairs):
    """Join groups linked by a remembered pair of article keys (union-find over the groups)."""
    where = {}
    for i, x in enumerate(groups):
        for a in x["arts"]:
            where[a["key"]] = i
    parent = list(range(len(groups)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for k1, k2 in pairs:
        if k1 in where and k2 in where:
            r1, r2 = find(where[k1]), find(where[k2])
            if r1 != r2:
                parent[r2] = r1
    sets = {}
    for i in range(len(groups)):
        sets.setdefault(find(i), []).append(groups[i])
    return [_join(s) if len(s) > 1 else s[0] for s in sets.values()]


def merge_groups(groups, cache, ask, log=lambda m: None):
    """groups: the keyword groups ({"arts", "tokens", "places"}). cache: a dict kept between runs
    ({"pairs": [[key, key], ...], "asked": [key, ...]}), updated in place. ask(lines) -> [[n, ...], ...] or None."""
    if cache.get("v") != CACHE_V:   # an older version's merges are not trusted
        cache.clear()
    pairs = [p for p in cache.get("pairs", []) if isinstance(p, list) and len(p) == 2]
    asked = set(cache.get("asked", []))
    groups = _apply_pairs(groups, pairs)
    offer = sorted(groups, key=lambda x: max(a["time"] for a in x["arts"]), reverse=True)[:MAX_LINES]
    lead = [min(x["arts"], key=lambda a: a["time"]) for x in offer]
    if offer and any(a["key"] not in asked for x in offer for a in x["arts"]):
        lines = [f"{n}. {a['title']} ({a['outlet']})" for n, a in enumerate(lead)]
        answer = ask(lines)
        if isinstance(answer, list):
            joined = 0
            for grp in answer:
                if not (isinstance(grp, list) and 2 <= len(set(grp)) <= MAX_JOIN
                        and all(isinstance(n, int) and not isinstance(n, bool) and 0 <= n < len(offer) for n in grp)):
                    continue
                ns = sorted(set(grp))
                words = [set().union(*offer[n]["tokens"]) for n in ns]
                if any(not (words[i] & set().union(*(words[:i] + words[i + 1:]))) for i in range(len(ns))):
                    continue   # a headline sharing no word with the others is a different story: the whole group is refused
                for n in ns[1:]:
                    pairs.append([lead[ns[0]]["key"], lead[n]["key"]])
                joined += 1
            for x in offer:
                asked.update(a["key"] for a in x["arts"])
            log(f"  same-story check: {joined} groups joined from {len(offer)} headlines")
            groups = _apply_pairs(groups, pairs)
    cache["v"] = CACHE_V
    cache["pairs"] = pairs[-CACHE_PAIRS:]
    cache["asked"] = list(asked)[-6000:]
    return groups
