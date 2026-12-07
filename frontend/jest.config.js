const nextJest = require('next/jest');

const createJestConfig = nextJest({
  dir: './',
});

const customJestConfig = {
  setupFilesAfterEnv: ['<rootDir>/jest.setup.js'],
  testEnvironment: 'jest-environment-jsdom',
  moduleNameMapper: {
    '^@/(.*)$': '<rootDir>/src/$1',
  },
  testPathIgnorePatterns: [
    '<rootDir>/node_modules/',
    '<rootDir>/.next/',
    // Playwright specs. They import from '@playwright/test', which has no jest
    // runner, so jest collected them and reported four suites that can never run.
    '<rootDir>/e2e/',
  ],
  // T-059 (P-24B, 2026-12-07): ratchet at the measured floor of the full suite
  // (30.95% statements, 23.09% branches, 26.34% functions, 31.99% lines).
  // Raise these as coverage grows; never lower them. Note ci.yml's
  // `--coverageThreshold` flag overrides this block while it is passed.
  coverageThreshold: {
    global: { statements: 30, branches: 23, functions: 26, lines: 31 },
  },
  collectCoverageFrom: [
    'src/**/*.{ts,tsx}',
    '!src/**/*.d.ts',
    '!src/**/index.ts',
  ],
};

module.exports = createJestConfig(customJestConfig);
