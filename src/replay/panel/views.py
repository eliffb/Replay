"""Three pages under /panel, rendered on the server. No scripts.

Everything shown was written by users, models or tools, so it is untrusted:
Jinja escapes it, recognisable secrets are removed, and the page may load and
run nothing. Like the API it has no authentication: keep it local.
"""

import json
from datetime import datetime
from uuid import UUID

import psycopg
from fastapi import APIRouter, Query
from fastapi.responses import HTMLResponse
from jinja2 import Environment, PackageLoader
from pydantic import ValidationError

from replay.core.fold import InvalidEventError, fold
from replay.events import EventBase
from replay.replay.diff import behaviour, compare
from replay.replay.recording import Recording, load_recording, scrub
from replay.routes import connection
from replay.settings import env
from replay.store import approvals, leases, runs
from replay.store.events import RunNotFoundError
from replay.tools.redact import clean_result

router = APIRouter(prefix="/panel", default_response_class=HTMLResponse)

_templates = Environment(
    loader=PackageLoader("replay.panel"), autoescape=True, trim_blocks=True
)

_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; "
        "base-uri 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}
_SHOWN = 4000
# Fields of an event that say nothing in a timeline.
_QUIET = {"event_type", "run_id", "schema_version", "request"}


def _page(name: str, status_code: int = 200, **values: object) -> HTMLResponse:
    demo = env("REPLAY_PUBLIC_PANEL", "") == "1"
    html = _templates.get_template(name).render(demo=demo, **values)
    return HTMLResponse(html, status_code=status_code, headers=_HEADERS)


def _problem(message: str, status_code: int) -> HTMLResponse:
    return _page("problem.html", status_code, message=message)


@router.get("")
def run_list(limit: int = Query(default=50, ge=1, le=500)) -> HTMLResponse:
    with connection() as conn:
        rows = runs.list_runs(conn, limit)
        taken = leases.takeovers(conn)
    # Takeovers first: they are what the engine is for. The sort is stable.
    rows.sort(key=lambda run: run.id not in taken)
    return _page("list.html", runs=rows, taken=taken)


def _read(conn: psycopg.Connection, run_id: UUID) -> Recording:
    """The run as it may be shown."""
    return scrub(load_recording(conn, run_id))


def _times(conn: psycopg.Connection, run_id: UUID) -> list[datetime]:
    rows = conn.execute(
        "SELECT created_at FROM events WHERE run_id = %s ORDER BY seq", (run_id,)
    ).fetchall()
    return [row[0] for row in rows]


def _details(event: EventBase) -> str:
    data = event.model_dump(mode="json", exclude=_QUIET)
    return clean_result(json.dumps(data, ensure_ascii=False, indent=2), _SHOWN)


@router.get("/runs/{run_id}")
def run_page(run_id: UUID) -> HTMLResponse:
    try:
        with connection() as conn:
            row = runs.get_run(conn, run_id)
            recording = _read(conn, run_id)
            times = _times(conn, run_id)
            waiting = approvals.pending(conn, run_id)
            takeover = leases.takeovers(conn).get(run_id)
            calls = conn.execute(
                "SELECT tool, count(*) FROM tool_executions "
                "WHERE run_id = %s AND status = 'SUCCEEDED' "
                "GROUP BY tool ORDER BY tool",
                (run_id,),
            ).fetchall()
            others = runs.list_runs(conn, 30)
        state = fold(recording.events)
        did = behaviour(recording.events)
    except RunNotFoundError:
        return _problem("There is no such run.", 404)
    except (InvalidEventError, ValidationError):
        return _problem("This run's history cannot be read.", 409)
    steps = [
        {
            "seq": number,
            "after": (at - times[0]).total_seconds(),
            "type": event.event_type,
            "step": getattr(event, "step_no", ""),
            "details": _details(event),
        }
        for number, (event, at) in enumerate(
            zip(recording.events, times, strict=False), start=1
        )
    ]
    return _page(
        "run.html",
        run=row,
        state=state,
        steps=steps,
        did=did,
        waiting=waiting,
        takeover=takeover,
        calls=calls,
        others=[other for other in others if other.id != run_id],
    )


@router.get("/diff")
def diff_page(old: UUID, new: UUID) -> HTMLResponse:
    try:
        with connection() as conn:
            before, after = _read(conn, old), _read(conn, new)
        diff = compare(before.events, after.events)
    except RunNotFoundError:
        return _problem("There is no such run.", 404)
    except (InvalidEventError, ValidationError):
        return _problem("One of the histories cannot be read.", 409)
    return _page("diff.html", old=old, new=new, lines=diff.render().splitlines())
