import logging
from datetime import datetime
from dateutil.relativedelta import relativedelta
import pytest
from test_jobs import job
from tests.conftest import contains_logline


VALID_TEMPO_DAYS = [
    {"dateJour": "2026-12-20", "codeJour": 1, "periode": "2026-2027", "libCouleur": "Bleu"},
    {"dateJour": "2026-12-21", "codeJour": 2, "periode": "2026-2027", "libCouleur": "Blanc"},
    {"dateJour": "2026-12-22", "codeJour": 0, "periode": "2026-2027", "libCouleur": "Inconnu"},
]
VALID_TEMPO_PRICES = {
    "bleuHC": 0.1356,
    "bleuHP": 0.1654,
    "blancHC": 0.1536,
    "blancHP": 0.1921,
    "rougeHC": 0.1615,
    "rougeHP": 0.7295,
}


@pytest.mark.parametrize(
    "days_response, price_response, status_code",
    [
        (None, None, 200),
        (None, None, 500),
        (VALID_TEMPO_DAYS, VALID_TEMPO_PRICES, 200),
    ],
)
def test_get_tempo(mocker, job, caplog, requests_mock, days_response, price_response, status_code):
    from models.query_tempo import TEMPO_API_BASE, Tempo

    start_dt = datetime.now() - relativedelta(years=3)
    end_dt = datetime.now() + relativedelta(days=2)
    periods = Tempo._tempo_periods(start_dt, end_dt)

    m_db_get_tempo = mocker.patch("models.database.Database.get_tempo", return_value=[])
    m_db_get_tempo_range = mocker.patch("models.database.Database.get_tempo_range", return_value=[])
    m_db_set_tempo_config = mocker.patch("models.database.Database.set_tempo_config")
    m_db_set_tempo = mocker.patch("models.database.Database.set_tempo")

    for period in periods:
        requests_mock.get(
            f"{TEMPO_API_BASE}/joursTempo?periode={period}",
            json=days_response,
            status_code=status_code,
        )
    requests_mock.get(
        f"{TEMPO_API_BASE}/tarifs",
        json=price_response,
        status_code=status_code,
    )

    job.get_tempo()

    assert contains_logline(caplog, "RÉCUPÉRATION DES DONNÉES TEMPO :", logging.INFO)
    assert m_db_get_tempo.call_count == 1
    assert m_db_get_tempo_range.call_count == 1
    if status_code != 200:
        assert m_db_set_tempo.call_count == 0
        # calc_day still persists remaining days, fetch_price does not overwrite prices on error
        assert m_db_set_tempo_config.call_count == 1
    elif days_response:
        # 2 known days per mocked season (codeJour 0 is skipped)
        assert m_db_set_tempo.call_count == 2 * len(periods)
        assert m_db_set_tempo_config.call_count == 2
        assert not contains_logline(
            caplog,
            "{'error': True, 'description': 'Erreur lors de la récupération de données Tempo.'}",
            logging.ERROR,
        )
    else:
        assert m_db_set_tempo.call_count == 0
        assert m_db_set_tempo_config.call_count == 1
        assert contains_logline(
            caplog,
            "{'error': True, 'description': 'Erreur lors de la récupération de données Tempo.'}",
            logging.ERROR,
        )
