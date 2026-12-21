import json
import logging
import re
import types
from datetime import datetime, timedelta, timezone

import requests

from dependencies import str2bool
from init import CONFIG
from models.conso_adapter import (
    DailyCallBudget,
    IPBlockGuard,
    blocked_ip_response,
    build_conso_url,
    conso_headers,
    import_window_open,
    match_legacy_endpoint,
    register_metering_success,
    synthetic_response,
    transform_error_body,
    transform_v2_response,
)


class Query(object):
    # Circuit breaker quota Enedis : quand l'API répond 900804 (throttled),
    # on arrête de tirer des requêtes jusqu'à la fenêtre indiquée, au lieu
    # de brûler le quota restant en appels voués à échouer.
    quota_blocked_until = None

    @classmethod
    def quota_is_blocked(cls):
        if cls.quota_blocked_until is None:
            return False
        if datetime.now() >= cls.quota_blocked_until:
            cls.quota_blocked_until = None
            return False
        return True

    @classmethod
    def register_quota_error(cls, text, status_code=None):
        if not text or not isinstance(text, str):
            return
        # Uniquement sur une réponse en erreur : une valeur de mesure peut
        # contenir la sous-chaîne 900804 dans une réponse 200 légitime.
        if status_code is not None and 200 <= status_code < 400:
            return
        if not re.search(r'"code"\s*:\s*"?900804"?', text) and "throttled out" not in text.lower():
            return
        until = datetime.now() + timedelta(minutes=65)
        match = re.search(r'"nextAccessTime"\s*:\s*"([^"]+)"', text)
        if match:
            parsed = cls._parse_next_access_time(match.group(1))
            if parsed is not None:
                until = max(datetime.now() + timedelta(minutes=1), parsed)
        cls.quota_blocked_until = until
        logging.warning(f"Quota Enedis atteint (900804) — pause des appels API jusqu'à {until}")

    @staticmethod
    def _parse_next_access_time(raw):
        """Format Enedis « 2026-Nov-29 14:00:00+0000 UTC » -> datetime locale naïve.

        Parsing manuel du mois : strptime(%b) dépend de la locale (fr_FR dans
        l'image Docker) et échouerait sur « Nov ».
        """
        match = re.match(r"\s*(\d{4})-([A-Za-z]{3})-(\d{1,2})\s+(\d{1,2}):(\d{2}):(\d{2})", raw or "")
        if not match:
            return None
        months = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
        month = match.group(2).lower()
        if month not in months:
            return None
        try:
            utc = datetime(
                int(match.group(1)),
                months.index(month) + 1,
                int(match.group(3)),
                int(match.group(4)),
                int(match.group(5)),
                int(match.group(6)),
                tzinfo=timezone.utc,
            )
        except ValueError:
            return None
        return utc.astimezone().replace(tzinfo=None)

    @classmethod
    def blocked_response(cls):
        return types.SimpleNamespace(
            status_code=429,
            text=json.dumps({"detail": "Quota Enedis atteint : appel bloqué localement jusqu'à la réinitialisation du quota."}),
        )

    def __init__(self, endpoint, headers=None):
        self.endpoint = endpoint
        self.timeout = 60
        check_ssl = CONFIG.get("ssl")
        if check_ssl and "gateway" in check_ssl:
            self.ssl_valid = str2bool(check_ssl["gateway"])
        else:
            self.ssl_valid = True
        if not headers:
            self.headers = {"Content-Type": "application/x-www-form-urlencoded"}
        else:
            self.headers = headers

    def get(self, params=None):
        logging.debug(f"[GET] Endpoint {self.endpoint}")
        logging.debug(f" - url : {self.endpoint}")
        logging.debug(f" - headers : {self.headers}")
        logging.debug(f" - params : {params}")
        # Les endpoints RTE / api-couleur-tempo.fr ne consomment pas le quota Enedis :
        # ils ne doivent pas être bloqués par le circuit breaker.
        if (
            self.quota_is_blocked()
            and "/rte/" not in self.endpoint
            and "api-couleur-tempo.fr" not in self.endpoint
        ):
            logging.info(f"[GET] {self.endpoint} bloqué localement : quota Enedis épuisé, attente reset.")
            return self.blocked_response()

        # Adaptation Mesure synchrone V2 : les endpoints de mesure legacy
        # (metering data V5, morts fin 2026) sont traduits vers Conso API.
        legacy = match_legacy_endpoint(self.endpoint)
        if legacy is not None and params is None:
            return self._get_conso_api(legacy)

        response = {}
        try:
            response = requests.request(
                "GET",
                headers=self.headers,
                params=params,
                url=self.endpoint,
                timeout=self.timeout,
                verify=self.ssl_valid,
            )
            logging.debug(f"[RESPONSE] : status_code {response.status_code}")
            logging.debug(f" => {response.text}...")
            self.register_quota_error(getattr(response, "text", None), getattr(response, "status_code", None))
        except Exception as e:
            logging.error(e)
        return response

    def _get_conso_api(self, legacy):
        """Appel Conso API (Mesure synchrone V2) pour un endpoint legacy de mesure.

        Garde-fous anti-blocage IP (Conso API bloque sans recours en cas d'abus) :
        - aucun appel hors des fenêtres d'import quotidiennes ;
        - budget d'appels par PDL et par jour ;
        - arrêt définitif si l'IP est bloquée.
        """
        measure_type, pdl, begin, end = legacy
        if IPBlockGuard.is_blocked():
            return blocked_ip_response()
        if not import_window_open():
            logging.debug(f"[GET] {self.endpoint} hors fenêtre d'import — reporté à la prochaine fenêtre.")
            return synthetic_response(
                429,
                json.dumps(
                    {
                        "detail": "Hors fenêtre d'import quotidien : les données Enedis ne sont "
                        "publiées qu'une fois par jour, requête reportée à la prochaine fenêtre."
                    }
                ),
            )
        if not DailyCallBudget.consume(pdl):
            return synthetic_response(
                429,
                json.dumps({"detail": f"Budget d'appels Conso API épuisé pour {pdl} aujourd'hui."}),
            )

        url = build_conso_url(measure_type, pdl, begin, end)
        headers = conso_headers(self.headers)
        try:
            response = requests.request(
                "GET",
                headers=headers,
                url=url,
                timeout=self.timeout,
                verify=self.ssl_valid,
            )
        except Exception as e:
            logging.error(e)
            return synthetic_response(500, json.dumps({"detail": f"Erreur réseau Conso API : {e}"}))

        IPBlockGuard.register(response.status_code, response.text)
        # Les erreurs Enedis V2 peuvent être relayées par Conso API dans le
        # corps (quota partagé de la passerelle) : le circuit breaker historique
        # reste pertinent.
        self.register_quota_error(response.text, response.status_code)
        if response.status_code == 200:
            transformed = transform_v2_response(measure_type, response.text)
            if transformed is not None:
                if json.loads(transformed)["meter_reading"]["interval_reading"]:
                    register_metering_success()
                return synthetic_response(200, transformed)
            logging.error(f"Réponse Conso API inattendue pour {measure_type}/{pdl}, corps non transformable")
            return synthetic_response(
                500, json.dumps({"detail": "Réponse Conso API inattendue (format non reconnu)."})
            )
        logging.warning(f"Conso API erreur {response.status_code} pour {measure_type}/{pdl}")
        return synthetic_response(response.status_code, transform_error_body(response.text, response.status_code))

    def post(self, params=None, data=None):
        logging.debug(f"[POST] Endpoint {self.endpoint}")
        logging.debug(f" - url : {self.endpoint}")
        logging.debug(f" - headers : {self.headers}")
        logging.debug(f" - params : {params}")
        logging.debug(f" - data : {data}")
        response = {}
        try:
            response = requests.request(
                "POST",
                headers=self.headers,
                params=params,
                data=data,
                url=self.endpoint,
                timeout=self.timeout,
                verify=self.ssl_valid,
            )
            logging.debug(f"[RESPONSE] : status_code {response.status_code}")
            logging.debug(f" => {response.text}...")
        except Exception as e:
            logging.error(response)
        return response

    def delete(self, params=None, data=None):
        logging.debug(f"[DELETE] Endpoint {self.endpoint}")
        logging.debug(f" - headers : {self.headers}")
        logging.debug(f" - params : {params}")
        logging.debug(f" - data : {data}")
        response = {}
        try:
            response = requests.request(
                "DELETE",
                headers=self.headers,
                params=params,
                data=data,
                url=self.endpoint,
                timeout=self.timeout,
                verify=self.ssl_valid,
            )
            logging.debug(f"[RESPONSE] : status_code {response.status_code}")
            logging.debug(f" => {response.text}...")
            return response
        except Exception as e:
            logging.error(response)
        return response

    def update(self, params=None, data=None):
        logging.debug(f"[UPDATE] Endpoint {self.endpoint}")
        logging.debug(f" - headers : {self.headers}")
        logging.debug(f" - params : {params}")
        logging.debug(f" - data : {data}")
        response = {}
        try:
            response = requests.request(
                "UPDATE",
                headers=self.headers,
                params=params,
                data=data,
                url=self.endpoint,
                timeout=self.timeout,
                verify=self.ssl_valid,
            )
            logging.debug(f"[RESPONSE] : status_code {response.status_code}")
            logging.debug(f" => {response.text}...")
            return response
        except Exception as e:
            logging.error(response)
        return response

    def put(self, params=None, data=None):
        logging.debug(f"[PUT] Endpoint {self.endpoint}")
        logging.debug(f" - headers : {self.headers}")
        logging.debug(f" - params : {params}")
        logging.debug(f" - data : {data}")
        response = {}
        try:
            response = requests.request(
                "PUT",
                headers=self.headers,
                params=params,
                data=data,
                url=self.endpoint,
                timeout=self.timeout,
                verify=self.ssl_valid,
            )
            logging.debug(f"[RESPONSE] : status_code {response.status_code}")
            logging.debug(f" => {response.text}...")
        except Exception as e:
            logging.error(response)
        return response
