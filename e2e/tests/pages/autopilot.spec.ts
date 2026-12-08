import { expect, test } from '@/fixtures/vehicle'

test('Autopilot page shows the board name', async ({ page }) => {
  await page.goto('/vehicle/autopilot')
  await expect(page.getByTestId('autopilot-board-name')).toHaveText(/^\s*(?!Unknown)\S/)
})

for (const name of ['VaroPod-v1', 'VaroPod-v164']) {
  test(`Serial configuration is available for ${name}`, async ({ page }) => {
    await page.route('**/ardupilot-manager/v1.0/board', (route) => route.fulfill({
      json: { name, manufacturer: 'Remora Robotics', platform: name.endsWith('64') ? 'navigator64' : 'navigator' },
    }))
    await page.route('**/ardupilot-manager/v1.0/serials', (route) => route.fulfill({
      json: [{ port: 'C', endpoint: '/dev/ttyAMA0' }],
    }))
    await page.goto('/vehicle/autopilot')
    await expect(page.getByTestId('autopilot-board-name')).toHaveText(name)
    await page.getByTestId('serial-configuration-panel').click()
    await expect(page.getByTestId('serial-port-C')).toBeVisible()
  })
}
