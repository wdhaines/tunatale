import { test, expect } from './fixtures';
import * as path from 'node:path';
import * as fs from 'node:fs';
import { fileURLToPath } from 'node:url';
import { backendAvailable, seedSRSItems, resetSRSItems } from './helpers';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const SAMPLE = path.join(__dirname, 'fixtures', 'sample.png');

// tunatale-fau0.5: a picture another card already shows is refused until the
// learner says whether the two words mean the same. On the phone (the owner's
// device), so every control is tapped.
test.use({ viewport: { width: 412, height: 915 }, hasTouch: true, isMobile: true });

test('a picture another card shows asks same meaning or different use', async ({ page, request, backendURL }) => {
	test.skip(!(await backendAvailable(request)), 'Backend not available');
	await resetSRSItems(request);

	const stamp = Date.now();
	const first = `pairone-${stamp}`;
	const second = `pairtwo-${stamp}`;
	await seedSRSItems(request, [
		{ text: first, translation: 'pair test' },
		{ text: second, translation: 'pair test' },
	]);
	const idOf = async (text: string) => {
		const res = await request.get(`${backendURL}/api/srs/items?search=${text}`);
		return (await res.json()).items[0];
	};
	const firstItem = await idOf(first);
	const put = await request.put(`${backendURL}/api/srs/items/${firstItem.id}/image/upload`, {
		multipart: { file: { name: 'sample.png', mimeType: 'image/png', buffer: fs.readFileSync(SAMPLE) } },
	});
	expect(put.ok()).toBeTruthy();

	try {
		await page.goto('/cards');
		const row = page.locator('.row').filter({ hasText: second });
		await expect(row).toBeVisible({ timeout: 10000 });
		await row.getByRole('button', { name: new RegExp(`^Actions for ${second}`) }).tap();
		await row.getByRole('menuitem', { name: 'Change image…' }).tap();
		const modal = page.getByRole('dialog', { name: 'Edit image' });
		await expect(modal).toBeVisible();
		const ask = modal.getByRole('group', { name: 'Same meaning or different use?' });

		// Different use: nothing saved, the editor stays open for another pick.
		await modal.locator('input[type="file"]').setInputFiles(SAMPLE);
		await expect(ask).toContainText(`Card ${firstItem.id} “${first}” already shows this picture`);
		await ask.getByRole('button', { name: 'Different use: pick another' }).tap();
		await expect(ask).toHaveCount(0);
		await expect(modal.getByRole('status')).toContainText('Pick a picture that tells the two words apart');
		expect((await idOf(second)).image_url).toBeNull();

		// Same meaning: shared, and this card's production card suspended (a full tie keeps the first).
		await modal.locator('input[type="file"]').setInputFiles(SAMPLE);
		await ask.getByRole('button', { name: 'Same meaning: share it' }).tap();
		await expect(modal.getByRole('status')).toContainText(`“${second}” production card suspended`);
		await modal.getByRole('button', { name: 'Done' }).tap();
		await expect(modal).not.toBeVisible({ timeout: 10000 });

		const after = await idOf(second);
		expect(after.image_url).not.toBeNull();
		expect(after.directions.production.state).toBe('suspended');
		expect(after.directions.recognition.state).toBe('new');
		expect((await idOf(first)).directions.production.state).toBe('new');
	} finally {
		await resetSRSItems(request);
	}
});
