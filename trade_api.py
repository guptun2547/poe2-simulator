"""PoE2 trade site access: rate-limited HTTP, live stat catalogue, currency rates, exact links and item conversion.

Facts about the site this module relies on (checked against the live API on 2026-12-31):
- The id of a search is the gzipped query itself, so a link can be decoded and compared with what was searched.
- Without a login a query may cost about 100 complexity points; a seller (account) filter alone exceeds that.
- Searches are limited per IP to 5/10s, 15/60s, 30/5min and 300/6h.
"""

from __future__ import annotations

import base64
import gzip
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from pob_common import CACHE_DIR, USER_AGENT

SITE = "https://www.pathofexile.com"
CATALOG_TTL_S = 24 * 3600
ANON_COMPLEXITY = 100
LOGIN_COMPLEXITY = 200

# Currency Exchange ids -> trade site currency ids
CURRENCY_METADATA = {
    "CurrencyModValues": "divine",
    "CurrencyAddModToRare": "exalted",
    "CurrencyAddModToRare2": "greater-exalted-orb",
    "CurrencyAddModToRare3": "perfect-exalted-orb",
    "CurrencyRerollRare": "chaos",
    "CurrencyRerollRare2": "greater-chaos-orb",
    "CurrencyRerollRare3": "perfect-chaos-orb",
    "CurrencyUpgradeMagicToRare": "regal",
    "CurrencyUpgradeMagicToRare2": "greater-regal-orb",
    "CurrencyUpgradeMagicToRare3": "perfect-regal-orb",
    "CurrencyUpgradeToMagic": "transmute",
    "CurrencyUpgradeToMagic2": "greater-orb-of-transmutation",
    "CurrencyUpgradeToMagic3": "perfect-orb-of-transmutation",
    "CurrencyAddModToMagic": "aug",
    "CurrencyAddModToMagic2": "greater-orb-of-augmentation",
    "CurrencyAddModToMagic3": "perfect-orb-of-augmentation",
    "CurrencyUpgradeToRare": "alch",
    "CurrencyUpgradeRandomly": "chance",
    "CurrencyCorrupt": "vaal",
    "CurrencyRemoveMod": "annul",
    "CurrencyDuplicate": "mirror",
    "CurrencyFractureRare": "fracturing-orb",
    "CurrencyHinekorasLock": "hinekoras-lock",
    "CurrencyAddEquipmentSocket": "artificers",
    "CurrencyGemQuality": "gcp",
}

# Only used when the exchange API is unreachable; everything not listed stays unpriced
FALLBACK_RATES_EX = {"exalted": 1.0, "chaos": 13.7, "divine": 310.0}


class TradeError(RuntimeError):
    """The trade site refused or could not answer a request."""


class QueryTooComplex(TradeError):
    pass


class RateBudgetExceeded(TradeError):
    pass


class UnknownStat(ValueError):
    pass


def clean_ggg_text(text: str) -> str:
    if not text:
        return ""
    return re.sub(r"\[(?:[^|\]]+\|)?([^\]]+)\]", r"\1", str(text))


# --- Links -----------------------------------------------------------------------------------------------------------

def encode_query_id(query: dict[str, Any]) -> str:
    payload = json.dumps(query, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(gzip.compress(payload, mtime=0)).decode("ascii").rstrip("=")


def decode_query_id(query_id: str) -> dict[str, Any] | None:
    try:
        raw = base64.urlsafe_b64decode(query_id + "=" * (-len(query_id) % 4))
        return json.loads(gzip.decompress(raw))
    except (ValueError, OSError, EOFError):
        return None


def search_url(realm: str, league: str, query_id: str) -> str:
    return f"{SITE}/trade2/search/{realm}/{urllib.parse.quote(league)}/{query_id}"


# --- HTTP and rate limits --------------------------------------------------------------------------------------------

DEFAULT_RULES = {
    "search": [(5, 10), (15, 60), (30, 300), (300, 21600)],
    "fetch": [(12, 4), (16, 12), (50, 300), (1000, 21600)],
}


# The site also stops clients that stay inside the limits it reports, with a 10 minute pause. The rule is not published;
# these two caps are below everything that was paused so far: 54+ requests in 5 minutes, or 34 searches in 10 minutes.
OWN_TOTAL = (30, 300)
OWN_SEARCHES = (20, 600)


class RateLimiter:
    """Keeps every window of the site's limits, across runs, so a long scan cannot earn a one hour ban."""

    def __init__(self, state_path: Path | None = None, max_wait_s: float = 660.0):
        self.path = state_path or CACHE_DIR / "trade_rate.json"
        self.max_wait_s = max_wait_s
        self.rules = {k: list(v) for k, v in DEFAULT_RULES.items()}
        self.calls: dict[str, list[float]] = {"search": [], "fetch": []}
        self.blocked_until = 0.0
        try:
            saved = json.loads(self.path.read_text(encoding="utf-8"))
            for kind in self.calls:
                self.calls[kind] = [float(t) for t in saved.get(kind, [])]
            self.blocked_until = float(saved.get("blockedUntil") or 0)
        except (OSError, ValueError, AttributeError):
            pass

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({**self.calls, "blockedUntil": self.blocked_until}), encoding="utf-8")

    def required_wait(self, kind: str, now: float) -> float:
        calls = self.calls[kind]
        wait = max(0.0, self.blocked_until - now)
        for limit, period in self.rules[kind] + ([(OWN_SEARCHES[0] + 1, OWN_SEARCHES[1])] if kind == "search" else []):
            recent = [t for t in calls if now - t < period]
            allowed = max(1, limit - 1)
            if len(recent) >= allowed:
                wait = max(wait, recent[-allowed] + period - now + 0.5)
        limit, period = OWN_TOTAL
        recent = sorted(t for kind_calls in self.calls.values() for t in kind_calls if now - t < period)
        if len(recent) >= limit:
            wait = max(wait, recent[-limit] + period - now + 0.5)
        return wait

    def acquire(self, kind: str) -> None:
        now = time.time()
        wait = self.required_wait(kind, now)
        if wait > self.max_wait_s:
            raise RateBudgetExceeded(
                f"The trade site's {kind} allowance is used up; it frees up in about {wait / 60:.0f} minutes"
            )
        if wait > 5:
            print(f"      [rate limit] waiting {wait:.0f}s", flush=True)
        if wait > 0:
            time.sleep(wait)
        self.calls[kind] = [t for t in self.calls[kind] if time.time() - t < 21600] + [time.time()]
        self._save()

    def block(self, seconds: float) -> None:
        """The site asked to back off; later runs must respect that too, or it extends the ban."""
        self.blocked_until = time.time() + seconds
        self._save()

    def observe(self, kind: str, headers: Any) -> None:
        """Adopt the limits and hit counts the server reports; other programs may share this IP."""
        rules, counts = [], []
        for name in (headers.get("X-Rate-Limit-Rules") or "").split(","):
            limits = headers.get(f"X-Rate-Limit-{name.strip()}") or ""
            states = headers.get(f"X-Rate-Limit-{name.strip()}-State") or ""
            for lim, st in zip(limits.split(","), states.split(",")):
                try:
                    rules.append((int(lim.split(":")[0]), int(lim.split(":")[1])))
                    counts.append(int(st.split(":")[0]))
                except (IndexError, ValueError):
                    continue
        if not rules:
            return
        self.rules[kind] = rules
        now, shorter = time.time(), 0
        for (_, period), count in sorted(zip(rules, counts), key=lambda x: x[0][1]):
            # Hits missing from our record are older than the next shorter window, which already accounts for its own
            missing = count - len([t for t in self.calls[kind] if now - t < period])
            if missing > 0:
                # Nor are they known to be recent, so they must not fill our own cap either
                age = max(shorter, OWN_SEARCHES[1]) if period > OWN_SEARCHES[1] else shorter
                self.calls[kind] = sorted(self.calls[kind] + [now - age] * missing)
            shorter = period
        self._save()


class TradeClient:
    def __init__(self, realm: str, league: str, cookie: str | None = None, limiter: RateLimiter | None = None):
        self.realm, self.league = realm, league
        self.cookie = (cookie if cookie is not None else os.environ.get("POESESSID", "")).strip()
        self.limiter = limiter or RateLimiter()
        self.searches = 0
        self.listings: dict[str, dict[str, Any]] = {}  # read during this run; searches of one slot overlap a lot

    @property
    def max_complexity(self) -> int:
        return LOGIN_COMPLEXITY if self.cookie else ANON_COMPLEXITY

    def _request(self, kind: str, url: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        headers = {"User-Agent": USER_AGENT}
        data = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if self.cookie:
            headers["Cookie"] = f"POESESSID={self.cookie}"
        for attempt in range(2):
            self.limiter.acquire(kind)
            try:
                with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=headers), timeout=25) as resp:
                    self.limiter.observe(kind, resp.headers)
                    return json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                body = exc.read().decode("utf-8", "ignore")
                self.limiter.observe(kind, exc.headers)
                if exc.code == 429:
                    wait = int(exc.headers.get("Retry-After") or 60) + 1
                    self.limiter.block(wait)
                    if attempt or wait > self.limiter.max_wait_s:
                        state = exc.headers.get("X-Rate-Limit-Ip-State") or exc.headers.get("X-Rate-Limit-Account-State") or "no detail"
                        raise RateBudgetExceeded(f"The trade site asks to wait {wait / 60:.0f} minutes ({kind} limit, state {state})") from exc
                    print(f"      [rate limit] the site asks to wait {wait}s", flush=True)
                    continue
                try:
                    message = json.loads(body)["error"]["message"]
                except (ValueError, KeyError, TypeError):
                    message = body[:200]
                if "too complex" in message:
                    raise QueryTooComplex(message) from exc
                raise TradeError(f"HTTP {exc.code}: {message}") from exc
            except OSError as exc:
                raise TradeError(f"could not reach the trade site: {exc}") from exc
        raise TradeError("the trade site keeps rate limiting this computer")

    def search(self, query: dict[str, Any], sort: dict[str, str]) -> dict[str, Any]:
        self.searches += 1
        url = f"{SITE}/api/trade2/search/{self.realm}/{urllib.parse.quote(self.league)}"
        res = self._request("search", url, {"query": query, "sort": sort})
        qid = res.get("id") or encode_query_id(query)
        return {
            "id": qid,
            "url": search_url(self.realm, self.league, qid),
            # The link is only trusted when it decodes to exactly the query that was sent
            "linkMatchesQuery": decode_query_id(qid) == query,
            "total": int(res.get("total") or 0),
            "inexact": bool(res.get("inexact")),
            "result": res.get("result") or [],
        }

    def fetch(self, ids: list[str], query_id: str) -> list[dict[str, Any]]:
        new = [i for i in ids if i not in self.listings]
        for i in range(0, len(new), 10):
            url = f"{SITE}/api/trade2/fetch/{','.join(new[i:i + 10])}?query={query_id}"
            self.listings.update((e["id"], e) for e in (self._request("fetch", url).get("result") or []) if e)
        return [self.listings[i] for i in ids if i in self.listings]


# --- Stat catalogue --------------------------------------------------------------------------------------------------

STAT_ALIASES = {
    "life": "# to maximum life",
    "mana": "# to maximum mana",
    "energy shield": "# to maximum energy shield",
    "spirit": "# to spirit",
    "movement speed": "#% increased movement speed",
    "strength": "# to strength",
    "dexterity": "# to dexterity",
    "intelligence": "# to intelligence",
    "all attributes": "# to all attributes",
    "fire resistance": "#% to fire resistance",
    "cold resistance": "#% to cold resistance",
    "lightning resistance": "#% to lightning resistance",
    "chaos resistance": "#% to chaos resistance",
    "all elemental resistances": "#% to all elemental resistances",
    "projectile levels": "# to level of all projectile skills",
    "skill levels": "# to level of all skills",
    "ignite magnitude": "#% increased ignite magnitude",
    "cooldown recovery": "#% increased cooldown recovery rate",
    "flat fire": "adds # to # fire damage to attacks",
    "fire damage": "#% increased fire damage",
    # Totals add up every source on the item, runes included
    "total life": "pseudo.pseudo_total_life",
    "total fire resistance": "pseudo.pseudo_total_fire_resistance",
    "total cold resistance": "pseudo.pseudo_total_cold_resistance",
    "total lightning resistance": "pseudo.pseudo_total_lightning_resistance",
    "total chaos resistance": "pseudo.pseudo_total_chaos_resistance",
    "total elemental resistance": "pseudo.pseudo_total_elemental_resistance",
    "total strength": "pseudo.pseudo_total_strength",
    "total dexterity": "pseudo.pseudo_total_dexterity",
    "total intelligence": "pseudo.pseudo_total_intelligence",
}


def stat_key(text: str) -> str:
    """Numberless form of a mod line: '+44% to Fire Resistance' and '#% to Fire Resistance' share one key."""
    t = clean_ggg_text(text).lower()
    t = re.sub(r"[+-]?\d+(?:\.\d+)?", "#", t).replace("+#", "#")
    return re.sub(r"\s+", " ", t).strip()


class TradeCatalog:
    """The site's own list of stats and filters, cached for a day."""

    def __init__(self, stats: dict[str, Any], filters: dict[str, Any], items: dict[str, Any] | None = None, leagues: dict[str, Any] | None = None):
        self.bases = {e["type"] for g in (items or {}).get("result") or [] for e in g.get("entries") or [] if e.get("type")}
        self.leagues = [(e.get("realm"), e["id"]) for e in (leagues or {}).get("result") or []]
        self.text: dict[str, str] = {}
        self.by_key: dict[tuple[str, str], str] = {}
        for group in stats.get("result") or []:
            for e in group.get("entries") or []:
                self.text[e["id"]] = e["text"]
                key = stat_key(e["text"])
                self.by_key.setdefault((group["id"], key), e["id"])
                self.by_key.setdefault((group["id"], key.replace(" (local)", "")), e["id"])
        self.filters: dict[str, dict[str, Any]] = {}
        for group in filters.get("result") or []:
            for f in group.get("filters") or []:
                options = [o.get("id") for o in (f.get("option") or {}).get("options") or []]
                self.filters.setdefault(group["id"], {})[f["id"]] = options or None

    @classmethod
    def load(cls) -> "TradeCatalog":
        parts = []
        for name in ("stats", "filters", "items", "leagues"):
            path = CACHE_DIR / f"trade_{name}.json"
            fresh = path.is_file() and time.time() - path.stat().st_mtime < CATALOG_TTL_S
            if not fresh:
                try:
                    req = urllib.request.Request(f"{SITE}/api/trade2/data/{name}", headers={"User-Agent": USER_AGENT})
                    with urllib.request.urlopen(req, timeout=25) as resp:
                        body = resp.read().decode("utf-8")
                    json.loads(body)
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(body, encoding="utf-8")
                except (OSError, ValueError) as exc:
                    if not path.is_file():
                        raise TradeError(f"could not load the trade site's {name} list: {exc}") from exc
            parts.append(json.loads(path.read_text(encoding="utf-8")))
        return cls(*parts)

    def resolve(self, name: str, source: str = "explicit") -> str:
        """Turn a stat id, a friendly name or a mod line into a stat id; never guesses between several stats."""
        raw = name.strip()
        if raw in self.text:
            return raw
        alias = STAT_ALIASES.get(raw.lower(), raw)
        if alias in self.text:
            return alias
        key = stat_key(alias)
        hit = self.by_key.get((source, key))
        if hit:
            return hit
        if (("explicit", key) in self.by_key) and source != "explicit":
            raise UnknownStat(f"'{name}' does not exist as a {source} stat")
        words = [w for w in re.split(r"[^a-z]+", key) if w]
        near = sorted((t for i, t in self.text.items() if i.startswith(source + ".") and words and all(w in t.lower() for w in words)), key=len)
        hint = "; ".join(near[:6]) or "no similar stat"
        raise UnknownStat(f"Unknown {source} stat '{name}'. Similar: {hint}")


# --- Currency --------------------------------------------------------------------------------------------------------

def rates_from_markets(markets: list[dict[str, Any]], league: str) -> dict[str, float]:
    """Exalted value per currency from exchange volumes; a currency with no market is simply absent."""
    pairs: dict[tuple[str, str], float] = {}
    for m in markets:
        pair = m.get("market_pair") or []
        if m.get("league") != league or len(pair) != 2:
            continue
        a, b = (CURRENCY_METADATA.get(str(x).rsplit("/", 1)[-1]) for x in pair)
        vol = m.get("volume_traded") or {}
        va, vb = float(vol.get(pair[0]) or 0), float(vol.get(pair[1]) or 0)
        if a and b and va > 0 and vb > 0:
            pairs[(a, b)] = vb / va
            pairs[(b, a)] = va / vb
    rates = {"exalted": 1.0}
    for _ in range(2):
        for bridge in ("exalted", "divine", "chaos"):
            if bridge not in rates:
                continue
            for cur in CURRENCY_METADATA.values():
                if cur not in rates and (cur, bridge) in pairs:
                    rates[cur] = round(pairs[(cur, bridge)] * rates[bridge], 4)
    return rates


def fetch_currency_rates(realm: str = "poe2", league: str = "Conquerors of Wraeclast") -> dict[str, Any]:
    hour = (int(time.time()) // 3600) * 3600
    for offset in (1, 2, 3):
        ts = hour - offset * 3600
        req = urllib.request.Request(
            f"https://web.poecdn.com/api/currency-exchange/{realm}/{ts}", headers={"User-Agent": USER_AGENT}
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                markets = json.loads(resp.read().decode("utf-8")).get("markets") or []
        except (OSError, ValueError):
            continue
        rates = rates_from_markets(markets, league)
        if "divine" in rates and "chaos" in rates:
            return {"ratesEx": rates, "exPerDiv": round(rates["divine"], 1), "exPerChaos": round(rates["chaos"], 2), "timestamp": ts, "source": "ggg_cx_api"}
    rates = dict(FALLBACK_RATES_EX)
    return {"ratesEx": rates, "exPerDiv": rates["divine"], "exPerChaos": rates["chaos"], "source": "fallback (outdated)"}


def price_to_ex(amount: Any, currency: str | None, rates_ex: dict[str, float]) -> float | None:
    """Exalted value of a listing, or None when the currency has no known rate."""
    rate = rates_ex.get((currency or "").lower())
    try:
        value = float(amount)
    except (TypeError, ValueError):
        return None
    return round(value * rate, 2) if rate is not None and value > 0 else None


def parse_budget(text: Any, rates_ex: dict[str, float]) -> float:
    """'2 div', '300ex', '50 chaos' or a bare number of exalted -> exalted."""
    if isinstance(text, (int, float)) and not isinstance(text, bool):
        return float(text)
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([a-z-]*)\s*", str(text).lower())
    names = {"": "exalted", "ex": "exalted", "exalt": "exalted", "div": "divine", "c": "chaos"}
    cur = names.get(m.group(2), m.group(2)) if m else None
    if not m or cur not in rates_ex:
        raise ValueError(f"Cannot read the price '{text}'; write it like '2 div', '300 ex' or '50 chaos'")
    return float(m.group(1)) * rates_ex[cur]


# --- Items -----------------------------------------------------------------------------------------------------------

def _format_mod_line(mod_entry: Any) -> str:
    if isinstance(mod_entry, str):
        return clean_ggg_text(mod_entry)
    if not isinstance(mod_entry, dict):
        return ""
    flags = mod_entry.get("flags") or {}
    prefix = ""
    for flag_name, flag_val in flags.items():
        if flag_val:
            prefix += "{" + str(flag_name) + "}"
    desc = clean_ggg_text(mod_entry.get("description") or "")
    return prefix + desc


def trade_item_to_pob_raw(trade_entry: dict[str, Any]) -> tuple[str, list[str]]:
    """Convert a Trade2 fetch entry into PoB2 Item raw text (TradeQueryRequests.lua:318-448)."""
    item = trade_entry.get("item") or {}
    armour = None
    evasion = None
    es = None
    spirit = None
    charm_slots = None
    quality = None
    radius = None
    limit = None

    for prop in item.get("properties") or []:
        name = clean_ggg_text(prop.get("name") or "")
        vals = prop.get("values") or []
        val0 = vals[0][0] if vals and vals[0] else None
        if not val0:
            continue
        if name == "Armour":
            armour = str(val0)
        elif name == "Evasion Rating":
            evasion = str(val0)
        elif name == "Energy Shield":
            es = str(val0)
        elif name == "Quality":
            quality = str(val0).strip().lstrip("+").rstrip("%")
        elif name == "Spirit":
            spirit = str(val0)
        elif name == "Charm Slots":
            charm_slots = str(val0)
        elif name == "Radius":
            radius = str(val0)
        elif name == "Limited to":
            limit = str(val0)

    rarity = str(item.get("rarity") or "Rare").upper()
    raw_lines = [f"Rarity: {rarity}"]
    name_str = (item.get("name") or "").strip()
    if name_str:
        raw_lines.append(name_str)
    type_line = clean_ggg_text(item.get("typeLine") or item.get("baseType") or "")
    raw_lines.append(type_line)

    if charm_slots:
        raw_lines.append(f"Charm Slots: {charm_slots}")
    if spirit:
        raw_lines.append(f"Spirit: {spirit}")
    if armour:
        raw_lines.append(f"Armour: {armour}")
    if evasion:
        raw_lines.append(f"Evasion: {evasion}")
    if es:
        raw_lines.append(f"Energy Shield: {es}")
    if item.get("ilvl"):
        raw_lines.append(f"Item Level: {item['ilvl']}")
    if quality:
        raw_lines.append(f"Quality: {quality}")
    if item.get("sockets"):
        raw_lines.append("Sockets: " + " ".join("S" for _ in item["sockets"]))

    for req in item.get("requirements") or []:
        if clean_ggg_text(req.get("name") or "") == "Level":
            rvals = req.get("values") or []
            if rvals and rvals[0]:
                raw_lines.append(f"LevelReq: {rvals[0][0]}")

    if radius:
        raw_lines.append(f"Radius: {radius}")
    if limit:
        raw_lines.append(f"Limited to: {limit}")

    enchant_mods = item.get("enchantMods") or []
    rune_mods = item.get("runeMods") or []
    implicit_mods = item.get("implicitMods") or []
    explicit_mods = item.get("explicitMods") or []

    raw_lines.append(f"Implicits: {len(enchant_mods) + len(rune_mods) + len(implicit_mods)}")
    for ml in enchant_mods:
        line = _format_mod_line(ml)
        if line:
            raw_lines.append("{enchant}" + line)
    for ml in rune_mods:
        line = _format_mod_line(ml)
        if line:
            raw_lines.append("{enchant}{rune}" + line)
    for ml in implicit_mods:
        line = _format_mod_line(ml)
        if line:
            raw_lines.append(line)

    preview: list[str] = []
    for ml in explicit_mods:
        line = _format_mod_line(ml)
        if line:
            raw_lines.append(line)
            preview.append(re.sub(r"^(\{[^}]+\})+", "", line))

    if item.get("mirrored"):
        raw_lines.append("Mirrored")
    if item.get("doubleCorrupted"):
        raw_lines.append("Twice Corrupted")
    elif item.get("corrupted"):
        raw_lines.append("Corrupted")
    if item.get("sanctified"):
        raw_lines.append("Sanctified")

    return "\n".join(raw_lines), preview


def item_fingerprint(entry: dict[str, Any], catalog: TradeCatalog, status: str = "securable", tolerance: float = 0.0) -> dict[str, Any] | None:
    """A query that describes one listed item: its base, item level and the exact rolls of its mods."""
    item = entry.get("item") or {}
    base = clean_ggg_text(item.get("baseType") or "")
    if not base:
        return None
    filters = []
    for mod in item.get("explicitMods") or []:
        if not isinstance(mod, dict):
            continue
        sid = str(mod.get("hash") or "").removeprefix("stat.")
        text = clean_ggg_text(mod.get("description") or "")
        numbers = [float(n) for n in re.findall(r"-?\d+(?:\.\d+)?", text)]
        # Skip mods the site words differently ("reduced" for "increased"): their sign would be ambiguous
        if sid not in catalog.text or stat_key(text) != stat_key(catalog.text[sid]).replace(" (local)", ""):
            continue
        if len(numbers) == 1:
            value = numbers[0]
        elif len(numbers) == 2 and " to " in text:
            value = sum(numbers) / 2
        else:
            continue
        filters.append({"id": sid, "value": {"min": value - tolerance, "max": value + tolerance}})
    if not filters:
        return None
    query: dict[str, Any] = {"status": {"option": status}, "type": base, "stats": [{"type": "and", "filters": filters[:6]}]}
    if item.get("ilvl"):
        query["filters"] = {"type_filters": {"filters": {"ilvl": {"min": item["ilvl"], "max": item["ilvl"]}}}}
    return query


def verify_item_link(client: TradeClient, catalog: TradeCatalog, entry: dict[str, Any], status: str = "securable") -> dict[str, Any]:
    """Search for the item itself. 'exact': the link shows only this item; 'listed': it is among a few; 'gone': not found."""
    for tolerance in (0.0, 1.0):
        query = item_fingerprint(entry, catalog, status, tolerance)
        if not query:
            return {"state": "unverified", "url": None}
        res = client.search(query, {"price": "asc"})
        if entry.get("id") in res["result"]:
            return {"state": "exact" if res["total"] == 1 else "listed", "url": res["url"], "total": res["total"]}
    return {"state": "gone", "url": None}
