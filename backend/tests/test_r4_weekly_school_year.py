"""R4-4 (11 Dec 2026): weekly reports follow the school year.

A teacher's "teaches it now" reaches back only to the start of the school
year, as practice and mock papers do (#277). Last year's weeks (the week ended
before the year started, or its issue was made before then) are read only by
a teacher who taught the section in that week before the year started, and
are changed by no teacher (Shailesh, 11 Dec: read-only; the school admin
withdraws if needed). The admin is unchanged.

The audit's own case: no school year set (so 1 April), today 5 April 2027.
1 April 2027 is a Thursday, so the week of 29 March straddles the year start.
"""
import itertools
from datetime import UTC, date, datetime, time

import pytest

from app.models import AcademicYear, ClassLevel, TeacherSectionAssignment, WeeklyReport, WeeklyReportIssue
from app.services import teacher_assignment_service
from app.services import weekly_report_service as service
from app.services.assessment_service import SCHOOL_TIMEZONE
from tests.test_learning import (
    _get_or_create_board_course,
    _login,
    _make_school,
    _make_school_admin,
    _make_sectioned_student,
    _make_teacher,
)

YEAR_START = date(2027, 4, 1)          # Thursday; no AcademicYear set, so 1 April
LAST_YEAR_WEEK = date(2027, 3, 22)      # ends 28 Mar
BOUNDARY_WEEK = date(2027, 3, 29)       # 29 Mar to 4 Apr
TODAY = date(2027, 4, 5)                # Monday
_N = itertools.count(1)


def _at(day: date, hour: int = 18, minute: int = 0) -> datetime:
    return datetime.combine(day, time(hour, minute), tzinfo=SCHOOL_TIMEZONE).astimezone(UTC)


def _pin(monkeypatch, day: date) -> None:
    monkeypatch.setattr(service, "today", lambda: day)
    monkeypatch.setattr(teacher_assignment_service, "today_in_india", lambda: day)


def _window(db, teacher, level, section, course, start, end=None):
    db.add(TeacherSectionAssignment(
        school_id=teacher.school_id, teacher_id=teacher.id, class_level_id=level.id, section=section,
        board_course_id=course.id, start_date=start, end_date=end,
    ))
    db.commit()


def _h(client, email, role="TEACHER"):
    return {**_login(client, email), "x-auth-role": role}


def _issue(client, db, monkeypatch, headers, level, section, week, on):
    """Issued through the real route on `on`, then dated `on` (the column
    defaults to the database clock)."""
    _pin(monkeypatch, on)
    made = client.post(
        "/api/weekly-reports/issues", json={"classLevelId": level.id, "section": section, "weekStart": week.isoformat()},
        headers=headers,
    )
    assert made.status_code in (200, 201), made.text
    row = db.get(WeeklyReportIssue, made.json()["id"])
    row.issued_at = _at(on)
    db.commit()
    return row


@pytest.fixture
def world(client, db_session, monkeypatch):
    db = db_session
    sx = f"r4w{next(_N)}"
    school = _make_school(db, sx)
    course, _d, _v = _get_or_create_board_course(db, sx.upper())
    for i in range(2):
        _make_sectioned_student(db, school, f"{sx}-a{i}", class_name="5", section="A")
        _make_sectioned_student(db, school, f"{sx}-b{i}", class_name="5", section="B")
    level = db.query(ClassLevel).filter(ClassLevel.code == "5").first()
    old = _make_teacher(db, school, f"{sx}-old")          # 5A all last year; left on 1 Apr
    new = _make_teacher(db, school, f"{sx}-new")          # 5A from 1 Apr
    stays = _make_teacher(db, school, f"{sx}-stays")      # 5B last year and this
    _window(db, old, level, "A", course, date(2026, 4, 1), YEAR_START)
    _window(db, new, level, "A", course, YEAR_START)
    _window(db, stays, level, "B", course, date(2026, 4, 1))
    admin = _make_school_admin(db, school, sx)
    people = {"old": (old.user.email, "TEACHER"), "new": (new.user.email, "TEACHER"),
              "stays": (stays.user.email, "TEACHER"), "admin": (admin.email, "ADMIN")}

    class _SignIn(dict):
        # One test client holds one sign-in: sign in afresh for each request.
        def __missing__(self, who):
            return _h(client, *people[who])

    h = _SignIn()
    issues = {
        "a_last": _issue(client, db, monkeypatch, h["old"], level, "A", LAST_YEAR_WEEK, date(2027, 3, 27)),
        "a_boundary": _issue(client, db, monkeypatch, h["old"], level, "A", BOUNDARY_WEEK, date(2027, 3, 31)),
        "b_last": _issue(client, db, monkeypatch, h["stays"], level, "B", LAST_YEAR_WEEK, date(2027, 3, 27)),
    }
    _pin(monkeypatch, TODAY)
    return {"db": db, "level": level, "h": h, "issues": issues, "monkeypatch": monkeypatch}


def _week(client, world, who, section, week):
    params = {"classLevelId": world["level"].id, "section": section}
    if week is not None:
        params["weekStart"] = week.isoformat()
    return client.get("/api/weekly-reports/week", params=params, headers=world["h"][who])


def _weeks_listed(client, world, who, section):
    rows = client.get("/api/weekly-reports/sections", headers=world["h"][who]).json()["sections"]
    return next(r["weeks"] for r in rows if r["section"] == section)


def test_the_new_years_teacher_never_opens_last_years_pages(client, world):
    listed = _weeks_listed(client, world, "new", "A")
    assert LAST_YEAR_WEEK.isoformat() not in listed
    assert BOUNDARY_WEEK.isoformat() not in listed, "issued on 31 Mar: last year's class"
    assert TODAY.isoformat() in listed

    for week in (LAST_YEAR_WEEK, BOUNDARY_WEEK):
        assert _week(client, world, "new", "A", week).status_code == 404, week
    for key in ("a_last", "a_boundary"):
        issued = world["issues"][key]
        report = world["db"].query(WeeklyReport).filter(WeeklyReport.issue_id == issued.id).first()
        assert client.get(f"/api/weekly-reports/issues/{issued.id}/pdf", headers=world["h"]["new"]).status_code == 404
        assert client.get(f"/api/weekly-reports/reports/{report.id}", headers=world["h"]["new"]).status_code == 404
        withdrawn = client.post(f"/api/weekly-reports/issues/{issued.id}/withdraw", json={"reason": "x"},
                                headers=world["h"]["new"])
        assert withdrawn.status_code == 404, key


def test_opening_weekly_reports_with_no_week_lands_on_one_they_may_open(client, world):
    opened = _week(client, world, "new", "A", None)
    assert opened.status_code == 200, opened.text
    assert opened.json()["week"]["start"] == TODAY.isoformat()
    assert opened.json()["canChange"] is True


def test_a_teacher_who_stays_reads_last_years_week_but_cannot_change_it(client, world):
    week = _week(client, world, "stays", "B", LAST_YEAR_WEEK)
    assert week.status_code == 200, week.text
    body = week.json()
    assert body["canChange"] is False and body["pastYear"] is True
    assert body["issue"] is not None and len(body["students"]) == 2

    issued = world["issues"]["b_last"]
    withdrawn = client.post(f"/api/weekly-reports/issues/{issued.id}/withdraw", json={"reason": "x"},
                            headers=world["h"]["stays"])
    assert withdrawn.status_code == 403
    assert withdrawn.json()["detail"]["message"] == service.PAST_YEAR_READ_ONLY
    notes = client.put(
        "/api/weekly-reports/notes",
        json={"classLevelId": world["level"].id, "section": "B", "weekStart": LAST_YEAR_WEEK.isoformat(),
              "sectionNote": "x", "notes": []},
        headers=world["h"]["stays"],
    )
    assert notes.status_code == 403
    assert notes.json()["detail"]["message"] == service.PAST_YEAR_READ_ONLY


def test_the_week_the_year_starts_in_is_this_years_when_nothing_was_issued_before(client, world):
    week = _week(client, world, "stays", "B", BOUNDARY_WEEK)
    assert week.status_code == 200, week.text
    assert week.json()["canChange"] is True and week.json()["pastYear"] is False
    assert BOUNDARY_WEEK.isoformat() in _weeks_listed(client, world, "stays", "B")


def test_last_years_teacher_and_the_admin_are_unchanged(client, world):
    former = _week(client, world, "old", "A", LAST_YEAR_WEEK)
    assert former.status_code == 200, former.text
    assert former.json()["canChange"] is False and former.json()["pastYear"] is False
    assert former.json()["issue"] is not None
    assert _week(client, world, "old", "A", TODAY).status_code == 404, "never taught 5A this year"

    # One sign-in for both: an authenticator code can't be used twice.
    admin_h = world["h"]["admin"]
    admin = client.get("/api/weekly-reports/week", headers=admin_h, params={
        "classLevelId": world["level"].id, "section": "A", "weekStart": LAST_YEAR_WEEK.isoformat()})
    assert admin.status_code == 200 and admin.json()["canChange"] is True
    issued = world["issues"]["a_last"]
    withdrawn = client.post(f"/api/weekly-reports/issues/{issued.id}/withdraw", json={"reason": "Wrong week."},
                            headers=admin_h)
    assert withdrawn.status_code == 200, withdrawn.text


def test_another_sections_teacher_still_sees_nothing(client, world):
    assert _week(client, world, "stays", "A", LAST_YEAR_WEEK).status_code == 404
    assert _week(client, world, "stays", "A", TODAY).status_code == 404


def test_this_years_weeks_are_unchanged_for_the_current_teacher(client, world):
    week = _week(client, world, "new", "A", TODAY)
    assert week.status_code == 200 and week.json()["canChange"] is True and week.json()["pastYear"] is False


def test_last_years_teacher_reads_the_early_issue_of_the_week_the_year_starts_in(client, world):
    week = _week(client, world, "old", "A", BOUNDARY_WEEK)
    assert week.status_code == 200, week.text
    assert week.json()["canChange"] is False and week.json()["pastYear"] is False
    assert week.json()["issue"]["id"] == world["issues"]["a_boundary"].id


def test_once_the_admin_withdraws_the_early_issue_the_week_is_this_years(client, world):
    """The way out the 403 sentence names: the admin withdraws last year's
    issue of the week the year starts in; the new teacher then issues it for
    this year's class, and last year's teacher no longer opens it."""
    db, level, h = world["db"], world["level"], world["h"]
    early = world["issues"]["a_boundary"]
    withdrawn = client.post(f"/api/weekly-reports/issues/{early.id}/withdraw", json={"reason": "Last year's class."},
                            headers=h["admin"])
    assert withdrawn.status_code == 200, withdrawn.text

    week = _week(client, world, "new", "A", BOUNDARY_WEEK)
    assert week.status_code == 200, week.text
    assert week.json()["canChange"] is True and week.json()["pastYear"] is False
    assert BOUNDARY_WEEK.isoformat() in _weeks_listed(client, world, "new", "A")
    # The withdrawn issue keeps its own date: still last year's, still not theirs.
    assert client.get(f"/api/weekly-reports/issues/{early.id}/pdf", headers=h["new"]).status_code == 404

    fresh = _issue(client, db, world["monkeypatch"], h["new"], level, "A", BOUNDARY_WEEK, TODAY)
    _pin(world["monkeypatch"], TODAY)
    # This year's class's pages: not for last year's teacher, though they
    # taught 29 to 31 March of that week.
    assert _week(client, world, "old", "A", BOUNDARY_WEEK).status_code == 404
    assert BOUNDARY_WEEK.isoformat() not in _weeks_listed(client, world, "old", "A")
    assert client.get(f"/api/weekly-reports/issues/{fresh.id}/pdf", headers=h["old"]).status_code == 404
    report = db.query(WeeklyReport).filter(WeeklyReport.issue_id == fresh.id).first()
    assert client.get(f"/api/weekly-reports/reports/{report.id}", headers=h["old"]).status_code == 404


@pytest.mark.parametrize(
    ("issued_at", "last_year"),
    [
        (_at(YEAR_START, 0, 30), False),                  # 1 Apr 00:30 IST: still 31 Mar in UTC
        (_at(date(2027, 3, 31), 23, 30), True),           # 31 Mar 23:30 IST
    ],
)
def test_an_issue_belongs_to_the_year_of_its_india_date(client, world, issued_at, last_year):
    db, h = world["db"], world["h"]
    early = world["issues"]["a_boundary"]
    early.issued_at = issued_at
    db.commit()
    db.expire_all()
    new = _week(client, world, "new", "A", BOUNDARY_WEEK)
    old = _week(client, world, "old", "A", BOUNDARY_WEEK)
    if last_year:
        assert new.status_code == 404
        assert old.status_code == 200 and old.json()["issue"]["id"] == early.id
    else:
        assert new.status_code == 200 and new.json()["issue"]["id"] == early.id
        assert old.status_code == 404


def test_the_schools_own_school_year_moves_the_line(client, db_session, monkeypatch):
    """A school whose year starts on 14 June 2027, not 1 April: weeks before
    it are last year's, though they are after 1 April."""
    db = db_session
    sx = f"r4w{next(_N)}"
    school = _make_school(db, sx)
    course, _d, _v = _get_or_create_board_course(db, sx.upper())
    for i in range(2):
        _make_sectioned_student(db, school, f"{sx}-a{i}", class_name="5", section="A")
    level = db.query(ClassLevel).filter(ClassLevel.code == "5").first()
    starts, before = date(2027, 6, 14), date(2027, 6, 7)
    db.add(AcademicYear(school_id=school.id, label=f"Y{sx}", start_date=starts, end_date=date(2028, 3, 31),
                        is_current=True))
    db.commit()
    old = _make_teacher(db, school, f"{sx}-old")
    new = _make_teacher(db, school, f"{sx}-new")
    _window(db, old, level, "A", course, date(2026, 6, 1), starts)
    _window(db, new, level, "A", course, starts)
    issued = _issue(client, db, monkeypatch, _h(client, old.user.email), level, "A", before, date(2027, 6, 12))
    _pin(monkeypatch, date(2027, 6, 21))

    rows = client.get("/api/weekly-reports/sections", headers=_h(client, new.user.email)).json()["sections"]
    listed = next(r["weeks"] for r in rows if r["section"] == "A")
    assert before.isoformat() not in listed and starts.isoformat() in listed
    params = {"classLevelId": level.id, "section": "A", "weekStart": before.isoformat()}
    assert client.get("/api/weekly-reports/week", params=params, headers=_h(client, new.user.email)).status_code == 404
    former = client.get("/api/weekly-reports/week", params=params, headers=_h(client, old.user.email))
    assert former.status_code == 200 and former.json()["issue"]["id"] == issued.id
