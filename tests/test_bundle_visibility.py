import json

import httpx
import pytest

import dreamlake
from dreamlake import BundleVisibilityError, DreamLakeClient

PATH = '/namespaces/example/bundles/piles'


class Server:
    def __init__(self, count, *, old=False, link=False, fail_after=None):
        self.names = [f'pile-{i}' for i in range(count)]
        self.visibility, self.settings, self.patches = 'private', None, []
        self.old, self.link, self.fail_after = old, link, fail_after
        self.bundles = DreamLakeClient(dl_url='https://api.invalid', token='caller',
                                       transport=httpx.MockTransport(self.handle)).bundles

    def handle(self, request):
        assert request.url.path == PATH and request.headers['Authorization'] == 'Bearer caller'
        if request.method == 'PATCH':
            body = json.loads(request.content)
            if self.fail_after is not None and len(self.patches) >= self.fail_after:
                return httpx.Response(500, json={'error': 'down'})
            if 'entryVisibility' in body and self.link and body.get('share') is not False:
                return httpx.Response(409, json={'error': 'revoke_bundle_link_first'})
            self.patches.append(body)
            self.visibility = body.get('visibility', self.visibility)
            if 'entryVisibility' in body and not self.old:
                merged = {**(self.settings or {}), **body['entryVisibility']}
                self.settings = {n: v for n, v in merged.items() if v is not None} or None
        partly = 'public' in (self.settings or {}).values()
        return httpx.Response(200, json={
            'name': 'piles', 'visibility': self.visibility, 'entries': [{'name': n} for n in self.names],
            'entryScoped': self.settings is not None, 'entryVisibility': self.settings or {},
            'accessWarnings': [{'code': 'files_withheld', 'message': 'Files stay closed.'}] if partly else [],
            'accessWarningCount': 1 if partly else 0})


def test_exported():
    for name in ('BundleAccess', 'BundleVisibilityError'):
        assert name in dreamlake.__all__ and name in dreamlake.api.__all__


def test_an_entry_is_the_same_as_the_bundle_until_it_has_its_own_setting():
    s = Server(3)
    assert s.bundles.set_visibility('@example', 'piles', 'unlisted').entries == dict.fromkeys(s.names, 'unlisted')
    result = s.bundles.set_entry_visibility('example', 'piles', {'pile-1': 'public'})
    assert s.patches == [{'visibility': 'unlisted'}, {'entryVisibility': {'pile-1': 'public'}}]
    assert result.entry_scoped and result.visibility == 'unlisted'
    assert result.entries == {'pile-0': 'unlisted', 'pile-1': 'public', 'pile-2': 'unlisted'}
    assert result.own == {'pile-1': 'public'}
    assert result.warnings == ('Files stay closed.',) and result.warning_count == 1
    assert s.bundles.visibility('example', 'piles') == result
    back = s.bundles.set_entry_visibility('example', 'piles', {'pile-1': None})
    assert s.patches[-1] == {'entryVisibility': {'pile-1': None}}
    assert not back.entry_scoped and back.own == {} and back.entries == dict.fromkeys(s.names, 'unlisted')


def test_a_setting_of_an_entry_that_is_gone_can_be_taken_back():
    s = Server(1)
    s.settings = {'removed': 'private'}
    with pytest.raises(ValueError):
        s.bundles.set_entry_visibility('example', 'piles', {'removed': 'public'})
    assert s.bundles.set_entry_visibility('example', 'piles', {'removed': None}).own == {}


def test_large_bundles_are_sent_in_parts():
    s = Server(1201)
    result = s.bundles.set_entry_visibility('example', 'piles', dict.fromkeys(s.names, 'unlisted'))
    assert [len(p['entryVisibility']) for p in s.patches] == [500, 500, 201]
    assert set(result.entries.values()) == {'unlisted'} and result.warnings == ()


@pytest.mark.parametrize('entries', [{}, {'pile-0': 'open'}, {'pile-0': 'public', 'nope': 'public'}, ['pile-0']])
def test_bad_input_changes_nothing(entries):
    s = Server(2)
    with pytest.raises(ValueError):
        s.bundles.set_entry_visibility('example', 'piles', entries)
    with pytest.raises(ValueError):
        s.bundles.set_visibility('example', 'piles@1', 'public')
    assert s.patches == []


def test_guest_link_must_go_first():
    s = Server(1, link=True)
    with pytest.raises(BundleVisibilityError, match='revoke_guest_link=True') as error:
        s.bundles.set_entry_visibility('example', 'piles', {'pile-0': 'public'})
    assert (error.value.code, error.value.status) == ('revoke_bundle_link_first', 409)
    s.bundles.set_entry_visibility('example', 'piles', {'pile-0': 'public'}, revoke_guest_link=True)
    assert s.patches == [{'entryVisibility': {'pile-0': 'public'}, 'share': False}]


def test_older_server_and_a_failure_halfway():
    with pytest.raises(BundleVisibilityError) as error:
        Server(1, old=True).bundles.set_entry_visibility('example', 'piles', {'pile-0': 'public'})
    assert error.value.code == 'entry_settings_not_saved'
    s = Server(600, fail_after=1)
    with pytest.raises(BundleVisibilityError) as error:
        s.bundles.set_entry_visibility('example', 'piles', dict.fromkeys(s.names, 'public'))
    assert error.value.status == 500 and len(error.value.changed) == 500
