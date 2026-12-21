import json
import logging
import traceback
from datetime import datetime, timedelta

from dateutil.relativedelta import relativedelta

from config import URL
from dependencies import title
from init import CONFIG, DB
from models.query import Query


TEMPO_API_BASE = "https://www.api-couleur-tempo.fr/api"
TEMPO_CODE_TO_COLOR = {
    1: "BLUE",
    2: "WHITE",
    3: "RED",
}
TEMPO_PRICE_KEY_MAP = {
    "bleuHC": "blue_hc",
    "bleuHP": "blue_hp",
    "blancHC": "white_hc",
    "blancHP": "white_hp",
    "rougeHC": "red_hc",
    "rougeHP": "red_hp",
}


class Tempo:
    def __init__(self):
        self.config = CONFIG
        self.db = DB
        self.url = URL
        self.tempo_api_base = TEMPO_API_BASE
        self.valid_date = datetime.combine(datetime.now() + relativedelta(days=1), datetime.min.time())
        self.nb_check_day = 31
        self.total_tempo_days = {
            "red": 22,
            "white": 43,
            "blue": 300,
        }

    @staticmethod
    def _tempo_season_start_year(dt):
        return dt.year if dt.month >= 9 else dt.year - 1

    @classmethod
    def _tempo_periods(cls, start_date, end_date):
        first_year = cls._tempo_season_start_year(start_date)
        last_year = cls._tempo_season_start_year(end_date)
        return [f"{y}-{y + 1}" for y in range(first_year, last_year + 1)]

    @staticmethod
    def _error_detail(query_response, fallback):
        text = getattr(query_response, "text", "") or ""
        try:
            payload = json.loads(text)
            if isinstance(payload, dict) and payload.get("detail"):
                return payload["detail"]
        except Exception:
            pass
        status = getattr(query_response, "status_code", "?")
        return f"{fallback} (HTTP {status})"

    def run(self, periods=None):
        if periods is None:
            start_dt = datetime.now() - relativedelta(years=3)
            end_dt = datetime.now() + relativedelta(days=2)
            periods = self._tempo_periods(start_dt, end_dt)

        collected = {}
        last_error = None
        for period in periods:
            target = f"{self.tempo_api_base}/joursTempo?periode={period}"
            query_response = Query(endpoint=target).get()
            if query_response.status_code != 200:
                last_error = self._error_detail(
                    query_response,
                    f"Erreur lors de la récupération des données Tempo ({period})",
                )
                logging.error(last_error)
                continue
            try:
                response_json = json.loads(query_response.text)
                if not isinstance(response_json, list):
                    raise ValueError("Réponse api-couleur-tempo inattendue (liste attendue)")
                for item in response_json:
                    if not isinstance(item, dict):
                        continue
                    code = item.get("codeJour")
                    date_str = item.get("dateJour")
                    color = TEMPO_CODE_TO_COLOR.get(code)
                    if not date_str or not color:
                        continue
                    parsed_date = datetime.strptime(date_str, "%Y-%m-%d")
                    self.db.set_tempo(parsed_date, color)
                    collected[date_str] = color
            except Exception as e:
                logging.error(e)
                traceback.print_exc()
                last_error = "Erreur lors de la récupération de données Tempo."

        if collected:
            return collected
        return {
            "error": True,
            "description": last_error or "Erreur lors de la récupération de données Tempo.",
        }

    def get(self):
        data = self.db.get_tempo()
        output = {}
        for d in data:
            if hasattr(d, "date") and hasattr(d, "color"):
                output[d.date] = d.color
        return output

    def fetch(self):
        current_cache = self.db.get_tempo()
        result = {}
        if not current_cache:
            # No cache
            title(f"No cache")
            result = self.run()
        else:
            valid_date = self.valid_date
            missing_date = False
            for i in range(self.nb_check_day):
                if i >= len(current_cache) or current_cache[i].date != valid_date:
                    missing_date = True
                    break
                valid_date = valid_date - relativedelta(days=1)
            if missing_date:
                # Re-fetch only the missing season(s) when cache already exists
                oldest_missing = min(
                    current_cache[0].date,
                    self.valid_date - relativedelta(days=self.nb_check_day - 1),
                )
                periods = self._tempo_periods(oldest_missing, self.valid_date)
                result = self.run(periods=periods)
            else:
                logging.info(" => Toutes les données sont déjà en cache.")
        if "error" not in result:
            for key, value in result.items():
                logging.info(f"{key}: {value}")
        else:
            logging.error(result)
            return "OK"
        return result

    def calc_day(self):
        """
        Calculates the number of days left for each color based on the current date.

        Args:
            None

        Returns:
            A dictionary containing the number of days left for each color.

        """
        now = datetime.now()
        begin = datetime.combine(now.replace(month=9, day=1), datetime.min.time())
        if now < begin:
            begin = begin.replace(year=int(now.strftime("%Y")) - 1)
        end = datetime.combine(begin - timedelta(hours=5), datetime.max.time()).replace(
            year=int(begin.strftime("%Y")) + 1
        )
        current_tempo_day = self.db.get_tempo_range(begin=begin, end=end)
        result = dict(self.total_tempo_days)
        for day in current_tempo_day:
            color_key = day.color.lower()
            if color_key in result:
                result[color_key] -= 1
        self.db.set_tempo_config("days", result)
        return result

    def fetch_day(self):
        target = f"{self.url}/edf/tempo/days"
        query_response = Query(endpoint=target).get()
        if query_response.status_code == 200:
            try:
                response_json = json.loads(query_response.text)
                self.db.set_tempo_config("days", response_json)
                response = {"error": False, "description": "", "items": response_json}
                logging.info(" => Toutes les valeurs sont misent à jours.")
            except Exception as e:
                logging.error(e)
                traceback.print_exc()
                response = {
                    "error": True,
                    "description": "Erreur lors de la récupération de jours Tempo.",
                }
            return response
        else:
            return {
                "error": True,
                "description": self._error_detail(
                    query_response,
                    "Erreur lors de la récupération de jours Tempo.",
                ),
            }

    def fetch_price(self):
        target = f"{self.tempo_api_base}/tarifs"
        query_response = Query(endpoint=target).get()
        if query_response.status_code == 200:
            try:
                response_json = json.loads(query_response.text)
                if not isinstance(response_json, dict):
                    raise ValueError("Réponse tarifs Tempo inattendue")
                mapped = {}
                for src_key, dst_key in TEMPO_PRICE_KEY_MAP.items():
                    if src_key not in response_json:
                        raise KeyError(f"Tarif Tempo manquant : {src_key}")
                    mapped[dst_key] = str(response_json[src_key])
                self.db.set_tempo_config("price", mapped)
                response = {"error": False, "description": "", "items": mapped}
                logging.info(" => Toutes les valeurs sont misent à jours.")
            except Exception as e:
                logging.error(e)
                traceback.print_exc()
                response = {
                    "error": True,
                    "description": "Erreur lors de la récupération des tarifs Tempo.",
                }
            return response
        else:
            return {
                "error": True,
                "description": self._error_detail(
                    query_response,
                    "Erreur lors de la récupération des tarifs Tempo.",
                ),
            }
