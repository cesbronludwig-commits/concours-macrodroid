#!/usr/bin/env python3
"""
Scraper quotidien des concours Instagram pour MacroDroid.

Sources :
  - https://www.ledemondujeu.com/concours-instagram-1.html
  - https://www.concours-du-net.com/concours-instagram

Sorties JSON (format compatible MacroDroid) :
  - concours.json : tableau JSON de tous les concours actifs (non expirés et
                    ajoutés depuis <= 7 jours), dédupliqués et triés par date
                    de fin croissante.
  - nouveaux.json : uniquement les concours jamais vus lors des exécutions
                    précédentes (pratique pour ne pas re-traiter les mêmes).
  - cache_cdn_urls.json : cache des redirections /track.php de concours-du-net
                          pour éviter de solliciter le site inutilement.
  - seen_keys.json : historique des IDs de concours déjà vus.
  - first_seen.json : date de première détection de chaque ID (filet de
                      sécurité pour la suppression après MAX_AGE_DAYS jours).
"""

from __future__ import annotations

import hashlib
import html as html_lib
import json
import logging
import os
import re
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit, urlunsplit
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
log = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent
CONCOURS_PATH = BASE_DIR / "concours.json"
NOUVEAUX_PATH = BASE_DIR / "nouveaux.json"
CACHE_CDN_PATH = BASE_DIR / "cache_cdn_urls.json"
SEEN_KEYS_PATH = BASE_DIR / "seen_keys.json"
FIRST_SEEN_PATH = BASE_DIR / "first_seen.json"

DEMON_BASE = "https://www.ledemondujeu.com"
CDN_BASE = "https://www.concours-du-net.com"

USER_AGENT = "Mozilla/5.0 (compatible; PersonalMacroDroidContestReader/1.0)"
TIMEOUT = int(os.getenv("REQUEST_TIMEOUT", "20"))
REQUEST_DELAY = float(os.getenv("REQUEST_DELAY", "0.6"))
# 0 = pagination automatique (avec plafond de sécurité)
DEMON_MAX_PAGES = int(os.getenv("DEMON_MAX_PAGES", "0"))
CDN_MAX_PAGES = int(os.getenv("CDN_MAX_PAGES", "0"))
AUTO_PAGES_HARD_CAP = int(os.getenv("AUTO_PAGES_HARD_CAP", "15"))
# Supprime les concours publiés / détectés depuis plus de MAX_AGE_DAYS jours (0 = désactivé)
MAX_AGE_DAYS = int(os.getenv("MAX_AGE_DAYS", "7"))
# Si COUNT_PARTAGE_AS_REPUBLIE=1, "Partagez" compte aussi comme republie="Oui"
COUNT_PARTAGE_AS_REPUBLIE = os.getenv("COUNT_PARTAGE_AS_REPUBLIE", "0") == "1"

PARIS_TZ = ZoneInfo("Europe/Paris")
RESERVED_IG_SEGMENTS = {
    "p",
    "reel",
    "reels",
    "tv",
    "stories",
    "explore",
    "accounts",
    "share",
}

DATE_RE = re.compile(r"\b(\d{2})/(\d{2})/(\d{4})\b")
TRACK_EVENT_RE = re.compile(
    r"_trackEvent['\"]\s*,\s*['\"][^'\"]*['\"]\s*,\s*['\"]([^'\"]+)['\"]"
)
IG_POST_RE = re.compile(
    r"instagram\.com/(?:(?P<handle>[A-Za-z0-9._]+)/)?(?P<kind>p|reel|reels|tv)/(?P<code>[A-Za-z0-9_-]+)",
    re.IGNORECASE,
)


def load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        log.warning("Impossible de lire %s (%s), valeur par défaut utilisée.", path.name, exc)
        return default


def save_json(path: Path, data: Any) -> None:
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def normalize_text(text: str) -> str:
    if not text:
        return ""
    text = html_lib.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def normalize_instagram_url(raw_url: str) -> str:
    """Normalise une URL Instagram (https://, sans query string, slash final)."""
    if not raw_url:
        return ""
    url = raw_url.strip()
    if url.startswith("/www.instagram.com") or url.startswith("/instagram.com"):
        url = "https:/" + url
    elif url.startswith("www.instagram.com") or url.startswith("instagram.com"):
        url = "https://" + url
    elif url.startswith("//"):
        url = "https:" + url

    parts = urlsplit(url)
    if "instagram.com" not in parts.netloc.lower():
        return ""

    netloc = "www.instagram.com"
    path = parts.path
    if not path.endswith("/"):
        path += "/"
    return urlunsplit(("https", netloc, path, "", ""))


IG_PROFILE_RE = re.compile(
    r"instagram\.com/(?P<handle>[A-Za-z0-9._]+)/?$",
    re.IGNORECASE,
)


def extract_ig_info(url: str) -> tuple[str, str]:
    """Retourne (id_unique, handle) depuis une URL Instagram normalisée."""
    if not url:
        return "", ""
    m = IG_POST_RE.search(url)
    if m:
        handle = m.group("handle") or ""
        if handle.lower() in RESERVED_IG_SEGMENTS:
            handle = ""
        code = m.group("code")
        return code, handle

    m_prof = IG_PROFILE_RE.search(url)
    if m_prof:
        handle = m_prof.group("handle") or ""
        if handle.lower() in RESERVED_IG_SEGMENTS:
            handle = ""
        if handle:
            return f"profile_{handle.lower()}", handle

    digest = hashlib.sha1(url.lower().encode("utf-8")).hexdigest()[:12]
    return f"url_{digest}", ""


def parse_date_fr(text: str) -> tuple[str, date | None]:
    m = DATE_RE.search(text or "")
    if not m:
        return "", None
    day, month, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
    try:
        dt = date(year, month, day)
        return f"{day:02d}/{month:02d}/{year:04d}", dt
    except ValueError:
        return "", None


QUOTED_RE = re.compile(r'[«"][^»"]*[»"]')


def _strip_quoted_comment(text: str) -> str:
    """Retire le texte entre guillemets pour éviter les faux positifs sur les mots-clés."""
    return QUOTED_RE.sub("", text or "")


def parse_published_date_fr(text: str, today: date) -> tuple[str, date | None]:
    """Parse 'Ajouté le DD/MM/YYYY', 'Publié aujourd'hui', 'hier', 'il y a X jours', etc."""
    if not text:
        return "", None
    date_str, dt = parse_date_fr(text)
    if dt is not None:
        return date_str, dt

    low = text.lower()
    if "aujourd" in low or re.search(r"il\s+y\s+a\s+\d+\s*(?:heure|minute|seconde)", low):
        return today.strftime("%d/%m/%Y"), today
    if "hier" in low:
        d = today - timedelta(days=1)
        return d.strftime("%d/%m/%Y"), d
    m_days = re.search(r"il\s+y\s+a\s+(\d+)\s*jour", low)
    if m_days:
        d = today - timedelta(days=int(m_days.group(1)))
        return d.strftime("%d/%m/%Y"), d
    m_weeks = re.search(r"il\s+y\s+a\s+(\d+)\s*semaine", low)
    if m_weeks:
        d = today - timedelta(weeks=int(m_weeks.group(1)))
        return d.strftime("%d/%m/%Y"), d
    m_months = re.search(r"il\s+y\s+a\s+(\d+)\s*mois", low)
    if m_months:
        d = today - timedelta(days=30 * int(m_months.group(1)))
        return d.strftime("%d/%m/%Y"), d
    return "", None


def parse_amis(principe: str) -> int:
    """Estime le nombre d'amis à taguer / identifier depuis le texte Principe."""
    p = _strip_quoted_comment(principe).lower()
    if not p:
        return 0

    m = re.search(r"tagu\w*\s+(\d+)\s*ami", p)
    if m:
        return int(m.group(1))

    m = re.search(r"(\d+)\s*(?:ami|personne|contact|compte\s+d['’]ami)", p)
    if m and any(k in p for k in ("tagu", "identifi", "mentionn", "comment")):
        return int(m.group(1))

    if re.search(r"\b(?:un|une)\s+ami", p) and any(k in p for k in ("tagu", "identifi", "mentionn")):
        return 1

    if any(
        kw in p
        for kw in (
            "taguez des ami",
            "taguer des ami",
            "taguer...",
            "personnes avec qui",
            "personne avec qui",
            "identifiez des ami",
            "identifiez vos ami",
            "mentionnez des ami",
            "tagu",
        )
    ):
        return 1

    return 0


def parse_nb_suivre(principe: str) -> int:
    """Extrait le nombre de comptes à suivre depuis le texte Principe."""
    p = _strip_quoted_comment(principe).lower()
    if not p:
        return 0
    m = re.search(
        r"(?:suivez|suivre|abonnez[- ]vous\s+[àa]|s['’]abonner\s+[àa])\s+(\d+)\s*compte",
        p,
    )
    if m:
        return int(m.group(1))
    if any(k in p for k in ("suivez le compte", "suivre", "s'abonner", "s’abonner", "abonnez-vous")):
        return 1
    return 0


def parse_instruction(principe: str) -> str:
    """Extrait une instruction particulière (commentaire demandé, enregistrement, etc.)."""
    if not principe:
        return ""
    notes: list[str] = []

    # Texte entre guillemets après "Commentez"
    m_quoted = re.search(r'commentez\s+[«"]([^»"]+)[»"]', principe, re.IGNORECASE)
    if m_quoted:
        notes.append(m_quoted.group(1).strip())
    elif "calendrier de l'avent" in principe.lower() or "calendrier de l’avent" in principe.lower():
        notes.append("Calendrier de l'Avent (règle variable selon le jour)")
    else:
        # Ex: "Commentez les personnes avec qui vous partiriez", "Commentez avec #Payet"
        m_plain = re.search(r"commentez\s+([^+.,;]+)", principe, re.IGNORECASE)
        if m_plain:
            val = m_plain.group(1).strip()
            if val:
                notes.append(val)

    # Mots-clés structurels cherchés HORS guillemets pour éviter les faux positifs
    # (ex: Commentez "avec qui vous rêvez de partager cette escapade")
    structural = _strip_quoted_comment(principe).lower()
    if "enregistr" in structural:
        notes.append("Enregistrer la publication")
    if "story" in structural:
        notes.append("Partager en story")
    elif "partag" in structural and "republi" not in structural:
        # Ne pas dupliquer si déjà dans le texte "calendrier de l'avent"
        if not any("calendrier de l'avent" in n.lower() for n in notes):
            notes.append("Partager la publication")
    if re.search(r"\b\d+\s*question", structural):
        notes.append("Répondre à une question")
    if "compte public" in structural:
        notes.append("Compte public requis")
    if "tous les jours" in structural:
        notes.append("Participation quotidienne")

    return " ; ".join(notes)


def parse_republie(principe: str) -> str:
    """Détermine si un repost/story est demandé (hors texte entre guillemets)."""
    p = _strip_quoted_comment(principe).lower()
    keywords = ["republi", "repost", "story"]
    if COUNT_PARTAGE_AS_REPUBLIE:
        keywords.append("partag")
    return "Oui" if any(k in p for k in keywords) else "Non"


def build_session() -> requests.Session:
    session = requests.Session()
    session.headers.update(
        {
            "User-Agent": USER_AGENT,
            "Accept-Language": "fr-FR,fr;q=0.9,en;q=0.5",
        }
    )
    return session


def fetch_html(session: requests.Session, url: str) -> str:
    resp = session.get(url, timeout=TIMEOUT)
    resp.raise_for_status()
    resp.encoding = resp.encoding or "utf-8"
    return resp.text


def scrape_ledemondujeu(session: requests.Session, today: date) -> list[dict[str, Any]]:
    """
    Parse les pages concours-instagram-{n}.html de ledemondujeu.com.
    N'accède jamais à /toconc.php (respecte robots.txt) : l'URL Instagram
    est lue directement dans l'attribut onClick de la fiche.
    """
    items: list[dict[str, Any]] = []
    auto_mode = DEMON_MAX_PAGES <= 0
    max_pages = AUTO_PAGES_HARD_CAP if auto_mode else DEMON_MAX_PAGES
    detected_last_page: int | None = None

    for page in range(1, max_pages + 1):
        if detected_last_page is not None and page > detected_last_page:
            break

        url = f"{DEMON_BASE}/concours-instagram-{page}.html"
        log.info("Le Démon du Jeu — page %d : %s", page, url)
        try:
            page_html = fetch_html(session, url)
        except Exception as exc:
            log.error("Erreur sur %s : %s", url, exc)
            break

        soup = BeautifulSoup(page_html, "html.parser")
        if auto_mode and detected_last_page is None:
            page_nums = [
                int(m.group(1))
                for a in soup.select("a[href*='concours-instagram-']")
                if (m := re.search(r"concours-instagram-(\d+)\.html", a.get("href", "")))
            ]
            if page_nums:
                detected_last_page = min(max(page_nums), AUTO_PAGES_HARD_CAP)
                log.info("  -> pagination détectée : %d pages", detected_last_page)

        articles = soup.select("article.bloc-article")
        log.info("  -> %d fiches trouvées", len(articles))
        if not articles:
            break

        for art in articles:
            title_el = art.select_one("a[data-concours-nom]")
            publiant = normalize_text(
                title_el.get("data-concours-nom") or title_el.get_text(" ", strip=True)
                if title_el
                else ""
            )

            date_el = art.select_one(".bloc-article-dates")
            date_str, date_obj = parse_date_fr(date_el.get_text(" ", strip=True) if date_el else "")

            ajout_el = art.select_one(".bloc-article-dates-ajout")
            pub_date_str, pub_date_obj = parse_published_date_fr(
                ajout_el.get_text(" ", strip=True) if ajout_el else "",
                today,
            )

            description = ""
            principe = ""
            for h4 in art.select("h4.bloc-article-text-titre"):
                heading = normalize_text(h4.get_text(" ", strip=True)).lower()
                p_el = h4.find_next_sibling("p", class_="bloc-article-text-text")
                if not p_el:
                    continue
                if "principe" in heading:
                    # Retire le texte interne du <svg> ("Concours sur Instagram")
                    for svg in p_el.find_all("svg"):
                        svg.decompose()
                    principe = normalize_text(p_el.get_text(" ", strip=True))
                elif "conditions" in heading or "réponse" in heading or "reponse" in heading:
                    continue
                elif not description:
                    description = normalize_text(p_el.get_text(" ", strip=True))

            raw_url = ""
            link_el = art.select_one("a.toolbar-link[onclick]")
            if link_el:
                m = TRACK_EVENT_RE.search(link_el.get("onclick", ""))
                if m:
                    raw_url = m.group(1)

            ig_url = normalize_instagram_url(raw_url)
            if not ig_url:
                continue

            contest_id, handle = extract_ig_info(ig_url)
            items.append(
                {
                    "id": contest_id,
                    "ajoute_le": pub_date_str,
                    "amis": parse_amis(principe),
                    "date": date_str,
                    "description": description,
                    "instruction": parse_instruction(principe),
                    "nb_suivre": parse_nb_suivre(principe),
                    "principe": principe,
                    "publiant": publiant,
                    "republie": parse_republie(principe),
                    "suivre": handle,
                    "url": ig_url,
                    "_date_obj": date_obj,
                    "_pub_date_obj": pub_date_obj,
                    "_dedup_key": contest_id,
                    "_source": "ledemondujeu",
                    "_richness": 2,
                }
            )

        if page < max_pages and (detected_last_page is None or page < detected_last_page):
            time.sleep(REQUEST_DELAY)

    return items


def resolve_cdn_redirect(
    session: requests.Session,
    token: str,
    cache: dict[str, str],
) -> str:
    """Résout /track.php?token=... via HEAD (sans suivre Instagram) avec cache."""
    if token in cache:
        return cache[token]

    track_url = urljoin(CDN_BASE, f"/track.php?token={token}")
    try:
        resp = session.head(track_url, allow_redirects=False, timeout=TIMEOUT)
        location = resp.headers.get("Location", "")
        if not location and resp.status_code in (405, 403):
            resp = session.get(track_url, allow_redirects=False, timeout=TIMEOUT, stream=True)
            location = resp.headers.get("Location", "")
            resp.close()
        ig_url = normalize_instagram_url(location)
        if ig_url:
            cache[token] = ig_url
        time.sleep(REQUEST_DELAY)
        return ig_url
    except Exception as exc:
        log.warning("Échec de résolution pour token=%s : %s", token, exc)
        return ""


def scrape_concours_du_net(
    session: requests.Session,
    cdn_cache: dict[str, str],
    today: date,
) -> list[dict[str, Any]]:
    """Parse les pages concours-instagram de concours-du-net.com."""
    items: list[dict[str, Any]] = []
    auto_mode = CDN_MAX_PAGES <= 0
    max_pages = AUTO_PAGES_HARD_CAP if auto_mode else CDN_MAX_PAGES

    for page in range(1, max_pages + 1):
        url = (
            f"{CDN_BASE}/concours-instagram"
            if page == 1
            else f"{CDN_BASE}/concours-instagram?page={page}"
        )
        log.info("Concours-du-Net — page %d : %s", page, url)
        try:
            page_html = fetch_html(session, url)
        except Exception as exc:
            log.error("Erreur sur %s : %s", url, exc)
            break

        soup = BeautifulSoup(page_html, "html.parser")
        cards = soup.select("article.concours-card")
        log.info("  -> %d fiches trouvées", len(cards))
        if not cards:
            break

        page_has_recent = False
        for card in cards:
            org_el = card.select_one('a[href^="/concours-organisateur-"]')
            publiant = normalize_text(org_el.get_text(" ", strip=True) if org_el else "")

            card_text = card.get_text(" ", strip=True)
            m_fin = re.search(r"Fin le\s+(\d{2}/\d{2}/\d{4})", card_text)
            date_str, date_obj = parse_date_fr(m_fin.group(1) if m_fin else "")

            pub_date_str, pub_date_obj = ("", None)
            m_pub = re.search(r"(Publi[ée]\s+[^<]{3,40})", card_text, re.IGNORECASE)
            if m_pub:
                # Garde seulement la portion avant "Fin le"
                pub_chunk = re.split(r"\bFin le\b", m_pub.group(1), flags=re.IGNORECASE)[0]
                pub_date_str, pub_date_obj = parse_published_date_fr(pub_chunk, today)

            # Évite d'appeler /track.php inutilement sur des fiches déjà trop vieilles ou expirées
            if date_obj is not None and date_obj < today:
                continue
            if MAX_AGE_DAYS > 0 and pub_date_obj is not None and (today - pub_date_obj).days > MAX_AGE_DAYS:
                continue
            page_has_recent = True

            description = ""
            principe = ""
            for p_label in card.select("p"):
                label = normalize_text(p_label.get_text(" ", strip=True)).lower()
                if label == "lots à gagner":
                    next_div = p_label.find_next_sibling("div")
                    if next_div:
                        description = normalize_text(next_div.get_text(" ", strip=True))
                elif label == "principe":
                    next_p = p_label.find_next_sibling("p")
                    if next_p:
                        principe = normalize_text(next_p.get_text(" ", strip=True))

            part_el = card.select_one('a[href^="/track.php?token="]')
            if not part_el:
                continue
            href = part_el.get("href", "")
            m_tok = re.search(r"token=([A-Za-z0-9_-]+)", href)
            if not m_tok:
                continue
            token = m_tok.group(1)

            ig_url = resolve_cdn_redirect(session, token, cdn_cache)
            if not ig_url:
                continue

            contest_id, handle = extract_ig_info(ig_url)
            items.append(
                {
                    "id": contest_id,
                    "ajoute_le": pub_date_str,
                    "amis": parse_amis(principe),
                    "date": date_str,
                    "description": description,
                    "instruction": parse_instruction(principe),
                    "nb_suivre": parse_nb_suivre(principe),
                    "principe": principe,
                    "publiant": publiant,
                    "republie": parse_republie(principe),
                    "suivre": handle,
                    "url": ig_url,
                    "_date_obj": date_obj,
                    "_pub_date_obj": pub_date_obj,
                    "_dedup_key": contest_id,
                    "_source": "concours-du-net",
                    "_richness": 1,
                }
            )

        # Arrêt anticipé en mode auto dès qu'une page entière est trop vieille
        if auto_mode and MAX_AGE_DAYS > 0 and not page_has_recent:
            log.info("  -> aucune fiche <= %dj sur la page %d, arrêt anticipé.", MAX_AGE_DAYS, page)
            break

        if page < max_pages:
            time.sleep(REQUEST_DELAY)

    return items


def merge_and_deduplicate(
    raw_items: list[dict[str, Any]],
    today: date,
    first_seen: dict[str, str],
) -> tuple[list[dict[str, Any]], int, int]:
    """
    Déduplique par identifiant unique et filtre :
      - les concours expirés (date de clôture < aujourd'hui)
      - les concours de plus de MAX_AGE_DAYS jours (via date d'ajout du site,
        ou date de première détection en filet de sécurité)
    """
    by_key: dict[str, dict[str, Any]] = {}

    for item in raw_items:
        key = item["_dedup_key"]
        existing = by_key.get(key)
        if existing is None:
            by_key[key] = item
            continue

        # Conserve la fiche la plus riche (Le Démon du Jeu prioritaire),
        # tout en comblant d'éventuels champs vides.
        primary, secondary = (
            (item, existing)
            if item["_richness"] > existing["_richness"]
            else (existing, item)
        )
        for field in ("ajoute_le", "date", "description", "instruction", "principe", "publiant", "suivre"):
            if not primary.get(field) and secondary.get(field):
                primary[field] = secondary[field]
        if primary.get("_date_obj") is None and secondary.get("_date_obj") is not None:
            primary["_date_obj"] = secondary["_date_obj"]
        if primary.get("_pub_date_obj") is None and secondary.get("_pub_date_obj") is not None:
            primary["_pub_date_obj"] = secondary["_pub_date_obj"]
        elif primary.get("_pub_date_obj") is not None and secondary.get("_pub_date_obj") is not None:
            # Conserve la date de publication la plus ancienne connue (évite qu'un repost cache l'âge réel)
            if secondary["_pub_date_obj"] < primary["_pub_date_obj"]:
                primary["_pub_date_obj"] = secondary["_pub_date_obj"]
                primary["ajoute_le"] = secondary["ajoute_le"]
        if len(primary.get("url", "")) < len(secondary.get("url", "")) and secondary.get("suivre"):
            primary["url"] = secondary["url"]
        by_key[key] = primary

    kept: list[dict[str, Any]] = []
    dropped_expired = 0
    dropped_too_old = 0

    for key, item in by_key.items():
        # Enregistre la date de première détection si inconnue
        if key not in first_seen:
            ref_pub = item.get("_pub_date_obj") or today
            first_seen[key] = ref_pub.isoformat()

        dt_end = item.get("_date_obj")
        if dt_end is not None and dt_end < today:
            dropped_expired += 1
            continue

        if MAX_AGE_DAYS > 0:
            ref_date = item.get("_pub_date_obj")
            if ref_date is None and key in first_seen:
                try:
                    ref_date = date.fromisoformat(first_seen[key])
                except ValueError:
                    ref_date = None
            if ref_date is not None and (today - ref_date).days > MAX_AGE_DAYS:
                dropped_too_old += 1
                continue
            if not item.get("ajoute_le") and ref_date is not None:
                item["ajoute_le"] = ref_date.strftime("%d/%m/%Y")

        kept.append(item)

    sorted_items = sorted(
        kept,
        key=lambda x: (x["_date_obj"] or date.max, x["publiant"].lower(), x["url"]),
    )
    return sorted_items, dropped_expired, dropped_too_old


def to_macrodroid_entry(item: dict[str, Any]) -> dict[str, Any]:
    """Produit le dictionnaire structuré prêt à parser dans MacroDroid."""
    return {
        "id": str(item["id"]),
        "ajoute_le": str(item["ajoute_le"]),
        "amis": int(item["amis"]),
        "date": str(item["date"]),
        "description": str(item["description"]),
        "instruction": str(item["instruction"]),
        "nb_suivre": int(item["nb_suivre"]),
        "principe": str(item["principe"]),
        "publiant": str(item["publiant"]),
        "republie": str(item["republie"]),
        "suivre": str(item["suivre"]),
        "url": str(item["url"]),
    }


def main() -> int:
    today = datetime.now(PARIS_TZ).date()
    log.info("Démarrage (date Europe/Paris : %s, MAX_AGE_DAYS=%d)", today.isoformat(), MAX_AGE_DAYS)

    cdn_cache: dict[str, str] = load_json(CACHE_CDN_PATH, {})
    seen_keys: set[str] = set(load_json(SEEN_KEYS_PATH, []))
    first_seen: dict[str, str] = load_json(FIRST_SEEN_PATH, {})

    session = build_session()
    demon_items = scrape_ledemondujeu(session, today)
    cdn_items = scrape_concours_du_net(session, cdn_cache, today)

    log.info("Brut : %d (Le Démon du Jeu) + %d (Concours-du-Net)", len(demon_items), len(cdn_items))
    if not demon_items and not cdn_items:
        log.error("Aucun concours récupéré (panne réseau ou changement HTML) ; fichiers conservés.")
        return 1

    active_items, dropped_expired, dropped_too_old = merge_and_deduplicate(
        demon_items + cdn_items,
        today,
        first_seen,
    )
    macrodroid_all = [to_macrodroid_entry(x) for x in active_items]

    # Normalise aussi les anciens formats ig:/ig_profile: avant de calculer nouveaux.json
    normalized_seen: set[str] = set()
    for k in seen_keys:
        if k.startswith("ig:"):
            normalized_seen.add(k[3:])
        elif k.startswith("ig_profile:"):
            normalized_seen.add("profile_" + k[len("ig_profile:"):])
        else:
            normalized_seen.add(k)

    new_items = [x for x in active_items if x["_dedup_key"] not in normalized_seen]
    macrodroid_new = [to_macrodroid_entry(x) for x in new_items]

    # Met à jour l'historique des IDs déjà vus
    all_keys = sorted(normalized_seen | {x["_dedup_key"] for x in active_items})

    # Purge douce de first_seen (> 60 jours) pour éviter qu'il grossisse indéfiniment
    cutoff_prune = (today - timedelta(days=max(MAX_AGE_DAYS + 30, 60))).isoformat()
    first_seen = {
        k: v for k, v in sorted(first_seen.items()) if v >= cutoff_prune
    }

    # Nettoie le cache CDN si trop grand (garde les 2000 dernières entrées)
    if len(cdn_cache) > 2000:
        cdn_cache = dict(list(cdn_cache.items())[-2000:])

    save_json(CONCOURS_PATH, macrodroid_all)
    save_json(NOUVEAUX_PATH, macrodroid_new)
    save_json(CACHE_CDN_PATH, cdn_cache)
    save_json(SEEN_KEYS_PATH, all_keys)
    save_json(FIRST_SEEN_PATH, first_seen)

    log.info(
        "Terminé : %d concours actifs (%d nouveaux, %d expirés retirés, %d > %dj retirés). Taille concours.json = %d octets.",
        len(macrodroid_all),
        len(macrodroid_new),
        dropped_expired,
        dropped_too_old,
        MAX_AGE_DAYS,
        CONCOURS_PATH.stat().st_size,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
