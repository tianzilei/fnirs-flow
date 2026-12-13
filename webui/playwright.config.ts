import { defineConfig, devices } from '@playwright/test';
const chromiumExecutable = process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE;
const chromiumOnlyRealTests = /\/(?!(?:ai-assistance|atom-import|data-workspace|flow-validation|guided-ux11)-real\.spec\.ts$)[^/]+-real\.spec\.ts$/;

export default defineConfig({
  testDir: './e2e',
  testIgnore: '**/._*',
  fullyParallel: true,
  // The packaged AI tests replace one provider catalog in the shared test server.
  workers: process.env.FNIRS_AI_PROVIDER_E2E === '1' ? 1 : undefined,
  forbidOnly: Boolean(process.env.CI),
  retries: process.env.CI ? 1 : 0,
  outputDir: './test-results',
  reporter: 'list',
  use: {
    baseURL: process.env.FNIRS_PLAYWRIGHT_BASE_URL ?? 'http://127.0.0.1:4173',
    screenshot: 'only-on-failure',
    trace: 'retain-on-failure',
  },
  projects: [
    {
      name: 'chromium',
      use: {
        ...devices['Desktop Chrome'],
        launchOptions: chromiumExecutable ? { executablePath: chromiumExecutable } : undefined,
      },
    },
    {
      name: 'firefox',
      testIgnore: ['**/._*', chromiumOnlyRealTests],
      use: {
        ...devices['Desktop Firefox'],
        launchOptions: {
          firefoxUserPrefs: {
            'gfx.webrender.all': false,
            'gfx.webrender.software': false,
            'layers.acceleration.disabled': true,
          },
        },
      },
    },
    {
      name: 'webkit',
      testIgnore: ['**/._*', chromiumOnlyRealTests],
      use: { ...devices['Desktop Safari'] },
    },
  ],
});
