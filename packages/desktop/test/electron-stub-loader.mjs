/**
 * Resolve `electron` to the test stub.
 *
 * Run tests that import the built main bundle with:
 *
 *     npm run test:main
 *
 * This file is the loader thread; `register-electron-stub.mjs` installs it.
 */
export async function resolve(specifier, context, next) {
  if (specifier === 'electron') {
    return {
      url: new URL('./electron-stub.mjs', import.meta.url).href,
      shortCircuit: true,
    };
  }
  return next(specifier, context);
}
