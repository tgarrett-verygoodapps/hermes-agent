"""Which scheduled jobs ``home_session.cron_jobs`` opts in: a job id always; a job name only while it
names exactly one job. An entry that names several jobs, or none (a renamed or deleted job), opts
nothing in and is logged."""

import logging

from gateway.session_home.cron import runs_cron_job

MAIL = {"id": "a1b2c3", "name": "email-check"}
MAIL_TOO = {"id": "d4e5f6", "name": "email-check"}
BACKUP = {"id": "0f0f0f", "name": "backup"}


def test_a_job_is_opted_in_by_its_id_even_when_its_name_is_shared() -> None:
    assert runs_cron_job(frozenset({"a1b2c3"}), MAIL, [MAIL, MAIL_TOO, BACKUP])
    assert not runs_cron_job(frozenset({"a1b2c3"}), MAIL_TOO, [MAIL, MAIL_TOO, BACKUP])


def test_a_unique_name_opts_its_job_in() -> None:
    assert runs_cron_job(frozenset({"backup"}), BACKUP, [MAIL, BACKUP])
    assert not runs_cron_job(frozenset({"backup"}), MAIL, [MAIL, BACKUP])


def test_a_name_two_jobs_share_opts_neither_in_and_says_why(caplog) -> None:
    with caplog.at_level(logging.WARNING, logger="gateway.session_home.cron"):
        assert not runs_cron_job(frozenset({"email-check"}), MAIL, [MAIL, MAIL_TOO, BACKUP])
    assert "email-check" in caplog.text and "a1b2c3" in caplog.text and "d4e5f6" in caplog.text


def test_an_entry_no_job_answers_to_is_reported_as_renamed_or_deleted(caplog) -> None:
    with caplog.at_level(logging.WARNING, logger="gateway.session_home.cron"):
        assert not runs_cron_job(frozenset({"inbox-check"}), MAIL, [MAIL, BACKUP])
    assert "inbox-check" in caplog.text and "renamed" in caplog.text
