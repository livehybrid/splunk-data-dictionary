// Pure helpers inside the page components. They are private to their modules, so
// the harness exposes them when esbuild reads the file.
import { test, before } from 'node:test';
import assert from 'node:assert/strict';
import { load } from './harness.mjs';

let home;
let fields;

before(async () => {
    home = await load('home/DataDictionaryHome.jsx', ['defToField', 'rowKey', 'parseRowKey', 'hasMetadata', 'metadataPayload']);
    fields = await load('fields/FieldsAdmin.jsx', ['slugify']);
});

test('rowKey and parseRowKey round trip, including sourcetypes that contain colons', () => {
    for (const [index, st] of [['main', 'access_combined'], ['net', 'cisco:asa'], ['x', 'a:b:c'], ['idx', '']]) {
        assert.deepEqual(home.parseRowKey(home.rowKey(index, st)), { index, sourcetype: st });
    }
    assert.equal(home.rowKey('main', 'cisco:asa'), 'index_sourcetype:main:cisco:asa');
});

test('rowKey tolerates a missing index or sourcetype', () => {
    assert.equal(home.rowKey(undefined, undefined), 'index_sourcetype::');
    assert.deepEqual(home.parseRowKey(''), { index: '', sourcetype: '' });
    assert.deepEqual(home.parseRowKey(undefined), { index: '', sourcetype: '' });
    assert.deepEqual(home.parseRowKey('plainindex'), { index: 'plainindex', sourcetype: '' });
});

test('defToField: a boolean is a strict Yes/No, a select keeps its sources and suggestions', () => {
    assert.deepEqual(home.defToField({ _key: 'pii_status', label: 'PII Status', type: 'boolean', options: ['ignored'] }),
        { id: 'pii_status', label: 'PII Status', type: 'boolean', options: ['Yes', 'No'] });
    assert.deepEqual(home.defToField({ _key: 'tier', type: 'select', options: ['Hot', 'Cold'], options_source: { type: 'macro', name: 'm' } }),
        { id: 'tier', label: 'tier', type: 'select', suggestions: ['Hot', 'Cold'], optionsSource: { type: 'macro', name: 'm' } });
    assert.deepEqual(home.defToField({ _key: 'bare' }), { id: 'bare', label: 'bare', type: 'select' });
    assert.deepEqual(home.defToField({ _key: 'e', type: 'select', options: [] }), { id: 'e', label: 'e', type: 'select' });
});

test('hasMetadata is true only for a non-blank value in a known field', () => {
    const f = [{ id: 'data_owner' }, { id: 'pii_status' }];
    assert.equal(home.hasMetadata(null, f), false);
    assert.equal(home.hasMetadata({}, f), false);
    assert.equal(home.hasMetadata({ data_owner: '   ' }, f), false);
    assert.equal(home.hasMetadata({ unrelated: 'x' }, f), false);
    assert.equal(home.hasMetadata({ pii_status: 'No' }, f), true);
    assert.equal(home.hasMetadata({ data_owner: 0 }, f), false);
});

test('metadataPayload keeps only the editable governance fields', () => {
    const f = [{ id: 'data_owner' }, { id: 'pii_status' }];
    const doc = { _key: 'index:main', updated_by: 'admin', updated_at: 5, data_owner: 'alice', pii_status: '', stray: 1 };
    assert.deepEqual(home.metadataPayload(doc, f), { data_owner: 'alice', pii_status: '' });
    assert.deepEqual(home.metadataPayload({}, f), {});
});

test('slugify makes a safe field key', () => {
    assert.equal(fields.slugify('Retention Tier!'), 'retention_tier');
    assert.equal(fields.slugify('  --Data / Owner--  '), 'data_owner');
    assert.equal(fields.slugify(''), '');
    assert.equal(fields.slugify(null), '');
    assert.equal(fields.slugify('AO 9'), 'ao_9');
});
