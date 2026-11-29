"""Adaptateur Mesure synchrone V2 (Conso API) pour les endpoints legacy V5.

Enedis a arrêté l'API « Metering data V5 » fin novembre 2026 : la passerelle
myelectricaldata.fr renvoie 404 sur tous les endpoints de mesure. Ce module
traduit les requêtes legacy (construites par le code historique) en appels
Conso API (https://conso.boris.sh), passerelle open-source maintenue exposant
l'API « Mesure synchrone V2 » d'Enedis, puis transforme les réponses V2 dans
le format legacy « meter_reading » attendu par les parseurs existants.

Sémantique vérifiée sur données réelles (29/11/2026) : en V2, `points[].d`
est la FIN de l'intervalle — identique au legacy V5. Les courbes sont déjà
au format naïf local « YYYY-MM-DD HH:MM:SS » ; on normalise au cas où une
variante ISO 8601 avec offset apparaîtrait (conversion en heure de Paris).

Contrainte d'usage Conso API : 1 à 3 appels/jour/PRM maximum — l'IP du client
est bloquée sans recours en cas d'abus. Le rythme est imposé par jobs.py ;
ici on détecte le blocage IP pour arrêter immédiatement tout appel.
"""

import json
import logging
import re
import types
from datetime import datetime, timedelta, timezone

try:
    from zoneinfo import ZoneInfo

    PARIS = ZoneInfo("Europe/Paris")
except Exception:  # pragma: no cover - zoneinfo toujours dispo en py3.9+
    PARIS = timezone.utc

CONSO_API_BASE = "https://conso.boris.sh/api"

# Type legacy -> type Mesure synchrone V2
ENDPOINT_MAPPING = {
    "daily_consumption": "consommation_quotidienne",
    "consumption_load_curve": "courbe_de_charge_consommation",
    "daily_consumption_max_power": "puissance_conso_max_quotidienne",
    "daily_production": "production_quotidienne",
    "production_load_curve": "courbe_de_charge_production",
}

LOAD_CURVE_TYPES = ("consumption_load_curve", "production_load_curve")
DAILY_TYPES = ("daily_consumption", "daily_production")
POWER_TYPES = ("daily_consumption_max_power",)

# Chemin legacy : <type>/<pdl>/start/<date>/end/<date>[/cache][/]
LEGACY_PATH_RE = re.compile(
    r"/(?P<type>[a-z_]+)/(?P<pdl>\d{10,14})/start/(?P<begin>\d{4}-\d{2}-\d{2})/end/(?P<end>\d{4}-\d{2}-\d{2})(/cache)?/?$"
)


def match_legacy_endpoint(url):
    """Extrait (type, pdl, begin, end) d'une URL legacy de mesure, ou None."""
    if not isinstance(url, str):
        return None
    match = LEGACY_PATH_RE.search(url)
    if not match or match.group("type") not in ENDPOINT_MAPPING:
        return None
    return (
        match.group("type"),
        match.group("pdl"),
        match.group("begin"),
        match.group("end"),
    )


def build_conso_url(measure_type, pdl, begin, end):
    """URL Conso API V2 pour une requête legacy équivalente.

    La date de fin est bornée à aujourd'hui : le code legacy demande
    systématiquement 2 jours dans le futur et Enedis peut rejeter une
    dateFin future (aucune donnée future n'existe de toute façon).
    """
    v2_type = ENDPOINT_MAPPING[measure_type]
    today = datetime.now().strftime("%Y-%m-%d")
    if end > today:
        end = today
    if end <= begin:
        end = begin  # Laisse l'API répondre son erreur plutôt qu'une plage vide silencieuse.
    url = f"{CONSO_API_BASE}/{v2_type}?pointId={pdl}&dateDebut={begin}&dateFin={end}"
    if measure_type in POWER_TYPES:
        url += "&mesuresPas=P1D&grandeurPhysique=PMA"
    return url


def conso_headers(headers):
    """Réécrit le header Authorization legacy (token brut) en Bearer Conso API."""
    output = dict(headers or {})
    token = output.get("Authorization") or output.get("authorization")
    if token and not str(token).startswith("Bearer "):
        output["Authorization"] = f"Bearer {token}"
    output.pop("call-service", None)
    output["User-Agent"] = "github.com/rjullien/myelectricaldata_import"
    return output


def _parse_v2_datetime(raw):
    """Parse une date V2 (« 2026-05-01 » ou ISO datetime) en datetime naïf Paris."""
    if not raw:
        return None
    raw = str(raw).strip()
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
            return datetime.strptime(raw, "%Y-%m-%d")
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        # Dernier recours : format legacy « YYYY-MM-DD HH:MM:SS »
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
            try:
                return datetime.strptime(raw, fmt)
            except ValueError:
                continue
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(PARIS).replace(tzinfo=None)
    return parsed


def _parse_iso_duration_minutes(raw):
    """Durée ISO 8601 (« PT30M », « PT1H », « P1D ») -> minutes. Défaut 30."""
    if not raw:
        return 30
    raw = str(raw).upper()
    days = re.search(r"(\d+)D", raw)
    hours = re.search(r"(\d+)H", raw)
    minutes = re.search(r"(\d+)M", raw)
    total = 0
    if days:
        total += int(days.group(1)) * 24 * 60
    if hours:
        total += int(hours.group(1)) * 60
    if minutes:
        total += int(minutes.group(1))
    return total or 30


def transform_v2_response(measure_type, body):
    """Transforme une réponse Mesure synchrone V2 en format legacy meter_reading.

    Retourne le texte JSON legacy, ou None si le corps n'est pas exploitable.
    """
    try:
        data = json.loads(body) if isinstance(body, str) else body
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("grandeur"), list):
        return None

    interval_reading = []
    for grandeur in data["grandeur"]:
        if not isinstance(grandeur, dict):
            continue
        points = grandeur.get("points") or []
        default_pas = data.get("pas")
        for point in points:
            if not isinstance(point, dict):
                continue
            value = point.get("v")
            if value is None or value == "":
                # Donnée absente chez Enedis : on n'émet pas de ligne, le
                # mécanisme de « missing_data » legacy gérera le trou.
                continue
            date_start = _parse_v2_datetime(point.get("d"))
            if date_start is None:
                continue
            if measure_type in LOAD_CURVE_TYPES:
                pas = point.get("p") or default_pas
                minutes = _parse_iso_duration_minutes(pas)
                # Vérifié sur données réelles (29/11/2026) : en V2, d est la FIN
                # de l'intervalle (premier point du jour à 00:30, dernier à
                # 00:00 le lendemain), au format naïf local « YYYY-MM-DD
                # HH:MM:SS » — exactement la sémantique legacy V5. Pas de décalage.
                interval_reading.append(
                    {
                        "date": date_start.strftime("%Y-%m-%d %H:%M:%S"),
                        "value": str(value),
                        "interval_length": str(minutes),
                    }
                )
            elif measure_type in POWER_TYPES:
                interval_reading.append(
                    {
                        "date": date_start.strftime("%Y-%m-%d %H:%M:%S"),
                        "value": str(value),
                    }
                )
            else:
                interval_reading.append(
                    {
                        "date": date_start.strftime("%Y-%m-%d"),
                        "value": str(value),
                    }
                )

    # Tri chronologique : le legacy suppose des lectures ordonnées.
    key_fmt = "%Y-%m-%d %H:%M:%S" if measure_type in LOAD_CURVE_TYPES + POWER_TYPES else "%Y-%m-%d"
    interval_reading.sort(key=lambda r: datetime.strptime(r["date"], key_fmt))
    return json.dumps({"meter_reading": {"interval_reading": interval_reading}})


def synthetic_response(status_code, text):
    """Réponse minimale compatible avec les parseurs (status_code/text/ok)."""
    return types.SimpleNamespace(status_code=status_code, text=text, ok=200 <= status_code < 300)


def transform_error_body(body, status_code):
    """Les parseurs legacy lisent json['detail'] ; Conso API renvoie message/error."""
    detail = "Erreur Conso API"
    try:
        data = json.loads(body) if isinstance(body, str) else body
        if isinstance(data, dict):
            detail = data.get("detail") or data.get("message") or detail
    except (TypeError, ValueError):
        if isinstance(body, str) and body.strip():
            detail = body.strip()[:300]
    return json.dumps({"detail": detail, "status_code": status_code})


def is_ip_blocked(status_code, body):
    """Détecte le blocage IP Conso API (403 « Sorry, you have been blocked »)."""
    if status_code != 403:
        return False
    return isinstance(body, str) and "you have been blocked" in body.lower()


def blocked_ip_response():
    return synthetic_response(
        403,
        json.dumps(
            {
                "detail": "IP bloquée par Conso API (comportement abusif détecté) : "
                "arrêt complet des appels. Voir https://conso.boris.sh/blocage-ip"
            }
        ),
    )


class IPBlockGuard:
    """Verrou global anti-blocage : une fois l'IP bloquée, plus aucun appel.

    Le blocage Conso API dure des mois et aucune réclamation n'est possible :
    on coupe donc définitivement jusqu'au redémarrage manuel de l'add-on,
    et on le signale très clairement dans les logs.
    """

    blocked = False

    @classmethod
    def register(cls, status_code, body):
        if cls.blocked or not is_ip_blocked(status_code, body):
            return
        cls.blocked = True
        logging.critical(
            "CONSO API A BLOQUÉ NOTRE IP — arrêt de tous les appels Enedis. "
            "Cause probable : trop de requêtes. Aucun déblocage automatique possible, "
            "voir https://conso.boris.sh/blocage-ip — vérifier le rythme de synchro avant relance."
        )

    @classmethod
    def is_blocked(cls):
        return cls.blocked


# --- Rythme d'appels ---------------------------------------------------------
# Conso API bloque l'IP sans recours en cas d'abus. Les données Enedis ne sont
# publiées qu'une fois par jour (le matin) : les imports ne sont donc utiles
# que dans des fenêtres limitées. Un budget journalier par PDL borne en dur
# les retries en cas de données manquantes ou d'erreur.

IMPORT_WINDOWS = ((6, 0, 11, 30), (17, 0, 20, 0))  # (h début, m début, h fin, m fin)
DAILY_CALL_BUDGET_PER_PDL = 6


_force_window_until = None
_last_success_at = None


def force_window_open(minutes=15):
    """Ouvre temporairement la fenêtre (import manuel explicitement demandé).

    Le budget journalier et le verrou IP restent actifs : seule la fenêtre
    horaire est contournée, pour un usage opérateur ponctuel.
    """
    global _force_window_until
    _force_window_until = datetime.now() + timedelta(minutes=minutes)


def register_metering_success():
    """Mémorise qu'un import a effectivement rapporté des données."""
    global _last_success_at
    _last_success_at = datetime.now()


def import_window_open(now=None):
    """True si l'heure locale est dans une fenêtre d'import Enedis.

    Rattrapage : si aucune donnée n'a encore été importée aujourd'hui, la
    fenêtre reste ouverte l'après-midi — un cycle long (ex. 12 h) peut
    sinon passer à côté des deux fenêtres et ne jamais importer.
    """
    now = now or datetime.now()
    if _force_window_until is not None and now < _force_window_until:
        return True
    minutes = now.hour * 60 + now.minute
    for h1, m1, h2, m2 in IMPORT_WINDOWS:
        if h1 * 60 + m1 <= minutes <= h2 * 60 + m2:
            return True
    if now.hour >= 12:
        if _last_success_at is None or _last_success_at.date() < now.date():
            return True
        # Grâce de 30 min après un succès : une passe importe plusieurs types
        # pour plusieurs PDL à la file — fermer dès le premier succès
        # bloquerait tous les suivants en pleine passe.
        if (now - _last_success_at) < timedelta(minutes=30):
            return True
    return False


class DailyCallBudget:
    """Compteur d'appels API par PDL et par jour calendaire (mémoire process).

    Ce n'est pas un mécanisme de précision mais un coupe-circuit anti-abus :
    en régime normal un PDL consomme 2 à 5 appels/jour ; si le budget est
    atteint, c'est que quelque chose tourne en boucle et on arrête tout
    jusqu'au lendemain plutôt que de risquer le blocage IP définitif.
    """

    _calls = {}  # (pdl, "YYYY-MM-DD") -> count

    @classmethod
    def _key(cls, pdl):
        return (str(pdl), datetime.now().strftime("%Y-%m-%d"))

    @classmethod
    def consume(cls, pdl):
        """True si l'appel est autorisé (et comptabilisé), False si budget épuisé."""
        key = cls._key(pdl)
        count = cls._calls.get(key, 0)
        if count >= DAILY_CALL_BUDGET_PER_PDL:
            logging.warning(
                f"Budget d'appels Conso API épuisé pour {pdl} "
                f"({DAILY_CALL_BUDGET_PER_PDL}/jour) — reprise demain. "
                "Un volume aussi élevé signale un comportement en boucle."
            )
            return False
        cls._calls[key] = count + 1
        return True

    @classmethod
    def count(cls, pdl):
        return cls._calls.get(cls._key(pdl), 0)
