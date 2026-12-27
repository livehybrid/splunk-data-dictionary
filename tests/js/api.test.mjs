// The page's REST client (src/main/webapp/pages/home/api.js): the URL, method,
// headers and body each call sends, and how failures reach the caller.
import { test, before, beforeEach } from 'node:test';
import assert from 'node:assert/strict';
import { load, mockFetch, matchesRestmap, restmapMatches, SPLUNKD, CSRF, APP } from './harness.mjs';

let api;
let calls;
const BASE = `${SPLUNKD}/servicesNS/-/${APP}/data_dictionary/`;

before(async () => {
    api = await load('home/api.js');
});

beforeEach(() => {
    calls = mockFetch(() => ({ body: { ok: true } }));
});

const endpointOf = (c) => c.url.slice(BASE.length);

test('reads go to the app-scoped data_dictionary endpoints', async () => {
    await api.ping();
    await api.getPermissions();
    await api.getDiscoveryIndexes();
    await api.getDiscoverySourcetypes();
    await api.getDiscoveryCatalog();
    await api.getMetadataList();
    await api.getMetadata('index:main');
    assert.deepEqual(calls.map(endpointOf), [
        'ping', 'permissions', 'discovery/indexes', 'discovery/sourcetypes', 'discovery/catalog',
        'metadata', 'metadata/index%3Amain',
    ]);
    for (const c of calls) {
        assert.ok(c.url.startsWith(BASE), c.url);
        assert.equal(c.init.method || 'GET', 'GET');
    }
});

test('every endpoint the client can call is routed by restmap.conf', async () => {
    await api.ping();
    await api.getPermissions();
    await api.getDiscoveryIndexes();
    await api.getDiscoverySourcetypes();
    await api.getDiscoveryCatalog();
    await api.getMetadataList();
    await api.getMetadata('index:main');
    await api.getOptions('macro', 'data_owner_list');
    await api.getFieldDefs();
    await api.triggerCatalogBuild();
    await api.upsertFieldDef('f1', { label: 'F1' });
    await api.deleteFieldDef('f1');
    await api.upsertMetadata('index:main', { data_owner: 'x' });
    assert.equal(calls.length, 13);
    const patterns = restmapMatches();
    assert.ok(patterns.length >= 10, 'restmap.conf yielded no match patterns');
    for (const c of calls) {
        const p = new URL(c.url, 'http://x').pathname.replace(`${SPLUNKD}/servicesNS/-/${APP}`, '');
        assert.ok(matchesRestmap(p, patterns), `${p} is not routed by any restmap.conf match`);
    }
});

test('the restmap oracle rejects an unrouted path (positive control)', () => {
    assert.equal(matchesRestmap('/data_dictionary/ping'), true);
    assert.equal(matchesRestmap('/data_dictionary/metadata/index%3Amain'), true);
    assert.equal(matchesRestmap('/data_dictionary/not-a-thing'), false);
});

test('keys are percent-encoded so a sourcetype with a colon stays one path segment', async () => {
    await api.getMetadata('sourcetype:cisco:asa');
    await api.upsertMetadata('index_sourcetype:main:a/b', {});
    await api.upsertFieldDef('a b', {});
    await api.deleteFieldDef('a/b');
    assert.deepEqual(calls.map(endpointOf), [
        'metadata/sourcetype%3Acisco%3Aasa',
        'metadata/index_sourcetype%3Amain%3Aa%2Fb',
        'field-defs/a%20b',
        'field-defs/a%2Fb',
    ]);
});

test('getOptions asks for the macro or the lookup by name and tolerates a missing list', async () => {
    calls = mockFetch(() => ({ body: { options: ['a', 'b'] } }));
    assert.deepEqual(await api.getOptions('macro', 'data_owner_list'), ['a', 'b']);
    assert.deepEqual(await api.getOptions('lookup', 'pii levels'), ['a', 'b']);
    assert.deepEqual(calls.map(endpointOf), ['options?macro=data_owner_list', 'options?lookup=pii+levels']);
    mockFetch(() => ({ body: { options: 'not a list' } }));
    assert.deepEqual(await api.getOptions('macro', 'x'), []);
    mockFetch(() => ({ body: {} }));
    assert.deepEqual(await api.getOptions('macro', 'x'), []);
});

test('getFieldDefs unwraps field_defs and tolerates a missing list', async () => {
    mockFetch(() => ({ body: { field_defs: [{ _key: 'a' }] } }));
    assert.deepEqual(await api.getFieldDefs(), [{ _key: 'a' }]);
    mockFetch(() => ({ body: { error: 'x' } }));
    assert.deepEqual(await api.getFieldDefs(), []);
});

test('writes carry the CSRF key, the session cookie and a JSON body', async () => {
    await api.upsertMetadata('index:main', { data_owner: 'alice', pii_status: 'Yes' });
    await api.upsertFieldDef('tier', { label: 'Tier', type: 'select', options: ['a'] });
    await api.deleteFieldDef('tier');
    await api.triggerCatalogBuild();
    const [meta, def, del, build] = calls;

    assert.equal(meta.init.method, 'POST');
    assert.equal(meta.init.headers['Content-Type'], 'application/json');
    assert.deepEqual(JSON.parse(meta.init.body), { _key: 'index:main', data_owner: 'alice', pii_status: 'Yes' });

    assert.equal(def.init.method, 'POST');
    assert.equal(def.init.headers['Content-Type'], 'application/json');
    assert.deepEqual(JSON.parse(def.init.body), { label: 'Tier', type: 'select', options: ['a'] });

    assert.equal(del.init.method, 'DELETE');
    assert.equal(build.init.method, 'POST');
    for (const c of calls) {
        assert.equal(c.init.headers['X-Splunk-Form-Key'], CSRF, `${c.init.method} ${c.url} lacks the CSRF key`);
        assert.equal(c.init.headers['X-Requested-With'], 'XMLHttpRequest');
        assert.equal(c.init.credentials, 'include');
    }
});

test('upsertMetadata puts the key in the body as well as the path', async () => {
    await api.upsertMetadata('sourcetype:cisco:asa', { data_owner: 'x' });
    assert.equal(JSON.parse(calls[0].init.body)._key, 'sourcetype:cisco:asa');
    assert.ok(calls[0].url.endsWith('/metadata/sourcetype%3Acisco%3Aasa'));
});

test('a failed read throws the server error text, else the status text', async () => {
    mockFetch(() => ({ status: 403, body: { error: 'You need edit_data_dictionary' } }));
    await assert.rejects(api.getPermissions(), /edit_data_dictionary/);
    mockFetch(() => ({ status: 500, raw: 'plain text failure' }));
    await assert.rejects(api.ping(), /plain text failure/);
    mockFetch(() => ({ status: 502, raw: '' }));
    await assert.rejects(api.ping(), /HTTP 502/);
});

test('a failed write throws the server error, so a 403 reaches the user', async () => {
    mockFetch(() => ({ status: 403, body: { error: 'forbidden: edit_data_dictionary required' } }));
    await assert.rejects(api.upsertMetadata('index:main', {}), /edit_data_dictionary required/);
    await assert.rejects(api.upsertFieldDef('f', {}), /edit_data_dictionary required/);
    mockFetch(() => ({ status: 500, raw: 'not json' }));
    await assert.rejects(api.upsertMetadata('index:main', {}), /not json/);
    await assert.rejects(api.upsertFieldDef('f', {}), /not json/);
    // deleteFieldDef reports the status text only.
    mockFetch(() => ({ status: 403, body: { error: 'forbidden' } }));
    await assert.rejects(api.deleteFieldDef('f'), /HTTP 403/);
});
