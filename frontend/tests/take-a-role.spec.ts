/**
 * Take-a-role on the real Listen screen (tunatale-h0q3.88, design row J1).
 *
 * The story is imported through the real backend, so the TAKE_ROLE sections are
 * the real builder's: which characters, in what order, and each track's phrases
 * and roles. Only the audio is stood in for (e2e has no TTS): the lesson-audio
 * route answers with one row per built section, its cues the section's own
 * phrases a second apart, and every recording is silence.
 */
import type { APIRequestContext, Page } from "@playwright/test";
import { test, expect } from "./fixtures";
import { BACKEND, backendAvailable, serveWav } from "./helpers";

test.use({
	viewport: { width: 412, height: 915 },
	serviceWorkers: "block",
	launchOptions: { args: ["--autoplay-policy=no-user-gesture-required", "--mute-audio"] },
});

const INSTRUCTIONS: Record<string, string> = {
	Juan: "Take Juan's part. Say his lines.",
	Maria: "Take Maria's part. Say her lines.",
	// A two-word name, as Wolff's are (Mister Abaya, Asawa ni Dodong): too wide for one line in
	// the chip's quarter, and each word short enough for a line of its own in any font. Doktor
	// Fernandez is not used here: whether "Fernandez" fits depends on the font (it fits on macOS
	// and not on CI's Linux runner), and a cut long word is the owner's accepted cost.
	"Mister Abaya": "Take Mister Abaya's part. Say his line.",
};
// How the narrator says each name on a names track (tunatale-h0q3.92).
const NAMES: Record<string, string> = { Juan: "Juan", Maria: "Maria", "Mister Abaya": "Mister Abaya" };

// Juan has 3 lines, Maria 2, Mister Abaya 1 (in Juan's voice): the rotation is Juan, Maria, Mister Abaya.
const STORY = {
	title: "At the door",
	key_phrases: [{ phrase: "dober dan", translation: "good day" }],
	scenes: [
		{
			label: "At the door",
			lines: [
				{ speaker: "male-1", character: "Juan", text: "Dober dan.", translation: "Good day." },
				{ speaker: "female-1", character: "Maria", text: "Kako si?", translation: "How are you?" },
				{ speaker: "male-1", character: "Juan", text: "Dobro.", translation: "Fine." },
			],
		},
		{
			label: "Later",
			lines: [
				{ speaker: "female-1", character: "Maria", text: "Grem domov.", translation: "I'm going home." },
				{ speaker: "male-1", character: "Juan", text: "Adijo.", translation: "Bye." },
				{ speaker: "male-1", character: "Mister Abaya", text: "Hvala.", translation: "Thanks." },
			],
		},
	],
	// Every word glossed, so the import asks the LLM for none.
	dialogue_glosses: [
		["dober", "good"],
		["dan", "day"],
		["kako", "how"],
		["si", "you are"],
		["dobro", "fine"],
		["grem", "I go"],
		["domov", "home"],
		["adijo", "bye"],
		["hvala", "thanks"],
	].map(([word, translation]) => ({ word, translation })),
	take_role: { instructions: INSTRUCTIONS, names: NAMES },
};

async function seed(request: APIRequestContext) {
	const curriculum = await (
		await request.post(`${BACKEND}/api/curriculum/import`, {
			data: {
				topic: "take-a-role-e2e",
				language_code: "sl",
				cefr_level: "A2",
				days: [
					{
						day: 1,
						title: "Day 1",
						focus: "take-a-role-e2e",
						collocations: ["dober dan"],
						learning_objective: "greet",
						story_guidance: "A greeting at the door",
					},
				],
			},
		})
	).json();
	const imported = await request.post(`${BACKEND}/api/story/import`, {
		data: { curriculum_id: curriculum.id, day: 1, story: STORY },
	});
	expect(imported.ok(), await imported.text()).toBe(true);
	return { curriculumId: curriculum.id as string, lessonId: (await imported.json()).id as string };
}

// Cues ten seconds apart: if the track is playing, a second between reading the
// caption and checking it must not carry it onto the next line (CI, 2026-12-07,
// when they were one second apart).
const STEP_MS = 10_000;

interface BuiltSection {
	type: string;
	phrases: { text: string; role: string; language_code: string }[];
}

/** Lesson audio made from the lesson the backend built: one row per section, as a render writes them. */
async function stubAudio(page: Page, request: APIRequestContext, lessonId: string, headers: Record<string, string> = {}) {
	const lesson = await (await request.get(`${BACKEND}/api/story/${lessonId}`, { headers })).json();
	const built: BuiltSection[] = lesson.sections;
	const seen = new Map<string, number>();
	const sections = built.map((s, i) => {
		const row: Record<string, unknown> = {
			audio_id: `tr-${i}`,
			section_index: i,
			section_type: s.type,
			title: s.type === "take_role" ? "Take a Role" : s.type,
			cues: s.phrases.map((p, k) => ({
				index: k,
				start_ms: k * STEP_MS,
				end_ms: k * STEP_MS + 900,
				section_index: i,
				section_type: s.type,
				phrase_index: k,
				role: p.role,
				language_code: p.language_code,
				text: p.text,
				ref: p.role === "narrator" ? { kind: "narration" } : { kind: "drill", target_index: k },
			})),
		};
		if (s.type === "take_role") {
			// The narrator's instruction names the character; the builder writes a
			// character's tracks as Cebuano cues, the same with names, English cues,
			// the same with names (h0q3.92).
			// A story lesson has no authored line: its narrator says "Take Kari's part." (tunatale-frl5.4).
			const said = s.phrases[1].text;
			const role =
				Object.keys(INSTRUCTIONS).find((c) => INSTRUCTIONS[c] === said) ?? said.match(/^Take (.+)'s part\.$/)![1];
			const k = seen.get(role) ?? 0;
			row.role = role;
			row.english_cue = k >= 2;
			row.names = k % 2 === 1;
			seen.set(role, k + 1);
		}
		return row;
	});
	await page.route(`**/api/audio/lesson/${lessonId}`, (route) =>
		route.fulfill({
			json: { audio_id: `tr-full-${lessonId}`, lesson_id: lessonId, sections, cues: sections[0].cues },
		}),
	);
	for (const s of sections)
		await serveWav(page, `**/api/audio/${s.audio_id}`, ((s.cues as unknown[]).length * STEP_MS) / 1000 + 5);
	// Keep the page's Audio elements reachable, so a check can move the playhead
	// the way playing would (as in hands-free-handoff.spec.ts).
	await page.addInitScript(() => {
		const made: HTMLAudioElement[] = [];
		(window as unknown as { made: HTMLAudioElement[] }).made = made;
		const Real = window.Audio;
		window.Audio = function (src?: string) {
			const el = new Real(src);
			made.push(el);
			return el;
		} as unknown as typeof Audio;
		window.Audio.prototype = Real.prototype;
	});
	return sections;
}

test.beforeEach(async ({ request }) => {
	test.skip(!(await backendAvailable(request)), "Backend not available");
});

test.afterEach(({ page }) => page.unrouteAll({ behavior: "ignoreErrors" }));

test("Role tab: the rotation's character, a tap to the next, and English cues", async ({ page, request }) => {
	const { curriculumId, lessonId } = await seed(request);
	const sections = await stubAudio(page, request, lessonId);
	// The real builder made twelve take-a-role tracks in rotation order, and a
	// names track is the one whose phrases carry the narrator's names.
	const roleRows = sections.filter((s) => s.section_type === "take_role");
	expect(roleRows.map((s) => [s.role, s.english_cue, s.names])).toEqual(
		["Juan", "Maria", "Mister Abaya"].flatMap((c) => [
			[c, false, false],
			[c, false, true],
			[c, true, false],
			[c, true, true],
		]),
	);
	const named = (s: (typeof sections)[number]) =>
		(s.cues as { role: string }[]).some((c) => c.role === "name" || c.role === "your_turn");
	expect(roleRows.map(named)).toEqual(roleRows.map((s) => s.names));

	await page.goto(`/c/${curriculumId}/l/${lessonId}`);
	await page.getByRole("button", { name: "Listen", exact: true }).click();
	await page.getByRole("button", { name: "Role", exact: true }).click();

	const roleChip = page.locator(".role-btn");
	await expect(roleChip).toContainText("Juan"); // never studied: the most lines first
	await roleChip.click();
	await expect(roleChip).toContainText("Maria");

	const names = page.locator(".role-names-btn");
	await expect(names).toContainText("On"); // the owner's default, 12-07
	const english = page.locator(".role-english-btn");
	await expect(english).toContainText("Off");
	await english.click();
	await expect(english).toContainText("Before");

	// Maria's English-cue track with names: title, instruction, label, Juan's
	// name and line, Maria's name, then the English of her first line as its cue.
	const maria = sections.find((s) => s.role === "Maria" && s.english_cue && s.names)!;
	const cues = maria.cues as { text: string; start_ms: number; role: string; language_code: string }[];
	const cue = cues.find((c) => c.role === "prompt" && c.language_code === "en")!;
	expect(cue.text).toBe("How are you?");
	// A Role-tab step is one LINE (tunatale-h0q3.95): Maria's name, the English
	// cue and her answer are one stop, which starts at her name. So step by
	// sentence to her name, the cue right before the English.
	const stop = cues[cues.indexOf(cue) - 1];
	expect([stop.role, stop.text]).toEqual(["name", "Maria"]);
	const caption = page.locator(".current-line");
	// Each step waits for the caption to change before the next is read: read
	// too early, the old title triggers one click too many (CI, 2026-12-07).
	for (let i = 0; i < cues.length; i++) {
		const now = (await caption.getAttribute("title")) ?? "";
		if (now === stop.text) break;
		await page.getByRole("button", { name: "Next sentence" }).click();
		await expect(caption).not.toHaveAttribute("title", now);
	}
	await expect(caption).toHaveAttribute("title", "Maria");
	await page.screenshot({ path: "test-results/take-a-role-listen.png" });

	// Repeat drills the whole turn (tunatale-dakx): from Maria's answer, Repeat
	// goes back to her name, the start of the turn, not to the answer itself.
	const answer = cues[cues.indexOf(cue) + 1];
	expect(answer.role).toBe("answer");
	await page.evaluate((t) => {
		const all = (window as unknown as { made: HTMLAudioElement[] }).made;
		all.filter((a) => a.src.includes("/api/audio/tr-")).at(-1)!.currentTime = t;
	}, answer.start_ms / 1000 + 0.1);
	await expect(caption).toHaveAttribute("title", answer.text);
	const repeat = page.locator("button[aria-pressed]", { hasText: "Repeat" });
	await repeat.click();
	await expect(repeat).toHaveAttribute("aria-pressed", "true");
	await expect(caption).toHaveAttribute("title", "Maria");
	await page.screenshot({ path: "test-results/take-a-role-repeat.png" });
	await repeat.click();

	// Back from deep in a turn restarts it (tunatale-h0q3.103, owner 12-14): from
	// Maria's answer, the first Back lands on her name, the start of her turn;
	// pressed again right there, Back goes to the line before, Juan's.
	await page.evaluate((t) => {
		const all = (window as unknown as { made: HTMLAudioElement[] }).made;
		all.filter((a) => a.src.includes("/api/audio/tr-")).at(-1)!.currentTime = t;
	}, answer.start_ms / 1000 + 0.1);
	await expect(caption).toHaveAttribute("title", answer.text);
	const back = page.getByRole("button", { name: "Previous sentence" });
	await back.click();
	await expect(caption).toHaveAttribute("title", "Maria");
	await back.click();
	await expect(caption).toHaveAttribute("title", "Juan");

	// Names off: the plain English-cue track, remembered for the next lesson.
	await names.click();
	await expect(names).toContainText("Off");
	expect(await page.evaluate(() => localStorage.getItem("takeRoleNames"))).toBe("off");
});

test("Role chip: a long name is shown whole on two lines, and the row never jumps (owner 12-10, option A)", async ({
	page,
	request,
}) => {
	// Layout, so a real browser: the engine decides whether the name fits and how tall the row is.
	const { curriculumId, lessonId } = await seed(request);
	await stubAudio(page, request, lessonId);
	await page.goto(`/c/${curriculumId}/l/${lessonId}`);
	await page.getByRole("button", { name: "Listen", exact: true }).click();
	await page.getByRole("button", { name: "Role", exact: true }).click();

	const roleChip = page.locator(".role-btn");
	const value = roleChip.locator(".chip-value");
	const row = page.locator(".controls-row").first();
	const measure = async () => ({
		rowHeight: (await row.boundingBox())!.height,
		chipHeight: (await roleChip.boundingBox())!.height,
		// The text's own boxes against the value's: an ellipsis or a clamp hides overflow from
		// scrollWidth, so the glyphs are measured, never the element (a vacuous first draft).
		clipped: await value.evaluate((e) => {
			const box = e.getBoundingClientRect();
			const range = document.createRange();
			range.selectNodeContents(e);
			return [...range.getClientRects()].some(
				(r) => r.left < box.left - 0.5 || r.right > box.right + 0.5 || r.bottom > box.bottom + 0.5,
			);
		}),
		left: await value.evaluate((e) => {
			const range = document.createRange();
			range.selectNodeContents(e);
			return range.getClientRects()[0].left - e.getBoundingClientRect().left;
		}),
		lines: await value.evaluate((e) => Math.round(e.getBoundingClientRect().height / parseFloat(getComputedStyle(e).lineHeight))),
		valueBottom: await value.evaluate((e) => e.getBoundingClientRect().bottom),
		englishBottom: await page.locator(".role-english-btn .chip-value").evaluate((e) => e.getBoundingClientRect().bottom),
	});

	await expect(roleChip).toContainText("Juan");
	const juan = await measure();
	await roleChip.click();
	await expect(roleChip).toContainText("Maria");
	await roleChip.click();
	await expect(roleChip).toContainText("Mister Abaya");
	const abaya = await measure();

	expect(abaya.clipped).toBe(false);
	expect(abaya.lines).toBe(2);
	// Left-aligned like the chip's label, not centred as a button's text is by default.
	expect(abaya.left).toBeLessThanOrEqual(0.5);
	expect(juan.lines).toBe(1);
	// The same height whatever the name: tapping through the cast never moves the row.
	expect(abaya.rowHeight).toBe(juan.rowHeight);
	expect(abaya.chipHeight).toBe(juan.chipHeight);
	// A one-line name sits on the row's baseline, with the other chips' values.
	expect(Math.abs(juan.valueBottom - juan.englishBottom)).toBeLessThanOrEqual(1);
	expect(Math.abs(abaya.valueBottom - abaya.englishBottom)).toBeLessThanOrEqual(1);
	await page.screenshot({ path: "test-results/take-a-role-long-name.png" });
});

/** A story lesson's dialogue: three scenes, each opened by narration, Kari and Ola taking turns, Per twice. */
function storyLesson() {
	const cast = [
		{ speaker: "female-1", character: "Kari" },
		{ speaker: "male-1", character: "Ola" },
	];
	let n = 0;
	const scenes = ["At the station", "On the bus", "In town"].map((label) => ({
		label,
		lines: [
			{ speaker: "narration", text: "De venter.", translation: "They wait." } as Record<string, string>,
			...Array.from({ length: 6 }, () => {
				n += 1;
				const who = n === 5 || n === 11 ? { speaker: "male-2", character: "Per" } : cast[n % 2];
				return { ...who, text: `Linje ${n}.`, translation: `Line ${n}.` };
			}),
		],
	}));
	return {
		title: "En tur til byen",
		key_phrases: [{ phrase: "ha det", translation: "goodbye" }],
		scenes,
		dialogue_glosses: [
			["de", "they"],
			["venter", "wait"],
			["linje", "line"],
			["ha", "have"],
			["det", "it"],
		].map(([word, translation]) => ({ word, translation })),
	};
}

test("Role tab on a story lesson: its day names the practice, and the app picks scenes and cast (tunatale-frl5.4)", async ({
	page,
	request,
}) => {
	const headers = { "X-TT-Language": "no" };
	const created = await request.post(`${BACKEND}/api/curriculum/import`, {
		headers,
		data: {
			topic: "story-role-e2e",
			language_code: "no",
			cefr_level: "A1",
			days: [
				{
					day: 1,
					title: "Day 1",
					focus: "story-role-e2e",
					collocations: ["ha det"],
					learning_objective: "take the bus",
					practice: "take_role",
				},
			],
		},
	});
	expect(created.ok(), await created.text()).toBe(true);
	const curriculumId = (await created.json()).id as string;
	const imported = await request.post(`${BACKEND}/api/story/import`, {
		headers,
		data: { curriculum_id: curriculumId, day: 1, story: storyLesson() },
	});
	expect(imported.ok(), await imported.text()).toBe(true);
	const lessonId = (await imported.json()).id as string;
	const sections = await stubAudio(page, request, lessonId, headers);

	await page.addInitScript(() => localStorage.setItem("tt-language", "no"));
	await page.goto(`/c/${curriculumId}/l/${lessonId}`);
	await page.getByRole("button", { name: "Listen", exact: true }).click();
	await page.getByRole("button", { name: "Role", exact: true }).click();

	// Kari and Ola are offered and nobody else: Per says two lines, so he is only heard.
	const roleChip = page.locator(".role-btn");
	const offered = new Set<string>();
	for (let i = 0; i < 3; i++) {
		const now = (await roleChip.locator(".chip-value").textContent())!.trim();
		offered.add(now);
		await roleChip.click();
		await expect(roleChip.locator(".chip-value")).not.toHaveText(now);
	}
	expect([...offered].sort()).toEqual(["Kari", "Ola"]);

	// The track the chips now stand on: play, and the caption follows into the learner's turn.
	const playing = (await roleChip.locator(".chip-value").textContent())!.trim();
	const track = sections.find((s) => s.role === playing && !s.english_cue && s.names)!;
	const cues = track.cues as { text: string; start_ms: number; role: string }[];
	expect(cues.map((c) => c.text)).not.toContain("De venter.");
	expect(cues.map((c) => c.text)).toContain("Per");
	const answer = cues.find((c, i) => c.role === "answer" && i > 6)!;
	await page.getByRole("button", { name: "Play", exact: true }).first().click();
	await page.evaluate((t) => {
		const all = (window as unknown as { made: HTMLAudioElement[] }).made;
		all.filter((a) => a.src.includes("/api/audio/tr-")).at(-1)!.currentTime = t;
	}, answer.start_ms / 1000 + 0.1);
	await expect(page.locator(".current-line")).toHaveAttribute("title", answer.text);
	await page.screenshot({ path: "test-results/story-role-listen.png" });
});
