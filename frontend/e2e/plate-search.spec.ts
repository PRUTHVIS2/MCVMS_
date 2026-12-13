import { test, expect } from '@playwright/test';
import { fileURLToPath } from 'node:url';

// Synthetic test pattern. WebM, because Playwright's Chromium cannot play H.264.
const CLIP = fileURLToPath(new URL('./fixtures/clip.webm', import.meta.url));

const event = (id: string, camera: string, severity: string, kind: string, subject: Record<string, unknown>) => ({
  id,
  camera_id: camera,
  camera_name: camera,
  zone_name: 'Gate line',
  severity,
  kind,
  status: 'open',
  started_at: 1793673891000,
  ended_at: 1793673892000,
  subject,
  confidence: 0.9,
  clip_id: `clip_${id}`,
});
const plate = (text: string) => ({
  cls: 'car', plate: text, plate_status: 'ok', plate_confidence: 0.95, plate_crop: 'x_plate.jpg',
});
const EVENTS = [
  event('evt_a', 'cam01', 'medium', 'line_crossing', plate('KA05AB1234')),
  event('evt_b', 'cam01', 'medium', 'line_crossing', plate('MH12XY5678')),
  event('evt_c', 'cam03', 'critical', 'line_crossing', plate('TN09ZZ0001')),
  event('evt_p', 'cam03', 'medium', 'presence', { cls: 'person' }),
];

test('search a partial plate, open the event and play the clip', async ({ page }) => {
  await page.route('**/api/v1/**', (route) => route.fulfill({ json: [] }));
  await page.route('**/api/v1/auth/login', (route) =>
    route.fulfill({ json: { access_token: 'mock_token', token_type: 'bearer' } })
  );
  await page.route('**/api/v1/auth/me', (route) =>
    route.fulfill({ json: { id: 'u1', username: 'admin', role: 'owner', active: true, created_at: 1, cameras: [] } })
  );
  await page.route('**/api/v1/events?*', (route) => {
    const query = (new URL(route.request().url()).searchParams.get('plate') ?? '').toUpperCase();
    return route.fulfill({
      json: EVENTS.filter((e) => !query || String((e.subject as { plate?: string }).plate ?? '').includes(query)),
    });
  });
  await page.route('**/api/v1/events/*/clip*', (route) => route.fulfill({ path: CLIP, contentType: 'video/webm' }));
  await page.route('**/api/v1/events/*/plate-crop*', (route) =>
    route.fulfill({
      contentType: 'image/svg+xml',
      body: '<svg xmlns="http://www.w3.org/2000/svg" width="200" height="50"><rect width="200" height="50" fill="#fff"/></svg>',
    })
  );

  await page.goto('/');
  await page.fill('input#username', 'admin');
  await page.fill('input#password', 'adminpass');
  await page.click('button[type="submit"]');
  await page.click('button:has-text("Events")');

  // A person event and plate events side by side
  await expect(page.getByTestId('event-plate-evt_p')).toHaveText('—');
  await expect(page.getByTestId('event-plate-evt_a')).toHaveText('KA05AB1234');

  await page.getByTestId('plate-search').fill('zz99');
  await expect(page.getByText('No clips with that plate')).toBeVisible();

  await page.getByTestId('plate-search').fill('05ab');
  await expect(page.getByTestId('event-row-evt_a')).toBeVisible();
  await expect(page.locator('[data-testid^="event-row-"]')).toHaveCount(1);

  await page.getByTestId('event-row-evt_a').click();
  const card = page.getByTestId('event-plate-card');
  await expect(card.getByText('KA05AB1234')).toBeVisible();
  await expect(card.getByText(/please verify/i)).toBeVisible();
  await expect(card.getByTestId('event-plate-crop')).toBeVisible();

  const video = page.getByTestId('event-clip-player');
  await video.evaluate(async (v: HTMLVideoElement) => {
    v.muted = true;
    await v.play();
  });
  await expect.poll(() => video.evaluate((v: HTMLVideoElement) => v.currentTime)).toBeGreaterThan(0.3);

  await page.getByRole('button', { name: 'Close detail drawer' }).click();
  await page.getByTestId('plate-search-clear').click();
  await expect(page.locator('[data-testid^="event-row-"]')).toHaveCount(4);
});
