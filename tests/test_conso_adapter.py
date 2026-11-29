import dataclasses
import json
from datetime import datetime

import pytest


@dataclasses.dataclass
class MockResponse:
    status_code: int
    text: str = ""


V2_DAILY = {
    "idPrm": "12345678901234",
    "etapeMetier": "BRUT",
    "periode": {"dateDebut": "2026-11-20", "dateFin": "2026-11-23"},
    "typeValeur": "ENERGIE",
    "modeCalcul": "BRUT",
    "pas": "P1D",
    "grandeur": [
        {
            "grandeurMetier": "CONS",
            "grandeurPhysique": "EA",
            "unite": "Wh",
            "points": [
                {"d": "2026-11-21", "v": "8123"},
                {"d": "2026-11-20", "v": "7000"},
                {"d": "2026-11-22", "v": None},
            ],
            "calendrier": [],
        }
    ],
    "contexte": [],
}

# Format réel observé sur l'API le 29/11/2026 : datetime naïf local,
# d = FIN d'intervalle (premier point du jour à 00:30).
V2_LOAD_CURVE = {
    "idPrm": "12345678901234",
    "pas": None,
    "grandeur": [
        {
            "grandeurMetier": "PROD",
            "unite": "W",
            "points": [
                {"v": "1928", "d": "2026-11-26 00:30:00", "p": "PT30M", "n": "B", "iv": "0", "ec": "0"},
                {"v": "1140", "d": "2026-11-26 01:00:00", "p": "PT30M", "n": "B", "iv": "0", "ec": "0"},
            ],
        }
    ],
}

V2_POWER = {
    "pas": "P1D",
    "grandeur": [{"unite": "VA", "points": [{"d": "2026-11-21T18:42:00+01:00", "v": "5340"}]}],
}

PDL = "12345678901234"
LEGACY = "https://myelectricaldata.fr/{t}/" + PDL + "/start/2026-11-20/end/2026-11-23/cache/"


@pytest.fixture(autouse=True)
def reset_guards():
    import models.conso_adapter as adapter
    from models.conso_adapter import DailyCallBudget, IPBlockGuard
    from models.query import Query

    IPBlockGuard.blocked = False
    DailyCallBudget._calls = {}
    Query.quota_blocked_until = None
    adapter._last_success_at = None
    adapter._force_window_until = None
    yield
    IPBlockGuard.blocked = False
    DailyCallBudget._calls = {}
    adapter._last_success_at = None
    adapter._force_window_until = None


@pytest.fixture
def window_open(mocker):
    mocker.patch("models.query.import_window_open", return_value=True)


def test_match_legacy_endpoints():
    from models.conso_adapter import match_legacy_endpoint

    for t in (
        "daily_consumption",
        "consumption_load_curve",
        "daily_consumption_max_power",
        "daily_production",
        "production_load_curve",
    ):
        assert match_legacy_endpoint(LEGACY.format(t=t)) == (t, PDL, "2026-11-20", "2026-11-23")
    # Endpoints non-mesure : jamais redirigés
    assert match_legacy_endpoint("https://myelectricaldata.fr/rte/tempo/2026-11-01/2026-11-30") is None
    assert match_legacy_endpoint(f"https://myelectricaldata.fr/contracts/{PDL}/cache") is None
    assert match_legacy_endpoint(f"https://myelectricaldata.fr/valid_access/{PDL}/cache") is None


def test_build_conso_url():
    from models.conso_adapter import build_conso_url

    assert build_conso_url("daily_production", PDL, "2026-11-20", "2026-11-23") == (
        f"https://conso.boris.sh/api/production_quotidienne?pointId={PDL}&dateDebut=2026-11-20&dateFin=2026-11-23"
    )
    assert "mesuresPas=P1D&grandeurPhysique=PMA" in build_conso_url(
        "daily_consumption_max_power", PDL, "2026-11-20", "2026-11-23"
    )


def test_headers_bearer_and_user_agent():
    from models.conso_adapter import conso_headers

    out = conso_headers({"Authorization": "abc.def.ghi", "call-service": "myelectricaldata"})
    assert out["Authorization"] == "Bearer abc.def.ghi"
    assert "call-service" not in out
    assert "rjullien" in out["User-Agent"]
    assert conso_headers({"Authorization": "Bearer x"})["Authorization"] == "Bearer x"


def test_transform_daily_sorted_and_skips_null():
    from models.conso_adapter import transform_v2_response

    out = json.loads(transform_v2_response("daily_consumption", json.dumps(V2_DAILY)))
    readings = out["meter_reading"]["interval_reading"]
    assert readings == [
        {"date": "2026-11-20", "value": "7000"},
        {"date": "2026-11-21", "value": "8123"},
    ]


def test_transform_load_curve_end_of_interval_passthrough():
    """V2 d = FIN d'intervalle (données réelles) : la date passe telle quelle."""
    from models.conso_adapter import transform_v2_response

    out = json.loads(transform_v2_response("production_load_curve", json.dumps(V2_LOAD_CURVE)))
    readings = out["meter_reading"]["interval_reading"]
    assert readings[0] == {"date": "2026-11-26 00:30:00", "value": "1928", "interval_length": "30"}
    assert readings[1]["date"] == "2026-11-26 01:00:00"


def test_transform_load_curve_utc_converted_to_paris():
    from models.conso_adapter import transform_v2_response

    body = {"pas": "PT30M", "grandeur": [{"points": [{"d": "2026-07-01T10:00:00Z", "v": "1"}]}]}
    readings = json.loads(transform_v2_response("consumption_load_curve", json.dumps(body)))["meter_reading"][
        "interval_reading"
    ]
    # Variante ISO avec offset : convertie en heure de Paris (10:00 UTC = 12:00 en été)
    assert readings[0]["date"] == "2026-07-01 12:00:00"


def test_transform_power_keeps_event_time():
    from models.conso_adapter import transform_v2_response

    readings = json.loads(transform_v2_response("daily_consumption_max_power", json.dumps(V2_POWER)))[
        "meter_reading"
    ]["interval_reading"]
    assert readings == [{"date": "2026-11-21 18:42:00", "value": "5340"}]


def test_transform_rejects_unknown_body():
    from models.conso_adapter import transform_v2_response

    assert transform_v2_response("daily_consumption", "not json") is None
    assert transform_v2_response("daily_consumption", json.dumps({"meter_reading": {}})) is None


def test_legacy_parsers_accept_transformed_load_curve():
    """Le parseur legacy de query_detail lit date/interval_length : format compatible."""
    import re
    from datetime import timedelta

    from models.conso_adapter import transform_v2_response

    readings = json.loads(transform_v2_response("production_load_curve", json.dumps(V2_LOAD_CURVE)))[
        "meter_reading"
    ]["interval_reading"]
    r = readings[0]
    interval = re.findall(r"\d+", r["interval_length"])[0]
    start = datetime.strptime(r["date"], "%Y-%m-%d %H:%M:%S") - timedelta(minutes=int(interval))
    # Le parseur legacy soustrait l'intervalle : il doit retomber sur le début réel.
    assert start == datetime(2026, 11, 26, 0, 0)


def test_query_routes_metering_to_conso_api(mocker, window_open):
    from models.query import Query

    m = mocker.patch("models.query.requests.request", return_value=MockResponse(200, json.dumps(V2_DAILY)))
    resp = Query(endpoint=LEGACY.format(t="daily_consumption"), headers={"Authorization": "tok"}).get()
    assert resp.status_code == 200
    assert json.loads(resp.text)["meter_reading"]["interval_reading"][0]["date"] == "2026-11-20"
    kwargs = m.call_args.kwargs
    assert kwargs["url"].startswith("https://conso.boris.sh/api/consommation_quotidienne?pointId=")
    assert kwargs["headers"]["Authorization"] == "Bearer tok"


def test_query_rte_not_redirected(mocker, window_open):
    from models.query import Query

    m = mocker.patch("models.query.requests.request", return_value=MockResponse(200, "{}"))
    Query(endpoint="https://myelectricaldata.fr/rte/tempo/2026-11-01/2026-11-30").get()
    assert m.call_args.kwargs["url"].startswith("https://myelectricaldata.fr/rte/")


def test_outside_window_no_network_call(mocker):
    from models.query import Query

    mocker.patch("models.query.import_window_open", return_value=False)
    m = mocker.patch("models.query.requests.request")
    resp = Query(endpoint=LEGACY.format(t="daily_consumption"), headers={"Authorization": "t"}).get()
    assert resp.status_code == 429
    assert "detail" in json.loads(resp.text)
    m.assert_not_called()


def test_daily_budget_caps_calls_per_pdl(mocker, window_open):
    from models.conso_adapter import DAILY_CALL_BUDGET_PER_PDL
    from models.query import Query

    m = mocker.patch("models.query.requests.request", return_value=MockResponse(500, '{"message":"x"}'))
    for _ in range(DAILY_CALL_BUDGET_PER_PDL + 5):
        Query(endpoint=LEGACY.format(t="daily_consumption"), headers={"Authorization": "t"}).get()
    assert m.call_count == DAILY_CALL_BUDGET_PER_PDL
    # Un autre PDL garde son propre budget
    other = LEGACY.format(t="daily_consumption").replace(PDL, "99999999999999")
    Query(endpoint=other, headers={"Authorization": "t"}).get()
    assert m.call_count == DAILY_CALL_BUDGET_PER_PDL + 1


def test_ip_block_stops_everything(mocker, window_open):
    from models.query import Query

    m = mocker.patch(
        "models.query.requests.request",
        return_value=MockResponse(403, "<html>Sorry, you have been blocked</html>"),
    )
    first = Query(endpoint=LEGACY.format(t="daily_consumption"), headers={"Authorization": "t"}).get()
    assert first.status_code == 403
    second = Query(endpoint=LEGACY.format(t="daily_production"), headers={"Authorization": "t"}).get()
    assert second.status_code == 403
    assert m.call_count == 1


def test_error_body_has_detail_for_legacy_parsers(mocker, window_open):
    from models.query import Query

    mocker.patch(
        "models.query.requests.request",
        return_value=MockResponse(401, '{"status":401,"message":"Votre token est invalide"}'),
    )
    resp = Query(endpoint=LEGACY.format(t="daily_consumption"), headers={"Authorization": "t"}).get()
    assert resp.status_code == 401
    assert json.loads(resp.text)["detail"] == "Votre token est invalide"


def test_import_window():
    from models.conso_adapter import import_window_open

    assert import_window_open(datetime(2026, 11, 29, 7, 0))
    assert import_window_open(datetime(2026, 11, 29, 18, 0))
    assert not import_window_open(datetime(2026, 11, 29, 3, 0))


def test_catchup_afternoon_open_until_success_then_grace():
    """Rattrapage après-midi déterministe (now passé explicitement)."""
    import models.conso_adapter as adapter
    from datetime import timedelta

    from models.conso_adapter import import_window_open

    afternoon = datetime(2026, 11, 29, 14, 0)  # hors fenêtres nominales
    # Aucun succès du jour : rattrapage ouvert
    adapter._last_success_at = None
    assert import_window_open(afternoon)
    # Succès il y a 5 min aujourd'hui : grâce — la passe peut finir
    adapter._last_success_at = afternoon - timedelta(minutes=5)
    assert import_window_open(afternoon)
    # Succès il y a 1 h aujourd'hui : fermé, la passe est réputée terminée
    adapter._last_success_at = afternoon - timedelta(hours=1)
    assert not import_window_open(afternoon)
    # Avant midi, pas de rattrapage même sans succès (la fenêtre du matin est passée)
    adapter._last_success_at = None
    assert not import_window_open(datetime(2026, 11, 29, 3, 0))

    real_now = datetime.now()
    # Après-midi sans aucun succès du jour : rattrapage ouvert
    assert import_window_open()
    # Un succès il y a une heure aujourd'hui : fermé hors fenêtre
    adapter._last_success_at = real_now - __import__("datetime").timedelta(hours=1)
    if not (6 * 60 <= real_now.hour * 60 + real_now.minute <= 11 * 60 + 30 or 17 * 60 <= real_now.hour * 60 + real_now.minute <= 20 * 60):
        assert not import_window_open()
    # Un succès il y a 5 minutes : grâce, la passe peut finir
    adapter._last_success_at = real_now - __import__("datetime").timedelta(minutes=5)
    if real_now.hour >= 12:
        assert import_window_open()
