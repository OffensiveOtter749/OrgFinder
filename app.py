"""
OrgFinder - interactive organisational charts built from free, public data.

Data sources (no paid APIs):
  1. Wikidata (SPARQL)       - CEO, founders, chairpersons, board members, notable employees, photos
  2. Wikipedia + website      - company infoboxes in several languages, official leadership pages
  3. Web search / SearXNG     - public LinkedIn profile search results, segmented by department
  4. CSV / JSON import        - any directory file you already own

Run:
    pip install -r requirements.txt && python app.py
"""
from __future__ import annotations

import argparse
import csv
import functools
import hashlib
import html as htmllib
import io
import ipaddress
import json
import os
import re
import socket
import sys
import threading
import time
import unicodedata
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Iterable, Optional
from urllib.parse import quote, unquote, urljoin, urlparse, urlunparse
from urllib.robotparser import RobotFileParser

import requests
import uvicorn
from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from lxml import html as lxml_html
from lxml.etree import LxmlError
from pydantic import BaseModel, Field

# --------------------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------------------
APP_NAME = "OrgFinder"
VERSION = "1.1.0"
HOST = os.environ.get("ORGFINDER_HOST", "127.0.0.1")
PORT = int(os.environ.get("ORGFINDER_PORT", "8000"))
DEFAULT_SEARXNG_URL = os.environ.get("ORGFINDER_SEARXNG_URL", "http://127.0.0.1:8080")
OPEN_BROWSER = os.environ.get("ORGFINDER_NO_BROWSER", "").strip().lower() not in ("1", "true", "yes")
USER_AGENT = (
    f"OrgFinder/{VERSION} (self-hosted org chart tool; "
    "https://www.mediawiki.org/wiki/Wikidata_Query_Service/User_Manual) python-requests"
)

WIKIDATA_API = "https://www.wikidata.org/w/api.php"
WIKIDATA_SPARQL = "https://query.wikidata.org/sparql"
WIKIDATA_LANGS = "[AUTO_LANGUAGE],mul,en,fr"
SEARCH_PAGES = (1, 2)
SEARXNG_DELAY_S = 0.5
BUILTIN_DELAY_S = 1.0
BUILTIN_MAX_MISSES = 3  # stop after this many failed queries in a row: insisting prolongs a block
SEARCH_CACHE_S = 6 * 3600  # re-mapping the same company reuses its results (memory only)
SEARCH_REGION = os.environ.get("ORGFINDER_SEARCH_REGION", "us-en")
# Web engines that honour "site:" (encyclopedia backends of ddgs are skipped on purpose).
SEARCH_BACKENDS = os.environ.get("ORGFINDER_SEARCH_BACKENDS", "duckduckgo,brave,mojeek,startpage,yahoo")
MAX_UPLOAD_BYTES = 5 * 1024 * 1024


def resource_path(relative_path: str) -> str:
    """Absolute path to a bundled resource; works from source and from a PyInstaller build."""
    base_path = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base_path, relative_path)


STATIC_DIR = resource_path("static")

app = FastAPI(title=APP_NAME, version=VERSION)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

LOCAL_HOSTS = {"127.0.0.1", "localhost", "[::1]", "::1"}
LOCAL_ONLY = False  # set by main() when the server listens on this computer only


@app.middleware("http")
async def local_only(request: Request, call_next):
    """Refuse API calls made by other websites open in the same browser.

    The app listens on 127.0.0.1, but any web page could still send requests to it (cross-site
    requests or DNS rebinding). Browsers mark those requests, so they are easy to turn away.
    """
    if request.url.path.startswith("/api/"):
        refused = request.headers.get("sec-fetch-site") == "cross-site"
        if LOCAL_ONLY and not refused:
            host = (request.headers.get("host") or "").rsplit(":", 1)[0].lower()
            origin = request.headers.get("origin") or ""
            refused = host not in LOCAL_HOSTS or (origin not in ("", "null") and urlparse(origin).hostname not in LOCAL_HOSTS)
        if refused:
            return JSONResponse({"detail": "Requests from other websites are not allowed."}, status_code=403)
    return await call_next(request)


HTTP = requests.Session()
HTTP.headers.update({"User-Agent": USER_AGENT})


class SourceError(Exception):
    """A data source answered, but not usefully (rate limit, bad format...)."""


# --------------------------------------------------------------------------------------
# Text helpers
# --------------------------------------------------------------------------------------
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]")
_WS_RE = re.compile(r"\s+")
QID_RE = re.compile(r"Q\d+", re.IGNORECASE)


def fold(text: Any) -> str:
    """Lower-case, accent-free version of a string, for matching (é -> e, ’ -> ')."""
    text = unicodedata.normalize("NFKD", str(text or ""))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return text.replace("\u2019", "'").casefold()


def clean_text(value: Any, limit: int) -> str:
    text = _WS_RE.sub(" ", _CTRL_RE.sub(" ", str(value or ""))).strip()
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "\u2026"
    return text


def name_key(name: str) -> str:
    return re.sub(r"[\W_]+", " ", fold(name)).strip()


def _kw_regex(keywords: Iterable[str]) -> re.Pattern:
    """Whole-word keyword matcher. A trailing '*' makes the keyword a prefix (engineer* -> engineering)."""
    parts = []
    for kw in keywords:
        prefix = kw.endswith("*")
        body = re.escape(fold(kw.rstrip("*")))
        if any(ord(ch) > 0x2E80 for ch in kw):  # Chinese, Japanese, Korean: no word boundaries
            parts.append(body)
            continue
        parts.append(r"(?<!\w)" + body + ("" if prefix else r"(?!\w)"))
    return re.compile("|".join(parts))


# --------------------------------------------------------------------------------------
# Multilingual classification (EN / FR, plus common DE / ES / IT / PT / NL / CJK titles)
# --------------------------------------------------------------------------------------
EXECUTIVE = "Executive / C-Level"
ENGINEERING = "Engineering & IT"
PRODUCT = "Product & Design"
SALES = "Sales & Marketing"
PEOPLE = "People / HR"
FINANCE = "Finance & Legal"
OTHER = "Other / General"
DEPARTMENT_ORDER = [EXECUTIVE, ENGINEERING, PRODUCT, SALES, PEOPLE, FINANCE, OTHER]

TIER_LABELS = {
    1: "C-Suite / Founder / Chairperson",
    2: "VP / Director / Board",
    3: "Manager / Team Lead / Head of",
    4: "Individual Contributor / Other",
}

# Keywords are written without accents: all text is folded before matching.
DEPARTMENT_KEYWORDS: dict[str, list[str]] = {
    FINANCE: [
        "finance*", "financial", "financier*", "legal", "counsel", "lawyer*", "attorney*", "avocat*",
        "juriste*", "juridique*", "paralegal*", "accounting", "accountant*", "comptab*", "audit*",
        "controller*", "controleur*", "controle de gestion", "treasur*", "tresor*", "tax", "taxes",
        "fiscal*", "compliance", "conformite", "risk*", "risque*", "investor relations", "payroll",
        "procurement", "purchasing", "achats", "acheteur*", "privacy", "dpo", "data protection",
        "finanz*", "finanzas", "finanziari*", "financeir*", "recht", "rechts*", "legale", "juridic*", "steuer*",
        "buchhalt*", "contab*", "abogad*", "advogad*", "avvocat*", "einkauf*",
    ],
    PEOPLE: [
        "hr", "hrbp", "human resources", "ressources humaines", "rh", "drh", "talent*", "recruit*",
        "recrut*", "people", "people operations", "paie", "learning and development",
        "learning & development", "l&d", "formation", "chief happiness officer", "workplace",
        "employer branding", "marque employeur",
        "personalwesen", "personalleit*", "personalreferent*", "recursos humanos", "risorse umane", "personeelszaken",
    ],
    SALES: [
        "sales", "vente*", "vendeur*", "vendeuse*", "account", "accounts", "key account*",
        "business development", "bizdev", "bdr", "sdr", "market*", "growth", "brand*", "marque",
        "commercial*", "communication*", "public relations", "relations presse", "pr", "content",
        "seo", "sea", "sem", "social media", "community manager", "customer success",
        "partnership*", "partenariat*", "e-commerce", "ecommerce", "revenue", "advertising",
        "publicite", "evenementiel", "events", "presales", "pre-sales", "avant-vente",
        "vertrieb*", "verkauf*", "verkoop*", "ventas", "vendas", "vendite",
    ],
    PRODUCT: [
        "product*", "produit*", "design*", "ux", "ui", "ux/ui", "ui/ux", "user research*",
        "pm", "product owner", "chef de produit", "graphiste*", "graphic*", "creative*",
        "creatif*", "creative director", "directeur artistique", "art director",
        "produkt*", "prodott*", "diseno*", "disenador*",
    ],
    ENGINEERING: [
        "engineer*", "ingenieur*", "develop*", "developpeur*", "developpeuse*", "devops", "sre",
        "software", "hardware", "firmware", "cloud", "architect*", "architecte*", "it", "tech*",
        "system*", "systeme*", "sysadmin", "reseau*", "network*", "cyber*", "security",
        "securite", "data", "data*", "machine learning", "ml", "ai", "ia", "qa", "test*",
        "programm*", "infrastructure", "infra", "backend", "back-end", "frontend", "front-end",
        "full-stack", "fullstack", "full stack", "mobile", "ios", "android", "scientist*",
        "research*", "r&d", "informatique", "informaticien*", "cto", "cio", "ciso",
        "entwickl*", "ingenier*", "ingegner*", "engenh*", "informatik*", "informatica", "sviluppat*",
        "desarrollador*", "desenvolvedor*", "technik*", "tecnolog*", "技術", "エンジニア",
    ],
    EXECUTIVE: [
        "board*", "chair*", "vice president*", "vice-president*", "vicepresident*", "vp", "svp",
        "evp", "avp", "president*", "managing director", "general manager", "executive*",
        "c-level", "c-suite", "comex", "codir", "comite executif", "comite de direction",
        "direction generale", "directeur general*", "directrice generale*", "membre du conseil",
        "conseil d'administration", "conseil de surveillance", "non-executive*", "director",
        "directeur", "directrice", "pdg", "dg", "founder*", "fondat*", "cofondat*", "co-owner",
        "gerant*", "chief*", "ceo", "coo",
        "vorstand*", "aufsichtsrat*", "geschaftsfuhr*", "vorsitzend*", "grunder*", "mitgrunder*", "fundador*",
        "cofundador*", "oprichter*", "medeoprichter*", "consejer*", "consiglier*", "conselh*", "amministrat*",
        "direttor*", "direttric*", "diretor*", "bestuur*", "voorzitter*", "commissaris*", "取締役", "社長", "会長",
        "董事", "总裁", "総裁", "首席", "创始人", "創業者", "대표이사", "회장", "사장", "창립자",
    ],
}
FUNCTIONAL_ORDER = [FINANCE, PEOPLE, SALES, PRODUCT, ENGINEERING]
DEPT_RE = {dept: _kw_regex(kws) for dept, kws in DEPARTMENT_KEYWORDS.items()}

TIER1_RE = _kw_regex([
    "ceo", "cto", "cfo", "coo", "cio", "ciso", "cmo", "cpo", "cso", "cro", "chro", "cdo", "cco",
    "cxo", "chief*", "founder*", "cofounder*", "fondateur*", "fondatrice*", "cofondat*",
    "chairperson*", "chairman", "chairmen", "chairwoman", "chairwomen", "chair", "president",
    "presidente", "pdg", "directeur general", "directrice generale", "co-owner", "proprietaire",
    "gerant", "gerante", "c-suite", "c-level", "dg", "cgo",
    "vorstandsvorsitz*", "vorsitzend*", "geschaftsfuhrer*", "grunder", "grunderin", "mitgrunder*",
    "fundador*", "cofundador*", "director general", "directora general", "director ejecutivo", "directora ejecutiva",
    "consejero delegado", "consejera delegada", "amministratore delegato", "amministratrice delegata",
    "direttore generale", "direttrice generale", "fondatore", "fondatori", "diretor executivo", "diretora executiva",
    "diretor-presidente", "diretor presidente", "diretor geral", "oprichter*", "medeoprichter*", "bestuursvoorzitter*",
    "voorzitter*", "algemeen directeur", "代表取締役", "社長", "会長", "総裁", "董事长", "董事長", "总裁", "首席",
    "创始人", "創業者", "대표이사", "회장", "사장", "창립자",
])
TIER2_RE = _kw_regex([
    "vp", "svp", "evp", "avp", "vice president*", "vice-president*", "vicepresident*",
    "vice chair*", "vice-chair*", "director*", "directeur*", "directrice*", "board", "board member*",
    "board of directors", "non-executive*", "membre du conseil", "conseil d'administration",
    "conseil de surveillance", "administrateur independant", "administratrice independante",
    "managing director", "general manager", "directeur general delegue", "dg delegue",
    "vorstand*", "aufsichtsrat*", "direttor*", "direttric*", "diretor*", "consejer*", "consiglier*", "conselheir*",
    "stellvertretend*", "stellv", "bestuurslid", "raad van bestuur", "raad van commissarissen", "commissaris",
    "取締役", "董事", "副社長", "副会長", "副总裁", "副総裁", "부사장", "부회장",
])
TIER3_RE = _kw_regex([
    "manager*", "manageur*", "lead", "leads", "leader", "leaders", "team lead*", "tech lead*", "head",
    "head of", "chef", "cheffe", "responsable*", "principal", "staff engineer*", "staff software*",
    "supervisor*", "superviseur*", "superviseuse*", "encadrant*", "coordinator", "team leader*",
    "leiter", "leiterin", "teamleiter*", "abteilungsleiter*", "gerente*", "jefe", "jefa", "responsabile*", "hoofd",
])
# Titles that contain a tier-1 title without being one (deputies).
VICE_RE = re.compile(r"(?<!\w)(?:vice[\s-]*(?:president\w*|chair\w*)|vp|svp|evp|avp"
                     r"|(?:directeur general|directrice generale|dg) (?:delegue|adjoint)e?"
                     r"|stellv\w*\.? (?:\w*vorsitzend\w*|geschaftsfuhrer\w*))(?!\w)|"
                     + "|".join(re.escape(fold(x)) for x in ("副社長", "副会長", "副总裁", "副総裁", "부사장", "부회장")))
# "Assistant to the CEO" / "Assistante du president": the boss's title says nothing about the assistant's
# tier. "Assistant Manager" or "Assistant Director" are real titles and are left alone.
ASSISTANT_TO_RE = re.compile(r"(?<!\w)assistant\w*\s+(?:(?:to|du|de|des|au|aux)(?!\w)|d'|a la )[^,;|/\u00b7]*")


def department_from_text(text: str) -> Optional[str]:
    t = fold(text)
    if not t.strip():
        return None
    for dept in FUNCTIONAL_ORDER:
        if DEPT_RE[dept].search(t):
            return dept
    if DEPT_RE[EXECUTIVE].search(t):
        return EXECUTIVE
    return None


def tier_from_text(text: str) -> int:
    t = ASSISTANT_TO_RE.sub(" ", fold(text))
    # "Vice President" / "Vice Chair" must not be read as "President" / "Chair" (tier 1).
    if TIER1_RE.search(VICE_RE.sub(" ", t)):
        return 1
    if TIER2_RE.search(t):
        return 2
    if TIER3_RE.search(t):
        return 3
    return 4


def classify_role(role: str, context: str = "") -> tuple[str, int]:
    """Department + seniority tier (1 = top, 4 = individual contributor) from a job title.

    `context` (e.g. a Wikidata description) is only used to guess a functional department
    when the title itself says nothing.
    """
    tier = tier_from_text(role)
    if tier == 1:
        return EXECUTIVE, 1
    dept = department_from_text(role)
    if dept is None and context:
        ctx_dept = department_from_text(context)
        if ctx_dept and ctx_dept != EXECUTIVE:
            dept = ctx_dept
    return dept or OTHER, tier


_OTHER_ALIASES = {"other", "others", "general", "autre", "autres", "divers", "misc", "n/a", "-"}


def canonical_department(value: Any) -> str:
    v = clean_text(value, 80)
    if not v:
        return ""
    fv = fold(v)
    for dept in DEPARTMENT_ORDER:
        if fv == fold(dept):
            return dept
    if fv in _OTHER_ALIASES:
        return OTHER
    return department_from_text(v) or v


def parse_tier(value: Any) -> Optional[int]:
    s = clean_text(value, 60)
    if not s:
        return None
    m = re.search(r"(?<!\d)([1-4])(?!\d)", s)
    if m:
        return int(m.group(1))
    return tier_from_text(s)


# --------------------------------------------------------------------------------------
# URL helpers
# --------------------------------------------------------------------------------------
def safe_http_url(value: Any, *, force_https: bool = False) -> str:
    """Return an http(s) URL or '' (rejects javascript:, data:, file: ...)."""
    s = clean_text(value, 2000)
    if not s:
        return ""
    if s.startswith("//"):
        s = "https:" + s
    if not re.match(r"^https?://", s, re.IGNORECASE):
        if re.match(r"^(?:www\.)?[a-z0-9-]+(?:\.[a-z0-9-]+)+(?:/|$)", s, re.IGNORECASE):
            s = "https://" + s
        else:
            return ""
    p = urlparse(s)
    if p.scheme.lower() not in ("http", "https") or not p.netloc or " " in p.netloc:
        return ""
    if force_https and p.scheme.lower() == "http":
        s = "https://" + s.split("://", 1)[1]
    return s


def _host(url: str) -> str:
    return (urlparse(url).hostname or "").lower()


def canonical_profile_url(value: Any) -> str:
    s = safe_http_url(value)
    if not s:
        return ""
    host = _host(s)
    if host == "linkedin.com" or host.endswith(".linkedin.com"):
        path = urlparse(s).path
        m = re.match(r"^/(in|pub|company)/([^/?#]+)", path)
        if m:
            return f"https://www.linkedin.com/{m.group(1)}/{m.group(2).lower()}/"
        return urlunparse(("https", "www.linkedin.com", path, "", "", ""))
    return s


def url_key(value: Any) -> str:
    s = canonical_profile_url(value)
    if not s:
        return ""
    p = urlparse(s)
    host = (p.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    key = host + p.path.rstrip("/").lower()
    return key + ("?" + p.query if p.query else "")


def is_linkedin_profile(url: str) -> bool:
    return "linkedin.com/in/" in (url or "").lower()


def wikimedia_photo(url: Any, width: int = 320) -> str:
    """Wikidata P18 values are http:// Special:FilePath URLs -> https + resized thumbnail."""
    s = safe_http_url(url, force_https=True)
    if s and "Special:FilePath" in s and "width=" not in s:
        s += ("&" if "?" in s else "?") + f"width={width}"
    return s


# --------------------------------------------------------------------------------------
# People model, merge & deduplication
# --------------------------------------------------------------------------------------
ROLE_UNSPECIFIED = "Role not specified"
GENERIC_ROLES = {fold(r) for r in (ROLE_UNSPECIFIED, "Notable Employee", "Employee", "")}
KNOWN_SOURCES = ("Wikidata", "Wikipedia", "Website", "SearXNG", "Web", "CSV", "JSON", "Manual")
EMAIL_RE = re.compile(r"[^@\s<>\"',;]{1,64}@[A-Za-z0-9.-]{1,253}\.[A-Za-z]{2,24}")


def clean_email(value: Any) -> str:
    """A plausible e-mail address from an import or a manual edit, else ''. Never guessed."""
    text = clean_text(value, 254).lower().removeprefix("mailto:")
    return text if EMAIL_RE.fullmatch(text) else ""


def make_person(
    name: Any,
    role: Any = "",
    *,
    sources: list[str],
    department: Any = None,
    tier: Optional[int] = None,
    photo: Any = "",
    url: Any = "",
    wikidata_url: Any = "",
    source_url: Any = "",
    snippet: Any = "",
    email: Any = "",
    notes: Any = "",
    context: str = "",
) -> Optional[dict]:
    name = clean_text(htmllib.unescape(str(name or "")), 120)
    if len(name) < 2 or QID_RE.fullmatch(name):
        return None
    role = clean_text(htmllib.unescape(str(role or "")), 200) or ROLE_UNSPECIFIED
    inferred_dept, inferred_tier = classify_role("" if fold(role) in GENERIC_ROLES else role, context)
    explicit_dept = canonical_department(department) if department else ""
    person = {
        "id": "",
        "name": name,
        "role": role,
        "department": explicit_dept or inferred_dept,
        "department_explicit": bool(explicit_dept),
        "tier": tier if tier in (1, 2, 3, 4) else inferred_tier,
        "tier_label": "",
        "photo": wikimedia_photo(photo),
        "url": canonical_profile_url(url),
        "wikidata_url": safe_http_url(wikidata_url, force_https=True),
        "source_url": safe_http_url(source_url),
        "snippet": clean_text(htmllib.unescape(str(snippet or "")), 1000),
        "email": clean_email(email),
        "notes": clean_text(notes, 2000),
        "sources": [s for s in dict.fromkeys(sources) if s],
    }
    return person


def person_from_client(data: Any) -> Optional[dict]:
    """Re-validate a person object sent back by the browser (current chart state)."""
    if not isinstance(data, dict):
        return None
    sources = data.get("sources") or ([data["source"]] if data.get("source") else [])
    if not isinstance(sources, list):
        sources = [str(sources)]
    sources = [clean_text(s, 20) for s in sources if clean_text(s, 20)] or ["CSV"]
    try:
        tier = int(data.get("tier"))
    except (TypeError, ValueError):
        tier = None
    person = make_person(
        data.get("name"), data.get("role"), sources=sources,
        department=data.get("department") if data.get("department_explicit") else None,
        tier=tier, photo=data.get("photo"), url=data.get("url"),
        wikidata_url=data.get("wikidata_url"), source_url=data.get("source_url"), snippet=data.get("snippet"),
        email=data.get("email"), notes=data.get("notes"),
    )
    if person and not person["department_explicit"] and data.get("department"):
        person["department"] = clean_text(data["department"], 80)
    return person


_FOUNDER_ROLE_RE = re.compile(r"^(?:co-?)?(?:founder|fondat\w+|fundador\w*|(?:mit)?grunder\w*|oprichter)$")


def _join_roles(current: str, extra: str) -> str:
    """'Founder' + 'Founder \u00b7 CEO' -> 'Founder \u00b7 CEO' (no repeated or translated 'Founder')."""
    parts = [p.strip() for p in current.split("\u00b7") if p.strip()]
    for new in (p.strip() for p in extra.split("\u00b7")):
        known = fold(" \u00b7 ".join(parts))
        if new and fold(new) not in known and not (_FOUNDER_ROLE_RE.match(fold(new)) and "founder" in known):
            parts.append(new)
    return clean_text(" \u00b7 ".join(parts), 200)


def _minor_role(role: str) -> bool:
    """True if the role only says 'Founder' / 'Board Member', so a more precise title is worth adding."""
    return all(fold(r).strip() in ("founder", "board member") for r in role.split("\u00b7"))


def _absorb(target: dict, other: dict) -> None:
    """Merge `other` into `target` (same person seen in two places)."""
    for s in other["sources"]:
        if s not in target["sources"]:
            target["sources"].append(s)
    for field in ("photo", "url", "wikidata_url", "source_url", "snippet", "email", "notes"):
        if not target.get(field) and other.get(field):
            target[field] = other[field]
    if is_linkedin_profile(other.get("url", "")) and not is_linkedin_profile(target.get("url", "")):
        target["url"] = other["url"]

    t_generic = fold(target["role"]) in GENERIC_ROLES
    o_generic = fold(other["role"]) in GENERIC_ROLES
    if t_generic and not o_generic:
        target["role"] = other["role"]
        target["tier"] = other["tier"]
        if not target["department_explicit"]:
            target["department"] = other["department"]
    elif (not o_generic and set(other["sources"]) <= {"Wikipedia", "Website"} and other["tier"] >= target["tier"]
          and not _minor_role(target["role"])):
        pass  # same job in another language ("CEO" / "Vorstandsvorsitzender"): keep the title we have
    elif not o_generic and fold(other["role"]) not in fold(target["role"]):
        target["role"] = _join_roles(target["role"], other["role"])
        if other["tier"] < target["tier"]:
            target["tier"] = other["tier"]
            if not target["department_explicit"]:
                target["department"] = other["department"]
    if other["department_explicit"] and not target["department_explicit"]:
        target["department"] = other["department"]
        target["department_explicit"] = True


def _dept_rank(dept: str) -> tuple[int, str]:
    if dept in DEPARTMENT_ORDER and dept != OTHER:
        return DEPARTMENT_ORDER.index(dept), ""
    if dept == OTHER:
        return 99, ""
    return 50, fold(dept)


def finalize(people: list[dict]) -> list[dict]:
    seen: set[str] = set()
    for p in people:
        base = url_key(p.get("url")) or "n:" + name_key(p["name"])
        pid = hashlib.sha1(base.encode("utf-8")).hexdigest()[:12]
        n = 2
        while pid in seen:
            pid = hashlib.sha1(f"{base}#{n}".encode("utf-8")).hexdigest()[:12]
            n += 1
        seen.add(pid)
        p["id"] = pid
        p["tier_label"] = TIER_LABELS[p["tier"]]
    people.sort(key=lambda p: (_dept_rank(p["department"]), p["tier"], fold(p["name"])))
    return people


def _without_initials(key: str) -> str:
    words = key.split()
    return " ".join(w for i, w in enumerate(words) if len(w) > 1 or i in (0, len(words) - 1))


def merge_people(*groups: Iterable[Optional[dict]]) -> list[dict]:
    """Merge several lists, deduplicating by clean profile URL, then by normalised name."""
    merged: list[dict] = []
    by_url: dict[str, dict] = {}
    by_name: dict[str, dict] = {}
    by_short: dict[str, dict] = {}
    for group in groups:
        for person in group:
            if not person:
                continue
            p = {**person, "sources": list(person.get("sources") or [])}
            uk = url_key(p.get("url"))
            nk = name_key(p["name"])
            target = by_url.get(uk) if uk else None
            if target is None and nk and nk in by_name:
                cand = by_name[nk]
                cuk = url_key(cand.get("url"))
                two_profiles = is_linkedin_profile(p.get("url", "")) and is_linkedin_profile(cand.get("url", ""))
                disjoint_sources = not set(cand["sources"]) & set(p["sources"])
                # Same name: merge unless both point to *different* profiles.
                if not uk or not cuk or (disjoint_sources and not two_profiles):
                    target = cand
            short = _without_initials(nk)
            if target is None and short in by_short:
                cand = by_short[short]
                from_page = {"Wikipedia", "Website"} & (set(p["sources"]) | set(cand["sources"]))
                if from_page and short in (nk, name_key(cand["name"])) and not (uk and cand.get("url")):
                    target = cand
            if target is None:
                merged.append(p)
                target = p
            else:
                _absorb(target, p)
            for key in (uk, url_key(target.get("url"))):
                if key:
                    by_url.setdefault(key, target)
            if nk:
                by_name.setdefault(nk, target)
                by_short.setdefault(short, target)
    return finalize(merged)


def compute_stats(people: list[dict]) -> dict:
    by_source = {s: 0 for s in ("Wikidata", "Wikipedia", "Website", "SearXNG", "Web", "CSV")}
    by_department: dict[str, int] = {}
    by_tier = {str(t): 0 for t in TIER_LABELS}
    for p in people:
        for s in p["sources"]:
            by_source[s] = by_source.get(s, 0) + 1
        by_department[p["department"]] = by_department.get(p["department"], 0) + 1
        by_tier[str(p["tier"])] += 1
    return {"total": len(people), "by_source": by_source, "by_department": by_department, "by_tier": by_tier}


# --------------------------------------------------------------------------------------
# Company input parsing
# --------------------------------------------------------------------------------------
LINKEDIN_COMPANY_RE = re.compile(r"linkedin\.com/(?:company|school|showcase)/([^/?#\s]+)", re.IGNORECASE)
LEGAL_SUFFIXES = {
    "inc", "incorporated", "corp", "corporation", "co", "company", "ltd", "limited", "llc", "llp",
    "plc", "sa", "se", "ag", "gmbh", "nv", "bv", "spa", "srl", "sas", "sarl", "kg", "ab", "asa",
    "oy", "group", "groupe", "holding", "holdings",
}


def parse_company_input(raw: str) -> dict:
    raw = clean_text(raw, 300)
    m = LINKEDIN_COMPANY_RE.search(raw)
    if m:
        slug = unquote(m.group(1)).strip().strip("/").lower()
        words = [w for w in re.split(r"[-_\s]+", slug) if w]
        while len(words) > 1 and words[-1].isdigit():
            words.pop()
        name = " ".join(w.capitalize() for w in words) or slug
        return {"name": name, "slug": slug, "linkedin_url": f"https://www.linkedin.com/company/{slug}/"}
    if re.match(r"^https?://", raw, re.IGNORECASE):
        host = (urlparse(raw).hostname or "").lower()
        labels = [x for x in host.split(".") if x not in ("www", "")]
        core = labels[-2] if len(labels) >= 2 else (labels[0] if labels else raw)
        return {"name": core.capitalize(), "slug": "", "linkedin_url": ""}
    return {"name": raw, "slug": "", "linkedin_url": ""}


def company_core(name: str) -> str:
    """'Airbus SE' -> 'airbus', 'Acme Corp.' -> 'acme' (folded, for relevance checks)."""
    words = [w for w in re.split(r"[\s,.]+", fold(name)) if w]
    while len(words) > 1 and words[-1] in LEGAL_SUFFIXES:
        words.pop()
    return " ".join(words) or fold(name).strip()


# --------------------------------------------------------------------------------------
# Source 1 - Wikidata
# --------------------------------------------------------------------------------------
COMPANY_HINT_RE = _kw_regex([
    "company", "companies", "corporation", "conglomerate", "manufacturer", "enterprise", "business",
    "firm", "multinational", "group", "bank", "airline", "retailer", "brand", "startup", "producer",
    "maker", "provider", "operator", "publisher", "subsidiary", "entreprise", "societe", "groupe",
    "constructeur", "fabricant", "editeur", "banque", "compagnie", "holding", "organization",
    "organisation", "agency", "studio", "insurer", "utility", "consultancy",
])
COMPANY_PROPS = "wdt:P169 wdt:P112 wdt:P488 wdt:P3320 wdt:P452 wdt:P1128 wdt:P159 wdt:P414 wdt:P2139 wdt:P1454"

# The UNION is a *named* subquery (Blazegraph "WITH ... AS %name") so the Query Service evaluates it
# first (a few rows). With a plain sub-select the optimizer may still start from "?person is a human"
# (millions of rows) and the query times out.
LEADERSHIP_QUERY = """
SELECT ?person ?personLabel ?personDescription ?role ?image
WITH {{
    SELECT DISTINCT ?person ?role WHERE {{
      {{ wd:{qid} p:P169 ?st . ?st ps:P169 ?person . BIND("CEO" AS ?role)
         FILTER NOT EXISTS {{ ?st pq:P582 ?end }} }}
      UNION
      {{ wd:{qid} p:P112 ?st . ?st ps:P112 ?person . BIND("Founder" AS ?role) }}
      UNION
      {{ wd:{qid} p:P488 ?st . ?st ps:P488 ?person . BIND("Chairperson" AS ?role)
         FILTER NOT EXISTS {{ ?st pq:P582 ?end }} }}
      UNION
      {{ wd:{qid} p:P3320 ?st . ?st ps:P3320 ?person . BIND("Board Member" AS ?role)
         FILTER NOT EXISTS {{ ?st pq:P582 ?end }} }}
    }}
    LIMIT 100
}} AS %leaders
WHERE {{
  INCLUDE %leaders .
  ?person wdt:P31 wd:Q5 .
  OPTIONAL {{ ?person wdt:P570 ?died . }}
  FILTER(?role = "Founder" || !BOUND(?died))
  OPTIONAL {{ ?person wdt:P18 ?image . }}
  SERVICE wikibase:label {{ bd:serviceParam wikibase:language "{langs}". }}
}}
LIMIT 100
"""

EMPLOYEE_QUERY = """
SELECT ?person ?personLabel ?personDescription ?roleItem ?roleItemLabel ?image WHERE {{
  ?person p:P108 ?st . ?st ps:P108 wd:{qid} .
  FILTER NOT EXISTS {{ ?st pq:P582 ?end }}
  ?person wdt:P31 wd:Q5 .
  FILTER NOT EXISTS {{ ?person wdt:P570 ?died }}
  OPTIONAL {{ ?st pq:P2868|pq:P794|pq:P39 ?roleItem . }}
  OPTIONAL {{ ?person wdt:P18 ?image . }}
  SERVICE wikibase:label {{ bd:serviceParam wikibase:language "{langs}". }}
}}
LIMIT 100
"""


def _val(binding: dict, key: str) -> str:
    return binding.get(key, {}).get("value", "")


def _qid_from_uri(uri: str) -> str:
    qid = uri.rsplit("/", 1)[-1]
    return qid if QID_RE.fullmatch(qid) else ""


def mediawiki_get(api: str, params: dict) -> dict:
    """Wikimedia API call that honours one short Retry-After before giving up."""
    for attempt in (1, 2):
        r = HTTP.get(api, params={**params, "format": "json"}, timeout=15)
        if r.status_code != 429:
            r.raise_for_status()
            return r.json()
        wait = r.headers.get("retry-after", "")
        if attempt == 2 or not wait.isdigit() or int(wait) > 10:
            break
        time.sleep(int(wait) + 0.5)
    raise SourceError(f"{_host(api)} rate limit reached - wait a minute and retry.")


def wikidata_api(params: dict) -> dict:
    return mediawiki_get(WIKIDATA_API, params)


def sparql(query: str, timeout: int = 45) -> list[dict]:
    try:
        r = HTTP.get(
            WIKIDATA_SPARQL,
            params={"query": query, "format": "json"},
            headers={"Accept": "application/sparql-results+json"},
            timeout=timeout,
        )
    except requests.Timeout as exc:
        raise SourceError(f"Wikidata Query Service did not answer within {timeout} s - retry in a moment.") from exc
    except requests.ConnectionError as exc:
        raise SourceError("Cannot connect to query.wikidata.org (firewall, proxy or no internet?).") from exc
    if r.status_code == 429:
        raise SourceError("Wikidata Query Service rate limit reached - wait a minute and retry.")
    if r.status_code >= 500:
        raise SourceError(f"Wikidata Query Service is busy or timed out (HTTP {r.status_code}).")
    if r.status_code != 200:
        raise SourceError(f"Wikidata Query Service refused the query (HTTP {r.status_code}).")
    try:
        return r.json().get("results", {}).get("bindings", [])
    except ValueError as exc:
        raise SourceError("Wikidata Query Service returned an unreadable answer.") from exc


def resolve_wikidata_entity(query: str) -> Optional[dict]:
    """Find the Q-ID of the company. Prefers items that look like organisations over homonyms."""
    q = query.strip()
    if QID_RE.fullmatch(q):
        qid = q.upper()
        data = wikidata_api({"action": "wbgetentities", "ids": qid, "props": "labels|descriptions",
                             "languages": "en|mul|fr"})
        ent = data.get("entities", {}).get(qid)
        if not ent or "missing" in ent:
            return None
        pick = lambda d: next((d[l]["value"] for l in ("en", "mul", "fr") if l in d), "")  # noqa: E731
        return {"id": qid, "label": pick(ent.get("labels", {})) or qid,
                "description": pick(ent.get("descriptions", {}))}

    hits: list[dict] = []
    for lang in ("en", "fr"):
        data = wikidata_api({"action": "wbsearchentities", "search": q, "language": lang,
                             "uselang": lang, "type": "item", "limit": 8})
        hits = [h for h in data.get("search", []) if QID_RE.fullmatch(h.get("id", ""))]
        if hits:
            break
    if not hits:
        return None

    scores: dict[str, int] = {}
    try:
        values = " ".join(f"wd:{h['id']}" for h in hits)
        rows = sparql(
            f"SELECT ?item (COUNT(DISTINCT ?p) AS ?score) WHERE {{ VALUES ?item {{ {values} }} "
            f"VALUES ?p {{ {COMPANY_PROPS} }} ?item ?p ?o . }} GROUP BY ?item",
            timeout=15,
        )
        for row in rows:
            scores[_qid_from_uri(_val(row, "item"))] = int(_val(row, "score") or 0)
    except (requests.RequestException, SourceError, ValueError):
        pass  # fall back to description heuristics

    def rank(item: tuple[int, dict]) -> int:
        idx, h = item
        hint = 1 if COMPANY_HINT_RE.search(fold(h.get("description", ""))) else 0
        exact = 1 if fold(h.get("label", "")) == fold(q) else 0
        return scores.get(h["id"], 0) * 10 + hint * 6 + exact * 2 - idx

    _, best = max(enumerate(hits), key=rank)
    return {"id": best["id"], "label": best.get("label") or q, "description": best.get("description", "")}


def fetch_wikidata(company_name: str) -> tuple[list[dict], dict]:
    status: dict[str, Any] = {"ok": False, "entity": None, "count": 0, "message": ""}
    try:
        entity = resolve_wikidata_entity(company_name)
    except SourceError as exc:
        status["message"] = str(exc)
        return [], status
    except (requests.RequestException, ValueError):
        status["message"] = "Wikidata is unreachable (network error) - check your internet connection."
        return [], status
    if not entity:
        status["message"] = f'No Wikidata item found for "{company_name}".'
        return [], status

    qid, label = entity["id"], entity["label"]
    entity["url"] = f"https://www.wikidata.org/wiki/{qid}"
    status["entity"] = entity

    records: dict[str, dict] = {}
    errors: list[str] = []

    def record(b: dict) -> Optional[dict]:
        pid = _qid_from_uri(_val(b, "person"))
        name = _val(b, "personLabel")
        if not pid or not name or QID_RE.fullmatch(name):
            return None
        rec = records.setdefault(pid, {"name": name, "roles": [], "desc": "", "image": ""})
        rec["desc"] = rec["desc"] or _val(b, "personDescription")
        rec["image"] = rec["image"] or _val(b, "image")
        return rec

    for kind, template in (("leadership", LEADERSHIP_QUERY), ("employees", EMPLOYEE_QUERY)):
        try:
            rows = sparql(template.format(qid=qid, langs=WIKIDATA_LANGS))
        except SourceError as exc:
            errors.append(str(exc))
            continue
        except (requests.RequestException, ValueError) as exc:
            errors.append(f"Wikidata {kind} query failed ({type(exc).__name__}).")
            continue
        for b in rows:
            rec = record(b)
            if rec is None:
                continue
            if kind == "leadership":
                role = _val(b, "role")
            else:
                role = _val(b, "roleItemLabel")
                if not role or QID_RE.fullmatch(role):
                    role = "Notable Employee"
            role = role[:1].upper() + role[1:]
            if role and role not in rec["roles"]:
                rec["roles"].append(role)

    org = label.rstrip(".")
    people = []
    for pid, rec in records.items():
        roles = [r for r in rec["roles"] if r != "Notable Employee"] or ["Notable Employee"]
        roles_text = " \u00b7 ".join(roles)
        desc = rec["desc"]
        if roles == ["Notable Employee"]:
            listed = f"Listed on Wikidata as an employee of {org}."
        else:
            listed = f"Listed on Wikidata as {roles_text} of {org}."
        snippet = (desc[:1].upper() + desc[1:] + ". " if desc else "") + listed
        person = make_person(
            rec["name"], roles_text, sources=["Wikidata"], photo=rec["image"],
            wikidata_url=f"https://www.wikidata.org/wiki/{pid}", snippet=snippet, context=desc,
        )
        if person:
            people.append(person)

    status["ok"] = not errors or bool(people)
    status["count"] = len(people)
    base = f"Matched {label} ({qid}) - {len(people)} people."
    status["message"] = base + (" " + " ".join(errors) if errors else "")
    return people, status


# --------------------------------------------------------------------------------------
# Source 1b - Wikipedia infoboxes and the company's official website (worldwide, no key)
# --------------------------------------------------------------------------------------
INTL_CACHE_S = 6 * 3600
MAX_WIKIS = 3
SITE_MAX_PAGES = 5
SITE_DELAY_S = 0.5
SITE_MAX_BYTES = 3 * 1024 * 1024
_INTL_CACHE: dict[str, tuple[float, list[dict], dict]] = {}

# Country (Wikidata P17) -> home-language Wikipedia, which usually has the most detailed infobox.
COUNTRY_LANG = {
    "Q183": "de", "Q40": "de", "Q39": "de", "Q142": "fr", "Q31": "nl", "Q55": "nl", "Q38": "it",
    "Q29": "es", "Q96": "es", "Q414": "es", "Q298": "es", "Q739": "es", "Q419": "es", "Q77": "es",
    "Q155": "pt", "Q45": "pt", "Q36": "pl", "Q34": "sv", "Q35": "da", "Q20": "no", "Q43": "tr",
}
LATIN_WIKIS = ["en", "fr", "de", "es", "pt", "it", "nl", "pl", "sv", "da", "no", "tr"]
# Names in these scripts cannot be matched with their Latin spelling, so they are a last resort.
OTHER_WIKIS = ["ja", "ko", "zh"]

_FOUNDER_LABEL_RE = re.compile(
    r"^(?:co-?)?(?:founders?|founded by|fondateurs?|fondatrices?|fondatore|fondatori|fondata da|grunder(?:in)?"
    r"|fundador(?:es|a|as)?|oprichters?|zalozyciel\w*|grundare|grundlaegger\w*|grunnlegger\w*|kurucu\w*)\b")
_PEOPLE_LABEL_RE = re.compile(
    r"^(?:key people|key person|leitung|direction|direction actuelle|directeurs?|dirigeants?|personnages?[ -]cles?"
    r"|personas clave|personas? importantes?|persone chiave|pessoas?[ -]chave|principais pessoas|sleutelfiguren"
    r"|nyckelpersoner|nokkelpersoner|noglepersoner|kluczowe osoby|onemli kisiler)$")
_CJK_FOUNDER = {fold(x) for x in ("創業者", "创办人", "創辦人", "创始人", "창립자", "설립자")}
_CJK_PEOPLE = {fold(x) for x in ("代表者", "핵심 인물", "경영진", "代表人物", "重要人物")}
_LABEL_IS_ROLE_RE = re.compile(
    r"^(?:ceo|chief \w+(?: \w+)? officer|chair(?:man|woman|person)?|president[ea]?|director(?:a)? \w+"
    r"|consejer[oa] delegad[oa]|amministratore delegato|vorstandsvorsitz\w*|geschaftsfuhr\w*|bestuursvoorzitter|pdg)$")
_BOARD_HEADER_RE = re.compile(
    r"^(?:vorstand|aufsichtsrat|geschaftsfuhrung|raad van \w+|board of directors|executive board|supervisory board"
    r"|consejo de administracion|consiglio di amministrazione)$")
_PARTICLES = {"von", "van", "de", "der", "den", "del", "della", "di", "da", "dos", "do", "das", "du", "la", "le",
              "el", "al", "bin", "ibn", "ter", "ten", "zu", "y", "e", "af", "av", "dalla", "des"}
_NOT_NAME_WORDS = set("""about us our team teams read more learn view profile profiles bio biography investor investors
relations news newsroom press contact careers career company corporate group governance leadership management
sustainability services service products product solutions home menu search history strategy privacy policy
terms cookie cookies sign login download annual report events media center centre global business office officer
industry technology technologies digital energy north south america europe asia africa india china pacific united states
kingdom middle east latin world people culture values mission vision innovation committee committees members member
board directors executive the and for with how why what who officers operating former vai profilo leggi scopri
voir profil mehr ver perfil saiba mais""".split())
_CJK_RE = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")


def looks_like_name(text: str) -> bool:
    """Conservative check that a short text is a person's name (Latin or CJK script)."""
    t = text.strip()
    if not 2 <= len(t) <= 48 or re.search(r"[\d@:/|!?&%€$]", t):
        return False
    if _CJK_RE.search(t):
        return len(t) <= 12 and tier_from_text(t) == 4 and department_from_text(t) is None
    words = t.replace(",", " ").split()
    if not 2 <= len(words) <= 6:
        return False
    for w in words:
        bare = w.strip(".'\"\u201c\u201d\u2018\u2019()-")
        if fold(bare) in _NOT_NAME_WORDS:
            return False
        if fold(bare) not in _PARTICLES and not bare[:1].isupper():
            return False
    return tier_from_text(t) == 4 and department_from_text(t) is None


def looks_like_role(text: str) -> bool:
    return (2 <= len(text) <= 130 and len(text.split()) <= 18 and not text.rstrip().endswith((".", "!", "?"))
            and tier_from_text(text) <= 3)


def cell_lines(cell) -> list[str]:
    """Text of an infobox cell, one entry per visual line (<br>, list items, blocks)."""
    out: list[str] = []

    def walk(node) -> None:
        if not isinstance(node.tag, str) or node.tag in ("style", "script", "sup"):
            return
        block = node.tag in ("br", "li", "div", "p", "ul", "ol", "tr", "td", "table")
        if block:
            out.append("\n")
        out.append(re.sub(r"\s+", " ", node.text or ""))
        for child in node:
            walk(child)
            out.append(re.sub(r"\s+", " ", child.tail or ""))
        if block:
            out.append("\n")

    walk(cell)
    lines: list[str] = []
    for line in "".join(out).replace("\uff08", " (").replace("\uff09", ") ").replace("\u200b", "").split("\n"):
        line = clean_text(line, 300)
        if not line:
            continue
        if lines and (line[0] in "(,;" or lines[-1].count("(") > lines[-1].count(")")):
            lines[-1] += " " + line  # "Ann Lee" / "(CEO)" on two lines
        else:
            lines.append(line)
    return lines


_CONJ_RE = re.compile(r"^(?:and|et|und|y|e|en|og|och|i|ve)\s+|\s+(?:and|et|und|y|e|en|og|och|i|ve)$", re.IGNORECASE)


def _peel_role(text: str) -> Optional[tuple[str, str]]:
    """'Ann Lee CEO' -> ('Ann Lee', 'CEO')."""
    words = text.split()
    for n in range(min(5, len(words) - 1), 1, -1):
        name, role = " ".join(words[:n]), " ".join(words[n:])
        if looks_like_name(name) and looks_like_role(role):
            return name, role
    return None


def split_people(line: str) -> list[tuple[str, str]]:
    """'A (CEO)', 'A, CEO', 'A, B, C' or 'A (CEO), B (CFO)' -> [(name, role)]."""
    out: list[tuple[str, str]] = []
    line = re.sub(r"\(\s*(?:[a-z]{2}|d)\s*\)", " ", line)  # interlanguage-link markers: "(en)"
    parts = [p.strip() for p in re.split(r"[,;]\s*(?![^()]*\))", line) if p.strip()]
    for part in parts:
        m = re.match(r"^([^()]+?)\s*\((.*)\)\s*$", part)
        name, role = (m.group(1), m.group(2)) if m else (part, "")
        name = _CONJ_RE.sub("", name).strip(" -\u2013")
        if looks_like_name(name):
            if re.fullmatch(r"\s*\d{4}\s*[-\u2013]\s*\d{4}\s*", role):
                continue  # "(2004-2010)": a past term
            role = re.sub(r"[,;]?\s*(?:since|depuis|seit|desde|dal|sinds)?\s*(?:[^\W\d]+\s+)?\d{4}\s*$", "", role)
            out.append((name, clean_text(role.strip(" ,;"), 160)))
        elif not out and not m and (peeled := _peel_role(name)):
            out.append(peeled)  # "Ann Lee CEO"
        elif out and not m and (out[-1][1] == "" or tier_from_text(part) <= 3):
            prev_name, prev_role = out[-1]
            out[-1] = (prev_name, clean_text(f"{prev_role}, {part}".strip(" ,"), 160))
    return out


def parse_infobox(page_html: str) -> list[tuple[str, str]]:
    """(name, role) pairs from the infobox of a Wikipedia page, whatever its language."""
    tree = lxml_html.fromstring(page_html)
    boxes = tree.xpath("//table[contains(@class,'infobox') or contains(@class,'sinottico') or contains(@id,'Infobox')]"
                       "|//div[contains(@class,'infobox')]//table")
    found: list[tuple[str, str]] = []
    for box in boxes[:3]:
        for tr in box.xpath(".//tr"):
            cells = tr.xpath("./th|./td")
            if len(cells) != 2:
                continue
            label = clean_text(cells[0].text_content(), 60)
            lab = re.sub(r"\((?:s|es|a|as|in|en)\)", "", fold(label)).strip(" :")
            if _FOUNDER_LABEL_RE.match(lab) or lab in _CJK_FOUNDER:
                default = "Founder"
            elif _PEOPLE_LABEL_RE.match(lab) or lab in _CJK_PEOPLE:
                default = ""
            elif _LABEL_IS_ROLE_RE.match(lab):
                default = label
            else:
                continue
            header = ""
            for line in cell_lines(cells[1]):
                if _BOARD_HEADER_RE.match(fold(line).strip(" :")):
                    header = line.strip(" :")
                    continue
                for name, role in split_people(line):
                    if default == "Founder":
                        role = "Founder"
                    elif header:
                        role = f"{role}, {header}" if role else header
                    found.append((name, role or default))
        if found:
            break
    return found


def wikipedia_langs(available: set[str], country_lang: str) -> list[str]:
    order = ["en"] + ([country_lang] if country_lang else []) + LATIN_WIKIS
    langs = [x for x in dict.fromkeys(order) if x in available]
    if langs:
        # English + home language is enough; take more only when one of them is missing.
        return langs[:2] if "en" in langs and country_lang in langs[:2] else langs[:MAX_WIKIS]
    return [x for x in OTHER_WIKIS if x in available][:1]


def fetch_wikipedia(links: dict[str, str], country_lang: str) -> tuple[list[dict], dict]:
    status: dict[str, Any] = {"ok": True, "count": 0, "langs": [], "message": ""}
    people: list[dict] = []
    for lang in wikipedia_langs(set(links), country_lang):
        title = links[lang]
        try:
            data = mediawiki_get(f"https://{lang}.wikipedia.org/w/api.php",
                                 {"action": "parse", "page": title, "prop": "text", "section": 0, "redirects": 1})
            pairs = parse_infobox(data["parse"]["text"]["*"])
        except SourceError as exc:
            status["ok"] = False
            status["message"] = str(exc)
            break  # rate-limited: do not insist
        except (requests.RequestException, ValueError, KeyError, TypeError, LxmlError):
            continue
        status["langs"].append(lang)
        page = f"https://{lang}.wikipedia.org/wiki/{quote(title.replace(' ', '_'))}"
        roles: dict[str, list[str]] = {}
        for name, role in pairs:
            if _FORMER_RE.match(fold(role)):
                continue
            known = roles.setdefault(name, [])
            if role and role not in known:
                known.append(role)
        people = merge_people(people, [
            make_person(name, " \u00b7 ".join(r), sources=["Wikipedia"], source_url=page,
                        department=None if r else EXECUTIVE, tier=None if r else 2,
                        snippet=f"Listed in the company infobox on {lang}.wikipedia.org"
                                + (f" as {', '.join(r)}." if r else "."))
            for name, r in roles.items()])
    status["count"] = len(people)
    if not status["message"]:
        status["message"] = f"{len(people)} people from Wikipedia ({', '.join(status['langs']) or 'no article'})."
    return people, status


_LEADER_LINK_RE = re.compile(
    r"leadership|executive-?(?:team|committee|board|profiles|management)|\bexecutives?\b"
    r"|management-?(?:team|board|profiles)|/management(?:[/.]|$)|board-?of-?(?:directors|management)|managing-?board"
    r"|our-?team|/team(?:[/.]|$)|vorstand|geschaeftsfuehrung|comite-?(?:executif|de-direction)|equipe-?dirigeante"
    r"|notre-?equipe|gouvernance|/direction(?:[/.]|$)|consejo-?de-?administracion|equipo-?directivo"
    r"|comite-?de-?direccion|diretoria|lideranca|liderazgo|consiglio-?di-?amministrazione|raad-?van-?bestuur"
    r"|bestuur(?:[/.]|$)|founders", re.IGNORECASE)
_ABOUT_LINK_RE = re.compile(
    r"about|/company(?:[/.]|$)|/corporate(?:[/.]|$)|governance|unternehmen|ueber-?uns|uber-?uns|qui-?sommes|a-?propos"
    r"|/groupe?(?:[/.]|$)|azienda|chi-?siamo|empresa|sobre|quienes-?somos|quem-?somos|over-?ons|who-?we-?are",
    re.IGNORECASE)
_LINK_EXCLUDE_RE = re.compile(
    r"risk|waste|onboarding|talent|career|job|news|press|blog|event|insight|stories|article|product|shop|support"
    r"|login|sign|cart|privacy|cookie|transactions|\.(?:pdf|jpe?g|png|zip|xlsx?|docx?)$", re.IGNORECASE)


def _is_public_host(host: str) -> bool:
    """False for loopback / private / link-local addresses: a public page must not send us to the LAN."""
    try:
        infos = socket.getaddrinfo(host, None)
    except (OSError, UnicodeError):
        return False
    return bool(infos) and all(ipaddress.ip_address(i[4][0].split("%")[0]).is_global for i in infos)


def fetch_page(url: str) -> tuple[str, bytes]:
    """GET a public web page (redirects re-checked, size-capped). Returns (final url, body)."""
    for _ in range(6):
        url = safe_http_url(url)
        if not url or not _is_public_host(_host(url)):
            raise SourceError("address not found or not allowed")
        with requests.get(url, headers={"User-Agent": USER_AGENT, "Accept-Language": "en,*;q=0.5"},
                          timeout=10, stream=True, allow_redirects=False) as r:
            if r.is_redirect:
                url = urljoin(url, r.headers["location"])
                continue
            if r.status_code != 200:
                raise SourceError(f"HTTP {r.status_code}")
            body = b""
            for chunk in r.iter_content(65536):
                body += chunk
                if len(body) > SITE_MAX_BYTES:
                    break
            return url, body
    raise SourceError("too many redirects")


def _site_key(url: str) -> str:
    """Rough registrable domain: about.acme.fr -> acme.fr, www.acme.co.uk -> acme.co.uk."""
    labels = _host(url).split(".")
    n = 3 if len(labels) > 2 and len(labels[-1]) == 2 and labels[-2] in ("co", "com", "org", "net", "ac") else 2
    return ".".join(labels[-n:])


def site_links(tree, base: str) -> tuple[list[str], list[str]]:
    """Same-site links that look like (leadership pages, 'about' pages), shortest paths first."""
    leaders: dict[str, None] = {}
    abouts: dict[str, None] = {}
    here = base.split("?")[0].rstrip("/")
    for a in tree.xpath("//a[@href]"):
        try:
            url = urljoin(base, a.get("href").strip()).split("#")[0].split("?")[0]
            p = urlparse(url)
            same = _site_key(url) == _site_key(base)
        except ValueError:
            continue
        if not same or p.scheme not in ("http", "https") or url.rstrip("/") == here:
            continue
        path = fold(unquote(p.path))
        if _LINK_EXCLUDE_RE.search(path):
            continue
        if _LEADER_LINK_RE.search(path):
            leaders[url] = None
        elif _ABOUT_LINK_RE.search(p.netloc + path):
            abouts[url] = None

    def depth(url: str) -> tuple[int, int]:
        return urlparse(url).path.rstrip("/").count("/"), len(url)

    return sorted(leaders, key=depth), sorted(abouts, key=depth)


def _json_ld_people(tree) -> list[dict]:
    out: list[dict] = []

    def walk(node: Any, depth: int = 0) -> None:
        if depth > 12:
            return
        if isinstance(node, list):
            for x in node:
                walk(x, depth + 1)
        elif isinstance(node, dict):
            kinds = node.get("@type")
            kinds = kinds if isinstance(kinds, list) else [kinds]
            if "Person" in kinds and isinstance(node.get("name"), str) and isinstance(node.get("jobTitle"), str):
                img = node.get("image")
                img = img.get("url") if isinstance(img, dict) else img
                out.append({"name": node["name"], "role": node["jobTitle"], "photo": img if isinstance(img, str) else ""})
            for v in node.values():
                if isinstance(v, (dict, list)):
                    walk(v, depth + 1)

    for script in tree.xpath("//script[@type='application/ld+json']/text()"):
        try:
            walk(json.loads(script))
        except ValueError:
            continue
    return out


def _page_text(body: bytes) -> str:
    m = re.search(rb"<meta[^>]+charset=[\"']?([\w-]+)", body[:4096], re.IGNORECASE)
    charset = m.group(1).decode("ascii", "ignore") if m else "utf-8"
    try:
        text = body.decode(charset, errors="replace")
    except LookupError:
        text = body.decode("utf-8", errors="replace")
    return re.sub(r"^\s*<\?xml[^>]*\?>", "", text)


_TEXT_BLOCKS = {"p", "h1", "h2", "h3", "h4", "h5", "h6", "li", "td", "th", "dt", "dd", "span", "a", "strong", "b",
                "div", "figcaption", "em", "label", "button"}


_BOARD_TITLE_RE = re.compile(r"^(?:our |the )?(?:board of directors|supervisory board|aufsichtsrat"
                             r"|consejo de administracion|consiglio di amministrazione|conseil d.administration)\W*$")
_FORMER_RE = re.compile(r"^(?:former|formerly|ex|retired|ancien\w*|ehemalig\w*|past)(?!\w)")
_BOARD_ROLE_RE = re.compile(r"(?<!\w)(?:chair\w*|directors?|board|president[ea]?|consiglier\w*|consejer\w*"
                            r"|administrat\w*|mitglied)(?!\w)")


def _page_role(role: str, in_board_section: bool) -> str:
    """Title held in this company, or '' if the text is about a past job."""
    r = fold(role)
    if in_board_section:
        # "Executive Chair" is a seat on this board; "President and CEO Acme Foundation" is not.
        outside = _FORMER_RE.match(r) or not _BOARD_ROLE_RE.search(r) or re.search(r"president and ceo \w", r)
        return "Board Member" if outside else role
    return "" if _FORMER_RE.match(r) else role


def parse_people_page(body: bytes, base: str) -> tuple[list[dict], Any]:
    """People of a leadership page: JSON-LD, else cards holding exactly one name and a job title.

    A card with several names is ambiguous (whose title is it?) and is ignored.
    """
    tree = lxml_html.fromstring(_page_text(body))
    links_tree = lxml_html.fromstring(_page_text(body))  # links are often in <nav>/<footer>, removed below
    people = _json_ld_people(tree)
    if people:
        return people, links_tree
    for bad in tree.xpath("//script|//style|//noscript|//svg|//nav|//footer|//form|//template"):
        if bad.getparent() is not None:
            bad.drop_tree()

    texts: dict[Any, str] = {}
    names: dict[Any, str] = {}
    board_nodes: set[Any] = set()
    in_board = False
    for node in tree.iter():  # document order: outer elements first
        if node.tag in ("h1", "h2", "h3"):
            title = fold(clean_text(node.text_content(), 80))
            if node.tag != "h3" or _BOARD_TITLE_RE.search(title):
                in_board = bool(_BOARD_TITLE_RE.search(title))
        if not isinstance(node.tag, str) or node.tag not in _TEXT_BLOCKS:
            continue
        t = clean_text(" ".join(node.itertext()), 200)
        if not t or len(t) > 130:
            continue
        texts[node] = t
        if looks_like_name(t) and not any(a in names for a in node.iterancestors()):
            names[node] = t
            if in_board:
                board_nodes.add(node)

    for node, name in names.items():
        own = set(node.iterdescendants()) | {node}
        card = node.getparent()
        for _ in range(5):
            if card is None or card.tag in ("body", "html", "main"):
                break
            if len({fold(names[d]) for d in card.iterdescendants() if d in names}) > 1:
                break
            role = next((texts[d] for d in card.iterdescendants()
                         if d in texts and d not in own and fold(name) not in fold(texts[d])
                         and looks_like_role(texts[d])), "")
            if role:
                role = _page_role(role, node in board_nodes)
                if not role:
                    break
                imgs: list[str] = []
                for _ in range(4):
                    imgs = [i.get("src") for i in card.xpath(".//img[@src]") if not i.get("src").startswith("data:")]
                    up = card.getparent()
                    if imgs or up is None or len({fold(names[d]) for d in up.iterdescendants() if d in names}) > 1:
                        break
                    card = up
                people.append({"name": name, "role": role, "photo": urljoin(base, imgs[0]) if len(imgs) == 1 else ""})
                break
            card = card.getparent()
    # One isolated match is more likely a coincidence (quote, news teaser) than a leadership page.
    return (people if len({fold(p["name"]) for p in people}) >= 2 else []), links_tree


def fetch_website(site: str) -> tuple[list[dict], dict]:
    """Read the leadership page(s) of the official website: few pages, polite, robots.txt respected."""
    status: dict[str, Any] = {"ok": False, "count": 0, "url": site, "pages": [], "message": ""}
    robots: dict[str, RobotFileParser] = {}

    def allowed(url: str) -> bool:
        p = urlparse(url)
        origin = f"{p.scheme}://{p.netloc}"
        if origin not in robots:
            rp = RobotFileParser()
            try:
                rp.parse(fetch_page(origin + "/robots.txt")[1].decode("utf-8", "replace").splitlines())
            except (SourceError, requests.RequestException):
                rp.parse([])  # no readable robots.txt: no restriction
            robots[origin] = rp
        return robots[origin].can_fetch("OrgFinder", url)

    people: list[dict] = []
    visited: set[str] = set()
    errors: list[str] = []
    is_leader_url = bool(_LEADER_LINK_RE.search(urlparse(site).path))
    leaders, abouts = ([site], []) if is_leader_url else ([], [site])
    while (leaders or abouts) and len(visited) < SITE_MAX_PAGES:
        is_leader = bool(leaders)
        url = leaders.pop(0) if leaders else abouts.pop(0)
        if url in visited:
            continue
        if visited:
            time.sleep(SITE_DELAY_S)
        visited.add(url)
        try:
            if not allowed(url):
                errors.append("robots.txt does not allow it")
                continue
            final, body = fetch_page(url)
            found, tree = parse_people_page(body, final)
        except SourceError as exc:
            errors.append(str(exc))
            continue
        except (requests.RequestException, ValueError, LxmlError) as exc:
            errors.append(type(exc).__name__)
            continue
        status["ok"] = True
        if is_leader and found:
            status["pages"].append(final)
            people = merge_people(people, [
                make_person(p["name"], p["role"], sources=["Website"], photo=p["photo"], source_url=final,
                            snippet=f"Listed on the company website as {p['role']}.") for p in found])
            if len(status["pages"]) >= 2:
                break
        if not people:
            more_leaders, more_abouts = site_links(tree, final)
            leaders += [u for u in more_leaders if u not in visited and u not in leaders]
            abouts += [u for u in more_abouts[:3] if u not in visited and u not in abouts]
        else:
            abouts = []
    status["count"] = len(people)
    if people:
        status["message"] = f"{len(people)} people from the company website."
    elif status["ok"]:
        status["message"] = "No readable leadership page found on the company website."
    else:
        status["message"] = f"The company website could not be read ({errors[0] if errors else 'no answer'})."
    return people, status


def _headcount(claims: list[dict]) -> Optional[dict]:
    """Most recent 'number of employees' (P1128) of a company."""
    best = None
    for cl in claims:
        try:
            count = int(float(cl["mainsnak"]["datavalue"]["value"]["amount"]))
            when = cl.get("qualifiers", {}).get("P585", [{}])[0].get("datavalue", {}).get("value", {}).get("time", "")
        except (KeyError, TypeError, ValueError, IndexError):
            continue
        year = when[1:5] if when[1:5].isdigit() else ""
        if cl.get("rank") != "deprecated" and count > 0 and (best is None or year >= best["year"]):
            best = {"count": count, "year": year}
    return best


def company_links(qid: str) -> tuple[dict[str, str], str, str, Optional[dict]]:
    """(Wikipedia titles by language, home language, official website, headcount) of a company."""
    ent = wikidata_api({"action": "wbgetentities", "ids": qid, "props": "sitelinks|claims"})["entities"][qid]
    sitelinks = ent.get("sitelinks") or {}
    links = {lang: sitelinks[f"{lang}wiki"]["title"] for lang in LATIN_WIKIS + OTHER_WIKIS if f"{lang}wiki" in sitelinks}

    def values(prop: str) -> list[Any]:
        claims = [c for c in (ent.get("claims") or {}).get(prop, [])
                  if c.get("rank") != "deprecated" and "P582" not in c.get("qualifiers", {})
                  and "datavalue" in c.get("mainsnak", {})]
        preferred = [c for c in claims if c.get("rank") == "preferred"]
        return [c["mainsnak"]["datavalue"]["value"] for c in preferred or claims]

    lang = next((COUNTRY_LANG[v["id"]] for v in values("P17") if v.get("id") in COUNTRY_LANG), "")
    sites = sorted((u for u in map(safe_http_url, values("P856")) if u), key=len)
    return links, lang, sites[0] if sites else "", _headcount((ent.get("claims") or {}).get("P1128", []))


def fetch_public_pages(qid: str) -> tuple[list[dict], dict]:
    """Wikipedia + official website for a Wikidata company, cached in memory for a few hours."""
    cached = _INTL_CACHE.get(qid)
    if cached and time.monotonic() - cached[0] < INTL_CACHE_S:
        return cached[1], cached[2]
    blank = {"ok": True, "count": 0, "message": ""}
    try:
        links, lang, site, headcount = company_links(qid)
    except (SourceError, requests.RequestException, ValueError, KeyError, TypeError) as exc:
        msg = str(exc) if isinstance(exc, SourceError) else "Wikidata did not return the company's links."
        return [], {"wikipedia": {**blank, "ok": False, "message": msg}, "website": dict(blank)}
    with ThreadPoolExecutor(2) as pool:  # different servers: one sequential worker each
        wiki_job = pool.submit(fetch_wikipedia, links, lang)
        site_job = pool.submit(fetch_website, site) if site else None
        wiki_people, wiki_status = wiki_job.result()
        site_people, site_status = site_job.result() if site_job else (
            [], {**blank, "message": "Wikidata has no website for this company."})
    # The website comes first: its titles are the company's own and the most current.
    people = merge_people(site_people, wiki_people)
    status = {"wikipedia": wiki_status, "website": site_status, "headcount": headcount}
    if wiki_status["ok"]:
        _INTL_CACHE[qid] = (time.monotonic(), people, status)
    return people, status


# --------------------------------------------------------------------------------------
# Source 2 - web search for public LinkedIn profiles
#   * SearXNG (local, optional, JSON API)       -> source "SearXNG"
#   * built-in search via the `ddgs` library    -> source "Web"  (no install, no Docker)
# --------------------------------------------------------------------------------------
try:
    from ddgs import DDGS
    from ddgs.exceptions import DDGSException, RatelimitException, TimeoutException
    DDGS_AVAILABLE = True
except Exception:  # pragma: no cover - optional dependency
    DDGS_AVAILABLE = False

SEARCH_PROVIDERS = ("auto", "searxng", "builtin", "off")
# One keyword per query: long "(A OR B OR C...)" groups make engines return mostly unrelated people.
# The standard search uses the first keywords of each list, the deep search uses them all.
SEARCH_SEGMENTS: list[tuple[str, list[str]]] = [
    (EXECUTIVE, ["CEO", "director", "founder", "vice president", "chief officer", "head of", "directeur",
                 "président", "board member"]),
    (ENGINEERING, ["engineer", "developer", "data", "architect", "IT", "ingénieur", "développeur", "security",
                   "technicien", "infrastructure"]),
    (PRODUCT, ["product manager", "designer", "product owner", "UX", "project manager", "chef de produit",
               "chef de projet"]),
    (SALES, ["sales", "marketing", "account manager", "business development", "communication", "commercial",
             "customer success", "customer support", "partnerships"]),
    (PEOPLE, ["recruiter", "human resources", "talent", "people", "ressources humaines", "recrutement"]),
    (FINANCE, ["finance", "legal", "accountant", "controller", "compliance", "juriste", "comptable", "procurement"]),
    (OTHER, ["manager", "operations", "consultant", "intern", "assistant", "responsable"]),
]
# keywords per department, result pages, query cap
SEARCH_DEPTHS = {"standard": (2, SEARCH_PAGES, 28), "deep": (99, (1, 2, 3, 4, 5), 150)}
MAX_EMPTY_IN_A_ROW = 6
SEARCH_BUDGET_S = {"standard": 120, "deep": 300}  # keep what was found when engines are slow

_LINKEDIN_SUFFIX_RE = re.compile(r"\s*[|\-\u2013\u2014\u00b7]\s*LinkedIn\b.*$", re.IGNORECASE)
# Some engines return a wrapper row whose title/snippet is several results glued together
# ("Ann Lee - CFO | LinkedInBob Ray - ...", "CEO of Acme in North ...Bob Ray - ...").
_GLUED_TITLE_RE = re.compile(r"(?:(?<=LinkedIn)|(?<=\.\.\.)|(?<=\u2026))(?=[^\W\d_]).*$")
_TITLE_SPLIT_RE = re.compile(r"\s+[-\u2013\u2014|\u00b7]\s+")


class SearchUnavailable(Exception):
    """The engine cannot be reached. Fatal only if no query has succeeded yet."""


class SearchFatal(Exception):
    """Stop querying this engine (misconfigured, rate-limited...)."""


class SearchTransient(Exception):
    """One query failed; try the next one."""


def searxng_endpoint(base_url: Any) -> str:
    url = safe_http_url(base_url)
    if not url:
        raise ValueError("SearXNG URL must start with http:// or https://")
    url = url.split("?", 1)[0].rstrip("/")
    if url.endswith("/search"):
        url = url[: -len("/search")]
    return url + "/search"


_EMPLOYER_RE = re.compile(r"(?:(?<!\w)(?:at|chez|bei|presso)\s+|@\s*)(\S.*)$", re.IGNORECASE)
_EXPERIENCE_LABELS = r"(?:experience|berufserfahrung|experiencia|esperienza|experiencia laboral|ervaring)"
_PLACE_RE = re.compile(
    r"(?<!\w)(?:area|metropolitan|region|peripherie|ile-de-france|greater \w+|france|germany|deutschland|allemagne"
    r"|united kingdom|royaume-uni|united states|etats-unis|spain|espana|espagne|italy|italia|italie|portugal"
    r"|netherlands|nederland|pays-bas|belgium|belgique|switzerland|suisse|schweiz|austria|osterreich|poland|polska"
    r"|sweden|denmark|norway|finland|ireland|india|china|japan|singapore|brazil|brasil|mexico|argentina|colombia"
    r"|chile|canada|australia|kenya|nigeria|south africa|morocco|maroc|tunisia|tunisie|algeria|turkey|israel"
    r"|united arab emirates|dubai|hong kong|korea|indonesia|malaysia|vietnam|philippines|thailand)(?!\w)")


def _works_at(core: str, content: str) -> bool:
    """The snippet explicitly places the person in this company ('Experience: Acme', 'at Acme')."""
    c = re.escape(core)
    return bool(re.search(rf"(?:{_EXPERIENCE_LABELS}\s*:\s*|(?<!\w)(?:at|chez|bei|presso)\s+|@\s*){c}(?!\w)",
                          fold(content)))


def _mentions_company(core: str, name: str, text: str) -> bool:
    """The company appears as a whole word in the text, outside the person's own name.

    Someone called 'Yneos Benites' (or whose profile URL is /in/yneos-...) is not an employee of Yneos.
    """
    f = fold(text)
    folded_name = fold(name).strip()
    if folded_name:
        f = f.replace(folded_name, " ")
    return bool(re.search(rf"(?<!\w){re.escape(core)}(?!\w)", f))


def clean_role(role: str, core: str) -> str:
    """'Sales Upsell chez Acme' / 'Legal Counsel Acme' / 'Data Engineer @Acme ...' -> the bare title."""
    c = re.escape(core)
    out = role
    if core in fold(role) and len(fold(role)) == len(role):  # same length: positions match
        f = fold(role)
        m = re.search(rf"[\s,|(-]*(?:(?<!\w)(?:at|chez|bei|presso|en|in)\s+|@\s*){c}(?!\w).*$", f) \
            or re.search(rf"[\s,|(-]*(?:(?<!\w)(?:of|de|von|di|for)\s+)?{c}\W*$", f)
        if m and m.start() >= 2:
            out = role[:m.start()]
    if out == role:
        out = re.sub(r"\s+(?:at|chez|@|bei|presso|en|in)\s+.*$", "", role, flags=re.IGNORECASE)
        out = re.sub(rf"\s+(?:of|de|von|di|for)\s+{c}\W*$", "", out, flags=re.IGNORECASE)
    out = re.sub(r"\s*\([^)]*$", "", out)  # "(AI ..." cut by the search engine
    out = re.sub(r"\s*(?:\.\.\.|\u2026)\s*$", "", out).strip(" \u200f\u200e,|-\u2013")
    return out if len(out) >= 2 else ""


def _is_not_a_role(role: str, content: str) -> bool:
    """Places ('Paris, France') and sentences ('Three weeks ago, I ...') that engines put after the name."""
    r = fold(role)
    if re.search(r"(?<!\w)(?:i|i'm|we|je|j'ai|nous|ich|wir)(?!\w)", r) or len(r.split()) > 14:
        return True
    return tier_from_text(r) == 4 and department_from_text(r) is None and bool(_PLACE_RE.search(r))


def role_from_snippet(content: str, core: str) -> str:
    """First title-like part of the snippet: 'Data Engineer at Acme \u00b7 Experience: ...'."""
    for part in re.split(r"\s+\u00b7\s+|\s\|\s", content)[:3]:
        if re.match(r"^[^:]{3,25}\s?:\s", part):
            continue  # "Education: ...", "Formation : ...", "Location: ..."
        part = re.sub(r"^(?:as an?|currently|en tant que|als)\s+", "", part.strip(), flags=re.IGNORECASE)
        m = re.match(r"^(.{3,80}?)\s*(?:(?<!\w)(?:at|chez|bei|presso)\s+|@\s*)", part, re.IGNORECASE)
        title = clean_role(m.group(1) if m else part, core)
        if 2 <= len(title) <= 80 and len(title.split()) <= 9 and not title.endswith((".", "!", "?")) \
                and not _is_not_a_role(title, "") and (tier_from_text(title) < 4 or department_from_text(title)):
            return title
    return ""


def parse_linkedin_result(item: dict, company: str, dept_hint: str, source: str) -> Optional[dict]:
    url = canonical_profile_url(item.get("url", ""))
    if not is_linkedin_profile(url):
        return None
    raw_title = clean_text(item.get("title", ""), 300)
    content = clean_text(item.get("content", ""), 1000)
    first_title = _GLUED_TITLE_RE.sub("", raw_title)
    if first_title != raw_title:
        # Only the first title belongs to this URL; the snippet mixes several people, so drop it.
        raw_title, content = first_title, ""
    core = company_core(company)
    title = _LINKEDIN_SUFFIX_RE.sub("", raw_title).strip()
    parts = [p.strip() for p in _TITLE_SPLIT_RE.split(title) if p.strip()]
    if not parts:
        return None
    name = parts[0]
    if len(name) > 80 or "linkedin" in fold(name):
        return None
    if not _mentions_company(core, name, " ".join(parts[1:]) + " " + content):
        return None  # result is not about this company
    rest = [p for p in parts[1:] if company_core(p) != core]
    role = rest[0] if rest else ""
    employer = _EMPLOYER_RE.search(role)
    if employer and core not in fold(role) and not employer.group(1).startswith((".", "\u2026")):
        # "MBA Candidate at MIT": only keep the person if the snippet says they work here.
        if not _works_at(core, content):
            return None
        role = ""
    role = clean_role(role, core)
    if not role or _is_not_a_role(role, content):
        role = role_from_snippet(content, core)

    photo = item.get("thumbnail") or item.get("img_src") or ""
    person = make_person(name, role, sources=[source], photo=photo, url=url, snippet=content)
    if person and person["department"] == OTHER:
        person["department"] = dept_hint
    return person


def searxng_search_fn(base_url: str):
    """Return search(query, page) -> list of {url, title, content, thumbnail} for a SearXNG instance."""
    endpoint = searxng_endpoint(base_url)
    unresponsive: set[str] = set()

    def search(query: str, page: int) -> list[dict]:
        try:
            r = HTTP.get(endpoint, params={"q": query, "format": "json", "pageno": page,
                                           "language": "all", "safesearch": 0}, timeout=20)
        except requests.Timeout as exc:
            raise SearchUnavailable(f"SearXNG at {base_url} did not answer in time.") from exc
        except requests.ConnectionError as exc:
            raise SearchUnavailable(f"SearXNG is not reachable at {base_url}.") from exc
        except requests.RequestException as exc:
            raise SearchTransient(str(exc)) from exc
        if r.status_code == 403:
            raise SearchFatal("SearXNG refused the JSON format (HTTP 403): add 'json' to search.formats "
                              "in searxng/settings.yml and restart it.")
        if r.status_code == 429:
            raise SearchFatal("SearXNG's limiter blocked the requests (HTTP 429): set server.limiter: false.")
        if r.status_code != 200:
            raise SearchTransient(f"HTTP {r.status_code}")
        try:
            data = r.json()
        except ValueError as exc:
            raise SearchFatal("SearXNG did not return JSON - is this URL really a SearXNG instance?") from exc
        for eng in data.get("unresponsive_engines", []) or []:
            if isinstance(eng, (list, tuple)) and eng:
                unresponsive.add(str(eng[0]))
        return data.get("results", []) or []

    search.unresponsive = unresponsive  # type: ignore[attr-defined]
    return search


def builtin_search_fn():
    """Return search(query, page) backed by the `ddgs` metasearch library (no server needed)."""
    client = DDGS(timeout=10)

    def search(query: str, page: int) -> list[dict]:
        try:
            rows = client.text(query, region=SEARCH_REGION, safesearch="off", max_results=20,
                               page=page, backend=SEARCH_BACKENDS)
        except RatelimitException as exc:
            raise SearchFatal("The built-in web search is being rate-limited by the search engines. "
                              "Wait a few minutes, or run SearXNG.") from exc
        except TimeoutException as exc:
            raise SearchTransient("timeout") from exc
        except DDGSException as exc:
            if "no results" in str(exc).lower():
                return []
            raise SearchUnavailable(f"Built-in web search failed ({exc}).") from exc
        except Exception as exc:  # network stack errors from the HTTP client
            raise SearchUnavailable(f"Built-in web search failed ({type(exc).__name__}).") from exc
        return [{"url": r.get("href", ""), "title": r.get("title", ""), "content": r.get("body", "")}
                for r in rows or []]

    search.unresponsive = set()  # type: ignore[attr-defined]
    return search


def collect_profiles(company: str, search, source: str, delay: float, max_misses: int = 0,
                     depth: str = "standard") -> tuple[list[dict], dict]:
    """One query per role keyword, polite delay, dedup by clean profile URL.

    Page 1 of every keyword comes first, so an early stop still covers all departments. The next page
    is only read if the previous one brought someone new. With max_misses > 0, give up after that many
    misses in a row (an error, or an empty answer while nothing has been found yet).
    """
    company_q = company.replace('"', " ").strip()
    info = {"queries": 0, "rows": 0, "errors": 0, "answered": False, "stopped": "", "dry": False}
    people: list[dict] = []
    seen: set[str] = set()
    per_dept, pages, max_queries = SEARCH_DEPTHS[depth]
    # Round-robin over departments: CEO, engineer, product manager..., then director, developer...
    active = [(dept, kws[i]) for i in range(per_dept if per_dept < 99 else max(len(k) for _, k in SEARCH_SEGMENTS))
              for dept, kws in SEARCH_SEGMENTS if i < len(kws)]
    first = True
    misses = empties = 0
    deadline = time.monotonic() + SEARCH_BUDGET_S[depth]
    for page in pages:
        productive = []
        for dept, keyword in active:
            if max_misses and misses >= max_misses:
                info["stopped"] = f"{misses} queries in a row failed."
                return people, info
            if time.monotonic() > deadline:
                info["stopped"] = f"time limit of {SEARCH_BUDGET_S[depth]} s reached."
                return people, info
            if info["queries"] + info["errors"] >= max_queries:
                return people, info
            if empties >= MAX_EMPTY_IN_A_ROW:
                info["dry"] = True
                return people, info
            if not first:
                time.sleep(delay)
            first = False
            try:
                results = search(f'site:linkedin.com/in/ "{company_q}" {keyword}', page)
            except SearchUnavailable as exc:
                if not info["answered"]:
                    info["stopped"] = str(exc)
                    return people, info
                info["errors"] += 1
                misses += 1
                continue
            except SearchFatal as exc:
                info["stopped"] = str(exc)
                return people, info
            except SearchTransient:
                info["errors"] += 1
                misses += 1
                continue
            info["queries"] += 1
            info["answered"] = True
            info["rows"] += len(results)
            misses = 0 if info["rows"] else misses + 1
            empties = 0 if results else empties + 1
            before = len(people)
            for item in results:
                person = parse_linkedin_result(item, company, dept, source)
                if person and url_key(person["url"]) not in seen:
                    seen.add(url_key(person["url"]))
                    people.append(person)
            if len(people) > before:
                productive.append((dept, keyword))
        active = productive
    return people, info


_SEARCH_CACHE: dict[tuple[str, str, str], tuple[float, list[dict], dict]] = {}


def cached_profiles(company: str, search_fn, source: str, delay: float, max_misses: int,
                    depth: str, engine: str = "") -> tuple[list[dict], dict, set]:
    """collect_profiles() that reuses a recent complete search instead of querying the engines again."""
    key = (engine or source, depth, fold(company).strip())
    hit = _SEARCH_CACHE.get(key)
    if hit and time.monotonic() - hit[0] < SEARCH_CACHE_S:
        return hit[1], {**hit[2], "reused": True}, set()
    search = search_fn()
    people, info = collect_profiles(company, search, source, delay, max_misses, depth)
    if people and not info["stopped"] and not info["errors"] and not info["dry"]:
        _SEARCH_CACHE[key] = (time.monotonic(), people, info)
    return people, info, search.unresponsive


def run_web_search(company: str, provider: str, searxng_url: Optional[str],
                   depth: str = "standard") -> tuple[list[dict], dict]:
    """Pick the engine: SearXNG if requested/available, otherwise the built-in search."""
    status: dict[str, Any] = {"enabled": provider != "off", "requested": provider, "provider": None,
                              "ok": False, "queries": 0, "count": 0, "fallback": "", "message": ""}
    if provider == "off":
        status["message"] = "Web search is off - the other sources still work."
        return [], status

    if provider in ("auto", "searxng"):
        url = (searxng_url or "").strip()
        reason = ""
        if not url:
            reason = "no SearXNG URL set"
        else:
            try:
                search = searxng_search_fn(url)
            except ValueError as exc:
                search, reason = None, str(exc)
            if search is not None:
                people, info, unresponsive = cached_profiles(
                    company, lambda: search, "SearXNG", SEARXNG_DELAY_S, 0, depth, engine=url)
                if info["answered"] or provider == "searxng":
                    return people, _search_status(status, "searxng", people, info, unresponsive)
                reason = info["stopped"]
        if provider == "searxng":
            status["message"] = f"SearXNG unavailable: {reason}"
            return [], status
        status["fallback"] = reason

    if not DDGS_AVAILABLE:
        status["message"] = ("Built-in web search needs the 'ddgs' package (pip install ddgs). "
                             + (f"SearXNG: {status['fallback']}" if status["fallback"] else ""))
        return [], status
    people, info, unresponsive = cached_profiles(
        company, builtin_search_fn, "Web", BUILTIN_DELAY_S, BUILTIN_MAX_MISSES, depth)
    return people, _search_status(status, "builtin", people, info, unresponsive)


def _search_status(status: dict, provider: str, people: list[dict], info: dict, unresponsive: set) -> dict:
    label = "SearXNG" if provider == "searxng" else "Built-in web search"
    # ddgs reports blocked engines (captcha, HTTP 403/429) as "no results": zero rows for every query
    # almost always means "blocked", so don't present it as a successful search.
    blocked = provider == "builtin" and info["answered"] and not info["rows"]
    status.update(provider=provider, queries=info["queries"], count=len(people),
                  ok=info["answered"] and bool(people))
    parts = []
    if status["fallback"]:
        parts.append(f"SearXNG not used ({status['fallback'].rstrip('.')}) - switched to the built-in web search.")
    if blocked:
        parts.append(f"{label}: no engine returned any result for {info['queries']} queries. They are most likely "
                     "blocking automated searches from your network, so this does not mean there are no profiles. "
                     "Wait a few hours before retrying, or import a CSV.")
    elif info["answered"]:
        parts.append(f"{label}: {len(people)} profiles from {info['queries']} queries.")
        if info["stopped"]:
            parts.append(f"Stopped early: {info['stopped']}")
        elif not people and unresponsive:
            parts.append("Upstream engines did not answer (" + ", ".join(sorted(unresponsive)) +
                         ") - they may be rate-limiting your IP; retry later.")
        elif info["errors"]:
            parts.append(f"{info['errors']} query(ies) failed.")
        elif info["dry"]:
            parts.append(f"The last {MAX_EMPTY_IN_A_ROW} queries returned nothing: either there is nothing more to "
                         "find, or the engines are limiting your requests.")
        if info.get("reused"):
            parts.append("(Reused from a recent search.)")
    else:
        parts.append(info["stopped"] or f"{label} returned errors for every query.")
    status["message"] = " ".join(parts)
    return status


# --------------------------------------------------------------------------------------
# Source 3 - CSV / JSON import
# --------------------------------------------------------------------------------------
FIELD_ALIASES: dict[str, list[str]] = {
    "name": ["name", "fullname", "nom", "nomcomplet", "employee", "employeename", "person", "displayname"],
    "first": ["firstname", "prenom", "givenname"],
    "last": ["lastname", "surname", "nomdefamille", "familyname"],
    "role": ["role", "title", "jobtitle", "position", "poste", "titre", "fonction", "intitule",
             "intituledeposte", "job"],
    "department": ["department", "dept", "departement", "service", "team", "equipe", "division", "pole"],
    "seniority": ["seniority", "tier", "level", "niveau", "seniorite", "grade"],
    "url": ["url", "profileurl", "profile", "linkedin", "linkedinurl", "link", "lien"],
    "wikidata_url": ["wikidataurl", "wikidata"],
    "source_url": ["sourceurl"],
    "photo": ["photo", "photourl", "image", "imageurl", "avatar", "picture", "pictureurl", "img"],
    "snippet": ["snippet", "bio", "summary", "description", "about"],
    "email": ["email", "mail", "emailaddress", "courriel", "adressemail", "workemail"],
    "notes": ["notes", "note", "comment", "comments", "commentaire", "commentaires", "remarques"],
    "sources": ["sources", "source"],
}
_ALIAS_LOOKUP = {alias: field for field, aliases in FIELD_ALIASES.items() for alias in aliases}


def _norm_header(h: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", fold(h))


def _normalise_row(row: dict) -> dict:
    out: dict[str, str] = {}
    for key, value in row.items():
        if key is None:
            continue
        field = _ALIAS_LOOKUP.get(_norm_header(key))
        if not field or field in out:
            continue
        if isinstance(value, list):
            value = ";".join(str(v) for v in value)
        out[field] = "" if value is None else str(value)
    return out


def decode_upload(raw: bytes) -> str:
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def read_csv_rows(text: str) -> list[dict]:
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
        delimiter = dialect.delimiter
    except csv.Error:
        delimiter = ";" if sample.count(";") > sample.count(",") else ","
    return list(csv.DictReader(io.StringIO(text), delimiter=delimiter))


def read_json_rows(text: str) -> list[dict]:
    data = json.loads(text)
    if isinstance(data, dict):
        for key in ("people", "employees", "members", "data", "items", "results"):
            if isinstance(data.get(key), list):
                data = data[key]
                break
        else:
            data = [data]
    if not isinstance(data, list):
        raise ValueError("JSON must be a list of people or an object with a 'people' list.")
    return [row for row in data if isinstance(row, dict)]


def rows_to_people(rows: list[dict], source_label: str) -> tuple[list[dict], int]:
    people, skipped = [], 0
    for raw in rows:
        row = _normalise_row(raw)
        name = row.get("name") or " ".join(x for x in (row.get("first", ""), row.get("last", "")) if x)
        sources = [s for s in re.split(r"[;,|]", row.get("sources", "")) if s.strip() in KNOWN_SOURCES]
        person = make_person(
            name, row.get("role", ""), sources=[s.strip() for s in sources] or [source_label],
            department=row.get("department") or None, tier=parse_tier(row.get("seniority")),
            photo=row.get("photo", ""), url=row.get("url", ""),
            wikidata_url=row.get("wikidata_url", ""), source_url=row.get("source_url", ""), snippet=row.get("snippet", ""),
            email=row.get("email", ""), notes=row.get("notes", ""),
        )
        if person:
            people.append(person)
        else:
            skipped += 1
    return people, skipped


# --------------------------------------------------------------------------------------
# API
# --------------------------------------------------------------------------------------
class MapRequest(BaseModel):
    company: str = Field(..., min_length=1, max_length=300)
    search_provider: str = Field("auto", pattern="^(auto|searxng|builtin|off)$")
    searxng_url: Optional[str] = Field(DEFAULT_SEARXNG_URL, max_length=500)
    search_depth: str = Field("standard", pattern="^(standard|deep)$")
    current: list[dict[str, Any]] = Field(default_factory=list)


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(os.path.join(STATIC_DIR, "index.html"))


class ClassifyRequest(BaseModel):
    role: str = Field("", max_length=300)


@app.post("/api/classify")
def classify(req: ClassifyRequest) -> dict:
    """Department and tier for a job title (used when a person is added or edited by hand)."""
    role = clean_text(req.role, 200)
    department, tier = classify_role("" if fold(role) in GENERIC_ROLES else role)
    return {"department": department, "tier": tier, "tier_label": TIER_LABELS[tier]}


@app.get("/api/config")
def config() -> dict:
    return {"app": APP_NAME, "version": VERSION, "default_searxng_url": DEFAULT_SEARXNG_URL,
            "builtin_search_available": DDGS_AVAILABLE, "search_providers": list(SEARCH_PROVIDERS),
            "departments": DEPARTMENT_ORDER, "tiers": TIER_LABELS}


@app.get("/api/searxng/ping")
def searxng_ping(url: str = Query(DEFAULT_SEARXNG_URL, max_length=500)) -> dict:
    try:
        endpoint = searxng_endpoint(url)
    except ValueError as exc:
        return {"online": False, "json": False, "message": str(exc)}
    try:
        r = HTTP.get(endpoint, params={"q": "orgfinder", "format": "json"}, timeout=8)
    except requests.RequestException:
        return {"online": False, "json": False, "message": f"Not reachable at {url}."}
    if r.status_code == 403:
        return {"online": True, "json": False, "message": "Online, but JSON output is disabled (HTTP 403)."}
    try:
        r.json()
    except ValueError:
        return {"online": True, "json": False, "message": f"Answered HTTP {r.status_code} without JSON."}
    return {"online": True, "json": True, "message": "SearXNG is online with JSON output enabled."}


def keep_awake(func):
    """Stop Windows from going to sleep while `func` runs (a deep search outlasts a 5-minute idle timer).

    The request belongs to the calling thread and is dropped at the end: no system setting is changed.
    """
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        if sys.platform != "win32":
            return func(*args, **kwargs)
        import ctypes
        set_state = ctypes.windll.kernel32.SetThreadExecutionState
        continuous, system_required, display_required = 0x80000000, 0x1, 0x2
        set_state(ctypes.c_uint(continuous | system_required | display_required))
        try:
            return func(*args, **kwargs)
        finally:
            set_state(ctypes.c_uint(continuous))
    return wrapper


@app.post("/api/map")
@keep_awake
def map_company(req: MapRequest) -> dict:
    parsed = parse_company_input(req.company)
    if not parsed["name"]:
        raise HTTPException(status_code=400, detail="Please enter a company name or a LinkedIn company URL.")

    wd_people, wd_status = fetch_wikidata(parsed["name"])

    qid = (wd_status.get("entity") or {}).get("id")
    with ThreadPoolExecutor(1) as pool:
        pages_job = pool.submit(fetch_public_pages, qid) if qid else None
        web_people, search_status = run_web_search(parsed["name"], req.search_provider, req.searxng_url, req.search_depth)
        page_people, page_status = pages_job.result() if pages_job else ([], {})

    current = [person_from_client(p) for p in req.current[:5000]]
    people = merge_people(wd_people, page_people, web_people, current)
    entity = wd_status.get("entity") or {}
    return {
        "company": entity.get("label") or parsed["name"],
        "query": parsed["name"],
        "linkedin_slug": parsed["slug"],
        "linkedin_url": parsed["linkedin_url"],
        "wikidata": wd_status,
        "search": search_status,
        "pages": page_status,
        "people": people,
        "stats": compute_stats(people),
    }


@app.post("/api/import-csv")
async def import_csv(file: UploadFile = File(...), current: str = Form("[]")) -> dict:
    raw = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="File too large (max 5 MB).")
    if not raw.strip():
        raise HTTPException(status_code=400, detail="The file is empty.")
    text = decode_upload(raw)
    filename = (file.filename or "").lower()
    is_json = filename.endswith(".json") or (not filename.endswith(".csv") and text.lstrip()[:1] in "[{")
    try:
        rows = read_json_rows(text) if is_json else read_csv_rows(text)
    except (ValueError, csv.Error) as exc:
        raise HTTPException(status_code=400, detail=f"Could not read the file: {exc}") from exc
    if not rows:
        raise HTTPException(status_code=400, detail="No rows found in the file.")

    imported, skipped = rows_to_people(rows, "JSON" if is_json else "CSV")
    try:
        existing_raw = json.loads(current or "[]")
    except ValueError:
        existing_raw = []
    existing = [person_from_client(p) for p in existing_raw[:5000]] if isinstance(existing_raw, list) else []
    existing = [p for p in existing if p]
    people = merge_people(existing, imported)
    return {
        "imported": len(imported),
        "skipped": skipped,
        "merged_duplicates": len(existing) + len(imported) - len(people),
        "count": len(people),
        "people": people,
        "stats": compute_stats(people),
    }


# --------------------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------------------
def port_is_free(host: str, port: int) -> bool:
    """True if nothing listens on host:port and we can bind it."""
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    probe = "127.0.0.1" if host in ("0.0.0.0", "") else ("::1" if host == "::" else host)
    with socket.socket(family, socket.SOCK_STREAM) as s:
        s.settimeout(0.3)
        if s.connect_ex((probe, port)) == 0:
            return False  # something already answers there (catches Windows wildcard listeners)
    with socket.socket(family, socket.SOCK_STREAM) as s:
        try:
            s.bind((host, port))
            return True
        except OSError:
            return False


def pick_port(host: str, preferred: int, attempts: int = 20) -> int:
    """Preferred port if free, else the next free one, else any port chosen by the OS."""
    for port in range(preferred, preferred + attempts):
        if 0 < port < 65536 and port_is_free(host, port):
            return port
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as s:
        s.bind((host, 0))
        return s.getsockname()[1]


def open_browser(host: str, port: int) -> None:
    shown = "127.0.0.1" if host in ("0.0.0.0", "::", "") else host
    webbrowser.open(f"http://{shown}:{port}")


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="orgfinder", description=f"{APP_NAME} - interactive org charts from public data.")
    parser.add_argument("--host", default=HOST, help=f"bind address (default: {HOST})")
    parser.add_argument("--port", type=int, default=PORT,
                        help=f"preferred port (default: {PORT}); the next free port is used if it is busy")
    parser.add_argument("--no-browser", action="store_true", default=not OPEN_BROWSER,
                        help="do not open a browser window on start")
    parser.add_argument("--searxng-url", default=None, help=f"default SearXNG URL shown in the UI (default: {DEFAULT_SEARXNG_URL})")
    parser.add_argument("--version", action="version", version=f"{APP_NAME} {VERSION}")
    return parser.parse_args(argv)


def main(argv: Optional[list[str]] = None) -> None:
    global DEFAULT_SEARXNG_URL, LOCAL_ONLY
    # PyInstaller --windowed builds have no console: give uvicorn's logger somewhere to write.
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w")
    args = parse_args(argv)
    if args.searxng_url:
        DEFAULT_SEARXNG_URL = args.searxng_url
    LOCAL_ONLY = args.host in LOCAL_HOSTS
    port = pick_port(args.host, args.port)
    shown = "127.0.0.1" if args.host in ("0.0.0.0", "::", "") else args.host
    note = f" (port {args.port} was busy)" if port != args.port else ""
    print(f"\n  {APP_NAME} {VERSION} running at http://{shown}:{port}{note}")
    if not args.no_browser:
        print("  Your browser opens by itself. If it does not, copy the address above into it.")
    print(f"  Built-in web search: {'available' if DDGS_AVAILABLE else 'missing - pip install ddgs'}")
    print("  Keep this window open while you use OrgFinder. Close it (or press Ctrl+C) to stop.\n", flush=True)
    if not args.no_browser:
        threading.Timer(1.5, open_browser, args=(args.host, port)).start()
    uvicorn.run(app, host=args.host, port=port, log_level="warning")


if __name__ == "__main__":
    main()
