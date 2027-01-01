import json

import httpx
import pytest

import dreamlake
from dreamlake import BundleVisibilityError, DreamLakeClient

PATH = '/namespaces/example/bundles/piles'


LEVELS = ('private', 'unlisted', 'public')


class Server:
    def __init__(self, count, *, old=False, fail_after=None):
        self.names = [f'pile-{i}' for i in range(count)]
        self.visibility, self.settings, self.patches = 'private', {}, []
        self.old, self.fail_after = old, fail_after
        self.bundles = DreamLakeClient(dl_url='https://api.invalid', token='caller',
                                       transport=httpx.MockTransport(self.handle)).bundles

    def handle(self, request):
        assert request.url.path == PATH and request.headers['Authorization'] == 'Bearer caller'
        if request.method == 'PATCH':
            body = json.loads(request.content)
            if self.fail_after is not None and len(self.patches) >= self.fail_after:
                return httpx.Response(500, json={'error': 'down'})
            changes = {} if self.old else body.get('entryVisibility', {})
            if any(v and LEVELS.index(v) < LEVELS.index(self.visibility) for v in changes.values()):
                return httpx.Response(400, json={'error': 'entry_less_open_than_bundle', 'message': 'its bundle is open'})
            self.patches.append(body)
            self.visibility = body.get('visibility', self.visibility)
            for name, value in changes.items():
                self.settings.pop(name, None)
                if value not in (None, self.visibility):
                    self.settings[name] = value
        return httpx.Response(200, json={
            'name': 'piles', 'visibility': self.visibility, 'entries': [{'name': n} for n in self.names],
            **({} if self.old else {'entryVisibility': self.settings})})


def test_exported():
    for name in ('BundleAccess', 'BundleVisibilityError'):
        assert name in dreamlake.__all__ and name in dreamlake.api.__all__


def test_the_more_open_setting_applies():
    s = Server(3)
    result = s.bundles.set_entry_visibility('@example', 'piles', {'pile-1': 'public'})
    assert s.patches == [{'entryVisibility': {'pile-1': 'public'}}]
    assert result.entries == {'pile-0': 'private', 'pile-1': 'public', 'pile-2': 'private'}
    assert result.own == {'pile-1': 'public'} and s.bundles.visibility('example', 'piles') == result
    assert s.bundles.set_visibility('example', 'piles', 'unlisted').entries == {
        'pile-0': 'unlisted', 'pile-1': 'public', 'pile-2': 'unlisted'}
    with pytest.raises(BundleVisibilityError, match='its bundle is open') as error:
        s.bundles.set_entry_visibility('example', 'piles', {'pile-0': 'private'})
    assert (error.value.code, error.value.status) == ('entry_less_open_than_bundle', 400)


@pytest.mark.parametrize('value', [None, 'private'])
def test_undo_also_for_an_entry_that_is_gone(value):
    s = Server(1)
    s.settings = {'removed': 'public', 'pile-0': 'unlisted'}
    assert s.bundles.set_entry_visibility('example', 'piles', {'removed': value, 'pile-0': value}).own == {}


def test_large_bundles_are_sent_in_parts():
    s = Server(1201)
    result = s.bundles.set_entry_visibility('example', 'piles', dict.fromkeys(s.names, 'unlisted'))
    assert [len(p['entryVisibility']) for p in s.patches] == [500, 500, 201]
    assert set(result.entries.values()) == {'unlisted'}


@pytest.mark.parametrize('entries', [{}, {'pile-0': 'open'}, {'pile-0': 'public', 'nope': 'public'}, ['pile-0']])
def test_bad_input_changes_nothing(entries):
    s = Server(2)
    with pytest.raises(ValueError):
        s.bundles.set_entry_visibility('example', 'piles', entries)
    with pytest.raises(ValueError):
        s.bundles.set_visibility('example', 'piles@1', 'public')
    assert s.patches == []


def test_older_server_and_a_failure_halfway():
    for value in ('public', None):
        with pytest.raises(BundleVisibilityError) as error:
            Server(1, old=True).bundles.set_entry_visibility('example', 'piles', {'pile-0': value})
        assert error.value.code == 'entry_settings_not_saved'
    s = Server(600, fail_after=1)
    with pytest.raises(BundleVisibilityError) as error:
        s.bundles.set_entry_visibility('example', 'piles', dict.fromkeys(s.names, 'public'))
    assert error.value.status == 500 and len(error.value.changed) == 500
