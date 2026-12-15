"""Tests for run_ask's command-line options. main() calls real services, so it is not run here."""
from run_ask import CHECK_QUESTIONS, parse_args


def test_runs_the_three_check_questions_by_default():
    assert parse_args([]).question is None
    assert len(CHECK_QUESTIONS) == 3


def test_takes_one_question():
    assert parse_args(["--question", "How many drives failed?"]).question == "How many drives failed?"
