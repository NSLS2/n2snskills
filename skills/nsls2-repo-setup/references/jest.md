# Jest for JavaScript and TypeScript

Jest is the NSLS-II choice for JavaScript and TypeScript unit tests, with
React Testing Library for components and hooks. Assets: `assets/jest/`.
The reference setup is the `bluesky-react-demo` project (Next.js and Jest,
2024); this skill keeps what still holds and fixes what has aged.

Add Jest only to a repository with no test runner. If it already uses Vitest,
Mocha or ts-jest, keep that and run it from the same `test` script. Install the
packages with `npm install --save-dev` so `package-lock.json` records the
versions; never type package versions from memory.

## Choosing the transformer

Match the compiler the application's own build uses, so tests and production
transform code the same way. Types are never checked by the transformer: the
`typecheck` job does that.

| The repository has | Transformer | Config asset |
| --- | --- | --- |
| `next` | `next/jest` (SWC) and no Babel config at all | `jest.config.next.cjs` |
| `@vitejs/plugin-react-swc` | `@swc/jest` | `jest.config.swc.cjs` |
| `@vitejs/plugin-react`, or no bundler | `babel-jest` | `jest.config.babel.cjs` and `babel.config.cjs` |
| Vitest already in use | keep Vitest | none |
| ts-jest already in use | keep ts-jest, set `isolatedModules` (no type checks there) | none |

Why not always one tool:

- `babel-jest` ships with Jest and has no platform binary. Vite's
  `@vitejs/plugin-react` ignores Babel config files, so a `babel.config.cjs`
  does not change the app build. In Next.js a Babel config makes Next drop
  SWC for Babel, which is why Next.js uses `next/jest` instead.
- `@swc/jest` is the fastest and needs no Babel packages, but it ships a
  compiled binary per platform. A `package-lock.json` made on macOS can lack the
  Linux one (an npm optional-dependency bug), so check the lock lists
  `@swc/core-linux-x64-gnu`, or regenerate it on Linux.
- `ts-jest` type checks every test file and its imports (slow), duplicating the
  `tsc` job, and its major version must match Jest's.
- Neither Babel nor SWC supports `const enum` across files, `namespace`, or
  `export =`; `isolatedModules: true` in `tsconfig.json` already forbids them.

## Files to add

1. `jest.config.cjs` from the table above. Always `.cjs`: it loads in packages
   with and without `"type": "module"`.
2. `babel.config.cjs` only for `babel-jest`.
3. `jest.setup.ts` (`@testing-library/jest-dom/jest-globals`).
4. `"test": "jest"` in `package.json`, and `"typecheck": "tsc --noEmit"` if it
   is missing (add `-p tsconfig.json` when there are several).
5. The first test, next to the code it tests (`__tests__/*.test.ts(x)` or
   `*.test.ts(x)`). `assets/jest/example.test.tsx` shows the shape; replace it
   with a real test of the project's own component or hook, or ask the user for
   one. Jest exits with an error when it finds no tests, and a fake test proves
   nothing.

Packages (all `--save-dev`; install them in one command so the versions are
compatible, and keep `jest` and `jest-environment-jsdom` on the same major):

- always: `jest`, `jest-environment-jsdom`, `@jest/globals`,
  `@testing-library/react`, `@testing-library/jest-dom`,
  `@testing-library/user-event`, `identity-obj-proxy`, `typescript`
- `babel-jest`: `babel-jest`, `@babel/core`, `@babel/preset-env`,
  `@babel/preset-react`, `@babel/preset-typescript`
- `@swc/jest`: `@swc/jest`, `@swc/core`
- Next.js: nothing more; `next/jest` is part of `next`

## Aged choices in the reference project, and what replaced them

| In `bluesky-react-demo` | Here |
| --- | --- |
| `"\.css$"` in a normal string (the backslash is lost) | `'\\.(css\|less\|scss\|sass)$'` |
| `module.exports` in `.js` config files | `.cjs`, so they load under `"type": "module"` |
| Babel config with `next` (needed `forceSwcTransforms`) | `next/jest` |
| tests without `toBeInTheDocument()` and friends | `@testing-library/jest-dom/jest-globals` |
| husky, lint-staged, commitlint, standard-version, ESLint | prek, `nsls2-commit`, Biome |
| conda `requirements.yaml` for Node | `setup-node` in CI; pixi's `nodejs` for the lint tools |

## Type checking the tests

None of the transformers checks types, so `tsconfig.json` must include the
test files (the default `**/*.ts` and `**/*.tsx` does). Tests that import
`describe`, `test` and `expect` from `@jest/globals` are typed without
`@types/jest`. JavaScript tests are checked only with `allowJs` and `checkJs`
(or a `// @ts-check` comment at the top of the file, as the reference project
does).

## Existing failures

Do not rewrite a repository's existing tests to fit these configs. If its
tests already run, keep its runner and transformer and add only the CI jobs.
