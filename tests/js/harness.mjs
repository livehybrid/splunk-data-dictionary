// Loads UI source for the unit tests: bundles it with esbuild (already a
// devDependency, so no new package) and imports the result.
//
// Real @splunk/splunk-utils is bundled, so the URLs and CSRF headers under test
// are the ones the shipped page builds. Only the React UI kits (no DOM here) are
// stubbed. Helpers that the page files keep private are exposed to the test by
// appending an export line when esbuild reads the file: the source is untouched.
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
import { build } from 'esbuild';

export const ROOT = path.resolve(import.meta.dirname, '..', '..');
export const PAGES = path.join(ROOT, 'src', 'main', 'webapp', 'pages');
export const SPLUNKD = '/en-US/splunkd/__raw';
export const CSRF = 'csrf-token-for-tests';
export const APP = 'data_dictionary_for_splunk';

const stubUi = {
    name: 'stub-ui-kits',
    setup(b) {
        b.onResolve({ filter: /^@splunk\/(react-ui|react-icons)(\/|$)/ }, (a) => ({ path: a.path, namespace: 'ui-stub' }));
        b.onLoad({ filter: /.*/, namespace: 'ui-stub' }, () => ({
            contents: 'const c = () => null; module.exports = new Proxy(c, { get: (t, k) => (k === "__esModule" ? false : c) });',
            loader: 'js',
        }));
    },
};

function expose(file, names) {
    return {
        name: 'expose-private-helpers',
        setup(b) {
            if (!names.length) return;
            b.onLoad({ filter: /\.jsx?$/ }, (a) => {
                if (path.resolve(a.path) !== path.resolve(file)) return undefined;
                const src = fs.readFileSync(a.path, 'utf8');
                return { contents: `${src}\nexport { ${names.join(', ')} };\n`, loader: 'jsx', resolveDir: path.dirname(a.path) };
            });
        },
    };
}

export function browserGlobals() {
    // What Splunk Web provides: $C for splunk-utils and a CSRF cookie.
    globalThis.$C = { SPLUNKD_PATH: SPLUNKD, MRSPARKLE_PORT_NUMBER: '8000' };
    globalThis.document = { cookie: `splunkweb_csrf_token_8000=${CSRF}` };
}

export async function load(relFile, names = []) {
    browserGlobals();
    const file = path.join(PAGES, relFile);
    const out = await build({
        entryPoints: [file],
        bundle: true,
        write: false,
        format: 'esm',
        platform: 'node',
        target: 'node22',
        loader: { '.js': 'jsx' },
        define: { 'process.env.NODE_ENV': '"test"' },
        logLevel: 'silent',
        plugins: [stubUi, expose(file, names)],
    });
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'dd-js-'));
    const target = path.join(dir, 'bundle.mjs');
    fs.writeFileSync(target, out.outputFiles[0].text);
    try {
        return await import(pathToFileURL(target).href);
    } finally {
        fs.rmSync(dir, { recursive: true, force: true });
    }
}

// Replace fetch with a recorder. `answer` is a function (url, init) -> {status, body, raw}.
export function mockFetch(answer) {
    const calls = [];
    globalThis.fetch = async (url, init = {}) => {
        calls.push({ url: String(url), init });
        const { status = 200, body = {}, raw } = answer(String(url), init);
        return new Response(raw !== undefined ? raw : JSON.stringify(body), {
            status,
            statusText: status === 200 ? 'OK' : `HTTP ${status}`,
        });
    };
    return calls;
}

// Every [script:...] match pattern in restmap.conf. The oracle for "does the
// endpoint the UI calls exist": a file the UI code never reads.
export function restmapMatches() {
    const text = fs.readFileSync(path.join(ROOT, 'ucc-app', 'default', 'restmap.conf'), 'utf8');
    return [...text.matchAll(/^match\s*=\s*(\S+)/gm)].map((m) => m[1]);
}

export function matchesRestmap(endpointPath, patterns = restmapMatches()) {
    return patterns.some((p) => {
        const re = new RegExp(`^${p.replace(/[.+?^${}()|[\]\\]/g, '\\$&').replace(/\*/g, '[^/]+')}$`);
        return re.test(endpointPath);
    });
}
