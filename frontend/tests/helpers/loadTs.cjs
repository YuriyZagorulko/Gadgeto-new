/**
 * Shared TypeScript/alias loader for the storefront tests.
 *
 * The storefront has no third-party test runner, matching the admin package:
 * pure TypeScript helpers are loaded through the already-installed `typescript`
 * compiler, so the suite stays dependency-free and runs on the Node version
 * already used by the Docker images.
 *
 * Also maps the `@/…` path alias (tsconfig `paths`) onto `src/`, because the
 * modules under test import each other through it.
 *
 * Usage:  const { load } = require('./helpers/loadTs.cjs');
 *         const { resolveSiteUrl } = load('../src/lib/site.ts');
 */
const fs = require('node:fs');
const path = require('node:path');
const Module = require('node:module');
const ts = require('typescript');

const SRC = path.resolve(__dirname, '..', '..', 'src');

require.extensions['.ts'] = (module, filename) => {
  const source = fs.readFileSync(filename, 'utf8');
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2020,
      esModuleInterop: true,
    },
    fileName: filename,
  });
  module._compile(outputText, filename);
};

// Resolve `@/x` → `<frontend>/src/x` the same way Next.js/tsconfig does.
const originalResolve = Module._resolveFilename;
Module._resolveFilename = function resolveWithAlias(request, ...rest) {
  if (typeof request === 'string' && request.startsWith('@/')) {
    const target = path.join(SRC, request.slice(2));
    try {
      return originalResolve.call(this, target, ...rest);
    } catch {
      return originalResolve.call(this, `${target}.ts`, ...rest);
    }
  }
  return originalResolve.call(this, request, ...rest);
};

/** Load a TypeScript module by path relative to the `tests/` directory. */
function load(relativePath) {
  return require(path.resolve(__dirname, '..', relativePath));
}

module.exports = { load, SRC };
