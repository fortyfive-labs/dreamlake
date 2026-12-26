import importlib.util
import json
from pathlib import Path

import httpx
import pytest

import dreamlake
from dreamlake import AssetHit, AssetSearchPage, BundleSearchError, DreamLakeClient, PhysicalEvidence

SIGNED = 'https://storage.invalid/previews/abc?X-Amz-Signature=deadbeef&X-Amz-Credential=AKIAEXAMPLE'
PATH = '/namespaces/fortyfive/bundles/simready/search'


def hit(entry, **extra):
    return {
        'entry': entry, 'entryId': 'e-' + entry, 'kind': 'object', 'title': entry.title(), 'description': None,
        'ref': f'fortyfive/simready@3#{entry}', 'bundleVersion': 4, 'displayedVersion': 3,
        'effectiveHash': 'sha256:aa', 'thumbnailUrl': SIGNED, 'hasPreview': True, 'score': 0.91,
        'match': 'keyword', 'channels': {'keyword': 0.91, 'vector': None},
        'native': {'tags': ['container'], 'license': 'CC-BY-4.0', 'attribution': 'NVIDIA', 'sourceIds': [entry],
                   'importedFrom': 'https://example.com/assets', 'extra': {'download': SIGNED}},
        'generated': {'summary': 'A plastic storage bin.', 'categories': ['bin'], 'synonyms': [], 'contexts': []},
        **extra,
    }


def page(hits, **extra):
    return {'indexed': {'version': 4, 'rootHash': 'sha256:root', 'generation': 'g1', 'publishedAt': '2026-11-28T00:00:00Z'},
            'latestVersion': 5, 'stale': True, 'mode': 'hybrid', 'semantic': True, 'labels': True,
            'notes': [], 'total': len(hits), 'hits': hits, 'nextCursor': None, **extra}


def bundles(handler, token='caller'):
    return DreamLakeClient(dl_url='https://api.invalid', token=token, transport=httpx.MockTransport(handler)).bundles


def test_public_boundary():
    for name in ('Bundles', 'BundleSearchError', 'AssetSearchPage', 'AssetHit', 'PhysicalEvidence', 'IndexedVersion'):
        assert name in dreamlake.__all__ and name in dreamlake.api.__all__
        assert getattr(dreamlake, name) is getattr(dreamlake.api, name)


def test_scoped_request_and_typed_evidence():
    seen = []

    def handle(request):
        seen.append(request)
        return httpx.Response(200, json=page([hit('bin_a', indexedRef='fortyfive/simready@4#bin_a', physicalEvidence={
            'dimensionsM': [0.4, 0.3, 0.2], 'massKg': None, 'upAxis': 'Z', 'rigidBodyCount': 1, 'source': 'usd:extent'})]))
    result = bundles(handle).search('@fortyfive', 'simready', 'storage bin', kind='object', mode='keyword', limit=5, version=4)
    request = seen[0]
    assert (request.method, request.url.path, request.url.query) == ('POST', PATH, b'')
    assert request.headers['Authorization'] == 'Bearer caller'
    assert json.loads(request.content) == {'q': 'storage bin', 'kind': 'object', 'mode': 'keyword', 'limit': 5, 'version': 4}

    assert isinstance(result, AssetSearchPage) and isinstance(result.hits[0], AssetHit)
    assert (result.indexed.version, result.latest_version, result.stale, result.total) == (4, 5, True, 1)
    found = result.hits[0]
    assert found.indexed_ref == 'fortyfive/simready@4#bin_a' and found.ref == 'fortyfive/simready@3#bin_a'
    assert found.physical_evidence == PhysicalEvidence((0.4, 0.3, 0.2), None, 'Z', 1, 'usd:extent')
    assert found.native['license'] == 'CC-BY-4.0' and found.generated['categories'] == ['bin']
    # A missing measurement is named, not estimated.
    assert found.unknown == ('massKg',)


def test_optional_fields_are_omitted_and_token_is_optional(monkeypatch, tmp_path):
    from dreamlake.config import Config
    # No saved login: an empty folder, and no old login from the keyring, which only the default folder reads.
    monkeypatch.setenv('DREAMLAKE_CONFIG_DIR', str(tmp_path))
    monkeypatch.setattr('dreamlake.config.config', Config(tmp_path))
    monkeypatch.delenv('DREAMLAKE_API_KEY', raising=False)
    def handle(request):
        assert 'authorization' not in request.headers
        assert json.loads(request.content) == {'q': ''}
        return httpx.Response(200, json=page([]))
    client = DreamLakeClient(dl_url='https://api.invalid', transport=httpx.MockTransport(handle))
    assert client.bundles.search('fortyfive', 'simready').hits == ()


def test_older_generation_omits_additions():
    found = bundles(lambda r: httpx.Response(200, json=page([hit('bin_a')]))).search('fortyfive', 'simready', 'bin').hits[0]
    assert found.indexed_ref is None and found.physical_evidence is None
    assert found.unknown == ('dimensionsM', 'massKg', 'upAxis', 'rigidBodyCount', 'indexedRef')
    assert found.to_agent_dict()['physicalEvidence'] is None


def test_agent_output_separates_provenance_and_withholds_signed_urls():
    raw = hit('bin_a', indexedRef='fortyfive/simready@4#bin_a',
              physicalEvidence={'dimensionsM': None, 'massKg': None, 'upAxis': None, 'rigidBodyCount': None, 'source': None})
    raw['native']['license'] = None
    result = bundles(lambda r: httpx.Response(200, json=page([raw], nextCursor='c1', total=9))).search('fortyfive', 'simready', 'bin')
    out = result.to_agent_dict()
    text = json.dumps(out) + repr(result)
    assert 'X-Amz' not in text and 'deadbeef' not in text and 'caller' not in text and 'c1' not in text
    assert result.hits[0].thumbnail_url == SIGNED and result.next_cursor == 'c1'  # still available to code
    item = out['hits'][0]
    assert item['native']['license'] is None and item['native']['tags'] == ['container']
    assert item['native']['importedFrom'] == 'https://example.com/assets'
    assert item['native']['extra'] == {'download': '[url withheld]'}
    assert item['effectiveHash'] == 'sha256:aa'
    assert item['generated']['summary'] == 'A plastic storage bin.' and 'summary' not in item['native']
    assert item['unknown'] == ['dimensionsM', 'massKg', 'upAxis', 'rigidBodyCount', 'license']
    assert out['hasMore'] is True and out['indexedVersion'] == 4 and out['generatedLabelsUsed'] is True
    # Never answered by search, and never filled in by the SDK.
    assert out['notAssessed'] == ['gripperFit', 'binInterior', 'articulation', 'controller']
    assert not {'gripperFit', 'binInterior', 'articulation', 'controller'} & set(item)


@pytest.mark.parametrize('status,body,code', [
    (409, {'error': 'search_not_available', 'message': 'search is not available for this bundle'}, 'search_not_available'),
    (409, {'error': 'cursor_expired'}, 'cursor_expired'),
    (400, {'error': 'invalid_cursor'}, 'invalid_cursor'),
    (404, {'error': 'not_found', 'message': "bundle 'simready' not found"}, 'not_found'),
    (401, {'error': 'Unauthorized'}, 'Unauthorized'),
    (500, {'error': 'bundle search failed'}, 'bundle_search_failed'),
    (307, None, 'bundle_search_failed'),
])
def test_refusals_are_typed_and_never_retried_or_redirected(status, body, code):
    seen = []

    def handle(request):
        seen.append(request)
        return httpx.Response(status, headers={'Location': 'https://different.invalid/bundle-search'},
                              **({'json': body} if body is not None else {}))
    with pytest.raises(BundleSearchError) as error:
        bundles(handle).search('fortyfive', 'simready', 'bin', version=4)
    assert (error.value.status, error.value.code) == (status, code)
    assert len(seen) == 1 and seen[0].url.path == PATH  # no fallback to another route


def test_pinned_version_is_verified_against_the_serving_index():
    # A server that ignores `version` answers from version 4; that is not version 3.
    with pytest.raises(BundleSearchError) as error:
        bundles(lambda r: httpx.Response(200, json=page([hit('bin_a')]))).search('fortyfive', 'simready', 'bin', version=3)
    assert (error.value.code, error.value.status) == ('indexed_version_mismatch', None)


@pytest.mark.parametrize('change', [
    {'indexedRef': 'fortyfive/simready@3#bin_a'},  # another version
    {'indexedRef': 'fortyfive/simready@4#other'},  # another entry
    {'indexedRef': 'fortyfive/simready#bin_a'},
    {'physicalEvidence': {'dimensionsM': [0.4, 0.3]}},
    {'physicalEvidence': {'dimensionsM': [0.4, 0.3, None]}},
    {'physicalEvidence': {'dimensionsM': [0.4, 0.3, True]}},
    {'physicalEvidence': {'massKg': '2'}},
    {'physicalEvidence': {'upAxis': 'up'}},
    {'physicalEvidence': {'rigidBodyCount': 1.5}},
    {'physicalEvidence': 'none'},
    {'entry': ''},
])
def test_malformed_evidence_is_refused_not_repaired(change):
    with pytest.raises(BundleSearchError) as error:
        bundles(lambda r: httpx.Response(200, json=page([{**hit('bin_a'), **change}]))).search('fortyfive', 'simready')
    assert (error.value.code, error.value.status) == ('invalid_bundle_search_response', 502)


@pytest.mark.parametrize('body', [[], {}, {'indexed': {'version': 0}, 'hits': []}, {'indexed': {'version': 4}}])
def test_malformed_pages_are_refused(body):
    with pytest.raises(BundleSearchError, match='invalid_bundle_search_response'):
        bundles(lambda r: httpx.Response(200, json=body)).search('fortyfive', 'simready')


@pytest.mark.parametrize('args,kwargs', [
    (('../other', 'simready'), {}), (('fortyfive', 'a/b'), {}), (('fortyfive', ''), {}), (('', 'simready'), {}),
    (('fortyfive', 'simready', None), {}),
    (('fortyfive', 'simready'), {'mode': 'semantic'}), (('fortyfive', 'simready'), {'kind': 'gripper'}),
    (('fortyfive', 'simready'), {'limit': 0}), (('fortyfive', 'simready'), {'limit': 51}),
    (('fortyfive', 'simready'), {'limit': True}), (('fortyfive', 'simready'), {'cursor': ''}),
    (('fortyfive', 'simready'), {'version': 0}), (('fortyfive', 'simready'), {'version': -2}),
    (('fortyfive', 'simready'), {'version': True}), (('fortyfive', 'simready'), {'version': 1.0}),
    (('fortyfive', 'simready'), {'version': '4'}),
])
def test_invalid_input_never_sends(args, kwargs):
    def handle(request):
        pytest.fail('Must not send invalid input')
    with pytest.raises(ValueError):
        bundles(handle).search(*args, **kwargs)


def test_iteration_follows_cursors_on_one_indexed_version():
    bodies = []

    def handle(request):
        body = json.loads(request.content)
        bodies.append(body)
        n = len(bodies)
        return httpx.Response(200, json=page([hit(f'bin_{n}')], total=3, nextCursor=f'c{n}' if n < 3 else None))
    entries = [h.entry for h in bundles(handle).iter_search('fortyfive', 'simready', 'bin', kind='object', page_size=1)]
    assert entries == ['bin_1', 'bin_2', 'bin_3']
    assert bodies == [
        {'q': 'bin', 'kind': 'object', 'limit': 1},
        {'q': 'bin', 'kind': 'object', 'limit': 1, 'cursor': 'c1', 'version': 4},
        {'q': 'bin', 'kind': 'object', 'limit': 1, 'cursor': 'c2', 'version': 4},
    ]
    bodies.clear()
    assert len(list(bundles(handle).iter_search('fortyfive', 'simready', max_hits=2, page_size=1))) == 2
    assert len(bodies) == 2


def test_iteration_stops_on_a_replaced_index_or_a_looping_cursor():
    calls = []

    def replaced(request):
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(200, json=page([hit('bin_1')], total=2, nextCursor='c1'))
        return httpx.Response(409, json={'error': 'cursor_expired'})
    found = []
    with pytest.raises(BundleSearchError, match='cursor_expired'):
        for item in bundles(replaced).iter_search('fortyfive', 'simready'):
            found.append(item.entry)
    assert found == ['bin_1'] and len(calls) == 2

    looping = bundles(lambda r: httpx.Response(200, json=page([hit('bin_1')], total=5, nextCursor='same')))
    with pytest.raises(BundleSearchError, match='invalid_bundle_search_cursor'):
        list(looping.iter_search('fortyfive', 'simready'))


def _load_inventory_example():
    path = Path(__file__).resolve().parents[1] / 'examples' / 'robot_task_asset_inventory.py'
    spec = importlib.util.spec_from_file_location('robot_task_asset_inventory', path)
    example = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(example)
    return example


def test_documented_inventory_example_is_read_only_and_pinned(capsys):
    example = _load_inventory_example()
    seen = []

    def handle(request):
        seen.append(request)
        body = json.loads(request.content)
        name = body['q'].replace(' ', '_')
        return httpx.Response(200, json=page([hit(name, indexedRef=f'fortyfive/simready@4#{name}', physicalEvidence={
            'dimensionsM': [0.1, 0.1, 0.1], 'massKg': None, 'upAxis': 'Z', 'rigidBodyCount': None, 'source': 'usd:extent'})]))
    report = example.inventory(bundles(handle), 'fortyfive', 'simready', {'bin': 'storage bin', 'item': 'small box'})
    assert {(r.method, r.url.path) for r in seen} == {('POST', PATH)}
    assert [json.loads(r.content).get('version') for r in seen] == [None, 4]
    assert report['indexed'] == {'version': 4, 'latestVersion': 5, 'stale': True}
    candidate = report['roles']['item']['candidates'][0]
    assert candidate['indexedRef'] == 'fortyfive/simready@4#small_box'
    assert candidate['effectiveHash'] == 'sha256:aa'
    assert candidate['unknown'] == ['massKg', 'rigidBodyCount']
    assert 'X-Amz' not in json.dumps(report) and 'caller' not in json.dumps(report)


def test_inventory_example_materializes_pinned_hits_and_verifies_hash(tmp_path):
    from subprocess import CompletedProcess

    example = _load_inventory_example()

    def handle(request):
        body = json.loads(request.content)
        if body['q'] == 'missing':
            return httpx.Response(200, json=page([]))
        name = body['q'].replace(' ', '_')
        return httpx.Response(200, json=page([hit(name, indexedRef=f'fortyfive/simready@4#{name}', effectiveHash=f'blake3:{name}')]))

    report = example.inventory(bundles(handle), 'fortyfive', 'simready', {'bin': 'storage bin', 'empty': 'missing'})
    invocations = []

    def fake_runner(cmd, *, env, capture_output, text, check):
        invocations.append((cmd, env))
        assert 'secret-token' not in cmd
        assert env['DREAMLAKE_API_KEY'] == 'secret-token'
        assert env['DREAMLAKE_REMOTE'] == 'https://api.invalid'
        return CompletedProcess(cmd, 0, stdout=json.dumps({
            'ref': 'fortyfive/simready@3#storage_bin',
            'version': 4,
            'rootHash': 'blake3:root',
            'effectiveHash': 'blake3:storage_bin',
            'output': str(tmp_path / 'bin'),
            'files': 5,
            'lazyFiles': 0,
        }), stderr='')

    materialized = example.materialize_inventory(
        report, tmp_path, lazy=True, remote='https://api.invalid', token='secret-token', cli='/usr/bin/dl', runner=fake_runner
    )
    assert len(invocations) == 1
    assert invocations[0][0] == ['/usr/bin/dl', 'bundle', 'pull', 'fortyfive/simready@4#storage_bin', '-o', str(tmp_path / 'bin'), '--json', '--lazy']
    assert materialized['bin'] == {
        'status': 'materialized',
        'indexedRef': 'fortyfive/simready@4#storage_bin',
        'ref': 'fortyfive/simready@3#storage_bin',
        'version': 4,
        'effectiveHash': 'blake3:storage_bin',
        'rootHash': 'blake3:root',
        'verifiedEffectiveHash': True,
        'output': str(tmp_path / 'bin'),
        'files': 5,
        'lazyFiles': 0,
    }
    assert materialized['empty'] == {'status': 'unfilled', 'reason': 'no_candidates'}


def test_materialize_pinned_accepts_asset_hit_and_fails_closed(tmp_path):
    from subprocess import CompletedProcess

    example = _load_inventory_example()
    found = bundles(lambda r: httpx.Response(200, json=page([
        hit('bin_a', indexedRef='fortyfive/simready@4#bin_a', effectiveHash='blake3:good')
    ]))).search('fortyfive', 'simready', 'bin').hits[0]

    def ok_runner(cmd, **kwargs):
        return CompletedProcess(cmd, 0, stdout=json.dumps({
            'ref': 'fortyfive/simready@3#bin_a', 'version': 4, 'rootHash': 'blake3:root',
            'effectiveHash': 'blake3:good', 'output': str(tmp_path / 'bin_a'), 'files': 2, 'lazyFiles': 0,
        }), stderr='')

    out = example.materialize_pinned(found, tmp_path / 'bin_a', cli='/usr/bin/dl', runner=ok_runner)
    assert out['verifiedEffectiveHash'] is True and out['effectiveHash'] == 'blake3:good'

    # Unpinned hit (older index generation) is refused; never falls back to `ref`.
    unpinned = bundles(lambda r: httpx.Response(200, json=page([hit('bin_a')]))).search('fortyfive', 'simready', 'bin').hits[0]
    with pytest.raises(ValueError, match='indexedRef is missing'):
        example.materialize_pinned(unpinned, tmp_path / 'unpinned', cli='/usr/bin/dl', runner=ok_runner)

    # Effective hash mismatch stops materialization and reports both hashes.
    def wrong_hash(cmd, **kwargs):
        return CompletedProcess(cmd, 0, stdout=json.dumps({
            'ref': 'fortyfive/simready@3#bin_a', 'version': 4, 'effectiveHash': 'blake3:other',
        }), stderr='')

    with pytest.raises(RuntimeError, match='blake3:good.*blake3:other'):
        example.materialize_pinned(found, tmp_path / 'bad_hash', cli='/usr/bin/dl', runner=wrong_hash)

    # Version mismatch stops materialization.
    def wrong_version(cmd, **kwargs):
        return CompletedProcess(cmd, 0, stdout=json.dumps({
            'ref': 'fortyfive/simready@3#bin_a', 'version': 5, 'effectiveHash': 'blake3:good',
        }), stderr='')

    with pytest.raises(RuntimeError, match='version mismatch'):
        example.materialize_pinned(found, tmp_path / 'bad_ver', cli='/usr/bin/dl', runner=wrong_version)

    # CLI failure redacts any token from stderr.
    def failing(cmd, **kwargs):
        return CompletedProcess(cmd, 1, stdout='', stderr='auth failed for tok-secret')

    with pytest.raises(RuntimeError) as err:
        example.materialize_pinned(found, tmp_path / 'err', token='tok-secret', cli='/usr/bin/dl', runner=failing)
    assert 'tok-secret' not in str(err.value) and '[redacted]' in str(err.value)

    # Path traversal in role name is refused before running any CLI command.
    with pytest.raises(ValueError, match='unsafe role name'):
        example.materialize_inventory({'roles': {'../escape': {'candidates': [found.to_agent_dict()]}}}, tmp_path, cli='/usr/bin/dl', runner=ok_runner)
