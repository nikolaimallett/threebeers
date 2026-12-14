import pytest
from fastapi.testclient import TestClient

from app.main import create_app


def test_startup_fails_clearly_when_database_not_migrated():
    # The autouse env fixture points the app at a fresh database. Without
    # create_all it stays un-migrated — the exact first-run mistake this
    # guard exists for.
    application = create_app()
    with pytest.raises(RuntimeError, match="alembic upgrade head"):
        with TestClient(application):
            pass
