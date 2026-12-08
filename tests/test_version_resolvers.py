"""Version resolvers. No network or shell is used: ``urlopen`` and ``Shell.run`` are replaced."""

import email.message
import io
import json
import urllib.error

import pytest

from tests.conftest import completed


class FakeResponse:
    def __init__(self, body: str):
        self._body = body.encode()
        self.headers = email.message.Message()
        self.headers['Content-Type'] = 'application/json; charset=utf-8'

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@pytest.fixture
def http(modules, monkeypatch):
    """Capture requests; answer with ``http.body`` or raise ``http.error``."""
    state = {'requests': [], 'body': json.dumps({'tag_name': 'v1.0.0'}), 'error': None}

    def urlopen(request, timeout=None):
        state['requests'].append((request.full_url, {key.lower(): value for key, value in request.header_items()}, timeout))
        if state['error'] is not None:
            raise state['error']
        return FakeResponse(state['body'])

    monkeypatch.setattr(modules.versions.urllib.request, 'urlopen', urlopen)
    for variable in ('GITHUB_TOKEN', 'GITLAB_TOKEN', 'CODEBERG_TOKEN'):
        monkeypatch.delenv(variable, raising=False)

    class Http:
        def __getattr__(self, name):
            return state[name]

        def __setattr__(self, name, value):
            state[name] = value

    return Http()


def resolver(modules, data, version='latest'):
    return modules.versions.parse_resolver('tool', version, data)


class TestDeclaration:
    def test_valid_forge_resolver(self, modules):
        app = modules.inventory.AppInventory().parse_app_item(
            'nodejs', {'versions': {'latest': {'resolve': {'github': 'nvm-sh/nvm'}}}}
        )

        assert app.versions['latest'].resolver == modules.versions.Resolver('github', 'nvm-sh/nvm')

    @pytest.mark.parametrize('data, field', [
        ({'github': 'a/b', 'url': 'https://example.org'}, 'resolve'),
        ({'url': 'https://example.org/version.txt'}, 'regex'),
        ({'github': 'a/b', 'regex': '('}, 'regex'),
        ({'github': 'a/b', 'pre': True}, 'pre'),
        ({}, 'resolve'),
        ('nvm-sh/nvm', 'resolve'),
        ({'github': 'nvm'}, 'resolve.github'),
        ({'url': 'ftp://example.org', 'regex': 'x'}, 'resolve.url'),
    ])
    def test_invalid_resolvers_name_the_app_version_and_field(self, modules, data, field):
        with pytest.raises((TypeError, ValueError)) as exc:
            modules.inventory.AppInventory().parse_app_item('tool', {'versions': {'latest': {'resolve': data}}})

        assert "'tool'" in str(exc.value)
        assert "'latest'" in str(exc.value)
        assert field in str(exc.value)


class TestForges:
    def test_latest_github_release(self, modules, http):
        http.body = json.dumps({'tag_name': 'v0.40.3'})

        assert resolver(modules, {'github': 'nvm-sh/nvm'}).resolve() == 'v0.40.3'
        url, headers, timeout = http.requests[0]
        assert url == 'https://api.github.com/repos/nvm-sh/nvm/releases/latest'
        assert 'authorization' not in headers
        assert headers['user-agent'].startswith('aplet')
        assert timeout == modules.versions.HTTP_TIMEOUT

    def test_regex_extracts_part_of_the_tag(self, modules, http):
        http.body = json.dumps({'tag_name': 'jq-1.8.1'})

        assert resolver(modules, {'github': 'jqlang/jq', 'regex': 'jq-(.+)'}).resolve() == '1.8.1'

    def test_tag_that_does_not_match_fails(self, modules, http):
        http.body = json.dumps({'tag_name': 'v2'})

        with pytest.raises(modules.versions.ResolutionError, match='does not match'):
            resolver(modules, {'github': 'o/r', 'regex': 'jq-(.+)'}).resolve()

    def test_nested_gitlab_group(self, modules, http):
        resolver(modules, {'gitlab': 'group/subgroup/project'}).resolve()

        assert http.requests[0][0] == (
            'https://gitlab.com/api/v4/projects/group%2Fsubgroup%2Fproject/releases/permalink/latest'
        )

    def test_codeberg(self, modules, http):
        resolver(modules, {'codeberg': 'forgejo/forgejo'}).resolve()

        assert http.requests[0][0] == 'https://codeberg.org/api/v1/repos/forgejo/forgejo/releases/latest'

    def test_no_published_release(self, modules, http):
        http.body = json.dumps({'message': 'Not Found'})

        with pytest.raises(modules.versions.ResolutionError, match='no published release'):
            resolver(modules, {'github': 'o/r'}).resolve()

    @pytest.mark.parametrize('forge, variable, header, value', [
        ('github', 'GITHUB_TOKEN', 'authorization', 'Bearer secret'),
        ('gitlab', 'GITLAB_TOKEN', 'private-token', 'secret'),
        ('codeberg', 'CODEBERG_TOKEN', 'authorization', 'token secret'),
    ])
    def test_each_token_goes_only_to_its_forge(self, modules, http, monkeypatch, forge, variable, header, value):
        monkeypatch.setenv(variable, 'secret')

        resolver(modules, {forge: 'o/r'}).resolve()
        for other in {'github', 'gitlab', 'codeberg'} - {forge}:
            resolver(modules, {other: 'o/r'}).resolve()
        resolver(modules, {'url': 'https://example.org/v', 'regex': 'tag_name'}).resolve()

        own, *others = http.requests
        assert own[1][header] == value
        assert all('secret' not in ' '.join(headers.values()) for _, headers, _ in others)

    def test_rate_limit_names_the_token_variable(self, modules, http):
        headers = email.message.Message()
        headers['X-RateLimit-Remaining'] = '0'
        http.error = urllib.error.HTTPError('https://api.github.com', 403, 'rate limited', headers, io.BytesIO())

        with pytest.raises(modules.versions.ResolutionError) as exc:
            resolver(modules, {'github': 'o/r'}).resolve()

        assert 'rate limit' in str(exc.value)
        assert 'GITHUB_TOKEN' in str(exc.value)

    def test_offline_host(self, modules, http):
        http.error = urllib.error.URLError('offline')

        with pytest.raises(modules.versions.ResolutionError, match='cannot reach'):
            resolver(modules, {'github': 'o/r'}).resolve()


class TestUrlAndCommand:
    def test_url_with_regex(self, modules, http):
        http.body = '[{"version":"v24.1.0","lts":false},{"version":"v22.11.0","lts":"Jod"}]'

        value = resolver(modules, {'url': 'https://nodejs.org/dist/index.json', 'regex': '"version":"(v[0-9.]+)"'}).resolve()

        assert value == 'v24.1.0'

    def test_url_without_match_fails(self, modules, http):
        http.body = 'nothing here'

        with pytest.raises(modules.versions.ResolutionError, match='does not match'):
            resolver(modules, {'url': 'https://example.org', 'regex': 'v[0-9]+'}).resolve()

    def test_command_value(self, modules, monkeypatch):
        commands = []
        monkeypatch.setattr(modules.versions.ut.Shell, 'run', lambda cmd, **kwargs: commands.append(cmd) or completed('v2.1.0\n'))
        monkeypatch.setattr(modules.runners.platform, 'system', lambda: 'Linux')

        assert resolver(modules, {'cmd': 'git ls-remote --tags r | tail -n1'}).resolve() == 'v2.1.0'
        assert commands == ['set -e\ngit ls-remote --tags r | tail -n1']

    def test_command_regex(self, modules, monkeypatch):
        monkeypatch.setattr(modules.versions.ut.Shell, 'run', lambda cmd, **kwargs: completed('tool version 3.4.5'))

        assert resolver(modules, {'cmd': 'tool --version', 'regex': r'(\d+\.\d+\.\d+)'}).resolve() == '3.4.5'

    @pytest.mark.parametrize('result, message', [
        (completed('a\nb\n'), 'more than one line'),
        (completed(''), 'printed nothing'),
        (completed('x', returncode=2), 'status 2'),
    ])
    def test_command_failures(self, modules, monkeypatch, result, message):
        monkeypatch.setattr(modules.versions.ut.Shell, 'run', lambda cmd, **kwargs: result)

        with pytest.raises(modules.versions.ResolutionError, match=message):
            resolver(modules, {'cmd': 'tool --version'}).resolve()


class TestCache:
    def test_resolves_once_per_run_and_names_app_version_and_source(self, modules, http):
        cache = modules.versions.ResolutionCache()
        spec = modules.versions.VersionSpec('latest', resolver=modules.versions.Resolver('github', 'o/r'))

        assert cache.resolve('tool', spec) == 'v1.0.0'
        assert cache.resolve('tool', spec) == 'v1.0.0'
        assert len(http.requests) == 1

        http.error = urllib.error.URLError('offline')
        with pytest.raises(modules.versions.ResolutionError) as exc:
            modules.versions.ResolutionCache().resolve('tool', spec)

        assert "'tool' version 'latest' from github" in str(exc.value)
