from datetime import datetime, timedelta
from types import SimpleNamespace


def test_stat_tempo_missing_color_does_not_crash(mocker):
    from models.stat import Stat

    mocker.patch("models.stat.DB")
    stat = Stat.__new__(Stat)
    stat.usage_point_id = "12345678901234"
    stat.measurement_direction = "consumption"
    stat.date_format = "%Y-%m-%d"

    yesterday = datetime.combine(datetime.now() - timedelta(days=1), datetime.min.time())
    detail_rows = [
        SimpleNamespace(date=yesterday.replace(hour=3, minute=0), value=1000, interval=30),
        SimpleNamespace(date=yesterday.replace(hour=12, minute=0), value=2000, interval=30),
        SimpleNamespace(date=yesterday.replace(hour=23, minute=0), value=500, interval=30),
    ]
    stat.db = SimpleNamespace(
        get_detail_range=lambda *args, **kwargs: detail_rows,
        get_tempo_range=lambda *args, **kwargs: [],
    )

    result = stat.tempo(0)
    assert result["value"] == {
        "blue_hc": 0,
        "blue_hp": 0,
        "white_hc": 0,
        "white_hp": 0,
        "red_hc": 0,
        "red_hp": 0,
    }


def test_stat_tempo_partial_missing_color_keeps_known_intervals(mocker):
    from models.stat import Stat

    mocker.patch("models.stat.DB")
    stat = Stat.__new__(Stat)
    stat.usage_point_id = "12345678901234"
    stat.measurement_direction = "consumption"
    stat.date_format = "%Y-%m-%d"

    yesterday = datetime.combine(datetime.now() - timedelta(days=1), datetime.min.time())
    detail_rows = [
        SimpleNamespace(date=yesterday.replace(hour=3, minute=0), value=1000, interval=30),
        SimpleNamespace(date=yesterday.replace(hour=12, minute=0), value=2000, interval=30),
        SimpleNamespace(date=yesterday.replace(hour=23, minute=0), value=500, interval=30),
    ]

    def fake_get_tempo_range(begin, end):
        if begin.date() == yesterday.date():
            return [SimpleNamespace(color="WHITE")]
        return []

    stat.db = SimpleNamespace(
        get_detail_range=lambda *args, **kwargs: detail_rows,
        get_tempo_range=fake_get_tempo_range,
    )

    result = stat.tempo(0)
    assert result["value"]["white_hp"] == 1000.0
    # 22:00-23:59 belongs to the current Tempo day (D), not D+1
    assert result["value"]["white_hc"] == 250.0
    # 00:00-05:59 belongs to D-1 (missing in fake DB) and is skipped without crashing
    assert result["value"]["blue_hc"] == 0


def test_tempo_fetch_short_cache_and_targeted_season(mocker, requests_mock):
    from models.query_tempo import TEMPO_API_BASE, Tempo

    tempo = Tempo()
    tempo.valid_date = datetime(2026, 12, 22, 0, 0)
    cached_row = SimpleNamespace(date=datetime(2026, 9, 5, 0, 0), color="BLUE")

    m_get = mocker.patch.object(tempo.db, "get_tempo", return_value=[cached_row])
    m_set = mocker.patch.object(tempo.db, "set_tempo")

    requests_mock.get(
        f"{TEMPO_API_BASE}/joursTempo?periode=2026-2027",
        json=[
            {"dateJour": "2026-12-21", "codeJour": 2},
            {"dateJour": "2026-12-22", "codeJour": 3},
            {"dateJour": "2026-12-23", "codeJour": 0},
        ],
        status_code=200,
    )

    res = tempo.fetch()
    assert m_get.call_count == 1
    assert res == {"2026-12-21": "WHITE", "2026-12-22": "RED"}
    assert m_set.call_count == 2


def test_tempo_fetch_price_maps_api_couleur_tempo(mocker, requests_mock):
    from models.query_tempo import TEMPO_API_BASE, Tempo

    tempo = Tempo()
    m_set_cfg = mocker.patch.object(tempo.db, "set_tempo_config")

    requests_mock.get(
        f"{TEMPO_API_BASE}/tarifs",
        json={
            "bleuHC": 0.1356,
            "bleuHP": 0.1654,
            "blancHC": 0.1536,
            "blancHP": 0.1921,
            "rougeHC": 0.1615,
            "rougeHP": 0.7295,
        },
        status_code=200,
    )

    res = tempo.fetch_price()
    assert res["error"] is False
    m_set_cfg.assert_called_once_with(
        "price",
        {
            "blue_hc": "0.1356",
            "blue_hp": "0.1654",
            "white_hc": "0.1536",
            "white_hp": "0.1921",
            "red_hc": "0.1615",
            "red_hp": "0.7295",
        },
    )


def test_tempo_calc_day_does_not_mutate_totals_and_ignores_unknown(mocker):
    from models.query_tempo import Tempo

    tempo = Tempo()
    mocker.patch.object(
        tempo.db,
        "get_tempo_range",
        return_value=[
            SimpleNamespace(color="BLUE"),
            SimpleNamespace(color="RED"),
            SimpleNamespace(color="UNKNOWN"),
        ],
    )
    m_set_cfg = mocker.patch.object(tempo.db, "set_tempo_config")

    res = tempo.calc_day()
    assert res == {"red": 21, "white": 43, "blue": 299}
    assert tempo.total_tempo_days == {"red": 22, "white": 43, "blue": 300}
    m_set_cfg.assert_called_once_with("days", res)


def test_query_does_not_block_api_couleur_tempo_when_enedis_quota_blocked(requests_mock):
    from models.query import Query

    Query.quota_blocked_until = datetime.now() + timedelta(minutes=30)
    try:
        url = "https://www.api-couleur-tempo.fr/api/tarifs"
        requests_mock.get(url, json={"bleuHC": 0.1356}, status_code=200)
        resp = Query(endpoint=url).get()
        assert resp.status_code == 200
    finally:
        Query.quota_blocked_until = None
