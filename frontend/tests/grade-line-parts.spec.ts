import { test, expect } from './fixtures';
import { BACKEND, CANNED_STORY, backendAvailable, resetSRSItems } from './helpers';

// Oracle row O12 of design-tegj28-part-key-2026-12-17.md (tunatale-tegj.28): a line the card
// list gives in two parts is two rows on Grade › New cards, each its own line key, each naming
// its part beside the speaker, and each with its own card. The real backend builds the rows from
// the imported list; the real page draws them (AGENTS.md § "Work the learner sees is done at the
// screen"). No word is suggested a gloss, so nothing asks the model.

const STORY = {
	...CANNED_STORY,
	cards: {
		set: 'e2e-parts',
		items: [
			{
				kind: 'sentence',
				line: 2,
				part: 1,
				speaker: 'Per',
				role: 'male-1',
				text: 'Prosim',
				spoken: 'Prosim',
				english: 'Please',
				glosses: [],
				cue: null,
				whole: true,
				blanks: [],
			},
			{
				kind: 'sentence',
				line: 2,
				part: 2,
				speaker: 'Per',
				role: 'male-1',
				text: 'kavo.',
				spoken: 'kavo.',
				english: 'a coffee.',
				glosses: [],
				cue: { speaker: 'Per', role: 'male-1', text: 'Prosim', spoken: 'Prosim', english: 'Please', glosses: [] },
				whole: true,
				blanks: [],
			},
		],
	},
};

let declinedWords: string[] = [];

test.beforeEach(async ({ request }) => {
	if (await backendAvailable(request)) await resetSRSItems(request);
});
test.afterEach(async ({ request }) => {
	if (!(await backendAvailable(request))) return;
	for (const lemma of declinedWords) {
		const restored = await request.delete(`${BACKEND}/api/srs/ignored-lemmas`, {
			params: { lemma, language_code: 'sl' },
		});
		expect(restored.ok(), `restoring ${lemma}: ${await restored.text()}`).toBe(true);
	}
	declinedWords = [];
	await resetSRSItems(request);
});

test('grade: a line listed in two parts is two rows, each naming its part', async ({ page, request }) => {
	test.skip(!(await backendAvailable(request)), 'Backend not available');

	const topic = 'e2e grade line parts';
	const curr = await request.post(`${BACKEND}/api/curriculum/import`, {
		data: {
			topic,
			language_code: 'sl',
			cefr_level: 'A2',
			days: [
				{
					day: 1,
					title: 'Day 1',
					focus: topic,
					collocations: ['dober dan'],
					learning_objective: 'order',
					story_guidance: 'order',
				},
			],
		},
	});
	expect(curr.ok(), await curr.text()).toBe(true);
	const imp = await request.post(`${BACKEND}/api/story/import`, {
		data: { curriculum_id: (await curr.json()).id, day: 1, story: STORY },
	});
	expect(imp.ok(), await imp.text()).toBe(true);
	const { id: lessonId } = await imp.json();
	const planUrl = `${BACKEND}/api/srs/content/${lessonId}/grade-plan`;

	const before = await (await request.get(planUrl)).json();
	const declined = [
		...before.suggestions.words.map((w: { key: string }) => ({ kind: 'word', key: w.key })),
		...before.suggestions.contrast.map((c: { form: string }) => ({ kind: 'contrast', key: c.form })),
	];
	declinedWords = before.suggestions.words.map((w: { key: string }) => w.key);
	const first = await request.post(`${BACKEND}/api/srs/content/${lessonId}/grade`, { data: { declined } });
	expect(first.ok(), await first.text()).toBe(true);

	await page.goto(`/grade/${lessonId}`);
	// Nothing of this lesson can be graded yet, so its new cards are the whole page (tunatale-h0q3.116).
	await expect(page.getByText('Nothing to grade yet. Cards you can still add:')).toBeVisible();
	const part1 = page.locator('[data-line-key="sent:e2e-parts:2.1"]');
	const part2 = page.locator('[data-line-key="sent:e2e-parts:2.2"]');
	await expect(part1.getByText('part 1 of 2')).toBeVisible({ timeout: 10000 });
	await expect(part2.getByText('part 2 of 2')).toBeVisible();
	await expect(part1.getByText('1 card', { exact: true })).toBeVisible();
	await expect(part2.getByText('1 card', { exact: true })).toBeVisible();
	await expect(part1.getByRole('button', { name: 'Prosim', exact: true })).toBeVisible();
	await expect(part2.getByRole('button', { name: 'kavo', exact: true })).toBeVisible();
	// No whole-line row: the line is its parts.
	await expect(page.locator('[data-line-key="sent:e2e-parts:2"]')).toHaveCount(0);
});
