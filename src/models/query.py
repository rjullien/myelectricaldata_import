import json
import logging
import re
import types
from datetime import datetime, timedelta, timezone

import requests

from dependencies import str2bool
from init import CONFIG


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
        # Les endpoints RTE (tempo/ecowatt) ne consomment pas le quota Enedis :
        # ils ne doivent pas être bloqués par le circuit breaker.
        if self.quota_is_blocked() and "/rte/" not in self.endpoint:
            logging.info(f"[GET] {self.endpoint} bloqué localement : quota Enedis épuisé, attente reset.")
            return self.blocked_response()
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
