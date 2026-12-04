// Compare what a packed package's own package.json promises in main, bin and
// exports with the files in that same archive. npm, pnpm and Yarn all write this format.
//
// Usage: node inspect-packed-entrypoints.mjs <archive.tgz>
//
// Prints one JSON object: name, version, digest, checked_target_count,
// missing_targets and unsupported_targets, or error when the archive can't be
// inspected. Exits 0 either way; a non-zero exit is a bug in this script.
//
// The archive is listed with the runner's tar: Node.js has gzip but no tar reader.
// Syntax is kept to what Node.js 14 runs, since this uses whichever Node.js ran the
// package manager.

import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { posix } from 'node:path';

function tar(args, archive) {
  try {
    return execFileSync('tar', args, { input: archive, maxBuffer: 1 << 29, stdio: ['pipe', 'pipe', 'pipe'] });
  } catch (e) {
    if (e.code === 'ENOENT') throw new Error('tar was not found on the runner, so the archive could not be read');
    const reason = String(e.stderr || e.message).split('\n').map((l) => l.trim()).filter(Boolean)[0];
    throw new Error(`tar could not read the archive: ${reason}`);
  }
}

// The files packed, relative to the package root. npm, pnpm and Yarn put everything
// under package/.
function packedFiles(archive) {
  const files = new Set();
  const lines = tar(['-tzf', '-'], archive).toString('latin1').split('\n');
  // Yarn 1 also writes directory entries. A verbose listing starts each line with the
  // entry's type, as ls -l does, in the same order.
  const types = tar(['-tvzf', '-'], archive).toString('latin1').split('\n').map((line) => line[0]);
  lines.forEach((line, i) => {
    if (types[i] === 'd') return;
    // Outside a UTF-8 locale tar prints a non-ASCII byte as an octal escape (\303\251).
    const unescaped = line.replace(/\\(\\|[0-7]{3})/g, (_, e) => (e === '\\' ? e : String.fromCharCode(parseInt(e, 8))));
    const name = Buffer.from(unescaped, 'latin1').toString('utf8').replace(/^\.\//, '');
    if (name.startsWith('package/') && !name.endsWith('/')) files.add(name.slice('package/'.length));
  });
  return files;
}

// "./dist/a.js", "dist/a.js" and "/dist/a.js" all name dist/a.js in the package.
function packagePath(target) {
  return posix.normalize(`/${target}`).slice(1).replace(/\/$/, '');
}

function inspectManifest(manifest, files) {
  const missing = [];
  const unsupported = [];
  let checked = 0;

  // A declaration is satisfied when the archive holds any of the files it can resolve to.
  const check = (declaration, candidates) => {
    checked += 1;
    if (!candidates.some((file) => files.has(file))) missing.push(declaration);
  };
  const skip = (declaration, reason) => unsupported.push({ ...declaration, reason });

  const { main, bin, exports } = manifest;

  if (typeof main === 'string' && main !== '') {
    // require() also takes a path without its extension, or a directory with an index file.
    const path = packagePath(main);
    const candidates = path === '' ? [] : [path, `${path}.js`, `${path}.json`, `${path}.node`];
    candidates.push(...['index.js', 'index.json', 'index.node'].map((index) => posix.join(path, index)));
    check({ field: 'main', target: main }, candidates);
  } else if (main !== undefined && main !== null) {
    skip({ field: 'main' }, 'not a file path');
  }

  if (typeof bin === 'string' || (bin !== null && typeof bin === 'object' && !Array.isArray(bin))) {
    // A bare path installs one command, named after the package.
    const commands = typeof bin === 'string' ? { [String(manifest.name).split('/').pop()]: bin } : bin;
    for (const [key, target] of Object.entries(commands)) {
      if (typeof target === 'string' && target !== '') check({ field: 'bin', key, target }, [packagePath(target)]);
      else skip({ field: 'bin', key }, 'not a file path');
    }
  } else if (bin !== undefined && bin !== null) {
    skip({ field: 'bin' }, 'not a path or a map of command names to paths');
  }

  // Follow one subpath's target through its nested conditions down to file paths.
  const walk = (key, conditions, target) => {
    const declaration = { field: 'exports', key };
    if (conditions.length > 0) declaration.condition = conditions.join('.');
    if (target === null) return; // null closes a subpath on purpose
    if (Array.isArray(target)) return skip(declaration, 'list of fallback targets');
    if (typeof target === 'object') {
      for (const [condition, nested] of Object.entries(target)) walk(key, [...conditions, condition], nested);
      return;
    }
    if (typeof target !== 'string') return skip(declaration, 'not a file path');
    declaration.target = target;
    if (conditions.some((c) => c === 'types' || c.startsWith('types@'))) return skip(declaration, 'TypeScript type declaration');
    if (target.includes('*')) return skip(declaration, 'subpath pattern');
    if (!target.startsWith('./') || target.endsWith('/') || target.split('/').includes('..')) {
      return skip(declaration, 'not a file path starting with ./');
    }
    check(declaration, [packagePath(target)]);
  };

  const isMap = exports !== null && typeof exports === 'object' && !Array.isArray(exports);
  const keys = isMap ? Object.keys(exports) : [];
  const subpaths = keys.filter((key) => key.startsWith('.'));
  if (subpaths.length === 0) {
    // Shorthand for the package root: a bare target, or conditions at the top level.
    if (exports !== undefined) walk('.', [], exports);
  } else if (subpaths.length !== keys.length) {
    skip({ field: 'exports' }, 'mixes subpaths and conditions');
  } else {
    for (const key of keys) {
      if (key.includes('*') || key.endsWith('/')) skip({ field: 'exports', key }, 'subpath pattern');
      else walk(key, [], exports[key]);
    }
  }

  return { checked_target_count: checked, missing_targets: missing, unsupported_targets: unsupported };
}

function inspect(archivePath) {
  let archive;
  try {
    archive = readFileSync(archivePath);
  } catch (e) {
    return { error: `The archive could not be read: ${e.code || e.message}` };
  }
  // Lets a later job confirm that the file it publishes is the one inspected here.
  const result = { digest: `sha256:${createHash('sha256').update(archive).digest('hex')}` };
  try {
    const files = packedFiles(archive);
    if (!files.has('package.json')) throw new Error('The archive has no package/package.json, so it is not an npm package');
    const source = tar(['-xzOf', '-', 'package/package.json'], archive).toString('utf8');
    let manifest;
    try {
      manifest = JSON.parse(source);
    } catch (e) {
      throw new Error(`The archive's package.json could not be parsed: ${e.message}`);
    }
    if (manifest === null || typeof manifest !== 'object' || Array.isArray(manifest)) {
      throw new Error("The archive's package.json is not a JSON object");
    }
    if (typeof manifest.name === 'string') result.name = manifest.name;
    if (typeof manifest.version === 'string') result.version = manifest.version;
    return { ...result, ...inspectManifest(manifest, files) };
  } catch (e) {
    return { ...result, error: e.message };
  }
}

console.log(JSON.stringify(inspect(process.argv[2])));
