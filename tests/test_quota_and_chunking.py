import dataclasses
from datetime import datetime, timedelta, timezone

import pytest


@dataclasses.dataclass
class MockResponse:
    status_code: int
    text: str = ""


QUOTA_TEXT = (
    '{"code":"900804","message":"Message throttled out",'
    '"description":"You have exceeded your quota .You can access API after 2099-Jan-01 14:00:00+0000 UTC",'
    '"nextAccessTime":"2099-Jan-01 14:00:00+0000 UTC"}'
)


@pytest.fixture(autouse=True)
def reset_quota():
    from models.query import Query

    Query.quota_blocked_until = None
    yield
    Query.quota_blocked_until = None


def test_quota_error_blocks_following_calls(mocker):
    from models.query import Query

    m_request = mocker.patch("models.query.requests.request", return_value=MockResponse(429, QUOTA_TEXT))

    first = Query(endpoint="http://x/daily").get()
    assert first.status_code == 429
    assert Query.quota_is_blocked()
    expected = datetime(2099, 1, 1, 14, 0, 0, tzinfo=timezone.utc).astimezone().replace(tzinfo=None)
    assert Query.quota_blocked_until == expected

    second = Query(endpoint="http://x/detail").get()
    assert second.status_code == 429
    assert "Quota" in second.text
    assert m_request.call_count == 1


def test_quota_block_expires(mocker):
    from models.query import Query

    m_request = mocker.patch("models.query.requests.request", return_value=MockResponse(200, "{}"))
    Query.quota_blocked_until = datetime.now() - timedelta(seconds=1)

    response = Query(endpoint="http://x/daily").get()

    assert response.status_code == 200
    assert m_request.call_count == 1
    assert not Query.quota_is_blocked()


def test_quota_without_next_access_time_uses_default_pause(mocker):
    from models.query import Query

    mocker.patch(
        "models.query.requests.request",
        return_value=MockResponse(429, '{"code":"900804","message":"Message throttled out"}'),
    )
    Query(endpoint="http://x/daily").get()

    assert Query.quota_is_blocked()
    assert Query.quota_blocked_until > datetime.now() + timedelta(minutes=60)


def test_regular_error_does_not_block(mocker):
    from models.query import Query

    mocker.patch("models.query.requests.request", return_value=MockResponse(404, '{"detail": "not found"}'))
    Query(endpoint="http://x/daily").get()

    assert not Query.quota_is_blocked()


@pytest.mark.parametrize("measure_type", ["consumption", "production"])
def test_daily_get_uses_bounded_windows(mocker, measure_type):
    from models.query_daily import Daily

    calls = []

    def fake_run(self, begin, end):
        calls.append((begin, end))
        return {"error": True, "description": "HTTP 404", "status_code": 404}

    mocker.patch.object(Daily, "run", fake_run)
    d = Daily(headers="any", usage_point_id="pdl1", measure_type=measure_type)
    d.activation_date = None

    d.get()

    assert len(calls) >= 3
    for begin, end in calls:
        assert begin < end
        assert (end - begin).days <= 366
        assert begin >= d.max_days_date - timedelta(seconds=1)
    # fenêtres inclusives : recouvrement d'exactement un jour, jamais de trou
    for (begin, end), (next_begin, next_end) in zip(calls, calls[1:]):
        assert next_end.date() == begin.date()
    assert calls[-1][0] == d.max_days_date


def test_power_get_uses_bounded_windows(mocker):
    from models.query_power import Power

    calls = []

    def fake_run(self, begin, end):
        calls.append((begin, end))
        return {"error": True, "description": "HTTP 404", "status_code": 404}

    mocker.patch.object(Power, "run", fake_run)
    p = Power(headers="any", usage_point_id="pdl1")
    p.activation_date = None

    p.get()

    assert len(calls) >= 3
    for begin, end in calls:
        assert begin < end
        assert (end - begin).days <= 366
        assert begin >= p.max_days_date - timedelta(seconds=1)
    for (begin, end), (next_begin, next_end) in zip(calls, calls[1:]):
        assert next_end.date() == begin.date()


def test_blacklisted_empty_day_is_not_missing():
    from init import DB

    day = datetime(2025, 3, 10)
    DB.insert_daily(usage_point_id="pdl1", date=day, value=0, blacklist=1, measurement_direction="consumption")

    result = DB.get_daily("pdl1", day, day, "consumption")

    assert result["missing_data"] is False


def test_empty_day_not_blacklisted_is_missing():
    from init import DB

    day = datetime(2025, 3, 11)
    DB.insert_daily(usage_point_id="pdl1", date=day, value=0, blacklist=0, measurement_direction="consumption")

    result = DB.get_daily("pdl1", day, day, "consumption")

    assert result["missing_data"] is True


def test_blacklist_is_sticky_on_new_failure():
    from init import DB

    day = datetime(2025, 3, 12)
    DB.insert_daily(usage_point_id="pdl1", date=day, value=0, blacklist=1, measurement_direction="consumption")

    DB.daily_fail_increment(usage_point_id="pdl1", date=day, measurement_direction="consumption")

    assert DB.get_daily_date("pdl1", day, "consumption").blacklist == 1


def test_next_access_time_parsing_is_locale_independent():
    import locale

    from models.query import Query

    previous = locale.setlocale(locale.LC_TIME)
    try:
        locale.setlocale(locale.LC_TIME, "fr_FR.UTF-8")
    except locale.Error:
        pytest.skip("locale fr_FR indisponible")
    try:
        parsed = Query._parse_next_access_time("2026-Nov-29 14:00:00+0000 UTC")
    finally:
        locale.setlocale(locale.LC_TIME, previous)

    expected = datetime(2026, 11, 29, 14, 0, 0, tzinfo=timezone.utc).astimezone().replace(tzinfo=None)
    assert parsed == expected


def test_daily_get_stops_at_activation_date(mocker):
    from models.query_daily import Daily

    calls = []

    def fake_run(self, begin, end):
        calls.append((begin, end))
        return {"error": True, "description": "HTTP 404", "status_code": 404}

    mocker.patch.object(Daily, "run", fake_run)
    d = Daily(headers="any", usage_point_id="pdl1", measure_type="consumption")
    activation = datetime.now() - timedelta(days=400)
    d.activation_date = activation
    d.max_days_date = datetime.utcnow() - timedelta(days=3000)

    d.get()

    assert len(calls) == 2
    assert calls[-1][0] == activation


def test_successful_response_does_not_block(mocker):
    """Une réponse 200 contenant la sous-chaîne 900804 ne doit pas bloquer."""
    from models.query import Query

    payload = '{"meter_reading": {"usage_point_id": "25900804655430", "interval_reading": []}}'
    mocker.patch("models.query.requests.request", return_value=MockResponse(200, payload))
    Query(endpoint="http://x/daily").get()

    assert not Query.quota_is_blocked()


def test_rte_endpoints_bypass_quota_block(mocker):
    """Tempo/ecowatt (RTE) ne consomment pas le quota Enedis : pas de blocage."""
    from models.query import Query

    m_request = mocker.patch("models.query.requests.request", return_value=MockResponse(200, "{}"))
    Query.quota_blocked_until = datetime.now() + timedelta(hours=1)

    response = Query(endpoint="https://gw.myelectricaldata.fr/rte/tempo/2023-01-01/2026-01-01").get()

    assert response.status_code == 200
    assert m_request.call_count == 1

    meter_response = Query(endpoint="https://gw.myelectricaldata.fr/daily_consumption/123/start/a/end/b").get()
    assert meter_response.status_code == 429
    assert m_request.call_count == 1


def test_detail_backfill_capped_per_cycle(mocker):
    """Le backfill de détail ne tire pas plus de 8 requêtes API par cycle."""
    from models.query_detail import Detail

    api_calls = []

    def fake_run(self, begin, end):
        api_calls.append((begin, end))
        return {"error": True, "description": "HTTP 404", "status_code": 404}

    mocker.patch.object(Detail, "run", fake_run)
    mocker.patch("models.database.Database.get_detail", return_value={"missing_data": True, "date": {}, "count": 0})
    d = Detail(headers="any", usage_point_id="pdl1", measure_type="consumption")
    d.activation_date = None

    d.get()

    assert len(api_calls) == 8
