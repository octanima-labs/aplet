import importlib

import pytest


@pytest.fixture
def outcomes(modules):
    return importlib.import_module('aplet.outcomes')


def result(outcomes, *apps, **kwargs):
    return outcomes.RunResult('install', [outcomes.AppResult(name, outcome) for name, outcome in apps], **kwargs)


class TestRunStatus:
    def test_only_successes_and_skips_complete(self, outcomes):
        run = result(outcomes, ('a', outcomes.Outcome.SUCCESS), ('b', outcomes.Outcome.SKIPPED))

        assert run.status == 'completed'
        assert run.exit_code == 0

    def test_empty_run_completes(self, outcomes):
        assert result(outcomes).status == 'completed'

    @pytest.mark.parametrize('outcome', ['incomplete', 'failed', 'not run'])
    def test_any_other_outcome_fails(self, outcomes, outcome):
        run = result(outcomes, ('a', outcomes.Outcome.SUCCESS), ('b', outcomes.Outcome(outcome)))

        assert run.status == 'failed'
        assert run.exit_code == 1

    def test_cancelled_wins(self, outcomes):
        run = result(outcomes, ('a', outcomes.Outcome.FAILED), cancelled=True)

        assert run.status == 'cancelled'
        assert run.exit_code == 130

    def test_run_level_failure(self, outcomes):
        run = result(outcomes, failure='confirmation requires an interactive terminal or --yes')

        assert run.status == 'failed'
        assert run.to_dict()['reason'] == 'confirmation requires an interactive terminal or --yes'


class TestAppResult:
    def test_success_lists_commands_and_version(self, outcomes):
        app = outcomes.AppResult(
            'nodejs', outcomes.Outcome.SUCCESS, method='pacman', version_name='latest', commands=['node', 'npm']
        )

        assert app.to_dict() == {
            'name': 'nodejs', 'outcome': 'success', 'reason': None, 'role': 'requested', 'method': 'pacman',
            'version': {'name': 'latest', 'value': None}, 'commands': ['node', 'npm'],
        }

    def test_failure_has_no_commands(self, outcomes):
        data = outcomes.AppResult('httpie', outcomes.Outcome.NOT_RUN, 'needs pipx', role='requested').to_dict()

        assert data['outcome'] == 'not run'
        assert 'commands' not in data
        assert data['version'] is None
