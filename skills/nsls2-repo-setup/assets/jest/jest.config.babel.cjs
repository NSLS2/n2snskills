// Jest with babel-jest. Save as jest.config.cjs (.cjs works whether or not
// package.json has "type": "module"). Needs babel.config.cjs.
module.exports = {
  testEnvironment: 'jest-environment-jsdom',
  setupFilesAfterEnv: ['<rootDir>/jest.setup.ts'],
  moduleNameMapper: {
    // Stylesheets and images are not tests' concern
    '\\.(css|less|scss|sass)$': 'identity-obj-proxy',
    // Match the paths of tsconfig.json, for example "@/*": ["./src/*"]
    // '^@/(.*)$': '<rootDir>/src/$1',
  },
};
