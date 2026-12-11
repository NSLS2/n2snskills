// Babel configuration for babel-jest only. Do not add it to a Next.js project
// (use jest.config.next.cjs) and keep the .cjs extension in "type": "module"
// packages. Vite's @vitejs/plugin-react ignores this file.
module.exports = {
  presets: [
    ['@babel/preset-env', { targets: { node: 'current' } }],
    '@babel/preset-typescript',
    ['@babel/preset-react', { runtime: 'automatic' }],
  ],
};
