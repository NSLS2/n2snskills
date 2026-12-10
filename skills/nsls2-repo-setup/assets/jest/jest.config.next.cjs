// Jest for Next.js: next/jest sets up the SWC transform, CSS and image mocks,
// .env loading and the path aliases of tsconfig.json. Save as jest.config.cjs.
// Do not add a Babel config: its presence makes Next.js switch from SWC to Babel.
const nextJest = require('next/jest');

const createJestConfig = nextJest({ dir: './' });

module.exports = createJestConfig({
  testEnvironment: 'jest-environment-jsdom',
  setupFilesAfterEnv: ['<rootDir>/jest.setup.ts'],
});
