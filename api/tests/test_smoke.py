from tempa_api.main import create_app


def test_app_starts() -> None:
    assert create_app().title == "tempa-api"
