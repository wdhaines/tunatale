/**
 * The voice command test page in a real browser (tunatale-3g6z): Chromium's own media
 * session decides which actions exist, a handler called the way the browser calls it
 * ticks the armed phrase, and Send posts the log to the real backend.
 */
import { test, expect } from "./fixtures";
import { backendAvailable } from "./helpers";

test.use({
	viewport: { width: 412, height: 915 },
	serviceWorkers: "block",
	launchOptions: { args: ["--autoplay-policy=no-user-gesture-required", "--mute-audio"] },
});

test("a phrase is ticked by the action that arrives, and the log is sent", async ({ page, request }) => {
	test.skip(!(await backendAvailable(request)), "Backend not available");
	// Keep each handler the page registers: Playwright cannot press a car's button.
	await page.addInitScript(() => {
		const kept: Record<string, (d: object) => void> = {};
		(window as unknown as { kept: typeof kept }).kept = kept;
		const real = MediaSession.prototype.setActionHandler;
		MediaSession.prototype.setActionHandler = function (action, handler) {
			real.call(this, action, handler); // throws for an action Chromium does not know
			if (handler) kept[action] = handler as unknown as (d: object) => void;
		};
	});
	await page.goto("/settings");
	await page.getByRole("link", { name: "Voice command test" }).click();
	await page.getByRole("button", { name: "Start the sound" }).click();
	await expect(page.getByRole("button", { name: "Pause the sound" })).toBeVisible();

	const row = page.locator('[data-phrase="next"]');
	await row.getByRole("button").click();
	await expect(row).toContainText("Listening");
	await page.evaluate(() =>
		(window as unknown as { kept: Record<string, (d: object) => void> }).kept.nexttrack({ action: "nexttrack" }),
	);
	await expect(row.locator("code.action")).toContainText("action=nexttrack");
	expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBe(0);
	await page.screenshot({ path: "test-results/voice-test.png" });

	const posted = page.waitForRequest((r) => r.url().includes("/api/media-trace") && r.method() === "POST");
	await page.getByRole("button", { name: "Send to TunaTale" }).click();
	const body = (await posted).postDataJSON() as { source: string; lines: string[] };
	expect(body.source).toBe("voice-phone");
	expect(body.lines.some((l) => l.includes("accepted=play,pause"))).toBe(true);
	expect(body.lines.some((l) => l.includes("phrase=next ") && l.includes("action=nexttrack"))).toBe(true);
	await expect(page.getByText(/^Sent \d+ entries\.$/)).toBeVisible();
});
