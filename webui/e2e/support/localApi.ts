import { test as base, type APIRequestContext } from '@playwright/test';

// Playwright pools Node sockets across tests. The local HTTP server may
// close an idle connection while the browser is busy. Use fresh connections
// for fixture writes and checks without replaying POSTs or changing browser traffic.
export const test = base.extend<{ localApi: APIRequestContext }>({
  localApi: async ({ playwright, baseURL }, use) => {
    const api = await playwright.request.newContext({
      baseURL,
      extraHTTPHeaders: { Connection: 'close' },
    });
    try {
      await use(api);
    } finally {
      await api.dispose();
    }
  },
});
