from fastapi.testclient import TestClient

from agent_harness.api.app import app


def test_health_checks_report_ready_and_database_failure(tmp_path, monkeypatch):
    monkeypatch.setenv('HARNESS_DATABASE_URL', f'sqlite+aiosqlite:///{tmp_path}/harness.db')
    monkeypatch.setenv('INFERENCE_API_KEY', 'test')
    monkeypatch.setenv('HARNESS_MCP_DEMO_ENABLED', '0')
    with TestClient(app) as client:
        assert client.get('/health/live').json() == {'status': 'ok'}
        assert client.get('/health/ready').json() == {'status': 'ready'}
        sessions = app.state.sessions
        def unavailable():
            raise RuntimeError('sensitive connection information')
        app.state.sessions = unavailable
        try:
            response = client.get('/health/ready')
            assert response.status_code == 503
            assert response.json() == {'status': 'not_ready'}
            assert client.get('/health/live').status_code == 200
        finally:
            app.state.sessions = sessions


def test_readiness_is_unavailable_while_draining(tmp_path, monkeypatch):
    monkeypatch.setenv('HARNESS_DATABASE_URL', f'sqlite+aiosqlite:///{tmp_path}/harness.db')
    monkeypatch.setenv('INFERENCE_API_KEY', 'test')
    monkeypatch.setenv('HARNESS_MCP_DEMO_ENABLED', '0')
    with TestClient(app) as client:
        app.state.ready = False
        assert client.get('/health/ready').status_code == 503
