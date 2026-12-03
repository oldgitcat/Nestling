"""Server-rendered template and request-guard tests without a database."""

from datetime import datetime, timezone
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape
from starlette.requests import Request

from nestling.security import is_cross_site_request

TEMPLATES = Environment(
    loader=FileSystemLoader(
        str(Path(__file__).resolve().parent.parent / "nestling" / "templates")
    ),
    autoescape=select_autoescape(["html"]),
)


def _request(headers):
    raw_headers = [(name.lower().encode(), value.encode()) for name, value in headers.items()]
    return Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/jobs",
            "scheme": "http",
            "server": ("testserver", 80),
            "client": ("127.0.0.1", 12345),
            "query_string": b"",
            "headers": raw_headers,
        }
    )


def test_missing_links_do_not_render_href_none():
    job = {
        "id": "job-1",
        "instruction": "test",
        "status": "queued",
        "created_at": datetime.now(timezone.utc),
    }
    html = TEMPLATES.get_template("index.html").render(
        jobs=[job],
        logs_url_for=lambda _job_id: None,
        trace_url_for=lambda _job_id: None,
        excerpt=lambda text: text,
    )
    assert 'href="None"' not in html
    assert ">Trace</a>" not in html


def test_trace_link_uses_the_grafana_url():
    job = {
        "id": "job-1",
        "instruction": "test",
        "status": "succeeded",
        "created_at": datetime.now(timezone.utc),
    }
    html = TEMPLATES.get_template("index.html").render(
        jobs=[job],
        logs_url_for=lambda _job_id: None,
        trace_url_for=lambda _job_id: "http://grafana/d/nestling-trace?var-trace_id=x",
        excerpt=lambda text: text,
    )
    assert 'href="http://grafana/d/nestling-trace?var-trace_id=x"' in html
    assert ">Trace</a>" in html


def test_index_does_not_reload_the_whole_page_during_editing():
    html = TEMPLATES.get_template("index.html").render(
        jobs=[],
        logs_url_for=lambda _job_id: None,
        trace_url_for=lambda _job_id: None,
        excerpt=lambda text: text,
    )
    assert 'http-equiv="refresh"' not in html
    assert 'id="jobs"' in html
    assert "const editing = [form, filters].some" in html
    assert "running || dirty || editing" in html


def test_job_page_has_a_live_transcript_panel():
    job = {
        "id": "job-1",
        "instruction": "test",
        "status": "running",
        "created_at": datetime.now(timezone.utc),
        "started_at": None,
        "ended_at": None,
        "timeout_seconds": 900,
        "model_id": "test-model",
        "runtime_ref": None,
        "error": None,
        "error_code": None,
        "final_answer": None,
    }
    html = TEMPLATES.get_template("job.html").render(
        job=job,
        inputs=[],
        outputs=[],
        terminal=False,
        cancellable=True,
        active=True,
        logs_url=None,
        trace_url=None,
        trace_id="a" * 32,
    )
    assert 'id="transcript"' in html
    assert 'id="transcript-state"' in html
    assert "/api/jobs/" in html
    assert "setInterval(loadTranscript" in html
    assert 'http-equiv="refresh"' not in html


def test_cross_site_browser_mutations_are_rejected():
    assert is_cross_site_request(_request({"host": "127.0.0.1:8080"})) is False
    assert is_cross_site_request(
        _request({"host": "127.0.0.1:8080", "origin": "http://127.0.0.1:8080"})
    ) is False
    assert is_cross_site_request(
        _request({"host": "127.0.0.1:8080", "origin": "https://evil.example"})
    ) is True
    assert is_cross_site_request(
        _request({"host": "127.0.0.1:8080", "sec-fetch-site": "cross-site"})
    ) is True
    assert is_cross_site_request(
        _request({"host": "127.0.0.1:8080", "origin": "null"})
    ) is True


def test_job_form_lists_runner_profiles():
    class Profile:
        def __init__(self, id, label, description=""):
            self.id = id
            self.label = label
            self.description = description

    html = TEMPLATES.get_template("index.html").render(
        jobs=[],
        runner_profiles=[
            Profile("standard", "Standard"),
            Profile("rea", "Reverse Engineering (REA)", "REA tools"),
        ],
        default_profile="standard",
        logs_url_for=lambda _job_id: None,
        trace_url_for=lambda _job_id: None,
        excerpt=lambda text: text,
    )
    assert 'name="sandbox"' in html
    assert 'value="standard"' in html
    assert 'value="rea"' in html
    assert "Reverse Engineering (REA)" in html
